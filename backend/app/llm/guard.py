"""The fabrication guard.

Every sentence a model rewrites is compared with the resume text it came from. This is plain code, so a
persuasive job post or an over-eager model cannot talk its way past it. When a claim has no support, callers
keep the candidate's own wording.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import BaseModel

from ..text import SKILLS, has_term
from .client import LLM, untrusted


@dataclass(frozen=True)
class Violation:
    kind: str  # number | skill | name | certificate | tenure | seniority | outcome | inflation
    detail: str

    def __str__(self) -> str:
        return {
            "number": f"the figure “{self.detail}” is not in the resume",
            "skill": f"“{self.detail}” is not supported by the resume",
            "name": f"“{self.detail}” does not appear in the resume",
            "certificate": f"“{self.detail}” is only backed by a certificate, so it may be named as a certification but not as something used",
            "tenure": f"the resume does not state “{self.detail}”; total experience must not be credited to particular tools",
            "seniority": f"“{self.detail}” implies responsibility the resume does not state",
            "outcome": f"“{self.detail}” claims a result or lesson the resume does not state",
            "inflation": f"“{self.detail}” overstates the resume",
        }[self.kind]


_WORD_NUM = {
    w: n
    for n, w in enumerate(
        "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen twenty".split(),
        start=2,
    )
} | {"thirty": 30, "forty": 40, "fifty": 50, "hundred": 100, "thousand": 1000}
_NUM = re.compile(
    r"(?<![A-Za-z\d.])(\d+(?:[.,]\d+)*)\s*(%|percent\b|k\b|m\b|mn\b|million\b|lakhs?\b|crores?\b|cr\b|billion\b)?", re.I
)
_SCALE = {
    "k": 1e3,
    "m": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "lakh": 1e5,
    "lakhs": 1e5,
    "crore": 1e7,
    "crores": 1e7,
    "cr": 1e7,
    "billion": 1e9,
}


def _numbers(text: str) -> dict[str, str]:
    """normalised value -> as written. Percentages are kept apart from counts."""
    found: dict[str, str] = {}
    for m in _NUM.finditer(text):
        raw = m[1].replace(",", "")
        try:
            value = float(raw)
        except ValueError:  # a version such as 3.10.2
            found[raw] = m[0].strip()
            continue
        unit = (m[2] or "").lower()
        if unit in ("%", "percent"):
            found[f"{value:g}%"] = m[0].strip()
        else:
            found[f"{value * _SCALE.get(unit, 1):.12g}"] = m[0].strip()
    for word in re.findall(r"[a-z]+", text.lower()):
        if word in _WORD_NUM:
            found.setdefault(f"{_WORD_NUM[word]:g}", word)
    return found


_LEAD = re.compile(
    r"\b(led|lead|leading|managed|managing|headed|directed|directing|spearhead\w*|oversaw|overseeing|supervis\w+|"
    r"mentor\w*|architected|owned|owning|founded|championed|orchestrated a|drove|driving)\b",
    re.I,
)
_OUTCOME = re.compile(
    r"\b(increas\w+|improv\w+|reduc\w+|boost\w+|accelerat\w+|optimi[sz]\w+|enhanc\w+|streamlin\w+|sav(?:ed|ing)|"
    r"doubl\w+|tripl\w+|minimi[sz]\w+|maximi[sz]\w+|eliminat\w+|cut(?:ting)?|faster|higher|lower|"
    r"ensur\w+|resulting in|(?:which|that|this) (?:kept|made|helped|allowed|enabled|let)|"
    r"(?:taught|gave|showed) me|(?:i|i've|i have) learn(?:ed|t))\b",
    re.I,
)
# Plainer ways a resume may state a change. They support an outcome verb, but are not claims to look for.
_CHANGED = re.compile(
    r"\b(?:(?:came|went|brought|got) (?:down|up)|dropp\w+|fell|decreas\w+|grew|rose|less time|from \S+(?: \w+)? to \d)",
    re.I,
)
_INFLATED = re.compile(
    r"\b(experts?|expertise|expert-level|extensive\w*|seasoned|world-class|renowned|unparalleled|mastery|guru|"
    r"proven track record|deep(?:ly)? (?:knowledge|experience|understanding)|industry-leading|award-winning)\b",
    re.I,
)
_CAP = re.compile(r"[A-Za-z][A-Za-z0-9+#.&'/-]*")
_COMMON_CAPS = {
    "i",
    "i'm",
    "i've",
    "i'd",
    "i'll",
    "api",
    "apis",
    "ui",
    "ux",
    "it",
    "hr",
    "ai",
    "ats",
    "cv",
    "pdf",
    "b2b",
    "b2c",
    "saas",
    "kpi",
    "kpis",
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "english",
    "dear",
    "regards",
    "sincerely",
}


def _names(text: str) -> set[str]:
    """Words that look like proper nouns: capitalised mid-sentence, or with inner capitals anywhere."""
    out: set[str] = set()
    for sentence in re.split(r"(?<=[.!?:;])\s+|\n+|•|^-\s*", text):
        for i, m in enumerate(_CAP.finditer(sentence)):
            word = m[0].strip(".'-/&")
            word = re.sub(r"['’]s$", "", word)
            if len(word) < 2 or word.lower() in _COMMON_CAPS:
                continue
            if any(c.isupper() for c in word[1:]) or (i > 0 and word[0].isupper()):
                out.add(word)
    return out


def _mentions(haystack: str, word: str) -> bool:
    if word.lower() in haystack:
        return True
    parts = [p for p in re.split(r"[/&-]", word.lower()) if len(p) > 1]
    return len(parts) > 1 and all(p in haystack for p in parts)


_YEARS = re.compile(rf"\b(\d+(?:\.\d+)?|{'|'.join(_WORD_NUM)})\s*\+?\s*(?:years?|yrs?)\b", re.I)
# Where one statement about years ends and the next one starts.
_CLAUSE = re.compile(
    r"(?<!\d)[.;:!?](?=\s|$)|,\s*(?=including|of which|with \w+ years|most recently|currently|where )|\s(?=and (?:i|have|has) )|\n",
    re.I,
)


def _tenures(text: str) -> list[tuple[float, str, set[str]]]:
    """Each "N years" with the clause around it and the tools named in that clause."""
    out = []
    for clause in _CLAUSE.split(text):
        for m in _YEARS.finditer(clause):
            word = m[1].lower()
            out.append(
                (float(_WORD_NUM.get(word, 0) or word), clause.strip(), {t for t in SKILLS if has_term(clause, t)})
            )
    return out


def tenure_claims(new: str, source: str) -> list[Violation]:
    """Total experience says nothing about time spent with one tool, so that needs its own support."""
    stated = _tenures(source)
    return [
        Violation("tenure", f"{years:g} years with {', '.join(sorted(tools))}")
        for years, _, tools in _tenures(new)
        if tools and not any(years <= have and tools <= known for have, _, known in stated)
    ]


def certificate_claims(new: str, evidence: str, practice: str) -> list[Violation]:
    """Holding a certificate is not the same as having used the tool."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+", new):
        for term in SKILLS:
            if has_term(sentence, term) and has_term(evidence, term) and not has_term(practice, term):
                if not re.search(r"\bcertif", sentence, re.I):
                    out.append(Violation("certificate", term))
    return out


