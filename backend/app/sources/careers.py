"""Company career pages, read through the public job-board APIs their hiring systems publish.

These are first-party listings: complete descriptions and the employer's own application link.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..net.fetch import FetchError, SafeFetcher, api_request
from ..text import html_to_text, parse_salary
from .base import RawJob, SearchContext, parse_date, title_passes


@dataclass(frozen=True)
class Board:
    ats: str  # greenhouse | lever | ashby | smartrecruiters
    token: str
    name: str = ""
    website: str = ""


def _b(ats: str, rows: str) -> list[Board]:
    return [Board(ats, *[c.strip() for c in row.split("|")]) for row in rows.strip().splitlines()]


# Each board was checked against its live API. Users add their own from the Preferences page.
DEFAULT_BOARDS: list[Board] = [
    *_b(
        "greenhouse",
        """
        stripe|Stripe|https://stripe.com
        databricks|Databricks|https://www.databricks.com
        gitlab|GitLab|https://about.gitlab.com
        elastic|Elastic|https://www.elastic.co
        mongodb|MongoDB|https://www.mongodb.com
        datadog|Datadog|https://www.datadoghq.com
        twilio|Twilio|https://www.twilio.com
        okta|Okta|https://www.okta.com
        coinbase|Coinbase|https://www.coinbase.com
        airbnb|Airbnb|https://www.airbnb.com
        figma|Figma|https://www.figma.com
        cloudflare|Cloudflare|https://www.cloudflare.com
        groww|Groww|https://groww.in
        rubrik|Rubrik|https://www.rubrik.com
        zscaler|Zscaler|https://www.zscaler.com
        druva|Druva|https://www.druva.com
        inmobi|InMobi|https://www.inmobi.com
        razorpaysoftwareprivatelimited|Razorpay|https://razorpay.com
        hackerrank|HackerRank|https://www.hackerrank.com
        observeai|Observe.AI|https://www.observe.ai
        slice|slice|https://www.sliceit.com
        sigmoid|Sigmoid|https://www.sigmoid.com
        truecaller|Truecaller|https://www.truecaller.com
        canonical|Canonical|https://canonical.com
        anthropic|Anthropic|https://www.anthropic.com
        commvault|Commvault|https://www.commvault.com""",
    ),
    *_b(
        "lever",
        """
        cred|CRED|https://cred.club
        meesho|Meesho|https://www.meesho.io
        paytm|Paytm|https://paytm.com
        zeta|Zeta|https://www.zeta.tech
        fampay|FamPay|https://fampay.in
        mindtickle|Mindtickle|https://www.mindtickle.com
        jumpcloud|JumpCloud|https://jumpcloud.com
        hevodata|Hevo Data|https://hevodata.com
        veeva|Veeva Systems|https://www.veeva.com
        nium|Nium|https://www.nium.com
        spotify|Spotify|https://www.spotify.com""",
    ),
    *_b(
        "ashby",
        """
        openai|OpenAI|https://openai.com
        sarvam|Sarvam AI|https://www.sarvam.ai
        atlan|Atlan|https://atlan.com
        composio|Composio|https://composio.dev
        langchain|LangChain|https://www.langchain.com
        supabase|Supabase|https://supabase.com
        notion|Notion|https://www.notion.com
        elevenlabs|ElevenLabs|https://elevenlabs.io
        posthog|PostHog|https://posthog.com
        zapier|Zapier|https://zapier.com
        linear|Linear|https://linear.app
        cohere|Cohere|https://cohere.com""",
    ),
    *_b(
        "smartrecruiters",
        """
        Freshworks|Freshworks|https://www.freshworks.com
        BoschGroup|Bosch|https://www.bosch.com
        Experian|Experian|https://www.experian.com
        Swiggy|Swiggy|https://www.swiggy.com
        NielsenIQ|NielsenIQ|https://nielseniq.com
        Wise|Wise|https://wise.com
        ServiceNow|ServiceNow|https://www.servicenow.com
        Canva|Canva|https://www.canva.com
        WesternDigital|Western Digital|https://www.westerndigital.com""",
    ),
]

