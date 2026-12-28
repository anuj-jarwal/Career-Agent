"""Company researcher.

Finds the official site, reads a few public pages, and records contact details only when they are printed on the
company's own site or in the job post. Every address keeps the page it came from. The model summarises text it is
given; it never supplies a URL, an email address or a name.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urljoin, urlsplit

import dns.exception
import dns.resolver
import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from ..llm.client import LLM, LLMError, untrusted
from ..models import Job
from ..net.fetch import USER_AGENT, FetchError, Page, SafeFetcher, api_request, host_of, is_blocked_portal, on_domain
from ..sources.careers import ATS_LABEL, board_from_url, hosted_page, included_board
from ..text import EMAIL_RE, PHONE_RE, company_key, html_to_text, is_phone

FREE_MAIL = {
    "gmail.com",
    "yahoo.com",
    "yahoo.co.in",
    "outlook.com",
    "hotmail.com",
    "rediffmail.com",
    "icloud.com",
    "protonmail.com",
    "proton.me",
    "aol.com",
    "live.com",
}
JOB_SITES = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "workable.com",
    "myworkdayjobs.com",
    "recruitee.com",
    "bamboohr.com",
    "icims.com",
    "jobvite.com",
    "breezy.hr",
    "teamtailor.com",
    "zohorecruit.com",
    "zohorecruit.in",
    "keka.com",
    "darwinbox.in",
    "darwinbox.com",
    "himalayas.app",
    "remotive.com",
    "remoteok.com",
    "jobicy.com",
    "weworkremotely.com",
    "arbeitnow.com",
    "ycombinator.com",
    "adzuna.com",
    "adzuna.in",
    "jooble.org",
    "google.com",
    "bit.ly",
    "forms.gle",
    "notion.site",
    "github.com",
    "twitter.com",
    "x.com",
    "facebook.com",
    "youtube.com",
    "instagram.com",
    "medium.com",
    "crunchbase.com",
    "ycombinator.com",
    "calendly.com",
    "airtable.com",
    "typeform.com",
)
_RECRUIT = re.compile(r"career|job|recruit|talent|hiring|\bhr\b|^hr|people|resume|\bcv\b|apply|join", re.I)
_NOT_FOR_APPLYING = re.compile(
    r"accommodat|disabilit|fraud|scam|phishing|privacy|gdpr|data protection|security|abuse|press|media|legal|support|unsubscribe|suspicious|impersonat",
    re.I,
)
_ASKS_FOR_CV = re.compile(r"(send|email|e-mail|mail|share|forward|submit|apply|write to|reach (?:out|us)|drop)\b", re.I)


class _Contact(BaseModel):
    name: str
    role: str
    quote: str


class _PostFacts(BaseModel):
    hiring_contacts: list[_Contact]
    application_instructions: list[str]


class _Facts(BaseModel):
    overview: str
    industry: str
    products: list[str]
    headquarters: str
    size: str
    hiring_contacts: list[_Contact]
    application_instructions: list[str]


def registrable(host: str) -> str:
    parts = host.split(".")
    if len(parts) > 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def accepts_mail(domain: str) -> bool | None:
    """Does the domain publish mail servers? None when DNS could not answer."""
    try:
        # A lone "." is how a domain says it takes no mail (RFC 7505).
        return any(str(mx.exchange) != "." for mx in dns.resolver.resolve(domain, "MX", lifetime=5))
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return False
    except dns.exception.DNSException:
        return None


INCLUDED = "included employer list"
_TRUSTED = ("job listing", INCLUDED, "Wikidata")


# --- finding the site ------------------------------------------------------------------------
def _wikidata(client: httpx.Client, name: str, contact: str) -> dict[str, Any]:
    """Public facts about the company, only when the entry is clearly the same business.

    Wikimedia refuses automated requests that do not say who to contact, so without a contact it is not asked.
    """
    contact = re.sub(r"[^\x20-\x7e]|[()]", "", contact).strip()[:120]
    if not contact:
        return {}
    api = "https://www.wikidata.org/w/api.php"
    headers = {"User-Agent": f"{USER_AGENT.split()[0]} ({contact})"}
    try:
        hits = api_request(
            client,
            api,
            headers=headers,
            params={"action": "wbsearchentities", "search": name, "language": "en", "format": "json", "limit": 5},
        ).json()["search"]
        hit = next(
            (
                h
                for h in hits
                if company_key(h.get("label", "")) == company_key(name)
                and re.search(
                    r"compan|business|enterprise|corporation|startup|firm|bank|platform|manufacturer|provider|retailer|software|service",
                    h.get("description", ""),
                    re.I,
                )
            ),
            None,
        )
        if not hit:
            return {}
        claims = api_request(
            client,
            api,
            headers=headers,
            params={"action": "wbgetentities", "ids": hit["id"], "props": "claims", "format": "json"},
        ).json()["entities"][hit["id"]]["claims"]

        def values(prop: str) -> list[Any]:
            rows = [c for c in claims.get(prop, []) if c["mainsnak"].get("datavalue") and c.get("rank") != "deprecated"]
            rows.sort(key=lambda c: c.get("rank") != "preferred")
            return [c["mainsnak"]["datavalue"]["value"] for c in rows]

        ids = {k: values(p)[0]["id"] for k, p in (("headquarters", "P159"), ("industry", "P452")) if values(p)}
        labels = {}
        if ids:
            ents = api_request(
                client,
                api,
                headers=headers,
                params={
                    "action": "wbgetentities",
                    "ids": "|".join(ids.values()),
                    "props": "labels",
                    "languages": "en",
                    "format": "json",
                },
            ).json()["entities"]
            labels = {k: ents[v]["labels"]["en"]["value"] for k, v in ids.items() if "en" in ents[v].get("labels", {})}
        out = {
            "page": f"https://www.wikidata.org/wiki/{hit['id']}",
            "description": hit.get("description", ""),
            **labels,
        }
        if sites := values("P856"):
            out["website"] = sites[0]
        if staff := claims.get("P1128"):
            latest = max(
                staff,
                key=lambda c: (
                    (c.get("qualifiers", {}).get("P585") or [{}])[0]
                    .get("datavalue", {})
                    .get("value", {})
                    .get("time", "")
                ),
            )
            when = (
                (latest.get("qualifiers", {}).get("P585") or [{}])[0]
                .get("datavalue", {})
                .get("value", {})
                .get("time", "")[1:5]
            )
            out["employees"] = f"{int(float(latest['mainsnak']['datavalue']['value']['amount'])):,}" + (
                f" ({when})" if when else ""
            )
        if li := values("P4264"):
            out["linkedin"] = f"https://www.linkedin.com/company/{li[0]}"
        return out
    except (FetchError, KeyError, IndexError, TypeError, ValueError):
        return {}


def _candidates(job: Job, wiki: dict[str, Any]) -> list[tuple[str, str]]:
    """Possible official sites, most trusted first, each with where it came from."""
    out = []
    if job.company_url and not is_blocked_portal(job.company_url):
        out.append((job.company_url, "job listing"))
    if board := included_board(job.company):
        out.append((board.website, INCLUDED))
    if wiki.get("website"):
        out.append((wiki["website"], "Wikidata"))
    links = [
        job.apply_url,
        *[s["url"] for s in job.sources or []],
        *re.findall(r"https?://[^\s)\"'<>\]]+", job.description or ""),
    ]
    for email in EMAIL_RE.findall(job.description or ""):
        domain = email.split("@")[1].lower()
        if domain not in FREE_MAIL:
            links.append(f"https://{domain}")
    for url in links:
        host = host_of(url)
        if host and not is_blocked_portal(url) and not any(on_domain(host, d) for d in JOB_SITES):
            out.append((f"https://{registrable(host)}", "link in the job post"))
    seen: set[str] = set()
    return [(u, w) for u, w in out if not (registrable(host_of(u)) in seen or seen.add(registrable(host_of(u))))]


def _belongs_to(page: Page, company: str) -> bool:
    """Does this page present itself as the company?"""
    soup = BeautifulSoup(page.html, "html.parser")
    key = company_key(company)
    flat = key.replace(" ", "")
    label = re.sub(r"[^a-z0-9]", "", registrable(host_of(page.url)).split(".")[0])
    if flat and (flat == label or (len(flat) > 4 and flat in label) or (len(label) > 4 and label in flat)):
        return True
    site = soup.find("meta", property="og:site_name")
    head = f"{soup.title.get_text() if soup.title else ''} {site.get('content', '') if site else ''}"
    return bool(key) and re.search(rf"\b{re.escape(key)}\b", company_key(head) + " " + head.lower()) is not None


def _links(page: Page) -> list[tuple[str, str]]:
    soup = BeautifulSoup(page.html, "html.parser")
    out = []
    for a in soup.find_all("a", href=True):
        url = urljoin(page.url, a["href"].strip())
        if url.startswith("http"):
            out.append((url.split("#")[0], a.get_text(" ", strip=True)[:80]))
    return out


_PAGE_KINDS = (
    ("careers", r"career|jobs|join[- ]?us|work[- ]with[- ]us|hiring|vacanc"),
    ("about", r"about|company|who[- ]we[- ]are|our[- ]story"),
    ("contact", r"contact|reach[- ]us"),
)


# "Join us" alone is as likely to be a chat server, an event or a newsletter.
_CAREERS_LABEL = re.compile(
    r"career|\bjobs?\b|vacanc|hiring|work with us|join (our|the) team|open (roles|positions)", re.I
)
_COMMUNITY = re.compile(r"^(discord|slack|community|forum|chat|events?|status|support|help|docs)\.", re.I)


def _careers_rank(url: str, text: str) -> int | None:
    """How clearly a link leads to the employer's openings: 0 is best, None is not at all."""
    host, path = host_of(url), urlsplit(url).path
    if _COMMUNITY.search(host):
        return None
    if re.search(r"career", path, re.I) or re.search(r"^(careers|jobs)\.", host):
        return 0
    if re.search(_PAGE_KINDS[0][1], path, re.I):
        return 1
    return 2 if _CAREERS_LABEL.search(text) else None


