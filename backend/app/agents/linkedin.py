"""LinkedIn reviewer.

LinkedIn's public API gives an app only a member's name, email and photo. The rest of the profile comes from files
LinkedIn lets members download themselves: the profile PDF, or the "Get a copy of your data" archive.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from ..documents.parser import DocumentError, extract_text
from ..llm.client import LLM, untrusted
from ..llm.guard import check
from ..schemas import Preferences, ProfileData
from ..sources.base import parse_date
from ..text import has_term, redact_contacts

MAX_CSV = 5_000_000


def _rows(zf: zipfile.ZipFile, *starts: str) -> list[dict[str, str]]:
    out = []
    for info in zf.infolist():
        base = info.filename.rsplit("/", 1)[-1].lower()
        if base.endswith(".csv") and base.startswith(starts) and info.file_size <= MAX_CSV:
            text = zf.read(info).decode("utf-8-sig", "replace")
            out += [
                {(k or "").strip(): (v or "").strip() for k, v in r.items() if isinstance(v, str)}
                for r in csv.DictReader(io.StringIO(text))
            ]
    return out


def read_export(data: bytes, filename: str) -> dict[str, Any]:
    """Return {'text', 'jobs'} from a profile PDF or a data archive."""
    if data.startswith(b"%PDF-"):
        return {"text": extract_text(data, filename), "jobs": []}
    if not data.startswith(b"PK\x03\x04"):
        raise DocumentError("Upload your LinkedIn profile PDF, or the ZIP from “Get a copy of your data”.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise DocumentError("The ZIP file is damaged. Download it from LinkedIn again.") from exc
    with zf:
        lines: list[str] = []
        for r in _rows(zf, "profile.csv"):
            lines += [
                f"Name: {r.get('First Name', '')} {r.get('Last Name', '')}",
                f"Headline: {r.get('Headline', '')}",
                f"About: {r.get('Summary', '')}",
                f"Industry: {r.get('Industry', '')}",
                f"Location: {r.get('Geo Location', '')}",
            ]
        for r in _rows(zf, "positions"):
            lines.append(
                f"Position: {r.get('Title', '')} at {r.get('Company Name', '')} ({r.get('Started On', '')} to {r.get('Finished On', '') or 'present'}) {r.get('Description', '')}"
            )
        for r in _rows(zf, "education"):
            lines.append(f"Education: {r.get('Degree Name', '')} {r.get('School Name', '')} {r.get('End Date', '')}")
        if skills := [r.get("Name", "") for r in _rows(zf, "skills")]:
            lines.append("Skills: " + ", ".join(skills))
        lines += [f"Certification: {r.get('Name', '')} {r.get('Authority', '')}" for r in _rows(zf, "certifications")]
        jobs = []
        for status, start, when in (
            ("applied", "job applications", "Application Date"),
            ("saved", "saved jobs", "Saved Date"),
        ):
            for r in _rows(zf, start):
                if r.get("Company Name") and r.get("Job Title"):
                    jobs.append(
                        {
                            "status": status,
                            "company": r["Company Name"],
                            "title": r["Job Title"],
                            "url": r.get("Job Url", ""),
                            "at": _date(r.get(when, "")),
                        }
                    )
    if not lines and not jobs:
        raise DocumentError(
            "No LinkedIn profile data was found in this ZIP. Choose the archive LinkedIn emailed to you."
        )
    return {"text": "\n".join(lines), "jobs": jobs}


def _date(value: str) -> str:
    for fmt in ("%m/%d/%y, %I:%M %p", "%m/%d/%Y, %I:%M %p", "%Y-%m-%d %H:%M:%S UTC"):
        try:
            return datetime.strptime(value, fmt).isoformat()
        except ValueError:
            continue
    d = parse_date(value)
    return d.isoformat() if d else ""


class _Review(BaseModel):
    missing_on_linkedin: list[str]
    outdated_or_different: list[str]
    only_on_linkedin: list[str]
    recommendations: list[str]
    headline: str
    about: str


def compare_profile(llm: LLM, linkedin_text: str, profile: ProfileData, prefs: Preferences) -> dict[str, Any]:
    evidence = f"{profile.evidence()}\n{linkedin_text}"
    got = llm.structured(
        "linkedin-reviewer",
        "Compare a LinkedIn profile with the same person's resume. Be specific and brief; each item is one sentence to the user ('you'). "
        "'missing_on_linkedin': in the resume, absent from LinkedIn. 'outdated_or_different': titles, dates or employers that disagree. 'only_on_linkedin': "
        "on LinkedIn but not in the resume, worth adding if true. 'recommendations': up to 5 edits that would help recruiters find this person. 'headline': a "
        "better headline under 200 characters. 'about': a better About section of 80 to 130 words in first person. Use only facts present in the two texts. "
        "Do not use praise such as 'expert' or 'passionate'.",
        f"Target roles: {', '.join(prefs.titles) or profile.current_role}\n\n{untrusted('linkedin', redact_contacts(linkedin_text)[:12000])}\n\n{untrusted('resume', profile.brief()[:9000])}",
        _Review,
        max_tokens=1800,
        temperature=0.2,
    )
    out = got.model_dump()
    out["missing_skills"] = [s for s in profile.all_skills() if not has_term(linkedin_text, s)]
    for key in ("headline", "about"):
        kept = [s for s in out[key].split(". ") if not check(s, evidence, context=", ".join(prefs.titles))]
        out[key] = ". ".join(kept) if key == "about" else (out[key] if len(kept) == len(out[key].split(". ")) else "")
    return out
