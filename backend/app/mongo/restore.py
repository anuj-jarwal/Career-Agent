"""Fills an empty app from MongoDB, for example on a new computer."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import uuid4

import gridfs
from pymongo.database import Database
from sqlalchemy import delete, func, insert, select

from ..config import get_settings
from ..db import engine
from ..models import SyncChange, User
from .connection import MongoProblem, open_client
from .mirror import get_state, prepare, set_state
from .schema import FILES, INFO, TABLES, absolute, to_row


def _files(db: Database, rows: dict[str, list[dict[str, Any]]]) -> dict[str, bytes]:
    paths = {d[p] for name, columns in FILES.items() for d in rows[name] for p in columns if d.get(p)}
    bucket, out = gridfs.GridFSBucket(db, "files"), {}
    for path in sorted(paths):
        absolute(path)  # refuses a path outside the files folder before anything is written
        meta = db["files.files"].find_one({"_id": path})
        if not meta:
            continue
        data = bucket.open_download_stream(path).read()
        if hashlib.sha256(data).hexdigest() != meta["metadata"]["sha256"]:
            raise MongoProblem(f"The stored file {path} is damaged. Nothing was restored.")
        out[path] = data
    return out


def restore() -> dict[str, int]:
    """Returns the number of records per collection. Existing data here is never overwritten or mixed."""
    cfg = get_settings()
    client = open_client(cfg.mongodb_uri)
    try:
        db = client[cfg.mongodb_database]
        info = db[INFO].find_one({"_id": "career-agent"})
        if not info:
            raise MongoProblem("There is no Career Agent data in this MongoDB database.")
        with engine.connect() as conn:
            if conn.scalar(select(func.count()).select_from(User)):
                raise MongoProblem("This app already has data. Restoring works only in a new, empty app.")
        docs = {t.name: list(db[t.name].find()) for t in TABLES}
        files = _files(db, docs)
        for path, data in files.items():
            target = absolute(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        prepare(True)
        with engine.begin() as conn:  # all or nothing
            if conn.scalar(select(func.count()).select_from(User)):
                raise MongoProblem("This app already has data. Restoring works only in a new, empty app.")
            for t in TABLES:
                for d in docs[t.name]:
                    conn.execute(insert(t).values(**to_row(t, d)))
            conn.execute(delete(SyncChange))
        me = get_state("installation_id") or uuid4().hex
        set_state("installation_id", me)
        db[INFO].update_one({"_id": "career-agent"}, {"$set": {"installation_id": me}})
        set_state("copied_to", info["database_id"])
        return {name: len(rows) for name, rows in docs.items()} | {"files": len(files)}
    finally:
        client.close()
