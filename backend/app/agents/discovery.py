"""Job scout: plans the search, runs every source, merges duplicates, and widens the net when too little turns up."""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel

from ..geo import cities_in, countries_in, location_fit
from ..llm.client import LLM, untrusted
from ..net.fetch import SafeFetcher, host_of
from ..schemas import Preferences, ProfileData
from ..sources.base import (
    RawJob,
    SearchContext,
    SearchPlan,
    is_excluded,
    is_generic,
    parse_date,
    title_passes,
    title_relevance,
)
from ..sources.careers import DEFAULT_BOARDS, Board, search_boards
from ..sources.registry import SOURCES, Source
from ..text import (
    company_key,
    find_skills,
    has_term,
    html_to_text,
    infer_work_mode,
    parse_experience,
    parse_salary,
    title_key,
)

# Seniority words above the candidate's experience: (fewer years than this, words). A junior is not shown Staff roles.
_ABOVE = (
    (3, ("senior", "sr", "staff", "principal", "lead", "manager", "head", "architect", "director", "vp", "chief")),
    (6, ("staff", "principal", "manager", "head", "architect", "director", "vp", "chief")),
    (10, ("director", "vp", "chief")),
)
_OWN_LEVEL = (
    "junior",
    "jr",
    "entry level",
    "entry-level",
    "entry",
    "associate",
    "graduate",
)  # never excluded for a junior
# Technologies job titles name. A title naming one the resume never mentions is a different job, such as
# "Backend Developer (Go/Java)" for a MERN developer.
STACK_WORDS = (
    "java", "golang", "go", "rust", "c", "c++", "c#", ".net", "dotnet", "asp.net", "php", "laravel", "ruby", "rails",
    "python", "django", "scala", "kotlin", "swift", "ios", "android", "flutter", "angular", "vue", "sap", "salesforce",
    "servicenow", "embedded", "firmware", "mainframe", "cobol", "perl", "elixir", "haskell", "unity", "unreal",
)  # fmt: skip


def beyond_profile(profile: ProfileData) -> list[str]:
    """Title words that mark a job above the candidate's level or in a stack their resume never mentions."""
    years = profile.total_years
    above = next((words for limit, words in _ABOVE if 0 < years < limit), ())
    evidence = profile.evidence()
    return [*above, *(t for t in STACK_WORDS if not has_term(evidence, t))]


class _Plan(BaseModel):
    broad_title: str
    titles: list[str]
    keywords: list[str]
    exclude_title_words: list[str]


def plan_search(llm: LLM, profile: ProfileData, prefs: Preferences, avoid: list[str] | None = None) -> SearchPlan:
    """Titles the user chose always come first. The model adds close variants."""
    ask = (
        f"Preferred titles from the candidate: {', '.join(prefs.titles) or 'none given'}\n"
        f"{untrusted('profile', profile.brief()[:7000])}"
    )
    if avoid:
        ask += f"\n\nThese searches found too little: {', '.join(avoid)}. Suggest broader or neighbouring titles that still fit this background."
    got = llm.structured(
        "job-scout",
        "You plan job-board searches. 'broad_title': the one general title most employers use when they hire for this work, such as "
        "'Software Engineer' for a backend developer or 'Accountant' for an accounts payable specialist. 'titles': 4 to 6 short job titles employers really use that suit this candidate now, most "
        "relevant first, no seniority words, no company names. 'keywords': the candidate's 5 strongest skills, single terms taken "
        "from the profile. 'exclude_title_words': words in job titles that signal a wrong level or field for this candidate, such "
        "as 'intern' or 'director'.",
        ask,
        _Plan,
        tier="fast",
        max_tokens=500,
    )
    evidence = profile.evidence()
    titles = list(
        dict.fromkeys(
            [
                *([] if avoid else prefs.titles),
                *(re.sub(r"\s+", " ", t).strip()[:60] for t in [got.broad_title, *got.titles]),
            ]
        )
    )
    keywords = [k for k in dict.fromkeys(got.keywords) if has_term(evidence, k)] or profile.all_skills()[:5]
    own = set(_OWN_LEVEL) if 0 < profile.total_years < 3 else set()
    exclude = [
        w
        for w in dict.fromkeys([*got.exclude_title_words, *beyond_profile(profile)])
        if w.lower().strip() not in own and not any(has_term(t, w) for t in titles)
    ]
    exclude = list(dict.fromkeys([*prefs.exclude_titles, *exclude]))  # the user's own always apply
    return SearchPlan(
        titles=[t for t in titles if t][:7] or [profile.current_role], keywords=keywords[:6], exclude=exclude
    )


# Asked for in most job posts, so sharing them says nothing about whether the work fits.
_EVERYWHERE = {"Git", "GitHub", "Agile", "Scrum", "Kanban", "Jira", "Confluence", "REST APIs", "CI/CD"}


