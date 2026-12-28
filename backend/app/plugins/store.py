"""Finding, installing, creating and turning on plugins.

Nothing here runs plugin code. A plugin runs only after the user has turned on this exact version: any change to its
files changes the digest, and it stays off until the user looks at it again.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import PROJECT_ROOT, get_settings
from ..llm.client import LLM, LLMError
from ..models import PluginState, utcnow
from ..security import audit, delete_secret, get_secret, put_secret
from . import host
from .manifest import ID, MAX_BYTES, MAX_FILES, Input, Plugin, PluginProblem, check_inputs, load

INCLUDED = PROJECT_ROOT / "plugins"
_PROGRAMS = set(".exe .dll .pyd .so .dylib .bat .cmd .ps1 .vbs .msi .scr .lnk .com .pyc".split())


def own_folder() -> Path:
    folder = get_settings().data_dir / "plugins"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def scan() -> tuple[dict[str, Plugin], list[dict[str, str]]]:
    """(usable plugins by id, folders that have a problem)."""
    found: dict[str, Plugin] = {}
    broken = []
    for root, included in ((INCLUDED, True), (own_folder(), False)):
        for folder in sorted(root.iterdir()) if root.is_dir() else []:
            if not folder.is_dir() or folder.name.startswith((".", "_")):
                continue
            try:
                p = load(folder, included)
                if p.id in found:
                    raise PluginProblem(f"Another plugin already uses the id “{p.id}”.")
                if p.id != folder.name:
                    raise PluginProblem(f"The folder must have the same name as the plugin's id, “{p.id}”.")
                found[p.id] = p
            except (PluginProblem, OSError) as exc:
                broken.append({"folder": str(folder), "name": folder.name, "problem": str(exc)})
    return found, broken


def get(plugin_id: str) -> Plugin:
    p = scan()[0].get(plugin_id)
    if not p:
        raise PluginProblem("This plugin is not installed, or its files have a problem.")
    return p


# --- settings --------------------------------------------------------------------------------
def _secret_name(plugin_id: str, key: str) -> str:
    return f"plugin:{plugin_id}:{key}"


def state_of(db: Session, user_id: int, plugin_id: str) -> PluginState | None:
    return db.get(PluginState, (user_id, plugin_id))


def _state(db: Session, user_id: int, plugin_id: str) -> PluginState:
    row = state_of(db, user_id, plugin_id)
    if not row:
        row = PluginState(user_id=user_id, key=plugin_id, enabled=False, approved_digest="", settings={})
        db.add(row)
        db.flush()
    return row


def settings_of(db: Session, user_id: int, plugin: Plugin) -> dict[str, Any]:
    """Every value, with secrets decrypted. For the plugin's own process only."""
    row = state_of(db, user_id, plugin.id)
    saved = row.settings if row else {}
    out = {}
    for f in plugin.manifest.settings:
        value = get_secret(db, user_id, _secret_name(plugin.id, f.key)) if f.secret else saved.get(f.key)
        value = f.default if value in (None, "") else value
        if value not in (None, ""):
            out[f.key] = value
    return out


def missing(plugin: Plugin, values: dict[str, Any]) -> list[str]:
    return [f.label for f in plugin.manifest.settings if f.required and values.get(f.key) in (None, "")]


def save_settings(db: Session, user_id: int, plugin: Plugin, values: dict[str, Any]) -> None:
    """Secret fields left out keep their saved value; an empty one removes it."""
    fields = {f.key: f for f in plugin.manifest.settings}
    if extra := set(values) - set(fields):
        raise PluginProblem(f"Unknown setting: {sorted(extra)[0]}")
    given: list[Input] = [
        f.model_copy(update={"required": False, "default": None}) for k, f in fields.items() if k in values
    ]
    clean = check_inputs(given, values)
    row = _state(db, user_id, plugin.id)
    plain = dict(row.settings)
    for f in given:
        value = clean.get(f.key, "")
        if not f.secret:
            plain[f.key] = value
        elif value == "":
            delete_secret(db, user_id, _secret_name(plugin.id, f.key))
        else:
            put_secret(db, user_id, _secret_name(plugin.id, f.key), value)
    row.settings = {k: v for k, v in plain.items() if k in fields}
    row.connection = None  # a check made with other settings proves nothing about these
    audit(db, user_id, "plugin.settings", plugin.id, fields=sorted(values))


