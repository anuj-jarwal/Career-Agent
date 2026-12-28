"""Plugin job sources, shaped like the app's own."""

from __future__ import annotations

import logging
from functools import partial
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from ..llm.client import LLM
from ..net.fetch import FetchError
from ..security import credential
from ..sources.base import RawJob, SearchContext, parse_date
from ..sources.registry import Source
from ..text import html_to_text, parse_salary
from . import host, store
from .manifest import Plugin, SourceDef

log = logging.getLogger("career.plugins")
MAX_JOBS = 1000


class _Found(BaseModel):
    title: str
    company: str
    url: str
    description: str = ""
    location: str = ""
    posted_at: Any = None
    remote: bool = False
    apply_url: str = ""
    company_url: str = ""
    salary: str = ""


def _web(url: str) -> bool:
    return url.startswith(("https://", "http://"))


def _search(
    plugin: Plugin, definition: SourceDef, settings: dict[str, Any], user_id: int, api_key: str, ctx: SearchContext
) -> list[RawJob]:
    wanted = ("locations", "country", "work_modes", "max_age_days")
    query = {"titles": ctx.plan.titles, "keywords": ctx.plan.keywords, **{k: ctx.prefs.get(k) for k in wanted}}
    ai = partial(LLM, api_key) if plugin.manifest.access.ai else None
    try:
        rows = host.call(plugin, definition.function, query, settings, user_id=user_id, llm=ai).value
    except host.PluginError as exc:
        raise FetchError(str(exc)) from exc
    if not isinstance(rows, list):
        raise FetchError(f"{definition.label} must return a list of jobs.")
    jobs, bad = [], ""
    for row in rows[:MAX_JOBS]:
        try:
            r = _Found.model_validate(row)
        except ValidationError as exc:
            e = exc.errors()[0]
            bad = f"{'.'.join(map(str, e['loc']))}: {e['msg']}"
            continue
        if not _web(r.url):
            bad = "url: must start with https://"
            continue
        text = html_to_text(r.description)
        jobs.append(
            RawJob(
                source=definition.label,
                company=r.company,
                title=html_to_text(r.title),
                url=r.url,
                apply_url=r.apply_url if _web(r.apply_url) else "",
                description=text,
                location=r.location,
                posted_at=parse_date(r.posted_at),
                work_mode="remote" if r.remote else "",
                company_url=r.company_url if _web(r.company_url) else "",
                salary=parse_salary(f"{r.salary}\n{text}"),
            )
        )
    if rows and not jobs:
        raise FetchError(f"{definition.label} returned jobs the app cannot use. {bad}")
    if bad:
        log.warning("%s: some jobs were skipped (%s)", definition.label, bad)
    return jobs


def for_user(db: Session, user_id: int) -> list[Source]:
    """The job sources of every plugin that is on."""
    api_key = credential(db, user_id, "nvidia_api_key")
    return [
        Source(
            f"plugin:{p.id}:{s.id}",
            s.label,
            partial(_search, p, s, store.settings_of(db, user_id, p), user_id, api_key),
            note=s.note or f"From the plugin {p.manifest.name}",
        )
        for p in store.running(db, user_id)
        for s in p.manifest.sources
    ]
