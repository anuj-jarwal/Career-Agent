"""Posting-date filter, employer contacts, and the application email drafted for every prepared job."""

import httpx
import pytest
from sqlalchemy import select, text

from app import contacts
from app.agents import letters, research
from app.db import SessionLocal, engine, init_db, session_scope
from app.models import Application, Automation, AutomationRun, Company, Document, Job, Message, Run, utcnow
from app.net.fetch import FetchError, Page
from app.schemas import Preferences
from app.services import WINDOW, latest_document, save_prefs
from app.sources.base import RawJob
from app.workflow import engine as flow

DAY = WINDOW
POST = (
    "Acme Cloud builds billing software and is hiring a Backend Engineer. You will build APIs in Python and Django. "
    * 4
    + "Contact our recruiter Meera Nair on meera.nair@acmecloud.example or +91 98220 11223. "
    "To apply, email your resume to careers@acmecloud.example with your notice period."
)


# --- the 24-hour rule ------------------------------------------------------------------------
def test_lists_show_the_last_24_hours_plus_the_jobs_the_user_acted_on(signed_in, user, make_job):
    now = utcnow()
    ids = {
        "today": make_job(user, status="new", posted_at=now - DAY / 2),
        "week": make_job(user, status="new", posted_at=now - 3 * DAY),
        "undated": make_job(user, status="new", posted_at=None),
        "dismissed": make_job(user, status="dismissed", posted_at=now - 20 * DAY),
        "applied": make_job(user, status="applied", posted_at=now - 23 * DAY),
        "pending": make_job(user, status="pending", posted_at=now - 23 * DAY),
        "saved": make_job(user, status="saved", posted_at=None),
        "with_documents": make_job(user, status="new", posted_at=now - 9 * DAY),
    }
    with session_scope() as db:
        db.add(
            Document(user_id=user, job_id=ids["with_documents"], kind="resume", content={}, docx_path="", pdf_path="")
        )

    got = signed_in.get("/api/jobs").json()
    rows = {j["id"]: j for j in got["jobs"]}
    assert set(rows) == {ids[k] for k in ("today", "applied", "pending", "saved", "with_documents")}
    assert [k for k, i in ids.items() if i in rows and rows[i]["recent"]] == ["today"]
    assert got["recent"] == 1
    # The old choices are gone: asking for a longer period still gives the same list.
    assert {j["id"] for j in signed_in.get("/api/jobs?posted=any").json()["jobs"]} == set(rows)


def test_overview_counts_new_jobs_from_the_last_24_hours_and_acted_on_jobs_of_any_age(signed_in, user, make_job):
    now = utcnow()
    make_job(user, status="new", posted_at=now - DAY / 2, match_score=80)
    make_job(user, status="new", posted_at=now - 5 * DAY, match_score=90)
    make_job(user, status="applied", posted_at=now - 23 * DAY)
    stats = signed_in.get("/api/dashboard").json()["stats"]
    assert (stats["discovered"], stats["matching"], stats["submitted"]) == (1, 1, 1)


def _run(user_id: int, kind: str = "full", **context) -> int:
    with session_scope() as db:
        run = Run(user_id=user_id, trigger="manual", context={"kind": kind, **context})
        db.add(run)
        db.flush()
        run.steps = [flow.RunStep(seq=i, key=k) for i, k in enumerate(flow.KINDS[kind])]
        return run.id


class NoSite:
    """No website can be read, as when every host is down."""

    def page(self, url):
        raise FetchError("offline")

    def close(self):
        pass


def _runner(run_id: int, llm, fetcher=None) -> flow.Runner:
    nothing = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    return flow.Runner(run_id, llm=llm, http=nothing, fetcher=fetcher or NoSite())


