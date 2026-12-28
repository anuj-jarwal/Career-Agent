"""Decide whether a job's location works for the candidate."""

from __future__ import annotations

import re

CITY_ALIASES = {
    "bangalore": "bengaluru",
    "gurgaon": "gurugram",
    "bombay": "mumbai",
    "madras": "chennai",
    "calcutta": "kolkata",
    "new delhi": "delhi",
    "trivandrum": "thiruvananthapuram",
    "cochin": "kochi",
    "vizag": "visakhapatnam",
    "baroda": "vadodara",
    "poona": "pune",
    "greater noida": "noida",
    "nyc": "new york",
    "sf": "san francisco",
}
CITY_COUNTRY = {
    **dict.fromkeys(
        "bengaluru gurugram mumbai chennai kolkata delhi hyderabad pune noida ahmedabad jaipur indore bhopal kochi "
        "thiruvananthapuram coimbatore nagpur lucknow chandigarh mohali visakhapatnam vadodara surat bhubaneswar "
        "mysuru mangaluru faridabad ghaziabad patna ranchi raipur dehradun goa thane".split(),
        "india",
    ),
    **dict.fromkeys(["navi mumbai", "delhi ncr"], "india"),
    **dict.fromkeys(
        [
            "new york",
            "san francisco",
            "seattle",
            "austin",
            "boston",
            "chicago",
            "los angeles",
            "denver",
            "atlanta",
            "palo alto",
            "mountain view",
            "sunnyvale",
            "san jose",
            "washington",
        ],
        "united states",
    ),
    **dict.fromkeys(["london", "manchester", "edinburgh", "cambridge"], "united kingdom"),
    **dict.fromkeys(["berlin", "munich", "hamburg", "frankfurt", "cologne"], "germany"),
    **dict.fromkeys(["toronto", "vancouver", "montreal"], "canada"),
    **dict.fromkeys(["sydney", "melbourne", "brisbane"], "australia"),
    "singapore": "singapore",
    "dubai": "united arab emirates",
    "abu dhabi": "united arab emirates",
    "dublin": "ireland",
    "amsterdam": "netherlands",
    "paris": "france",
    "tokyo": "japan",
    "tel aviv": "israel",
    "sao paulo": "brazil",
    "warsaw": "poland",
    "madrid": "spain",
    "barcelona": "spain",
    "lisbon": "portugal",
    "stockholm": "sweden",
    "zurich": "switzerland",
}
COUNTRY_NAMES = {
    "india": ("india", "ind"),
    "united states": ("united states", "usa", "u.s.", "us", "u.s.a", "america"),
    "united kingdom": ("united kingdom", "uk", "u.k.", "england", "great britain"),
    "canada": ("canada",),
    "germany": ("germany", "deutschland"),
    "australia": ("australia",),
    "singapore": ("singapore",),
    "ireland": ("ireland",),
    "netherlands": ("netherlands", "holland"),
    "france": ("france",),
    "spain": ("spain",),
    "portugal": ("portugal",),
    "poland": ("poland",),
    "sweden": ("sweden",),
    "switzerland": ("switzerland",),
    "japan": ("japan",),
    "israel": ("israel",),
    "brazil": ("brazil",),
    "mexico": ("mexico",),
    "united arab emirates": ("united arab emirates", "uae"),
    "philippines": ("philippines",),
    "pakistan": ("pakistan",),
    "bangladesh": ("bangladesh",),
    "sri lanka": ("sri lanka",),
    "nepal": ("nepal",),
    "vietnam": ("vietnam",),
    "indonesia": ("indonesia",),
    "malaysia": ("malaysia",),
    "south africa": ("south africa",),
    "nigeria": ("nigeria",),
    "kenya": ("kenya",),
    "new zealand": ("new zealand",),
    "argentina": ("argentina",),
    "italy": ("italy",),
    "romania": ("romania",),
    "ukraine": ("ukraine",),
    "turkey": ("turkey",),
}
# Every other country, so "Remote (Serbia)" is read as a limit instead of as unrestricted.
_MORE = """afghanistan|albania|algeria|angola|armenia|austria|azerbaijan|bahrain|belarus|belgium|benin|bhutan|bolivia|
bosnia and herzegovina|botswana|bulgaria|burkina faso|cambodia|cameroon|chile|china|colombia|costa rica|croatia|cuba|cyprus|
czechia|denmark|dominican republic|ecuador|egypt|el salvador|estonia|ethiopia|fiji|finland|georgia|ghana|greece|guatemala|
honduras|hong kong|hungary|iceland|iran|iraq|ivory coast|jamaica|jordan|kazakhstan|kosovo|kuwait|kyrgyzstan|laos|latvia|lebanon|
libya|lithuania|luxembourg|madagascar|malawi|maldives|mali|malta|mauritius|moldova|mongolia|montenegro|morocco|mozambique|
myanmar|namibia|nicaragua|north macedonia|norway|oman|panama|papua new guinea|paraguay|peru|puerto rico|qatar|russia|rwanda|
saudi arabia|senegal|serbia|sierra leone|slovakia|slovenia|somalia|south korea|sudan|syria|taiwan|tajikistan|tanzania|thailand|
togo|trinidad and tobago|tunisia|uganda|uruguay|uzbekistan|venezuela|yemen|zambia|zimbabwe"""
COUNTRY_NAMES |= {c.strip(): (c.strip(),) for c in _MORE.replace("\n", "").split("|")}
COUNTRY_NAMES["czechia"] = ("czechia", "czech republic")
COUNTRY_NAMES["south korea"] = ("south korea", "korea")
_EU = {
    "austria",
    "belgium",
    "bulgaria",
    "croatia",
    "cyprus",
    "czechia",
    "denmark",
    "estonia",
    "finland",
    "greece",
    "hungary",
    "latvia",
    "lithuania",
    "luxembourg",
    "malta",
    "slovakia",
    "slovenia",
    "germany",
    "ireland",
    "netherlands",
    "france",
    "spain",
    "portugal",
    "poland",
    "sweden",
    "italy",
    "romania",
}
_EUROPE = _EU | {
    "united kingdom",
    "switzerland",
    "ukraine",
    "turkey",
    "norway",
    "iceland",
    "serbia",
    "albania",
    "moldova",
    "montenegro",
    "north macedonia",
    "bosnia and herzegovina",
    "georgia",
    "armenia",
}
_ASIA = {
    "india",
    "singapore",
    "japan",
    "philippines",
    "pakistan",
    "bangladesh",
    "sri lanka",
    "nepal",
    "vietnam",
    "indonesia",
    "malaysia",
    "israel",
    "united arab emirates",
    "thailand",
    "south korea",
    "taiwan",
    "hong kong",
    "china",
    "cambodia",
}
_LATAM = {"brazil", "mexico", "argentina", "chile", "colombia", "peru", "uruguay", "ecuador", "costa rica"}
REGIONS = {
    "apac": _ASIA | {"australia", "new zealand"},
    "asia pacific": _ASIA | {"australia", "new zealand"},
    "asia": _ASIA,
    "europe": _EUROPE,
    "european union": _EU,
    "eu": _EU,
    "emea": _EUROPE | {"israel", "united arab emirates", "south africa", "nigeria", "kenya"},
    "north america": {"united states", "canada", "mexico"},
    "latam": _LATAM,
    "latin america": _LATAM,
    "south america": _LATAM - {"mexico"},
    "americas": _LATAM | {"united states", "canada"},
    "middle east": {"israel", "united arab emirates", "turkey"},
    "africa": {"south africa", "nigeria", "kenya"},
    "oceania": {"australia", "new zealand"},
}
_WORLD = re.compile(r"\b(world ?wide|anywhere|global(?:ly)?|any location|international)\b", re.I)