def _spell_out(text: str) -> str:
    """Name the skills behind "MERN" and "MEAN", so a post that says only that still shows its stack."""
    text = re.sub(r"\bMERN\b", "MERN (MongoDB, Express.js, React, Node.js)", text)
    return re.sub(r"\bMEAN\b", "MEAN (MongoDB, Express.js, Angular, Node.js)", text)


def resume_mismatch(title: str, description: str, plan: SearchPlan, profile: ProfileData) -> str:
    """Why this job is not the candidate's kind of work, or "" when it may be. Plain reading, no AI.

    A title such as "Software Engineer" covers every stack, so it counts only when the post also names skills from the
    resume. A title that names the candidate's own line of work passes unless the post clearly asks for another stack.
    """
    evidence = _spell_out(profile.evidence())

    def split(text: str) -> tuple[list[str], list[str]]:
        asked = [s for s in find_skills(_spell_out(text)) if s not in _EVERYWHERE]
        asked = [s for s in asked if not any(s != o and has_term(o, s) for o in asked)]  # "React Native" is not "React"
        return asked, [s for s in asked if has_term(evidence, s)]

    named, own = split(title)
    if named and not own:
        return f"the title asks for {' and '.join(named[:3])}, which your resume does not show"
    asked, shared = split(f"{title}\n{description}")
    if len(asked) >= 4 and len(shared) / len(asked) < 0.25:
        return f"it asks for {', '.join([s for s in asked if s not in shared][:4])}, which your resume does not show"
    specific = [t for t in plan.titles if not is_generic(t)]
    if not shared and title_relevance(title, specific) < 0.6:
        return "the title is general and the post names none of your main skills"
    return ""


# --- merging ---------------------------------------------------------------------------------
def _place_key(job: RawJob) -> str:
    if job.work_mode == "remote":
        return "remote"
    cities = sorted(cities_in(job.location))
    return (
        cities[0]
        if cities
        else next(iter(sorted(countries_in(job.location))), "") or re.sub(r"\W+", "", job.location.lower())[:40]
    )


def fingerprint(job: RawJob) -> str:
    return hashlib.sha256(f"{company_key(job.company)}|{title_key(job.title)}|{_place_key(job)}".encode()).hexdigest()


FIRST_PARTY = {"Greenhouse", "Lever", "Ashby", "SmartRecruiters", "Career page"}


def link_id(url: str) -> str:
    """A link without its tracking parameters."""
    p = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(p.query) if not re.match(r"utm_|ref$|source$|src$|trk|gh_src|lever-", k)]
    return f"{host_of(url)}{p.path.rstrip('/')}?{urlencode(query)}".lower()


@dataclass
class Merged:
    job: RawJob
    sources: list[dict[str, str]] = field(default_factory=list)


def merge(jobs: list[RawJob]) -> dict[str, Merged]:
    """One entry per real opening. The employer's own listing wins over a board's copy."""
    out: dict[str, Merged] = {}
    by_link: dict[str, str] = {}
    ordered = sorted(jobs, key=lambda j: (j.source not in FIRST_PARTY, j.partial, -len(j.description)))
    for j in ordered:
        if not j.company.strip() or not j.title.strip() or not j.url.startswith("http"):
            continue
        key = by_link.get(link_id(j.url)) or fingerprint(j)
        src = {"source": j.source, "url": j.url}
        if key in out:
            kept = out[key]
            if all(s["source"] != j.source for s in kept.sources):  # one link per site, even if it lists it twice
                kept.sources.append(src)
            have = kept.job
            have.regions = list(dict.fromkeys([*have.regions, *j.regions]))
            if have.source not in FIRST_PARTY or not have.posted_at:  # a board's copy can carry a later date
                have.posted_at = max((d for d in (have.posted_at, j.posted_at) if d), default=None)
            if not have.salary[0]:
                have.salary = j.salary
            have.company_url = have.company_url or j.company_url
        else:
            out[key] = Merged(j, [src])
        by_link.setdefault(link_id(j.url), key)
    return out


# --- searching -------------------------------------------------------------------------------
@dataclass
class SourceResult:
    source: str
    query: str
    jobs: list[RawJob]
    relevant: int = 0
    error: str = ""


def boards_for(prefs: Preferences) -> list[Board]:
    own = [Board(b.ats, b.token, b.name, b.website) for b in prefs.boards]
    seen = {(b.ats, b.token.lower()) for b in own}
    return own + [b for b in (DEFAULT_BOARDS if prefs.default_boards else []) if (b.ats, b.token.lower()) not in seen]


def wants(job: RawJob, prefs: dict[str, Any]) -> tuple[float, str]:
    mode = job.work_mode or infer_work_mode(
        job.location, job.title, job.description if len(job.description) > 300 else ""
    )
    regions = [*job.regions, job.title] if mode == "remote" else job.regions
    return location_fit(job.location, mode, regions, prefs)


