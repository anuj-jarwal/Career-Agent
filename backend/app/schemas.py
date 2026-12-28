"""Validated shapes stored as JSON and exchanged with the frontend."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

WorkMode = Literal["remote", "hybrid", "onsite"]


class Contact(BaseModel):
    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    links: list[str] = []


class Bullet(BaseModel):
    id: str
    text: str = Field(max_length=1200)


class SkillGroup(BaseModel):
    category: str = ""
    items: list[str] = []


class Experience(BaseModel):
    id: str
    title: str = ""
    company: str = ""
    location: str = ""
    start: str = ""
    end: str = ""
    current: bool = False
    bullets: list[Bullet] = []
    technologies: list[str] = []


class Project(BaseModel):
    id: str
    name: str = ""
    description: str = ""
    bullets: list[Bullet] = []
    technologies: list[str] = []


class Education(BaseModel):
    degree: str = ""
    institution: str = ""
    year: str = ""
    details: str = ""


class Certification(BaseModel):
    name: str
    issuer: str = ""
    year: str = ""


class ProfileData(BaseModel):
    contact: Contact = Contact()
    current_role: str = ""
    total_years: float = 0
    level: str = ""
    summary: str = ""
    skills: list[SkillGroup] = []
    experience: list[Experience] = []
    projects: list[Project] = []
    education: list[Education] = []
    certifications: list[Certification] = []
    achievements: list[str] = []
    languages: list[str] = []

    def all_skills(self) -> list[str]:
        return list(dict.fromkeys(s for g in self.skills for s in g.items))

    def evidence(self) -> str:
        """Everything the candidate has stated about themselves. The guard's source of truth."""
        lines = [
            self.current_role,
            self.summary,
            f"{self.total_years:g} years of total experience",
            f"{int(self.total_years)}+ years",
        ]
        lines += [f"{g.category}: {', '.join(g.items)}" for g in self.skills]
        for e in self.experience:
            lines += [
                f"{e.title}, {e.company}, {e.location}, {e.start} {e.end}",
                ", ".join(e.technologies),
                *(b.text for b in e.bullets),
            ]
        for p in self.projects:
            lines += [p.name, p.description, ", ".join(p.technologies), *(b.text for b in p.bullets)]
        lines += [f"{e.degree}, {e.institution}, {e.year}, {e.details}" for e in self.education]
        lines += [f"{c.name}, {c.issuer}, {c.year}" for c in self.certifications]
        lines += [*self.achievements, ", ".join(self.languages), self.contact.location]
        return "\n".join(x for x in lines if x.strip(" ,:"))

    def practice(self) -> str:
        """What the candidate says they have used or done. Leaves out certificates and courses."""
        lines = [self.summary, *(", ".join(g.items) for g in self.skills)]
        for e in self.experience:
            lines += [", ".join(e.technologies), *(b.text for b in e.bullets)]
        for p in self.projects:
            lines += [p.name, p.description, ", ".join(p.technologies), *(b.text for b in p.bullets)]
        return "\n".join(x for x in lines if x)

    def brief(self, with_ids: bool = False) -> str:
        """The profile as the model sees it. No email, phone or links."""
        tag = (lambda i: f"[{i}] ") if with_ids else (lambda i: "")
        lines = [
            f"Current role: {self.current_role}",
            f"Total experience: {self.total_years:g} years",
            f"Summary: {self.summary}",
            "Skills:",
        ]
        lines += [f"  {g.category or 'General'}: {', '.join(g.items)}" for g in self.skills]
        lines.append("Experience:")
        for e in self.experience:
            lines.append(
                f"  {tag(e.id)}{e.title} at {e.company} ({e.start} to {e.end or 'present'}) {', '.join(e.technologies)}"
            )
            lines += [f"    {tag(b.id)}{b.text}" for b in e.bullets]
        if self.projects:
            lines.append("Projects:")
        for p in self.projects:
            lines.append(f"  {tag(p.id)}{p.name}: {p.description} {', '.join(p.technologies)}")
            lines += [f"    {tag(b.id)}{b.text}" for b in p.bullets]
        lines += [f"Education: {e.degree}, {e.institution} {e.year}" for e in self.education]
        lines += [f"Certification: {c.name} {c.issuer}" for c in self.certifications]
        lines += [f"Achievement: {a}" for a in self.achievements]
        return "\n".join(lines)


class BoardPref(BaseModel):
    ats: Literal["greenhouse", "lever", "ashby", "smartrecruiters"]
    token: str = Field(pattern=r"^[A-Za-z0-9_.%-]{1,80}$")
    name: str = ""
    website: str = ""


class Preferences(BaseModel):
    titles: list[str] = Field([], max_length=8)
    locations: list[str] = Field([], max_length=12)
    country: str = ""
    work_modes: list[WorkMode] = ["remote", "hybrid", "onsite"]
    open_to_relocate: bool = False
    min_salary: float | None = Field(None, ge=0)
    salary_currency: str = "INR"
    exclude_titles: list[str] = Field([], max_length=30)
    exclude_companies: list[str] = Field([], max_length=100)
    max_age_days: int = Field(1, ge=1, le=120)  # always 1: see _last_day
    min_match: int = Field(65, ge=30, le=95)
    score_per_run: int = Field(40, ge=5, le=150)
    shortlist_per_run: int = Field(6, ge=1, le=25)
    disabled_sources: list[str] = []
    default_boards: bool = True
    boards: list[BoardPref] = Field([], max_length=60)
    schedule_enabled: bool = False
    schedule_hours: int = Field(24, ge=3, le=168)
    follow_up_days: int = Field(7, ge=2, le=60)
    # Answers to common application questions. Only what the user typed is ever used.
    notice_period: str = Field("", max_length=200)
    expected_salary: str = Field("", max_length=200)
    current_salary: str = Field("", max_length=200)
    work_authorization: str = Field("", max_length=300)

    @field_validator("titles", "locations", "exclude_titles", "exclude_companies")
    @classmethod
    def _tidy(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(x.strip()[:120] for x in v if x.strip()))

    @field_validator("max_age_days")
    @classmethod
    def _last_day(cls, v: int) -> int:
        """Every search covers the last 24 hours, whatever an older saved setting says."""
        return 1
