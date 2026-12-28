"""The MongoDB copy. Tests that need a server use TEST_MONGODB_URI, each with a database of its own."""

import json
import os
import threading
import uuid
from datetime import timedelta

import httpx
import pytest
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, ServerSelectionTimeoutError, WriteError
from sqlalchemy import delete, select

from app.config import get_settings
from app.db import SessionLocal, engine, session_scope
from app.models import (
    Automation,
    AutomationRun,
    Document,
    Job,
    JobEvent,
    PluginState,
    Resume,
    Secret,
    SyncChange,
    User,
    utcnow,
)
from app.mongo import connection, meaning, schema
from app.mongo.connection import MongoProblem, check_uri
from app.mongo.mirror import Mirror, Taken, get_state, mirror, prepare, set_state, waiting
from app.mongo.restore import restore
from app.services import set_status

URI = os.environ.get("TEST_MONGODB_URI", "")
needs_server = pytest.mark.skipif(not URI, reason="TEST_MONGODB_URI is not set")


# --- the connection string -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("uri", "says"),
    [
        ("al-" + "x" * 43, "model API key"),
        ("https://cloud.mongodb.com", "starts with mongodb"),
        ("mongodb+srv://me:<db_password>@c0.abcde.mongodb.net/", "Replace <db_password>"),
        ("mongodb+srv://me:pw@c0.abcde.mongodb.net/?tlsAllowInvalidCertificates=true", "certificate checks"),
        ("mongodb://me:pw@db.example.com/?tls=false", "turns off encryption"),
    ],
)
def test_a_wrong_connection_string_is_explained(uri, says):
    with pytest.raises(MongoProblem, match=says) as e:
        check_uri(uri)
    assert "pw" not in str(e.value) and "x" * 10 not in str(e.value)


def test_a_remote_server_is_always_reached_with_encryption(monkeypatch):
    seen = {}

    class Client:
        def __init__(self, uri, **options):
            seen.update(options)
            raise ServerSelectionTimeoutError("mongodb://me:hunter2@db.example.com timed out")

    monkeypatch.setattr(connection, "MongoClient", Client)
    with pytest.raises(MongoProblem) as e:
        connection.open_client("mongodb://me:hunter2@db.example.com/")
    assert seen["tls"] is True and seen["tlsCAFile"].endswith(".pem")
    assert "hunter2" not in str(e.value) and "Network Access" in str(e.value) and e.value.__cause__ is None
    assert connection.scrub("at mongodb+srv://me:hunter2@c0.example.net/x") == "at mongodb+srv://c0.example.net/x"


# --- recording changes -----------------------------------------------------------------------
def _notes() -> set[tuple[str, str]]:
    with SessionLocal() as db:
        return {(c.tbl, c.key) for c in db.scalars(select(SyncChange))}


def test_changes_are_recorded_only_while_mongodb_is_set_up(user, make_job):
    make_job(user)
    assert waiting() == 0
    prepare(True)
    set_state("copied_to", "somewhere")
    job = make_job(user)
    with session_scope() as db:
        set_status(db, db.get(Job, job), "saved", "user")
        db.add(Secret(user_id=user, name="nvidia_api_key", ciphertext="x"))
    assert _notes() == {("jobs", f"[{job}]"), ("job_events", "[1]")}  # never the secret
    prepare(True)
    assert get_state("copied_to") == "somewhere" and waiting()  # nothing was missed, so nothing starts over
    prepare(False)
    assert waiting() == 0 and get_state("copied_to") == ""
    make_job(user)
    assert waiting() == 0


def test_a_change_that_is_rolled_back_is_not_recorded_and_a_cascade_is(user, make_job):
    prepare(True)
    job = make_job(user)
    with session_scope() as db:
        db.add(JobEvent(job_id=job, actor="user", to_status="saved"))
    with SessionLocal() as db:
        db.query(SyncChange).delete()
        db.commit()
        db.get(Job, job).title = "Not kept"
        db.flush()
        db.rollback()
    assert _notes() == set()
    with engine.begin() as conn:
        conn.execute(delete(Job).where(Job.id == job))  # the database removes the event by itself
    assert _notes() == {("jobs", f"[{job}]"), ("job_events", "[1]")}


def test_every_table_is_copied_or_deliberately_kept_here():
    from app.db import Base

    assert {t.name for t in Base.metadata.sorted_tables} - set(schema.BY_NAME) == {
        "secrets",
        "auth_sessions",
        "sync_changes",
        "sync_state",
    }


