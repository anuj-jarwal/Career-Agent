"""Resume, profile, preferences and LinkedIn."""

from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..agents.linkedin import compare_profile, read_export
from ..config import get_settings
from ..db import get_db
from ..documents.parser import DocumentError, extract_text
from ..llm.client import LLMError
from ..models import LinkedInProfile, Profile, Resume, User, utcnow
from ..net.fetch import FetchError, SafeFetcher, api_request
from ..plugins import sources as plugin_sources
from ..schemas import Preferences, ProfileData
from ..security import audit, current_user
from ..services import add_manual_job, current_profile, current_resume, load_prefs, save_prefs, set_status
from ..sources.base import RawJob
from ..sources.careers import ATS_LABEL, DEFAULT_BOARDS, detect_board
from ..sources.registry import SOURCES, portal_links
from ..workflow.engine import active_run, create_run
from .deps import http_client, user_llm

router = APIRouter(prefix="/api", tags=["workspace"])


async def _read(file: UploadFile, limit_mb: int) -> bytes:
    data = await file.read(limit_mb * 1024 * 1024 + 1)
    if len(data) > limit_mb * 1024 * 1024:
        raise HTTPException(413, f"The file is larger than {limit_mb} MB.")
    if not data:
        raise HTTPException(422, "The file is empty.")
    return data