def _pick_pages(links: list[tuple[str, str]], site: str) -> dict[str, str]:
    picks: dict[str, str] = {}
    for kind, rx in _PAGE_KINDS:

        def rank(url: str, text: str, kind=kind, rx=rx) -> int | None:
            if kind == "careers":
                return _careers_rank(url, text)
            return 0 if re.search(rx, urlsplit(url).path, re.I) or re.search(rx, text, re.I) else None

        options = [
            (rank(u, text), len(urlsplit(u).path), u)
            for u, text in links
            if registrable(host_of(u)) == site
            and rank(u, text) is not None
            and (urlsplit(u).path.strip("/") or host_of(u) != site)  # "Careers" that only links back to the home page
            and not re.search(r"\.(pdf|jpg|png|zip)$|/blog/|/news/|login|signin", u, re.I)
        ]
        if options:
            picks[kind] = min(options)[2]
    return picks


# --- contacts --------------------------------------------------------------------------------
def emails_in(text: str, where: str, url: str, official: str) -> list[dict[str, Any]]:
    out = []
    for m in EMAIL_RE.finditer(text):
        email = m[0].strip(".").lower()
        local, domain = email.split("@")
        if re.search(r"\.(png|jpe?g|svg|gif|webp|css|js)$", domain) or domain in (
            "example.com",
            "domain.com",
            "email.com",
            "company.com",
            "sentry.io",
        ):
            continue
        around = text[max(0, m.start() - 140) : m.end() + 60]
        same = bool(official) and registrable(domain) == official
        if _NOT_FOR_APPLYING.search(local) or (_NOT_FOR_APPLYING.search(around) and not _RECRUIT.search(local)):
            kind = "other"
        elif re.search(r"accommodat|disabilit|fraud|scam|impersonat", around, re.I):
            kind = "other"  # a careers address given only for these purposes
        elif _RECRUIT.search(local) or (where == "job post" and _ASKS_FOR_CV.search(around)):
            kind = "recruitment"
        else:
            kind = "general"
        out.append(
            {
                "email": email,
                "kind": kind,
                "found_in": where,
                "url": url,
                "quote": re.sub(r"\s+", " ", around).strip()[:220],
                "free_mail": domain in FREE_MAIL,
                "official_domain": same,
            }
        )
    return out


