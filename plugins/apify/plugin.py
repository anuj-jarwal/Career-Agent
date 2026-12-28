"""Adds the LinkedIn jobs that one of the user's Apify Actors or tasks found to every search.

Apify runs the scraper on its own servers, when the user starts it or on a schedule set there. This plugin signs in
with the user's API token and reads the results of the latest run that finished. It can also start the next run.

Apify is paid per use, so since 2026-12-28 the plugin is only for LinkedIn, the one site the user chose to keep it for.
The app reads company career sites and free job boards itself, at no cost. LinkedIn still needs the user's opt-in.
"""

import re
from urllib.parse import quote, urlsplit

API = "https://api.apify.com/v2"
PAGE = 100
# Their terms forbid automated collection. The app never opens these sites, and it does not take their jobs from a
# scraper that collects them elsewhere either.
PORTALS = (
    "linkedin.com", "indeed.com", "indeed.co.in", "naukri.com", "foundit.in", "foundit.com", "monsterindia.com",
    "wellfound.com", "angel.co", "glassdoor.com", "glassdoor.co.in", "instahyre.com", "ziprecruiter.com",
)  # fmt: skip
NAMES = {
    "linkedin": "LinkedIn", "indeed": "Indeed", "naukri": "Naukri", "foundit": "Foundit", "monsterindia": "Monster India",
    "wellfound": "Wellfound", "glassdoor": "Glassdoor", "instahyre": "Instahyre", "ziprecruiter": "ZipRecruiter",
}  # fmt: skip
# Actors name the same thing differently. The first name present wins.
PLACE = ("city", "addressLocality", "region", "state", "addressRegion", "country", "addressCountry")
FIELDS = {
    "title": ("title", "positionName", "jobTitle", "job_title", "position", "name"),
    "company": ("company", "companyName", "company_name", "organization", "employer", "employerName", "hiringOrganization"),
    "url": ("url", "jobUrl", "job_url", "listing_url", "link", "jobLink", "detailUrl", "applyUrl", "apply_url", "applyLink"),
    "apply_url": ("applyUrl", "apply_url", "applyLink", "externalApplyLink", "external_apply_url"),
    "description": ("description", "descriptionText", "description_text", "descriptionHtml", "description_html", "jobDescription", "snippet", "summary"),
    "location": ("location", "jobLocation", "locationName", "location_text", "locations_derived", "locations", "city"),
    "posted_at": ("postedAtTimestamp", "postedAt", "datePosted", "date_posted", "publishedAt", "postingDate", "postedDate", "date"),
    "salary": ("salary", "salaryText", "salary_text"),
    "company_url": ("companyUrl", "companyWebsite", "company_url", "organization_url"),
}  # fmt: skip


def check(ctx, info):
    """Sign in, open the Actor or task, and say what its latest run found."""
    me = get(ctx, "users/me")
    if me.status == 403:  # a token with limited permissions may not read the account, only whose it is
        me = get(ctx, "users/me/identity")
    who = me.raise_for_status().json()["data"]
    account = who.get("username") or who.get("id") or "your account"
    kind, ident, name = target(ctx)
    run = last_run(ctx, kind, ident)
    if not run:
        later = (
            "It starts one after the next search."
            if ctx.settings.get("start")
            else "Run it once in Apify Console, or schedule it there."
        )
        return f"Signed in to Apify as {account}. {name} has not finished a run yet, so it adds no jobs until it has. {later}"
    found = get(ctx, f"datasets/{run['defaultDatasetId']}").raise_for_status().json()["data"].get("itemCount", 0)
    return f"Signed in to Apify as {account}. The latest finished run of {name}, on {day(run)}, found {found} items."


ONLY = "LinkedIn"  # what the plugin is for
ONLY_WHY = (
    "Career Agent uses Apify only for LinkedIn jobs: Apify runs cost credits, and the app reads company career "
    "sites and free job boards itself at no cost."
)


def allowed(ctx):
    """The portals the user chose to allow in the settings: only LinkedIn can be."""
    return (ONLY,) if ctx.settings.get("linkedin") else ()


def most(ctx):
    """How many items a search reads, from the settings."""
    return max(1, min(int(ctx.settings.get("max_items") or 200), 1000))


