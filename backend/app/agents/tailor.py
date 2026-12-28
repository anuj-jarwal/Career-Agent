"""Resume tailor: rewrites wording for one job, then proves every change against the original.

Employers, titles, dates, degrees and certifications are copied by code and never pass through the model.
Skills are only reordered. Summary and bullets are rewritten, checked, retried once with the objections, and
put back to the original wording if they still claim something the resume does not.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from ..llm.client import LLM, LLMError, untrusted
from ..llm.guard import certificate_claims, check, lost_figures, second_opinion, tenure_claims
from ..models import Job
from ..schemas import Experience, ProfileData, Project
from ..text import find_skills, has_term


class _Line(BaseModel):
    id: str
    matters: str
    text: str


class _Lines(BaseModel):
    lines: list[_Line]


class _Summary(BaseModel):
    summary: str


_LIMITS = (
    "Limits: you may rephrase, reorder and tighten, and use the job post's word for something the candidate really did. Never add a tool, number, "
    "result, duty, team size, seniority or claim that the source does not contain. Do not end with invented benefits such as 'improving efficiency'. "
    "No praise such as 'expert' or 'extensive'. Plain words."
)
_LINES = (
    "You rewrite resume lines for one specific job. For every line, first note in 'matters' which part of it this employer cares about, in a few "
    "words. Then write 'text' so that part comes first.\n"
    "Ways to improve a line without claiming more: open with the result when the line states one ('Migrated invoices to a queue, which halved "
    "failures' becomes 'Halved invoice failures by migrating them to a queue'); open with the strongest true verb; name the tool or kind of system the "
    "post asks for early; use the post's own term for the same thing; say what the work was for; cut filler and split long lines.\n"
    "Rewrite every line that relates to this job. Copy a line unchanged only when no wording would serve this employer better.\n"
    "Keep every number and every named tool of the original line. Start with a past-tense verb. One or two printed lines each.\n"
    f"{_LIMITS}\nReturn every line with its own id, and list the lines of each role from most to least relevant to this job."
)
_SUMMARY = (
    "You write the summary at the top of a resume for one specific job: 2 or 3 complete sentences, under 60 words, no first person, no employer names.\n"
    "Sentence 1: the current role, the total years of experience, and the kind of work done.\n"
    "Sentence 2: four to six tools this job asks for that the candidate has really used, as a normal sentence such as 'Works with A, B and C.'\n"
    "Sentence 3: one real result or piece of work from the profile, with its figure, that is close to this job.\n"
    "Never say or imply that all the years were spent with a particular tool or in a particular industry.\n"
    f"{_LIMITS}"
)


def job_terms(job: Job) -> list[str]:
    match = job.match or {}
    named = [x["skill"] for x in [*match.get("matched", []), *match.get("missing", [])]]
    return list(dict.fromkeys([*named, *find_skills(job.description)]))


def _entry_source(e: Experience | Project) -> str:
    """What is known about one role or project. A tool used elsewhere does not count here."""
    head = f"{e.title}, {e.company}, {e.location}" if isinstance(e, Experience) else f"{e.name}. {e.description}"
    return "\n".join([head, ", ".join(e.technologies), *(b.text for b in e.bullets)])


def tailor_resume(llm: LLM, profile: ProfileData, job: Job) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (resume content, change report)."""
    terms = job_terms(job)
    evidence = profile.evidence()
    practice = profile.practice()
    usable = [t for t in terms if has_term(practice, t)]
    entries: dict[str, Experience | Project] = {e.id: e for e in [*profile.experience, *profile.projects]}
    # id -> (original text, everything that may support a rewrite)
    lines: dict[str, tuple[str, str]] = {}
    for e in entries.values():
        src = _entry_source(e)
        for b in e.bullets:
            lines[b.id] = (b.text, src)
        if isinstance(e, Project) and e.description:
            lines[f"{e.id}d"] = (e.description, src)

    job_text = untrusted("job", f"{job.title} at {job.company}\n{job.description[:6000]}")
    honest = f"Terms from the job post that the candidate can honestly use: {', '.join(usable) or 'none'}"
    about = untrusted("profile", profile.brief()[:9000])
    originals = {k: v[0] for k, v in lines.items()} | {"summary": profile.summary}
    sources = {k: v[1] for k, v in lines.items()} | {"summary": evidence}

    def objection(key: str, text: str) -> str:
        """Why this wording cannot be used, or an empty string."""
        if not text:
            return "the rewrite was empty"
        if text == originals[key]:
            return ""
        found = list(map(str, check(text, sources[key], terms=terms)))
        if key != "summary":
            found += [f"it leaves out the figure “{x}”" for x in lost_figures(text, originals[key])]
        else:
            found += map(str, certificate_claims(text, evidence, practice))
            if m := re.search(r"\b(?:the candidate|i|my|he|she|they|their)\b", text, re.I):
                found.append(f"a resume summary leaves out “{m[0]}”")
            if len(find_skills(text)) > 8:
                found.append("it lists too many tools; name only the four to six this job asks for most")
            if len(text.split()) > 90:
                found.append("it is too long for a summary")
        return "; ".join(dict.fromkeys(found))

    def ask_lines(extra: str, temperature: float) -> dict[str, str]:
        listing = "\n".join(f"[{i}] {text}" for i, (text, _) in lines.items())
        got = llm.structured(
            "resume-tailor",
            _LINES,
            f"{job_text}\n\n{honest}\n\n{about}\n\nLines to rewrite:\n{untrusted('lines', listing)}{extra}",
            _Lines,
            max_tokens=4500,
            temperature=temperature,
        )
        return {
            i: _ending(" ".join(x.text.split()), lines[i][0]) for x in got.lines if (i := x.id.strip("[] ")) in lines
        }

    def ask_summary(extra: str, temperature: float) -> dict[str, str]:
        got = llm.structured(
            "resume-tailor",
            _SUMMARY,
            f"{job_text}\n\n{honest}\n\n{about}{extra}",
            _Summary,
            max_tokens=400,
            temperature=temperature,
        )
        text = " ".join(got.summary.split())
        if tenure_claims(text, evidence):  # "6 years building X in Python": keep the total, drop what it is credited to
            text = re.sub(r"(years of (?:\w+ )?experience)[^.]*", r"\1", text, count=1)
        return {"summary": text}

    proposed: dict[str, str] = {}
    problems: dict[str, str] = {}
    order: dict[str, int] = {}
    for ask in (ask_summary, ask_lines) if lines else (ask_summary,):
        first = ask("", 0.4)
        if ask is ask_lines:
            order = {k: i for i, k in enumerate(first)}
        proposed |= first
        bad = {k: why for k, text in first.items() if (why := objection(k, text))}
        if bad:
            notes = "\n".join(f"[{k}] {first[k]}\n  Problem: {why}" for k, why in bad.items())
            extra = f"\n\nThese drafts were rejected. Fix exactly the named problem and keep what was good:\n{untrusted('rejected', notes)}"
            try:
                again = ask(extra, 0.2)
            except LLMError:
                again = {}  # the originals are always a safe answer
            for k in list(bad):
                if k in again and not objection(k, again[k]):
                    proposed[k] = again[k]
                    del bad[k]
        problems |= bad

    # A second reader looks for drift in meaning that fixed rules cannot see.
    changed = [k for k in proposed if k not in problems and proposed[k] != originals[k]]
    if changed:
        flagged = second_opinion(llm, [proposed[k] for k in changed], evidence[:12000])
        for i, why in flagged.items():
            problems[changed[i]] = f"not supported by your resume: {why}"

    final = {k: originals[k] if k in problems or k not in proposed else proposed[k] for k in originals}
    if final["summary"] == originals["summary"]:
        final["summary"] = plain_summary(profile, usable)
        if final["summary"] != originals["summary"]:
            problems.pop("summary", None)
    names = (
        {b.id: _label(e) for e in entries.values() for b in e.bullets}
        | {f"{p.id}d": p.name for p in profile.projects}
        | {"summary": "Summary"}
    )
    changes = [
        {
            "id": k,
            "where": names[k],
            "before": originals[k],
            "after": final[k],
            "state": "kept" if k in problems else "rewritten",
            "reason": problems.get(k, ""),
        }
        for k in ["summary", *lines]
        if k in problems or final[k] != originals[k]
    ]

    def ordered(e: Experience | Project) -> list[str]:
        ranked = sorted(e.bullets, key=lambda b: order.get(b.id, 999))
        return [final[b.id] for b in ranked if final[b.id]]

    skills = rank_skills(profile, terms)
    content = {
        "contact": profile.contact.model_dump(),
        "headline": profile.current_role,
        "summary": final["summary"],
        "technical": any(has_term(evidence, t) for t in find_skills(evidence)[:1]),
        "skills": skills,
        "experience": [
            {
                "title": e.title,
                "company": e.company,
                "location": e.location,
                "start": e.start,
                "end": e.end,
                "current": e.current,
                "bullets": ordered(e),
            }
            for e in profile.experience
        ],
        "projects": [
            {
                "name": p.name,
                "description": final.get(f"{p.id}d", p.description),
                "technologies": p.technologies,
                "bullets": ordered(p),
            }
            for p in _by_relevance(profile.projects, terms)
        ],
        "education": [x.model_dump() for x in profile.education],
        "certifications": [x.model_dump() for x in profile.certifications],
        "achievements": profile.achievements,
        "languages": profile.languages,
    }
    report = {"changes": changes, "keywords": keyword_report(profile, content, terms)}
    return content, report


