"""Dashboard, workflow runs, integrations and activity history."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from pymongo.errors import PyMongoError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..integrations import oauth
from ..integrations.gmail import Gmail, GmailError
from ..llm.client import LLMError
from ..models import (
    Application,
    AuditLog,
    AutomationRun,
    Document,
    Job,
    LinkedInProfile,
    LLMCall,
    Run,
    RunEvent,
    SearchRecord,
    User,
    utcnow,
)
from ..mongo.connection import MongoProblem
from ..mongo.mirror import mirror
from ..security import CREDENTIALS, audit, credential, current_user, delete_secret, get_secret, put_secret
from ..services import current_profile, current_resume, load_prefs, recent
from ..workflow.engine import TITLES, active_run, create_run, worker
from .deps import http_client, owned, user_llm

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/dashboard")
def dashboard(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    prefs = load_prefs(db, user.id)
    by_status = dict(
        db.execute(select(Job.status, func.count(Job.id)).where(Job.user_id == user.id).group_by(Job.status)).all()
    )
    docs = dict(
        db.execute(
            select(Document.kind, func.count(func.distinct(Document.job_id)))
            .where(Document.user_id == user.id)
            .group_by(Document.kind)
        ).all()
    )

    def count(*conditions) -> int:
        return db.scalar(select(func.count(Job.id)).where(Job.user_id == user.id, *conditions)) or 0

    submitted = select(Application.job_id).where(Application.user_id == user.id, Application.state == "submitted")
    return {
        "stats": {
            "discovered": count(recent()),  # the last 24 hours, like the lists
            "matching": count(recent(), Job.match_score >= prefs.min_match),
            "shortlisted": sum(by_status.get(s, 0) for s in ("shortlisted", "pending", "applied", "interview")),
            "resumes": docs.get("resume", 0),
            "cover_letters": docs.get("cover_letter", 0),
            "pending": by_status.get("pending", 0),
            "submitted": count(Job.status.in_(("applied", "interview")) | Job.id.in_(submitted)),
            "interviews": by_status.get("interview", 0),
            "rejected": by_status.get("rejected", 0),
        },
        "waiting_steps": db.scalar(
            select(func.count(AutomationRun.id)).where(
                AutomationRun.user_id == user.id, AutomationRun.state == "waiting"
            )
        ),
        "min_match": prefs.min_match,
        "needs_description": count(Job.needs_description.is_(True), Job.status.in_(("new", "saved", "shortlisted"))),
        "ready": {
            "nvidia": bool(credential(db, user.id, "nvidia_api_key")),
            "resume": bool(current_resume(db, user.id)),
            "profile": bool(current_profile(db, user.id)),
            "preferences": bool(prefs.titles and (prefs.locations or prefs.country)),
            "gmail": bool(get_secret(db, user.id, "google_token")),
        },
        "schedule": {"enabled": prefs.schedule_enabled, "hours": prefs.schedule_hours},
    }


# --- runs ------------------------------------------------------------------------------------
def run_view(run: Run, events: list[RunEvent] | None = None) -> dict[str, Any]:
    return {
        "id": run.id,
        "kind": run.context.get("kind", "full"),
        "trigger": run.trigger,
        "posted": run.context.get("posted", ""),
        "status": run.status,
        "error": run.error,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "steps": [
            {
                "key": s.key,
                "title": TITLES[s.key][0],
                "agent": TITLES[s.key][1],
                "status": s.status,
                "done": s.done,
                "total": s.total,
                "summary": s.summary,
            }
            for s in run.steps
        ],
        "events": [{"at": e.at, "level": e.level, "agent": e.agent, "message": e.message} for e in events or []],
    }


class RunBody(BaseModel):
    kind: Literal["full", "track"] = "full"


@router.post("/runs")
def start_run(body: RunBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    if not current_resume(db, user.id):
        raise HTTPException(422, "Upload your resume first.")
    if active_run(db, user.id):
        raise HTTPException(409, "The agent is already working.")
    period = {"posted": "24h"} if body.kind == "full" else {}  # every search covers the last 24 hours
    return run_view(create_run(db, user.id, body.kind, "manual", **period))


@router.get("/runs")
def list_runs(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    return [
        run_view(r) for r in db.scalars(select(Run).where(Run.user_id == user.id).order_by(Run.id.desc()).limit(40))
    ]


@router.get("/runs/latest")
def latest_run(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict | None:
    run = db.scalar(select(Run).where(Run.user_id == user.id).order_by(Run.id.desc()).limit(1))
    if not run:
        return None
    return get_run(run.id, user, db)


@router.get("/runs/{run_id}")
def get_run(run_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = owned(db, Run, run_id, user)
    events = list(db.scalars(select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.id.desc()).limit(200)))
    return run_view(run, events[::-1])


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = owned(db, Run, run_id, user)
    if run.status == "queued":
        run.status, run.finished_at, run.error = "cancelled", utcnow(), "Stopped by you."
    run.cancel_requested = True
    db.commit()
    return run_view(run)


@router.post("/runs/{run_id}/resume")
def resume_run(run_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Carry on from the step that failed or was stopped."""
    run = owned(db, Run, run_id, user)
    if run.status not in ("failed", "cancelled"):
        raise HTTPException(409, "This run does not need to be resumed.")
    if active_run(db, user.id):
        raise HTTPException(409, "The agent is already working.")
    for s in run.steps:
        if s.status == "failed":
            s.status = "waiting"
    run.status, run.cancel_requested, run.error, run.finished_at = "queued", False, "", None
    db.commit()
    worker.submit(run.id)
    return run_view(run)


