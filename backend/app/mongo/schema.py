"""The collections. There is one for each table, built from the table itself, so the two cannot drift apart."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pymongo import IndexModel
from pymongo.database import Database
from pymongo.errors import OperationFailure
from sqlalchemy import JSON, Boolean, Float, Integer, Table, UniqueConstraint, null

from .. import models
from ..config import get_settings
from ..db import Base

log = logging.getLogger("career.mongo")

# These stay on this computer: encrypted keys and tokens, sign-in sessions, and the copier's own notes.
LOCAL_ONLY = {"secrets", "auth_sessions", "sync_changes", "sync_state"}
TABLES: list[Table] = [t for t in Base.metadata.sorted_tables if t.name not in LOCAL_ONLY]  # parents come first
BY_NAME = {t.name: t for t in TABLES}

# Columns that hold a path to a file. MongoDB gets the path inside the files folder, and the file itself in GridFS.
FILES = {"resumes": ("path",), "documents": ("pdf_path", "docx_path")}

INFO, VECTORS = "app_info", "job_vectors"
_EXTRA = {
    INFO: {
        "required": ["_id", "database_id", "installation_id"],
        "properties": {"database_id": {"bsonType": "string"}, "installation_id": {"bsonType": "string"}},
    },
    VECTORS: {
        "required": ["_id", "user_id", "model", "text_sha", "vector"],
        "properties": {
            "user_id": {"bsonType": ["int", "long"]},
            "model": {"bsonType": "string"},
            "text_sha": {"bsonType": "string"},
            "vector": {"bsonType": "binData"},
        },
    },
}


def keys_of(table: Table) -> list[str]:
    return [c.name for c in table.primary_key]


def doc_id(values: Sequence[Any]) -> Any:
    return values[0] if len(values) == 1 else ":".join(map(str, values))


def _columns(table: Table):
    return [c for c in table.columns if c.name != "id"]  # "id" is the document's _id


def relative(path: str) -> str:
    """The path inside the files folder, or empty when the file is somewhere else."""
    root = get_settings().files_dir.resolve()
    full = Path(path).resolve() if path else root
    return full.relative_to(root).as_posix() if full != root and full.is_relative_to(root) else ""


def absolute(path: str) -> Path:
    """The opposite of relative(). A path that leads outside the files folder is refused."""
    root = get_settings().files_dir.resolve()
    full = (root / path).resolve()
    if full == root or not full.is_relative_to(root):
        raise ValueError("a stored file path leads outside the files folder")
    return full


def to_document(table: Table, row: Mapping[str, Any]) -> dict[str, Any]:
    doc = {"_id": doc_id([row[k] for k in keys_of(table)])}
    for c in _columns(table):
        doc[c.name] = relative(row[c.name]) if c.name in FILES.get(table.name, ()) else row[c.name]
    return doc


def to_row(table: Table, doc: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {"id": doc["_id"]} if "id" in table.columns else {}
    for c in _columns(table):
        value = doc.get(c.name)
        if c.name in FILES.get(table.name, ()):
            value = str(absolute(value)) if value else ""
        row[c.name] = null() if value is None else value  # a JSON column would otherwise store the text "null"
    return row


def _bson_type(column) -> list[str] | None:
    kind = column.type
    if isinstance(kind, JSON):
        return None  # any shape; the app checks these with its own models
    if isinstance(kind, Boolean):
        types = ["bool"]
    elif isinstance(kind, Integer):
        types = ["int", "long"]
    elif isinstance(kind, Float):
        types = ["double", "int", "long"]
    elif isinstance(kind, models.UTCDateTime):
        types = ["date"]
    else:
        types = ["string"]
    return types + (["null"] if column.nullable else [])


def validator(table: Table) -> dict[str, Any]:
    types = {c.name: _bson_type(c) for c in _columns(table)}
    return {
        "$jsonSchema": {
            "bsonType": "object",
            "required": ["_id", *(c.name for c in _columns(table) if not c.nullable)],
            "properties": {name: {"bsonType": t} for name, t in types.items() if t},
        }
    }


def indexes(table: Table) -> list[IndexModel]:
    out = {}
    for c in table.constraints:
        if isinstance(c, UniqueConstraint):
            out[tuple(x.name for x in c.columns)] = True
    for i in table.indexes:
        out.setdefault(tuple(x.name for x in i.columns), bool(i.unique))
    made = []
    for names, unique in sorted(out.items()):
        # An empty value never clashes with another in the local database. MongoDB needs to be told.
        optional = [table.columns[n] for n in names if unique and table.columns[n].nullable]
        only = {c.name: {"$type": [t for t in _bson_type(c) if t != "null"]} for c in optional}
        more = {"partialFilterExpression": only} if only else {}
        made.append(IndexModel([(n, 1) for n in names], name="_".join(names), unique=unique, **more))
    return made


def ensure(db: Database) -> None:
    """Create what is missing and bring the rules of existing collections up to date. Data is not touched."""
    there = {c["name"]: c.get("options", {}) for c in db.list_collections()}
    rules = {t.name: validator(t) for t in TABLES}
    rules |= {name: {"$jsonSchema": {"bsonType": "object", **body}} for name, body in _EXTRA.items()}
    for name, rule in rules.items():
        if name not in there:
            db.create_collection(name, validator=rule, validationLevel="strict", validationAction="error")
        elif there[name].get("validator") != rule:
            try:
                db.command("collMod", name, validator=rule, validationLevel="strict", validationAction="error")
            except OperationFailure as exc:
                if exc.code != 13:
                    raise
                # Atlas's "Read and write to any database" may create rules but not change them. The app checks its
                # own data as well, so it carries on with the earlier rules.
                log.info("the database user may not update the rules of %s", name)
    for t in TABLES:
        if wanted := indexes(t):
            db[t.name].create_indexes(wanted)
    db[VECTORS].create_indexes([IndexModel([("user_id", 1)], name="user_id")])
