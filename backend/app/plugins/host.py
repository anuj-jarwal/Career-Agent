"""Runs one plugin function in its own process and answers its requests for web access and AI.

The process gets no environment variables, no database and no keys except the plugin's own settings. Every web request
is made here, where the access list the user approved is enforced.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import create_model

from ..config import get_settings
from ..llm.client import LLM, LLMError, untrusted
from ..net.fetch import USER_AGENT, FetchError, assert_public, is_blocked_portal
from .manifest import Plugin

CHILD = Path(__file__).with_name("child.py")
LINE_LIMIT, BODY_LIMIT, LOG_LIMIT = 12_000_000, 5_000_000, 20_000
AI_CALLS, WEB_CALLS = 10, 200
_LOCAL = ("localhost", "127.0.0.1")
_slots = threading.BoundedSemaphore(4)
_KINDS = {"text": str, "list": list[str], "number": float, "yes_no": bool}


class PluginError(RuntimeError):
    """Shown to the user as written."""


@dataclass
class Result:
    value: Any
    log: str


def host_allowed(url: str, rules: list[str], settings: dict[str, Any]) -> bool:
    parts = urlsplit(url)
    host, at = (parts.hostname or "").lower(), parts.netloc.rpartition("@")[2].lower()
    if parts.scheme != "https" and not (parts.scheme == "http" and host in _LOCAL):
        return False
    for rule in rules:
        if rule.startswith("setting:"):
            given = urlsplit(str(settings.get(rule[8:]) or ""))
            if given.netloc and (given.scheme, given.netloc.lower()) == (parts.scheme, at):
                return True
        elif rule.startswith("*."):
            if host.endswith(rule[1:]) and parts.port in (None, 443):
                return True
        elif rule.partition(":")[0] in _LOCAL:
            if rule in (at, host):
                return True
        elif host == rule and parts.port in (None, 443):
            return True
    return False


class Services:
    """What a plugin can ask the app to do."""

    def __init__(self, plugin: Plugin, settings: dict[str, Any], llm: Callable[[], LLM] | None, transport=None):
        self.plugin, self.settings, self._llm, self._transport = plugin, settings, llm, transport
        self.calls = {"http": 0, "ai": 0}
        self.log: list[str] = []

    def answer(self, service: str, body: dict[str, Any]) -> Any:
        if service not in self.calls:
            raise PluginError(f"There is no service called {service}.")
        self.calls[service] += 1
        return self.http(**body) if service == "http" else self.ai(**body)

    def http(self, method: str, url: str, params=None, headers=None, json=None, data=None) -> dict[str, Any]:
        if self.calls["http"] > WEB_CALLS:
            raise PluginError(f"The plugin made more than {WEB_CALLS} web requests.")
        method = str(method).upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise PluginError(f"{method} requests are not supported.")
        sent = {str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() not in ("host", "cookie")}
        with httpx.Client(timeout=30, transport=self._transport, headers={"User-Agent": USER_AGENT}) as client:
            for _ in range(6):
                self._check(url)
                host = urlsplit(url).hostname
                try:
                    with client.stream(
                        method, url, params=params, headers=sent, json=json, content=data if json is None else None
                    ) as res:
                        if method == "GET" and res.is_redirect:
                            url, params = urljoin(str(res.url), res.headers.get("location", "")), None
                            if urlsplit(url).hostname != host:  # a key for one host is not for the next
                                sent = {k: v for k, v in sent.items() if k.lower() != "authorization"}
                            continue
                        body = bytearray()
                        for chunk in res.iter_bytes():
                            body += chunk
                            if len(body) > BODY_LIMIT:
                                raise PluginError(f"{host} sent more than 5 MB.")
                        self.log.append(f"{method} {host}: HTTP {res.status_code}")
                        text = bytes(body).decode(res.encoding or "utf-8", "replace")
                        return {"status": res.status_code, "headers": dict(res.headers), "text": text}
                except (httpx.HTTPError, httpx.InvalidURL) as exc:
                    raise PluginError(f"{host} could not be reached ({type(exc).__name__}).") from exc
        raise PluginError("Too many redirects.")

    def _check(self, url: str) -> None:
        try:
            host = urlsplit(url).hostname or ""
            allowed = host_allowed(url, self.plugin.manifest.access.hosts, self.settings)
        except ValueError as exc:
            raise PluginError("That address is not valid.") from exc
        if is_blocked_portal(url):
            raise PluginError(f"{host} does not allow automated access, so no plugin may open it.")
        if not allowed:
            raise PluginError(
                f"{self.plugin.manifest.name} may not contact {host or 'that address'}. It is not in its access list."
            )
        own = urlsplit(get_settings().public_base_url)
        if host in _LOCAL:
            if urlsplit(url).port == own.port:
                raise PluginError("Plugins may not call this app.")
        elif self._transport is None:
            try:
                assert_public(url)
            except FetchError as exc:
                raise PluginError(str(exc)) from exc

    def ai(self, instructions: str, text: str, fields: dict[str, str]) -> dict[str, Any]:
        if not self.plugin.manifest.access.ai or not self._llm:
            raise PluginError(f"{self.plugin.manifest.name} may not use the AI model. It is not in its access list.")
        if self.calls["ai"] > AI_CALLS:
            raise PluginError(f"The plugin asked the AI model more than {AI_CALLS} times.")
        if not fields or len(fields) > 20 or not all(str(k).isidentifier() and v in _KINDS for k, v in fields.items()):
            raise PluginError(f"'fields' must map names to one of: {', '.join(_KINDS)}.")
        schema = create_model("PluginAnswer", **{k: (_KINDS[v], ...) for k, v in fields.items()})
        llm = self._llm()
        try:
            got = llm.structured(
                f"plugin:{self.plugin.id}"[:40],
                str(instructions)[:8000],
                untrusted("data", str(text)[:40000]),
                schema,
                max_tokens=2500,
                temperature=0.3,
            )
        except LLMError as exc:
            raise PluginError(str(exc)) from exc
        finally:
            llm.close()
        return got.model_dump()


def data_folder(user_id: int, plugin_id: str) -> Path:
    folder = get_settings().data_dir / "plugin-data" / str(user_id) / plugin_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def call(
    plugin: Plugin,
    function: str,
    argument: dict[str, Any],
    settings: dict[str, Any],
    *,
    user_id: int,
    llm: Callable[[], LLM] | None = None,
    timeout: float = 90,
    transport: httpx.BaseTransport | None = None,
) -> Result:
    """Run one function. Raises PluginError with a message for the user. Waiting for the AI model does not use up `timeout`."""
    folder = data_folder(user_id, plugin.id)
    services = Services(plugin, settings, llm, transport)
    keep = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG") if k in os.environ}
    noise: list[str] = []
    with _slots:
        proc = subprocess.Popen(  # noqa: S603 - our own interpreter and script, no shell
            [sys.executable, "-I", "-B", "-X", "utf8", str(CHILD), str(plugin.folder), str(folder)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=folder,
            env=keep | {"TEMP": str(folder), "TMP": str(folder)},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        late = threading.Event()
        left = timeout

        def clock() -> threading.Timer:
            t = threading.Timer(left, lambda: (late.set(), proc.kill()))
            t.start()
            return t

        timer, since = clock(), time.monotonic()

        def listen() -> None:
            size = 0
            for raw in proc.stderr:
                if size < LOG_LIMIT:
                    noise.append(raw.decode("utf-8", "replace").rstrip())
                    size += len(raw)

        ears = threading.Thread(target=listen, daemon=True)
        ears.start()
        final: dict[str, Any] | None = None
        try:
            _say(proc, {"function": function, "argument": argument, "settings": settings})
            while raw := proc.stdout.readline(LINE_LIMIT):
                if not raw.endswith(b"\n"):
                    raise PluginError("The plugin returned more data than the app accepts.")
                message = json.loads(raw)
                if "ask" not in message:
                    final = message
                    break
                slow = message["ask"] == "ai"
                if slow:
                    timer.cancel()
                    left = max(1.0, left - (time.monotonic() - since))
                try:
                    reply = {"value": services.answer(message["ask"], message["body"])}
                except (PluginError, TypeError) as exc:
                    reply = {"error": str(exc)}
                if slow:
                    timer, since = clock(), time.monotonic()
                _say(proc, reply)
        except (OSError, ValueError) as exc:
            if not late.is_set():
                raise PluginError("The plugin broke the connection to the app.") from exc
        finally:
            timer.cancel()
            proc.kill()
            proc.wait(10)
            ears.join(2)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                with contextlib.suppress(OSError):
                    pipe.close()
    log = "\n".join([*services.log, *noise])[:LOG_LIMIT]
    for secret in (settings.get(s.key) for s in plugin.manifest.settings if s.secret):
        if secret and len(str(secret)) > 3:
            log = log.replace(str(secret), "[hidden]")
    if late.is_set():
        raise PluginError(f"The plugin took longer than {timeout:.0f} seconds and was stopped.")
    if final is None:
        raise PluginError("The plugin ended without an answer." + (f" {noise[-1]}" if noise else ""))
    if "error" in final:
        error = PluginError(final["error"])
        error.log = log
        raise error
    return Result(final["result"], log)


def _say(proc: subprocess.Popen, message: dict[str, Any]) -> None:
    proc.stdin.write(json.dumps(message, ensure_ascii=False, default=str).encode() + b"\n")
    proc.stdin.flush()