ATS_LABEL = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters"}
_URLS = {
    "greenhouse": re.compile(
        r"(?:boards(?:-api)?|job-boards)(?:\.eu)?\.greenhouse\.io/(?:v1/boards/|embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)"
    ),
    "lever": re.compile(r"(?:jobs|api)\.lever\.co/(?:v0/postings/)?([A-Za-z0-9_-]+)"),
    "ashby": re.compile(r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([A-Za-z0-9_.%-]+)"),
    "smartrecruiters": re.compile(r"(?:careers|jobs|api)\.smartrecruiters\.com/(?:v1/companies/)?([A-Za-z0-9_-]+)"),
}


def board_from_url(url: str) -> Board | None:
    for ats, rx in _URLS.items():
        if (m := rx.search(url)) and m[1] not in ("embed", "v1", "oneclick-ui"):
            return Board(ats, m[1])
    return None


_HOSTED = {
    "greenhouse": "https://job-boards.greenhouse.io/{}",
    "lever": "https://jobs.lever.co/{}",
    "ashby": "https://jobs.ashbyhq.com/{}",
    "smartrecruiters": "https://careers.smartrecruiters.com/{}",
}


def hosted_page(board: Board) -> str:
    """The public page that lists every opening on an employer's own job board."""
    return _HOSTED[board.ats].format(board.token)


_LEGAL = re.compile(r"\b(private|pvt|limited|ltd|inc|incorporated|llc|llp|gmbh|corp|corporation|plc)\b")


def _full_name(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _LEGAL.sub(" ", company.lower())).strip()


def included_board(company: str) -> Board | None:
    """The included employer with this name. Only the full name counts: "Linear Labs" is not Linear."""
    name = _full_name(company)
    return next((b for b in DEFAULT_BOARDS if name and _full_name(b.name) == name), None)


def detect_board(url: str, fetcher: SafeFetcher) -> Board | None:
    """Find the hiring system behind a careers page."""
    if board := board_from_url(url):
        return board
    page = fetcher.page(url)
    return board_from_url(page.url) or board_from_url(page.html)


def _greenhouse(ctx: SearchContext, b: Board) -> list[RawJob]:
    root = f"https://boards-api.greenhouse.io/v1/boards/{b.token}/jobs"
    out = []
    for j in api_request(ctx.client, root).json().get("jobs", []):
        if not title_passes(j["title"], ctx.plan):
            continue
        out.append(
            RawJob(
                source="Greenhouse",
                company=b.name or j.get("company_name") or b.token,
                title=j["title"].strip(),
                url=j["absolute_url"],
                location=(j.get("location") or {}).get("name") or "",
                posted_at=parse_date(j.get("first_published")),  # updated_at changes on every edit
                company_url=b.website,
                description=f"{root}/{j['id']}",  # replaced by _complete()
            )
        )
    return out


def _lever(ctx: SearchContext, b: Board) -> list[RawJob]:
    out = []
    for j in api_request(ctx.client, f"https://api.lever.co/v0/postings/{b.token}", params={"mode": "json"}).json():
        if not title_passes(j["text"], ctx.plan):
            continue
        cats = j.get("categories") or {}
        lists = "\n".join(f"{x['text']}\n{html_to_text(x['content'])}" for x in j.get("lists") or [])
        text = f"{j.get('descriptionPlain') or ''}\n\n{lists}\n\n{j.get('additionalPlain') or ''}".strip()
        pay = j.get("salaryRange") or {}
        out.append(
            RawJob(
                source="Lever",
                company=b.name or b.token.title(),
                title=j["text"].strip(),
                url=j["hostedUrl"],
                apply_url=j.get("applyUrl") or "",
                description=text,
                location=", ".join(cats.get("allLocations") or [cats.get("location") or ""]),
                posted_at=parse_date(j.get("createdAt")),
                company_url=b.website,
                work_mode={"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}.get(
                    j.get("workplaceType") or "", ""
                ),
                salary=(pay["min"], pay.get("max"), pay.get("currency", ""))
                if pay.get("min") and "year" in pay.get("interval", "")
                else parse_salary(text),
            )
        )
    return out


def _ashby(ctx: SearchContext, b: Board) -> list[RawJob]:
    out = []
    for j in api_request(ctx.client, f"https://api.ashbyhq.com/posting-api/job-board/{b.token}").json().get("jobs", []):
        if not j.get("isListed", True) or not title_passes(j["title"], ctx.plan):
            continue
        places = [j.get("location") or "", *[x.get("location") or "" for x in j.get("secondaryLocations") or []]]
        text = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or "")
        mode = (j.get("workplaceType") or "").lower().replace("-", "")
        out.append(
            RawJob(
                source="Ashby",
                company=b.name or b.token.title(),
                title=j["title"].strip(),
                url=j["jobUrl"],
                apply_url=j.get("applyUrl") or "",
                description=text,
                location=", ".join(p for p in places if p),
                posted_at=parse_date(j.get("publishedAt")),
                company_url=b.website,
                work_mode=mode if mode in ("remote", "hybrid", "onsite") else ("remote" if j.get("isRemote") else ""),
                salary=parse_salary(text),
            )
        )
    return out