# --- with a server ---------------------------------------------------------------------------
@pytest.fixture
def server(monkeypatch):
    name = f"test_{uuid.uuid4().hex[:20]}"
    monkeypatch.setattr(get_settings(), "mongodb_uri", URI)
    monkeypatch.setattr(get_settings(), "mongodb_database", name)
    client = MongoClient(URI, tz_aware=True)
    yield client[name]
    mirror.close()
    for collection in client[name].list_collection_names():  # the role allows this, but not dropping a database
        client[name].drop_collection(collection)
    client.close()


def _drain(m: Mirror) -> None:
    while m.push():
        pass


@needs_server
def test_everything_is_copied_then_every_change_follows(server, candidate, make_job):
    old = make_job(candidate, posted_at=utcnow(), contacts={"emails": [], "a.b": {"$x": 1}})
    prepare(True)
    m = Mirror()
    m.connect()
    assert server.jobs.find_one({"_id": old})["contacts"] == {"emails": [], "a.b": {"$x": 1}}
    assert server.users.count_documents({}) == 1 and "secrets" not in server.list_collection_names()
    new = make_job(candidate, title="Data Engineer")
    with session_scope() as db:
        set_status(db, db.get(Job, new), "applied", "user", "By phone")
        db.add(PluginState(user_id=candidate, key="webhook", enabled=True))
        db.delete(db.get(Job, old))
    _drain(m)
    assert [j["_id"] for j in server.jobs.find()] == [new] and server.jobs.find_one()["status"] == "applied"
    assert server.job_events.find_one({"job_id": new})["note"] == "By phone"
    assert server.plugins.find_one()["_id"] == f"{candidate}:webhook"
    assert all(c["different"] == 0 and c["here"] == c["there"] for c in m.compare()[1:])
    server.jobs.update_one({"_id": new}, {"$set": {"title": "Changed there"}})
    assert next(c for c in m.compare() if c["name"] == "jobs")["different"] == 1
    m.copy_again()
    assert server.jobs.find_one()["title"] == "Data Engineer"
    m.close()


@needs_server
def test_the_collections_have_rules_and_indexes(server, user, make_job, monkeypatch):
    prepare(True)
    make_job(user, fingerprint="same")
    m = Mirror()
    m.connect()
    assert set(schema.BY_NAME) | {"app_info", "job_vectors"} <= set(server.list_collection_names())
    good = server.jobs.find_one()
    with pytest.raises(DuplicateKeyError):
        server.jobs.insert_one(good | {"_id": 999})
    with pytest.raises(WriteError, match="validation"):
        server.jobs.insert_one(good | {"_id": 999, "fingerprint": "other", "status": 5})
    with pytest.raises(WriteError, match="validation"):
        server.messages.insert_one({"_id": 1, "user_id": user})
    names = server.jobs.index_information()
    assert names["user_id_fingerprint"]["unique"] and "user_id_status" in names
    # Actions run without a workflow share an empty automation_id. That is not a clash.
    with session_scope() as db:
        flow = Automation(user_id=user, name="A", trigger="manual")
        db.add(flow)
        db.flush()
        for automation_id in (None, None, flow.id):
            db.add(AutomationRun(user_id=user, automation_id=automation_id, event_key="k", name="A", trigger="manual"))
    _drain(m)
    assert server.automation_runs.count_documents({"event_key": "k"}) == 3
    run = server.automation_runs.find_one({"automation_id": {"$ne": None}})
    with pytest.raises(DuplicateKeyError):
        server.automation_runs.insert_one(run | {"_id": 999})
    schema.ensure(server)  # starting again changes nothing
    monkeypatch.setattr(schema, "validator", lambda table: {"$jsonSchema": {"bsonType": "object"}})
    schema.ensure(server)  # new rules that this role may not apply do not stop the app
    m.close()


@needs_server
def test_nothing_is_lost_when_the_connection_drops(server, user, make_job, monkeypatch):
    prepare(True)
    m = Mirror()
    db = m.connect()
    job = make_job(user)
    real = m._send

    def cut_off(*a):
        real(*a)
        raise ServerSelectionTimeoutError("gone")

    monkeypatch.setattr(m, "_send", cut_off)
    with pytest.raises(ServerSelectionTimeoutError):
        m.push()
    assert waiting() == 1
    monkeypatch.setattr(m, "_send", real)
    with session_scope() as local:
        local.get(Job, job).title = "Changed while offline"
    _drain(m)
    assert waiting() == 0 and db.jobs.find_one({"_id": job})["title"] == "Changed while offline"
    m.close()