def search(ctx, query):
    kind, ident, name = target(ctx)
    run = last_run(ctx, kind, ident)
    jobs = []
    if run:
        wanted = most(ctx)
        items, path = [], f"datasets/{run['defaultDatasetId']}/items"
        while len(items) < wanted:  # in pages, so no answer comes near the app's 5 MB limit
            size = min(PAGE, wanted - len(items))
            page = get(ctx, path, clean="true", format="json", offset=len(items), limit=size).raise_for_status().json()
            items += page
            if len(page) < size:
                break
        jobs, skipped, portal = to_jobs(items, allowed(ctx))
        ctx.log(f"Read {len(items)} items from the run of {name} that finished on {day(run)}.")
        if skipped:
            ctx.log(f"{skipped} items had no title, company or web address, and were skipped.")
        if portal:
            ctx.log(f"{portal} items were not LinkedIn jobs, and were left out. {ONLY_WHY}")
    else:
        ctx.log(f"{name} has not finished a run yet.")
    if ctx.settings.get("start"):  # a pay-per-result Actor charges for no more items than the app reads
        started = post(ctx, f"{kind}/{ident}/runs", maxItems=most(ctx))
        if started.ok:
            ctx.log("Started a new run in Apify. Its jobs arrive with the next search.")
        else:
            ctx.log(f"Apify did not start a new run: {why(started)}")
    return jobs


# --- Apify -------------------------------------------------------------------------------------
def get(ctx, path, **params):
    return answer(ctx, ctx.http.get(f"{API}/{path}", params=params or None, headers=auth(ctx)))


def post(ctx, path, **params):
    return answer(ctx, ctx.http.post(f"{API}/{path}", params=params or None, headers=auth(ctx)))


def why(response):
    """Apify's own reason for refusing a request."""
    try:
        return str(response.json()["error"]["message"])[:300]
    except (ValueError, KeyError, TypeError):
        return f"HTTP {response.status}."


def auth(ctx):
    return {"Authorization": f"Bearer {ctx.settings['token']}"}


def answer(ctx, response):
    if response.status == 401:
        ctx.fail(
            "Apify did not accept the API token. Copy it again from Apify Console, under Settings, "
            "API & Integrations, and save it here."
        )
    if response.status == 429:
        ctx.fail("Apify is limiting requests from this token. Try again in a minute.")
    return response


def target(ctx):
    """("acts" or "actor-tasks", its ID, its name) for the Actor or task in the settings."""
    given = str(ctx.settings["source"]).strip()
    ident = ident_of(given)
    for kind in ("acts", "actor-tasks") if ident else ():
        r = get(ctx, f"{kind}/{quote(ident, safe='~')}")
        if r.status == 404:
            continue
        if r.status == 403:
            ctx.fail(f"This API token may not open “{given}”. Give the token access to it in Apify Console.")
        return opened(ctx, kind, r.raise_for_status().json()["data"])
    known = listed(ctx)
    # People often type the name Apify Console shows, such as "Job Search". Use it if it names just one.
    key = squash(given)
    same = [(k, i) for k, i in known if key and key in (squash(i.get("name")), squash(i.get("title")))]
    if len(same) == 1 and same[0][1].get("id"):
        kind, item = same[0]
        return opened(ctx, kind, get(ctx, f"{kind}/{item['id']}").raise_for_status().json()["data"])
    ctx.fail(f"Apify has no Actor or task “{given}” that this token can open. {choices(known, allowed(ctx))}")


def opened(ctx, kind, data):
    """Refuse an Actor that collects from a portal, and return (kind, ID, name)."""
    about = [data.get("username"), data.get("name"), data.get("title")]
    if kind == "actor-tasks" and data.get("actId"):  # a task's name says nothing about what its Actor collects
        actor = get(ctx, f"acts/{data['actId']}")
        if actor.ok:
            a = actor.json()["data"]
            about += [a.get("username"), a.get("name"), a.get("title")]
    name = data.get("title") or data.get("name") or data["id"]
    site = portal_named(about)
    if site != ONLY:
        ctx.fail(
            f"{name} does not collect LinkedIn jobs. {ONLY_WHY} Choose an Actor or task that collects LinkedIn jobs."
        )
    if site not in allowed(ctx):
        ctx.fail(
            f"{name} collects jobs from LinkedIn, whose terms forbid automated collection. Turn on “Allow Actors "
            "that collect from LinkedIn” to use it. No LinkedIn sign-in is used or stored."
        )
    return kind, data["id"], name


def portal_named(words):
    """The portal an Actor collects from, judging by its names, or None."""
    squeezed = squash(" ".join(str(w) for w in words if w))
    return next((label for word, label in NAMES.items() if word in squeezed), None)


