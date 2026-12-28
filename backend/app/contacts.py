"""Looks up who an employer is and how to reach it, and saves it for that employer's jobs."""

from __future__ import annotations

from datetime import timedelta

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import outbox
from .agents import research
from .llm.client import LLM
from .models import Company, Job, utcnow
from .net.fetch import SafeFetcher
from .security import credential
from .text import company_key

FRESH = timedelta(days=30)
RETRY = timedelta(days=3)  # an employer whose site was not found is looked for again sooner


def known_company(db: Session, job: Job) -> Company | None:
    return db.scalar(
        select(Company).where(Company.user_id == job.user_id, Company.name_key == company_key(job.company))
    )


def is_fresh(row: Company | None, full: bool) -> bool:
    if not row or not row.researched_at:
        return False
    if row.researched_at < utcnow() - (FRESH if row.data.get("website") else RETRY):
        return False
    return not full or row.data.get("depth", "full") == "full"


def look_up(
    db: Session,
    jobs: list[Job],
    llm: LLM,
    http: httpx.Client,
    fetcher: SafeFetcher,
    *,
    full: bool,
    again: bool = False,
) -> Company:
    """All `jobs` are from one employer. A quick look reads its site without the model; a full one also sums it up."""
    first, row = jobs[0], known_company(db, jobs[0])
    fresh = None
    if again or not is_fresh(row, full):
        contact = credential(db, first.user_id, "wikimedia_contact")
        fresh = research.research_company(llm if full else None, http, fetcher, first, contact)
    website = (fresh or row.data)["website"]
    posts = {}
    for j in jobs:
        if fresh and full and j is first:
            mine = [e for e in fresh["emails"] if e["found_in"] == "job post"]
            posts[j.id] = {"emails": mine, "people": fresh["people"], "instructions": fresh["instructions"]}
        elif again or j.contacts is None:
            posts[j.id] = research.read_post(llm, j, website)
    # Everything slow is done. Write in one go, so the database is not held while pages load.
    if fresh:
        row = row or known_company(db, first)  # someone else may have looked in the meantime
        if not row:
            row = Company(user_id=first.user_id, name_key=company_key(first.company), name=first.company)
            db.add(row)
        row.data, row.researched_at = fresh, utcnow()
        db.flush()
    for j in jobs:
        j.company_info = row
        if j.id in posts:
            j.contacts = posts[j.id]
    unlinked = select(Job.id, Job.company).where(Job.user_id == first.user_id, Job.company_id.is_(None))
    same = [i for i, name in db.execute(unlinked) if company_key(name) == row.name_key]
    db.execute(update(Job).where(Job.id.in_(same)).values(company_id=row.id))
    return row


def update_application(job: Job) -> None:
    """Carry newly found facts into an application that has not been sent yet."""
    app = job.application
    if not app or app.state == "submitted":
        return
    guide = research.application_guide(job, job.company_info.data if job.company_info else {})
    app.guide = guide | {"still_needed": app.guide.get("still_needed", [])}
    if app.state == "pending":
        app.channel = guide["recommended"]
    for m in app.messages:
        if guide["email"] and m.kind == "application" and m.state in ("draft", "failed") and not m.to_email:
            m.to_email, m.to_evidence = guide["email"]["email"], guide["email"]
            outbox.revoke(m)
