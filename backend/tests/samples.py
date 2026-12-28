"""A fictional candidate used by the tests. No real person."""

from __future__ import annotations

import io

from docx import Document

RESUME_TEXT = """Asha Example
Backend Developer
Pune, India | +91 98765 01234 | asha.example@example.com | linkedin.com/in/asha-example-demo | github.com/asha-example-demo

SUMMARY
Backend developer with 4 years of experience building web services in Python and Django for logistics and retail clients.

TECHNICAL SKILLS
Languages: Python, SQL, JavaScript
Frameworks: Django, Django REST Framework, Flask
Databases: PostgreSQL, Redis
Tools: Docker, Git, GitHub Actions, Linux, Celery

WORK EXPERIENCE
Backend Developer, Northwind Parcel Pvt Ltd, Pune | Mar 2023 - Present
- Built REST APIs in Django for parcel booking and tracking used by 40 branch offices.
- Moved nightly report jobs to Celery with Redis, which cut the run time from 3 hours to 25 minutes.
- Wrote unit tests with PyTest and set up GitHub Actions to run them on every pull request.
- Helped the support team trace failed payments by adding structured logs.

Software Engineer, Bluepeak Retail Systems, Pune | Jan 2021 - Feb 2023
- Developed Flask services for stock counts and price updates across 120 stores.
- Tuned slow PostgreSQL queries on the orders table by adding indexes.
- Packaged services with Docker for the staging servers.

PROJECTS
Shelf Scout: A small Flask app that reads barcode scans and shows low stock by aisle. Tools: Flask, SQLite, JavaScript
- Wrote the barcode parser and the stock alert page.

EDUCATION
B.E. Computer Engineering, Savitribai Phule Pune University, 2020

CERTIFICATIONS
AWS Certified Cloud Practitioner, Amazon Web Services, 2022

LANGUAGES
English, Hindi, Marathi
"""


def resume_docx() -> bytes:
    doc = Document()
    for line in RESUME_TEXT.splitlines():
        if line.startswith("- "):
            doc.add_paragraph(line[2:], style="List Bullet")
        else:
            doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