def test_every_search_covers_the_last_24_hours_and_keeps_only_dated_jobs(candidate, fake_llm, monkeypatch):
    asked = []
    now = utcnow()

    def sources(ctx, prefs, extra):
        asked.append((prefs.max_age_days, ctx.prefs["max_age_days"]))
        jobs = [
            RawJob("Himalayas", "Acme", "Backend Engineer", "https://a.example/1", posted_at=now - DAY / 3),
            RawJob("Himalayas", "Bolt", "Backend Engineer", "https://a.example/2", posted_at=now - 2 * DAY),
            RawJob("Himalayas", "Cirrus", "Backend Engineer", "https://a.example/3"),
        ]
        return [flow.discovery.SourceResult("Himalayas", "Backend Engineer", jobs)]

    monkeypatch.setattr(flow.discovery, "run_sources", sources)
    monkeypatch.setattr(flow.discovery, "plan_search", lambda *a, **k: flow.SearchPlan(["Backend Engineer"], []))
    with session_scope() as db:
        save_prefs(db, candidate, Preferences(max_age_days=30))  # a setting saved before the rule
    for context in ({}, {"posted": "7d"}, {"posted": "24h"}):  # a scheduled run, an old run, a new run
        _runner(_run(candidate, **context), fake_llm({}).client).step_discover()
        with SessionLocal() as db:
            assert [j.company for j in db.scalars(select(Job))] == ["Acme"]
    assert asked and set(asked) == {(1, 1)}


def test_the_agent_scores_and_shortlists_only_jobs_from_the_last_24_hours(candidate, fake_llm):
    now = utcnow()
    with session_scope() as db:
        old = Job(user_id=candidate, fingerprint="o", company="Old", title="Backend Engineer", status="new",
                  posted_at=now - 3 * DAY, match_score=90, needs_description=False, prefilter=80)  # fmt: skip
        new = Job(user_id=candidate, fingerprint="n", company="New", title="Backend Engineer", status="new",
                  posted_at=now - DAY / 4, match_score=90, needs_description=False, prefilter=80)  # fmt: skip
        db.add_all([old, new])
    _runner(_run(candidate), fake_llm({}).client).step_shortlist()
    with SessionLocal() as db:
        assert {j.company: j.status for j in db.scalars(select(Job))} == {"Old": "new", "New": "shortlisted"}


# --- contacts --------------------------------------------------------------------------------
SITE = {
    "https://acmecloud.example/": '<title>Acme Cloud</title><a href="/careers">Careers</a><p>Acme Cloud makes billing software.</p>',
    "https://acmecloud.example/careers": "<h1>Work at Acme Cloud</h1><p>Questions about jobs? hr@acmecloud.example</p>",
}


class Site(NoSite):
    def __init__(self):
        self.read = []

    def page(self, url):
        self.read.append(url)
        got = SITE.get(url) or SITE.get(f"{url}/")
        if not got:
            raise FetchError("not found")
        return Page(url, got)


SAID = {
    "hiring_contacts": [
        {"name": "Meera Nair", "role": "Recruiter", "quote": "Contact our recruiter Meera Nair"},
        {"name": "Invented Person", "role": "HR head", "quote": "Contact our recruiter Meera Nair"},
    ],
    "application_instructions": [
        "To apply, email your resume to careers@acmecloud.example with your notice period.",
        "Send three references to the CEO.",
    ],
}


@pytest.fixture
def mail_ok(monkeypatch):
    monkeypatch.setattr(research, "accepts_mail", lambda domain: domain == "acmecloud.example")


def _look(db, jobs, llm, fetcher, **kw):
    offline = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    row = contacts.look_up(db, jobs, llm, offline, fetcher, **kw)
    db.commit()
    return row


