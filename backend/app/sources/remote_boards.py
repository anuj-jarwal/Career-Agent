"""Job boards with free public APIs or feeds. No key needed."""

from __future__ import annotations

import re
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup
from defusedxml import ElementTree

from ..net.fetch import api_request
from ..text import has_term, html_to_text, parse_salary
from .base import RawJob, SearchContext, parse_date, title_passes


def remotive(ctx: SearchContext) -> list[RawJob]:
    jobs: dict[int, RawJob] = {}
    for q in ctx.plan.queries[:3]:
        data = api_request(ctx.client, "https://remotive.com/api/remote-jobs", params={"search": q, "limit": 60}).json()
        for j in data.get("jobs", []):
            text = html_to_text(j.get("description", ""))
            jobs[j["id"]] = RawJob(
                source="Remotive",
                company=j["company_name"],
                title=j["title"],
                url=j["url"],
                description=text,
                location=j.get("candidate_required_location") or "",
                regions=[j.get("candidate_required_location") or ""],
                posted_at=parse_date(j.get("publication_date")),
                work_mode="remote",
                salary=parse_salary(f"{j.get('salary') or ''}\n{text}"),
            )
    return list(jobs.values())


def remoteok(ctx: SearchContext) -> list[RawJob]:
    jobs: dict[str, RawJob] = {}
    tags = [re.sub(r"[^a-z0-9]+", "-", k.lower()).strip("-") for k in ctx.plan.keywords[:2]]
    for tag in dict.fromkeys(tags):
        data = api_request(ctx.client, "https://remoteok.com/api", params={"tag": tag}).json()
        for j in data:
            if not j.get("position"):
                continue  # the first item is a legal notice
            low, high = j.get("salary_min") or None, j.get("salary_max") or None
            where = j.get("location") or ""
            jobs[str(j["id"])] = RawJob(
                source="Remote OK",
                company=j.get("company") or "",
                title=j["position"],
                url=j["url"],
                description=html_to_text(j.get("description", "")),
                location=where,
                regions=[where] if where else [],
                posted_at=parse_date(j.get("date")),
                work_mode="remote",
                salary=(low, high, "USD") if low else (None, None, ""),
            )
    return list(jobs.values())


