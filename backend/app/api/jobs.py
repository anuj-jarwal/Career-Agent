"""Jobs, documents, applications and outgoing messages."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .. import contacts, outbox
from ..agents import research
from ..agents.discovery import job_from_page
from ..db import get_db
from ..models import Application, AutomationRun, Document, Job, Message, Reply, Run, User, utcnow
from ..mongo import meaning
from ..mongo.connection import explain
from ..mongo.mirror import mirror
from ..net.fetch import BlockedPortal, FetchError, SafeFetcher, host_of
from ..security import audit, current_user
from ..services import (
    add_manual_job,
    current_profile,
    download_name,
    fill_details,
    is_recent,
    recent,
    save_document,
    set_status,
    shown,
)
from ..sources.base import RawJob, found_on
from ..text import EMAIL_RE, html_to_text, squeeze
from ..workflow.engine import active_run, create_run
from .deps import http_client, owned, user_llm
from .plugins import run_view as workflow_run_view

router = APIRouter(prefix="/api", tags=["jobs"])


# --- shaping ---------------------------------------------------------------------------------
def _newest(docs: list[Document], kind: str) -> Document | None:
    return max((d for d in docs if d.kind == kind), key=lambda d: d.version, default=None)


def job_row(job: Job) -> dict[str, Any]:
    resume, letter = _newest(job.documents, "resume"), _newest(job.documents, "cover_letter")
    return {
        "id": job.id,
        "company": job.company,
        "title": job.title,
        "location": job.location,
        "work_mode": job.work_mode,
        "salary": job.salary_text,
        "match_score": job.match_score,
        "status": job.status,
        "apply_url": job.apply_url,
        "sources": job.sources,
        "found_on": found_on(job.sources),
        "posted_at": job.posted_at,
        "recent": is_recent(job),
        "discovered_at": job.discovered_at,
        "needs_description": job.needs_description,
        "resume_id": resume.id if resume else None,
        "cover_letter_id": letter.id if letter else None,
        "verdict": (job.match or {}).get("verdict", ""),
        "contact": research.contact_card(job, job.company_info.data if job.company_info else None),
    }


def doc_view(doc: Document | None) -> dict[str, Any] | None:
    return doc and {
        "id": doc.id,
        "version": doc.version,
        "content": doc.content,
        "report": doc.report,
        "created_at": doc.created_at,
    }


def message_view(db: Session, m: Message) -> dict[str, Any]:
    try:
        digest, problem = outbox.content_hash(db, m), ""
    except outbox.OutboxError as exc:
        digest, problem = "", str(exc)
    docs = [d for d in (db.get(Document, i) for i in m.attachment_ids) if d]
    job = m.application.job
    return {
        "id": m.id,
        "job_id": job.id,
        "job_title": job.title,
        "company": job.company,
        "kind": m.kind,
        "to_email": m.to_email,
        "evidence": m.to_evidence,
        "subject": m.subject,
        "body": m.body,
        "state": m.state,
        "error": m.error or problem,
        "sent_at": m.sent_at,
        "hash": digest,
        "attachments": [{"id": d.id, "name": download_name(d, "pdf")} for d in docs],
    }


def reply_view(r: Reply) -> dict[str, Any]:
    return {
        k: getattr(r, k) for k in ("id", "sender", "subject", "body", "received_at", "category", "summary", "evidence")
    }


def application_view(db: Session, app: Application | None) -> dict[str, Any] | None:
    return app and {
        "id": app.id,
        "channel": app.channel,
        "guide": app.guide,
        "answers": app.answers,
        "state": app.state,
        "approved_at": app.approved_at,
        "submitted_at": app.submitted_at,
        "messages": [message_view(db, m) for m in app.messages],
        "replies": [reply_view(r) for r in app.replies],
    }


# --- jobs ------------------------------------------------------------------------------------
@router.get("/jobs")
def list_jobs(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Jobs posted in the last 24 hours, plus the ones the user acted on whatever their age. A job whose source
    gives no date is never passed off as recent."""
    rows = db.scalars(
        select(Job)
        .where(*shown(user.id))
        .options(selectinload(Job.documents), selectinload(Job.company_info))
        .order_by(Job.match_score.desc().nulls_last(), Job.id.desc())
        .limit(3000)
    )
    done = select(Run).where(Run.user_id == user.id, Run.status.in_(("completed", "awaiting_approval")))
    runs = db.scalars(done.order_by(Run.id.desc()).limit(50))
    last = next((r for r in runs if r.context.get("kind") == "full"), None)
    return {
        "jobs": [job_row(j) for j in rows],
        "recent": db.scalar(select(func.count(Job.id)).where(Job.user_id == user.id, recent())),
        "last_search": {"at": last.finished_at} if last else None,
    }