def test_contacts_are_printed_facts_with_their_source(candidate, make_job, fake_llm, mail_ok):
    mine = make_job(
        candidate, description=POST, company_url="https://acmecloud.example", apply_url="https://x.example/1"
    )
    other = make_job(candidate, description="Acme Cloud needs a Data Engineer who knows SQL well. " * 10)
    llm = fake_llm({"_PostFacts": SAID})
    with SessionLocal() as db:
        jobs = [db.get(Job, mine), db.get(Job, other)]
        assert not research.contact_card(jobs[0], None)["checked"]
        row = _look(db, jobs, llm.client, Site(), full=False)
        card, second = (research.contact_card(j, row.data) for j in jobs)
    assert row.data["depth"] == "quick" and card["checked"] and second["checked"]
    assert card["website"].startswith("https://acmecloud.example") and card["careers_url"].endswith("/careers")
    assert card["email"]["email"] == "careers@acmecloud.example" and card["email"]["found_in"] == "job post"
    assert [p["name"] for p in card["people"]] == ["Meera Nair"]  # the invented one is gone
    assert card["people"][0]["email"] == "meera.nair@acmecloud.example" and "98220" in card["people"][0]["phone"]
    # The other post names nobody: it gets the address on the employer's site, never the first post's.
    assert second["email"]["email"] == "hr@acmecloud.example" and second["people"] == []
    guide = research.application_guide(jobs[0], row.data)
    assert guide["instructions"] == [SAID["application_instructions"][0]]


def test_nothing_published_means_nothing_shown(candidate, make_job, fake_llm, monkeypatch):
    monkeypatch.setattr(research, "accepts_mail", lambda domain: False)
    post = POST.replace("acmecloud.example", "hiring-box.example")  # not a domain that belongs to Acme Cloud
    job_id = make_job(candidate, description=post, sources=[], apply_url="")
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        row = _look(db, [job], fake_llm({"_PostFacts": SAID | {"hiring_contacts": []}}).client, NoSite(), full=False)
        card = research.contact_card(job, row.data)
    assert card["email"] is None and card["people"] == [] and card["website"] == "" and card["careers_url"] == ""


def test_a_second_look_reads_only_what_is_new(candidate, make_job, fake_llm, mail_ok):
    first = make_job(candidate, description=POST, company_url="https://acmecloud.example")
    site, llm = Site(), fake_llm({"_PostFacts": SAID})
    with SessionLocal() as db:
        _look(db, [db.get(Job, first)], llm.client, site, full=False)
        read, asked = len(site.read), len(llm.calls)
        late = db.get(Job, make_job(candidate, description="Acme Cloud needs a designer. " * 20))
        assert late.company_info is None and late.contacts is None
        _look(db, [late], llm.client, site, full=False)
        assert len(site.read) == read and len(llm.calls) == asked and late.contacts is not None
        assert len(list(db.scalars(select(Company)))) == 1


def test_the_contacts_step_covers_the_jobs_the_lists_show_only(candidate, make_job, fake_llm, mail_ok):
    recent = utcnow() - DAY / 2
    seen = make_job(
        candidate, status="new", posted_at=recent, description=POST, company_url="https://acmecloud.example"
    )
    gone = make_job(candidate, status="dismissed", posted_at=recent, company="Bolt")
    stale = make_job(candidate, status="new", posted_at=utcnow() - 4 * DAY, description=POST, company="Cirrus")
    summary, failed = _runner(_run(candidate), fake_llm({"_PostFacts": SAID}).client, Site()).step_contacts()
    assert not failed and "1 of 1 jobs have a verified HR address" in summary
    with SessionLocal() as db:
        assert db.get(Job, seen).contacts
        assert db.get(Job, gone).contacts is None and db.get(Job, stale).contacts is None