@router.post("/resume")
async def upload_resume(file: UploadFile, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    cfg = get_settings()
    data = await _read(file, cfg.max_upload_mb)
    try:
        text = extract_text(data, file.filename or "")
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from exc
    if active_run(db, user.id):
        raise HTTPException(409, "The agent is working. Wait for it to finish, or stop it, then upload the new resume.")
    digest = hashlib.sha256(data).hexdigest()
    folder = cfg.files_dir / str(user.id) / "resumes"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{digest[:16]}{'.pdf' if data[:1024].lstrip().startswith(b'%PDF-') else '.docx'}"
    path.write_bytes(data)
    row = Resume(
        user_id=user.id,
        filename=(file.filename or "resume").replace("\\", "/").rsplit("/", 1)[-1][:300],
        sha256=digest,
        path=str(path),
        raw_text=text,
    )
    db.add(row)
    db.flush()
    audit(db, user.id, "resume.uploaded", f"resume:{row.id}", filename=row.filename)
    run = create_run(db, user.id, "profile", "manual")
    return {"resume_id": row.id, "run_id": run.id}


@router.get("/profile")
def get_profile(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row, doc = current_profile(db, user.id), current_resume(db, user.id)
    return {
        "resume": {"id": doc.id, "filename": doc.filename, "uploaded_at": doc.created_at} if doc else None,
        "analysed": bool(row and doc and row.resume_id == doc.id),
        "profile": row.data if row else None,
        "analysis": row.analysis if row else None,
        "edited": bool(row and row.edited),
    }


@router.put("/profile")
def edit_profile(body: ProfileData, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """The user's corrections become the new source of truth, saved as a new version."""
    row = current_profile(db, user.id)
    if not row:
        raise HTTPException(404, "Upload your resume first.")
    keep = {k: v for k, v in row.analysis.items() if k != "left_out"}
    db.add(Profile(user_id=user.id, resume_id=row.resume_id, data=body.model_dump(), analysis=keep, edited=True))
    audit(db, user.id, "profile.edited")
    db.commit()
    return {"ok": True}


@router.get("/preferences")
def get_preferences(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = current_profile(db, user.id)
    return {
        "preferences": load_prefs(db, user.id).model_dump(),
        "suggested_titles": (row.analysis.get("suggested_roles") or []) if row else [],
        "sources": [
            {"key": s.key, "label": s.label, "needs": list(s.needs), "note": s.note, "paid": s.paid}
            for s in [*SOURCES, *plugin_sources.for_user(db, user.id)]
        ]
        + [
            {
                "key": "careers",
                "label": "Company career pages",
                "needs": [],
                "note": f"{len(DEFAULT_BOARDS)} companies included, plus any you add",
            }
        ],
        "default_boards": [b.name for b in DEFAULT_BOARDS],
    }


@router.put("/preferences")
def put_preferences(body: Preferences, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    save_prefs(db, user.id, body)
    audit(db, user.id, "preferences.saved")
    db.commit()
    return {"preferences": body.model_dump()}


class UrlBody(BaseModel):
    url: str = Field(max_length=2000)


@router.post("/boards/detect")
def detect(body: UrlBody, user: User = Depends(current_user)) -> dict:
    """Find the job board behind a company's careers page, and check that it answers."""
    url = body.url.strip() if "://" in body.url else f"https://{body.url.strip()}"
    fetcher = SafeFetcher()
    try:
        board = detect_board(url, fetcher)
        if not board:
            raise HTTPException(
                422,
                "This page does not use Greenhouse, Lever, Ashby or SmartRecruiters, so it cannot be searched automatically. You can still import its jobs one at a time.",
            )
        check = {
            "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{board.token}",
            "lever": f"https://api.lever.co/v0/postings/{board.token}?mode=json&limit=1",
            "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{board.token}",
            "smartrecruiters": f"https://api.smartrecruiters.com/v1/companies/{board.token}/postings?limit=1",
        }[board.ats]
        with http_client() as http:
            res = api_request(http, check, attempts=2).json()
    except FetchError as exc:
        raise HTTPException(422, f"That page could not be checked. {exc}") from exc
    finally:
        fetcher.close()
    name = (res.get("name") if isinstance(res, dict) else "") or board.token.replace("-", " ").title()
    return {"ats": board.ats, "ats_label": ATS_LABEL[board.ats], "token": board.token, "name": name, "website": ""}


@router.get("/portals")
def portals(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    """Searches the user opens themselves, limited to the last 24 hours like everything else."""
    row, prefs = current_profile(db, user.id), load_prefs(db, user.id)
    titles = prefs.titles or ([row.data["current_role"]] if row and row.data.get("current_role") else [])
    return portal_links(titles, prefs.model_dump(), row.data.get("total_years") if row else None, "24h")


@router.get("/linkedin")
def linkedin(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = db.get(LinkedInProfile, user.id)
    return {
        "member": row.member if row else {},
        "review": row.review if row else {},
        "imported_at": row.imported_at if row else None,
    }


@router.post("/linkedin/import")
async def import_linkedin(file: UploadFile, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    data = await _read(file, 40)
    try:
        got = read_export(data, file.filename or "")
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from exc
    added = 0
    for j in got["jobs"][:500]:
        url = (
            j["url"] if j["url"].startswith("http") else f"https://www.linkedin.com/jobs/search/?keywords={j['title']}"
        )
        job, new = add_manual_job(
            db,
            user.id,
            RawJob(source="LinkedIn (your export)", company=j["company"], title=j["title"], url=url, partial=True),
        )
        if new:
            set_status(
                db,
                job,
                j["status"],
                "user",
                f"Imported from your LinkedIn data{', ' + j['at'][:10] if j['at'] else ''}",
            )
            added += 1
    row = db.get(LinkedInProfile, user.id) or LinkedInProfile(user_id=user.id)
    db.add(row)
    if got["text"]:
        row.text, row.imported_at = got["text"], utcnow()
    audit(db, user.id, "linkedin.imported", jobs=added)
    db.commit()
    return {"jobs_added": added, "profile_found": bool(got["text"])}


@router.post("/linkedin/review")
def review_linkedin(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row, profile = db.get(LinkedInProfile, user.id), current_profile(db, user.id)
    if not row or not row.text:
        raise HTTPException(422, "Import your LinkedIn profile first.")
    if not profile:
        raise HTTPException(422, "Upload your resume first.")
    llm = user_llm(db, user)
    try:
        row.review = compare_profile(llm, row.text, ProfileData.model_validate(profile.data), load_prefs(db, user.id))
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        llm.close()
    db.commit()
    return row.review


@router.get("/resume/file")
def original_resume(user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc = current_resume(db, user.id)
    if not doc:
        raise HTTPException(404, "No resume uploaded.")
    return FileResponse(doc.path, filename=doc.filename)
