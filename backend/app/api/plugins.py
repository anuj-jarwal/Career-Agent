"""Plugins, the actions they add, and the workflows built from those actions."""

from __future__ import annotations

from functools import partial
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from .. import automation
from ..db import get_db
from ..events import EVENTS
from ..llm.client import LLM
from ..models import Automation, AutomationRun, Job, User, utcnow
from ..plugins import store
from ..plugins.manifest import MAX_BYTES, Plugin, PluginProblem
from ..security import audit, credential, current_user
from .deps import owned

router = APIRouter(prefix="/api", tags=["plugins"])


class _Problem(HTTPException):
    def __init__(self, exc: Exception):
        super().__init__(422, str(exc))


# --- plugins ---------------------------------------------------------------------------------
def _access(plugin: Plugin) -> list[str]:
    """The access list in plain words. This is what the user agrees to."""
    a, labels = plugin.manifest.access, {s.key: s.label for s in plugin.manifest.settings}
    fixed = [h for h in a.hosts if not h.startswith("setting:")]
    out = [f"Connects to {', '.join(fixed)}"] if fixed else []
    out += [f"Connects to the address you enter under “{labels[h[8:]]}”" for h in a.hosts if h.startswith("setting:")]
    if plugin.manifest.actions:
        out.append("Reads the job you run it on, with its match and its published contacts")
    if plugin.manifest.sources:
        out.append("Reads the job titles, skills and places you search for, and adds jobs to your list")
    if a.profile:
        out.append("Reads your resume contents, without your email, phone and links")
    if a.application:
        out.append("Reads the email and cover letter drafted for the job")
    if a.ai:
        out.append("Uses your NVIDIA model, up to 10 requests each time it runs")
    return out


def plugin_view(db: Session, user_id: int, plugin: Plugin) -> dict[str, Any]:
    m = plugin.manifest
    values = store.settings_of(db, user_id, plugin)
    row = store.state_of(db, user_id, plugin.id)
    last = (
        row.connection
        if row and row.connection and row.connection.get("digest", plugin.digest) == plugin.digest
        else None
    )
    return {
        "id": m.id,
        "name": m.name,
        "version": m.version,
        "description": m.description,
        "author": m.author,
        "homepage": m.homepage,
        "included": plugin.included,
        "digest": plugin.digest,
        "folder": str(plugin.folder),
        "status": store.status(db, user_id, plugin),
        "needs_connection": store.needs_connection(plugin),
        "connection": {k: last[k] for k in ("ok", "message", "at")} if last else None,
        "connection_note": m.connection.note if m.connection else "",
        "missing": store.missing(plugin, values),
        "access": _access(plugin),
        "settings": [
            f.model_dump() | {"set": f.key in values, "value": None if f.secret else values.get(f.key)}
            for f in m.settings
        ],
        "sources": [s.label for s in m.sources],
        "actions": [
            {"label": a.label, "description": a.description, "asks_first": a.reaches_people} for a in m.actions
        ],
        "workflows": [w.model_dump() for w in m.workflows],
    }