def test_looking_up_contacts_fills_an_empty_recipient(signed_in, user, make_job, fake_llm, mail_ok, monkeypatch):
    from app.api import jobs as api

    facts = {
        "overview": "Billing software.",
        "industry": "",
        "products": [],
        "headquarters": "",
        "size": "",
        **SAID,
    }
    monkeypatch.setattr(api, "user_llm", lambda db, user: fake_llm({"_Facts": facts, "_PostFacts": SAID}).client)
    monkeypatch.setattr(api, "SafeFetcher", Site)
    job_id = make_job(user, status="pending", description=POST, company_url="https://acmecloud.example")
    with session_scope() as db:
        app = Application(user_id=user, job_id=job_id, channel="portal")
        app.messages = [Message(user_id=user, kind="application", to_email="", subject="Hi", body="Hello")]
        db.add(app)
    before = signed_in.get(f"/api/jobs/{job_id}").json()
    assert before["contact"]["email"] is None and not before["contact"]["checked"]
    got = signed_in.post(f"/api/jobs/{job_id}/contacts").json()
    assert got["contact"]["email"]["email"] == "careers@acmecloud.example"
    draft = signed_in.get(f"/api/jobs/{job_id}").json()["application"]["messages"][0]
    assert draft["to_email"] == "careers@acmecloud.example" and draft["evidence"]["found_in"] == "job post"
    assert draft["state"] == "draft"  # finding an address is not approval to use it


def test_an_included_employer_is_recognised_by_its_full_name_only(user, make_job):
    from app.sources.careers import included_board

    assert included_board("GitLab Inc.").website == "https://about.gitlab.com"
    assert included_board("Linear Labs") is None and included_board("Zeta Technologies India") is None
    assert included_board("") is None and included_board("Private Limited") is None
    with SessionLocal() as db:
        post = "https://himalayas.app/x"
        found_on = {"sources": [{"source": "Himalayas", "url": post}], "apply_url": post}
        job = db.get(Job, make_job(user, company="GitLab", **found_on))
        facts = research.research_company(None, None, NoSite(), job)
        assert (facts["website"], facts["website_source"]) == ("https://about.gitlab.com", "included employer list")
        assert {e["found_in"] for e in facts["emails"]} == {"job post"}  # the site could not be read
        assert research.careers_page(job, facts) == (
            "https://job-boards.greenhouse.io/gitlab",
            "job board on Greenhouse",
        )
        other = db.get(Job, make_job(user, company="Linear Labs", title="Other role"))
        assert research.research_company(None, None, NoSite(), other)["website"] == ""


def test_the_careers_page_is_not_any_page_that_says_join_us():
    def pick(*links):
        return research._pick_pages(list(links), "acme.example").get("careers", "")

    chat, news = ("https://discord.acme.example/", "Join us on Discord"), ("https://acme.example/news-list", "Join us")
    careers = ("https://acme.example/company/about/careers", "Careers")
    assert pick(chat, news) == ""
    assert pick(chat, careers, ("https://acme.example/jobs", "Scheduled jobs")) == careers[0]
    assert pick(("https://acme.example/team", "Join our team")) == "https://acme.example/team"
    assert pick(("https://jobs.acme.example/", "")) == "https://jobs.acme.example/"
    assert pick(("https://other.example/careers", "Careers")) == ""


def test_a_jobs_page_on_the_employers_own_site_counts_as_its_careers_page(user, make_job):
    with SessionLocal() as db:
        job = db.get(Job, make_job(user, apply_url="https://www.acme.example/jobs", sources=[]))
        site = {"website": "https://acme.example", "careers_url": ""}
        assert research.careers_page(job, site) == ("https://www.acme.example/jobs", "link in the job post")
        assert research.careers_page(job, {"website": "https://other.example"}) == ("", "")
        assert research.careers_page(job, {}) == ("", "")
        job.apply_url = "https://acme.example/jobs/1234"  # one opening is not the list of openings
        assert research.careers_page(job, site) == ("", "")


def test_wikidata_is_asked_only_with_a_contact_the_user_gave(signed_in, user, make_job, monkeypatch):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return httpx.Response(200, json={"search": []})

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        first = make_job(user, company="Quiet Harbor")
        with session_scope() as db:
            contacts.look_up(db, [db.get(Job, first)], None, http, NoSite(), full=False)
        assert seen == []
        saved = signed_in.put("/api/integrations/credentials", json={"wikimedia_contact": "(me@example.com)\u00e9"})
        assert saved.status_code == 200 and "me@example.com" not in saved.text
        with session_scope() as db:
            contacts.look_up(db, [db.get(Job, first)], None, http, NoSite(), full=False, again=True)
    assert seen == ["CareerAgent/1.0 (me@example.com)"]


