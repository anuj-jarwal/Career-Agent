"""Shared types and relevance rules for every job source."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

# Job sites by web address, named as people know them.
SITES = {
    "linkedin.com": "LinkedIn",
    "naukri.com": "Naukri",
    "indeed.com": "Indeed",
    "indeed.co.in": "Indeed",
    "glassdoor.com": "Glassdoor",
    "glassdoor.co.in": "Glassdoor",
    "foundit.in": "Foundit",
    "foundit.com": "Foundit",
    "monsterindia.com": "Monster India",
    "wellfound.com": "Wellfound",
    "angel.co": "Wellfound",
    "instahyre.com": "Instahyre",
    "ziprecruiter.com": "ZipRecruiter",
    "shine.com": "Shine",
    "timesjobs.com": "TimesJobs",
    "cutshort.io": "Cutshort",
    "hirist.tech": "Hirist",
    "news.ycombinator.com": "Hacker News",
    "himalayas.app": "Himalayas",
    "weworkremotely.com": "We Work Remotely",
    "remoteok.com": "Remote OK",
    "remotive.com": "Remotive",
    "jobicy.com": "Jobicy",
    "arbeitnow.com": "Arbeitnow",
    "greenhouse.io": "Greenhouse",
    "lever.co": "Lever",
    "ashbyhq.com": "Ashby",
    "smartrecruiters.com": "SmartRecruiters",
    "myworkdayjobs.com": "Workday",
    "workable.com": "Workable",
    "adzuna.com": "Adzuna",
    "adzuna.in": "Adzuna",
    "jooble.org": "Jooble",
    "youth4work.com": "Youth4work",
}
# "naukri" or "indeed" alone, as some sources write them; not "news" from news.ycombinator.com.
_BRANDS = {d.split(".")[0]: name for d, name in SITES.items() if d.count(".") == 1 or ".co." in d}


def _known(text: str) -> str:
    """A site's usual name, from its name or address as a source gives it ("Naukri.com", "linkedin")."""
    key = text.strip().lower().removeprefix("www.")
    for domain, name in SITES.items():
        if key == domain or key.endswith("." + domain):
            return name
    return _BRANDS.get(key.split(".")[0], text.strip())


def site_name(source: str, url: str) -> str:
    """The site a job was found on: "LinkedIn", not the service that passed it on, such as JSearch or Apify."""
    source = source.strip()
    if source.endswith("(job alert)"):  # an alert email from the site
        return _known(source.removesuffix("(job alert)"))
    if " via " in source:  # an aggregator names where it found the job
        return _known(source.split(" via ")[0])
    host = (urlsplit(url).hostname or "").lower()
    for domain, name in SITES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return source


def found_on(sources: list[dict[str, Any]] | None) -> str:
    """Every site a job was found on, once each, in the order found."""
    names = (site_name(str(s.get("source") or ""), str(s.get("url") or "")) for s in sources or [])
    return ", ".join(dict.fromkeys(n for n in names if n))


@dataclass
class RawJob:
    source: str  # shown to the user, e.g. "Greenhouse" or "LinkedIn via JSearch"
    company: str
    title: str
    url: str  # the listing
    description: str = ""
    location: str = ""
    apply_url: str = ""
    posted_at: datetime | None = None
    work_mode: str = ""
    regions: list[str] = field(default_factory=list)
    salary: tuple[float | None, float | None, str] = (None, None, "")
    exp_min: float | None = None
    company_url: str = ""
    partial: bool = False  # the source only gives an excerpt


@dataclass
class SearchPlan:
    titles: list[str]
    keywords: list[str]
    exclude: list[str] = field(default_factory=list)

    @property
    def queries(self) -> list[str]:
        return self.titles[:4]


@dataclass
class SearchContext:
    client: httpx.Client
    plan: SearchPlan
    prefs: dict[str, Any]
    creds: dict[str, str]


_SYN = {
    "developer": "engineer",
    "programmer": "engineer",
    "dev": "engineer",
    "engineering": "engineer",
    "sde": "software engineer",
    "swe": "software engineer",
    "ml": "machine learning",
    "fullstack": "full stack",
    "full-stack": "full stack",
    "backend": "back end",
    "back-end": "back end",
    "frontend": "front end",
    "front-end": "front end",
    "sr": "senior",
    "jr": "junior",
    "genai": "generative ai",
    "qa": "quality assurance",
    "sdet": "quality assurance engineer",
    "mgr": "manager",
    "ui": "ui",
    "devops": "devops",
}
_ROLE_WORDS = {
    "engineer",
    "manager",
    "analyst",
    "specialist",
    "consultant",
    "lead",
    "associate",
    "executive",
    "architect",
    "designer",
    "scientist",
    "administrator",
    "officer",
    "coordinator",
    "expert",
    "software",
    "head",
    "director",
}
_NOISE = {
    "senior",
    "junior",
    "staff",
    "principal",
    "mid",
    "level",
    "i",
    "ii",
    "iii",
    "iv",
    "and",
    "the",
    "of",
    "a",
    "an",
    "in",
    "for",
    "with",
    "to",
    "at",
    "remote",
    "hybrid",
    "onsite",
    "intern",
    "contract",
    "time",
    "part",
    "entry",
}


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9+#.]+(?:-[a-z]+)?", title.lower())
    out: set[str] = set()
    for w in words:
        out.update(_SYN.get(w, w.replace("-", " ")).split())
    return {w.strip(".") for w in out} - _NOISE - {""}


def title_relevance(title: str, targets: list[str]) -> float:
    """How much of the closest target title appears in this one. Generic role words count for little."""
    have = title_tokens(title)
    best = 0.0
    for target in targets:
        want = title_tokens(target)
        if not want:
            continue
        weight = {w: 0.35 if w in _ROLE_WORDS else 1.0 for w in want}
        best = max(best, sum(v for w, v in weight.items() if w in have) / sum(weight.values()))
    return best


def is_generic(title: str) -> bool:
    """Whether a title says nothing about the field or stack, such as "Software Engineer" or "Application Developer"."""
    return not title_tokens(title) - _ROLE_WORDS - {"application", "applications"}


def is_excluded(title: str, exclude: list[str]) -> bool:
    low = title.lower()
    # Whole words only: "java" does not exclude JavaScript, and "c" does not exclude "C2C" or "e-commerce".
    return any(re.search(rf"(?<![a-z0-9]){re.escape(x.lower())}(?![a-z0-9+#])", low) for x in exclude if x.strip())


def title_passes(title: str, plan: SearchPlan, floor: float = 0.6) -> bool:
    return not is_excluded(title, plan.exclude) and title_relevance(title, plan.titles) >= floor


def parse_date(value: Any) -> datetime | None:
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, int | float) or str(value).isdigit():
            n = float(value)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, UTC)
        d = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00").replace(" UTC", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None