def run_sources(ctx: SearchContext, prefs: Preferences, extra: list[Source] | None = None) -> list[SourceResult]:
    """Every source runs in parallel. One failing never stops the others."""
    p = prefs.model_dump()
    query = ", ".join(ctx.plan.titles)
    active = [
        s
        for s in [*SOURCES, *(extra or [])]
        if s.key not in prefs.disabled_sources
        and all(ctx.creds.get(n) for n in s.needs)
        and not (s.remote_only and "remote" not in prefs.work_modes)
    ]

    def one(src) -> SourceResult:
        try:
            jobs = src.search(ctx)
        except Exception as exc:  # third-party responses can break in any way
            message = str(exc) if type(exc).__name__ == "FetchError" else f"unexpected response ({type(exc).__name__})"
            return SourceResult(src.label, query, [], error=message[:300])
        return SourceResult(src.label, query, jobs)

    def careers() -> SourceResult:
        boards = boards_for(prefs)
        jobs, problems = search_boards(ctx, boards, lambda j: wants(j, p)[0] > 0)
        return SourceResult(f"Career pages ({len(boards)} companies)", query, jobs, error="; ".join(problems)[:600])

    with ThreadPoolExecutor(8) as pool:
        tasks = [pool.submit(one, s) for s in active]
        if "careers" not in prefs.disabled_sources and boards_for(prefs):
            tasks.append(pool.submit(careers))
        return [t.result() for t in tasks]


def is_relevant(job: RawJob, plan: SearchPlan, prefs: Preferences, dated: bool = False) -> bool:
    """`dated` also drops jobs with no posting date, for a search limited to a period."""
    if not title_passes(job.title, plan):
        return False
    if company_key(job.company) in {company_key(c) for c in prefs.exclude_companies}:
        return False
    if dated and not job.posted_at:
        return False
    if job.posted_at and job.posted_at < datetime.now(UTC) - timedelta(days=prefs.max_age_days):
        return False
    return wants(job, prefs.model_dump())[0] > 0


# --- job details -----------------------------------------------------------------------------
def prefilter(job: RawJob, plan: SearchPlan, profile: ProfileData, prefs: Preferences) -> float:
    """A cheap 0-100 estimate that decides which jobs are worth a full AI comparison."""
    if is_excluded(job.title, plan.exclude):
        return 0
    evidence = profile.evidence()
    asked = find_skills(job.description)
    overlap = sum(has_term(evidence, s) for s in asked) / len(asked) if asked else 0.3
    low, _ = parse_experience(job.description)
    low = job.exp_min if low is None else low
    gap = max(0.0, (low or 0) - profile.total_years)
    age = (datetime.now(UTC) - job.posted_at).days if job.posted_at else 20
    score = (
        40 * title_relevance(job.title, plan.titles)
        + 40 * overlap
        + 12 * max(0, 1 - age / 30)
        + 8 * wants(job, prefs.model_dump())[0]
    )
    return round(max(0, score - 15 * gap), 1)


def json_ld_job(markup: str) -> dict[str, Any] | None:
    """Structured data that career pages publish for search engines (schema.org JobPosting)."""
    for tag in BeautifulSoup(markup, "html.parser").find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and "JobPosting" in str(item.get("@type")):
                return item
    return None


def job_from_page(url: str, fetcher: SafeFetcher) -> RawJob | None:
    """Read one public job page. Returns None when the page does not describe a job in a standard way."""
    page = fetcher.page(url)
    item = json_ld_job(page.html)
    if not item:
        return None
    org = item.get("hiringOrganization") or {}
    org = org if isinstance(org, dict) else {"name": str(org)}
    places = item.get("jobLocation") or []
    names = []
    for p in places if isinstance(places, list) else [places]:
        a = p.get("address") if isinstance(p, dict) else None
        if isinstance(a, dict):
            country = a.get("addressCountry")
            country = country.get("name") if isinstance(country, dict) else country
            names.append(", ".join(str(x) for x in (a.get("addressLocality"), a.get("addressRegion"), country) if x))
        elif a:
            names.append(str(a))
    limits = item.get("applicantLocationRequirements") or []
    regions = [
        str(x.get("name"))
        for x in (limits if isinstance(limits, list) else [limits])
        if isinstance(x, dict) and x.get("name")
    ]
    text = html_to_text(str(item.get("description") or ""))
    return RawJob(
        source="Career page",
        company=str(org.get("name") or ""),
        title=html_to_text(str(item.get("title") or "")),
        url=page.url,
        description=text,
        location="; ".join(dict.fromkeys(names)),
        regions=regions,
        posted_at=parse_date(item.get("datePosted")),
        work_mode="remote" if "TELECOMMUTE" in str(item.get("jobLocationType")) else "",
        salary=parse_salary(text),
        company_url=str(org.get("sameAs") or org.get("url") or "") if "linkedin" not in str(org.get("sameAs")) else "",
    )
