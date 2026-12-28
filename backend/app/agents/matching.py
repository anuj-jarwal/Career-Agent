"""Match analyst: compares a job with the profile.

The model reads and judges; the score itself is arithmetic done here, and every "matching skill" must be
backed by the resume. That keeps scores comparable between jobs and stops invented matches.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel

from ..geo import location_fit
from ..llm.client import LLM, untrusted
from ..models import Job
from ..schemas import Preferences, ProfileData
from ..text import SKILLS, canonical, find_skills, has_term, salary_label


class _Need(BaseModel):
    skill: str
    importance: Literal["must", "nice"]
    resume_quote: str


class _Blocker(BaseModel):
    reason: str
    job_quote: str


class _Judgement(BaseModel):
    skills: list[_Need]
    min_years: float | None
    max_years: float | None
    role_fit: int
    seniority_fit: int
    domain_fit: int
    why_suitable: list[str]
    gaps: list[str]
    blockers: list[_Blocker]
    verdict: str


def _flat(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


_GENERIC = re.compile(
    r"\s+(?:design|development|experience|frameworks?|pipelines?|programming|integrations?|concepts|tools?|knowledge|skills?)$",
    re.I,
)
_NOT_A_SKILL = re.compile(r"\byears?\b|\benglish\b|\bfluen\w+|\bcommunication\b|\baccount\b|\bteam ?work\b", re.I)
# Doubt is not failure, and years are judged by experience_fit.
_NOT_A_BLOCKER = re.compile(r"cannot be (?:verified|confirmed)|can't be verified|unclear|unverified|\byears?\b", re.I)


def skill_name(raw: str) -> str:
    """Reads 'RESTful API design' as the skill 'REST APIs', and 'CI/CD pipelines' as 'CI/CD'."""
    name = canonical(raw)
    for candidate in (
        _GENERIC.sub("", raw.strip()),
        raw.strip().rstrip("s"),
        _GENERIC.sub("", raw.strip()).rstrip("s"),
    ):
        if canonical(candidate) != candidate or candidate in SKILLS:
            return canonical(candidate)
    return name[:80]


def experience_fit(years: float, low: float | None, high: float | None) -> int:
    if low is None and high is None:
        return 80
    if low is not None and years < low - 0.5:
        return max(0, round(100 - 30 * (low - years)))
    if high is not None and years > high + 1:
        return max(40, round(100 - 10 * (years - high)))
    return 100


def score_job(llm: LLM, job: Job, profile: ProfileData, prefs: Preferences) -> dict[str, Any]:
    evidence = profile.evidence()
    got = llm.structured(
        "match-analyst",
        "You compare one candidate with one job, as an experienced recruiter would. Be accurate, not encouraging.\n"
        "'skills': up to 16 specific skills or qualifications the job asks for, each a short name such as 'Kubernetes'. "
        "Only concrete tools, methods and certifications: no years of experience, spoken languages, soft skills or general phrases. "
        "'importance' is 'must' for requirements, 'nice' for preferences. 'resume_quote' is a short exact quote from the profile "
        "that proves the skill, or an empty string when there is no proof.\n"
        "'min_years' and 'max_years': total experience asked for, or null.\n"
        "'role_fit', 'seniority_fit', 'domain_fit': 0 to 100. role_fit compares day-to-day work; seniority_fit is low when the job is "
        "clearly above or below the candidate; domain_fit compares industry and problem area.\n"
        "'why_suitable': 2 to 4 sentences to the candidate ('you') tying real experience to real requirements.\n"
        "'gaps': up to 4 sentences on what the candidate lacks.\n"
        "'blockers': only hard conditions the candidate clearly fails, such as a required licence, citizenship or language, with an exact "
        "'job_quote'. Usually empty.\n'verdict': one plain sentence.",
        f"{untrusted('profile', profile.brief()[:9000])}\n\n"
        f"{untrusted('job', f'{job.title} at {job.company}{chr(10)}Location: {job.location} {job.work_mode}{chr(10)}{chr(10)}{job.description[:9000]}')}",
        _Judgement,
        max_tokens=1800,
        temperature=0.1,
    )
    return assemble(got, job, profile, prefs, evidence)


def assemble(got: _Judgement, job: Job, profile: ProfileData, prefs: Preferences, evidence: str) -> dict[str, Any]:
    flat_resume, flat_job = _flat(evidence), _flat(f"{job.title} {job.description}")
    matched, missing, seen = [], [], set()
    earned = possible = must_have = must_total = 0.0
    needs = [(n.skill, n.importance, n.resume_quote) for n in got.skills]
    if not needs:  # fall back to what plain reading finds
        needs = [(s, "must", "") for s in find_skills(job.description)[:12]]
    for skill, importance, quote in needs:
        name = skill_name(skill)
        if not name or name.lower() in seen or _NOT_A_SKILL.search(name):
            continue
        seen.add(name.lower())
        weight = 1.0 if importance == "must" else 0.4
        flat_quote = _flat(quote)
        if has_term(evidence, name):
            credit, how = 1.0, "stated"
        elif len(flat_quote.split()) >= 3 and flat_quote in flat_resume:
            credit, how = 0.7, "related"
        else:
            credit, how = 0.0, ""
        possible += weight
        earned += weight * credit
        if importance == "must":
            must_total += 1
            must_have += credit > 0
        row = {"skill": name, "importance": importance}
        if credit:
            matched.append(row | {"how": how, "evidence": quote.strip() if how == "related" else ""})
        else:
            missing.append(row)

    skill_fit = round(100 * earned / possible) if possible else 50
    low = job.exp_min if job.exp_min is not None else got.min_years
    high = job.exp_max if job.exp_max is not None else got.max_years
    exp_fit = experience_fit(profile.total_years, low, high)
    place, place_note = location_fit(
        job.location,
        job.work_mode,
        [*(job.regions or []), *([job.title] if job.work_mode == "remote" else [])],
        prefs.model_dump(),
    )

    def pct(v: int) -> int:
        return max(0, min(100, v))

    role, level, domain = pct(got.role_fit), pct(got.seniority_fit), pct(got.domain_fit)
    score = 0.45 * skill_fit + 0.20 * role + 0.18 * exp_fit + 0.07 * level + 0.05 * domain + 0.05 * place * 100

    gaps = [g.strip() for g in got.gaps if g.strip()][:4]
    caps: list[tuple[float, str]] = []
    blockers = [
        b.reason
        for b in got.blockers
        if len(_flat(b.job_quote).split()) >= 2
        and _flat(b.job_quote) in flat_job
        and not _NOT_A_BLOCKER.search(b.reason)
        and not any(has_term(b.reason, spoken) for spoken in profile.languages)
    ]
    if blockers:
        caps.append((45, "A hard requirement is not met"))
    if must_total >= 3 and must_have / must_total < 0.4:
        caps.append((50, "Fewer than 4 in 10 required skills are in your resume"))
    named = [m["skill"] for m in missing if m["importance"] == "must" and has_term(job.title, m["skill"])]
    if named:
        caps.append((58, f"The job title asks for {' and '.join(named)}, which your resume does not show"))
    if exp_fit < 40:
        caps.append((50, "The experience asked for is well above yours"))
    if level < 45:
        caps.append((58, "The level is clearly above or below yours"))
    if role < 40:
        caps.append((50, "The day-to-day work is different from yours"))
    if (
        job.salary_max
        and prefs.min_salary
        and job.salary_currency == prefs.salary_currency
        and job.salary_max < prefs.min_salary
    ):
        caps.append((55, "Pay is below your minimum"))
        gaps.append(f"Pay tops out at {salary_label(None, job.salary_max, job.salary_currency)}, below your minimum.")
    if place == 0:
        caps.append((40, place_note))
    if caps:
        score = min(score, min(c for c, _ in caps))

    absent = [m["skill"] for m in missing]
    return {
        "score": pct(round(score)),
        "parts": {
            "skills": skill_fit,
            "role": role,
            "experience": exp_fit,
            "seniority": level,
            "domain": domain,
            "location": round(place * 100),
        },
        "matched": matched,
        "missing": missing,
        # A reason that leans on a skill the resume does not show is not a reason.
        "why": [w.strip() for w in got.why_suitable if w.strip() and not any(has_term(w, a) for a in absent)][:4],
        "gaps": gaps,
        "blockers": blockers,
        "limits": [why for _, why in caps],
        "location_note": place_note,
        "experience": {"asked_min": low, "asked_max": high, "yours": profile.total_years},
        "verdict": got.verdict.strip(),
    }
