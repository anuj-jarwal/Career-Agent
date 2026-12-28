"""Database operations shared by the workflow and the API."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .agents.discovery import FIRST_PARTY, Merged, fingerprint
from .config import get_settings
from .documents import render
from .events import STATUS_EVENTS, emit
from .models import JOB_STATUSES, Company, Document, Job, JobEvent, Preference, Profile, Resume, utcnow
from .schemas import Preferences, ProfileData
from .sources.base import RawJob
from .text import company_key, find_skills, infer_work_mode, parse_experience, parse_salary, salary_label

# Every search looks only for jobs posted in the last 24 hours, and the job lists show only those. Jobs the user has
# acted on (saved, shortlisted, applied to...) or has documents for stay in their own views whatever their age.
WINDOW = timedelta(hours=24)
WINDOW_WORDS = "in the last 24 hours"
ACTED = ("saved", "shortlisted", "pending", "applied", "interview", "rejected")


def recent():
    """Posted in the last 24 hours. A job whose source gives no date never counts as recent."""
    return Job.posted_at >= utcnow() - WINDOW


def is_recent(job: Job) -> bool:
    return bool(job.posted_at and job.posted_at >= utcnow() - WINDOW)


def shown(user_id: int) -> list[Any]:
    """The jobs the app lists for a user: the last 24 hours, plus the ones they acted on or have documents for."""
    with_documents = select(Document.job_id).where(Document.user_id == user_id)
    return [Job.user_id == user_id, recent() | Job.status.in_(ACTED) | Job.id.in_(with_documents)]


def current_profile(db: Session, user_id: int) -> Profile | None:
    return db.scalar(select(Profile).where(Profile.user_id == user_id).order_by(Profile.id.desc()).limit(1))


def current_resume(db: Session, user_id: int) -> Resume | None:
    return db.scalar(select(Resume).where(Resume.user_id == user_id).order_by(Resume.id.desc()).limit(1))


def load_prefs(db: Session, user_id: int) -> Preferences:
    row = db.get(Preference, user_id)
    return Preferences.model_validate(row.data if row else {})


def save_prefs(db: Session, user_id: int, prefs: Preferences) -> None:
    row = db.get(Preference, user_id)
    if row:
        row.data = prefs.model_dump()
    else:
        db.add(Preference(user_id=user_id, data=prefs.model_dump()))


def set_status(db: Session, job: Job, status: str, actor: str, note: str = "") -> None:
    if status not in JOB_STATUSES:
        raise ValueError(status)
    if job.status == status and not note:
        return
    db.add(JobEvent(job_id=job.id, actor=actor, from_status=job.status, to_status=status, note=note))
    changed = job.status != status
    job.status = status
    if actor == "user":
        job.status_locked = True
    if changed and status in STATUS_EVENTS and actor != "workflow":  # a workflow never sets off another one
        emit(db, job.user_id, STATUS_EVENTS[status], job)


def fill_details(job: Job) -> None:
    """Read experience, pay, work mode and skills out of the description."""
    text = job.description or ""
    if job.exp_min is None and job.exp_max is None:
        job.exp_min, job.exp_max = parse_experience(text)
    if not job.salary_min and not job.salary_max:
        job.salary_min, job.salary_max, job.salary_currency = parse_salary(text)
    job.salary_text = salary_label(job.salary_min, job.salary_max, job.salary_currency)
    job.work_mode = job.work_mode or infer_work_mode(job.location, job.title, text)
    job.skills = find_skills(text)[:30]
    job.needs_description = len(text) < 400


def upsert_job(db: Session, user_id: int, found: Merged) -> tuple[Job, bool]:
    """Add a job, or add what is new to one already known. Returns (job, is_new)."""
    raw = found.job
    key = fingerprint(raw)
    job = db.scalar(select(Job).where(Job.user_id == user_id, Job.fingerprint == key))
    if job:
        known = {s["source"] for s in job.sources}  # one link per site
        job.sources = [*job.sources, *[s for s in found.sources if s["source"] not in known]]
        if raw.posted_at and raw.source in FIRST_PARTY:
            job.posted_at = raw.posted_at
        elif not (job.posted_at and any(s["source"] in FIRST_PARTY for s in job.sources)):
            job.posted_at = max((d for d in (job.posted_at, raw.posted_at) if d), default=None)
        if len(raw.description) > len(job.description) and (job.needs_description or not raw.partial):
            job.description = raw.description
            job.contacts = None  # the longer text may name someone
            fill_details(job)
        return job, False
    low, high, currency = raw.salary
    job = Job(
        user_id=user_id,
        fingerprint=key,
        company=raw.company.strip()[:300],
        title=raw.title.strip()[:500],
        description=raw.description,
        location=raw.location[:500],
        work_mode=raw.work_mode,
        regions=[r for r in raw.regions if r][:20],
        salary_min=low,
        salary_max=high,
        salary_currency=(currency or "")[:8],
        exp_min=raw.exp_min,
        posted_at=raw.posted_at,
        apply_url=raw.apply_url or raw.url,
        company_url=raw.company_url,
        sources=found.sources,
        status="new",
    )
    fill_details(job)
    job.needs_description = job.needs_description or raw.partial
    job.company_id = db.scalar(
        select(Company.id).where(Company.user_id == user_id, Company.name_key == company_key(job.company))
    )
    db.add(job)
    db.flush()
    db.add(
        JobEvent(
            job_id=job.id,
            actor="agent",
            to_status="new",
            note=f"Found on {', '.join(dict.fromkeys(s['source'] for s in found.sources))}",
        )
    )
    emit(db, user_id, "job.found", job)
    return job, True


def add_manual_job(db: Session, user_id: int, raw: RawJob) -> tuple[Job, bool]:
    return upsert_job(db, user_id, Merged(raw, [{"source": raw.source, "url": raw.url}]))


# --- documents -------------------------------------------------------------------------------
def save_document(db: Session, job: Job, kind: str, content: dict[str, Any], report: dict[str, Any]) -> Document:
    if kind == "resume":
        pdf, docx = render.resume_pdf(content), render.resume_docx(content)
        report = report | {"ats": render.ats_check(pdf, content)}
    else:
        pdf, docx = render.letter_pdf(content), render.letter_docx(content)
    version = (
        db.scalar(select(func.max(Document.version)).where(Document.job_id == job.id, Document.kind == kind)) or 0
    ) + 1
    folder = get_settings().files_dir / str(job.user_id) / f"job-{job.id}"
    folder.mkdir(parents=True, exist_ok=True)
    base = folder / f"{kind}-v{version}"
    base.with_suffix(".pdf").write_bytes(pdf)
    base.with_suffix(".docx").write_bytes(docx)
    doc = Document(
        user_id=job.user_id,
        job_id=job.id,
        kind=kind,
        version=version,
        content=content,
        report=report,
        pdf_path=str(base.with_suffix(".pdf")),
        docx_path=str(base.with_suffix(".docx")),
    )
    db.add(doc)
    db.flush()
    return doc


def latest_document(db: Session, job_id: int, kind: str) -> Document | None:
    return db.scalar(
        select(Document)
        .where(Document.job_id == job_id, Document.kind == kind)
        .order_by(Document.version.desc())
        .limit(1)
    )


def download_name(doc: Document, ext: str) -> str:
    who = (doc.content.get("contact") or {}).get("name") or "Candidate"
    label = "Resume" if doc.kind == "resume" else "Cover Letter"
    return f"{re.sub(r'[^\w .-]+', '', f'{who} - {label} - {doc.job.company}')[:110].strip()}.{ext}"


def default_answers(prefs: Preferences, profile: ProfileData) -> list[dict[str, str]]:
    """Common form questions, answered only from what the user entered. Blanks stay blank."""
    rows = [
        ("Total years of experience", f"{profile.total_years:g}" if profile.total_years else ""),
        ("Current role", profile.current_role),
        ("Current location", profile.contact.location),
        ("Notice period", prefs.notice_period),
        ("Expected salary", prefs.expected_salary),
        ("Current salary", prefs.current_salary),
        ("Work authorisation", prefs.work_authorization),
        ("Willing to relocate", "Yes" if prefs.open_to_relocate else ""),
        ("LinkedIn", next((u for u in profile.contact.links if "linkedin.com" in u), "")),
        ("Portfolio or GitHub", next((u for u in profile.contact.links if "linkedin.com" not in u), "")),
    ]
    return [{"question": q, "answer": a} for q, a in rows]


_ASKED = (
    (
        "expected pay",
        r"expected (?:pay|salary|ctc|compensation)|salary expectation|\bectc\b",
        "expected_salary",
        "Expected salary",
    ),
    ("current pay", r"current (?:pay|salary|ctc|compensation)", "current_salary", "Current salary"),
    ("notice period", r"notice period|how soon|earliest (?:start|joining)", "notice_period", "Notice period"),
    (
        "work authorisation",
        r"work (?:authori[sz]ation|permit|visa)|visa status",
        "work_authorization",
        "Work authorisation",
    ),
)


def requested_details(text: str, prefs: Preferences) -> tuple[list[str], list[str]]:
    """Details the post asks applicants to send: (lines ready to add to the email, names of ones still missing)."""
    lines, missing = [], []
    for name, pattern, field, label in _ASKED:
        if re.search(pattern, text, re.I):
            value = getattr(prefs, field).strip()
            if value:
                lines.append(f"{label}: {value}")
            else:
                missing.append(name)
    for name, pattern in (
        ("a link to your GitHub", r"\bgithub\b"),
        ("a portfolio or live project", r"portfolio|live (?:\w+ )?project|work samples?"),
    ):
        if re.search(pattern, text, re.I):
            missing.append(name)
    return lines, missing
