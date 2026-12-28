"""Keeps MongoDB equal to the local database.

Triggers note each changed row in the same transaction as the change itself. A background thread sends those rows and
forgets a note only after MongoDB has confirmed it, so nothing is lost when the connection drops or the app stops.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import bson
import gridfs
from bson.codec_options import CodecOptions
from pymongo import MongoClient, ReplaceOne
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError
from sqlalchemy import Table, and_, delete, func, insert, literal, or_, select, text

from ..config import get_settings
from ..db import SessionLocal, engine
from ..models import SyncChange, SyncState, utcnow
from . import meaning
from .connection import MongoProblem, explain, hosts, open_client
from .schema import BY_NAME, FILES, INFO, TABLES, VECTORS, absolute, doc_id, ensure, keys_of, relative, to_document

log = logging.getLogger("career.mongo")
BATCH = 300
_AWARE = CodecOptions(tz_aware=True)


class Taken(MongoProblem):
    """The database belongs to another copy of the app. Writing to it would mix two people's or computers' data."""


# --- the local side --------------------------------------------------------------------------
def get_state(name: str) -> str:
    with SessionLocal() as db:
        row = db.get(SyncState, name)
        return row.value if row else ""


def set_state(name: str, value: str) -> None:
    with SessionLocal() as db:
        db.merge(SyncState(name=name, value=value))
        db.commit()


def _trigger_sql() -> dict[str, str]:
    out = {}
    for t in TABLES:
        for op, side in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            key = ", ".join(f'{side}."{k}"' for k in keys_of(t))
            name = f"sync_{t.name}_{op.lower()}"
            note = f"INSERT INTO sync_changes (tbl, key) VALUES ('{t.name}', json_array({key}))"  # noqa: S608
            out[name] = f'CREATE TRIGGER "{name}" AFTER {op} ON "{t.name}" BEGIN {note}; END'
    return out


def prepare(on: bool) -> None:
    """Start or stop recording changes. After any gap in the recording, everything is copied again."""
    if engine.dialect.name != "sqlite":
        return
    listed = "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'sync\\_%' ESCAPE '\\'"
    with engine.connect() as conn:
        have = {name: sql for name, sql in conn.execute(text(listed))}
    want = _trigger_sql() if on else {}
    if have == want:
        return
    set_state("copied_to", "")
    with engine.begin() as conn:
        for name in have:
            if have[name] != want.get(name):
                conn.execute(text(f'DROP TRIGGER "{name}"'))
        for name, sql in want.items():
            if have.get(name) != sql:
                conn.execute(text(sql))
        if not on:
            conn.execute(delete(SyncChange))


def waiting() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count(SyncChange.seq))) or 0


def _rows(conn, table: Table, keys: list[tuple]) -> dict[Any, dict[str, Any]]:
    cols = [table.columns[k] for k in keys_of(table)]
    match = (
        cols[0].in_([k[0] for k in keys])
        if len(cols) == 1
        else or_(*[and_(*[c == v for c, v in zip(cols, k, strict=True)]) for k in keys])
    )
    docs = (to_document(table, row) for row in conn.execute(select(table).where(match)).mappings())
    return {d["_id"]: d for d in docs}


# --- the copier ------------------------------------------------------------------------------
class Mirror:
    def __init__(self) -> None:
        self.client: MongoClient | None = None
        self.db: Database | None = None
        self.state = "off"  # off | connecting | ok | blocked | error
        self.error = ""
        self.last_copy: datetime | None = None
        self.wake = threading.Event()
        self._lock = threading.RLock()

    # --- connection ---
    def connect(self, wait_ms: int = 10_000) -> Database:
        cfg = get_settings()
        if engine.dialect.name != "sqlite":
            raise MongoProblem("Copying to MongoDB works with the app's own local database only.")
        with self._lock:
            if self.db is None:
                client = open_client(cfg.mongodb_uri, wait_ms)
                try:
                    db = client[cfg.mongodb_database]
                    ensure(db)
                    self._claim(db)
                except BaseException:
                    client.close()
                    raise
                self.client, self.db = client, db
            return self.db

    def close(self) -> None:
        with self._lock:
            if self.client:
                self.client.close()
            self.client = self.db = None

    def _claim(self, db: Database) -> None:
        """One database holds one copy of the app. The first to arrive owns it."""
        me = get_state("installation_id")
        if not me:
            me = uuid4().hex
            set_state("installation_id", me)
        info = db[INFO].find_one({"_id": "career-agent"})
        if not info:
            info = {"_id": "career-agent", "database_id": uuid4().hex, "installation_id": me, "created_at": utcnow()}
            try:
                db[INFO].insert_one(info)
            except DuplicateKeyError:
                info = db[INFO].find_one({"_id": "career-agent"})
        self._mine(info, me)
        if get_state("copied_to") != info["database_id"]:
            self._copy_all(db)
            set_state("copied_to", info["database_id"])

    @staticmethod
    def _mine(info: dict[str, Any] | None, me: str) -> None:
        if not info or info["installation_id"] != me:
            raise Taken(
                "This MongoDB database holds the data of another copy of Career Agent, so nothing was written to it. "
                "Use a different MONGODB_DATABASE name, or restore that data here with .\\mongodb restore."
            )

    # --- sending ---
    def push(self, db: Database | None = None) -> int:
        """Send one batch of changes. Returns how many notes were settled."""
        with self._lock:
            db = self.db if db is None else db
            with engine.connect() as conn:
                notes = conn.execute(
                    select(SyncChange.seq, SyncChange.tbl, SyncChange.key).order_by(SyncChange.seq).limit(BATCH)
                ).all()
                changed: dict[str, dict[tuple, None]] = defaultdict(dict)
                for _, tbl, key in notes:
                    changed[tbl][tuple(json.loads(key))] = None
                now = {n: _rows(conn, BY_NAME[n], list(keys)) for n, keys in changed.items() if n in BY_NAME}
            if not notes:
                return 0
            self._mine(db[INFO].find_one({"_id": "career-agent"}), get_state("installation_id"))
            for t in TABLES:
                if t.name in now:
                    gone = [i for i in map(doc_id, changed[t.name]) if i not in now[t.name]]
                    self._send(db, t, list(now[t.name].values()), gone)
            db[INFO].update_one({"_id": "career-agent"}, {"$set": {"last_copy": utcnow()}})
            with engine.begin() as conn:
                conn.execute(delete(SyncChange).where(SyncChange.seq.in_([n.seq for n in notes])))
            self.last_copy = utcnow()
            return len(notes)

    def _send(self, db: Database, table: Table, docs: list[dict[str, Any]], gone: list[Any]) -> None:
        paths = FILES.get(table.name, ())
        if gone:  # first, because a new row may reuse a value that has to be unique
            old = list(db[table.name].find({"_id": {"$in": gone}}, dict.fromkeys(paths, 1))) if paths else []
            db[table.name].delete_many({"_id": {"$in": gone}})
            if table.name == "jobs":
                db[VECTORS].delete_many({"_id": {"$in": gone}})
            for path in {d[p] for d in old for p in paths if d.get(p)}:
                self._drop_file(db, path)
        for path in {d[p] for d in docs for p in paths if d[p]}:
            self._put_file(db, path)  # before the record that points to it
        if docs:
            db[table.name].bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in docs], ordered=False)
        if table.name == "jobs":
            meaning.stale.set()

    @staticmethod
    def _put_file(db: Database, path: str) -> None:
        local = absolute(path)
        if not local.is_file():
            log.warning("a document file is missing on this computer, so it was not copied")
            return
        data = local.read_bytes()
        sha, bucket = hashlib.sha256(data).hexdigest(), gridfs.GridFSBucket(db, "files")
        there = db["files.files"].find_one({"_id": path}, {"metadata.sha256": 1})
        if there and there["metadata"]["sha256"] == sha:
            return
        if there:
            bucket.delete(path)
        db["files.chunks"].delete_many({"files_id": path})  # left behind when an upload was cut off
        bucket.upload_from_stream_with_id(path, local.name, data, metadata={"sha256": sha})

    @staticmethod
    def _drop_file(db: Database, path: str) -> None:
        used = any(db[name].find_one({p: path}, {"_id": 1}) for name, columns in FILES.items() for p in columns)
        if not used and db["files.files"].find_one({"_id": path}, {"_id": 1}):
            gridfs.GridFSBucket(db, "files").delete(path)

    def _copy_all(self, db: Database) -> None:
        with engine.begin() as conn:
            for t in TABLES:
                every = select(literal(t.name), func.json_array(*[t.columns[k] for k in keys_of(t)]))
                conn.execute(insert(SyncChange).from_select(["tbl", "key"], every))
        while self.push(db):
            pass
        for t in TABLES:  # remove what was deleted here while nothing was being recorded
            with engine.connect() as conn:
                here = {doc_id(tuple(r)) for r in conn.execute(select(*[t.columns[k] for k in keys_of(t)]))}
            extra = [d["_id"] for d in db[t.name].find({}, {"_id": 1}) if d["_id"] not in here]
            if extra:
                self._send(db, t, [], extra)

    def copy_again(self) -> None:
        with self._lock:
            self._copy_all(self.connect())

    # --- checking ---
    def compare(self) -> list[dict[str, Any]]:
        """Read both sides in full and count what differs."""
        with self._lock:
            db = self.connect()
            while self.push():
                pass
            out = [self._compare_files(db)]
            for t in TABLES:
                with engine.connect() as conn:
                    rows = [to_document(t, r) for r in conn.execute(select(t)).mappings()]
                # Encoding rounds times to the millisecond, as MongoDB does.
                here = {d["_id"]: bson.decode(bson.encode(d), _AWARE) for d in rows}
                there = {d["_id"]: d for d in db[t.name].find()}
                wrong = sum(here.get(i) != there.get(i) for i in here.keys() | there.keys())
                out.append({"name": t.name, "here": len(here), "there": len(there), "different": wrong})
            return out

    @staticmethod
    def _compare_files(db: Database) -> dict[str, Any]:
        """Every resume and document file, by content. A file that is missing on either side counts as different."""
        with engine.connect() as conn:
            chosen = [select(BY_NAME[n].columns[c]) for n, columns in FILES.items() for c in columns]
            paths = {p for q in chosen for p in conn.scalars(q) if p}
        there = {f["_id"]: f["metadata"]["sha256"] for f in db["files.files"].find({}, {"metadata.sha256": 1})}
        wrong = 0
        for path in paths:
            kept, file = there.get(relative(path)), Path(path)
            wrong += not kept or not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != kept
        return {"name": "files", "here": len(paths), "there": len(there), "different": wrong}

    # --- status and loop ---
    def status(self) -> dict[str, Any]:
        cfg = get_settings()
        on = bool(cfg.mongodb_uri)
        try:
            where = ", ".join(hosts(cfg.mongodb_uri)) if on else ""
        except IndexError:
            where = ""
        return {
            "configured": on,
            "state": self.state if on else "off",
            "error": self.error,
            "host": where,
            "database": cfg.mongodb_database,
            "last_copy": self.last_copy,
            "waiting": waiting() if on else 0,
            "meaning": meaning.status(),
        }

    def failed(self, exc: Exception) -> str:
        self.state, self.error = ("blocked" if isinstance(exc, Taken) else "error"), explain(exc)
        log.warning("copying to MongoDB stopped: %s", self.error)
        self.close()
        return self.error

    def loop(self, stop: threading.Event) -> None:
        pause = retry = 2.0
        self.state = "connecting"
        while not stop.is_set():
            try:
                db = self.connect()
                while not stop.is_set() and self.push():
                    pass
                self.state, self.error, pause, retry = "ok", "", 2.0, 5.0
                meaning.refresh(db, stop)
            except (PyMongoError, MongoProblem, OSError) as exc:
                self.failed(exc)
                pause = 300.0 if isinstance(exc, Taken) else retry
                retry = min(retry * 2, 300.0)
            except Exception as exc:
                log.exception("the MongoDB copier had an unexpected problem")
                self.failed(exc)
                pause = 300.0
            self.wake.wait(pause)
            self.wake.clear()
        self.close()


mirror = Mirror()
