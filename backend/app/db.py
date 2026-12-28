from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _make_engine():
    url = get_settings().db_url
    sqlite = url.startswith("sqlite")
    args = {"check_same_thread": False, "timeout": 30} if sqlite else {}
    engine = create_engine(url, connect_args=args, pool_pre_ping=True)
    if sqlite:

        @event.listens_for(engine, "connect")
        def _pragmas(conn, _record):
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

    return engine


engine = _make_engine()
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def init_db() -> None:
    from . import models  # noqa: F401  (registers the tables)

    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """create_all only makes new tables. Bring tables from an earlier version up to date, keeping their rows."""
    have = {t.name: {c["name"] for c in inspect(engine).get_columns(t.name)} for t in Base.metadata.sorted_tables}
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            for col in table.columns:
                if col.name in have[table.name]:
                    continue
                if not col.nullable:
                    raise RuntimeError(f"{table.name}.{col.name} must be nullable to be added to existing data")
                kind = col.type.compile(engine.dialect)
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {kind}'))


def get_db() -> Iterator[Session]:
    """Request-scoped session."""
    with SessionLocal() as db:
        yield db


@contextmanager
def session_scope() -> Iterator[Session]:
    """Commit on success, roll back on error. Used by background work."""
    with SessionLocal() as db:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
