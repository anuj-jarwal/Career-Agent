"""Official OAuth sign-in for Google (Gmail) and LinkedIn. Passwords are never seen or stored."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from ..config import get_settings
from ..security import credential, delete_secret, get_secret, put_secret

GMAIL_SCOPES = ("https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly")
PROVIDERS = {
    "google": {
        "auth": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scope": " ".join(GMAIL_SCOPES),
        "extra": {"access_type": "offline", "prompt": "consent"},
    },
    "linkedin": {
        "auth": "https://www.linkedin.com/oauth/v2/authorization",
        "token": "https://www.linkedin.com/oauth/v2/accessToken",
        "scope": "openid profile email",
        "extra": {},
    },
}


class OAuthError(RuntimeError):
    """Shown to the user as written."""


def redirect_uri(provider: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/api/integrations/{provider}/callback"


def configured(db: Session, user_id: int, provider: str) -> bool:
    return bool(
        credential(db, user_id, f"{provider}_client_id") and credential(db, user_id, f"{provider}_client_secret")
    )


def start(db: Session, user_id: int, provider: str) -> str:
    """Return the provider's consent page address."""
    cfg = PROVIDERS[provider]
    if not configured(db, user_id, provider):
        raise OAuthError("Add the client ID and secret first.")
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    put_secret(
        db, user_id, f"oauth_state_{provider}", {"state": state, "verifier": verifier, "expires": time.time() + 600}
    )
    params = {
        "response_type": "code",
        "client_id": credential(db, user_id, f"{provider}_client_id"),
        "redirect_uri": redirect_uri(provider),
        "scope": cfg["scope"],
        "state": state,
        **cfg["extra"],
    }
    if provider == "google":  # LinkedIn's web flow does not accept PKCE parameters
        digest = hashlib.sha256(verifier.encode()).digest()
        params |= {
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
    return f"{cfg['auth']}?{urlencode(params)}"


def finish(db: Session, user_id: int, provider: str, code: str, state: str, http: httpx.Client) -> dict[str, Any]:
    saved = get_secret(db, user_id, f"oauth_state_{provider}")
    delete_secret(db, user_id, f"oauth_state_{provider}")  # one use only
    if not saved or saved["expires"] < time.time() or not secrets.compare_digest(saved["state"], state):
        raise OAuthError("The sign-in expired or did not start here. Try connecting again.")
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(provider),
        "client_id": credential(db, user_id, f"{provider}_client_id"),
        "client_secret": credential(db, user_id, f"{provider}_client_secret"),
    }
    if provider == "google":
        data["code_verifier"] = saved["verifier"]
    token = _token_call(http, provider, data)
    if provider == "google":
        granted = set((token.get("scope") or "").split())
        if not set(GMAIL_SCOPES) <= granted:
            raise OAuthError(
                "Gmail needs both permissions: send email and read email. Connect again and tick both boxes."
            )
    bundle = {
        "access": token["access_token"],
        "refresh": token.get("refresh_token", ""),
        "expires": time.time() + int(token.get("expires_in", 3600)) - 60,
    }
    put_secret(db, user_id, f"{provider}_token", bundle)
    return bundle


def _token_call(http: httpx.Client, provider: str, data: dict[str, str]) -> dict[str, Any]:
    try:
        res = http.post(PROVIDERS[provider]["token"], data=data, headers={"Accept": "application/json"})
        body = res.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise OAuthError(f"{provider.capitalize()} could not be reached. Try again.") from exc
    if res.status_code != 200 or "access_token" not in body:
        reason = body.get("error_description") or body.get("error") or f"HTTP {res.status_code}"
        raise OAuthError(f"{provider.capitalize()} refused the sign-in: {reason}")
    return body


def access_token(db: Session, user_id: int, provider: str, http: httpx.Client) -> str:
    """A usable token, refreshed when needed."""
    bundle = get_secret(db, user_id, f"{provider}_token")
    if not bundle:
        raise OAuthError(f"{'Gmail' if provider == 'google' else 'LinkedIn'} is not connected.")
    if bundle["expires"] > time.time():
        return bundle["access"]
    if not bundle.get("refresh"):
        raise OAuthError(f"The {provider.capitalize()} connection has expired. Connect again in Settings.")
    token = _token_call(
        http,
        provider,
        {
            "grant_type": "refresh_token",
            "refresh_token": bundle["refresh"],
            "client_id": credential(db, user_id, f"{provider}_client_id"),
            "client_secret": credential(db, user_id, f"{provider}_client_secret"),
        },
    )
    bundle |= {"access": token["access_token"], "expires": time.time() + int(token.get("expires_in", 3600)) - 60}
    put_secret(db, user_id, f"{provider}_token", bundle)
    db.commit()
    return bundle["access"]


def linkedin_member(http: httpx.Client, token: str) -> dict[str, str]:
    """Name, email and photo: everything LinkedIn's member API shares with an app like this one."""
    try:
        res = http.get("https://api.linkedin.com/v2/userinfo", headers={"Authorization": f"Bearer {token}"})
        res.raise_for_status()
        body = res.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise OAuthError("LinkedIn did not return your profile. Try again.") from exc
    return {k: body.get(k, "") for k in ("name", "email", "picture")}


def disconnect(db: Session, user_id: int, provider: str, http: httpx.Client) -> None:
    bundle = get_secret(db, user_id, f"{provider}_token")
    if provider == "google" and bundle:
        try:
            http.post("https://oauth2.googleapis.com/revoke", data={"token": bundle.get("refresh") or bundle["access"]})
        except httpx.HTTPError:
            pass  # the local copy is removed either way
    for name in (f"{provider}_token", f"{provider}_account"):
        delete_secret(db, user_id, name)
