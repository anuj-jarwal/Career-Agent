"""Workflows the user builds from actions: some are the app's own, the rest come from plugins.

The rules that hold for the app hold here. No built-in action sends an email or submits an application, an action that
can reach a person waits for the user every time, and one event never runs the same workflow twice.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .agents.research import contact_card
from .api.deps import http_client
from .contacts import look_up, update_application
from .db import SessionLocal, session_scope
from .events import EVENTS
from .llm.client import LLM, LLMError
from .models import AutomationRun, Job, utcnow
from .net.fetch import FetchError, SafeFetcher
from .plugins import host, store
from .plugins.manifest import Access, ActionDef, Input, PluginProblem, check_inputs
from .schemas import ProfileData
from .security import audit, credential
from .services import current_profile, latest_document, set_status

log = logging.getLogger("career.automation")
wake = threading.Event()


class StepError(RuntimeError):
    """Shown to the user as written."""


# --- the app's own actions -------------------------------------------------------------------
def _prepare(db: Session, job: Job, inputs: dict[str, Any]) -> dict[str, Any]:
    from .workflow.engine import create_run  # the engine starts this module's worker

    if job.needs_description:
        raise StepError("The full job description is needed first.")
    if job.status not in ("new", "saved", "shortlisted", "pending"):
        return {"message": "Nothing to prepare, because this job has moved on."}
    if not current_profile(db, job.user_id):
        raise StepError("Upload your resume first.")
    create_run(db, job.user_id, "prepare", "workflow", job_ids=[job.id])
    return {"message": "The agent is preparing the application. It will wait for your approval."}


_CHOICES = {"Saved": "saved", "Shortlisted": "shortlisted", "Not interested": "dismissed"}


def _set_status(db: Session, job: Job, inputs: dict[str, Any]) -> dict[str, Any]:
    if job.status not in ("new", "saved", "shortlisted"):
        return {"message": "Left as it is, because you have already started on this job."}
    set_status(db, job, _CHOICES[inputs["status"]], "workflow", "Set by a workflow")
    return {"message": f"Marked as {inputs['status'].lower()}"}


def _contacts(db: Session, job: Job, inputs: dict[str, Any]) -> dict[str, Any]:
    llm, fetcher = LLM(credential(db, job.user_id, "nvidia_api_key")), SafeFetcher()
    try:
        with http_client() as http:
            row = look_up(db, [job], llm, http, fetcher, full=True)
            update_application(job)
    finally:
        fetcher.close()
        llm.close()
    card = contact_card(job, row.data)
    email = card["email"]["email"] if card["email"] else ""
    return {"message": f"Verified address: {email}" if email else "No verified HR address is published", "data": card}


@dataclass(frozen=True)
class CoreAction:
    definition: ActionDef
    run: Callable[[Session, Job, dict[str, Any]], dict[str, Any]]


CORE: dict[str, CoreAction] = {
    f"core.{a.definition.id}": a
    for a in (
        CoreAction(
            ActionDef(
                id="prepare",
                label="Prepare the application",
                description="Researches the company and writes the resume, cover letter and email. Then it waits for your approval.",
                function="prepare",
            ),
            _prepare,
        ),
        CoreAction(
            ActionDef(
                id="contacts",
                label="Look up company contacts",
                description="Reads the company's own website and the job post for published contact details.",
                function="contacts",
            ),
            _contacts,
        ),
        CoreAction(
            ActionDef(
                id="set-status",
                label="Change the job's status",
                description="Only for jobs you have not started on.",
                function="set_status",
                inputs=[Input(key="status", label="Status", type="choice", required=True, choices=list(_CHOICES))],
            ),
            _set_status,
        ),
    )
}


def actions(db: Session, user_id: int) -> list[dict[str, Any]]:
    """Everything a workflow can use now."""

    def view(key: str, d: ActionDef, plugin: str) -> dict[str, Any]:
        return {
            "key": key,
            "label": d.label,
            "description": d.description,
            "plugin": plugin,
            "needs_job": d.needs_job,
            "asks_first": d.reaches_people,
            "inputs": [i.model_dump() for i in d.inputs],
        }

    added = [(p, a) for p in store.running(db, user_id) for a in p.manifest.actions]
    return [view(k, a.definition, "") for k, a in CORE.items()] + [
        view(f"{p.id}.{a.id}", a, p.manifest.name) for p, a in added
    ]


def definition_of(action: str) -> ActionDef:
    if action in CORE:
        return CORE[action].definition
    plugin_id, _, action_id = action.partition(".")
    found = next((a for a in store.get(plugin_id).manifest.actions if a.id == action_id), None)
    if not found:
        raise PluginProblem(f"There is no action called {action}.")
    return found


def clean_steps(steps: list[dict[str, Any]], trigger: str = "") -> list[dict[str, Any]]:
    """Check the steps of a workflow before it is saved or run."""
    out = []
    for s in steps:
        d = definition_of(s["action"])
        if trigger in EVENTS and d.needs_job and not EVENTS[trigger][1]:
            raise PluginProblem(f"“{d.label}” works on one job, so it cannot run when {EVENTS[trigger][0]}.")
        out.append(
            {
                "action": s["action"],
                "label": d.label,
                "inputs": check_inputs(d.inputs, s.get("inputs") or {}),
                "ask_first": bool(s.get("ask_first")) or d.reaches_people,
            }
        )
    return out


# --- what a plugin action is told ------------------------------------------------------------
_PLAIN = ("id", "title", "company", "location", "work_mode", "status", "match_score", "apply_url", "description")


def job_facts(job: Job) -> dict[str, Any]:
    match = job.match or {}
    return {
        **{k: getattr(job, k) for k in _PLAIN},
        "skills": job.skills,
        "salary": job.salary_text,
        "posted_at": job.posted_at and job.posted_at.isoformat(),
        "sources": [s["source"] for s in job.sources],
        "verdict": match.get("verdict", ""),
        "matched_skills": [m["skill"] for m in match.get("matched", [])],
        "missing_skills": [m["skill"] for m in match.get("missing", [])],
        "contacts": contact_card(job, job.company_info.data if job.company_info else None),
    }


def _event(db: Session, run: AutomationRun, step: dict[str, Any], access: Access) -> dict[str, Any]:
    job = db.get(Job, run.job_id) if run.job_id else None
    event: dict[str, Any] = {
        "trigger": run.trigger,
        "inputs": step["inputs"],
        "job": job_facts(job) if job else None,
        "context": run.context,
        "previous": [
            {"action": s["action"], "message": s.get("message"), "text": s.get("text"), "data": s.get("data")}
            for s in run.steps
            if s["state"] == "done"
        ],
    }
    if access.profile and (row := current_profile(db, run.user_id)):
        data = ProfileData.model_validate(row.data)
        event["profile"] = {
            "text": data.brief(),
            "skills": data.all_skills(),
            "current_role": data.current_role,
            "total_years": data.total_years,
        }
    if access.application and job:
        letter, mail = latest_document(db, job.id, "cover_letter"), job.outreach or {}
        event["application"] = {
            "email_subject": mail.get("email_subject", ""),
            "email_body": mail.get("email_body", ""),
            "cover_letter": "\n\n".join(letter.content.get("paragraphs", [])) if letter else "",
        }
    return event


def _tidy(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"message": str(value)[:300] if value not in (None, "") else "Done"}
    out: dict[str, Any] = {"message": str(value.get("message") or "Done")[:300]}
    if value.get("text"):
        out["text"] = str(value["text"])[:60000]
    if isinstance(value.get("data"), dict | list) and len(str(value["data"])) < 60000:
        out["data"] = value["data"]
    return out


def _perform(run_id: int, index: int) -> dict[str, Any]:
    """Do one step and return its result."""
    with session_scope() as db:
        run = db.get(AutomationRun, run_id)
        step, user_id = run.steps[index], run.user_id
        if step["action"] in CORE:
            job = db.get(Job, run.job_id) if run.job_id else None
            if not job:
                raise StepError("This step needs a job.")
            return _tidy(CORE[step["action"]].run(db, job, step["inputs"]))
        plugin_id, _, action_id = step["action"].partition(".")
        plugin, settings = store.usable(db, user_id, plugin_id)
        action = next((a for a in plugin.manifest.actions if a.id == action_id), None)
        if not action:
            raise StepError(f"{plugin.manifest.name} no longer has this action.")
        if action.reaches_people and not step.get("approved"):
            raise StepError("This action needs your approval first.")  # it changed after the workflow was made
        event = _event(db, run, step, plugin.manifest.access)
        ai = partial(LLM, credential(db, user_id, "nvidia_api_key")) if plugin.manifest.access.ai else None
    try:
        got = host.call(plugin, action.function, event, settings, user_id=user_id, llm=ai)
    except host.PluginError as exc:
        error = StepError(str(exc))
        error.log = getattr(exc, "log", "")
        raise error from exc
    return _tidy(got.value) | ({"log": got.log} if got.log else {})


# --- running ---------------------------------------------------------------------------------
def _set_step(run_id: int, index: int, state: str, **values: Any) -> None:
    with session_scope() as db:
        run = db.get(AutomationRun, run_id)
        steps = [dict(s) for s in run.steps]
        steps[index] |= {"state": state, **values}
        run.steps = steps


def _finish(run_id: int, state: str, error: str = "") -> None:
    with session_scope() as db:
        run = db.get(AutomationRun, run_id)
        run.state, run.error, run.finished_at = state, error, None if state == "waiting" else utcnow()
        if state != "waiting":
            audit(db, run.user_id, f"workflow.{state}", f"workflow-run:{run_id}", actor="agent", name=run.name)


def execute(run_id: int) -> None:
    """Run the steps that are left. Stops at a step that needs the user, and at the first failure."""
    with session_scope() as db:
        claimed = db.execute(
            update(AutomationRun)
            .where(AutomationRun.id == run_id, AutomationRun.state == "queued")
            .values(state="running")
        )
        if claimed.rowcount != 1:
            return
        steps = db.get(AutomationRun, run_id).steps
    for i, step in enumerate(steps):
        if step["state"] == "done":
            continue
        if step.get("ask_first") and not step.get("approved"):
            _set_step(run_id, i, "asking")
            _finish(run_id, "waiting")
            return
        _set_step(run_id, i, "running")
        try:
            result = _perform(run_id, i)
        except (StepError, PluginProblem, LLMError, FetchError) as exc:
            _set_step(run_id, i, "failed", message=str(exc), log=getattr(exc, "log", ""))
            _finish(run_id, "failed", str(exc))
            return
        except Exception as exc:
            log.exception("workflow run %s failed", run_id)
            note = f"Unexpected problem ({type(exc).__name__}). Details are in the server log."
            _set_step(run_id, i, "failed", message=note)
            _finish(run_id, "failed", note)
            return
        _set_step(run_id, i, "done", **result)
    _finish(run_id, "done")


def start_manual(
    db: Session, user_id: int, name: str, steps: list[dict[str, Any]], job: Job | None, automation_id: int | None = None
) -> AutomationRun:
    """The user pressed a button. That approves a single action run directly; workflow steps still ask as set up."""
    approved = {"approved": True} if automation_id is None else {}
    run = AutomationRun(
        user_id=user_id,
        automation_id=automation_id,
        job_id=job.id if job else None,
        event_key=f"manual:{uuid.uuid4().hex}",
        name=name[:120],
        trigger="manual",
        steps=[{**s, "state": "waiting", **approved} for s in steps],
    )
    db.add(run)
    audit(db, user_id, "workflow.started", f"job:{job.id}" if job else "", name=name[:120])
    db.commit()
    wake.set()
    return run


def decide(db: Session, run: AutomationRun, choice: str) -> None:
    """approve | decline a waiting step, or retry a failed run from the step that failed."""
    steps = [dict(s) for s in run.steps]
    if choice == "retry":
        if run.state != "failed":
            raise PluginProblem("Only a workflow that stopped with a problem can be tried again.")
        for s in steps:
            if s["state"] == "failed":
                s["state"] = "waiting"
    else:
        step = next((s for s in steps if s["state"] == "asking"), None)
        if run.state != "waiting" or not step:
            raise PluginProblem("This is no longer waiting for you.")
        if choice == "decline":
            step["state"] = "declined"
        else:
            step["state"], step["approved"] = "waiting", True
    run.steps = steps
    run.state, run.error = ("declined" if choice == "decline" else "queued"), ""
    run.finished_at = utcnow() if choice == "decline" else None
    audit(db, run.user_id, f"workflow.{choice}", f"workflow-run:{run.id}", name=run.name)
    db.commit()
    wake.set()


def recover() -> None:
    """After a restart: a step that was under way may or may not have finished, so the user decides."""
    note = "The app stopped during this step. Check whether it already happened before you try again."
    with session_scope() as db:
        for run in db.scalars(select(AutomationRun).where(AutomationRun.state == "running")):
            run.steps = [{**s, "state": "failed", "message": note} if s["state"] == "running" else s for s in run.steps]
            run.state, run.error, run.finished_at = "failed", note, utcnow()


def loop(stop: threading.Event) -> None:
    waiting = select(AutomationRun.id).where(AutomationRun.state == "queued").order_by(AutomationRun.id).limit(20)
    while not stop.is_set():
        todo: list[int] = []
        try:
            with SessionLocal() as db:
                todo = list(db.scalars(waiting))
            for run_id in todo:
                if stop.is_set():
                    return
                execute(run_id)
        except Exception:
            log.exception("workflow worker problem")
            todo = []
        if not todo:
            wake.wait(2)
            wake.clear()
