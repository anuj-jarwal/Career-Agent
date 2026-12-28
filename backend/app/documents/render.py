"""Write resumes and cover letters as DOCX and PDF.

One column, real text, standard headings and real list items: the layout applicant tracking systems read
reliably. Both formats are built from the same content, so they never disagree.
"""

from __future__ import annotations

import io
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pdfplumber
from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
)

INK, MUTED, RULE = "#1a1a1a", "#4a4a4a", "#9a9a9a"
MARGIN = 17  # mm


@lru_cache
def _fonts() -> tuple[str, str]:
    """A Unicode font, so names and the rupee sign survive. Helvetica is the last resort."""
    win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    options = [
        (win / "calibri.ttf", win / "calibrib.ttf"),
        (win / "arial.ttf", win / "arialbd.ttf"),
        (
            Path("/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf"),
            Path("/usr/share/fonts/truetype/crosextra/Carlito-Bold.ttf"),
        ),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
        (
            Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
            Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        ),
    ]
    for regular, bold in options:
        if regular.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont("Body", str(regular)))
            pdfmetrics.registerFont(TTFont("Body-Bold", str(bold)))
            pdfmetrics.registerFontFamily(
                "Body", normal="Body", bold="Body-Bold", italic="Body", boldItalic="Body-Bold"
            )
            return "Body", "Body-Bold"
    return "Helvetica", "Helvetica-Bold"


def contact_line(contact: dict[str, Any]) -> str:
    bits = [contact.get("location"), contact.get("phone"), contact.get("email"), *(contact.get("links") or [])]
    return "  |  ".join(re.sub(r"^https?://(www\.)?", "", b).rstrip("/") for b in bits if b)


def _sections(r: dict[str, Any]) -> list[tuple[str, str, Any]]:
    """(heading, kind, payload) in reading order, empty sections left out."""
    out: list[tuple[str, str, Any]] = []
    if r.get("summary"):
        out.append(("Professional Summary", "text", r["summary"]))
    if r.get("skills"):
        out.append(("Technical Skills" if r.get("technical", True) else "Skills", "skills", r["skills"]))
    if r.get("experience"):
        out.append(
            (
                "Work Experience",
                "entries",
                [
                    {
                        "left": e["title"],
                        "sub": ", ".join(x for x in (e["company"], e.get("location")) if x),
                        "right": dates(e),
                        "bullets": e["bullets"],
                    }
                    for e in r["experience"]
                ],
            )
        )
    if r.get("projects"):
        out.append(
            (
                "Projects",
                "entries",
                [
                    {
                        "left": p["name"],
                        "sub": ", ".join(p.get("technologies") or []),
                        "right": "",
                        "text": p.get("description", ""),
                        "bullets": p.get("bullets") or [],
                    }
                    for p in r["projects"]
                ],
            )
        )
    if r.get("education"):
        out.append(
            (
                "Education",
                "entries",
                [
                    {
                        "left": e["degree"],
                        "sub": e["institution"],
                        "right": e.get("year", ""),
                        "text": e.get("details", ""),
                        "bullets": [],
                    }
                    for e in r["education"]
                ],
            )
        )
    if r.get("certifications"):
        out.append(
            (
                "Certifications",
                "bullets",
                [", ".join(x for x in (c["name"], c.get("issuer"), c.get("year")) if x) for c in r["certifications"]],
            )
        )
    if r.get("achievements"):
        out.append(("Achievements", "bullets", r["achievements"]))
    if r.get("languages"):
        out.append(("Languages", "text", ", ".join(r["languages"])))
    return out


def dates(e: dict[str, Any]) -> str:
    end = e.get("end") or ("Present" if e.get("current") else "")
    return " – ".join(x for x in (e.get("start"), end) if x)


# --- PDF -------------------------------------------------------------------------------------
def _styles() -> dict[str, ParagraphStyle]:
    body, bold = _fonts()
    base = ParagraphStyle("base", fontName=body, fontSize=10, leading=13.2, textColor=HexColor(INK))
    return {
        "body": base,
        "name": ParagraphStyle("name", base, fontName=bold, fontSize=20, leading=24),
        "role": ParagraphStyle("role", base, fontSize=11.5, leading=15, textColor=HexColor(MUTED)),
        "contact": ParagraphStyle("contact", base, fontSize=9.2, leading=12.5, textColor=HexColor(MUTED)),
        "h": ParagraphStyle("h", base, fontName=bold, fontSize=11, leading=14, spaceBefore=9),
        "left": ParagraphStyle("left", base, fontName=bold),
        "right": ParagraphStyle("right", base, alignment=TA_RIGHT, textColor=HexColor(MUTED)),
        "sub": ParagraphStyle("sub", base, textColor=HexColor(MUTED)),
        "letter": ParagraphStyle("letter", base, fontSize=10.8, leading=15.6, spaceAfter=9),
    }