# --- connecting ------------------------------------------------------------------------------
AI = Callable[[], LLM] | None


class Ping(BaseModel):
    ok: bool


def needs_connection(plugin: Plugin) -> bool:
    """A plugin that uses a service, or the AI model, must show that it can reach it before it runs."""
    return bool(plugin.manifest.access.hosts or plugin.manifest.access.ai)


def _connected(row: PluginState, plugin: Plugin) -> bool:
    c = row.connection or {}
    return bool(c.get("ok")) and c.get("digest") == plugin.digest


def _answer(value: Any) -> str:
    said = value.get("message") if isinstance(value, dict) else value
    return " ".join(str(said).split())[:300] if said else "Connected."


def _check(plugin: Plugin, settings: dict[str, Any], user_id: int, ai: AI) -> str:
    """Sign in and prove the service answers. Raises PluginProblem with what is wrong."""
    if gaps := missing(plugin, settings):
        raise PluginProblem(f"Fill in {', '.join(gaps)} first.")
    said = []
    if plugin.manifest.access.ai:
        if ai is None:
            raise PluginProblem("This plugin uses the AI model. Add your NVIDIA API key under Settings first.")
        llm = ai()
        try:
            llm.structured("plugin-connection", "Set ok to true.", "Ready?", Ping, tier="fast", max_tokens=50)
        except LLMError as exc:
            raise PluginProblem(f"The AI model did not answer: {exc}") from exc
        finally:
            llm.close()
        said.append("The AI model answers.")
    if c := plugin.manifest.connection:
        try:
            said.append(_answer(host.call(plugin, c.function, {}, settings, user_id=user_id, llm=ai, timeout=45).value))
        except host.PluginError as exc:
            raise PluginProblem(str(exc)) from exc
    return " ".join(said) or "Ready."


def connect(db: Session, user_id: int, plugin: Plugin, ai: AI) -> dict[str, Any]:
    """Run the connection check and remember the result. Runs the plugin's code, so only after the user's yes.

    Commits first: a check can take a while, and must not keep the database locked meanwhile.
    """
    settings = settings_of(db, user_id, plugin)
    db.commit()
    try:
        ok, message = True, _check(plugin, settings, user_id, ai)
    except PluginProblem as exc:
        ok, message = False, str(exc)
    for f in plugin.manifest.settings:  # a service may repeat what it was sent
        if f.secret and len(str(settings.get(f.key) or "")) > 3:
            message = message.replace(str(settings[f.key]), "[hidden]")
    result = {"ok": ok, "message": message, "at": utcnow().isoformat(), "digest": plugin.digest}
    _state(db, user_id, plugin.id).connection = result
    audit(db, user_id, "plugin.connected" if ok else "plugin.connection_failed", plugin.id, message=message)
    return result


# --- on and off ------------------------------------------------------------------------------
def turn_on(db: Session, user_id: int, plugin: Plugin, digest: str, ai: AI = None) -> dict[str, Any]:
    """`digest` is the version whose access list the user has just read. The plugin is on only if it connects."""
    if digest != plugin.digest:
        raise PluginProblem("The plugin's files changed while you were looking. Check its access again.")
    row = _state(db, user_id, plugin.id)
    row.approved_digest = digest
    if needs_connection(plugin):
        result = connect(db, user_id, plugin, ai)
    elif gaps := missing(plugin, settings_of(db, user_id, plugin)):
        result = {"ok": False, "message": f"Fill in {', '.join(gaps)} first.", "at": utcnow().isoformat()}
    else:
        result = {"ok": True, "message": "", "at": utcnow().isoformat(), "digest": digest}
    row = _state(db, user_id, plugin.id)
    row.enabled, row.connection = result["ok"], result
    if result["ok"]:
        access = plugin.manifest.access.model_dump()
        audit(db, user_id, "plugin.on", plugin.id, version=plugin.manifest.version, sha256=digest, access=access)
    return result


def turn_off(db: Session, user_id: int, plugin_id: str) -> None:
    if row := state_of(db, user_id, plugin_id):
        row.enabled, row.connection = False, None
    audit(db, user_id, "plugin.off", plugin_id)


