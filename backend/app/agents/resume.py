"""Resume analyst: turns resume text into a structured profile, then reviews it."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from pydantic import BaseModel

from ..llm.client import LLM, untrusted
from ..llm.guard import check
from ..schemas import (
    Bullet,
    Certification,
    Contact,
    Education,
    Experience,
    Preferences,
    ProfileData,
    Project,
    SkillGroup,
)
from ..text import EMAIL_RE, PHONE_RE, URL_RE, canonical, find_skills, has_term, is_phone, redact_contacts


class _Role(BaseModel):
    title: str
    company: str
    location: str
    start: str
    end: str
    is_current: bool
    bullets: list[str]
    technologies: list[str]


class _Project(BaseModel):
    name: str
    description: str
    bullets: list[str]
    technologies: list[str]


class _Education(BaseModel):
    degree: str
    institution: str
    year: str
    details: str


class _Cert(BaseModel):
    name: str
    issuer: str
    year: str


class _Extract(BaseModel):
    full_name: str
    location: str
    current_role: str
    summary: str
    skills: list[SkillGroup]
    experience: list[_Role]
    projects: list[_Project]
    education: list[_Education]
    certifications: list[_Cert]
    achievements: list[str]
    languages: list[str]


class Analysis(BaseModel):
    strengths: list[str]
    weaknesses: list[str]
    missing_skills: list[str]
    improvements: list[str]
    suggested_roles: list[str]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _grounded(value: str, raw_norm: str, floor: float = 0.7) -> bool:
    """Is this text really in the resume, allowing for line breaks and small extraction differences?"""
    words = [w for w in _norm(value).split() if len(w) > 2]
    if not words:
        return _norm(value) in raw_norm
    pool = set(raw_norm.split())
    return sum(w in pool for w in words) / len(words) >= floor


def read_contact(raw: str) -> Contact:
    """Contact details are read locally and never sent to the model."""
    email = EMAIL_RE.search(raw)
    phone = next((m[0].strip() for m in PHONE_RE.finditer(raw[:3000]) if is_phone(m[0])), "")
    links = []
    for m in URL_RE.finditer(EMAIL_RE.sub(" ", raw)):
        url = m[0].rstrip(".,;")
        if re.search(r"linkedin\.com/in/|github\.com/|gitlab\.com/|portfolio|behance|dribbble|medium\.com", url, re.I):
            links.append(url if url.startswith("http") else f"https://{url}")
    return Contact(email=email[0] if email else "", phone=phone, links=list(dict.fromkeys(links))[:4])


_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def _month_index(text: str, end: bool = False) -> int | None:
    t = text.lower()
    if re.search(r"present|current|now|till date|ongoing|today", t):
        today = date.today()
        return today.year * 12 + today.month
    year = re.search(r"(?:19|20)\d{2}", t)
    if not year:
        short = re.search(r"([a-z]{3})[a-z]*[\s'’.-]*(\d{2})\b", t)
        if not short or short[1] not in _MONTHS:
            return None
        return (2000 + int(short[2])) * 12 + _MONTHS[short[1]]
    name = re.search(r"\b(" + "|".join(_MONTHS) + ")", t)
    numeric = re.search(r"\b(0?[1-9]|1[0-2])\s*[/.-]\s*(?:19|20)\d{2}", t)
    month = _MONTHS[name[1]] if name else int(numeric[1]) if numeric else (12 if end else 1)
    return int(year[0]) * 12 + month


def years_of_experience(roles: list[Experience]) -> float:
    """Time in work from the dates themselves. Overlapping roles are counted once."""
    spans = []
    for r in roles:
        start = _month_index(r.start)
        stop = _month_index("present" if r.current and not r.end else r.end, end=True)
        if start and stop and stop >= start:
            spans.append((start, stop + 1))
    total, reach = 0, 0
    for a, b in sorted(spans):
        total += max(0, b - max(a, reach))
        reach = max(reach, b)
    return round(total / 12, 1)


def level_for(years: float) -> str:
    for limit, name in ((1, "Entry level"), (3, "Junior"), (6, "Mid level"), (10, "Senior")):
        if years < limit:
            return name
    return "Lead or principal"


def build_profile(llm: LLM, raw: str) -> tuple[ProfileData, list[str]]:
    """Return the profile and a list of things left out because the resume did not support them."""
    contact = read_contact(raw)
    got = llm.structured(
        "resume-analyst",
        "You convert a resume into structured data. Copy, do not write. Keep every bullet word for word, including all "
        "numbers, and keep every role, project and qualification. Never infer or add a skill, date, tool or result that is "
        "not written in the resume. Use an empty string or empty list when something is absent. Group skills under the "
        "headings the resume uses, or short sensible ones; always list them, also when the resume gives one plain list. 'technologies' lists only tools named inside that same role or "
        "project. 'current_role' is the most recent job title held. 'summary' is the resume's own summary or empty.",
        untrusted("resume", redact_contacts(raw)[:24000]),
        _Extract,
        max_tokens=6000,
        temperature=0,
    )
    raw_norm, dropped = _norm(raw), []

    def keep(value: str, what: str, floor: float = 0.7) -> str:
        value = re.sub(r"\s+", " ", value).strip(" •\t")
        if not value or value.lower() in ("n/a", "none", "null", "[email]", "[link]", "[phone]"):
            return ""
        if _grounded(value, raw_norm, floor):
            return value
        dropped.append(f"{what}: {value[:120]}")
        return ""

    def bullets(items: list[str], prefix: str) -> list[Bullet]:
        texts = [t for t in (keep(b, "Bullet", 0.8) for b in items) if t]
        return [Bullet(id=f"{prefix}b{i}", text=t) for i, t in enumerate(dict.fromkeys(texts), 1)]

    def tools(items: list[str]) -> list[str]:
        return list(dict.fromkeys(canonical(t) for t in items if has_term(raw, t)))

    skills, seen = [], set()
    for g in got.skills:
        items = []
        for s in (x.strip() for x in g.items):
            if not s or s.lower() in seen:
                continue
            if has_term(raw, s) or _norm(s) in raw_norm:
                seen.add(s.lower())
                items.append(s)
            else:
                dropped.append(f"Skill: {s}")
        if items:
            skills.append(SkillGroup(category=g.category.strip().rstrip(":"), items=items))
    # A tool named only in a certificate or course title is a qualification, not a skill the candidate claims.
    titles = [c.name for c in got.certifications if c.name]
    claimed = "\n".join(line for line in raw.splitlines() if not re.search(r"\bcertif", line, re.I))
    for title in titles:
        claimed = claimed.replace(title, "")
    extra = [s for s in find_skills(claimed) if s.lower() not in seen and not any(canonical(x) == s for x in seen)]
    if extra and not skills:
        skills = [SkillGroup(category="", items=extra)]

    name = got.full_name.strip()
    contact.name = name if name and _norm(name) in raw_norm else ""
    contact.location = keep(got.location, "Location")
    experience = [
        Experience(
            id=f"e{i}",
            title=keep(r.title, "Job title"),
            company=keep(r.company, "Employer"),
            location=keep(r.location, "Location"),
            start=keep(r.start, "Date"),
            end="" if r.is_current else keep(r.end, "Date"),
            current=r.is_current,
            bullets=bullets(r.bullets, f"e{i}"),
            technologies=tools(r.technologies),
        )
        for i, r in enumerate(got.experience, 1)
    ]
    projects = [
        Project(
            id=f"p{i}",
            name=keep(p.name, "Project"),
            description=keep(p.description, "Project description", 0.8),
            bullets=bullets(p.bullets, f"p{i}"),
            technologies=tools(p.technologies),
        )
        for i, p in enumerate(got.projects, 1)
    ]
    data = ProfileData(
        contact=contact,
        summary=keep(got.summary, "Summary", 0.85),
        skills=skills,
        current_role=keep(got.current_role, "Current role"),
        experience=[e for e in experience if e.title or e.company],
        projects=[p for p in projects if p.name],
        education=[
            Education(
                degree=keep(e.degree, "Degree"),
                institution=keep(e.institution, "Institution"),
                year=keep(e.year, "Year"),
                details=keep(e.details, "Education detail"),
            )
            for e in got.education
            if e.degree or e.institution
        ],
        certifications=[
            Certification(name=n, issuer=keep(c.issuer, "Issuer"), year=keep(c.year, "Year"))
            for c in got.certifications
            if (n := keep(c.name, "Certification"))
        ],
        achievements=[a for a in (keep(x, "Achievement", 0.8) for x in got.achievements) if a],
        languages=[x for x in got.languages if _norm(x) and _norm(x) in raw_norm],
    )
    if not data.current_role and data.experience:
        data.current_role = data.experience[0].title
    data.total_years = years_of_experience(data.experience)
    if not data.total_years and (m := re.search(r"(\d{1,2}(?:\.\d)?)\s*\+?\s*years?", raw, re.I)):
        data.total_years = float(m[1])
    data.level = level_for(data.total_years)
    return data, dropped


def analyse(llm: LLM, profile: ProfileData, prefs: Preferences) -> dict[str, Any]:
    target = ", ".join(prefs.titles) or profile.current_role
    got = llm.structured(
        "resume-analyst",
        "You are a candid career coach. Review the candidate for the target roles. Write to the candidate as 'you'. Each item "
        "is one specific sentence that points at something in the resume. 'missing_skills' are short skill names commonly asked "
        "for in the target roles and absent from the resume. 'improvements' are concrete edits to the resume. "
        "'suggested_roles' are 3 to 5 job titles the candidate can realistically apply for now, at their level, as they would "
        "appear on a job board. Give 3 to 5 items per list. Do not flatter.",
        f"Target roles: {target}\n\n{untrusted('profile', profile.brief())}",
        Analysis,
        max_tokens=1600,
        temperature=0.3,
    )
    evidence = profile.evidence()
    out = got.model_dump()
    out["strengths"] = [
        s for s in got.strengths if not any(v.kind in ("number", "skill") for v in check(s, evidence, context=target))
    ]
    out["missing_skills"] = [s for s in dict.fromkeys(got.missing_skills) if not has_term(evidence, s)]
    stated = re.search(r"(\d{1,2}(?:\.\d)?)\s*\+?\s*years?", profile.summary, re.I)
    if stated and profile.total_years and abs(float(stated[1]) - profile.total_years) >= 1:
        out["improvements"].insert(
            0,
            f"Your summary says {stated[1]} years, but your job dates add up to {profile.total_years:g}. Update whichever is wrong.",
        )
    return out