def _smartrecruiters(ctx: SearchContext, b: Board) -> list[RawJob]:
    root = f"https://api.smartrecruiters.com/v1/companies/{b.token}/postings"
    out = []
    for q in ctx.plan.queries[:2]:
        for j in api_request(ctx.client, root, params={"q": q, "limit": 100}).json().get("content", []):
            if not title_passes(j["name"], ctx.plan):
                continue
            loc = j.get("location") or {}
            where = loc.get("fullLocation") or ", ".join(
                x for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if x
            )
            if loc.get("country") == "in" and "india" not in where.lower():
                where += ", India"
            out.append(
                RawJob(
                    source="SmartRecruiters",
                    company=b.name or (j.get("company") or {}).get("name") or b.token,
                    title=j["name"].strip(),
                    url=f"https://jobs.smartrecruiters.com/{b.token}/{j['id']}",
                    location=where,
                    posted_at=parse_date(j.get("releasedDate")),
                    work_mode="remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else "",
                    company_url=b.website,
                    description=f"{root}/{j['id']}",
                )
            )
    return list({j.url: j for j in out}.values())


_READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "smartrecruiters": _smartrecruiters}


def _complete(ctx: SearchContext, job: RawJob) -> RawJob:
    """Greenhouse and SmartRecruiters lists omit the description. Fetch it for jobs that passed the title check."""
    if job.source == "Greenhouse":
        d = api_request(ctx.client, job.description, params={"pay_transparency": "true"}).json()
        job.description = html_to_text(d.get("content") or "")
        job.salary = parse_salary(job.description)
        pay = next((p for p in d.get("pay_input_ranges") or [] if p.get("min_cents")), None)
        if pay and pay["min_cents"] / 100 > 10_000:
            job.salary = (
                pay["min_cents"] / 100,
                (pay.get("max_cents") or 0) / 100 or None,
                pay.get("currency_type") or "",
            )
    elif job.source == "SmartRecruiters":
        d = api_request(ctx.client, job.description).json()
        sections = (d.get("jobAd") or {}).get("sections") or {}
        job.description = "\n\n".join(
            f"{s.get('title', '')}\n{html_to_text(s['text'])}"
            for s in sections.values()
            if isinstance(s, dict) and s.get("text")
        )
        job.apply_url = d.get("applyUrl") or job.url
        job.url = d.get("postingUrl") or job.url
        job.salary = parse_salary(job.description)
    return job


def search_boards(
    ctx: SearchContext, boards: list[Board], keep, max_details: int = 120
) -> tuple[list[RawJob], list[str]]:
    """Read every board. `keep(job)` drops jobs in the wrong place before their details are fetched."""
    problems: list[str] = []

    def read(b: Board) -> list[RawJob]:
        try:
            return _READERS[b.ats](ctx, b)
        except (FetchError, KeyError, ValueError, TypeError, AttributeError) as exc:
            problems.append(f"{b.name or b.token}: {exc if isinstance(exc, FetchError) else 'unexpected response'}")
            return []

    def finish(job: RawJob) -> RawJob | None:
        if not job.description.startswith("https://"):
            return job
        try:
            return _complete(ctx, job)
        except (FetchError, KeyError, ValueError, TypeError) as exc:
            problems.append(f"{job.company}: {exc if isinstance(exc, FetchError) else 'unexpected response'}")
            return None

    with ThreadPoolExecutor(10) as pool:
        found = [j for batch in pool.map(read, boards) for j in batch if keep(j)]
        found.sort(key=lambda j: j.posted_at.timestamp() if j.posted_at else 0, reverse=True)
        done = [j for j in pool.map(finish, found[:max_details]) if j]
    return done, problems