# --- integrations ----------------------------------------------------------------------------
@router.get("/integrations")
def integrations(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    def state(name: str) -> dict:
        return {
            "set": bool(credential(db, user.id, name)),
            "from": "settings" if get_secret(db, user.id, name) else "environment",
        }

    cfg = get_settings()
    google, linkedin = get_secret(db, user.id, "google_account") or {}, db.get(LinkedInProfile, user.id)
    return {
        "credentials": {n: state(n) for n in CREDENTIALS},
        "models": {"strong": cfg.model_strong, "fast": cfg.model_fast},
        "google": {
            "configured": oauth.configured(db, user.id, "google"),
            "connected": bool(get_secret(db, user.id, "google_token")),
            "account": google.get("email", ""),
            "redirect_uri": oauth.redirect_uri("google"),
        },
        "linkedin": {
            "configured": oauth.configured(db, user.id, "linkedin"),
            "connected": bool(get_secret(db, user.id, "linkedin_token")),
            "account": (linkedin.member or {}).get("name", "") if linkedin else "",
            "redirect_uri": oauth.redirect_uri("linkedin"),
        },
        "mongodb": mirror.status(),
    }


@router.put("/integrations/credentials")
def set_credentials(body: dict[str, str], user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Store keys encrypted. They are never sent back to the browser."""
    for name, value in body.items():
        if name not in CREDENTIALS:
            raise HTTPException(422, "Unknown setting.")
        value = value.strip()
        if len(value) > 500 or any(c.isspace() for c in value):
            raise HTTPException(422, "That does not look like a valid key.")
        if value:
            put_secret(db, user.id, name, value)
        else:
            delete_secret(db, user.id, name)
        audit(db, user.id, "credential.saved" if value else "credential.removed", name)
    db.commit()
    return integrations(user, db)


class _Ping(BaseModel):
    ok: bool


@router.post("/integrations/nvidia/test")
def test_nvidia(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    llm = user_llm(db, user)
    try:
        llm.structured("connection-test", "Set ok to true.", "Ready?", _Ping, tier="fast", max_tokens=50)
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        llm.close()
    return {"ok": True}


@router.post("/integrations/mongodb/check")
def check_mongodb(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Send what is waiting, then compare every record on both sides."""
    if not get_settings().mongodb_uri:
        raise HTTPException(422, "MongoDB is not set up yet.")
    try:
        result = mirror.compare()
    except (PyMongoError, MongoProblem, OSError) as exc:
        raise HTTPException(502, mirror.failed(exc)) from exc
    mirror.wake.set()
    audit(db, user.id, "mongodb.checked", different=sum(c["different"] for c in result))
    db.commit()
    return {"collections": result}


Provider = Literal["google", "linkedin"]


@router.post("/integrations/{provider}/connect")
def connect(provider: Provider, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        url = oauth.start(db, user.id, provider)
    except oauth.OAuthError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return {"url": url}


@router.get("/integrations/{provider}/callback")
def callback(
    provider: Provider,
    code: str = "",
    state: str = "",
    error: str = "",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    problem = ""
    if error or not code:
        problem = "cancelled"
    else:
        try:
            with http_client() as http:
                token = oauth.finish(db, user.id, provider, code, state, http)["access"]
                if provider == "google":
                    put_secret(db, user.id, "google_account", {"email": Gmail(http, token).address()})
                else:
                    row = db.get(LinkedInProfile, user.id) or LinkedInProfile(user_id=user.id)
                    row.member = oauth.linkedin_member(http, token)
                    db.add(row)
            audit(db, user.id, f"{provider}.connected")
        except (oauth.OAuthError, GmailError) as exc:
            problem = "failed"
            audit(db, user.id, f"{provider}.connect_failed", reason=str(exc))
    db.commit()
    # Fixed destinations only; provider text is shown from the audit log, not from the address bar.
    return RedirectResponse(f"/settings?{provider}={problem or 'connected'}", status_code=303)


@router.post("/integrations/{provider}/disconnect")
def disconnect(provider: Provider, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    with http_client() as http:
        oauth.disconnect(db, user.id, provider, http)
    if provider == "linkedin" and (row := db.get(LinkedInProfile, user.id)):
        row.member = {}
    audit(db, user.id, f"{provider}.disconnected")
    db.commit()
    return integrations(user, db)


# --- activity --------------------------------------------------------------------------------
@router.get("/activity")
def activity(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    searches = db.scalars(
        select(SearchRecord).where(SearchRecord.user_id == user.id).order_by(SearchRecord.id.desc()).limit(200)
    )
    logs = db.scalars(select(AuditLog).where(AuditLog.user_id == user.id).order_by(AuditLog.id.desc()).limit(200))
    usage = db.execute(
        select(
            LLMCall.agent,
            func.count(LLMCall.id),
            func.sum(LLMCall.prompt_tokens + LLMCall.completion_tokens),
            func.avg(LLMCall.latency_ms),
            func.sum(LLMCall.ok),
        ).group_by(LLMCall.agent)
    ).all()
    return {
        "searches": [
            {k: getattr(s, k) for k in ("id", "at", "source", "query", "found", "relevant", "new", "error", "run_id")}
            for s in searches
        ],
        "audit": [
            {"id": a.id, "at": a.at, "actor": a.actor, "action": a.action, "entity": a.entity, "detail": a.detail}
            for a in logs
        ],
        "usage": [
            {"agent": a, "calls": n, "tokens": t or 0, "avg_ms": round(ms or 0), "failed": n - int(ok or 0)}
            for a, n, t, ms, ok in usage
        ],
    }
