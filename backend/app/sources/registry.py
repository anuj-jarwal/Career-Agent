"""The list of sources, and ready-made search links for portals that have no public search API."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, quote_plus, urlencode

from ..geo import country_of
from . import aggregators, remote_boards
from .base import RawJob, SearchContext


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    search: Callable[[SearchContext], list[RawJob]]
    needs: tuple[str, ...] = ()
    remote_only: bool = False
    note: str = ""
    paid: bool = False  # costs money past a free allowance; JSearch is the only one, kept for Naukri posts


# Free sources only, plus JSearch: the user removed paid sources on 2026-12-28 but kept JSearch because it is the
# app's licensed way to get Naukri posts. Free sources need no key, or a free one (Adzuna, Jooble).
SOURCES: list[Source] = [
    Source("himalayas", "Himalayas", remote_boards.himalayas, remote_only=True),
    Source("remotive", "Remotive", remote_boards.remotive, remote_only=True),
    Source("remoteok", "Remote OK", remote_boards.remoteok, remote_only=True),
    Source("jobicy", "Jobicy", remote_boards.jobicy, remote_only=True),
    Source("weworkremotely", "We Work Remotely", remote_boards.weworkremotely, remote_only=True),
    Source("workingnomads", "Working Nomads", remote_boards.workingnomads, remote_only=True),
    Source("jobspresso", "Jobspresso", remote_boards.jobspresso, remote_only=True),
    Source("remotefirstjobs", "Remote First Jobs", remote_boards.remotefirstjobs, remote_only=True),
    Source("nodesk", "NoDesk", remote_boards.nodesk, remote_only=True),
    Source(
        "youth4work", "Youth4work (India)", remote_boards.youth4work, note="Indian jobs and internships. Free, no key"
    ),
    Source("hn", "Hacker News: Who is hiring", remote_boards.hn_hiring),
    Source("arbeitnow", "Arbeitnow (Europe)", remote_boards.arbeitnow),
    Source(
        "jsearch",
        "JSearch",
        aggregators.jsearch,
        needs=("rapidapi_key",),
        note="Naukri posts, plus LinkedIn, Indeed and Glassdoor copies, from Google for Jobs. "
        "Paid past a small free monthly allowance",
        paid=True,
    ),
    Source(
        "adzuna",
        "Adzuna",
        aggregators.adzuna,
        needs=("adzuna_app_id", "adzuna_app_key"),
        note="Free key. Strong coverage of India, UK and US",
    ),
    Source(
        "jooble", "Jooble", aggregators.jooble, needs=("jooble_api_key",), note="Free key. Aggregates local job portals"
    ),
]


# posted -> (LinkedIn, Indeed, Naukri). Indeed and Naukri have no 30-day choice wider than their own default.
_RECENT = {"24h": ("r86400", "1", "1"), "7d": ("r604800", "7", "7"), "30d": ("r2592000", "", "30"), "any": ("", "", "")}


def portal_links(
    titles: list[str], prefs: dict[str, Any], years: float | None, posted: str = "7d"
) -> list[dict[str, str]]:
    """Searches the user opens in their own browser, signed in as themselves."""
    if not titles:
        return []
    q = titles[0]
    place = next((p for p in prefs.get("locations") or [] if p.lower() != "remote"), "") or prefs.get("country") or ""
    remote = "remote" in (prefs.get("work_modes") or [])
    india = country_of(prefs.get("country") or "") == "india"
    slug = re.sub(r"[^a-z0-9]+", "-", q.lower()).strip("-")
    li_age, indeed_age, naukri_age = _RECENT[posted]
    li = (
        {"keywords": q, "location": place}
        | ({"f_TPR": li_age} if li_age else {})
        | ({"f_WT": "1,2,3"} if remote else {})
    )
    indeed = {"q": q, "l": place} | ({"fromage": indeed_age} if indeed_age else {})
    links = [
        ("LinkedIn Jobs", f"https://www.linkedin.com/jobs/search/?{urlencode(li)}"),
        (
            "Indeed",
            f"https://{'in' if india else 'www'}.indeed.com/jobs?{urlencode(indeed)}",
        ),
        ("Wellfound", "https://wellfound.com/jobs"),
        ("Google Jobs", f"https://www.google.com/search?q={quote_plus(f'{q} jobs {place}'.strip())}&udm=8"),
    ]
    if india or not prefs.get("country"):
        exp = f"&experience={int(years)}" if years is not None else ""
        exp += f"&jobAge={naukri_age}" if naukri_age else ""
        where = f"-in-{quote(place.lower().replace(' ', '-'))}" if place and country_of(place) is None else ""
        links[2:2] = [
            ("Naukri.com", f"https://www.naukri.com/{slug}-jobs{where}?k={quote(q)}&l={quote(place)}{exp}"),
            ("Foundit", f"https://www.foundit.in/srp/results?{urlencode({'query': q, 'locations': place})}"),
        ]
    return [{"name": n, "url": u} for n, u in links]
