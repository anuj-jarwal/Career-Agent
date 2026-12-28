import io

import pdfplumber
import pytest
import samples
from docx import Document as open_docx

from app.documents.parser import DocumentError, extract_text
from app.documents.render import ats_check, letter_docx, letter_pdf, resume_docx, resume_pdf


def content(profile):
    p = profile.model_dump()
    return {
        "contact": p["contact"],
        "headline": p["current_role"],
        "summary": "Pay ₹12 lakh. Naïve & <b>safe</b>.",
        "technical": True,
        "skills": p["skills"],
        "experience": [e | {"bullets": [b["text"] for b in e["bullets"]] * 6} for e in p["experience"]],
        "projects": [],
        "education": p["education"],
        "certifications": p["certifications"],
        "achievements": [],
        "languages": ["English"],
    }


def test_docx_text_round_trip():
    text = extract_text(samples.resume_docx())
    assert "- Built REST APIs in Django" in text and "Savitribai Phule" in text


def test_both_formats_carry_the_same_content(profile):
    c = content(profile)
    pdf = resume_pdf(c)
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        from_pdf = "\n".join(p.extract_text() for p in doc.pages)
    from_docx = "\n".join(p.text for p in open_docx(io.BytesIO(resume_docx(c))).paragraphs)
    for needle in (
        "Asha Example",
        "asha.example@example.com",
        "Technical Skills",
        "Northwind Parcel",
        "<b>safe</b>",
        "₹12",
        "40 branch offices",
    ):
        assert needle in from_pdf.replace("\n", " ") and needle in from_docx
    check = ats_check(pdf, c)
    assert check["text_readable"] and check["contact_readable"] and check["images"] == 0


def test_word_reads_bullets_and_headings_as_such(profile):
    doc = open_docx(io.BytesIO(resume_docx(content(profile))))
    styles = {p.style.name for p in doc.paragraphs}
    assert {"Title", "Heading 1", "List Bullet"} <= styles


def test_letters_render(profile):
    letter = {
        "contact": profile.contact.model_dump(),
        "company": "Acme",
        "job_title": "Engineer",
        "date": "1 January 2027",
        "greeting": "Dear team,",
        "paragraphs": ["Hello.", "Bye."],
    }
    assert letter_pdf(letter).startswith(b"%PDF") and letter_docx(letter).startswith(b"PK")


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (b"hello", "PDF or DOCX"),
        (b"\xd0\xcf\x11\xe0rest", "old .doc"),
        (b"PK\x03\x04broken", "could not be read"),
        (b"%PDF-1.4 broken", "could not be read"),
    ],
)
def test_bad_files_are_explained(data, words):
    with pytest.raises(DocumentError, match=words):
        extract_text(data)
