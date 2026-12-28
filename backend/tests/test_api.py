from pathlib import Path

import samples
from conftest import HEADERS

from app.config import get_settings
from app.db import SessionLocal, session_scope
from app.models import Application, Job, Message, Secret, User
from app.security import get_secret, hash_password, put_secret, throttle


def test_everything_needs_a_sign_in(client):
    open_paths = {"/api/auth/state", "/api/auth/setup", "/api/auth/login", "/api/auth/logout", "/api/health"}
    checked = 0
    for path, methods in client.app.openapi()["paths"].items():
        if path in open_paths:
            continue
        url = path.replace("{provider}", "google").replace("{fmt}", "pdf")
        for part in ("job_id", "doc_id", "app_id", "message_id", "run_id", "plugin_id", "workflow_id"):
            url = url.replace("{" + part + "}", "1")
        for method in methods:
            r = client.request(method.upper(), url, json={} if method != "get" else None)
            assert r.status_code == 401, f"{method} {path} answered {r.status_code}"
            checked += 1
    assert checked > 50


def test_first_account_closes_sign_up(client):
    assert client.get("/api/auth/state").json()["setup_required"] is True
    assert client.post("/api/auth/setup", json={"email": "a@example.com", "password": "short"}).status_code == 422
    r = client.post("/api/auth/setup", json={"email": "a@example.com", "password": "a long password"})
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()
    assert (
        client.post("/api/auth/setup", json={"email": "b@example.com", "password": "a long password"}).status_code
        == 409
    )
    client.post("/api/auth/logout")
    assert client.get("/api/jobs").status_code == 401


def test_guessing_passwords_is_slowed(client, user):
    throttle._fails.clear()
    codes = [
        client.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong"}).status_code
        for _ in range(6)
    ]
    throttle._fails.clear()
    assert codes == [401] * 5 + [429]


def test_other_sites_cannot_act_for_the_user(signed_in):
    assert signed_in.post("/api/runs", json={}, headers={"X-Requested-With": ""}).status_code == 403
    assert signed_in.post("/api/runs", json={}, headers=HEADERS | {"Origin": "https://evil.example"}).status_code == 403
    assert signed_in.get("/api/jobs", headers={"Host": "evil.example"}).status_code == 400


def test_users_cannot_reach_each_other(signed_in, make_job):
    with session_scope() as db:
        other = User(email="b@example.com", password_hash=hash_password("x" * 12))
        db.add(other)
        db.flush()
        uid = other.id
    job_id = make_job(uid)
    assert signed_in.get(f"/api/jobs/{job_id}").status_code == 404
    assert signed_in.patch(f"/api/jobs/{job_id}", json={"status": "saved"}).status_code == 404
    assert signed_in.post(f"/api/jobs/{job_id}/contacts").status_code == 404
    everything = signed_in.get("/api/jobs?posted=any").json()
    assert everything["jobs"] == [] and everything["recent"] == 0


def test_the_jobs_list_says_where_each_job_was_found(signed_in, user, make_job):
    make_job(
        user,
        sources=[
            {"source": "Apify", "url": "https://www.linkedin.com/jobs/view/1"},
            {"source": "Naukri.com via JSearch", "url": "https://x.example/1"},
        ],
    )
    make_job(user)
    found = {j["found_on"] for j in signed_in.get("/api/jobs?posted=any").json()["jobs"]}
    assert found == {"LinkedIn, Naukri", "Greenhouse"}


def test_keys_are_encrypted_and_never_returned(signed_in, user):
    secret = "nvapi-" + "z" * 40
    r = signed_in.put("/api/integrations/credentials", json={"nvidia_api_key": secret})
    assert r.status_code == 200 and "zzzz" not in r.text
    assert r.json()["credentials"]["nvidia_api_key"] == {"set": True, "from": "settings"}
    with SessionLocal() as db:
        assert secret not in db.get(Secret, (user, "nvidia_api_key")).ciphertext
        assert get_secret(db, user, "nvidia_api_key") == secret
    assert signed_in.put("/api/integrations/credentials", json={"master": "x"}).status_code == 422
    for path in ("/api/activity", "/api/dashboard"):
        assert secret not in signed_in.get(path).text


def test_uploads_are_checked_by_content(signed_in, monkeypatch):
    monkeypatch.setattr("app.workflow.engine.worker.submit", lambda run_id: None)
    bad = signed_in.post("/api/resume", files={"file": ("resume.pdf", b"MZ not a pdf", "application/pdf")})
    assert bad.status_code == 422 and "PDF or DOCX" in bad.json()["detail"]
    ok = signed_in.post(
        "/api/resume", files={"file": ("..\\..\\evil.docx", samples.resume_docx(), "application/octet-stream")}
    )
    assert ok.status_code == 200
    assert signed_in.get("/api/profile").json()["resume"]["filename"] == "evil.docx"
    assert all(get_settings().data_dir in p.parents for p in Path(get_settings().files_dir).rglob("*.docx"))