def status(db: Session, user_id: int, plugin: Plugin) -> str:
    """off | changed (needs a new look) | setup (needs settings) | connect (its connection fails) | on"""
    row = state_of(db, user_id, plugin.id)
    if not row or not row.enabled:
        return "off"
    if row.approved_digest != plugin.digest:
        return "changed"
    if missing(plugin, settings_of(db, user_id, plugin)):
        return "setup"
    return "connect" if needs_connection(plugin) and not _connected(row, plugin) else "on"


def running(db: Session, user_id: int) -> list[Plugin]:
    return [p for p in scan()[0].values() if status(db, user_id, p) == "on"]


def usable(db: Session, user_id: int, plugin_id: str) -> tuple[Plugin, dict[str, Any]]:
    """The plugin and its settings, or a reason it cannot run."""
    p = get(plugin_id)
    why = {
        "off": "is turned off",
        "changed": "changed since you turned it on. Look at it again on the Plugins page",
        "setup": "needs its settings filled in",
        "connect": "is not connected. Connect it again on the Plugins page",
    }.get(status(db, user_id, p))
    if why:
        raise PluginProblem(f"{p.manifest.name} {why}.")
    return p, settings_of(db, user_id, p)


# --- adding and removing ---------------------------------------------------------------------
def _entries(archive: bytes) -> tuple[zipfile.ZipFile, dict[zipfile.ZipInfo, PurePosixPath]]:
    """Open a ZIP and refuse anything that could land outside its folder or run by itself."""
    try:
        z = zipfile.ZipFile(io.BytesIO(archive))
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise PluginProblem("This is not a ZIP file.") from exc
    paths = {
        i: PurePosixPath(i.filename.replace("\\", "/"))
        for i in z.infolist()
        if not i.is_dir() and not re.search(r"__MACOSX|__pycache__|\.DS_Store", i.filename)
    }
    if len(paths) > MAX_FILES or sum(i.file_size for i in paths) > MAX_BYTES:
        raise PluginProblem("The plugin is too large. The limits are 200 files and 20 MB.")
    for i, p in paths.items():
        if p.is_absolute() or ".." in p.parts or any(re.search(r'[:*?"<>|\x00-\x1f]', part) for part in p.parts):
            raise PluginProblem("The ZIP contains unsafe file names.")
        if stat.S_ISLNK(i.external_attr >> 16) or i.flag_bits & 0x1:
            raise PluginProblem("The ZIP contains links or encrypted files, which plugins may not have.")
        if p.suffix.lower() in _PROGRAMS:
            raise PluginProblem(
                f"The ZIP contains a program ({p.name}). Plugins may contain only Python source and data."
            )
    return z, paths