def check(new: str, source: str, *, terms: Iterable[str] = (), context: str = "") -> list[Violation]:
    """List every claim in `new` that `source` does not support.

    `terms` adds skills named by the job post. `context` holds words that are fine to repeat (the employer's
    name, the job title) but that prove nothing about the candidate.
    """
    out: list[Violation] = []
    known = _numbers(source)
    allowed = _numbers(context)
    out += [Violation("number", raw) for key, raw in _numbers(new).items() if key not in known and key not in allowed]
    context_words = context.lower()
    flagged: set[str] = set()
    for term in dict.fromkeys([*SKILLS, *terms]):
        if has_term(new, term) and not has_term(source, term) and not has_term(context, term):
            flagged.add(term.lower())
            out.append(Violation("skill", term))
    out += tenure_claims(new, source)
    haystack = source.lower()
    for name in sorted(_names(new)):
        if name.lower() in flagged or any(name.lower() in f for f in flagged):
            continue
        if not _mentions(haystack, name) and not _mentions(context_words, name):
            out.append(Violation("name", name))
    for kind, rx in (("seniority", _LEAD), ("outcome", _OUTCOME)):
        if (m := rx.search(new)) and not rx.search(source) and not (kind == "outcome" and _CHANGED.search(source)):
            out.append(Violation(kind, m[0]))
    for m in _INFLATED.finditer(new):
        if m[0].lower() not in haystack:
            out.append(Violation("inflation", m[0]))
    return out


def lost_figures(new: str, original: str) -> list[str]:
    """Numbers the rewrite left out. An achievement without its figure is worth less, so callers treat it as a fault."""
    have = _numbers(new)
    return [raw for key, raw in _numbers(original).items() if key not in have and raw.lower() not in ("two", "three")]


# --- second opinion --------------------------------------------------------------------------
class _Finding(BaseModel):
    index: int
    unsupported_words: str
    reason: str


class _Findings(BaseModel):
    unsupported: list[_Finding]


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z0-9+#]{4,}", text.lower())}


def second_opinion(llm: LLM, items: list[str], evidence: str) -> dict[int, str]:
    """Ask a model to spot meaning-level drift the rules miss. It can only reject text, never add any.

    A finding must point at exact words, and is dropped when every one of those words is in the resume:
    fact-checking models also raise false alarms, and those would delete true achievements.
    """
    if not items:
        return {}
    listing = "\n".join(f"[{i}] {text}" for i, text in enumerate(items))
    result = llm.structured(
        "fact-check",
        "You check statements a job applicant makes about themselves against their resume. Report a statement only when it claims a "
        "tool, duty, result, scale, seniority or qualification that the resume does not contain. These are NOT problems: rephrasing, "
        "summarising, leaving details out, reordering, naming the employer or role applied for, saying what the applicant would like "
        "to do, or saying why the work is relevant. For each problem give 'unsupported_words', copied exactly from the statement, and a "
        "short 'reason'. Most statements are fine; an empty list is the normal answer.",
        f"{untrusted('resume', evidence)}\n\n{untrusted('statements', listing)}",
        _Findings,
        max_tokens=900,
        temperature=0,
    )
    known, out = _stems(evidence), {}
    for f in result.unsupported:
        words = f.unsupported_words.strip()
        if (
            0 <= f.index < len(items)
            and words
            and words.lower() in items[f.index].lower()
            and not _stems(words) <= known
        ):
            out[f.index] = f"“{words}”: {f.reason}"
    return out