@router.get("/jobs/meaning")
def search_by_meaning(
    q: str = Query(min_length=3, max_length=300),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Job ids that fit a description in plain words, best first, among the jobs the list shows."""
    ids = list(db.scalars(select(Job.id).where(*shown(user.id))))
    if mirror.db is None:
        raise HTTPException(503, "Search by meaning needs the MongoDB connection, which is not available right now.")
    try:
        return {"ids": meaning.search(mirror.db, ids, user.id, q)}
    except meaning.ModelProblem as exc:
        raise HTTPException(
            429 if exc.limit else 502, f"{exc} Try again in a minute." if exc.limit else str(exc)
        ) from exc
    except PyMongoError as exc:
        raise HTTPException(502, explain(exc)) from exc


@router.get("/jobs/{job_id}")
def get_job(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    job = owned(db, Job, job_id, user)
    return job_row(job) | {
        "description": job.description,
        "match": job.match,
        "skills": job.skills,
        "company_info": job.company_info.data if job.company_info else None,
        "outreach": job.outreach,
        "resume": doc_view(_newest(job.documents, "resume")),
        "cover_letter": doc_view(_newest(job.documents, "cover_letter")),
        "application": application_view(db, job.application),
        "events": [
            {"at": e.at, "actor": e.actor, "from": e.from_status, "to": e.to_status, "note": e.note} for e in job.events
        ],
    }


@router.post("/jobs/{job_id}/contacts")
def find_contacts(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Read the employer's own site and this post for published contact details now."""
    job = owned(db, Job, job_id, user)
    llm, fetcher = user_llm(db, user), SafeFetcher()
    try:
        with http_client() as http:
            contacts.look_up(db, [job], llm, http, fetcher, full=True, again=job.contacts is not None)
    finally:
        fetcher.close()
        llm.close()
    contacts.update_application(job)
    audit(db, user.id, "contacts.checked", f"job:{job.id}")
    db.commit()
    return job_row(job)


class StatusBody(BaseModel):
    status: Literal["new", "saved", "shortlisted", "pending", "applied", "interview", "rejected", "dismissed"]
    note: str = Field("", max_length=500)


@router.patch("/jobs/{job_id}")
def change_status(
    job_id: int, body: StatusBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    job = owned(db, Job, job_id, user)
    if body.status == "applied" and job.application and job.application.state != "submitted":
        outbox.submitted(db, job.application, body.note or "Marked as applied by you")
    else:
        set_status(db, job, body.status, "user", body.note)
    audit(db, user.id, "job.status", f"job:{job.id}", status=body.status)
    db.commit()
    return job_row(job)


class ImportBody(BaseModel):
    url: str = Field("", max_length=2000)
    company: str = Field("", max_length=300)
    title: str = Field("", max_length=300)
    location: str = Field("", max_length=300)
    description: str = Field("", max_length=60000)


@router.post("/jobs/import")
def import_job(body: ImportBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Add a job from a link, or from text the user copied off a portal that blocks automation."""
    url, text = body.url.strip(), squeeze(html_to_text(body.description))
    if url and not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    raw: RawJob | None = None
    if url and len(text) < 200:
        fetcher = SafeFetcher()
        try:
            raw = job_from_page(url, fetcher)
        except BlockedPortal as exc:
            raise HTTPException(
                422,
                f"{host_of(url)} does not allow apps to read its pages. Open the job there, copy the description, and paste it below.",
            ) from exc
        except FetchError as exc:
            raise HTTPException(422, f"The page could not be read. {exc} Paste the job description below.") from exc
        finally:
            fetcher.close()
        if not raw:
            raise HTTPException(
                422, "The job details could not be read from that page. Paste the job description below."
            )
        raw.company, raw.title, raw.location = (
            body.company or raw.company,
            body.title or raw.title,
            body.location or raw.location,
        )
    if not raw:
        if len(text) < 200:
            raise HTTPException(422, "Paste the full job description. It needs at least a few sentences.")
        portal = host_of(url) if url else ""
        raw = RawJob(
            source=f"{portal} (added by you)" if portal else "Added by you",
            company=body.company,
            title=body.title,
            location=body.location,
            url=url,
            description=text,
        )
    if not raw.company.strip() or not raw.title.strip():
        raise HTTPException(422, "Add the company name and job title.")
    raw.url = raw.url or "https://"
    job, new = add_manual_job(db, user.id, raw)
    if raw.url == "https://":
        job.apply_url, job.sources = "", [{"source": raw.source, "url": ""}]
    if len(raw.description) >= len(job.description):
        job.description = raw.description
        fill_details(job)
    if job.status in ("new", "dismissed"):
        set_status(db, job, "saved", "user", "Added by you")
    audit(db, user.id, "job.imported", f"job:{job.id}")
    db.commit()
    return {"id": job.id, "new": new}


class DescriptionBody(BaseModel):
    description: str = Field(min_length=200, max_length=60000)


@router.put("/jobs/{job_id}/description")
def set_description(
    job_id: int, body: DescriptionBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    job = owned(db, Job, job_id, user)
    job.description = squeeze(html_to_text(body.description))
    job.exp_min = job.exp_max = job.salary_min = job.salary_max = None
    job.match, job.match_score, job.contacts = None, None, None
    fill_details(job)
    if job.needs_description:
        raise HTTPException(422, "That looks too short to be a full job description.")
    db.commit()
    return job_row(job)


class PrepareBody(BaseModel):
    redo: list[Literal["resume", "cover_letter", "email"]] = []


@router.post("/jobs/{job_id}/prepare")
def prepare(job_id: int, body: PrepareBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Research, tailor and draft for one job now."""
    job = owned(db, Job, job_id, user)
    if job.needs_description:
        raise HTTPException(422, "Paste the full job description first.")
    if not current_profile(db, user.id):
        raise HTTPException(422, "Upload your resume first.")
    if active_run(db, user.id):
        raise HTTPException(409, "The agent is already working. Try again when it finishes.")
    return {"run_id": create_run(db, user.id, "prepare", "manual", job_ids=[job.id], redo=body.redo).id}


# --- documents -------------------------------------------------------------------------------
@router.get("/documents/{doc_id}/{fmt}")
def download(
    doc_id: int,
    fmt: Literal["pdf", "docx"],
    inline: bool = False,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    doc = owned(db, Document, doc_id, user)
    kind = (
        "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return FileResponse(
        doc.pdf_path if fmt == "pdf" else doc.docx_path,
        media_type=kind,
        filename=download_name(doc, fmt),
        content_disposition_type="inline" if inline and fmt == "pdf" else "attachment",
    )


def _use_document(db: Session, doc: Document) -> None:
    """Point unsent drafts at the new version. An approval given for the old one no longer holds."""
    app = doc.job.application
    if not app:
        return
    old = app.resume_doc_id if doc.kind == "resume" else app.cover_doc_id
    if doc.kind == "resume":
        app.resume_doc_id = doc.id
    else:
        app.cover_doc_id = doc.id
    for m in app.messages:
        if m.state in ("draft", "approved", "failed") and m.kind == "application":
            m.attachment_ids = [doc.id if i == old else i for i in m.attachment_ids]
            outbox.revoke(m)


class LetterBody(BaseModel):
    greeting: str = Field(max_length=200)
    paragraphs: list[str] = Field(min_length=1, max_length=12)


@router.put("/documents/{doc_id}/letter")
def edit_letter(
    doc_id: int, body: LetterBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    doc = owned(db, Document, doc_id, user)
    if doc.kind != "cover_letter":
        raise HTTPException(422, "This is not a cover letter.")
    content = doc.content | {
        "greeting": body.greeting,
        "paragraphs": [p.strip()[:4000] for p in body.paragraphs if p.strip()],
    }
    new = save_document(db, doc.job, "cover_letter", content, doc.report | {"edited": True})
    _use_document(db, new)
    db.commit()
    return doc_view(new)


class RestoreBody(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=200)


@router.post("/documents/{doc_id}/restore")
def restore_lines(
    doc_id: int, body: RestoreBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    """Put chosen resume lines back to the user's own wording."""
    doc = owned(db, Document, doc_id, user)
    if doc.kind != "resume":
        raise HTTPException(422, "This is not a resume.")
    chosen = {c["id"]: c for c in doc.report.get("changes", []) if c["id"] in body.ids and c["state"] == "rewritten"}
    swap = {c["after"]: c["before"] for c in chosen.values()}

    def back(value: Any) -> Any:
        if isinstance(value, str):
            return swap.get(value, value)
        if isinstance(value, list):
            return [back(v) for v in value]
        if isinstance(value, dict):
            return {k: back(v) for k, v in value.items()}
        return value

    content = doc.content | {k: back(doc.content[k]) for k in ("summary", "experience", "projects")}
    changes = [
        c | ({"after": c["before"], "state": "kept", "reason": "restored by you"} if c["id"] in chosen else {})
        for c in doc.report.get("changes", [])
    ]
    new = save_document(db, doc.job, "resume", content, doc.report | {"changes": changes})
    _use_document(db, new)
    db.commit()
    return doc_view(new)


# --- applications ----------------------------------------------------------------------------
@router.get("/approvals")
def approvals(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    jobs = db.scalars(
        select(Job)
        .join(Application)
        .where(Job.user_id == user.id, Job.status == "pending", Application.state.in_(("pending", "approved")))
        .options(selectinload(Job.documents))
        .order_by(Job.match_score.desc())
    )
    follow = db.scalars(
        select(Message).where(
            Message.user_id == user.id, Message.kind == "follow_up", Message.state.in_(("draft", "failed", "uncertain"))
        )
    )
    steps = db.scalars(
        select(AutomationRun)
        .where(AutomationRun.user_id == user.id, AutomationRun.state == "waiting")
        .order_by(AutomationRun.id)
    )
    return {
        "applications": [job_row(j) | {"application": application_view(db, j.application)} for j in jobs],
        "follow_ups": [message_view(db, m) for m in follow],
        "steps": [workflow_run_view(r) for r in steps],
    }


class Answer(BaseModel):
    question: str = Field(max_length=300)
    answer: str = Field(max_length=3000)


class AnswersBody(BaseModel):
    answers: list[Answer] = Field(max_length=60)


@router.put("/applications/{app_id}/answers")
def save_answers(
    app_id: int, body: AnswersBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    app = owned(db, Application, app_id, user)
    app.answers = [a.model_dump() for a in body.answers]
    db.commit()
    return {"ok": True}


class DecisionBody(BaseModel):
    action: Literal["approve", "submitted", "decline"]


@router.post("/applications/{app_id}/decision")
def decide(app_id: int, body: DecisionBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Portal applications: the user approves the package, submits it on the employer's site, then confirms."""
    app = owned(db, Application, app_id, user)
    if app.state == "submitted":
        raise HTTPException(409, "This application was already submitted.")
    if body.action == "approve":
        app.state, app.approved_at = "approved", utcnow()
    elif body.action == "submitted":
        outbox.submitted(db, app, f"Submitted by you on {app.guide.get('host') or 'the employer site'}")
    else:
        app.state = "declined"
        for m in app.messages:
            if m.state in ("draft", "approved", "failed"):
                m.state, m.approved_hash = "declined", ""
        set_status(db, app.job, "dismissed", "user", "You decided not to apply")
    audit(db, user.id, f"application.{body.action}", f"job:{app.job_id}")
    db.commit()
    return application_view(db, app)


# --- messages --------------------------------------------------------------------------------
class MessageBody(BaseModel):
    to_email: str = Field(max_length=320)
    subject: str = Field(max_length=300)
    body: str = Field(max_length=20000)


def _editable(m: Message) -> None:
    if m.state in ("sent", "sending", "declined"):
        raise HTTPException(409, "This email can no longer be changed.")


@router.put("/messages/{message_id}")
def edit_message(
    message_id: int, body: MessageBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    m = owned(db, Message, message_id, user)
    _editable(m)
    to = body.to_email.strip().lower()
    if to != m.to_email.lower():
        if not EMAIL_RE.fullmatch(to):
            raise HTTPException(422, "That does not look like an email address. Check it for typing mistakes.")
        domain = to.split("@")[1]
        if research.accepts_mail(domain) is False:
            raise HTTPException(422, f"{domain} does not accept email. Check the address for typing mistakes.")
        m.to_evidence = {"email": to, "found_in": "entered by you", "verified": False, "url": "", "quote": ""}
    m.to_email, m.subject, m.body = to, " ".join(body.subject.split()), body.body.strip()
    outbox.revoke(m)
    db.commit()
    return message_view(db, m)


class SendBody(BaseModel):
    hash: str = Field(min_length=64, max_length=64)


@router.post("/messages/{message_id}/send")
def approve_and_send(
    message_id: int, body: SendBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    """The user's explicit approval. The hash proves they are approving the version on their screen."""
    m = owned(db, Message, message_id, user)
    try:
        if outbox.content_hash(db, m) != body.hash:
            raise HTTPException(409, "This email changed since you opened it. Review the latest version.")
        outbox.approve(db, m)
        db.commit()
        with http_client() as http:
            outbox.send(db, m, http)
    except outbox.OutboxError as exc:
        raise HTTPException(409, str(exc)) from exc
    return message_view(db, m)


@router.post("/messages/{message_id}/mark-sent")
def mark_sent(message_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    m = owned(db, Message, message_id, user)
    _editable(m)
    outbox.mark_sent(db, m, "You confirmed you sent it yourself")
    return message_view(db, m)


@router.post("/messages/{message_id}/decline")
def decline_message(message_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    m = owned(db, Message, message_id, user)
    _editable(m)
    m.state, m.approved_hash = "declined", ""
    audit(db, user.id, "email.declined", f"message:{m.id}")
    db.commit()
    return message_view(db, m)


@router.get("/messages/{message_id}/eml")
def as_eml(message_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    """The draft as a file that Outlook, Thunderbird or Apple Mail opens ready to send."""
    m = owned(db, Message, message_id, user)
    try:
        mail = outbox.build_mime(db, m)
    except outbox.OutboxError as exc:
        raise HTTPException(409, str(exc)) from exc
    mail["X-Unsent"] = "1"
    return Response(
        mail.as_bytes(),
        media_type="message/rfc822",
        headers={"Content-Disposition": f'attachment; filename="application-{m.id}.eml"'},
    )


@router.get("/inbox")
def inbox_view(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    """Conversations, newest first: what was sent and what came back."""
    out = []
    for app in db.scalars(select(Application).where(Application.user_id == user.id)):
        sent = [m for m in app.messages if m.state == "sent"]
        if not sent and not app.replies:
            continue
        last = max([m.sent_at for m in sent] + [r.received_at for r in app.replies])
        out.append(
            {
                "job_id": app.job_id,
                "title": app.job.title,
                "company": app.job.company,
                "status": app.job.status,
                "last": last,
                "sent": [
                    {
                        "id": m.id,
                        "kind": m.kind,
                        "to": m.to_email,
                        "subject": m.subject,
                        "body": m.body,
                        "at": m.sent_at,
                    }
                    for m in sent
                ],
                "replies": [reply_view(r) for r in app.replies],
            }
        )
    return sorted(out, key=lambda x: x["last"], reverse=True)