def _confirm(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge repeats and decide which addresses may be used for an application."""
    best: dict[str, dict[str, Any]] = {}
    for c in found:
        old = best.get(c["email"])
        if not old or (c["kind"] == "recruitment" and old["kind"] != "recruitment"):
            best[c["email"]] = c
    domains = {c["email"].split("@")[1] for c in best.values()}
    with ThreadPoolExecutor(6) as pool:
        mail = dict(zip(domains, pool.map(accepts_mail, domains), strict=True))
    for c in best.values():
        c["accepts_mail"] = mail[c["email"].split("@")[1]]
        c["verified"] = (
            bool(c["accepts_mail"]) and not c["free_mail"] and (c["official_domain"] or c["found_in"] == "job post")
        )
    return sorted(
        best.values(), key=lambda c: (not c["verified"], c["kind"] != "recruitment", not c["official_domain"])
    )


# --- the agent -------------------------------------------------------------------------------
def research_company(
    llm: LLM | None, client: httpx.Client, fetcher: SafeFetcher, job: Job, wikimedia_contact: str = ""
) -> dict[str, Any]:
    """Without a model this finds the site, careers page and published addresses, and leaves the summary for later."""
    wiki = _wikidata(client, job.company, wikimedia_contact)
    home, origin = None, ""
    tried = []
    for url, where in _candidates(job, wiki)[:4]:
        try:
            page = fetcher.page(url)
        except FetchError as exc:
            tried.append(f"{host_of(url)}: {exc}")
            # Trusted by its source, or by a domain that is the company's name, even if it will not let us read it.
            if where in _TRUSTED or _belongs_to(Page(url, ""), job.company):
                home, origin = Page(url, ""), where
                break
            continue
        if where in ("job listing", INCLUDED) or _belongs_to(page, job.company):
            home, origin = page, where
            break
        tried.append(f"{host_of(url)}: does not look like {job.company}")
    official = registrable(host_of(home.url)) if home else ""

    pages: list[tuple[str, Page]] = []
    links: list[tuple[str, str]] = []
    picks: dict[str, str] = {}
    if home and home.html:
        pages.append(("home", home))
        links = _links(home)
        picks = _pick_pages(links, official)

        def read(item: tuple[str, str]) -> tuple[str, Page] | None:
            try:
                return item[0], fetcher.page(item[1])
            except FetchError:
                return None

        with ThreadPoolExecutor(3) as pool:
            pages += [p for p in pool.map(read, picks.items()) if p]
        links += [x for kind, p in pages if kind != "home" for x in _links(p)]

    found = emails_in(job.description or "", "job post", (job.sources or [{}])[0].get("url", ""), official)
    texts = []
    for kind, page in pages:
        text = html_to_text(page.html)
        mailto = " ".join(re.findall(r"mailto:([^\"'?>\s]+)", page.html))
        found += emails_in(f"{text}\n{mailto}", f"{kind} page", page.url, official)
        texts.append((kind, page.url, text))
    contacts = _confirm(found)

    linkedin = next(
        (re.sub(r"\?.*", "", u) for u, _ in links if re.search(r"linkedin\.com/(company|school)/[^/]+", u)), ""
    ) or wiki.get("linkedin", "")
    data: dict[str, Any] = {
        "name": job.company,
        "website": home.url if home else "",
        "website_source": origin,
        "linkedin": linkedin,
        "careers_url": picks.get("careers", ""),
        "overview": "",
        "products": [],
        "industry": wiki.get("industry", ""),
        "headquarters": wiki.get("headquarters", ""),
        "size": wiki.get("employees", ""),
        "emails": contacts,
        "people": [],
        "instructions": [],
        "sources": [{"title": f"{k.capitalize()} page", "url": u} for k, u, _ in texts],
        "notes": tried,
        "depth": "full" if llm else "quick",
    }
    if wiki.get("page"):
        data["sources"].append({"title": "Wikidata", "url": wiki["page"]})

    if not llm:
        return data
    reading = "\n\n".join(f"## {k} page\n{t[:3500]}" for k, _, t in texts)
    try:
        facts = llm.structured(
            "company-researcher",
            "You summarise a company for a job applicant using only the text provided. 'overview': 2 or 3 plain sentences on what the company does. "
            "'products': up to 6 named products or services. 'industry', 'headquarters' and 'size' (number of employees): short, and empty when the text does "
            "not state them. 'hiring_contacts': people the job post names as recruiter or hiring manager, with an exact quote. 'application_instructions': exact "
            "sentences from the job post that say how to apply or what to include. Leave lists empty rather than guessing.",
            f"Company: {job.company}\n\n{untrusted('company website', reading or 'not available')}\n\n{untrusted('job post', (job.description or '')[:7000])}",
            _Facts,
            tier="fast",
            max_tokens=1100,
            temperature=0,
        )
    except LLMError as exc:
        data["notes"].append(str(exc))
        return data

    corpus = _flat(f"{reading}\n{job.description}\n{wiki.get('description', '')}")

    def stated(value: str) -> str:
        return value.strip() if value.strip() and _flat(value) in corpus else ""

    digits = re.findall(r"\d[\d,]*", facts.size)
    data["overview"] = facts.overview.strip()
    data["products"] = [p for p in facts.products if stated(p)][:6]
    data["industry"] = data["industry"] or facts.industry.strip()[:80]
    data["headquarters"] = data["headquarters"] or stated(facts.headquarters)
    data["size"] = data["size"] or (
        facts.size.strip()[:60] if digits and all(re.search(rf"\b{_flat(d)}\b", corpus) for d in digits) else ""
    )
    data["people"] = _printed_people(facts.hiring_contacts, job, contacts)
    data["instructions"] = _printed_instructions(facts.application_instructions, job)
    return data


# --- one job's own post ----------------------------------------------------------------------
_NAMES_SOMEONE = re.compile(
    r"recruiter|hiring manager|talent (?:partner|acquisition|lead)|\bhr\b|human resources|reach out|contact|get in touch|report(?:s|ing)? to|linkedin\.com/in/|"
    r"to apply\b|\bapply (?:by|via|with|directly|at)\b|send (?:us |me |over )?(?:your|an? )|please include|@",
    re.I,
)


def _printed_instructions(found: list[str], job: Job) -> list[str]:
    post = _flat(job.description or "")
    return [i.strip() for i in found if len(_flat(i).split()) >= 4 and _flat(i) in post][:4]


def _printed_people(found: list[_Contact], job: Job, emails: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only people the post really names, with the contact details printed next to them."""
    text = job.description or ""
    post = _flat(text)
    out = []
    for c in found:
        name = c.name.strip()
        if not (re.fullmatch(r"[^\W\d_][^\d@]{3,60}", name) and len(name.split()) >= 2):
            continue
        if _flat(name) not in post or _flat(c.quote) not in post:
            continue
        parts = [p for p in _flat(name).split() if len(p) > 2]
        at = max(text.lower().find(name.lower()), 0)
        near = text[max(0, at - 80) : at + len(name) + 160]
        email = next(
            (
                e["email"]
                for e in emails
                if e["email"] in text.lower() and any(p in e["email"].split("@")[0] for p in parts)
            ),
            "",
        )
        link = next(
            (
                u
                for u in re.findall(r"(?:https?://)?(?:[a-z]+\.)?linkedin\.com/in/[\w%-]+", text, re.I)
                if any(p in _flat(u) for p in parts)
            ),
            "",
        )
        phone = next((m[0].strip() for m in PHONE_RE.finditer(near) if is_phone(m[0])), "")
        out.append(
            c.model_dump()
            | {
                "email": email,
                "phone": phone,
                "linkedin": link if not link or link.startswith("http") else f"https://{link}",
            }
        )
    return out[:3]


def read_post(llm: LLM | None, job: Job, website: str) -> dict[str, Any]:
    """Who to contact and how to apply, as printed in this job's own post."""
    text = job.description or ""
    official = registrable(host_of(website)) if website else ""
    url = (job.sources or [{}])[0].get("url", "")
    emails = _confirm(emails_in(text, "job post", url, official))
    people: list[dict[str, Any]] = []
    instructions: list[str] = []
    if llm and _NAMES_SOMEONE.search(text):
        try:
            got = llm.structured(
                "company-researcher",
                "'hiring_contacts': the people this job post names as recruiter, HR contact or hiring manager. 'role' is their role as the post states it. "
                "'quote' is the exact sentence that names them. Leave out founders, customers and anyone not involved in hiring. "
                "Most posts name nobody; an empty list is the normal answer. 'application_instructions': exact sentences from the post that say how to "
                "apply or what to include, or an empty list.",
                untrusted("job post", text[:8000]),
                _PostFacts,
                tier="fast",
                max_tokens=600,
                temperature=0,
            )
            people = _printed_people(got.hiring_contacts, job, emails)
            instructions = _printed_instructions(got.application_instructions, job)
        except LLMError:
            pass
    return {"emails": emails, "people": people, "instructions": instructions}


def usable(e: dict[str, Any]) -> bool:
    """An address the app may suggest: published, checked, and meant for applicants."""
    return bool(e["verified"]) and e["kind"] == "recruitment"


def facts_for(job: Job, company: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(addresses, people) that hold for this job. What another post by the same employer printed does not count."""
    text = job.description or ""
    post = _flat(text)
    own = job.contacts or {}
    best: dict[str, dict[str, Any]] = {}
    for e in [*own.get("emails", []), *company.get("emails", [])]:
        if e["found_in"] == "job post" and e["email"] not in text.lower():
            continue
        if e["email"] not in best or (e["kind"] == "recruitment" and best[e["email"]]["kind"] != "recruitment"):
            best[e["email"]] = e
    people: dict[str, dict[str, Any]] = {}
    for p in [*own.get("people", []), *company.get("people", [])]:
        if _flat(p.get("quote", "")) in post and _flat(p["name"]) in post:
            people.setdefault(_flat(p["name"]), {"email": "", "phone": "", "linkedin": ""} | p)
    return list(best.values()), list(people.values())


def careers_page(job: Job, company: dict[str, Any]) -> tuple[str, str]:
    """The employer's own list of openings, and how it is known to be theirs."""
    if company.get("careers_url"):
        return company["careers_url"], "company website"
    apply, site = job.apply_url or "", registrable(host_of(company.get("website") or ""))
    if site and registrable(host_of(apply)) == site and re.search(r"/(careers?|jobs)/?$", urlsplit(apply).path, re.I):
        return apply, "link in the job post"
    urls = [job.apply_url or "", *(s.get("url", "") for s in job.sources or [])]
    board = next((b for b in map(board_from_url, urls) if b), None)
    board = board or included_board(job.company)
    return (hosted_page(board), f"job board on {ATS_LABEL[board.ats]}") if board else ("", "")


def contact_card(job: Job, company: dict[str, Any] | None) -> dict[str, Any]:
    """Who the employer is and how to reach it: only published, checked facts, each with its source."""
    company = company or {}
    emails, people = facts_for(job, company)
    best = _best_first(list(filter(usable, emails)), job.description or "")
    page, source = careers_page(job, company)
    return {
        "website": company.get("website", ""),
        "careers_url": page,
        "careers_source": source,
        "apply_via": _route(job, company)[0],
        "email": {k: best[0].get(k) for k in ("email", "found_in", "url", "official_domain")} if best else None,
        "people": [{k: p.get(k, "") for k in ("name", "role", "email", "phone", "linkedin")} for p in people],
        "checked": job.contacts is not None,
    }


def _flat(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


# --- how to apply ----------------------------------------------------------------------------
def _best_first(emails: list[dict[str, Any]], post: str) -> list[dict[str, Any]]:
    """The address the post tells applicants to write to comes first, then others in the post, then the employer's site."""

    def told(email: str) -> bool:
        before = post[: max(post.lower().find(email), 0)][-160:]
        return bool(re.search(r"\bapply\b|\bcv\b|r[eé]sum[eé]", re.split(r"[.!?]\s|\n", before)[-1], re.I))

    return sorted(emails, key=lambda c: (c["found_in"] != "job post", not told(c["email"]), not c["official_domain"]))


def _route(job: Job, company: dict[str, Any]) -> tuple[str, str]:
    """(who runs the application form, in words; its kind)."""
    url = job.apply_url or (job.sources or [{}])[0].get("url", "")
    host = host_of(url)
    board = board_from_url(url)
    site = registrable(host_of(company.get("website") or "")) if company.get("website") else ""
    source = (job.sources or [{}])[0].get("source", "")
    if on_domain(host, "linkedin.com"):
        via, kind = "LinkedIn", "linkedin"
    elif board or any(
        on_domain(host, d)
        for d in (
            "myworkdayjobs.com",
            "icims.com",
            "workable.com",
            "jobvite.com",
            "bamboohr.com",
            "recruitee.com",
            "teamtailor.com",
            "zohorecruit.com",
            "zohorecruit.in",
            "keka.com",
            "darwinbox.in",
            "darwinbox.com",
            "breezy.hr",
        )
    ):
        via, kind = (
            f"{job.company}'s own application form"
            + (f", hosted by {ATS_LABEL[board.ats]}" if board else f", hosted at {host}"),
            "company",
        )
    elif (site and registrable(host) == site) or source in ATS_LABEL.values() or source == "Career page":
        via, kind = f"{job.company}'s career site", "company"
    elif url:
        via, kind = f"{source or host}, which links on to the employer", "board"
    else:
        via, kind = "Not known yet", "unknown"
    return via, kind


def application_guide(job: Job, company: dict[str, Any]) -> dict[str, Any]:
    """Where to apply, and whether email is an option. Built by rules from verified facts only."""
    url = job.apply_url or (job.sources or [{}])[0].get("url", "")
    host = host_of(url)
    via, kind = _route(job, company)
    emails, people = facts_for(job, company)
    post = _flat(job.description or "")
    told = [*(job.contacts or {}).get("instructions", []), *company.get("instructions", [])]
    instructions = [i for i in dict.fromkeys(told) if _flat(i) in post]
    best = _best_first(list(filter(usable, emails)), job.description or "")
    email = best[0] if best else None
    risky = [c["email"] for c in emails if c["free_mail"]]
    told_to_email = bool(email) and any(email["email"] in i.lower() for i in instructions)
    bare_site = not urlsplit(url).path.strip("/")
    email_first = (
        bool(email) and email["found_in"] == "job post" and (told_to_email or bare_site or kind in ("board", "unknown"))
    )
    include = [
        "Job title in the subject line",
        "Two or three sentences on your most relevant work",
        "Your phone number and LinkedIn link",
        "Tailored resume (PDF)",
        "Cover letter (PDF)",
    ]
    return {
        "url": url,
        "host": host,
        "via": via,
        "kind": kind,
        "careers_url": careers_page(job, company)[0],
        "linkedin": kind == "linkedin",
        "email": email,
        "email_possible": bool(email),
        "recommended": "email" if email_first else "portal",
        "include": include,
        "instructions": instructions,
        "people": people,
        "warnings": [
            f"{e} is a free email account, not a company address. Confirm it before sending anything." for e in risky
        ],
    }