def jobicy(ctx: SearchContext) -> list[RawJob]:
    jobs: dict[int, RawJob] = {}
    for q in [*ctx.plan.keywords[:2], *ctx.plan.queries[:1]]:
        data = api_request(ctx.client, "https://jobicy.com/api/jobs", params={"count": 50, "tag": q}).json()
        for j in data.get("jobs") or []:
            salary = (j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency") or "")
            text = html_to_text(j.get("jobDescription") or "")
            jobs[j["id"]] = RawJob(
                source="Jobicy",
                company=j["companyName"],
                title=html_to_text(j["jobTitle"]),
                url=j["url"],
                description=text,
                location=j.get("jobGeo") or "",
                regions=[j.get("jobGeo") or ""],
                posted_at=parse_date(j.get("pubDate")),
                work_mode="remote",
                salary=salary
                if salary[0] and j.get("salaryPeriod", "yearly") in ("yearly", "annual")
                else parse_salary(text),
            )
    return list(jobs.values())


def himalayas(ctx: SearchContext) -> list[RawJob]:
    jobs: dict[str, RawJob] = {}
    # Best matches first misses new posts and newest first misses strong older ones, so read both.
    recent_only = ctx.prefs.get("max_age_days", 30) <= 1
    orders = [{"sort": "recent"}] if recent_only else [{"sort": "recent"}, {}]
    for q, order in [(q, o) for q in ctx.plan.queries[:3] for o in orders]:
        data = api_request(ctx.client, "https://himalayas.app/jobs/api/search", params={"q": q} | order).json()
        for j in data.get("jobs", []):
            limits = [str(x) for x in j.get("locationRestrictions") or []]
            yearly = j.get("salaryPeriod") == "annual" and j.get("minSalary")
            jobs[j["guid"]] = RawJob(
                source="Himalayas",
                company=j["companyName"],
                title=j["title"],
                url=j["guid"],
                apply_url=j.get("applicationLink") or "",
                description=html_to_text(j.get("description", "")),
                location=", ".join(limits) or "Worldwide",
                regions=limits or ["Worldwide"],
                posted_at=parse_date(j.get("pubDate")),
                work_mode="remote",
                salary=(j["minSalary"], j.get("maxSalary"), j.get("currency") or "") if yearly else (None, None, ""),
            )
    return list(jobs.values())


def arbeitnow(ctx: SearchContext) -> list[RawJob]:
    data = api_request(ctx.client, "https://www.arbeitnow.com/api/job-board-api").json()
    return [
        RawJob(
            source="Arbeitnow",
            company=j["company_name"],
            title=j["title"],
            url=j["url"],
            description=html_to_text(j["description"]),
            location=j.get("location") or "",
            posted_at=parse_date(j.get("created_at")),
            work_mode="remote" if j.get("remote") else "",
        )
        for j in data.get("data", [])
        if title_passes(j["title"], ctx.plan)
    ]


def weworkremotely(ctx: SearchContext) -> list[RawJob]:
    root = ElementTree.fromstring(api_request(ctx.client, "https://weworkremotely.com/remote-jobs.rss").content)
    jobs = []
    for item in root.iter("item"):

        def get(tag: str, item=item) -> str:
            return (item.findtext(tag) or "").strip()

        company, _, title = get("title").partition(":")
        if not title or not title_passes(title, ctx.plan):
            continue
        text = html_to_text(get("description"))
        jobs.append(
            RawJob(
                source="We Work Remotely",
                company=company.strip(),
                title=title.strip(),
                url=get("link"),
                description=text,
                location=get("region"),
                regions=[get("region")],
                work_mode="remote",
                salary=parse_salary(text),
                posted_at=parsedate_to_datetime(get("pubDate")) if get("pubDate") else None,
            )
        )
    return jobs


def hn_hiring(ctx: SearchContext) -> list[RawJob]:
    """The monthly "Who is hiring?" thread, where companies post roles themselves."""
    api = "https://hn.algolia.com/api/v1/search_by_date"
    stories = api_request(ctx.client, api, params={"tags": "story,author_whoishiring", "hitsPerPage": 6}).json()["hits"]
    story = next((s for s in stories if "who is hiring" in s["title"].lower()), None)
    if not story:
        return []
    sid = int(story["objectID"])
    hits = api_request(ctx.client, api, params={"tags": f"comment,story_{sid}", "hitsPerPage": 1000}).json()["hits"]
    jobs = []
    for h in hits:
        if h.get("parent_id") != sid:
            continue
        text = html_to_text((h.get("comment_text") or "").replace("<p>", "<p></p>\n"))
        head = text.split("\n", 1)[0]
        parts = [p.strip() for p in head.split("|") if p.strip()]
        if len(parts) < 3:
            continue
        role = next((p for p in parts[1:] if title_passes(p, ctx.plan)), None)
        if not role or not any(has_term(text, k) for k in ctx.plan.keywords):
            continue
        remote = re.search(r"\bremote\b", head, re.I)
        limit = re.search(r"remote\s*\(([^)]*)\)", head, re.I)
        places = [
            p
            for p in parts[1:]
            if p != role
            and re.search(r"remote|onsite|on-site|hybrid|,|\b[A-Z]{2,}\b", p, re.I)
            and len(p) < 90
            and not re.search(r"https?:|full[- ]time|part[- ]time|[$€£₹]", p, re.I)
        ]
        link = BeautifulSoup(h.get("comment_text") or "", "html.parser").find("a", href=True)
        url = f"https://news.ycombinator.com/item?id={h['objectID']}"
        jobs.append(
            RawJob(
                source="Hacker News: Who is hiring",
                company=re.sub(r"\s*\(.*?\)|https?://\S+", "", parts[0]).strip()[:120],
                title=role[:200],
                url=url,
                apply_url=link["href"] if link else url,
                description=text,
                location="; ".join(places)[:200],
                regions=[limit[1]] if limit else [],
                work_mode="remote" if remote else "",
                posted_at=parse_date(h.get("created_at")),
                salary=parse_salary(text),
            )
        )
    return jobs


# --- feeds added 2026-12-28: free, no key, checked to answer with jobs ---------------------------
_DC_CREATOR = "{http://purl.org/dc/elements/1.1/}creator"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


def _items(ctx: SearchContext, url: str) -> list:
    return list(ElementTree.fromstring(api_request(ctx.client, url).content).iter("item"))


def _get(item, tag: str) -> str:
    return (item.findtext(tag) or "").strip()


def _rss_date(value: str):
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def _role_and_company(title: str) -> tuple[str, str]:
    """Feeds that write "Role at Company". The company comes after the last " at "."""
    role, at, company = html_to_text(title).rpartition(" at ")
    return (role.strip(), company.strip()) if at else ("", "")


def workingnomads(ctx: SearchContext) -> list[RawJob]:
    jobs = []
    for j in api_request(ctx.client, "https://www.workingnomads.com/api/exposed_jobs/").json():
        title = html_to_text(j.get("title") or "")
        if not title or not title_passes(title, ctx.plan):
            continue
        text, where = html_to_text(j.get("description") or ""), (j.get("location") or "").strip()
        jobs.append(
            RawJob(
                source="Working Nomads",
                company=j.get("company_name") or "",
                title=title,
                url=j.get("url") or "",
                description=text,
                location=where,
                regions=[where] if where else [],
                posted_at=parse_date(j.get("pub_date")),
                work_mode="remote",
                salary=parse_salary(text),
            )
        )
    return jobs


def jobspresso(ctx: SearchContext) -> list[RawJob]:
    jobs = []
    for item in _items(ctx, "https://jobspresso.co/feed/?post_type=job_listing"):
        title = html_to_text(_get(item, "title"))
        if not title or not title_passes(title, ctx.plan):
            continue
        company, _, where = _get(item, _DC_CREATOR).partition("<br>")  # "Company<br>⚲&nbsp;Region"
        where = html_to_text(where).replace("⚲", "").strip()
        text = html_to_text(_get(item, _CONTENT) or _get(item, "description"))
        jobs.append(
            RawJob(
                source="Jobspresso",
                company=html_to_text(company),
                title=title,
                url=_get(item, "link"),
                description=text,
                location=where,
                regions=[where] if where else [],
                posted_at=_rss_date(_get(item, "pubDate")),
                work_mode="remote",
                salary=parse_salary(text),
            )
        )
    return jobs


def remotefirstjobs(ctx: SearchContext) -> list[RawJob]:
    """Mostly remote, but some posts are hybrid or on-site, so the work style is read from the text. The feed gives a
    300-character excerpt and the job pages refuse automated reading (HTTP 403, seen 2026-12-28), so the user pastes
    the description of any job worth scoring."""
    jobs = []
    for item in _items(ctx, "https://remotefirstjobs.com/rss/jobs.rss"):
        role, company = _role_and_company(_get(item, "title"))
        if not role or not title_passes(role, ctx.plan):
            continue
        text = html_to_text(_get(item, "description"))
        jobs.append(
            RawJob(
                source="Remote First Jobs",
                company=company,
                title=role,
                url=_get(item, "link"),
                description=text,
                partial=True,
                posted_at=_rss_date(_get(item, "pubDate")),
                salary=parse_salary(text),
            )
        )
    return jobs


def nodesk(ctx: SearchContext) -> list[RawJob]:
    jobs = []
    for item in _items(ctx, "https://nodesk.co/remote-jobs/index.xml"):
        role, company = _role_and_company(_get(item, "title"))
        role = re.sub(r"\s*\(remote\)\s*$", "", role, flags=re.I)
        if not role or not title_passes(role, ctx.plan):
            continue
        text = html_to_text(_get(item, "description"))
        jobs.append(
            RawJob(
                source="NoDesk",
                company=company,
                title=role,
                url=_get(item, "link"),
                description=text,
                posted_at=_rss_date(_get(item, "pubDate")),
                work_mode="remote",
                salary=parse_salary(text),
            )
        )
    return jobs


def _y4w_query(title: str) -> str:
    """Youth4work needs every word to match, so "Full-Stack Developer (MERN Stack)" becomes "Full Stack Developer"."""
    return re.sub(r"\s+", " ", re.sub(r"\(.*?\)|[^\w.+# ]", " ", title.replace("-", " "))).strip()


def _lakhs(value: str) -> tuple[float | None, float | None, str]:
    """ "3-10" lakh a year -> (300000, 1000000, "INR")."""
    found = re.findall(r"\d+(?:\.\d+)?", value or "")
    if not found:
        return (None, None, "")
    low, high = float(found[0]) * 100_000, float(found[-1]) * 100_000
    return (low, high if high != low else None, "INR")


def youth4work(ctx: SearchContext) -> list[RawJob]:
    """Youth4work's public, read-only job search for India, which its terms allow for genuine job seeking. A few
    searches per run: the user's city, all of India if they would move, and work from home. Its dates are days
    without a time."""
    api = "https://mcp.youth4work.com/api/v1/public/tools/search_jobs"
    city = next((p for p in ctx.prefs.get("locations") or [] if p.strip() and p.lower() != "remote"), "")
    asks = [{"city": city}] if city else [{}]
    if city and ctx.prefs.get("open_to_relocate"):
        asks.append({})
    if "remote" in (ctx.prefs.get("work_modes") or ["remote"]):
        asks.append({"type": "work-from-home"})
    queries = list(dict.fromkeys(q for q in map(_y4w_query, ctx.plan.queries[:3]) if q))
    jobs: dict[int, RawJob] = {}
    for q in queries:
        for ask in asks:
            data = api_request(ctx.client, api, method="POST", json={"query": q, **ask}, timeout=30).json()
            for j in data.get("results") or []:
                if not (j.get("id") and j.get("title") and j.get("company") and j.get("url")):
                    continue
                home = j.get("type") == "work-from-home"
                facts = [f"Skills: {j['skills']}" if j.get("skills") else "",
                         f"Experience: {j['experienceYears']} years" if j.get("experienceYears") else "",
                         f"Salary: {j['salaryLakhsPerYear']} lakh a year" if j.get("salaryLakhsPerYear") else ""]  # fmt: skip
                exp = re.match(r"\s*(\d+(?:\.\d+)?)", str(j.get("experienceYears") or ""))
                jobs[int(j["id"])] = RawJob(
                    source="Youth4work",
                    company=str(j["company"]),
                    title=html_to_text(str(j["title"])),
                    url=str(j["url"]),
                    description="\n".join(f for f in facts if f),
                    partial=True,  # the job page has the full description
                    location=", ".join(x for x in (j.get("city"), "India") if x),
                    posted_at=parse_date(j.get("posted")),
                    work_mode="remote" if home else "",
                    salary=_lakhs(str(j.get("salaryLakhsPerYear") or "")),
                    exp_min=float(exp[1]) if exp else None,
                )
    return [j for j in jobs.values() if title_passes(j.title, ctx.plan)]