def _ending(text: str, original: str) -> str:
    """Full stops at the end of bullets stay the way the candidate has them."""
    return f"{text.rstrip('.')}." if original.rstrip().endswith(".") and text else text.rstrip(".")


def plain_summary(profile: ProfileData, usable: list[str]) -> str:
    """The candidate's own summary plus the tools this job asks for that appear in their work. Built from facts alone."""
    work = "\n".join(_entry_source(e) for e in [*profile.experience, *profile.projects])
    base = profile.summary.strip()
    if not base:
        years = f" with {int(profile.total_years)} years of experience" if profile.total_years >= 2 else ""
        base = f"{profile.current_role}{years}." if profile.current_role else ""
    tools = [t for t in usable if has_term(work, t) and not has_term(base, t)][:5]
    if not tools:
        return base
    listed = tools[0] if len(tools) == 1 else f"{', '.join(tools[:-1])} and {tools[-1]}"
    return f"{base.rstrip('.')}. Has worked with {listed}.".lstrip(". ")


def _label(e: Experience | Project) -> str:
    return f"{e.title}, {e.company}" if isinstance(e, Experience) else e.name


def _by_relevance(projects: list[Project], terms: list[str]) -> list[Project]:
    return sorted(projects, key=lambda p: -sum(has_term(_entry_source(p), t) for t in terms))


