"""Nothing leaves without approval of exactly what is sent, and never twice."""

import base64
import time
from email import message_from_bytes, policy

import httpx
import pytest

from app import outbox
from app.db import SessionLocal, session_scope
from app.models import Application, Document, Job, Message
from app.security import put_secret
from app.services import save_document


class FakeGmail:
    def __init__(self, status=200):
        self.sent, self.status = [], status
        self.http = httpx.Client(transport=httpx.MockTransport(self.reply))

    def reply(self, request):
        if request.url.path.endswith("/messages/send"):
            import json

            self.sent.append(base64.urlsafe_b64decode(json.loads(request.content)["raw"]))
            if self.status == "drop":
                raise httpx.ReadTimeout("gone")
            return httpx.Response(self.status, json={"id": "g1", "threadId": "t1", "error": {"message": "no"}})
        return httpx.Response(
            200, json={"id": "g1", "payload": {"headers": [{"name": "Message-ID", "value": "<real@mail>"}]}}
        )


@pytest.fixture
def message(candidate, make_job, profile):
    job_id = make_job(candidate, status="pending")
    with session_scope() as db:
        job = db.get(Job, job_id)
        letter = {
            "contact": profile.contact.model_dump(),
            "company": "Acme",
            "job_title": "Engineer",
            "date": "1 January 2027",
            "greeting": "Dear team,",
            "paragraphs": ["Hello."],
        }
        doc = save_document(db, job, "cover_letter", letter, {})
        app = Application(user_id=candidate, job_id=job_id, channel="email", cover_doc_id=doc.id)
        db.add(app)
        db.flush()
        m = Message(
            user_id=candidate,
            application_id=app.id,
            kind="application",
            to_email="careers@acme.example",
            subject="Application",
            body="Hello",
            attachment_ids=[doc.id],
        )
        db.add(m)
        put_secret(db, candidate, "google_token", {"access": "tok", "refresh": "r", "expires": time.time() + 999})
        db.flush()
        return m.id


def test_unapproved_email_is_refused(message):
    g = FakeGmail()
    with SessionLocal() as db, pytest.raises(outbox.OutboxError, match="Approve"):
        outbox.send(db, db.get(Message, message), g.http)
    assert g.sent == []


def test_approved_email_is_sent_once_with_its_attachment(message):
    g = FakeGmail()
    with SessionLocal() as db:
        m = db.get(Message, message)
        outbox.approve(db, m)
        outbox.send(db, m, g.http)
        with pytest.raises(outbox.OutboxError):
            outbox.send(db, m, g.http)
        with pytest.raises(outbox.OutboxError):
            outbox.approve(db, m)
        assert (
            m.state == "sent"
            and m.thread_id == "t1"
            and m.rfc_message_id == "<real@mail>"
            and m.application.job.status == "applied"
        )
    assert len(g.sent) == 1
    mail = message_from_bytes(g.sent[0], policy=policy.default)
    files = list(mail.iter_attachments())
    assert mail["To"] == "careers@acme.example" and len(files) == 1 and files[0].get_content().startswith(b"%PDF")


@pytest.mark.parametrize("change", ["to_email", "subject", "body", "file"])
def test_any_change_after_approval_blocks_sending(message, change):
    g = FakeGmail()
    with SessionLocal() as db:
        m = db.get(Message, message)
        outbox.approve(db, m)
        if change == "file":
            from pathlib import Path

            path = Path(db.get(Document, m.attachment_ids[0]).pdf_path)
            path.write_bytes(path.read_bytes() + b"x")
        else:
            setattr(m, change, "other@acme.example")
        db.commit()
        with pytest.raises(outbox.OutboxError, match="changed after you approved"):
            outbox.send(db, m, g.http)
        assert m.state == "draft"
    assert g.sent == []


@pytest.mark.parametrize(("status", "state"), [("drop", "uncertain"), (500, "uncertain"), (403, "failed")])
def test_failures_never_resend_by_themselves(message, status, state):
    g = FakeGmail(status)
    with SessionLocal() as db:
        m = db.get(Message, message)
        outbox.approve(db, m)
        with pytest.raises(outbox.OutboxError):
            outbox.send(db, m, g.http)
        with pytest.raises(outbox.OutboxError, match="Approve"):
            outbox.send(db, m, g.http)
        assert m.state == state and m.application.job.status == "pending"
    assert len(g.sent) == 1


def test_two_clicks_at_once_send_one_email(message):
    g = FakeGmail()
    with SessionLocal() as one, SessionLocal() as two:
        a, b = one.get(Message, message), None
        outbox.approve(one, a)
        one.commit()
        b = two.get(Message, message)
        outbox.send(one, a, g.http)
        with pytest.raises(outbox.OutboxError, match="already being sent"):
            outbox.send(two, b, g.http)
    assert len(g.sent) == 1


def test_header_injection_is_neutralised(message):
    with SessionLocal() as db:
        m = db.get(Message, message)
        m.subject = "Hi\r\nBcc: victim@x.example"
        mail = outbox.build_mime(db, m)
        assert mail["Bcc"] is None