def test_an_employer_without_a_site_is_looked_for_again_sooner():
    found, missing = Company(data={"website": "https://a.example"}), Company(data={"website": ""})
    found.researched_at = missing.researched_at = utcnow() - 5 * DAY
    assert contacts.is_fresh(found, full=True) and not contacts.is_fresh(missing, full=True)


# --- the email -------------------------------------------------------------------------------
GOOD = {
    "email_paragraphs": [
        "I am applying for the Backend Engineer role at Acme Cloud, where the team runs APIs behind a billing product.",
        "I built REST APIs in Django for parcel booking used by 40 branch offices. I ran Kubernetes clusters for 200 teams.",
        "Your billing APIs need steady delivery, and I moved nightly report jobs to Celery with Redis.",
    ],
    "connection_note": "Hello, I build backend services in Python and Django and I am interested in the Backend Engineer role at Acme Cloud.",
    "recruiter_message": "Hello, I have experience with Django. Is the Backend Engineer role still open?",
}


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("I’m applying for the Backend role at Acme Cloud. You run APIs.", "{exact}. You run APIs."),
        ("I am writing to apply for your engineer position, which runs APIs.", "{exact}, which runs APIs."),
        ("I am applying for the Backend Engineer (Django) role at Acme Cloud.", "{exact}."),
        ("Your team runs APIs.", "{exact}."),
    ],
)
def test_the_email_names_the_exact_role_once(first, expected):
    job = Job(title="Backend Engineer (Django)", company="Acme Cloud")
    exact = "I am applying for the Backend Engineer (Django) role at Acme Cloud"
    got = letters._name_the_role([first, "More."], job)
    assert got[0] == expected.format(exact=exact) and " ".join(got).lower().count("apply") == 1
    assert got[-1] == "More." and letters._name_the_role([], job) == [f"{exact}."]


def test_the_email_has_every_part_and_no_invented_claim(candidate, make_job, profile, fake_llm):
    with SessionLocal() as db:
        job = db.get(Job, make_job(candidate))
    llm = fake_llm({"_Outreach": GOOD, "_Findings": {"unsupported": []}}).client
    got = letters.write_outreach(llm, profile, job)
    assert got["email_subject"] == "Application: Backend Engineer – Asha Example"
    body = got["email_body"]
    assert body.startswith("Dear Acme Cloud hiring team,") and "Asha Example" in body.split("Kind regards,")[1]
    assert "40 branch offices" in body and "Celery with Redis" in body
    assert "Kubernetes" not in body and "200" not in body
    assert "attached a resume tailored to this role and a cover letter" in body
    alone = letters.write_outreach(llm, profile, job, has_letter=False)["email_body"]
    assert "cover letter" not in alone and "attached a resume" in alone


def _documents(user_id: int, job_id: int, profile) -> None:
    from app.services import save_document

    with session_scope() as db:
        job = db.get(Job, job_id)
        letter = {
            "contact": profile.contact.model_dump(),
            "company": "Acme Cloud",
            "job_title": job.title,
            "date": "1 January 2027",
            "greeting": "Dear team,",
            "paragraphs": ["Hello."],
        }
        doc = save_document(db, job, "cover_letter", letter, {})
        db.add(Application(user_id=user_id, job_id=job_id, channel="portal", cover_doc_id=doc.id))


