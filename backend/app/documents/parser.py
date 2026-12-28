"""Read text out of uploaded PDF and DOCX files."""

from __future__ import annotations

import io
import zipfile

import pdfplumber
from docx import Document as open_docx
from docx.oxml.ns import qn

from ..text import squeeze

MAX_PAGES = 25
MAX_UNZIPPED = 60_000_000


class DocumentError(ValueError):
    """The file cannot be used. The message is written for the user."""


def extract_text(data: bytes, filename: str = "") -> str:
    """Decide by content, not by extension."""
    if data[:1024].lstrip().startswith(b"%PDF-"):
        text = _pdf(data)
    elif data.startswith(b"PK\x03\x04"):
        text = _docx(data)
    elif data.startswith(b"\xd0\xcf\x11\xe0"):
        raise DocumentError("This is an old .doc file. Open it in Word and save it as .docx or PDF.")
    else:
        raise DocumentError("Upload a PDF or DOCX file.")
    if len(text) < 80:
        raise DocumentError(
            "No readable text was found. The file may be a scan or an image. Export your resume as a text PDF or DOCX."
        )
    return text


def _pdf(data: bytes) -> str:
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise DocumentError(f"The PDF has more than {MAX_PAGES} pages.")
            return squeeze("\n\n".join(_page_text(p) for p in pdf.pages))
    except DocumentError:
        raise
    except Exception as exc:
        if "password" in f"{type(exc).__name__} {exc} {exc.__cause__!r}".lower():
            raise DocumentError("The PDF is password-protected. Remove the password and upload it again.") from exc
        raise DocumentError("The PDF could not be read. It may be damaged.") from exc


def _page_text(page) -> str:
    """Two-column resumes are read one column at a time instead of straight across."""
    words = page.extract_words(x_tolerance=1.5)
    split = _gutter(words, page.width)
    if split is None:
        return page.extract_text(x_tolerance=1.5) or ""
    left = page.crop((0, 0, split, page.height)).extract_text(x_tolerance=1.5) or ""
    right = page.crop((split, 0, page.width, page.height)).extract_text(x_tolerance=1.5) or ""
    return f"{left}\n\n{right}"


def _gutter(words: list[dict], width: float) -> float | None:
    if len(words) < 80:
        return None
    best = None
    for step in range(25, 76):
        x = width * step / 100
        if any(w["x0"] - 4 < x < w["x1"] + 4 for w in words):
            continue
        left = sum(w["x1"] <= x for w in words) / len(words)
        # Right-aligned dates also leave a gap, but hold few words.
        if 0.22 <= left <= 0.78 and (best is None or abs(left - 0.5) < abs(best[0] - 0.5)):
            best = (left, x)
    return best[1] if best else None


def _docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise DocumentError("Upload a PDF or DOCX file.")
            if sum(i.file_size for i in zf.infolist()) > MAX_UNZIPPED:
                raise DocumentError("The DOCX file is too large once unpacked.")
        doc = open_docx(io.BytesIO(data))
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("The DOCX file could not be read. It may be damaged.") from exc
    lines: list[str] = []
    for section in doc.sections[:1]:
        lines += [p.text for p in section.header.paragraphs]
    # Bullets usually come from the paragraph's style, not from the paragraph itself.
    list_styles = {
        st.style_id
        for st in doc.styles
        if st.element.find(f".//{qn('w:numPr')}") is not None and not (st.name or "").lower().startswith("heading")
    }
    fallback = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
    for para in doc.element.body.iter(qn("w:p")):  # document order, tables and text boxes included
        if any(a.tag == fallback for a in para.iterancestors()):
            continue
        parts = []
        for node in para.iter(qn("w:t"), qn("w:tab"), qn("w:br")):
            owner = next(a for a in node.iterancestors() if a.tag == qn("w:p"))
            if owner is para:
                parts.append(node.text or "" if node.tag == qn("w:t") else ("\t" if node.tag == qn("w:tab") else "\n"))
        text = "".join(parts)
        ppr = para.find(qn("w:pPr"))
        style = ppr.find(qn("w:pStyle")) if ppr is not None else None
        listed = ppr is not None and (
            ppr.find(qn("w:numPr")) is not None or (style is not None and style.get(qn("w:val")) in list_styles)
        )
        lines.append(f"- {text}" if listed and text.strip() else text)
    return squeeze("\n".join(lines))
