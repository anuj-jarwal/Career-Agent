"""The contract between a plugin and the app: `plugin.json`."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..events import EVENTS
from ..sources.careers import ATS_LABEL

ID = r"^[a-z][a-z0-9-]{1,39}$"
Function = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")]
MAX_FILES, MAX_BYTES = 200, 20_000_000


class PluginProblem(ValueError):
    """Shown to the user as written."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt key is reported, not ignored


class Input(_Strict):
    """One field of a form: a plugin setting, or something an action asks for."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,29}$")
    label: str = Field(min_length=1, max_length=80)
    type: Literal["text", "long_text", "url", "number", "checkbox", "choice"] = "text"
    required: bool = False
    secret: bool = False  # stored encrypted, never sent back to the browser
    help: str = Field("", max_length=300)
    default: str | float | bool | None = None
    choices: list[str] = Field([], max_length=30)

    @model_validator(mode="after")
    def _check(self):
        if (self.type == "choice") != bool(self.choices):
            raise ValueError(f"'{self.key}': give 'choices' for a choice field, and only there")
        return self


class Access(_Strict):
    """Everything a plugin gets beyond the job it is working on. The user approves this list."""

    hosts: list[str] = Field([], max_length=20)  # "api.example.com", "*.example.com" or "setting:url"
    profile: bool = False  # the resume contents, without email, phone and links
    application: bool = False  # the drafted email and cover letter text
    ai: bool = False


class ConnectionDef(_Strict):
    """How the plugin signs in and proves that its service answers. The app runs it before turning the plugin on."""

    function: Function
    note: str = Field("", max_length=200)  # shown before connecting, for example that it sends a test message


class SourceDef(_Strict):
    id: str = Field(pattern=ID)
    label: str = Field(min_length=2, max_length=60)
    note: str = Field("", max_length=200)
    function: Function


class ActionDef(_Strict):
    id: str = Field(pattern=ID)
    label: str = Field(min_length=2, max_length=60)
    description: str = Field("", max_length=300)
    function: Function
    needs_job: bool = True
    inputs: list[Input] = Field([], max_length=12)
    reaches_people: bool = False  # it can contact someone, so the user approves every single use


class StepDef(_Strict):
    action: str = Field(max_length=90)
    inputs: dict[str, Any] = {}
    ask_first: bool = False


class WorkflowDef(_Strict):
    name: str = Field(min_length=2, max_length=120)
    trigger: Literal[tuple(EVENTS)]  # type: ignore[valid-type]
    min_match: int | None = Field(None, ge=0, le=100)
    title_words: list[str] = Field([], max_length=10)
    steps: list[StepDef] = Field(min_length=1, max_length=10)


class Manifest(_Strict):
    api: Literal[1]
    id: str = Field(pattern=ID)
    name: str = Field(min_length=2, max_length=60)
    version: str = Field(pattern=r"^\d+\.\d+(\.\d+)?$")
    description: str = Field(min_length=5, max_length=400)
    author: str = Field("", max_length=80)
    homepage: str = Field("", max_length=300)
    settings: list[Input] = Field([], max_length=20)
    access: Access = Access()
    connection: ConnectionDef | None = None
    sources: list[SourceDef] = Field([], max_length=5)
    actions: list[ActionDef] = Field([], max_length=20)
    workflows: list[WorkflowDef] = Field([], max_length=10)

    @model_validator(mode="after")
    def _check(self):
        if self.id == "core":
            raise ValueError("the id 'core' belongs to the app")
        if not self.sources and not self.actions:
            raise ValueError("a plugin needs at least one entry in 'sources' or 'actions'")
        for name, ids in (
            ("settings", [s.key for s in self.settings]),
            ("sources", [s.id for s in self.sources]),
            ("actions", [a.id for a in self.actions]),
        ):
            if len(ids) != len(set(ids)):
                raise ValueError(f"two entries in '{name}' have the same id")
        for s in self.sources:
            if s.label in {*ATS_LABEL.values(), "Career page"}:
                raise ValueError(f"the source label '{s.label}' is taken")
        links = {s.key for s in self.settings if s.type == "url"}
        for host in self.access.hosts:
            if host.startswith("setting:"):
                if host[8:] not in links:
                    raise ValueError(f"'{host}' in access.hosts does not name a setting of type url")
            elif not re.fullmatch(r"(\*\.)?([a-z0-9-]+\.)+[a-z]{2,}|(localhost|127\.0\.0\.1)(:\d{2,5})?", host):
                raise ValueError(f"'{host}' in access.hosts is not a host name. Leave out https:// and any path")
        if self.access.hosts and not self.connection:
            raise ValueError(
                "a plugin that connects to a service needs 'connection': the function that signs in and checks that "
                "the service answers. The app runs it before the plugin is turned on"
            )
        if self.homepage and not self.homepage.startswith("https://"):
            raise ValueError("'homepage' must start with https://")
        return self


@dataclass(frozen=True)
class Plugin:
    manifest: Manifest
    folder: Path
    included: bool  # came with the app
    digest: str  # of every file, so an approval holds only for the exact code the user turned on

    @property
    def id(self) -> str:
        return self.manifest.id


def _files(folder: Path) -> list[Path]:
    out = []
    for p in sorted(folder.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        if p.is_symlink() or not p.resolve().is_relative_to(folder.resolve()):
            raise PluginProblem(f"{p.name} is a link to somewhere else, which plugins may not contain.")
        if p.is_file():
            out.append(p)
        if len(out) > MAX_FILES:
            raise PluginProblem(f"The plugin has more than {MAX_FILES} files.")
    if sum(p.stat().st_size for p in out) > MAX_BYTES:
        raise PluginProblem("The plugin is larger than 20 MB.")
    return out


def _explain(exc: ValidationError) -> str:
    e = exc.errors()[0]
    where = ".".join(str(x) for x in e["loc"])
    return f"plugin.json: {where + ': ' if where else ''}{e['msg'].removeprefix('Value error, ')}"


def load(folder: Path, included: bool = False) -> Plugin:
    """Read and check a plugin without running any of its code."""
    files = _files(folder)
    spec, code = folder / "plugin.json", folder / "plugin.py"
    if not spec.is_file() or not code.is_file():
        raise PluginProblem("A plugin folder needs the files plugin.json and plugin.py.")
    try:
        manifest = Manifest.model_validate(json.loads(spec.read_text(encoding="utf-8-sig")))
    except ValidationError as exc:
        raise PluginProblem(_explain(exc)) from exc
    except ValueError as exc:
        raise PluginProblem(f"plugin.json could not be read: {exc}") from exc
    digest = hashlib.sha256()
    for f in files:
        data = f.read_bytes()
        if f.suffix == ".py":
            try:
                compile(data, f.name, "exec")
            except (SyntaxError, ValueError) as exc:
                raise PluginProblem(f"{f.name} has a mistake: {exc}") from exc
        digest.update(f"{f.relative_to(folder).as_posix()}\0{len(data)}\0".encode() + data)
    return Plugin(manifest, folder, included, digest.hexdigest())


def check_inputs(fields: list[Input], values: dict[str, Any]) -> dict[str, Any]:
    """Clean values for a form. Raises PluginProblem on the first one that cannot be used."""
    known = {f.key: f for f in fields}
    if extra := set(values) - set(known):
        raise PluginProblem(f"Unknown field: {sorted(extra)[0]}")
    out: dict[str, Any] = {}
    for f in fields:
        v = values.get(f.key)
        v = f.default if v is None else v
        if isinstance(v, str):
            v = v.strip()[:20000]
        if v in (None, ""):
            if f.required:
                raise PluginProblem(f"“{f.label}” is needed.")
            continue
        if f.type == "checkbox":
            v = v if isinstance(v, bool) else str(v).lower() in ("true", "yes", "1", "on")
        elif f.type == "number":
            try:
                v = float(v)
                v = int(v) if v.is_integer() else v
            except (ValueError, OverflowError) as exc:
                raise PluginProblem(f"“{f.label}” must be a number.") from exc
        else:
            v = str(v)
            if f.type == "choice" and v not in f.choices:
                raise PluginProblem(f"“{f.label}” must be one of: {', '.join(f.choices)}.")
            if f.type == "url" and not re.match(r"https://[^\s/]+|http://(localhost|127\.0\.0\.1)(:\d+)?(/|$)", v):
                raise PluginProblem(f"“{f.label}” must be an address that starts with https://")
        out[f.key] = v
    return out
