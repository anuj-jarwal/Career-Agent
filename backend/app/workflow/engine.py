"""The agent workflow.

Fourteen steps, each reading and writing the database, so a run can stop anywhere and carry on from the step it
reached. Work is saved job by job: one failure is recorded and the rest continue. The workflow prepares
applications and stops at the approval step. It has no code path that sends or submits anything.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import automation, contacts, outbox
from ..agents import discovery, inbox, letters, matching, research, resume, tailor
from ..config import get_settings
from ..db import SessionLocal, session_scope
from ..events import emit
from ..integrations import oauth
from ..integrations.gmail import Gmail, GmailError
from ..llm.client import LLM, LLMAuthError, LLMError
from ..models import (
    Application,
    Job,
    Message,
    Profile,
    Reply,
    Run,
    RunEvent,
    RunStep,
    SearchRecord,
    User,
    utcnow,
)
from ..mongo.mirror import mirror
from ..net.fetch import USER_AGENT, FetchError, SafeFetcher, is_blocked_portal
from ..plugins import sources as plugin_sources
from ..schemas import ProfileData
from ..security import audit, credential, get_secret
from ..services import (
    ACTED,
    WINDOW,
    WINDOW_WORDS,
    current_profile,
    current_resume,
    default_answers,
    fill_details,
    latest_document,
    load_prefs,
    recent,
    requested_details,
    save_document,
    set_status,
    upsert_job,
)
from ..sources.base import RawJob, SearchContext, SearchPlan
from ..text import company_key

log = logging.getLogger("career.workflow")

STEPS: list[tuple[str, str, str]] = [
    ("resume", "Analyse resume", "Resume analyst"),
    ("profile", "Build candidate profile", "Resume analyst"),
    ("discover", "Search for jobs", "Job scout"),
    ("extract", "Read job descriptions", "Job scout"),
    ("score", "Score compatibility", "Match analyst"),
    ("shortlist", "Shortlist the best matches", "Match analyst"),
    ("research", "Research companies", "Company researcher"),
    ("tailor", "Tailor resumes", "Resume tailor"),
    ("letters", "Write cover letters", "Letter writer"),
    ("channels", "Verify where to apply", "Company researcher"),
    ("prepare", "Prepare applications", "Application assistant"),
    ("approval", "Ask for your approval", "Application assistant"),
    ("contacts", "Find company contacts", "Company researcher"),
    ("track", "Track replies and follow-ups", "Inbox agent"),
]
TITLES = {k: (t, a) for k, t, a in STEPS}
KINDS = {
    "full": [k for k, *_ in STEPS],
    "profile": ["resume", "profile"],
    "prepare": ["score", "research", "tailor", "letters", "channels", "prepare", "approval"],
    "track": ["track"],
}
CONTACTS_PER_RUN = 40  # employers; the rest follow in the next run
POSTS_PER_EMPLOYER = 10
POOR_MATCH = 50  # found jobs that compare worse than this with the resume are set aside, not listed


class Cancelled(Exception):
    pass


class NeedsInput(Exception):
    """The run cannot go on until the user does something."""


class Runner:
    def __init__(
        self, run_id: int, llm: LLM | None = None, http: httpx.Client | None = None, fetcher: SafeFetcher | None = None
    ):
        self.run_id = run_id
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            self.user_id, self.context = run.user_id, dict(run.context)
            self.period = WINDOW  # every search covers the last 24 hours
            self.llm = llm or LLM(credential(db, self.user_id, "nvidia_api_key"))
        self.http = http or httpx.Client(
            timeout=30,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
            limits=httpx.Limits(max_connections=30),
        )
        self.fetcher = fetcher or SafeFetcher()

    # --- bookkeeping ---
    def say(self, key: str, message: str, level: str = "info") -> None:
        with session_scope() as db:
            db.add(RunEvent(run_id=self.run_id, agent=TITLES[key][1], message=message[:1000], level=level))

    def remember(self, **values: Any) -> None:
        self.context |= values
        with session_scope() as db:
            db.get(Run, self.run_id).context = dict(self.context)

    def check_cancelled(self) -> None:
        with SessionLocal() as db:
            if db.scalar(select(Run.cancel_requested).where(Run.id == self.run_id)):
                raise Cancelled

    def _step(self, key: str, **values: Any) -> None:
        with session_scope() as db:
            step = db.scalar(select(RunStep).where(RunStep.run_id == self.run_id, RunStep.key == key))
            for k, v in values.items():
                setattr(step, k, v)

    def profile(self, db: Session) -> tuple[Profile, ProfileData]:
        row = current_profile(db, self.user_id)
        if not row:
            raise NeedsInput("Upload your resume to begin.")
        return row, ProfileData.model_validate(row.data)

    def each(
        self, key: str, ids: Iterable[int], work: Callable[[Session, int], str | None], workers: int = 3
    ) -> tuple[int, int]:
        """Run `work` for every id in parallel, each in its own transaction. Returns (succeeded, failed)."""
        ids = list(ids)
        self._step(key, total=len(ids), done=0)
        lock, counts = threading.Lock(), {"ok": 0, "bad": 0}
        fatal: list[BaseException] = []

        def one(item: int) -> None:
            if fatal:
                return
            note = None
            try:
                self.check_cancelled()
                with session_scope() as db:
                    note = work(db, item)
                ok = True
            except (Cancelled, LLMAuthError) as exc:
                fatal.append(exc)
                return
            except (LLMError, FetchError) as exc:
                ok = False
                self.say(key, f"{self._name(item)}: {exc}", "warning")
            except Exception as exc:
                ok = False
                log.exception("step %s failed for %s", key, item)
                self.say(
                    key,
                    f"{self._name(item)}: unexpected problem ({type(exc).__name__}). Details are in the server log.",
                    "error",
                )
            if note:
                self.say(key, note)
            with lock:
                counts["ok" if ok else "bad"] += 1
                self._step(key, done=counts["ok"] + counts["bad"])

        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(one, ids))
        if fatal:
            raise fatal[0]
        return counts["ok"], counts["bad"]

    @staticmethod
    def _name(job_id: int) -> str:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            return f"{job.title} at {job.company}" if job else f"#{job_id}"

    # --- main loop ---
    def execute(self) -> None:
        with session_scope() as db:
            run = db.get(Run, self.run_id)
            run.status, run.started_at, run.error, run.finished_at = "running", run.started_at or utcnow(), "", None
            todo = [s.key for s in run.steps if s.status not in ("done", "partial")]
        status, error = "completed", ""
        key = ""
        try:
            for key in todo:
                self.check_cancelled()
                with session_scope() as db:
                    step = db.scalar(select(RunStep).where(RunStep.run_id == self.run_id, RunStep.key == key))
                    step.status, step.started_at, step.attempts, step.summary = (
                        "running",
                        utcnow(),
                        step.attempts + 1,
                        "",
                    )
                summary, failed = getattr(self, f"step_{key}")()
                self._step(key, status="partial" if failed else "done", summary=summary, finished_at=utcnow())
            if self.context.get("awaiting"):
                status = "awaiting_approval"
        except Cancelled:
            status, error = "cancelled", "Stopped by you."
        except (NeedsInput, LLMError) as exc:
            status, error = "failed", str(exc)
        except Exception as exc:
            log.exception("run %s failed at %s", self.run_id, key)
            status, error = (
                "failed",
                f"Unexpected problem in “{TITLES[key][0] if key else 'start'}” ({type(exc).__name__}). Details are in the server log.",
            )
        if status in ("failed", "cancelled") and key:
            self._step(key, status="failed" if status == "failed" else "waiting", summary=error, finished_at=utcnow())
        with session_scope() as db:
            run = db.get(Run, self.run_id)
            run.status, run.error, run.finished_at = status, error, utcnow()
            audit(db, self.user_id, f"run.{status}", f"run:{self.run_id}", actor="agent")
            if self.context.get("kind") == "full" and status in ("completed", "awaiting_approval"):
                facts = {"new_jobs": len(self.context.get("new_jobs", [])), "waiting": self.context.get("awaiting", 0)}
                emit(db, self.user_id, "search.finished", key=f"run:{self.run_id}", **facts)

    # --- 1 and 2: resume and profile ---
    def step_resume(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            doc = current_resume(db, self.user_id)
            known = current_profile(db, self.user_id)
        if not doc:
            raise NeedsInput("Upload your resume to begin.")
        if known and known.resume_id == doc.id:
            return f"Using {doc.filename}, already analysed", False
        data, dropped = resume.build_profile(self.llm, doc.raw_text)
        if not data.experience and not data.skills:
            raise NeedsInput(
                "No work history or skills were found in this file. Check that it is your resume, then upload it again."
            )
        with session_scope() as db:
            db.add(
                Profile(user_id=self.user_id, resume_id=doc.id, data=data.model_dump(), analysis={"left_out": dropped})
            )
            audit(db, self.user_id, "profile.created", f"resume:{doc.id}", actor="agent")
        for d in dropped[:5]:
            self.say("resume", f"Left out because it is not in the resume text. {d}", "warning")
        counts = ((len(data.experience), "role"), (len(data.projects), "project"), (len(data.all_skills()), "skill"))
        return ", ".join(f"{n} {word}{'' if n == 1 else 's'}" for n, word in counts), False

    def step_profile(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            row, data = self.profile(db)
            prefs = load_prefs(db, self.user_id)
        if "strengths" not in row.analysis:
            analysis = resume.analyse(self.llm, data, prefs)
            with session_scope() as db:
                fresh = db.get(Profile, row.id)
                fresh.analysis = {**fresh.analysis, **analysis}
        return f"{data.current_role or 'Profile ready'}, {data.total_years:g} years, {data.level.lower()}", False

    # --- 3 and 4: discovery ---
    def step_discover(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            _, data = self.profile(db)
            prefs = load_prefs(db, self.user_id)
            creds = {
                n: credential(db, self.user_id, n)
                for n in ("adzuna_app_id", "adzuna_app_key", "jooble_api_key", "rapidapi_key")
            }
            added = plugin_sources.for_user(db, self.user_id)
        when = f", posted {WINDOW_WORDS}"  # prefs.max_age_days is always 1 to match
        plan = discovery.plan_search(self.llm, data, prefs)
        self.say("discover", f"Searching for {', '.join(plan.titles)}{when}")
        ids: list[int] = []
        failures = new = 0
        for round_no in range(2):
            self.check_cancelled()
            results = discovery.run_sources(SearchContext(self.http, plan, prefs.model_dump(), creds), prefs, added)
            if round_no == 0 and (alerts := self._alert_jobs()):
                results.append(alerts)
            everything = discovery.merge([j for r in results for j in r.jobs])
            keep = {k: m for k, m in everything.items() if discovery.is_relevant(m.job, plan, prefs, dated=True)}
            titled = len(keep)
            keep = {
                k: m
                for k, m in keep.items()
                if not discovery.resume_mismatch(m.job.title, m.job.description, plan, data)
            }
            if titled > len(keep):
                self.say(
                    "discover", f"{titled - len(keep)} left out because they ask for work your resume does not show"
                )
            round_new = 0
            with session_scope() as db:
                fresh_by: dict[str, int] = {}
                for m in keep.values():
                    job, is_new = upsert_job(db, self.user_id, m)
                    if is_new:
                        round_new += 1
                        ids.append(job.id)
                        for s in m.sources:
                            fresh_by[s["source"]] = fresh_by.get(s["source"], 0) + 1
                for r in results:
                    names = {j.source for j in r.jobs}
                    good = sum(any(s["source"] in names for s in m.sources) for m in keep.values())
                    db.add(
                        SearchRecord(
                            user_id=self.user_id,
                            run_id=self.run_id,
                            source=r.source,
                            query=f"{r.query}{when}",
                            found=len(r.jobs),
                            relevant=good,
                            new=sum(fresh_by.get(n, 0) for n in names),
                            error=r.error,
                        )
                    )
                    failures += bool(r.error and not r.jobs)
            new += round_new
            for r in results:
                if r.error:
                    self.say("discover", f"{r.source}: {r.error}", "warning")
            self.say(
                "discover",
                f"{sum(len(r.jobs) for r in results)} listings read, {len(keep)} relevant after removing duplicates, {round_new} new",
            )
            if round_no == 0 and len(keep) < 12:
                wider = discovery.plan_search(self.llm, data, prefs, avoid=plan.titles)
                extra = [t for t in wider.titles if t.lower() not in {x.lower() for x in plan.titles}]
                if extra:
                    plan = SearchPlan(extra, plan.keywords, plan.exclude)
                    self.say("discover", f"Few results, so trying related titles: {', '.join(extra)}")
                    continue
            break
        self.remember(new_jobs=ids, plan={"titles": plan.titles, "keywords": plan.keywords, "exclude": plan.exclude})
        return f"{new} new jobs from {len(results)} sources", failures > 0

    def _alert_jobs(self) -> discovery.SourceResult | None:
        """Jobs from alert emails that LinkedIn, Naukri, Indeed and others already send the user."""
        with SessionLocal() as db:
            if not get_secret(db, self.user_id, "google_token"):
                return None
            try:
                mail = Gmail(self.http, oauth.access_token(db, self.user_id, "google", self.http))
            except oauth.OAuthError as exc:
                return discovery.SourceResult("Job-alert emails", "", [], error=str(exc))
        jobs: list[RawJob] = []
        try:
            for mid in mail.search(inbox.ALERT_QUERY.format(days=7), 15):
                m = mail.message(mid)
                if m["html"]:
                    jobs += inbox.jobs_from_alert(self.llm, m["from"], m["html"])
        except (GmailError, LLMError) as exc:
            return discovery.SourceResult("Job-alert emails", "", jobs, error=str(exc))
        return discovery.SourceResult("Job-alert emails", "last 7 days", jobs)

    def step_extract(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            _, data = self.profile(db)
            prefs = load_prefs(db, self.user_id)
            ids = list(
                db.scalars(
                    select(Job.id).where(Job.user_id == self.user_id, Job.status == "new", Job.match_score.is_(None))
                )
            )
        p = self.context.get("plan") or {}
        fresh = set(self.context.get("new_jobs", []))
        plan = SearchPlan(
            p.get("titles") or prefs.titles or [data.current_role],
            p.get("keywords") or data.all_skills()[:5],
            p.get("exclude") or [],
        )

        def work(db: Session, job_id: int) -> None:
            job = db.get(Job, job_id)
            if job.needs_description and job_id in fresh and not is_blocked_portal(job.apply_url):
                try:
                    page = discovery.job_from_page(job.apply_url, self.fetcher)
                    if page and len(page.description) > len(job.description):
                        job.description, job.apply_url = page.description, page.url
                        job.company_url = job.company_url or page.company_url
                        fill_details(job)
                except FetchError:
                    pass  # stays marked as needing its description
            raw = RawJob(
                source="",
                company=job.company,
                title=job.title,
                url=job.apply_url,
                description=job.description,
                location=job.location,
                posted_at=job.posted_at,
                work_mode=job.work_mode,
                regions=job.regions,
                exp_min=job.exp_min,
            )
            job.prefilter = discovery.prefilter(raw, plan, data, prefs)
            # Checked again now that the full description may have been read, and for jobs found by earlier searches.
            if not job.status_locked and (why := discovery.resume_mismatch(job.title, job.description, plan, data)):
                set_status(db, job, "dismissed", "agent", f"Not a fit for your resume: {why}")

        ok, bad = self.each("extract", ids, work, workers=6)
        with SessionLocal() as db:
            thin = len(list(db.scalars(select(Job.id).where(Job.id.in_(ids), Job.needs_description.is_(True)))))
        return f"{ok} descriptions read" + (f", {thin} need the full text pasted in" if thin else ""), bad > 0

    # --- 5 and 6: matching ---
    def step_score(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            row, data = self.profile(db)
            prefs = load_prefs(db, self.user_id)
            q = (
                select(Job.id)
                .where(
                    Job.user_id == self.user_id,
                    Job.status.in_(("new", "saved", "shortlisted")),
                    Job.needs_description.is_(False),
                )
                .where(Job.match_score.is_(None) | (Job.match_profile_id != row.id))
                .where((Job.prefilter >= 25) | (Job.status != "new"))
                .where(recent() | (Job.status != "new"))  # found jobs older than 24 hours are not shown, so not scored
                .order_by(*self._period_first(), Job.prefilter.desc())
                .limit(prefs.score_per_run)
            )
            if chosen := self.context.get("job_ids"):
                q = (
                    select(Job.id)
                    .where(Job.user_id == self.user_id, Job.id.in_(chosen), Job.needs_description.is_(False))
                    .where(Job.match_score.is_(None) | (Job.match_profile_id != row.id))
                )
            ids = list(db.scalars(q))

        def work(db: Session, job_id: int) -> None:
            job = db.get(Job, job_id)
            job.match = matching.score_job(self.llm, job, data, prefs)
            job.match_score, job.match_profile_id = job.match["score"], row.id
            emit(db, self.user_id, "job.scored", job)
            # A job the user picked stays, whatever its score.
            if not chosen and job.status == "new" and not job.status_locked:
                if job.match_score < min(POOR_MATCH, prefs.min_match):
                    set_status(db, job, "dismissed", "agent", f"Only a {job.match_score}% match with your resume")

        ok, bad = self.each("score", ids, work, workers=4)
        with SessionLocal() as db:
            strong = len(
                [
                    s
                    for s in db.scalars(select(Job.match_score).where(Job.id.in_(ids)))
                    if s is not None and s >= prefs.min_match
                ]
            )
        return (
            f"{ok} jobs compared, {strong} at {prefs.min_match}% or higher" if ids else "No new jobs to compare"
        ), bad > 0

    def step_shortlist(self) -> tuple[str, bool]:
        with session_scope() as db:
            prefs = load_prefs(db, self.user_id)
            jobs = list(
                db.scalars(
                    select(Job)
                    .where(
                        Job.user_id == self.user_id,
                        Job.status == "new",
                        Job.match_score >= prefs.min_match,
                        Job.status_locked.is_(False),
                        recent(),
                    )
                    .order_by(*self._period_first(), Job.match_score.desc(), Job.posted_at.desc())
                    .limit(prefs.shortlist_per_run)
                )
            )
            for job in jobs:
                set_status(db, job, "shortlisted", "agent", f"{job.match_score}% match")
            names = [f"{j.title} at {j.company} ({j.match_score}%)" for j in jobs]
        for n in names:
            self.say("shortlist", f"Shortlisted {n}")
        return (f"{len(names)} shortlisted" if names else f"Nothing new scored {prefs.min_match}% or higher"), False

    def _period_first(self) -> list[Any]:
        """Effort goes to jobs from the last 24 hours before older ones the user acted on."""
        return [(Job.posted_at >= utcnow() - self.period).is_(True).desc()]

    def _shortlisted(self, db: Session) -> list[int]:
        """Jobs to prepare: the ones asked for, or everything shortlisted."""
        chosen = self.context.get("job_ids")
        q = select(Job.id).where(Job.user_id == self.user_id, Job.needs_description.is_(False))
        return list(
            db.scalars(
                q.where(Job.id.in_(chosen))
                if chosen
                else q.where(Job.status == "shortlisted").order_by(Job.match_score.desc())
            )
        )

    # --- 7 to 11: preparation ---
    def _by_employer(self, db: Session, ids: Iterable[int]) -> dict[int, list[int]]:
        """Jobs of one employer together, under the id of the first."""
        groups: dict[str, list[int]] = {}
        for job_id, company in db.execute(select(Job.id, Job.company).where(Job.id.in_(list(ids)))):
            groups.setdefault(company_key(company), []).append(job_id)
        return {g[0]: g for g in groups.values()}

    def step_research(self) -> tuple[str, bool]:
        with SessionLocal() as db:

            def todo(job_id: int) -> bool:
                job = db.get(Job, job_id)
                return job.contacts is None or not contacts.is_fresh(contacts.known_company(db, job), full=True)

            groups = self._by_employer(db, [i for i in self._shortlisted(db) if todo(i)])

        def work(db: Session, first: int) -> str:
            jobs = [db.get(Job, i) for i in groups[first]]
            row = contacts.look_up(db, jobs, self.llm, self.http, self.fetcher, full=True)
            found = {e["email"] for j in jobs for e in research.facts_for(j, row.data)[0] if research.usable(e)}
            site = "official site found" if row.data["website"] else "no official site confirmed"
            return f"{row.name}: {site}, {len(found)} verified recruitment email(s)"

        ok, bad = self.each("research", groups, work)
        return (f"{ok} companies researched" if groups else "Company research is up to date"), bad > 0

    def _documents(
        self, key: str, kind: str, make: Callable[[Job, ProfileData], tuple[dict, dict]], noun: str
    ) -> tuple[str, bool]:
        redo = bool(self.context.get("redo")) and kind in self.context["redo"]
        with SessionLocal() as db:
            _, data = self.profile(db)
            ids = [i for i in self._shortlisted(db) if redo or not latest_document(db, i, kind)]

        def work(db: Session, job_id: int) -> None:
            job = db.get(Job, job_id)
            content, report = make(job, data)
            save_document(db, job, kind, content, report)

        ok, bad = self.each(key, ids, work)
        return (f"{ok} {noun} written" if ids else f"All {noun} are ready"), bad > 0

    def step_tailor(self) -> tuple[str, bool]:
        return self._documents(
            "tailor", "resume", lambda job, data: tailor.tailor_resume(self.llm, data, job), "resumes"
        )

    def step_letters(self) -> tuple[str, bool]:
        return self._documents(
            "letters",
            "cover_letter",
            lambda job, data: letters.write_cover_letter(
                self.llm, data, job, job.company_info.data if job.company_info else None
            ),
            "cover letters",
        )

    def step_channels(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            ids = [i for i in self._shortlisted(db) if latest_document(db, i, "resume")]
            _, data = self.profile(db)
            prefs = load_prefs(db, self.user_id)

        def work(db: Session, job_id: int) -> None:
            job = db.get(Job, job_id)
            guide = research.application_guide(job, job.company_info.data if job.company_info else {})
            app = job.application
            if not app:
                app = Application(
                    user_id=self.user_id,
                    job_id=job.id,
                    channel=guide["recommended"],
                    answers=default_answers(prefs, data),
                )
                job.application = app
            if app.state != "submitted":
                app.guide, app.channel = guide, guide["recommended"]
            cover = latest_document(db, job_id, "cover_letter")
            app.resume_doc_id, app.cover_doc_id = latest_document(db, job_id, "resume").id, cover.id if cover else None

        ok, bad = self.each("channels", ids, work)
        with SessionLocal() as db:
            apps = list(db.scalars(select(Application).where(Application.job_id.in_(ids))))
        by_mail = sum(bool(a.guide.get("email_possible")) for a in apps)
        return (
            f"{ok} application routes confirmed, {by_mail} with a verified email" if ids else "Nothing waiting"
        ), bad > 0

    def step_prepare(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            _, data = self.profile(db)
            prefs = load_prefs(db, self.user_id)
            ids = [
                i
                for i in self._shortlisted(db)
                if (a := db.scalar(select(Application).where(Application.job_id == i))) and a.state != "submitted"
            ]

        rewrite = "email" in (self.context.get("redo") or [])

        def work(db: Session, job_id: int) -> None:
            job = db.get(Job, job_id)
            app = job.application
            if rewrite or not job.outreach:
                company = job.company_info.data if job.company_info else None
                job.outreach = letters.write_outreach(self.llm, data, job, company, has_letter=bool(app.cover_doc_id))
            extra, still_needed = requested_details("\n".join(app.guide.get("instructions", [])), prefs)
            github = next((u for u in data.contact.links if "github.com" in u), "")
            if github and "a link to your GitHub" in still_needed:
                still_needed.remove("a link to your GitHub")
                extra.append(f"GitHub: {github}")
            app.guide = {**app.guide, "still_needed": still_needed}
            subject, body = job.outreach["email_subject"], job.outreach["email_body"]
            if extra:  # the user's own stated details, placed above the sign-off
                body = body.replace("\n\nKind regards,", "\n\n" + "\n".join(extra) + "\n\nKind regards,", 1)
            contact = app.guide.get("email") or {}
            attachments = [i for i in (app.resume_doc_id, app.cover_doc_id) if i]
            mails = [m for m in app.messages if m.kind == "application" and m.state != "declined"]
            draft = next((m for m in mails if m.state in ("draft", "approved", "failed")), None)
            if draft:
                before = (draft.to_email, draft.subject, draft.body, draft.attachment_ids)
                draft.attachment_ids = attachments
                if rewrite:
                    draft.subject, draft.body = subject, body
                if contact and not draft.to_email:
                    draft.to_email, draft.to_evidence = contact["email"], contact
                if before != (draft.to_email, draft.subject, draft.body, draft.attachment_ids):
                    outbox.revoke(draft)
            elif not mails:  # without a verified address the recipient stays empty; it is never guessed
                app.messages.append(
                    Message(
                        user_id=self.user_id,
                        kind="application",
                        to_email=contact.get("email", ""),
                        to_evidence=contact,
                        subject=subject,
                        body=body,
                        attachment_ids=attachments,
                    )
                )
            if app.state == "declined":
                app.state = "pending"
            if job.status in ("new", "saved", "shortlisted"):
                set_status(db, job, "pending", "agent", "Application ready for your approval")

        ok, bad = self.each("prepare", ids, work)
        return (f"{ok} applications ready" if ids else "Nothing to prepare"), bad > 0

    # --- 12 and 13 ---
    def step_approval(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            waiting = len(list(db.scalars(select(Job.id).where(Job.user_id == self.user_id, Job.status == "pending"))))
        self.remember(awaiting=waiting)
        return (
            f"{waiting} waiting for you. Nothing is sent without your approval."
            if waiting
            else "Nothing is waiting for approval"
        ), False

    def step_contacts(self) -> tuple[str, bool]:
        """Employer site, careers page and published contacts for every job that is still open, best matches first."""
        with SessionLocal() as db:
            waiting = list(
                db.scalars(
                    select(Job.id)
                    .where(
                        Job.user_id == self.user_id,
                        Job.contacts.is_(None),
                        Job.description != "",
                        Job.status.not_in(("dismissed", "rejected")),
                        recent() | Job.status.in_(ACTED),  # only jobs the lists show
                    )
                    .order_by(*self._period_first(), Job.match_score.desc().nulls_last(), Job.prefilter.desc())
                )
            )
            place = {job_id: n for n, job_id in enumerate(waiting)}
            groups = [sorted(g, key=place.get) for g in self._by_employer(db, waiting).values()]
        groups.sort(key=lambda g: place[g[0]])
        chosen = {g[0]: g[:POSTS_PER_EMPLOYER] for g in groups[:CONTACTS_PER_RUN]}

        def work(db: Session, first: int) -> None:
            jobs = [db.get(Job, i) for i in chosen[first]]
            contacts.look_up(db, jobs, self.llm, self.http, self.fetcher, full=False)

        ok, bad = self.each("contacts", chosen, work, workers=6)
        with SessionLocal() as db:
            jobs = [db.get(Job, i) for g in chosen.values() for i in g]
            named = sum(bool(j.company_info and research.contact_card(j, j.company_info.data)["email"]) for j in jobs)
        if not chosen:
            return "Contacts are up to date", False
        later = len(groups) - len(chosen)
        return (
            f"{ok} employers checked, {named} of {len(jobs)} jobs have a verified HR address"
            + (f". {later} more employers next time" if later else ""),
            bad > 0,
        )

    def step_track(self) -> tuple[str, bool]:
        with SessionLocal() as db:
            connected = bool(get_secret(db, self.user_id, "google_token"))
        notes, failed = [], False
        if connected:
            try:
                notes.append(f"{self._sync_replies()} new replies")
            except (oauth.OAuthError, GmailError) as exc:
                self.say("track", str(exc), "warning")
                notes.append("Gmail could not be read")
                failed = True
        else:
            notes.append("Connect Gmail to read replies")
        notes.append(f"{self._follow_ups()} follow-ups drafted")
        return ", ".join(notes), failed

    def _sync_replies(self) -> int:
        with SessionLocal() as db:
            mail = Gmail(self.http, oauth.access_token(db, self.user_id, "google", self.http))
            sent = list(
                db.scalars(
                    select(Message).where(
                        Message.user_id == self.user_id, Message.state == "sent", Message.thread_id != ""
                    )
                )
            )
            known = set(db.scalars(select(Reply.gmail_id).where(Reply.user_id == self.user_id)))
        me, found = mail.address().lower(), 0
        for thread_id, app_id in {m.thread_id: m.application_id for m in sent}.items():
            self.check_cancelled()
            for m in mail.thread(thread_id):
                if m["id"] in known or m["from_email"] == me or "SENT" in m["labels"] or "DRAFT" in m["labels"]:
                    continue
                body = m["text"] or research.html_to_text(m["html"])
                with session_scope() as db:
                    app = db.get(Application, app_id)
                    job = db.get(Job, app.job_id)
                    verdict = inbox.classify_reply(self.llm, m["subject"], body, f"{job.title} at {job.company}")
                    db.add(
                        Reply(
                            user_id=self.user_id,
                            application_id=app_id,
                            gmail_id=m["id"],
                            sender=m["from"][:400],
                            subject=m["subject"][:500],
                            body=inbox.strip_quoted(body)[:20000],
                            received_at=m["at"],
                            **verdict,
                        )
                    )
                    if verdict["category"] in ("interview", "offer") and job.status != "interview":
                        set_status(db, job, "interview", "agent", verdict["summary"])
                    elif verdict["category"] == "rejection" and job.status != "rejected":
                        set_status(db, job, "rejected", "agent", verdict["summary"])
                found += 1
        return found

    def _follow_ups(self) -> int:
        made = 0
        with SessionLocal() as db:
            row = current_profile(db, self.user_id)
            if not row:
                return 0
            data, prefs = ProfileData.model_validate(row.data), load_prefs(db, self.user_id)
            due = utcnow() - timedelta(days=prefs.follow_up_days)
            ids = list(
                db.scalars(
                    select(Application.id)
                    .join(Job, Job.id == Application.job_id)
                    .where(Application.user_id == self.user_id, Application.submitted_at < due, Job.status == "applied")
                )
            )
        for app_id in ids:
            with session_scope() as db:
                app = db.get(Application, app_id)
                first = next((m for m in app.messages if m.kind == "application" and m.state == "sent"), None)
                if not first or not first.to_email or app.replies or any(m.kind == "follow_up" for m in app.messages):
                    continue  # one follow-up, and only where there is someone verified to write to
                app.messages.append(
                    Message(
                        user_id=self.user_id,
                        kind="follow_up",
                        to_email=first.to_email,
                        to_evidence=first.to_evidence,
                        subject=f"Re: {first.subject}",
                        body=letters.write_follow_up(self.llm, data, app.job, app.submitted_at),
                    )
                )
                made += 1
        return made


# --- running in the background -----------------------------------------------------------------
class Worker:
    """One run at a time, plus a clock for scheduled searches."""

    def __init__(self) -> None:
        self._queue: queue.Queue[int | None] = queue.Queue()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self._stop.clear()
        with session_scope() as db:  # carry on with anything a restart interrupted
            for run in db.scalars(select(Run).where(Run.status.in_(("queued", "running"))).order_by(Run.id)):
                for s in run.steps:
                    if s.status == "running":
                        s.status = "waiting"
                run.status = "queued"
                self._queue.put(run.id)
            for m in db.scalars(select(Message).where(Message.state == "sending")):
                m.state, m.approved_hash = "uncertain", ""
                m.error = "The app stopped while sending. Check your Gmail Sent folder before trying again."
        automation.recover()
        cfg = get_settings()
        targets = [self._loop, self._workflows] + ([self._clock] if cfg.scheduler_enabled else [])
        targets += [self._mongodb] if cfg.mongodb_uri else []
        self._threads = [threading.Thread(target=t, daemon=True, name=t.__name__) for t in targets]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        self._queue.put(None)
        automation.wake.set()
        mirror.wake.set()

    def submit(self, run_id: int) -> None:
        self._queue.put(run_id)

    def _loop(self) -> None:
        while not self._stop.is_set():
            run_id = self._queue.get()
            if run_id is None:
                return
            try:
                with SessionLocal() as db:
                    run = db.get(Run, run_id)
                    if not run or run.status != "queued":
                        continue
                runner = Runner(run_id)
                try:
                    runner.execute()
                finally:
                    for c in (runner.http, runner.fetcher, runner.llm):
                        c.close()
            except Exception:
                log.exception("run %s crashed", run_id)

    def _workflows(self) -> None:
        automation.loop(self._stop)

    def _mongodb(self) -> None:
        mirror.loop(self._stop)

    def _clock(self) -> None:
        while not self._stop.wait(60):
            try:
                self._due()
            except Exception:
                log.exception("scheduler problem")

    def _due(self) -> None:
        with session_scope() as db:
            for user_id in db.scalars(select(User.id)):
                if active_run(db, user_id) or not current_profile(db, user_id):
                    continue
                prefs = load_prefs(db, user_id)

                def last(kind: str, user_id: int = user_id):
                    rows = db.scalars(select(Run).where(Run.user_id == user_id).order_by(Run.id.desc()).limit(50))
                    return next((r.created_at for r in rows if r.context.get("kind") == kind), None)

                full = last("full")
                if prefs.schedule_enabled and (not full or utcnow() - full > timedelta(hours=prefs.schedule_hours)):
                    create_run(db, user_id, "full", "scheduled", posted="24h")
                    continue
                recent = max((d for d in (full, last("track")) if d), default=None)
                has_open = db.scalar(
                    select(Message.id).where(Message.user_id == user_id, Message.state == "sent").limit(1)
                )
                if (
                    has_open
                    and get_secret(db, user_id, "google_token")
                    and (not recent or utcnow() - recent > timedelta(hours=3))
                ):
                    create_run(db, user_id, "track", "scheduled")


worker = Worker()


def active_run(db: Session, user_id: int) -> Run | None:
    return db.scalar(
        select(Run)
        .where(Run.user_id == user_id, Run.status.in_(("queued", "running")))
        .order_by(Run.id.desc())
        .limit(1)
    )


def create_run(db: Session, user_id: int, kind: str, trigger: str, **context: Any) -> Run:
    run = Run(user_id=user_id, trigger=trigger, context={"kind": kind, **context})
    run.steps = [RunStep(seq=i, key=k) for i, k in enumerate(KINDS[kind])]
    db.add(run)
    audit(db, user_id, "run.started", kind, actor="user" if trigger == "manual" else "agent")
    db.commit()
    worker.submit(run.id)
    return run