def test_import_explains_blocked_portals_and_accepts_pasted_text(signed_in):
    r = signed_in.post("/api/jobs/import", json={"url": "https://www.linkedin.com/jobs/view/1"})
    assert r.status_code == 422 and "copy the description" in r.json()["detail"]
    body = {
        "url": "https://www.linkedin.com/jobs/view/1",
        "company": "Acme",
        "title": "Backend Engineer",
        "description": "Python and Django. 3-5 years of experience. " * 12,
    }
    made = signed_in.post("/api/jobs/import", json=body).json()
    assert made["new"] and signed_in.post("/api/jobs/import", json=body).json() == {"id": made["id"], "new": False}
    job = signed_in.get(f"/api/jobs/{made['id']}").json()
    assert job["status"] == "saved" and not job["needs_description"]


def _message(user, make_job):
    job_id = make_job(user, status="pending")
    with session_scope() as db:
        app = Application(user_id=user, job_id=job_id, channel="email")
        db.add(app)
        db.flush()
        m = Message(
            user_id=user,
            application_id=app.id,
            kind="application",
            to_email="careers@acme.example",
            subject="Hi",
            body="Hello",
        )
        db.add(m)
        db.flush()
        return job_id, m.id


def test_sending_needs_the_version_on_screen(signed_in, user, make_job):
    job_id, mid = _message(user, make_job)
    seen = signed_in.get(f"/api/jobs/{job_id}").json()["application"]["messages"][0]["hash"]
    signed_in.put(f"/api/messages/{mid}", json={"to_email": "careers@acme.example", "subject": "Hi", "body": "Changed"})
    r = signed_in.post(f"/api/messages/{mid}/send", json={"hash": seen})
    assert r.status_code == 409 and "changed since you opened it" in r.json()["detail"]
    fresh = signed_in.get(f"/api/jobs/{job_id}").json()["application"]["messages"][0]["hash"]
    r = signed_in.post(f"/api/messages/{mid}/send", json={"hash": fresh})
    assert r.status_code == 409 and "Gmail is not connected" in r.json()["detail"]
    eml = signed_in.get(f"/api/messages/{mid}/eml")
    assert b"X-Unsent: 1" in eml.content and b"careers@acme.example" in eml.content


def test_a_typed_address_must_be_able_to_receive_mail(signed_in, user, make_job, monkeypatch):
    from app.agents import research

    monkeypatch.setattr(
        research, "accepts_mail", lambda d: {"acme.example": True, "unsure.example": None}.get(d, False)
    )
    job_id, mid = _message(user, make_job)

    def edit(to):
        return signed_in.put(f"/api/messages/{mid}", json={"to_email": to, "subject": "Hi", "body": "Hello"})

    for bad in ("careers", "a@typo.example", "a@acme.example, b@acme.example", ""):
        assert edit(bad).status_code == 422, bad
    kept = signed_in.get(f"/api/jobs/{job_id}").json()["application"]["messages"][0]
    assert kept["to_email"] == "careers@acme.example"
    assert edit("jobs@acme.example").status_code == 200
    r = edit("jobs@unsure.example")  # a DNS problem here must not block the user
    assert r.status_code == 200 and r.json()["evidence"]["found_in"] == "entered by you"


def test_oauth_state_is_single_use_and_checked(signed_in, user):
    assert signed_in.post("/api/integrations/google/connect").status_code == 422
    signed_in.put("/api/integrations/credentials", json={"google_client_id": "id", "google_client_secret": "sec"})
    url = signed_in.post("/api/integrations/google/connect").json()["url"]
    assert "code_challenge" in url and "sec" not in url.replace("security", "").split("scope=")[0]
    r = signed_in.get("/api/integrations/google/callback?code=x&state=wrong", follow_redirects=False)
    assert r.headers["location"] == "/settings?google=failed"
    with SessionLocal() as db:
        assert get_secret(db, user, "oauth_state_google") is None and get_secret(db, user, "google_token") is None


def test_restart_does_not_resend(user, make_job):
    from app.workflow.engine import Worker

    _, mid = _message(user, make_job)
    with session_scope() as db:
        db.get(Message, mid).state = "sending"
    w = Worker()
    w.start()
    w.stop()
    with SessionLocal() as db:
        assert db.get(Message, mid).state == "uncertain"


def test_status_change_is_recorded(signed_in, user, make_job):
    job_id = make_job(user)
    signed_in.patch(f"/api/jobs/{job_id}", json={"status": "interview", "note": "Phone call"})
    job = signed_in.get(f"/api/jobs/{job_id}").json()
    assert job["events"][-1]["to"] == "interview" and job["events"][-1]["note"] == "Phone call"
    assert signed_in.get("/api/dashboard").json()["stats"]["interviews"] == 1
    with SessionLocal() as db:
        assert db.get(Job, job_id).status_locked


def test_put_secret_round_trip(user):
    with session_scope() as db:
        put_secret(db, user, "x", {"a": 1})
    with SessionLocal() as db:
        assert get_secret(db, user, "x") == {"a": 1}