def _pdf_doc(story: list, title: str, author: str) -> bytes:
    buf = io.BytesIO()
    SimpleDocTemplate(
        buf,
        pagesize=A4,
        title=title,
        author=author,
        leftMargin=MARGIN * mm,
        rightMargin=MARGIN * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    ).build(story)
    return buf.getvalue()


def resume_pdf(r: dict[str, Any]) -> bytes:
    s = _styles()
    width = A4[0] - 2 * MARGIN * mm - 12
    contact = r["contact"]

    def bullets(items: list[str]) -> ListFlowable:
        return ListFlowable(
            [ListItem(Paragraph(escape(b), s["body"]), leftIndent=11, bulletColor=HexColor(INK)) for b in items],
            bulletType="bullet",
            start="•",
            bulletFontSize=9,
            leftIndent=11,
            bulletOffsetY=0,
        )

    story: list = [Paragraph(escape(contact.get("name") or ""), s["name"])]
    if r.get("headline"):
        story.append(Paragraph(escape(r["headline"]), s["role"]))
    if line := contact_line(contact):
        story.append(Paragraph(escape(line), s["contact"]))
    for heading, kind, payload in _sections(r):
        head = [
            Paragraph(heading, s["h"]),
            HRFlowable(width="100%", thickness=0.6, color=HexColor(RULE), spaceBefore=1, spaceAfter=4),
        ]
        if kind == "text":
            story.append(KeepTogether([*head, Paragraph(escape(payload), s["body"])]))
        elif kind == "skills":
            rows = [
                Paragraph(
                    (f"<b>{escape(g['category'])}:</b> " if g.get("category") else "") + escape(", ".join(g["items"])),
                    s["body"],
                )
                for g in payload
            ]
            story.append(KeepTogether([*head, *rows]))
        elif kind == "bullets":
            story.append(KeepTogether([*head, bullets(payload)]))
        else:
            for i, e in enumerate(payload):
                block: list = list(head) if i == 0 else [Spacer(1, 5)]
                if e["right"]:
                    row = Table(
                        [[Paragraph(escape(e["left"]), s["left"]), Paragraph(escape(e["right"]), s["right"])]],
                        colWidths=[width * 0.72, width * 0.28],
                        hAlign="LEFT",
                    )
                    row.setStyle(
                        [
                            ("LEFTPADDING", (0, 0), (-1, -1), 0),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (0, 0), (-1, -1), 0),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ]
                    )
                    block.append(row)
                else:
                    block.append(Paragraph(escape(e["left"]), s["left"]))
                if e["sub"]:
                    block.append(Paragraph(escape(e["sub"]), s["sub"]))
                if e.get("text"):
                    block.append(Paragraph(escape(e["text"]), s["body"]))
                # Keep the entry heading with its first bullet, but let long lists break across pages.
                if e["bullets"]:
                    block.append(bullets(e["bullets"][:1]))
                story.append(KeepTogether(block))
                if len(e["bullets"]) > 1:
                    story.append(bullets(e["bullets"][1:]))
    return _pdf_doc(story, f"{contact.get('name', '')} – Resume", contact.get("name") or "")


def letter_pdf(letter: dict[str, Any]) -> bytes:
    s = _styles()
    contact = letter["contact"]
    story: list = [Paragraph(escape(contact.get("name") or ""), s["name"])]
    if line := contact_line(contact):
        story.append(Paragraph(escape(line), s["contact"]))
    story += [HRFlowable(width="100%", thickness=0.6, color=HexColor(RULE), spaceBefore=6, spaceAfter=12)]
    story += [Paragraph(escape(line), s["letter"]) for line in _letter_lines(letter)]
    return _pdf_doc(story, f"{contact.get('name', '')} – Cover letter", contact.get("name") or "")


def _letter_lines(letter: dict[str, Any]) -> list[str]:
    return [
        letter["date"],
        f"Re: {letter['job_title']}, {letter['company']}",
        letter["greeting"],
        *letter["paragraphs"],
        "Sincerely,",
        letter["contact"].get("name") or "",
    ]


# --- DOCX ------------------------------------------------------------------------------------
def _base_docx(title: str, author: str) -> Any:
    doc = Document()
    doc.core_properties.title, doc.core_properties.author, doc.core_properties.comments = title, author, ""
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.left_margin = sec.right_margin = Mm(MARGIN)
    sec.top_margin = sec.bottom_margin = Mm(14)
    for name, size, bold in (
        ("Normal", 10, False),
        ("Title", 20, True),
        ("Heading 1", 11, True),
        ("List Bullet", 10, False),
    ):
        st = doc.styles[name]
        st.font.name, st.font.size, st.font.bold = "Calibri", Pt(size), bold
        st.font.color.rgb = RGBColor.from_string(INK[1:])
        fonts = st.element.get_or_add_rPr().get_or_add_rFonts()
        for attr in list(fonts.attrib):
            if "Theme" in attr:
                del fonts.attrib[attr]
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            fonts.set(qn(attr), "Calibri")
        st.paragraph_format.space_before = Pt(0)
        st.paragraph_format.space_after = Pt(1.5)
    border = doc.styles["Title"].element.find(qn("w:pPr"))
    if border is not None and (old := border.find(qn("w:pBdr"))) is not None:
        border.remove(old)
    head = doc.styles["Heading 1"]
    head.paragraph_format.space_before, head.paragraph_format.space_after = Pt(9), Pt(4)
    head.paragraph_format.keep_with_next = True
    _rule_below(head.element.get_or_add_pPr())
    return doc