def squash(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def listed(ctx):
    """The tasks and Actors this token can open, most recently run first: [(kind, item)]."""
    out = []
    for kind, extra in (("actor-tasks", {"desc": 1}), ("acts", {"desc": 1, "sortBy": "stats.lastRunStartedAt"})):
        r = get(ctx, kind, limit=20, **extra)
        out += [
            (kind, i) for i in ((r.json().get("data") or {}).get("items", []) if r.ok else []) if isinstance(i, dict)
        ]
    return out


def choices(known, allow=()):
    """What to enter instead: the LinkedIn Actors and tasks the token can open, and where to find more."""
    found = [
        f"{i['username']}/{i['name']}" + (" (a task)" if kind == "actor-tasks" else "")
        for kind, i in known
        if i.get("name")
        and i.get("username")
        and portal_named([i["name"], i["username"], i.get("title"), i.get("actName")]) == ONLY
    ]
    if ONLY not in allow:
        return f"{ONLY_WHY} Turn on “Allow Actors that collect from LinkedIn”, then enter a LinkedIn Actor or task."
    store = "choose a LinkedIn jobs Actor in Apify Store that needs no LinkedIn sign-in, run it once, then enter its name here."
    if found:
        return f"Enter one of these: {', '.join(found[:10])}. Or {store}"
    return f"This account has no LinkedIn Actors or tasks yet. {ONLY_WHY} To add one, {store}"


def ident_of(text):
    """The ID or username~name Apify's API uses, from what the user pasted."""
    if text.startswith(("https://", "http://")):
        parts, host = [p for p in urlsplit(text).path.split("/") if p], urlsplit(text).hostname or ""
        if host == "console.apify.com":
            for marker in ("tasks", "actors"):
                if marker in parts and parts.index(marker) + 1 < len(parts):
                    candidate = parts[parts.index(marker) + 1]
                    if candidate != "tasks":
                        return candidate
            return ""
        if host in ("apify.com", "www.apify.com") and len(parts) >= 2:
            return f"{parts[0]}~{parts[1]}"
        return ""
    text = text.replace("/", "~")
    return text if re.fullmatch(r"[\w.-]+(~[\w.-]+)?", text) else ""


def last_run(ctx, kind, ident):
    r = get(ctx, f"{kind}/{ident}/runs/last", status="SUCCEEDED")
    return None if r.status == 404 else r.raise_for_status().json()["data"]


def day(run):
    return str(run.get("finishedAt") or "")[:10] or "an unknown day"


# --- jobs ----------------------------------------------------------------------------------------
def to_jobs(items, allow=()):
    jobs, skipped, portal = [], 0, 0
    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        job = {key: pick(item, names) for key, names in FIELDS.items()}
        if not (job["title"] and job["company"] and str(job["url"]).startswith(("https://", "http://"))):
            skipped += 1
            continue
        if ONLY not in allow or not on_linkedin(str(job["url"])):
            portal += 1  # only LinkedIn's own listings are read
            continue
        job["remote"] = any(item.get(k) is True for k in ("isRemote", "remote", "remote_derived"))
        jobs.append({k: v for k, v in job.items() if v not in ("", None)})
    return jobs, skipped, portal


def pick(item, names):
    for n in names:
        value = item.get(n)
        if isinstance(value, dict):
            value = named(value)
        elif isinstance(value, list):
            value = ", ".join(dict.fromkeys(s for x in value[:5] if (s := str(named(x) or "").strip())))
        if isinstance(value, bool) or value in (None, ""):
            continue
        if isinstance(value, int | float):
            return value  # a date as Unix time
        return str(value) if n in FIELDS["description"] else " ".join(str(value).split())
    return ""


def named(value):
    """The readable text of a value that Actors give as an object, such as a company or a place."""
    if not isinstance(value, dict):
        return value
    if value.get("name") or value.get("title") or value.get("text"):
        return value.get("name") or value.get("title") or value.get("text")
    place = value["address"] if isinstance(value.get("address"), dict) else value
    return ", ".join(str(place[k]).strip() for k in PLACE if isinstance(place.get(k), str) and place[k].strip())


def on_portal(url, allow=()):
    """Whether the address is on a portal, other than those the user allowed."""
    host = (urlsplit(url).hostname or "").lower()
    free = {d for d in PORTALS if NAMES.get(d.split(".")[0]) in allow}
    return any(host == d or host.endswith("." + d) for d in PORTALS if d not in free)


def on_linkedin(url):
    host = (urlsplit(url).hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")
