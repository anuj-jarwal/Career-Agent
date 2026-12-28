from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import AuthSession, User
from ..security import (
    COOKIE,
    audit,
    create_session,
    current_user,
    end_session,
    hash_password,
    throttle,
    verify_password,
)
from ..text import EMAIL_RE

router = APIRouter(prefix="/api/auth", tags=["auth"])
_DUMMY = hash_password("not a real password")


class Credentials(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(min_length=1, max_length=200)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip().lower()
        if not EMAIL_RE.fullmatch(v):
            raise ValueError("Enter a valid email address.")
        return v


class PasswordChange(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


def _strong(password: str) -> None:
    if len(password) < 10:
        raise HTTPException(422, "Use a password of at least 10 characters.")


def _sign_in(db: Session, user: User, response: Response) -> dict:
    cfg = get_settings()
    token = create_session(db, user)
    # Lax, not Strict: the browser must send it when Google or LinkedIn redirects back.
    response.set_cookie(
        COOKIE,
        token,
        max_age=cfg.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=cfg.public_base_url.startswith("https"),
        path="/",
    )
    return {"email": user.email}


@router.get("/state")
def state(request: Request, db: Session = Depends(get_db)) -> dict:
    try:
        user = current_user(request, db)
        return {"setup_required": False, "user": {"email": user.email}}
    except HTTPException:
        return {"setup_required": db.scalar(select(func.count(User.id))) == 0, "user": None}


@router.post("/setup")
def setup(body: Credentials, response: Response, db: Session = Depends(get_db)) -> dict:
    """Create the owner's account. Works once; later sign-ups are closed."""
    if db.scalar(select(func.count(User.id))):
        raise HTTPException(409, "An account already exists. Sign in instead.")
    _strong(body.password)
    user = User(email=body.email, password_hash=hash_password(body.password))
    db.add(user)
    db.flush()
    audit(db, user.id, "account.created")
    out = _sign_in(db, user, response)
    db.commit()
    return out


@router.post("/login")
def login(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    key = f"{body.email}|{request.client.host if request.client else ''}"
    throttle.check(key)
    user = db.scalar(select(User).where(User.email == body.email))
    # Always hash, so response time does not reveal whether the account exists.
    if not verify_password(body.password, user.password_hash if user else _DUMMY) or not user:
        throttle.fail(key)
        audit(db, user.id if user else None, "login.failed")
        db.commit()
        raise HTTPException(401, "The email or password is incorrect.")
    throttle.reset(key)
    audit(db, user.id, "login")
    out = _sign_in(db, user, response)
    db.commit()
    return out


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    if token := request.cookies.get(COOKIE):
        end_session(db, token)
        db.commit()
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.post("/password")
def change_password(
    body: PasswordChange, response: Response, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    throttle.check(f"pw|{user.id}")
    if not verify_password(body.current, user.password_hash):
        throttle.fail(f"pw|{user.id}")
        raise HTTPException(401, "Your current password is incorrect.")
    _strong(body.new)
    user.password_hash = hash_password(body.new)
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))  # signs out everywhere else
    audit(db, user.id, "password.changed")
    out = _sign_in(db, user, response)
    db.commit()
    return out
