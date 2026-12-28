"""Licensed job APIs that need a free key. Between them they cover listings first posted on LinkedIn, Indeed,
Naukri, Foundit, Glassdoor and others, without this app touching those sites."""

from __future__ import annotations

from ..geo import country_of
from ..net.fetch import api_request
from ..text import html_to_text, parse_salary
from .base import RawJob, SearchContext, parse_date

_CC = {
    "india": "in",
    "united states": "us",
    "united kingdom": "gb",
    "canada": "ca",
    "germany": "de",
    "australia": "au",
    "singapore": "sg",
    "netherlands": "nl",
    "france": "fr",
    "spain": "es",
    "italy": "it",
    "poland": "pl",
    "brazil": "br",
    "mexico": "mx",
    "south africa": "za",
    "new zealand": "nz",
    "switzerland": "ch",
    "ireland": "ie",
    "united arab emirates": "ae",
}
_CURRENCY = {
    "in": "INR",
    "us": "USD",
    "gb": "GBP",
    "ca": "CAD",
    "au": "AUD",
    "sg": "SGD",
    "de": "EUR",
    "nl": "EUR",
    "fr": "EUR",
    "es": "EUR",
    "it": "EUR",
    "pl": "PLN",
    "br": "BRL",
    "mx": "MXN",
    "za": "ZAR",
    "nz": "NZD",
    "ch": "CHF",
}


def _country(prefs: dict) -> str:
    return _CC.get(country_of(prefs.get("country") or "") or "", "in")


def _places(prefs: dict) -> list[str]:
    return [p for p in prefs.get("locations") or [] if p.strip() and p.lower() != "remote"][:3] or [""]


def adzuna(ctx: SearchContext) -> list[RawJob]:
    cc = _country(ctx.prefs)
    jobs: dict[str, RawJob] = {}
    for q in ctx.plan.queries[:3]:
        for place in _places(ctx.prefs):
            params = {
                "app_id": ctx.creds["adzuna_app_id"],
                "app_key": ctx.creds["adzuna_app_key"],
                "what": q,
                "results_per_page": 50,
                "max_days_old": ctx.prefs.get("max_age_days", 30),
                "sort_by": "date",
            }
            if place and country_of(place) is None:
                params["where"] = place
            data = api_request(ctx.client, f"https://api.adzuna.com/v1/api/jobs/{cc}/search/1", params=params).json()
            for j in data.get("results", []):
                stated = str(j.get("salary_is_predicted", "0")) != "1" and j.get("salary_min")
                jobs[str(j["id"])] = RawJob(
                    source="Adzuna",
                    company=(j.get("company") or {}).get("display_name") or "",
                    title=html_to_text(j["title"]),
                    url=j["redirect_url"],
                    description=html_to_text(j.get("description") or ""),
                    partial=True,
                    location=(j.get("location") or {}).get("display_name") or "",
                    posted_at=parse_date(j.get("created")),
                    salary=(j["salary_min"], j.get("salary_max"), _CURRENCY.get(cc, ""))
                    if stated
                    else (None, None, ""),
                )
    return list(jobs.values())


def jooble(ctx: SearchContext) -> list[RawJob]:
    jobs: dict[str, RawJob] = {}
    for q in ctx.plan.queries[:3]:
        for place in _places(ctx.prefs):
            data = api_request(
                ctx.client,
                f"https://jooble.org/api/{ctx.creds['jooble_api_key']}",
                method="POST",
                json={"keywords": q, "location": place or ctx.prefs.get("country") or ""},
            ).json()
            for j in data.get("jobs", []):
                origin = j.get("source") or ""
                jobs[str(j["id"])] = RawJob(
                    source=f"{origin} via Jooble" if origin else "Jooble",
                    company=j.get("company") or "",
                    title=html_to_text(j["title"]),
                    url=j["link"],
                    description=html_to_text(j.get("snippet") or ""),
                    location=j.get("location") or "",
                    posted_at=parse_date((j.get("updated") or "")[:19]),
                    partial=True,
                    salary=parse_salary(j.get("salary") or ""),
                )
    return list(jobs.values())


def jsearch(ctx: SearchContext) -> list[RawJob]:
    jobs: dict[str, RawJob] = {}
    days = ctx.prefs.get("max_age_days", 30)
    for q in ctx.plan.queries[:3]:
        for place in _places(ctx.prefs)[:2]:
            data = api_request(
                ctx.client,
                "https://jsearch.p.rapidapi.com/search",
                timeout=40,
                headers={"X-RapidAPI-Key": ctx.creds["rapidapi_key"], "X-RapidAPI-Host": "jsearch.p.rapidapi.com"},
                params={
                    "query": f"{q} in {place}" if place else q,
                    "page": 1,
                    "num_pages": 1,
                    "country": _country(ctx.prefs),
                    "date_posted": "today" if days <= 1 else "3days" if days <= 3 else "week" if days <= 7 else "month",
                },
            ).json()
            for j in data.get("data") or []:
                yearly = (j.get("job_salary_period") or "").upper() == "YEAR" and j.get("job_min_salary")
                months = (j.get("job_required_experience") or {}).get("required_experience_in_months")
                publisher = j.get("job_publisher") or ""
                jobs[j["job_id"]] = RawJob(
                    source=f"{publisher} via JSearch" if publisher else "JSearch",
                    company=j.get("employer_name") or "",
                    title=j["job_title"],
                    url=j["job_apply_link"],
                    description=j.get("job_description") or "",
                    location=", ".join(x for x in (j.get("job_city"), j.get("job_state"), j.get("job_country")) if x),
                    posted_at=parse_date(j.get("job_posted_at_datetime_utc")),
                    work_mode="remote" if j.get("job_is_remote") else "",
                    company_url=j.get("employer_website") or "",
                    exp_min=round(months / 12, 1) if months else None,
                    salary=(j["job_min_salary"], j.get("job_max_salary"), j.get("job_salary_currency") or "")
                    if yearly
                    else (None, None, ""),
                )
    return list(jobs.values())
