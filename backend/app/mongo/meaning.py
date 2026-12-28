"""Finding jobs by meaning: "payments work with little travel" finds a fintech role that never says those words.

Uses the embedding models of MongoDB Atlas (Voyage AI) with VOYAGE_API_KEY. Only job posts and the words
typed into the search are sent; the resume and profile are not.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Iterator
from math import sumprod
from typing import Any

import httpx
from bson.binary import Binary, BinaryVectorDtype
from pymongo import ReplaceOne
from pymongo.database import Database
from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal
from ..models import Job, utcnow
from .connection import MongoProblem
from .schema import VECTORS

log = logging.getLogger("career.mongo")
stale = threading.Event()  # some job may have no vector, or an outdated one
stale.set()
_BATCH_CHARS = 20_000  # the free limits count words per minute, so small batches get through
_state: dict[str, Any] = {"error": "", "retry_at": 0.0, "left": 0, "slow": False}


class ModelProblem(MongoProblem):
    def __init__(self, message: str, wait: float = 300, limit: bool = False):
        super().__init__(message)
        self.wait, self.limit = wait, limit


def status() -> dict[str, Any]:
    return {"key": bool(get_settings().voyage_api_key), "error": _state["error"], "left": _state["left"]}


def _call(path: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = get_settings()
    if not cfg.voyage_api_key:
        raise ModelProblem("Add VOYAGE_API_KEY to search by meaning.")
    try:
        with httpx.Client(timeout=30) as http:
            res = http.post(
                f"{cfg.voyage_base_url}/{path}", json=body, headers={"Authorization": f"Bearer {cfg.voyage_api_key}"}
            )
    except httpx.HTTPError as exc:
        raise ModelProblem(f"MongoDB's model service did not answer ({type(exc).__name__}).", 60) from None
    if res.status_code == 200:
        return sorted(res.json()["data"], key=lambda d: d["index"])
    if res.status_code in (401, 403):
        raise ModelProblem("MongoDB did not accept the model API key in VOYAGE_API_KEY.", 1800)
    if res.status_code == 429:
        unpaid = " until you add a payment method in Atlas" if "payment method" in res.text else ""
        raise ModelProblem(f"MongoDB allows this model API key only a few requests a minute{unpaid}.", 65, limit=True)
    raise ModelProblem(f"MongoDB's model service answered HTTP {res.status_code}.")


def embed(texts: list[str], kind: str) -> list[list[float]]:
    model = get_settings().model_embedding
    return [d["embedding"] for d in _call("embeddings", {"model": model, "input": texts, "input_type": kind})]


def job_text(job: Job) -> str:
    return f"{job.title}\n{job.company}\n{job.location} {job.work_mode}\n{job.description or ''}"[:4000]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _batches(jobs: list[tuple[int, int, str]]) -> Iterator[list[tuple[int, int, str]]]:
    batch: list[tuple[int, int, str]] = []
    size = 0
    for job in jobs:
        if batch and size + len(job[2]) > _BATCH_CHARS:
            yield batch
            batch, size = [], 0
        batch.append(job)
        size += len(job[2])
    if batch:
        yield batch


def refresh(db: Database, stop: threading.Event) -> int:
    """Give every new or changed job a vector. A problem here never holds up the copying of data."""
    cfg = get_settings()
    if not cfg.voyage_api_key or not stale.is_set() or time.monotonic() < _state["retry_at"]:
        return 0
    stale.clear()
    with SessionLocal() as local:
        jobs = [(j.id, j.user_id, job_text(j)) for j in local.scalars(select(Job).order_by(Job.id.desc()))]
    known = {d["_id"]: d["text_sha"] for d in db[VECTORS].find({"model": cfg.model_embedding}, {"text_sha": 1})}
    todo = [j for j in jobs if known.get(j[0]) != _sha(j[2])]
    done, _state["left"] = 0, len(todo)
    try:
        for batch in _batches(todo):
            if stop.is_set():
                break
            vectors = embed([text for _, _, text in batch], "document")
            docs = [
                {
                    "_id": i,
                    "user_id": user_id,
                    "model": cfg.model_embedding,
                    "text_sha": _sha(text),
                    "vector": Binary.from_vector(v, BinaryVectorDtype.FLOAT32),
                    "at": utcnow(),
                }
                for (i, user_id, text), v in zip(batch, vectors, strict=True)
            ]
            db[VECTORS].bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in docs], ordered=False)
            done += len(docs)
            _state["left"] = len(todo) - done
            if _state["slow"] and _state["left"]:  # one batch a minute leaves room for searches
                _state["retry_at"] = time.monotonic() + 65
                stale.set()
                return done
        _state.update(error="", retry_at=0.0)
    except ModelProblem as exc:
        if _state["error"] != str(exc):
            log.warning("search by meaning: %s", exc)
        _state.update(error=str(exc), retry_at=time.monotonic() + exc.wait, slow=_state["slow"] or exc.limit)
        stale.set()
    except BaseException:
        stale.set()
        raise
    return done


def search(db: Database, ids: list[int], user_id: int, words: str, limit: int = 30) -> list[int]:
    """The jobs among `ids` that are closest in meaning, best first."""
    cfg = get_settings()
    found = list(db[VECTORS].find({"user_id": user_id, "model": cfg.model_embedding, "_id": {"$in": ids}}))
    if not found:
        return []
    asked = embed([words], "query")[0]
    # The vectors have length 1, so this product is their cosine similarity.
    near = sorted(((sumprod(asked, d["vector"].as_vector().data), d["_id"]) for d in found), reverse=True)
    return [i for _, i in near[:limit]]