@needs_server
def test_a_database_of_another_app_is_never_written_to(server, user, make_job):
    prepare(True)
    first = Mirror()
    first.connect()
    set_state("installation_id", "another-computer")
    make_job(user)
    with pytest.raises(Taken, match="another copy"):
        first.push()
    with pytest.raises(Taken):
        Mirror().connect()
    assert server.jobs.count_documents({}) == 0 and waiting() == 1
    first.close()


@needs_server
def test_an_empty_app_is_restored_exactly_with_its_files(client, signed_in, server, candidate, make_job):
    folder = get_settings().files_dir / str(candidate)
    folder.mkdir(parents=True, exist_ok=True)
    pdf, docx = folder / "resume-v1.pdf", folder / "resume-v1.docx"
    pdf.write_bytes(b"%PDF-1.4 " + os.urandom(300_000)), docx.write_bytes(b"PK docx")
    exact = pdf.read_bytes()
    job = make_job(candidate, posted_at=utcnow() - timedelta(days=2), match=None)
    with session_scope() as db:
        paths = {"pdf_path": str(pdf), "docx_path": str(docx)}
        db.add(Document(user_id=candidate, job_id=job, kind="resume", content={"contact": {}}, **paths))
    prepare(True)
    m = Mirror()
    m.connect()
    assert server.documents.find_one()["pdf_path"] == f"{candidate}/resume-v1.pdf"  # no local folder names
    result = m.compare()
    assert result[0] == {"name": "files", "here": 2, "there": 2, "different": 0}
    server["files.files"].update_one({"_id": f"{candidate}/resume-v1.docx"}, {"$set": {"metadata.sha256": "0"}})
    assert m.compare()[0]["different"] == 1  # the records are the same, and the check still notices the file
    m.copy_again()
    assert m.compare()[0]["different"] == 0
    before = {c["name"]: c["there"] for c in result}
    m.close()
    with pytest.raises(MongoProblem, match="already has data"):
        restore()

    from app.db import Base, init_db

    Base.metadata.drop_all(engine)
    init_db()
    pdf.unlink()
    got = restore()
    assert got == before
    assert pdf.read_bytes() == exact
    with SessionLocal() as db:
        doc = db.scalar(select(Document))
        assert doc.pdf_path == str(pdf.resolve()) and db.get(User, candidate)
        assert db.scalar(select(Job.id).where(Job.match_score == 74, Job.contacts.is_(None))) == job
    assert client.post(
        "/api/auth/login", json={"email": "asha@example.com", "password": "correct horse battery"}
    ).is_success
    again = Mirror()
    again.connect()  # this app now owns the copy and carries on from it
    assert all(c["different"] == 0 for c in again.compare())
    again.close()


@needs_server
def test_a_stored_path_cannot_lead_outside_the_files_folder(server, candidate):
    prepare(True)
    m = Mirror()
    m.connect()
    m.close()
    server.resumes.update_one({}, {"$set": {"path": "../../evil.docx"}})
    with session_scope() as db:
        db.delete(db.get(User, candidate))
    with pytest.raises(ValueError, match="outside"):
        restore()


@needs_server
def test_a_shared_file_goes_only_with_its_last_record(server, user):
    path = get_settings().files_dir / "shared.docx"
    path.write_bytes(b"same resume")
    with session_scope() as db:
        rows = [Resume(user_id=user, filename="a", sha256="0", path=str(path), raw_text="x") for _ in range(2)]
        db.add_all(rows)
        db.flush()
        ids = [r.id for r in rows]
    prepare(True)
    m = Mirror()
    m.connect()
    for left, i in zip((1, 0), ids, strict=True):
        with session_scope() as db:
            db.delete(db.get(Resume, i))
        _drain(m)
        assert server["files.files"].count_documents({}) == left
    assert server["files.chunks"].count_documents({}) == 0
    m.close()


@needs_server
def test_the_running_app_copies_by_itself_and_reports_it(server, signed_in, candidate, make_job):
    job = make_job(candidate)  # the app was started with MongoDB set up, so its own thread does the copying
    for _ in range(100):
        if server.jobs.find_one({"_id": job}):
            break
        threading.Event().wait(0.1)
    view = signed_in.get("/api/integrations").json()["mongodb"]
    assert (view["state"], view["configured"], view["host"]) == ("ok", True, connection.hosts(URI)[0])
    got = signed_in.post("/api/integrations/mongodb/check").json()["collections"]
    assert sum(c["different"] for c in got) == 0 and next(c for c in got if c["name"] == "jobs")["there"] == 1