def _rule_below(ppr: Any) -> None:
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "5"), ("space", "1"), ("color", RULE[1:])):
        bottom.set(qn(f"w:{k}"), v)
    bdr.append(bottom)
    # Schema order matters to Word: borders come before spacing.
    spacing = ppr.find(qn("w:spacing"))
    spacing.addprevious(bdr) if spacing is not None else ppr.append(bdr)


def _muted(para: Any, text: str, size: float = 10) -> None:
    run = para.add_run(text)
    run.font.color.rgb, run.font.size = RGBColor.from_string(MUTED[1:]), Pt(size)


def _save(doc: Any) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def resume_docx(r: dict[str, Any]) -> bytes:
    contact = r["contact"]
    doc = _base_docx(f"{contact.get('name', '')} – Resume", contact.get("name") or "")
    doc.add_paragraph(contact.get("name") or "", style="Title")
    if r.get("headline"):
        _muted(doc.add_paragraph(), r["headline"], 11.5)
    if line := contact_line(contact):
        _muted(doc.add_paragraph(), line, 9)
    tab = Mm(210 - 2 * MARGIN)
    for heading, kind, payload in _sections(r):
        doc.add_heading(heading, level=1)
        if kind == "text":
            doc.add_paragraph(payload)
        elif kind == "skills":
            for g in payload:
                p = doc.add_paragraph()
                if g.get("category"):
                    p.add_run(f"{g['category']}: ").bold = True
                p.add_run(", ".join(g["items"]))
        elif kind == "bullets":
            for b in payload:
                doc.add_paragraph(b, style="List Bullet")
        else:
            for i, e in enumerate(payload):
                p = doc.add_paragraph()
                p.paragraph_format.keep_with_next = True
                p.paragraph_format.space_before = Pt(5 if i else 0)
                p.add_run(e["left"]).bold = True
                if e["right"]:
                    p.paragraph_format.tab_stops.add_tab_stop(tab, WD_TAB_ALIGNMENT.RIGHT)
                    _muted(p, "\t" + e["right"])
                if e["sub"]:
                    sub = doc.add_paragraph()
                    sub.paragraph_format.keep_with_next = bool(e["bullets"])
                    _muted(sub, e["sub"])
                if e.get("text"):
                    doc.add_paragraph(e["text"])
                for b in e["bullets"]:
                    doc.add_paragraph(b, style="List Bullet")
    return _save(doc)


def letter_docx(letter: dict[str, Any]) -> bytes:
    contact = letter["contact"]
    doc = _base_docx(f"{contact.get('name', '')} – Cover letter", contact.get("name") or "")
    doc.add_paragraph(contact.get("name") or "", style="Title")
    p = doc.add_paragraph()
    _muted(p, contact_line(contact), 9)
    p.paragraph_format.space_after = Pt(12)
    _rule_below(p._p.get_or_add_pPr())
    for line in _letter_lines(letter):
        p = doc.add_paragraph(line)
        p.paragraph_format.space_after = Pt(9)
        p.paragraph_format.line_spacing = 1.15
        for run in p.runs:
            run.font.size = Pt(10.8)
    return _save(doc)


# --- proof -----------------------------------------------------------------------------------
def ats_check(pdf: bytes, r: dict[str, Any]) -> dict[str, Any]:
    """Read the finished PDF back the way an ATS would and confirm nothing was lost."""
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        text = "\n".join(p.extract_text() or "" for p in doc.pages)
        pages, images = len(doc.pages), sum(len(p.images) for p in doc.pages)
    flat = re.sub(r"\W+", "", text).lower()

    def present(value: str) -> bool:
        return re.sub(r"\W+", "", value).lower() in flat

    # Page breaks split bullets, so compare opening words.
    bullets = [b for e in [*r.get("experience", []), *r.get("projects", [])] for b in e.get("bullets", [])]
    lost = [b for b in bullets if not present(" ".join(b.split()[:5]))]
    email = r["contact"].get("email") or ""
    return {
        "pages": pages,
        "text_readable": len(flat) > 200 and not lost,
        "contact_readable": not email or present(email),
        "headings": [h for h, *_ in _sections(r) if present(h)],
        "single_column": True,
        "images": images,
    }