def install(archive: bytes) -> Plugin:
    """Unpack a plugin ZIP. It is checked first, and it is off until the user turns it on."""
    z, paths = _entries(archive)
    specs = sorted((p for p in paths.values() if p.name == "plugin.json"), key=lambda p: len(p.parts))
    if not specs:
        raise PluginProblem("The ZIP has no plugin.json.")
    top = specs[0].parent
    work = Path(tempfile.mkdtemp(prefix=".incoming-", dir=own_folder()))
    try:
        total = 0
        for i, p in paths.items():
            if not p.is_relative_to(top):
                continue
            target = work / "new" / Path(*p.relative_to(top).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(target, "wb") as out:
                while chunk := src.read(65536):
                    total += len(chunk)
                    if total > MAX_BYTES:  # the sizes a ZIP states about itself are not trusted
                        raise PluginProblem("The plugin is larger than 20 MB.")
                    out.write(chunk)
        new = load(work / "new")
        if (INCLUDED / new.id).exists():
            raise PluginProblem(f"“{new.id}” is the id of a plugin that comes with the app. Give yours another id.")
        final = own_folder() / new.id
        if final.exists():
            final.rename(work / "old")
        (work / "new").rename(final)
        return load(final)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise PluginProblem("The ZIP is damaged.") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def remove(db: Session, user_id: int, plugin_id: str) -> None:
    """Delete a plugin the user added, with its settings and its private data."""
    if not re.fullmatch(ID, plugin_id) or (INCLUDED / plugin_id).exists():
        raise PluginProblem("Plugins that come with the app can be turned off, but not removed.")
    target = own_folder() / plugin_id
    if not target.is_dir():
        raise PluginProblem("This plugin is not installed.")
    try:
        for key in [f.key for f in load(target).manifest.settings if f.secret]:
            delete_secret(db, user_id, _secret_name(plugin_id, key))
    except PluginProblem:
        pass  # its files are broken, which is often why it is being removed
    shutil.rmtree(target)
    shutil.rmtree(get_settings().data_dir / "plugin-data" / str(user_id) / plugin_id, ignore_errors=True)
    if row := state_of(db, user_id, plugin_id):
        db.delete(row)
    audit(db, user_id, "plugin.removed", plugin_id)


def create(name: str, kind: str) -> Plugin:
    """A small working plugin to start from. kind: action | source"""
    name = " ".join(name.split())
    plugin_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    if not re.fullmatch(ID, plugin_id):
        raise PluginProblem("Use a name of at least two letters that starts with a letter.")
    target = own_folder() / plugin_id
    if target.exists() or (INCLUDED / plugin_id).exists():
        raise PluginProblem(f"There is already a plugin called “{plugin_id}”.")
    spec, code = _START[kind]
    target.mkdir()
    spec = {"api": 1, "id": plugin_id, "name": name[:60], "version": "0.1.0", **spec}
    (target / "plugin.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    (target / "plugin.py").write_text(code, encoding="utf-8")
    return load(target)


_ACTION = '''"""An action runs for one job, from the job's Plugins tab or as a step in a workflow."""


def run(ctx, event):
    job = event["job"]
    ctx.log(f"Working on job {job['id']}")  # shown under "Log" with the result
    note = event["inputs"].get("note", "")
    return {
        "message": f"{ctx.settings['greeting']}, {job['title']} at {job['company']}",  # one line
        "text": f"Match: {job['match_score']}%\\n{note}",  # optional, longer
        "data": {"note": note},  # optional, for the next steps in a workflow
    }
'''
_SOURCE = '''"""A job source runs with every search. Its jobs are filtered, scored and prepared like all others.

Point API at your service, and put its host in access.hosts in plugin.json.
"""

API = "https://api.example.com"


def check(ctx, info):
    # The app runs this before it turns the plugin on, and again whenever the settings change. Sign in to the
    # service and say who is signed in. ctx.fail("...") tells the user what is wrong.
    if "example.com" in API:
        ctx.fail("This plugin is still the starting template. Point API in plugin.py at your service first.")
    me = ctx.http.get(f"{API}/me", headers={"Authorization": f"Bearer {ctx.settings['token']}"})
    if me.status in (401, 403):
        ctx.fail("The service did not accept the API token. Copy it again and save it in the settings.")
    return f"Signed in as {me.raise_for_status().json()['name']}"


def search(ctx, query):
    # query: titles, keywords, locations, country, work_modes, max_age_days
    #   rows = ctx.http.get(f"{API}/jobs", params={"q": query["titles"][0]},
    #                       headers={"Authorization": f"Bearer {ctx.settings['token']}"}).raise_for_status().json()
    rows = []
    return [
        {
            "title": r["title"],
            "company": r["company"],
            "url": r["url"],
            "description": r["description"],  # plain text or HTML
            "location": r.get("location", ""),
            "posted_at": r.get("date"),  # ISO date or Unix time; leave it out when you do not know
            "remote": r.get("remote", False),
        }
        for r in rows
    ]
'''
_START: dict[str, tuple[dict[str, Any], str]] = {
    "action": (
        {
            "description": "Describe what your plugin does.",
            "settings": [{"key": "greeting", "label": "Greeting", "default": "Hello"}],
            "access": {"hosts": [], "profile": False, "application": False, "ai": False},
            "actions": [
                {
                    "id": "run",
                    "label": "Say hello",
                    "description": "Shows how an action reads the job and answers.",
                    "function": "run",
                    "inputs": [{"key": "note", "label": "Note"}],
                }
            ],
        },
        _ACTION,
    ),
    "source": (
        {
            "description": "Describe where your plugin finds jobs.",
            "settings": [{"key": "token", "label": "API token", "secret": True, "required": True}],
            "access": {"hosts": ["api.example.com"]},
            "connection": {"function": "check"},
            "sources": [{"id": "search", "label": "My job source", "function": "search"}],
        },
        _SOURCE,
    ),
}