def test_without_mongodb_the_app_says_so(signed_in):
    view = signed_in.get("/api/integrations").json()["mongodb"]
    assert view["state"] == "off" and not view["configured"]
    assert signed_in.post("/api/integrations/mongodb/check").status_code == 422
    assert signed_in.get("/api/jobs/meaning?q=python work").status_code == 503


# --- search by meaning -----------------------------------------------------------------------
class Models:
    """Stands in for MongoDB's model service. A text about payments points one way, any other the opposite way."""

    def __init__(self, status: int = 200):
        self.sent, self.status = [], status

    def __call__(self, url, json, headers):
        self.sent.append((url.rsplit("/", 1)[1], json))
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "no"})
        hit = ["ledger" in t or "payments" in t for t in json["input"]]
        return httpx.Response(
            200, json={"data": [{"index": i, "embedding": [1.0, 0.0] if h else [0.0, 1.0]} for i, h in enumerate(hit)]}
        )


@pytest.fixture
def models(monkeypatch):
    fake = Models()

    class Http:
        def __init__(self, **_): ...
        def __enter__(self):
            return self

        def __exit__(self, *_): ...
        def post(self, url, json, headers):
            return fake(url, json, headers)

    monkeypatch.setattr(meaning.httpx, "Client", Http)
    monkeypatch.setattr(get_settings(), "voyage_api_key", "al-test")
    meaning._state.update(error="", retry_at=0.0, slow=False)
    meaning.stale.set()
    yield fake
    meaning._state.update(error="", retry_at=0.0, slow=False)


@needs_server
def test_jobs_are_found_by_meaning(signed_in, server, candidate, make_job, models):
    now = utcnow()
    bank = make_job(candidate, description="You run the ledger of a bank.", posted_at=now)
    baker = make_job(candidate, description="You bake bread.", posted_at=now)
    old = make_job(candidate, description="An older ledger job.", posted_at=now - timedelta(days=20))
    prepare(True)
    db = mirror.connect()
    assert meaning.refresh(db, threading.Event()) == 3
    assert meaning.refresh(db, threading.Event()) == 0  # nothing changed, so nothing is sent
    sent = json.dumps(models.sent)
    assert "ledger" in sent and "Asha" not in sent and "example.com" not in sent  # posts only, never the resume
    assert signed_in.get("/api/jobs/meaning?q=payments").json()["ids"] == [bank, baker]
    month = signed_in.get("/api/jobs/meaning?q=payments&posted=30d").json()["ids"]
    assert set(month[:2]) == {bank, old} and month[2] == baker
    with session_scope() as local:
        local.get(Job, baker).description = "Now it is about a ledger."
        local.delete(local.get(Job, old))
    _drain(mirror)
    assert meaning.refresh(db, threading.Event()) == 1
    assert {d["_id"] for d in db.job_vectors.find()} == {bank, baker}


@needs_server
def test_a_limit_or_a_bad_key_never_stops_the_copying(server, candidate, make_job, models, monkeypatch):
    make_job(candidate, posted_at=utcnow())
    prepare(True)
    db = mirror.connect()
    for status, says in ((429, "a few requests a minute"), (401, "did not accept")):
        models.status = status
        meaning._state["retry_at"] = 0.0
        assert meaning.refresh(db, threading.Event()) == 0
        assert says in meaning.status()["error"] and meaning.status()["left"] == 1 and meaning.stale.is_set()
        assert meaning.refresh(db, threading.Event()) == 0 and len(models.sent) == (1 if status == 429 else 2)
    make_job(candidate)
    _drain(mirror)
    assert db.jobs.count_documents({}) == 2
    monkeypatch.setattr(meaning, "_BATCH_CHARS", 1)
    models.status, meaning._state["retry_at"] = 200, 0.0
    assert meaning.refresh(db, threading.Event()) == 1  # after a limit, one batch at a time
    assert meaning.refresh(db, threading.Event()) == 0 and meaning.status()["left"] == 1
    meaning._state["retry_at"] = 0.0
    assert meaning.refresh(db, threading.Event()) == 1 and meaning.status()["left"] == 0
