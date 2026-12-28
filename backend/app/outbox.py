"""The approval gate for outgoing email.

`send()` is the only function in the app that sends anything. It refuses unless the user approved this exact
content: approval stores a hash of the recipient, subject, body and attachments, and any later change voids it.
"""

from __future__ import annotations

import hashlib
import json
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

import httpx
from sqlalchemy import update
from sqlalchemy.orm import Session

from .integrations import oauth
from .integrations.gmail import Gmail, GmailError
from .models import Application, Document, Job, Message, utcnow
from .security import audit
from .services import download_name, set_status
from .text import EMAIL_RE


class OutboxError(RuntimeError):
    """Shown to the user as written."""


def _documents(db: Session, msg: Message) -> list[Document]:
    docs = []
    for doc_id in msg.attachment_ids:
        doc = db.get(Document, doc_id)
        if not doc or doc.user_id != msg.user_id or doc.job_id != msg.application.job_id:
            raise OutboxError("An attachment is missing. Create the documents again.")
        docs.append(doc)
    return docs


def content_hash(db: Session, msg: Message) -> str:
    files = []
    for doc in _documents(db, msg):
        path = Path(doc.pdf_path)
        if not path.exists():
            raise OutboxError("An attached file is missing. Create the documents again.")
        files.append([doc.id, hashlib.sha256(path.read_bytes()).hexdigest()])
    body = json.dumps([msg.to_email, msg.subject, msg.body, files], ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def approve(db: Session, msg: Message) -> None:
    if msg.state not in ("draft", "failed", "uncertain"):
        raise OutboxError("This email has already been dealt with.")
    if not EMAIL_RE.fullmatch(msg.to_email or ""):
        raise OutboxError("Add a valid recipient first.")
    if not msg.subject.strip() or not msg.body.strip():
        raise OutboxError("The subject and message cannot be empty.")
    msg.approved_hash, msg.approved_at, msg.state, msg.error = content_hash(db, msg), utcnow(), "approved", ""
    audit(db, msg.user_id, "email.approved", f"message:{msg.id}", to=msg.to_email, sha256=msg.approved_hash)


def revoke(msg: Message) -> None:
    msg.approved_hash, msg.approved_at = "", None
    if msg.state in ("approved", "failed", "uncertain"):
        msg.state = "draft"


def build_mime(db: Session, msg: Message, sender: str = "") -> EmailMessage:
    mail = EmailMessage()
    if sender:
        mail["From"] = sender
    if msg.to_email:
        mail["To"] = msg.to_email
    mail["Subject"] = " ".join(msg.subject.split())
    msg.rfc_message_id = msg.rfc_message_id or make_msgid(domain="career-agent.local")
    mail["Message-ID"] = msg.rfc_message_id
    earlier = next(
        (m for m in msg.application.messages if m.state == "sent" and m.id != msg.id and m.rfc_message_id), None
    )
    if msg.kind == "follow_up" and earlier:
        mail["In-Reply-To"] = mail["References"] = earlier.rfc_message_id
    mail.set_content(msg.body)
    for doc in _documents(db, msg):
        mail.add_attachment(
            Path(doc.pdf_path).read_bytes(), maintype="application", subtype="pdf", filename=download_name(doc, "pdf")
        )
    return mail


def send(db: Session, msg: Message, http: httpx.Client) -> None:
    if msg.state != "approved" or not msg.approved_hash:
        raise OutboxError("Approve this email before it is sent.")
    if content_hash(db, msg) != msg.approved_hash:
        revoke(msg)
        db.commit()
        raise OutboxError("The email changed after you approved it. Review it and approve it again.")
    try:
        token = oauth.access_token(db, msg.user_id, "google", http)
    except oauth.OAuthError as exc:
        raise OutboxError(str(exc)) from exc
    mime = build_mime(db, msg).as_bytes()
    thread = (
        next((m.thread_id for m in msg.application.messages if m.state == "sent" and m.thread_id), "")
        if msg.kind == "follow_up"
        else ""
    )

    # Claim the message first, so a double click or a second tab cannot send it twice.
    claimed = db.execute(
        update(Message)
        .where(Message.id == msg.id, Message.state == "approved")
        .values(state="sending", rfc_message_id=msg.rfc_message_id)
    )
    db.commit()
    if claimed.rowcount != 1:
        raise OutboxError("This email is already being sent.")
    db.refresh(msg)
    try:
        result = Gmail(http, token).send(mime, thread)
    except GmailError as exc:
        msg.state, msg.error, msg.approved_hash = ("uncertain" if exc.sent_unknown else "failed"), str(exc), ""
        audit(db, msg.user_id, "email.failed", f"message:{msg.id}", to=msg.to_email, error=str(exc))
        db.commit()
        raise OutboxError(str(exc)) from exc
    msg.gmail_id, msg.thread_id = result.get("id", ""), result.get("threadId", "")
    try:  # Gmail may assign its own Message-ID, which replies and follow-ups refer to
        msg.rfc_message_id = Gmail(http, token).message(msg.gmail_id)["message_id"] or msg.rfc_message_id
    except GmailError:
        pass
    mark_sent(db, msg, "Sent through Gmail")


def mark_sent(db: Session, msg: Message, note: str) -> None:
    msg.state, msg.sent_at, msg.error = "sent", utcnow(), ""
    audit(db, msg.user_id, "email.sent", f"message:{msg.id}", to=msg.to_email, kind=msg.kind, how=note)
    if msg.kind == "application":
        submitted(db, msg.application, f"Application emailed{f' to {msg.to_email}' if msg.to_email else ''}. {note}.")
    db.commit()


def submitted(db: Session, app: Application, note: str) -> None:
    app.state, app.submitted_at = "submitted", app.submitted_at or utcnow()
    job = db.get(Job, app.job_id)
    if job and job.status not in ("interview", "rejected"):
        set_status(db, job, "applied", "user", note)
