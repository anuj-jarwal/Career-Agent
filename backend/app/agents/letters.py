"""Letter writer: cover letters, application emails, LinkedIn notes and follow-ups.

Drafts go through the same loop: write, check every sentence, revise with the objections, and finally drop any
sentence that still cannot be supported. Nothing here sends anything.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from ..llm.client import LLM, LLMError, untrusted
from ..llm.guard import certificate_claims, check, second_opinion, tenure_claims
from ..models import Job
from ..schemas import ProfileData
from ..text import has_term
from .tailor import job_terms

_CLICHES = re.compile(
    r"i am writing to (?:express|apply)|i am excited to|i was excited to|thrilled|passionate|perfect (?:fit|match|candidate)|ideal candidate|"
    r"dynamic|fast-paced|leverag\w+|synerg\w+|cutting-edge|hit the ground running|proven track record|unique blend|"
    r"aligns? (?:perfectly|seamlessly)|i am confident that|valuable asset|look no further|esteemed|testament|delve|resonates?",
    re.I,
)
_PLACEHOLDER = re.compile(r"\[[^\]]{2,40}\]|\{\{?[^}]+\}?\}|\bXX+\b|<[A-Za-z ]+>")
_LATER = re.compile(
    r"\b(?:up)?on request|\bcan (?:also )?(?:share|send|provide)|\bhappy to (?:share|send|provide)|\bwill (?:share|send|provide)",
    re.I,
)
_FIRST = re.compile(r"\b(i|i'm|i've|i'd|my|me|mine|myself)\b", re.I)

_VOICE = (
    "Write as the candidate, in plain, warm, direct English that sounds like one person writing to another. Vary sentence length. "
    "Say what the candidate did, for whom, and why it matters for this job. Use only facts from the profile; never add tools, numbers, "
    "results or duties. State years as total experience only; never say or imply that many years with a particular tool unless the profile "
    "says so. Do not mention skills the candidate lacks. Facts about the employer may come only from the job post or the company "
    "notes. No clichés, no flattery, no placeholders, no greeting or sign-off unless asked."
)


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"“'])", text.strip()) if s]


class Reviewer:
    """Checks drafts for one candidate and one job."""

    def __init__(self, profile: ProfileData, job: Job, company_notes: str = ""):
        self.evidence, self.practice = profile.evidence(), profile.practice()
        self.terms = job_terms(job)
        self.known_names = f"{job.company} {job.title}"
        self.outside = f"{job.title} {job.company}\n{job.description}\n{company_notes}"

    def problem(self, sentence: str) -> str:
        if m := _PLACEHOLDER.search(sentence):
            return f"contains the placeholder {m[0]}"
        if _FIRST.search(sentence):
            found = check(sentence, self.evidence, terms=self.terms, context=self.known_names)
            # Naming the employer's product is fine; it is not a claim about the candidate.
            found = [v for v in found if not (v.kind == "name" and v.detail.lower() in self.outside.lower())]
            found += certificate_claims(sentence, self.evidence, self.practice)
        else:
            found = [
                v
                for v in check(sentence, f"{self.evidence}\n{self.outside}", terms=self.terms)
                if v.kind in ("number", "name", "skill")
            ] + tenure_claims(sentence, self.evidence)
        return "; ".join(dict.fromkeys(map(str, found)))

    def review(self, paragraphs: list[str]) -> list[str]:
        notes = []
        for p in paragraphs:
            for s in sentences(p):
                if why := self.problem(s):
                    notes.append(f"“{s}”: {why}")
                if m := _CLICHES.search(s):
                    notes.append(f"“{s}”: replace the stock phrase “{m[0]}” with something specific")
        return notes

    def scrub(self, paragraphs: list[str]) -> tuple[list[str], list[str]]:
        """Remove sentences that still make an unsupported claim."""
        kept, removed = [], []
        for p in paragraphs:
            good = []
            for s in sentences(p):
                (removed if self.problem(s) else good).append(s)
            if good:
                kept.append(" ".join(good))
        return kept, removed


class _Letter(BaseModel):
    paragraphs: list[str]


def _words(paragraphs: list[str]) -> int:
    return sum(len(p.split()) for p in paragraphs)


def company_notes(company: dict[str, Any] | None) -> str:
    c = company or {}
    return "\n".join(x for x in (c.get("overview", ""), ", ".join(c.get("products") or []), c.get("industry", "")) if x)


def write_cover_letter(
    llm: LLM, profile: ProfileData, job: Job, company: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    notes = company_notes(company)
    reviewer = Reviewer(profile, job, notes)
    match = job.match or {}
    strong = [m["skill"] for m in match.get("matched", [])]
    lacking = [m["skill"] for m in match.get("missing", [])]
    ask = (
        f"{untrusted('job', f'{job.title} at {job.company}{chr(10)}{job.description[:6000]}')}\n\n"
        f"{untrusted('company notes', notes or 'none')}\n\n{untrusted('profile', profile.brief()[:9000])}\n\n"
        f"Skills shared with this job: {', '.join(strong) or 'see profile'}\nDo not mention: {', '.join(lacking) or 'nothing'}"
    )
    system = (
        f"{_VOICE}\nWrite the body of a cover letter in 3 or 4 paragraphs, 200 to 280 words in total.\n"
        f"Paragraph 1: name the role and {job.company}, say in concrete words what this team is building or needs, taken from the job post, and "
        "name the piece of the candidate's work that prepared them for it.\n"
        "Middle: take two or three needs from the job post in turn. For each, say what the need is and then what the candidate did that is like it, with "
        "its figures. Explain the link in the candidate's own words. Choose; do not list every line of the resume.\n"
        "Phrase each link differently; do not start sentence after sentence with 'You need'.\n"
        "Last paragraph: one or two sentences naming something specific the candidate would like to discuss.\n"
        "Do not say what the work taught the candidate or what effect it had, unless the profile says so. Do not comment on the letter itself or on how well the candidate fits."
    )
    evidence = f"{reviewer.evidence[:12000]}\n\nApplying to: {job.title}, {job.company}"

    def write(prompt: str, temperature: float) -> list[str]:
        got = llm.structured("letter-writer", system, prompt, _Letter, max_tokens=1300, temperature=temperature)
        return [p.strip() for p in got.paragraphs if p.strip()]

    def faults(text: list[str]) -> tuple[list[str], list[str]]:
        """(notes for a rewrite, sentences that must not stay)."""
        notes = reviewer.review(text)
        claims = [s for p in text for s in sentences(p) if _FIRST.search(s)]
        flagged = second_opinion(llm, claims, evidence)
        notes += [f"“{claims[i]}”: not supported by the resume, {why}" for i, why in flagged.items()]
        starts = Counter(" ".join(s.split()[:2]) for p in text for s in sentences(p))
        for start, n in starts.items():
            if n >= 3:
                notes.append(
                    f"{n} sentences start with “{start}”. Join each need and the matching work into one sentence, phrased differently each time."
                )
        if _words(text) < 160:
            notes.append(
                f"The letter has only {_words(text)} words. Write 200 to 300 by describing more of the candidate's real work in detail, keeping its figures."
            )
        return notes, [claims[i] for i in flagged]

    draft = write(ask, 0.5)
    issues, unsupported = faults(draft)
    rounds = 0
    while issues and rounds < 2:
        rounds += 1
        fix = f"{ask}\n\nYour draft:\n{untrusted('draft', chr(10).join(draft))}\n\nFix these problems and return the whole letter again:\n- "
        try:
            revised = write(fix + "\n- ".join(issues[:12]), 0.3)
            new_issues, new_unsupported = faults(revised)
        except LLMError:
            break
        if revised and len(new_issues) <= len(issues):
            draft, issues, unsupported = revised, new_issues, new_unsupported
    draft, removed = reviewer.scrub(draft)
    for bad in unsupported:
        if any(bad in p for p in draft):
            draft = [" ".join(s for s in sentences(p) if s != bad) for p in draft]
            removed.append(bad)
    draft = [p for p in draft if p.strip()]
    if _words(draft) < 70:
        raise LLMError(
            "Too little of the cover letter could be supported by your resume. Try again, or add detail to your profile."
        )
    name = job.company if any(job.company.lower() in p.lower() for p in draft) else ""
    if not name:
        draft[0] = f"I would like to be considered for the {job.title} role at {job.company}. {draft[0]}"
    today = date.today()
    content = {
        "contact": profile.contact.model_dump(),
        "company": job.company,
        "job_title": job.title,
        "date": f"{today.day} {today:%B %Y}",
        "greeting": f"Dear {job.company} hiring team,",
        "paragraphs": draft,
    }
    return content, {"revisions": rounds, "removed": removed, "words": _words(draft)}


class _Outreach(BaseModel):
    email_paragraphs: list[str]
    connection_note: str
    recruiter_message: str


_ATTACHED = re.compile(r"\battach|\benclosed\b", re.I)


def write_outreach(
    llm: LLM, profile: ProfileData, job: Job, company: dict[str, Any] | None = None, has_letter: bool = True
) -> dict[str, Any]:
    """An application email, a LinkedIn connection note and a recruiter message."""
    notes = company_notes(company)
    reviewer = Reviewer(profile, job, notes)
    strong = [m["skill"] for m in (job.match or {}).get("matched", [])]
    ask = (
        f"{untrusted('job', f'{job.title} at {job.company}{chr(10)}{job.description[:4500]}')}\n\n"
        f"{untrusted('company notes', notes or 'none')}\n\n{untrusted('profile', profile.brief()[:7000])}\n\n"
        f"Skills shared with this job: {', '.join(strong) or 'see profile'}\n"
        f"Do not mention: {', '.join(m['skill'] for m in (job.match or {}).get('missing', [])) or 'nothing'}"
    )
    system = (
        f"{_VOICE}\n'email_paragraphs': 3 short paragraphs, 90 to 150 words in total, for an application email.\n"
        "Paragraph 1: the role applied for, and one concrete thing this employer does or needs, from the job post or company notes.\n"
        "Paragraph 2: the candidate's most relevant experience and skills for this job, with their real figures.\n"
        "Paragraph 3: one or two sentences that link a need in the job post to work the candidate has done, as the reason to consider them.\n"
        "Do not mention attachments, notice period, salary or links; they are added below automatically. "
        "'connection_note': a LinkedIn connection "
        "request under 270 characters. 'recruiter_message': a LinkedIn message under 90 words that asks one clear question about the role."
    )
    evidence = f"{reviewer.evidence[:12000]}\n\nApplying to: {job.title}, {job.company}"
    best: _Outreach | None = None
    extra, unsupported = "", []
    for _ in range(3):
        got = llm.structured("letter-writer", system, ask + extra, _Outreach, max_tokens=900, temperature=0.4)
        issues = reviewer.review([*got.email_paragraphs, got.connection_note, got.recruiter_message])
        claims = [s for p in got.email_paragraphs for s in sentences(p) if _FIRST.search(s)]
        flagged = second_opinion(llm, claims, evidence)
        unsupported = [claims[i] for i in flagged]
        issues += [f"“{claims[i]}”: not supported by the resume, {why}" for i, why in flagged.items()]
        if len(got.connection_note) > 290:
            issues.append("connection_note is longer than 270 characters")
        best = got
        if not issues:
            break
        extra = "\n\nAvoid these problems from the last draft:\n- " + "\n- ".join(issues[:8])
    assert best is not None

    def clean(text: str) -> str:
        return " ".join(reviewer.scrub([text])[0])

    def keep(s: str) -> bool:
        # The app states the attachments and requested details itself, so the draft must not promise them as well.
        return s not in unsupported and not _LATER.search(s) and not _ATTACHED.search(s)

    body = [" ".join(s for s in sentences(clean(p)) if keep(s)) for p in best.email_paragraphs]
    paragraphs = [p for p in body if p]
    paragraphs = _name_the_role(paragraphs, job)
    if not re.search(
        r"\bI (?:have|built|build|led|work|worked|developed|designed|wrote|run|ran|moved|managed)\b",
        " ".join(paragraphs),
    ):
        paragraphs.append(introduction(profile, job))  # the checks removed the experience, so state it from facts
    paragraphs.append(
        "I have attached a resume tailored to this role and a cover letter."
        if has_letter
        else "I have attached a resume tailored to this role."
    )
    note = clean(best.connection_note)
    message = clean(best.recruiter_message)
    # When the checks leave too little, introduce the candidate from facts alone.
    if len(note) < 100:
        note = f"Hello, {introduction(profile, job)} I am interested in the {job.title} role at {job.company} and would be glad to connect."
        if len(note) > 295:
            note = f"Hello, I am interested in the {job.title} role at {job.company} and would be glad to connect."
    if not re.search(r"\bexperience\b|\bI (?:have|work|build|built)\b", message):
        message = f"Hello, {introduction(profile, job)} {message}".strip()
    while len(note) > 295 and len(sentences(note)) > 1:
        note = " ".join(sentences(note)[:-1])
    name = profile.contact.name
    return {
        "email_subject": f"Application: {job.title}" + (f" – {name}" if name else ""),
        "email_body": _wrap(paragraphs, profile, f"Dear {job.company} hiring team,"),
        "connection_note": note[:300],
        "recruiter_message": message,
    }


def _name_the_role(paragraphs: list[str], job: Job) -> list[str]:
    """The first paragraph names the exact role once, even when the draft shortened its title."""
    first = paragraphs[0] if paragraphs else ""
    if job.title.lower() in first.lower():
        return paragraphs
    exact = f"I am applying for the {job.title} role at {job.company}"
    said = rf"\bI(?:['’]m| am)\s+(?:applying|writing to apply)\s+(?:for|to)\s[^.;]{{0,120}}?\b(?:role|position|opening)\b(?:\s+(?:at|with)\s+{re.escape(job.company)})?"
    fixed, found = re.subn(said, lambda _: exact, first, count=1, flags=re.I)
    return [fixed, *paragraphs[1:]] if found else [f"{exact}.", *paragraphs]


def introduction(profile: ProfileData, job: Job) -> str:
    """One sentence about the candidate made only of profile facts."""
    practice = profile.practice()
    tools = [m["skill"] for m in (job.match or {}).get("matched", []) if has_term(practice, m["skill"])][:3]
    years = f" with {int(profile.total_years)} years of experience" if profile.total_years >= 2 else ""
    listed = " and ".join([", ".join(tools[:-1]), tools[-1]] if len(tools) > 1 else tools)
    article = "an" if profile.current_role[:1].lower() in "aeiou" else "a"
    who = f"I am {article} {profile.current_role}{years}." if profile.current_role else ""
    return f"{who}{f' I have worked with {listed}.' if listed else ''}".strip()


def _wrap(paragraphs: list[str], profile: ProfileData, greeting: str) -> str:
    c = profile.contact
    sign = "\n".join(
        x for x in ("Kind regards,", c.name, c.phone, next((u for u in c.links if "linkedin.com" in u), "")) if x
    )
    return "\n\n".join([greeting, *paragraphs, sign])


class _FollowUp(BaseModel):
    paragraphs: list[str]


def write_follow_up(llm: LLM | None, profile: ProfileData, job: Job, applied: datetime) -> str:
    """A short check-in. Falls back to fixed wording, which is always safe."""
    day = f"{applied.day} {applied:%B}"
    paragraphs = [
        f"I applied for the {job.title} role at {job.company} on {day} and wanted to check whether you need anything else from me.",
        "I am still interested in the position and happy to share more detail or arrange a call at a time that suits you.",
    ]
    if llm:
        reviewer = Reviewer(profile, job)
        try:
            got = llm.structured(
                "letter-writer",
                f"{_VOICE}\nWrite the body of a polite follow-up email of 50 to 80 words in 2 short paragraphs. It says the candidate applied on {day}, "
                "mentions one relevant piece of real experience, and asks about next steps. No pressure.",
                f"{untrusted('job', f'{job.title} at {job.company}')}\n\n{untrusted('profile', profile.brief()[:6000])}",
                _FollowUp,
                tier="fast",
                max_tokens=350,
                temperature=0.4,
            )
            body = [p for p in got.paragraphs if p.strip()]
            dated = has_term(" ".join(body), str(applied.day))
            if body and dated and not [n for n in reviewer.review(body) if day not in n]:
                paragraphs = body
        except LLMError:
            pass
    return _wrap(paragraphs, profile, f"Dear {job.company} hiring team,")