def test_an_email_is_drafted_without_a_guessed_recipient(candidate, make_job, profile, fake_llm):
    job_id = make_job(candidate)
    _documents(candidate, job_id, profile)
    answers = {"_Outreach": GOOD, "_Findings": {"unsupported": []}}
    _runner(_run(candidate, "prepare", job_ids=[job_id]), fake_llm(answers).client).step_prepare()
    with session_scope() as db:
        job = db.get(Job, job_id)
        [m] = job.application.messages
        assert m.to_email == "" and m.state == "draft" and job.status == "pending"
        assert m.attachment_ids == [latest_document(db, job_id, "cover_letter").id]
        m.body = "My own words"
        m.state, m.approved_hash = "approved", "x" * 64
        job.application.guide = {"email": {"email": "careers@acmecloud.example", "found_in": "job post"}}
    # An address turned up later: it is filled in, the user's wording stays, and the approval is void.
    _runner(_run(candidate, "prepare", job_ids=[job_id]), fake_llm(answers).client).step_prepare()
    with SessionLocal() as db:
        [m] = db.get(Job, job_id).application.messages
        assert (m.to_email, m.body, m.state, m.approved_hash) == (
            "careers@acmecloud.example",
            "My own words",
            "draft",
            "",
        )
    # "Write again" replaces the text of the same draft.
    again = _run(candidate, "prepare", job_ids=[job_id], redo=["email"])
    _runner(again, fake_llm(answers).client).step_prepare()
    with SessionLocal() as db:
        [m] = db.get(Job, job_id).application.messages
        assert "40 branch offices" in m.body and m.to_email == "careers@acmecloud.example"


def test_an_email_without_a_recipient_cannot_be_approved(signed_in, user, make_job):
    job_id = make_job(user, status="pending")
    with session_scope() as db:
        app = Application(user_id=user, job_id=job_id, channel="portal")
        app.messages = [Message(user_id=user, kind="application", to_email="", subject="Hi", body="Hello")]
        db.add(app)
    m = signed_in.get(f"/api/jobs/{job_id}").json()["application"]["messages"][0]
    r = signed_in.post(f"/api/messages/{m['id']}/send", json={"hash": m["hash"]})
    assert r.status_code == 409 and "recipient" in r.json()["detail"]
    eml = signed_in.get(f"/api/messages/{m['id']}/eml")
    assert eml.status_code == 200 and b"\nTo:" not in eml.content


# --- upgrading -------------------------------------------------------------------------------
def test_a_database_from_the_earlier_version_is_upgraded_in_place(candidate, make_job):
    job_id = make_job(candidate)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE jobs DROP COLUMN contacts"))
        for table in ("automation_runs", "automations", "plugins"):
            conn.execute(text(f"DROP TABLE {table}"))
    init_db()
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        assert job.title == "Backend Engineer" and job.contacts is None
        assert not list(db.scalars(select(Automation))) and not list(db.scalars(select(AutomationRun)))


def test_found_jobs_that_do_not_fit_the_resume_are_set_aside_but_the_users_own_are_kept(
    candidate, make_job, monkeypatch
):
    now = utcnow()
    todo = dict(posted_at=now, match_score=None, match=None)
    other = "Java, Spring Boot, Kotlin, Oracle and Hibernate for a bank. " * 9
    ids = {
        "fits": make_job(candidate, status="new", **todo),
        "poor": make_job(candidate, status="new", company="Poor Match Ltd", **todo),
        "other": make_job(candidate, status="new", title="Software Engineer", description=other, **todo),
        "saved": make_job(candidate, status="saved", title="Software Engineer", description=other, **todo),
    }
    monkeypatch.setattr(
        flow.matching, "score_job", lambda llm, job, *a: {"score": 30 if job.company == "Poor Match Ltd" else 80}
    )
    runner = _runner(_run(candidate, plan={"titles": ["Backend Developer", "Software Engineer"]}), llm=object())

    def statuses():
        with SessionLocal() as db:
            return {k: db.get(Job, i).status for k, i in ids.items()}

    runner.step_extract()
    assert statuses() == {"fits": "new", "poor": "new", "other": "dismissed", "saved": "saved"}
    runner.step_score()
    assert statuses() == {"fits": "new", "poor": "dismissed", "other": "dismissed", "saved": "saved"}
    with SessionLocal() as db:
        assert "Only a 30% match" in db.get(Job, ids["poor"]).events[-1].note
        assert "Not a fit for your resume" in db.get(Job, ids["other"]).events[-1].note
