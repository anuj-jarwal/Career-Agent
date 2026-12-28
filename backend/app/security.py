"""Password hashing, sessions, secret encryption and audit logging."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict
from datetime import timedelta
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete
from sqlalchemy.orm import Session

from .config import PRIVATE, get_settings
from .db import get_db
from .models import AuditLog, AuthSession, Secret, User, utcnow

COOKIE = "career_session"
_SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


# --- passwords -------------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
        return hmac.compare_digest(actual, bytes.fromhex(digest))
    except ValueError:
        return False


class LoginThrottle:
    """Five failures per key in five minutes, then wait."""

    def __init__(self, limit: int = 5, window: float = 300):
        self.limit, self.window = limit, window
        self._fails: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        with self._lock:
            cutoff = time.monotonic() - self.window
            self._fails[key] = [t for t in self._fails[key] if t > cutoff]
            if len(self._fails[key]) >= self.limit:
                raise HTTPException(429, "Too many failed sign-ins. Try again in a few minutes.")

    def fail(self, key: str) -> None:
        with self._lock:
            self._fails[key].append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


throttle = LoginThrottle()


# --- sessions --------------------------------------------------------------------------------
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User) -> str:
    db.execute(delete(AuthSession).where(AuthSession.expires_at < utcnow()))
    token = secrets.token_urlsafe(32)
    expires = utcnow() + timedelta(days=get_settings().session_days)
    db.add(AuthSession(token_hash=_token_hash(token), user_id=user.id, expires_at=expires))
    return token


def end_session(db: Session, token: str) -> None:
    db.execute(delete(AuthSession).where(AuthSession.token_hash == _token_hash(token)))


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE)
    if token:
        row = db.get(AuthSession, _token_hash(token))
        if row and row.expires_at > utcnow():
            user = db.get(User, row.user_id)
            if user:
                return user
    raise HTTPException(401, "Sign in to continue.")


# --- secret encryption -----------------------------------------------------------------------
class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows DPAPI: ties the master key to this Windows account."""
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
        raise OSError("Windows could not process the encryption key for this account.")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        kernel32.LocalFree(ctypes.cast(out.data, ctypes.c_void_p))


_fernet: Fernet | None = None
_fernet_lock = threading.Lock()


def _cipher() -> Fernet:
    global _fernet
    with _fernet_lock:
        if _fernet is None:
            path = get_settings().data_dir / "master.key"
            windows = sys.platform == "win32"
            if path.exists():
                raw = base64.b64decode(path.read_bytes())
                key = _dpapi(raw, protect=False) if windows else raw
            else:
                key = Fernet.generate_key()
                stored = _dpapi(key, protect=True) if windows else key
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(base64.b64encode(stored))
            _fernet = Fernet(key)
        return _fernet


def put_secret(db: Session, user_id: int, name: str, value: Any) -> None:
    ciphertext = _cipher().encrypt(json.dumps(value).encode()).decode()
    row = db.get(Secret, (user_id, name))
    if row:
        row.ciphertext = ciphertext
    else:
        db.add(Secret(user_id=user_id, name=name, ciphertext=ciphertext))


def get_secret(db: Session, user_id: int, name: str) -> Any | None:
    row = db.get(Secret, (user_id, name))
    if not row:
        return None
    try:
        value = json.loads(_cipher().decrypt(row.ciphertext.encode()))
    except InvalidToken:
        return None
    _decrypted.update(v for v in (value.values() if isinstance(value, dict) else [value]) if isinstance(v, str))
    return value


def delete_secret(db: Session, user_id: int, name: str) -> None:
    row = db.get(Secret, (user_id, name))
    if row:
        db.delete(row)


# Credentials a user may set in the UI, falling back to the environment.
CREDENTIALS = (
    "nvidia_api_key",
    "google_client_id",
    "google_client_secret",
    "linkedin_client_id",
    "linkedin_client_secret",
    "adzuna_app_id",
    "adzuna_app_key",
    "jooble_api_key",
    "rapidapi_key",
    "wikimedia_contact",
)


def credential(db: Session, user_id: int, name: str) -> str:
    if name not in CREDENTIALS:
        raise KeyError(name)
    return get_secret(db, user_id, name) or getattr(get_settings(), name)


# --- keeping private values out of the logs ----------------------------------------------------
_decrypted: set[str] = set()  # what this process has read from the encrypted store
_KEY_SHAPES = re.compile(
    r"nvapi-[\w-]+|ya29\.[\w-]+|(?<=Bearer )[\w.-]+|(?<=app_key=)\w+|(?<=jooble\.org/api/)[\w-]+"
    r"|\b(?:al|pa)-[\w-]{30,}|(?<=://)[^/@\s]+(?=@)"
)


def redact(text: str) -> str:
    """Remove every private value in use, and anything shaped like a key or a login in an address."""
    cfg = get_settings()
    for value in sorted({getattr(cfg, name) for name in PRIVATE} | _decrypted, key=len, reverse=True):
        if len(value) >= 8:
            text = text.replace(value, "[hidden]")
    return _KEY_SHAPES.sub("[hidden]", text)


# --- audit -----------------------------------------------------------------------------------
def audit(db: Session, user_id: int | None, action: str, entity: str = "", actor: str = "user", **detail: Any) -> None:
    db.add(AuditLog(user_id=user_id, action=action, entity=entity, actor=actor, detail=detail))