def rank_skills(profile: ProfileData, terms: list[str]) -> list[dict[str, Any]]:
    """The candidate's own skills, with the ones this job asks for first."""

    def asked(skill: str) -> bool:
        return any(has_term(skill, t) for t in terms)

    groups = [
        {"category": g.category, "items": sorted(g.items, key=lambda s: not asked(s))}
        for g in profile.skills
        if g.items
    ]
    return sorted(groups, key=lambda g: -sum(asked(s) for s in g["items"]))


def plain_text(content: dict[str, Any]) -> str:
    parts = [content["headline"], content["summary"], *(", ".join(g["items"]) for g in content["skills"])]
    for e in content["experience"]:
        parts += [e["title"], e["company"], *e["bullets"]]
    for p in content["projects"]:
        parts += [p["name"], p["description"], ", ".join(p["technologies"]), *p["bullets"]]
    parts += [f"{c['name']} {c['issuer']}" for c in content["certifications"]] + [
        f"{e['degree']} {e['details']}" for e in content["education"]
    ]
    return "\n".join(x for x in parts if x)


def keyword_report(profile: ProfileData, content: dict[str, Any], terms: list[str]) -> dict[str, Any]:
    text = plain_text(content)
    # Being listed once under Skills is weaker than also appearing in the work itself.
    shown = "\n".join(
        [content["summary"], *(b for e in [*content["experience"], *content["projects"]] for b in e["bullets"])]
    )
    present = [t for t in terms if has_term(text, t)]
    return {
        "present": present,
        "in_context": [t for t in present if has_term(shown, t)],
        "absent": [t for t in terms if t not in present],
        "coverage": round(100 * len(present) / len(terms)) if terms else 0,
    }
