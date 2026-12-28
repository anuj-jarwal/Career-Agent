"""The process a plugin runs in. Uses only the standard library and is started by host.py.

The conversation with the app is one JSON object per line: a request comes in, service calls go out and are
answered, and a result goes out last. Anything the plugin prints becomes its log.

The guard below stops ordinary code from opening files, connections or programs behind the app's back. Python
cannot make that airtight against code written to break out, which is why the app also asks the user to turn on
only plugins they trust.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path


class PluginFailure(Exception):
    """Raise through ctx.fail(): the message is shown to the user as written."""


class Response:
    def __init__(self, data):
        self.status, self.headers, self.text = data["status"], data["headers"], data["text"]
        self.ok = 200 <= self.status < 300

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if not self.ok:
            raise PluginFailure(f"The service answered HTTP {self.status}. {self.text[:200]}".strip())
        return self


class Http:
    """Web requests, made by the app and only to the hosts in the plugin's access list."""

    def __init__(self, ask):
        self._ask = ask

    def request(self, method, url, *, params=None, headers=None, json=None, data=None):
        body = {"method": method, "url": url, "params": params, "headers": headers, "json": json, "data": data}
        return Response(self._ask("http", body))

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def patch(self, url, **kw):
        return self.request("PATCH", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)


class Context:
    def __init__(self, ask, settings, folder):
        self._ask, self.settings, self.folder = ask, settings, Path(folder)  # folder: private, kept between runs
        self.http = Http(ask)

    def ai(self, instructions, text, fields):
        """Ask the app's AI model. fields: {"name": "text" | "list" | "number" | "yes_no"}. Returns a dict."""
        return self._ask("ai", {"instructions": instructions, "text": text, "fields": fields})

    def log(self, message):
        print(message, file=sys.stderr)

    def fail(self, message):
        raise PluginFailure(str(message))


def guard(code_folder, own_folder):
    """Limit file access, and refuse network, programs and the registry."""

    def real(p):
        return os.path.normcase(os.path.realpath(os.fsdecode(p)))

    own = real(own_folder)
    readable = [real(p) for p in {code_folder, own_folder, sys.prefix, sys.base_prefix}]
    refused = (
        "socket.", "subprocess.", "winreg.", "ctypes.dlopen", "ctypes.dlsym", "ctypes.cdata", "os.system", "os.exec",
        "os.posix_spawn", "os.spawn", "os.startfile", "os.fork", "_winapi.CreateProcess", "_winapi.CreateJunction",
        "smtplib.", "ftplib.", "http.client.", "urllib.Request", "webbrowser.", "pty.", "os.kill", "os.putenv",
    )  # fmt: skip
    changes = (
        "os.remove",
        "os.rename",
        "os.rmdir",
        "os.mkdir",
        "os.link",
        "os.symlink",
        "os.truncate",
        "os.chmod",
        "os.utime",
    )

    def inside(path, roots):
        if isinstance(path, int) or path is None:
            return True
        p = real(path)
        return any(p == r or p.startswith(r.rstrip("\\/") + os.sep) for r in roots)

    def hook(event, args):
        if event == "open":
            path, mode, flags = args
            writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            )
            if not inside(path, [own] if writes else readable):
                raise PermissionError(f"Plugins cannot {'write to' if writes else 'read'} files here: {path}")
        elif event.startswith(refused):
            raise PermissionError(
                "Plugins cannot do this themselves. Use ctx.http for web requests."
                if event.startswith(("socket.", "http.", "urllib."))
                else f"Plugins are not allowed to do this ({event})."
            )
        elif event in changes:
            if not all(inside(p, [own]) for p in args[:2] if isinstance(p, str | bytes | os.PathLike)):
                raise PermissionError("Plugins can only change files in their own folder (ctx.folder).")
        elif event in ("os.listdir", "os.scandir", "sqlite3.connect"):
            if args and not inside(args[0], readable if event != "sqlite3.connect" else [own]):
                raise PermissionError(f"Plugins cannot look in this folder: {args[0]}")

    sys.addaudithook(hook)


def main():
    code_folder, own_folder = sys.argv[1:3]
    lines_in, lines_out = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # print() goes to the log, not into the conversation
    sys.stdout = sys.stderr
    sys.stdin = open(os.devnull)  # noqa: SIM115

    def send(message):
        lines_out.write(json.dumps(message, ensure_ascii=False, default=str).encode() + b"\n")
        lines_out.flush()

    def ask(service, body):
        send({"ask": service, "body": body})
        reply = json.loads(lines_in.readline() or b'{"error": "The app closed the connection."}')
        if "error" in reply:
            raise PluginFailure(reply["error"])
        return reply["value"]

    request = json.loads(lines_in.readline())
    try:
        guard(code_folder, own_folder)
        sys.path.insert(0, code_folder)
        spec = importlib.util.spec_from_file_location("plugin", os.path.join(code_folder, "plugin.py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules["plugin"] = module
        spec.loader.exec_module(module)
        function = getattr(module, request["function"], None)
        if not callable(function):
            raise PluginFailure(f"plugin.py has no function called {request['function']}.")
        send({"result": function(Context(ask, request["settings"], own_folder), request["argument"])})
    except PluginFailure as exc:
        send({"error": str(exc)})
    except BaseException as exc:
        traceback.print_exc()
        send({"error": f"The plugin stopped with an error: {type(exc).__name__}: {exc}"[:600]})


if __name__ == "__main__":
    main()