def _word(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", text) is not None


def norm_city(name: str) -> str:
    n = re.sub(r"\s+", " ", name.lower().strip())
    return CITY_ALIASES.get(n, n)


def country_of(name: str) -> str | None:
    """Canonical country for a country name."""
    n = name.lower().strip()
    return next((c for c, names in COUNTRY_NAMES.items() if n in names), None)


def cities_in(text: str) -> set[str]:
    t = text.lower()
    found = {c for c in CITY_COUNTRY if _word(t, c)}
    return found | {canon for alias, canon in CITY_ALIASES.items() if _word(t, alias)}


def countries_in(text: str) -> set[str]:
    """Every country a location string covers, by name, by city or by region."""
    t = text.lower()
    out = {c for c, names in COUNTRY_NAMES.items() if any(_word(t, n) for n in names)}
    out |= {CITY_COUNTRY[c] for c in cities_in(text)}
    for region, members in REGIONS.items():
        if _word(t, region):
            out |= members
    return out


def location_fit(location: str, work_mode: str, regions: list[str], prefs: dict) -> tuple[float, str]:
    """(0 to 1, reason). Zero means the candidate cannot or does not want to work there."""
    modes = set(prefs.get("work_modes") or ["remote", "hybrid", "onsite"])
    wanted = [w for w in prefs.get("locations") or [] if w.strip()]
    home = country_of(prefs.get("country") or "") or (prefs.get("country") or "").lower()
    where = ", ".join([location, *regions])

    if work_mode == "remote":
        if "remote" not in modes:
            return 0.0, "Remote, which is not in your preferences"
        if _WORLD.search(where):
            return 1.0, "Remote from anywhere"
        covered = countries_in(where)
        if not covered or not home:
            limit = re.sub(
                r"\b(remote|hybrid|only|fully|work from home|wfh|job|role)\b|[^a-z]+", " ", where.lower()
            ).strip()
            return (0.5, "Remote; country limits are unclear") if limit else (0.8, "Remote; no country limits listed")
        if home in covered:
            return 1.0, f"Remote and open to {home.title()}"
        return 0.0, f"Remote, but limited to {', '.join(sorted(c.title() for c in covered)[:4])}"

    if work_mode in ("hybrid", "onsite") and work_mode not in modes:
        return 0.0, f"{work_mode.capitalize()}, which is not in your preferences"
    if not work_mode and modes == {"remote"}:
        return 0.0, "Not marked as remote"
    if not location.strip():
        return 0.5, "Location not stated"
    if not wanted:
        covered = countries_in(where)
        if home and covered and home not in covered:
            return 0.0, f"Outside {home.title()}"
        return 0.8, "No preferred location set"
    job_cities, job_countries, text = cities_in(where), countries_in(where), where.lower()
    for want in wanted:
        if (norm_city(want) in job_cities) or _word(text, norm_city(want)) or _word(text, want.lower().strip()):
            return 1.0, f"In {want}"
        country = country_of(want)
        if country and country in job_countries:
            return 1.0, f"In {want}"
    if prefs.get("open_to_relocate") and home and home in job_countries:
        return 0.6, "In your country, would need relocation"
    return 0.0, "Outside your preferred locations"