@router.get("/plugins")
def list_plugins(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    found, broken = store.scan()
    return {
        "plugins": [plugin_view(db, user.id, p) for p in found.values()],
        "broken": broken,
        "folder": str(store.own_folder()),
        "guide": str(store.INCLUDED / "README.md"),
        "events": [{"key": k, "label": label, "about_job": about} for k, (label, about) in EVENTS.items()],
        "actions": automation.actions(db, user.id),
    }


@router.post("/plugins/upload")
async def upload(file: UploadFile, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "The file is larger than 20 MB.")
    try:
        plugin = store.install(data)
    except PluginProblem as exc:
        raise _Problem(exc) from exc
    audit(db, user.id, "plugin.installed", plugin.id, version=plugin.manifest.version, sha256=plugin.digest)
    db.commit()
    return plugin_view(db, user.id, plugin)


class CreateBody(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    kind: Literal["action", "source"] = "action"


@router.post("/plugins/create")
def create(body: CreateBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Write a small working plugin into the plugins folder for the user to build on."""
    try:
        plugin = store.create(body.name, body.kind)
    except PluginProblem as exc:
        raise _Problem(exc) from exc
    audit(db, user.id, "plugin.created", plugin.id)
    db.commit()
    return plugin_view(db, user.id, plugin)


def _plugin(plugin_id: str) -> Plugin:
    try:
        return store.get(plugin_id)
    except PluginProblem as exc:
        raise HTTPException(404, str(exc)) from exc


def _ai(db: Session, user_id: int):
    key = credential(db, user_id, "nvidia_api_key")
    return partial(LLM, key) if key else None


class SettingsBody(BaseModel):
    values: dict[str, Any] = Field(max_length=20)


@router.put("/plugins/{plugin_id}/settings")
def save_settings(
    plugin_id: str, body: SettingsBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    """A plugin that is on connects again with the new settings, and stays inactive until that works."""
    plugin = _plugin(plugin_id)
    try:
        store.save_settings(db, user.id, plugin, body.values)
    except PluginProblem as exc:
        raise _Problem(exc) from exc
    if store.status(db, user.id, plugin) == "connect":
        store.connect(db, user.id, plugin, _ai(db, user.id))
    db.commit()
    return plugin_view(db, user.id, plugin)


class EnableBody(BaseModel):
    digest: str = Field(min_length=64, max_length=64)
    settings: dict[str, Any] = Field({}, max_length=20)


@router.post("/plugins/{plugin_id}/enable")
def enable(plugin_id: str, body: EnableBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Save the settings, then turn the plugin on if it connects. The answer says whether it did, and why not.

    The digest proves that the user agreed to the version whose access list was on their screen.
    """
    plugin = _plugin(plugin_id)
    if body.digest != plugin.digest:
        raise HTTPException(409, "The plugin's files changed while you were looking. Check its access again.")
    try:
        if body.settings:
            store.save_settings(db, user.id, plugin, body.settings)
        store.turn_on(db, user.id, plugin, body.digest, _ai(db, user.id))
    except PluginProblem as exc:
        raise _Problem(exc) from exc
    db.commit()
    return plugin_view(db, user.id, plugin)


@router.post("/plugins/{plugin_id}/connect")
def reconnect(plugin_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Check the connection of a plugin that is on. If it fails, the plugin stops running until it works again."""
    plugin = _plugin(plugin_id)
    if store.status(db, user.id, plugin) not in ("on", "connect"):
        raise HTTPException(409, "Turn the plugin on first.")
    if store.needs_connection(plugin):
        store.connect(db, user.id, plugin, _ai(db, user.id))
    db.commit()
    return plugin_view(db, user.id, plugin)


@router.post("/plugins/{plugin_id}/disable")
def disable(plugin_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    plugin = _plugin(plugin_id)
    store.turn_off(db, user.id, plugin_id)
    db.commit()
    return plugin_view(db, user.id, plugin)


@router.delete("/plugins/{plugin_id}")
def remove(plugin_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        store.remove(db, user.id, plugin_id)
    except PluginProblem as exc:
        raise _Problem(exc) from exc
    db.commit()
    return {"ok": True}


# --- workflows -------------------------------------------------------------------------------
Trigger = Literal[("manual", *EVENTS)]  # type: ignore[valid-type]


class StepBody(BaseModel):
    action: str = Field(max_length=90)
    inputs: dict[str, Any] = Field({}, max_length=12)
    ask_first: bool = False


class WorkflowBody(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    trigger: Trigger
    min_match: int | None = Field(None, ge=0, le=100)
    title_words: list[str] = Field([], max_length=10)
    steps: list[StepBody] = Field(min_length=1, max_length=10)
    enabled: bool = True


def workflow_view(row: Automation) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "trigger": row.trigger,
        "min_match": row.conditions.get("min_match"),
        "title_words": row.conditions.get("title_words", []),
        "steps": row.steps,
        "enabled": row.enabled,
    }


def _fill(row: Automation, body: WorkflowBody) -> None:
    try:
        row.steps = automation.clean_steps([s.model_dump() for s in body.steps], body.trigger)
    except PluginProblem as exc:
        raise _Problem(exc) from exc
    about_job = EVENTS.get(body.trigger, ("", False))[1]
    words = [w.strip()[:60] for w in body.title_words if w.strip()]
    row.name, row.trigger, row.enabled = body.name.strip(), body.trigger, body.enabled
    row.conditions = {"min_match": body.min_match, "title_words": words} if about_job else {}


@router.get("/workflows")
def list_workflows(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(Automation).where(Automation.user_id == user.id).order_by(Automation.id))
    return [workflow_view(r) for r in rows]


@router.post("/workflows")
def add_workflow(body: WorkflowBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    row = Automation(user_id=user.id)
    _fill(row, body)
    db.add(row)
    db.flush()
    audit(db, user.id, "workflow.saved", f"workflow:{row.id}", name=row.name)
    db.commit()
    return workflow_view(row)


@router.put("/workflows/{workflow_id}")
def edit_workflow(
    workflow_id: int, body: WorkflowBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    row = owned(db, Automation, workflow_id, user)
    _fill(row, body)
    audit(db, user.id, "workflow.saved", f"workflow:{row.id}", name=row.name, on=row.enabled)
    db.commit()
    return workflow_view(row)


@router.delete("/workflows/{workflow_id}")
def delete_workflow(workflow_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """What it has already done stays in the history. What it had not started is dropped."""
    row = owned(db, Automation, workflow_id, user)
    db.execute(
        update(AutomationRun)
        .where(AutomationRun.automation_id == row.id, AutomationRun.state.in_(("queued", "waiting")))
        .values(state="declined", error="The workflow was deleted.", finished_at=utcnow())
    )
    audit(db, user.id, "workflow.deleted", f"workflow:{row.id}", name=row.name)
    db.delete(row)
    db.commit()
    return {"ok": True}


def run_view(run: AutomationRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "workflow_id": run.automation_id,
        "name": run.name,
        "trigger": run.trigger,
        "state": run.state,
        "error": run.error,
        "steps": run.steps,
        "job": {"id": run.job.id, "title": run.job.title, "company": run.job.company} if run.job else None,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
    }


def _start(db: Session, user: User, name: str, steps: list[dict], job_id: int | None, workflow: int | None) -> dict:
    job = owned(db, Job, job_id, user) if job_id else None
    if not job and any(automation.definition_of(s["action"]).needs_job for s in steps):
        raise HTTPException(422, "Choose the job to run this on.")
    return run_view(automation.start_manual(db, user.id, name, steps, job, workflow))


class RunBody(BaseModel):
    job_id: int | None = None


@router.post("/workflows/{workflow_id}/run")
def run_workflow(
    workflow_id: int, body: RunBody, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> dict:
    row = owned(db, Automation, workflow_id, user)
    try:
        return _start(db, user, row.name, row.steps, body.job_id, row.id)
    except PluginProblem as exc:
        raise _Problem(exc) from exc


class ActionBody(RunBody):
    action: str = Field(max_length=90)
    inputs: dict[str, Any] = Field({}, max_length=12)


@router.post("/actions/run")
def run_action(body: ActionBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Run one action now. The user pressed its button, so it does not ask again."""
    try:
        steps = automation.clean_steps([{"action": body.action, "inputs": body.inputs}])
        plugin_id = body.action.partition(".")[0]
        if plugin_id != "core":
            store.usable(db, user.id, plugin_id)
        return _start(db, user, steps[0]["label"], steps, body.job_id, None)
    except PluginProblem as exc:
        raise _Problem(exc) from exc


@router.get("/workflow-runs")
def list_workflow_runs(
    job_id: int | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[dict]:
    q = select(AutomationRun).where(AutomationRun.user_id == user.id).options(selectinload(AutomationRun.job))
    if job_id is not None:
        q = q.where(AutomationRun.job_id == job_id)
    return [run_view(r) for r in db.scalars(q.order_by(AutomationRun.id.desc()).limit(60))]


class DecisionBody(BaseModel):
    choice: Literal["approve", "decline", "retry"]


@router.post("/workflow-runs/{run_id}/decision")
def decide(run_id: int, body: DecisionBody, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    run = owned(db, AutomationRun, run_id, user)
    try:
        automation.decide(db, run, body.choice)
    except PluginProblem as exc:
        raise HTTPException(409, str(exc)) from exc
    return run_view(run)
