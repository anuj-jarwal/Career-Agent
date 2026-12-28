"""Reads one RSS, Atom or JSON feed of jobs."""

import json
import re
from email.utils import parsedate_to_datetime

from defusedxml import ElementTree


def check(ctx, info):
    entries = read(ctx)
    return (
        f"The feed answers and lists {len(entries)} entries."
        if entries
        else "The feed answers, but lists no jobs right now."
    )


def read(ctx):
    got = ctx.http.get(ctx.settings["url"])
    if got.status in (401, 403):
        ctx.fail(
            f"The feed refused the request (HTTP {got.status}). It may need a sign-in that this plugin cannot give."
        )
    if got.status in (404, 410):
        ctx.fail(f"There is no feed at this address (HTTP {got.status}).")
    text = got.raise_for_status().text
    if text.lstrip()[:1] in "{[":
        try:
            return from_json(ctx, text)
        except ValueError:
            ctx.fail("This address returns JSON that is not a feed of jobs.")
    return from_xml(ctx, text)


def search(ctx, query):
    entries = read(ctx)
    jobs, unnamed = [], 0
    for e in entries:
        title, company = e["title"].strip(), (e["company"] or ctx.settings.get("company", "")).strip()
        if not company and (m := re.match(r"(.{3,120}?)\s+(?:at|@)\s+(.{2,80})$", title)):
            title, company = m[1], m[2]
        if not (title and company and e["url"]):
            unnamed += 1
            continue
        jobs.append({**e, "title": title, "company": company})
    if unnamed:
        ctx.log(f"{unnamed} entries were skipped because they name no company. Fill in Company in the settings.")
    return jobs


def from_json(ctx, text):
    data = json.loads(text)
    rows = data if isinstance(data, list) else next((data[k] for k in ("items", "jobs", "results") if data.get(k)), [])

    def pick(row, *names):
        value = next((row[n] for n in names if row.get(n)), "")
        return str(value.get("name", "")) if isinstance(value, dict) else str(value)

    return [
        {
            "title": pick(r, "title", "position", "name"),
            "company": pick(r, "company", "company_name", "organization", "hiringOrganization"),
            "url": pick(r, "url", "link", "apply_url", "external_url"),
            "description": pick(r, "description", "content_html", "content_text", "summary"),
            "location": pick(r, "location", "candidate_required_location"),
            "posted_at": pick(r, "date_published", "published_at", "datePosted", "date", "pubDate") or None,
        }
        for r in rows
        if isinstance(r, dict)
    ]


def from_xml(ctx, text):
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        ctx.fail("This address does not return a feed. Look for a link called RSS or Feed on the site.")
    out = []
    for item in root.iter():
        if name(item) not in ("item", "entry"):
            continue
        parts = {}
        for child in item:
            value = (child.text or "").strip() or child.get("href", "") or " ".join(child.itertext()).strip()
            parts.setdefault(name(child), value)
        out.append(
            {
                "title": parts.get("title", ""),
                "company": first(parts, "company", "company_name", "employer", "organization"),
                "url": first(parts, "link", "url", "guid", "id"),
                "description": first(parts, "encoded", "content", "description", "summary"),
                "location": first(parts, "location", "city", "region"),
                "posted_at": when(first(parts, "pubdate", "published", "date", "dateposted")),
            }
        )
    return out


def name(element):
    return str(element.tag).rpartition("}")[2].lower()


def first(parts, *names):
    return next((parts[n] for n in names if parts.get(n)), "")


def when(value):
    """RSS writes dates as in email, Atom as ISO. Returns ISO text, or None when there is no date."""
    try:
        return parsedate_to_datetime(value).isoformat()
    except (TypeError, ValueError):
        return value or None
