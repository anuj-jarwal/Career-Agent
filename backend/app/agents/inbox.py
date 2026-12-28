"""Inbox agent: reads replies to applications and job-alert emails the user already receives."""

from __future__ import annotations

import re
from typing import Literal

from bs4 import BeautifulSoup
from pydantic import BaseModel

from ..llm.client import LLM, untrusted
from ..net.fetch import host_of, on_domain
from ..sources.base import RawJob
from ..text import html_to_text, squeeze

Category = Literal["interview", "offer", "rejection", "info_request", "acknowledgement", "other"]


class _Verdict(BaseModel):
    category: Category
    summary: str
    quote: str


def strip_quoted(body: str) -> str:
    """Drop the earlier messages quoted under a reply, which would otherwise be read as the reply."""
    cut = re.search(
        r"\n\s*(?:On .{5,200}wrote:|-{2,}\s*Original Message|From:\s.+\n(?:Sent|Date|To):|_{10,})", body, re.S
    )
    body = body[: cut.start()] if cut else body
    return squeeze("\n".join(x for x in body.splitlines() if not x.lstrip().startswith(">")))


def classify_reply(llm: LLM, subject: str, body: str, role: str) -> dict[str, str]:
    text = strip_quoted(body)[:5000]
    got = llm.structured(
        "inbox",
        "Classify an email received about a job application. interview: invites to or schedules a call, interview or test. offer: offers the job. "
        "rejection: says the application will not proceed. info_request: asks the candidate for something. acknowledgement: only confirms receipt. "
        "other: anything else. 'summary': one sentence with any date, time or deadline. 'quote': the exact sentence that decided it.",
        f"Role: {role}\n{untrusted('email', f'Subject: {subject}{chr(10)}{chr(10)}{text}')}",
        _Verdict,
        tier="fast",
        max_tokens=300,
        temperature=0,
    )
    flat = re.sub(r"\W+", " ", f"{subject} {text}".lower())
    quote = got.quote.strip()
    supported = bool(quote) and re.sub(r"\W+", " ", quote.lower()).strip() in flat
    # A status change needs words that are really in the email.
    category = got.category if supported or got.category in ("acknowledgement", "other") else "other"
    return {"category": category, "summary": got.summary.strip(), "evidence": quote if supported else ""}


# --- job alerts ------------------------------------------------------------------------------
ALERT_SENDERS = {
    "linkedin.com": "LinkedIn",
    "indeed.com": "Indeed",
    "naukri.com": "Naukri.com",
    "foundit.in": "Foundit",
    "wellfound.com": "Wellfound",
    "instahyre.com": "Instahyre",
    "glassdoor.com": "Glassdoor",
}
ALERT_QUERY = (
    "newer_than:{days}d {{from:jobalerts-noreply@linkedin.com from:jobs-listings@linkedin.com from:jobs-noreply@linkedin.com from:alert@indeed.com "
    "from:donotreply@jobalert.indeed.com from:naukri.com from:foundit.in from:wellfound.com from:instahyre.com from:noreply@glassdoor.com}} "
    "subject:(job OR jobs OR hiring OR opportunities OR alert OR role OR roles)"
)


class _AlertJob(BaseModel):
    title: str
    company: str
    location: str
    link: int


class _AlertJobs(BaseModel):
    jobs: list[_AlertJob]


def jobs_from_alert(llm: LLM, sender: str, html: str) -> list[RawJob]:
    """Read the jobs listed in one alert email. Links are chosen by number, so they cannot be made up."""
    domain = re.search(r"@([\w.-]+)", sender)
    portal = next((name for d, name in ALERT_SENDERS.items() if domain and on_domain(domain[1].lower(), d)), "")
    if not portal:
        return []
    soup = BeautifulSoup(html, "html.parser")
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        if (
            a["href"].startswith("http")
            and a.get_text(strip=True)
            and any(on_domain(host_of(a["href"]), d) for d in ALERT_SENDERS)
        ):
            links.append(a["href"])
            a.insert(0, f"[L{len(links)}] ")
    if not links:
        return []
    got = llm.structured(
        "inbox",
        "List the job openings in this job-alert email. 'link' is the number in the [L..] marker on that job's title. Skip buttons, ads, settings links "
        "and anything without both a job title and a company.",
        untrusted("email", html_to_text(str(soup))[:14000]),
        _AlertJobs,
        tier="fast",
        max_tokens=1800,
        temperature=0,
    )
    body = re.sub(r"\W+", " ", html_to_text(html).lower())
    out = []
    for j in got.jobs:
        real = all(re.sub(r"\W+", " ", v.lower()).strip() in body for v in (j.title, j.company) if v.strip())
        if j.title.strip() and j.company.strip() and real and 1 <= j.link <= len(links):
            out.append(
                RawJob(
                    source=f"{portal} (job alert)",
                    company=j.company.strip(),
                    title=j.title.strip(),
                    url=links[j.link - 1],
                    location=j.location.strip(),
                    partial=True,
                )
            )
    return out
