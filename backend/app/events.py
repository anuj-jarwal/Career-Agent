"""Things that happen in the app and can start a workflow.

`emit` only writes a queued row in the caller's own transaction, so an event is never announced for work that was
rolled back. `automation.py` picks the rows up and does the work.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Automation, AutomationRun, Job

# event -> (words for "When ...", whether it is about one job)
EVENTS: dict[str, tuple[str, bool]] = {
    "job.found": ("a new job is found", True),
    "job.scored": ("a job is compared with my resume", True),
    "job.shortlisted": ("a job is shortlisted", True),
    "application.ready": ("an application is ready for my approval", True),
    "application.submitted": ("I apply for a job", True),
    "job.interview": ("I am invited to an interview", True),
    "job.rejected": ("I am turned down for a job", True),
    "search.finished": ("a job search finishes", False),
}
STATUS_EVENTS = {
    "shortlisted": "job.shortlisted",
    "pending": "application.ready",
    "applied": "application.submitted",
    "interview": "job.interview",
    "rejected": "job.rejected",
}


def fits(conditions: dict[str, Any], job: Job | None) -> bool:
    if job is None:
        return True
    low = conditions.get("min_match")
    if low and (job.match_score or 0) < low:
        return False
    words = [w for w in conditions.get("title_words") or [] if w.strip()]
    return not words or any(re.search(rf"(?<!\w){re.escape(w.strip())}(?!\w)", job.title, re.I) for w in words)


def emit(db: Session, user_id: int, event: str, job: Job | None = None, key: str = "", **context: Any) -> int:
    """Queue every workflow that waits for this event. Returns how many."""
    made = 0
    key = key or f"{event}:{job.id if job else ''}"
    rules = db.scalars(
        select(Automation).where(
            Automation.user_id == user_id, Automation.enabled.is_(True), Automation.trigger == event
        )
    )
    for rule in list(rules):
        known = select(AutomationRun.id).where(AutomationRun.automation_id == rule.id, AutomationRun.event_key == key)
        if not fits(rule.conditions, job) or db.scalar(known):
            continue
        db.add(
            AutomationRun(
                user_id=user_id,
                automation_id=rule.id,
                job_id=job.id if job else None,
                event_key=key,
                name=rule.name,
                trigger=event,
                context=context,
                steps=[{**s, "state": "waiting"} for s in rule.steps],
            )
        )
        made += 1
    return made
