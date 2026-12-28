from __future__ import annotations

from typing import Any, TypeVar

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..llm.client import LLM
from ..models import User
from ..net.fetch import USER_AGENT
from ..security import credential

T = TypeVar("T")


def owned[T](db: Session, model: type[T], key: Any, user: User) -> T:
    """Load a row only if it belongs to this user. Others get the same 404 as a missing row."""
    row = db.get(model, key)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found.")
    return row


def http_client() -> httpx.Client:
    return httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT})


def user_llm(db: Session, user: User) -> LLM:
    return LLM(credential(db, user.id, "nvidia_api_key"))
