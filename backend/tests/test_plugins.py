"""Plugins: what may be installed, what a running one can reach, and the workflows built from them."""

import io
import json
import shutil
import threading
import time
import zipfile
from functools import partial
from unittest.mock import ANY

import httpx
import pytest
from sqlalchemy import select

from app import automation
from app.db import SessionLocal, session_scope
from app.events import emit
from app.models import Automation, AutomationRun, Job, Secret
from app.plugins import host, sources, store
from app.plugins.manifest import PluginProblem, check_inputs, load
from app.services import set_status
from app.sources.base import SearchContext, SearchPlan

SPEC = {
    "api": 1,
    "id": "demo",
    "name": "Demo",
    "version": "1.0",
    "description": "A plugin for the tests.",
    "actions": [{"id": "go", "label": "Go", "function": "go", "inputs": [{"key": "word", "label": "Word"}]}],
}
CODE = 'def go(ctx, event):\n    return {"message": "hello " + event["inputs"].get("word", ""), "data": {"n": 1}}\n'


@pytest.fixture(autouse=True)
def clean_folder():
    shutil.rmtree(store.own_folder(), ignore_errors=True)
    yield
    shutil.rmtree(store.own_folder(), ignore_errors=True)


def add(code: str = CODE, **spec):
    """Put a plugin in the user's folder and return it."""
    full = SPEC | spec
    folder = store.own_folder() / full["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.json").write_text(json.dumps(full), encoding="utf-8")
    (folder / "plugin.py").write_text(code, encoding="utf-8")
    return load(folder)


def zipped(files: dict[str, str | bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def run(plugin, argument=None, settings=None, **kw):
    return host.call(plugin, "go", argument or {"inputs": {}}, settings or {}, user_id=1, **kw)


# --- what is accepted ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"id": "Not OK"}, "id"),
        ({"acces": {}}, "acces"),
        ({"id": "core"}, "belongs to the app"),
        ({"actions": []}, "at least one"),
        ({"access": {"hosts": ["https://a.example/x"]}}, "not a host name"),
        ({"access": {"hosts": ["setting:url"]}}, "does not name a setting"),
        ({"settings": [{"key": "a", "label": "A", "type": "choice"}]}, "choices"),
        ({"access": {"hosts": ["api.example"]}}, "needs 'connection'"),
    ],
)
def test_mistakes_in_the_description_are_explained(change, words):
    with pytest.raises(PluginProblem, match=words):
        add(**change)


def test_code_with_a_syntax_error_is_not_loaded():
    with pytest.raises(PluginProblem, match="has a mistake"):
        add("def go(ctx, event)\n    pass\n")


@pytest.mark.parametrize(
    ("files", "words"),
    [
        ({"readme.txt": "x"}, "no plugin.json"),
        ({"demo/plugin.json": json.dumps(SPEC), "demo/plugin.py": CODE, "../evil.py": "x"}, "unsafe"),
        ({"demo/plugin.json": json.dumps(SPEC), "demo/plugin.py": CODE, "C:/evil.py": "x"}, "unsafe"),
        ({"demo/plugin.json": json.dumps(SPEC), "demo/plugin.py": CODE, "demo/run.exe": "x"}, "program"),
        ({"plugin.json": json.dumps(SPEC | {"id": "webhook"}), "plugin.py": CODE}, "comes with the app"),
        ({f"demo/{i}.txt": "x" for i in range(201)}, "too large"),
    ],
)
def test_unsafe_archives_are_refused_and_leave_nothing(files, words):
    with pytest.raises(PluginProblem, match=words):
        store.install(zipped(files))
    assert list(store.own_folder().iterdir()) == []


def test_install_upgrade_and_remove(signed_in, user):
    def upload(spec, code=CODE):
        files = {"demo/plugin.json": json.dumps(spec), "demo/plugin.py": code}
        return signed_in.post("/api/plugins/upload", files={"file": ("demo.zip", zipped(files), "application/zip")})

    first = upload(SPEC).json()
    assert first["status"] == "off" and not first["included"]
    assert signed_in.post("/api/plugins/demo/enable", json={"digest": "0" * 64}).status_code == 409
    on = signed_in.post("/api/plugins/demo/enable", json={"digest": first["digest"]}).json()
    assert on["status"] == "on"
    newer = upload(SPEC | {"version": "1.1"}, CODE + "# new\n").json()
    assert newer["version"] == "1.1" and newer["status"] == "changed"  # new code needs a new yes
    r = signed_in.post("/api/actions/run", json={"action": "demo.go"})
    assert r.status_code == 422 and "changed since you turned it on" in r.json()["detail"]
    assert signed_in.delete("/api/plugins/webhook").status_code == 422
    assert signed_in.delete("/api/plugins/demo").json() == {"ok": True}
    assert "demo" not in [p["id"] for p in signed_in.get("/api/plugins").json()["plugins"]]
    actions = [a["action"] for a in signed_in.get("/api/activity").json()["audit"]]
    assert {"plugin.installed", "plugin.on", "plugin.removed"} <= set(actions)


def test_secret_settings_are_encrypted_and_never_returned(signed_in, user):
    add(settings=[{"key": "token", "label": "Token", "secret": True, "required": True}, {"key": "tag", "label": "Tag"}])
    r = signed_in.put("/api/plugins/demo/settings", json={"values": {"token": "s3cret-value", "tag": "x"}})
    token, tag = r.json()["settings"]
    assert "s3cret-value" not in r.text and token["set"] and token["value"] is None and tag["value"] == "x"
    with SessionLocal() as db:
        assert "s3cret-value" not in db.get(Secret, (user, "plugin:demo:token")).ciphertext
        assert store.settings_of(db, user, store.get("demo")) == {"token": "s3cret-value", "tag": "x"}
    kept = signed_in.put("/api/plugins/demo/settings", json={"values": {"tag": "y"}}).json()
    assert kept["settings"][0]["set"] and kept["missing"] == []
    assert signed_in.put("/api/plugins/demo/settings", json={"values": {"other": 1}}).status_code == 422


@pytest.mark.parametrize("kind", ["action", "source"])
def test_a_new_plugin_works_from_the_start(signed_in, user, make_job, kind):
    made = signed_in.post("/api/plugins/create", json={"name": "My first plugin", "kind": kind}).json()
    assert made["id"] == "my-first-plugin" and made["status"] == "off"
    assert signed_in.post("/api/plugins/create", json={"name": "My first plugin", "kind": kind}).status_code == 422
    p = store.get("my-first-plugin")
    if kind == "source":  # it cannot be turned on until it points at a real service
        on = signed_in.post(
            "/api/plugins/my-first-plugin/enable", json={"digest": p.digest, "settings": {"token": "t"}}
        )
        assert on.json()["status"] == "off" and "still the starting template" in on.json()["connection"]["message"]
        assert host.call(p, "search", {"titles": ["x"]}, {"token": "t"}, user_id=user).value == []
        return
    with SessionLocal() as db:
        facts = automation.job_facts(db.get(Job, make_job(user)))
    got = host.call(p, "run", {"job": facts, "inputs": {"note": "Hi"}}, {"greeting": "Hello"}, user_id=user)
    assert got.value["message"] == "Hello, Backend Engineer at Acme Cloud" and "Working on job" in got.log


def test_inputs_are_checked():
    fields = load(store.INCLUDED / "webhook", True).manifest.settings
    assert check_inputs(fields, {"url": "https://hooks.example/1"})["format"] == "JSON"
    for bad in ({}, {"url": "ftp://x"}, {"url": "http://hooks.example"}, {"url": "https://a.example", "format": "XML"}):
        with pytest.raises(PluginProblem):
            check_inputs(fields, bad)


# --- what a running plugin can do ------------------------------------------------------------
def test_a_plugin_answers_and_prints_to_its_log():
    got = run(
        add('def go(ctx, event):\n    print("note")\n    return {"message": event["inputs"]["w"]}\n'),
        {"inputs": {"w": "é"}},
    )
    assert got.value == {"message": "é"} and "note" in got.log


@pytest.mark.parametrize(
    "body",
    [
        "import os; return open(os.path.join(os.environ.get('LOCALAPPDATA', 'C:/Windows'), 'win.ini')).read()",
        "return open('C:/Windows/win.ini').read()",
        "import os; return os.listdir('C:/')",
        "open(__file__, 'a').write('x')",
        "import socket; socket.create_connection(('1.1.1.1', 443))",
        "import urllib.request; urllib.request.urlopen('https://example.com')",
        "import subprocess; subprocess.run(['cmd', '/c', 'echo hi'])",
        "import os; os.system('echo hi')",
    ],
)
def test_reaching_outside_is_refused(body):
    with pytest.raises(host.PluginError, match="Plugins|not allowed|cannot"):
        run(add(f"def go(ctx, event):\n    {body}\n"))


def test_the_app_environment_and_modules_are_out_of_reach(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-hidden")
    plugin = add(
        "def go(ctx, event):\n    import os\n    try:\n        import app.security\n        found = True\n"
        "    except ImportError:\n        found = False\n    return {'data': [dict(os.environ), found]}\n"
    )
    env, found = run(plugin).value["data"]
    assert "nvapi-hidden" not in json.dumps(env) and not found and "CAREER_AGENT_DATA" not in env


def test_files_can_be_kept_in_the_own_folder():
    plugin = add(
        "def go(ctx, event):\n    f = ctx.folder / 'seen.txt'\n    old = f.read_text() if f.exists() else ''\n"
        "    f.write_text(old + 'x')\n    return {'message': f.read_text()}\n"
    )
    before = len(run(plugin).value["message"])
    assert len(run(plugin).value["message"]) == before + 1


def test_a_plugin_that_hangs_is_stopped():
    started = time.monotonic()
    with pytest.raises(host.PluginError, match="longer than 2 seconds"):
        run(add("def go(ctx, event):\n    while True: pass\n"), timeout=2)
    assert time.monotonic() - started < 8


def test_waiting_for_the_model_does_not_use_up_the_time(fake_llm):
    def slow(prompt):
        time.sleep(2.5)
        return {"summary": "s"}

    code = "def go(ctx, event):\n    ctx.ai('Sum up', 'text', {'summary': 'text'})\n    if event.get('hang'):\n        while True: pass\n    return {'message': 'ok'}\n"
    plugin = add(code, access={"ai": True})

    def llm():
        return fake_llm({"PluginAnswer": slow}).client

    assert run(plugin, {"inputs": {}}, llm=llm, timeout=2).value == {"message": "ok"}
    with pytest.raises(host.PluginError, match="longer than 2 seconds"):
        run(plugin, {"hang": True}, llm=llm, timeout=2)


def test_errors_reach_the_user_without_secrets():
    plugin = add(
        "def go(ctx, event):\n    print('using', ctx.settings['token'])\n    ctx.fail('The service is closed.')\n",
        settings=[{"key": "token", "label": "Token", "secret": True}],
    )
    with pytest.raises(host.PluginError, match="The service is closed") as err:
        run(plugin, settings={"token": "tok-123456"})
    assert "tok-123456" not in err.value.log and "[hidden]" in err.value.log


WEB = "def go(ctx, event):\n    r = ctx.http.get(event['url'], headers={'Authorization': 'Bearer k'})\n    return {'message': r.text}\n"


def test_web_requests_stay_on_the_access_list():
    seen = []

    def reply(request):
        seen.append((request.url.host, request.headers.get("authorization")))
        if request.url.path == "/away":
            return httpx.Response(302, headers={"location": "https://other.example/"})
        if request.url.path == "/next":
            return httpx.Response(302, headers={"location": "https://b.api.example/x"})
        return httpx.Response(200, text="fine")

    web = httpx.MockTransport(reply)
    plugin = add(WEB, access={"hosts": ["api.example", "*.api.example", "linkedin.com"]}, connection={"function": "go"})
    assert run(plugin, {"url": "https://api.example/a"}, transport=web).value["message"] == "fine"
    for bad in (
        "https://other.example/",
        "http://api.example/",
        "https://api.example:8443/",
        "https://evilapi.example/",
        "https://api.example@other.example/",
        "https://api.example/away",
        "http://127.0.0.1:8000/api/jobs",
    ):
        with pytest.raises(host.PluginError, match="access list|not valid"):
            run(plugin, {"url": bad}, transport=web)
    with pytest.raises(host.PluginError, match="does not allow automated access"):
        run(plugin, {"url": "https://linkedin.com/jobs"}, transport=web)
    seen.clear()
    run(plugin, {"url": "https://api.example/next"}, transport=web)
    assert seen == [("api.example", "Bearer k"), ("b.api.example", None)]  # the key does not follow a redirect


def test_ai_needs_permission(fake_llm):
    code = "def go(ctx, event):\n    return {'data': ctx.ai('Sum up', 'text', {'summary': 'text', 'steps': 'list'})}\n"
    answer = {"summary": "s", "steps": ["a"]}

    def llm():
        return fake_llm({"PluginAnswer": answer}).client

    with pytest.raises(host.PluginError, match="may not use the AI model"):
        run(add(code), llm=llm)
    assert run(add(code, access={"ai": True}), llm=llm).value["data"] == answer


# --- plugin job sources ----------------------------------------------------------------------
RSS = """<?xml version="1.0"?><rss version="2.0" xmlns:job="https://x.example/job"><channel><title>Jobs</title>
<item><title>Backend Engineer</title><job:company>Acme</job:company><link>https://b.example/1</link>
<description>&lt;p&gt;Python and Django&lt;/p&gt;</description><pubDate>Mon, 21 Dec 2026 06:00:00 +0000</pubDate></item>
<item><title>Data Engineer at Bolt Labs</title><link>https://b.example/2</link></item>
<item><title>No company here</title><link>https://b.example/3</link></item></channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>QA Lead at Cirrus</title><link href="https://c.example/9"/>
<published>2026-12-20T10:00:00Z</published><summary>Testing</summary></entry></feed>"""
FEED_JSON = json.dumps({"items": [{"title": "Dev", "company": {"name": "Dune"}, "url": "https://d.example/1"}]})


def _feed(text):
    p = load(store.INCLUDED / "job-feed", True)
    web = httpx.MockTransport(lambda r: httpx.Response(200, text=text))
    return host.call(p, "search", {}, {"url": "https://b.example/rss"}, user_id=1, transport=web)


def test_the_feed_plugin_reads_rss_atom_and_json():
    got = _feed(RSS)
    assert [(j["title"], j["company"]) for j in got.value] == [
        ("Backend Engineer", "Acme"),
        ("Data Engineer", "Bolt Labs"),
    ]
    assert got.value[0]["posted_at"].startswith("2026-12-21T06:00") and got.value[1]["posted_at"] is None
    assert "1 entries were skipped" in got.log
    [atom] = _feed(ATOM).value
    assert (atom["title"], atom["company"], atom["url"]) == ("QA Lead", "Cirrus", "https://c.example/9")
    assert _feed(FEED_JSON).value[0]["company"] == "Dune"
    with pytest.raises(host.PluginError, match="does not return a feed"):
        _feed("<html><p>hi")


def test_plugin_jobs_join_the_search_and_bad_ones_are_dropped(user):
    code = (
        "def search(ctx, query):\n    assert query['max_age_days'] == 1\n    return [\n"
        "        {'title': query['titles'][0], 'company': 'Acme', 'url': 'https://a.example/1', 'description': '<b>Hi</b>', 'posted_at': '2026-12-21'},\n"
        "        {'title': 'X', 'company': 'Y', 'url': 'javascript:alert(1)'},\n        {'title': 'No company'},\n    ]\n"
    )
    plugin = add(code, actions=[], sources=[{"id": "all", "label": "Demo jobs", "function": "search"}])
    with session_scope() as db:
        assert sources.for_user(db, user) == []  # off until turned on
        store.turn_on(db, user, plugin, plugin.digest)
    with SessionLocal() as db:
        [src] = sources.for_user(db, user)
    ctx = SearchContext(None, SearchPlan(["Backend Engineer"], []), {"max_age_days": 1}, {})
    [job] = src.search(ctx)
    assert src.key == "plugin:demo:all" and (job.title, job.description) == ("Backend Engineer", "Hi")
    assert job.posted_at.year == 2026


# --- bundled plugins -------------------------------------------------------------------------
def test_everything_that_comes_with_the_app_is_valid_and_off(signed_in, user):
    got = signed_in.get("/api/plugins").json()
    assert {p["id"] for p in got["plugins"]} == {"apify", "webhook", "job-feed", "interview-prep"} and got[
        "broken"
    ] == []
    assert all(p["status"] == "off" and p["included"] and p["needs_connection"] for p in got["plugins"])
    for p in got["plugins"]:
        for w in p["workflows"]:
            assert automation.clean_steps(w["steps"], w["trigger"])


@pytest.mark.parametrize(("style", "key"), [("JSON", "title"), ("Slack", "text"), ("Discord", "content")])
def test_the_webhook_sends_each_format(user, make_job, style, key):
    sent = []

    def reply(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, text="ok")

    with SessionLocal() as db:
        facts = automation.job_facts(db.get(Job, make_job(user)))
    event = {"job": facts, "inputs": {"note": "Look"}, "trigger": "manual"}
    settings = {"url": "https://hooks.example/T/1", "format": style}
    p = load(store.INCLUDED / "webhook", True)
    host.call(p, "send", event, settings, user_id=1, transport=httpx.MockTransport(reply))
    assert "Backend Engineer" in sent[0][key] and "Look" in json.dumps(sent[0])


def test_the_interview_sheet_uses_job_and_resume(candidate, make_job, fake_llm, profile):
    answer = {"questions": ["Q1"], "examples": ["E1"], "gaps": [], "to_ask": ["A1"]}
    llm = fake_llm({"PluginAnswer": answer})
    with SessionLocal() as db:
        facts = automation.job_facts(db.get(Job, make_job(candidate)))
    event = {"job": facts, "inputs": {"round": "Technical"}, "profile": {"text": profile.brief()}}
    p = load(store.INCLUDED / "interview-prep", True)
    got = host.call(p, "sheet", event, {}, user_id=1, llm=lambda: llm.client).value
    assert "Q1" in got["text"] and "Gaps" not in got["text"]
    prompt = llm.calls[0][1]
    assert "Kubernetes" in prompt and "parcel booking" in prompt and "asha.example@example.com" not in prompt


# --- connecting ------------------------------------------------------------------------------
LOGIN = (
    "def check(ctx, info):\n"
    "    me = ctx.http.get('https://api.example/me', headers={'Authorization': 'Bearer ' + ctx.settings['token']})\n"
    "    if me.status == 401:\n"
    "        ctx.fail('The token was refused.')\n"
    "    return 'Signed in as ' + me.json()['name']\n" + CODE
)
SERVICE = {
    "settings": [{"key": "token", "label": "Token", "secret": True, "required": True}],
    "access": {"hosts": ["api.example"]},
    "connection": {"function": "check"},
}


@pytest.fixture
def service(monkeypatch):
    """api.example accepts the token "good"."""

    def reply(request):
        if request.headers.get("authorization") == "Bearer good":
            return httpx.Response(200, json={"name": "Asha"})
        return httpx.Response(401, json={"error": "bad token"})

    monkeypatch.setattr(host, "call", partial(host.call, transport=httpx.MockTransport(reply)))


def test_a_plugin_runs_only_once_it_has_connected(signed_in, user, make_job, service):
    p, url = add(LOGIN, **SERVICE), "/api/plugins/demo"
    first = signed_in.post(f"{url}/enable", json={"digest": p.digest}).json()
    assert first["status"] == "off" and first["connection"] == {
        "ok": False,
        "message": "Fill in Token first.",
        "at": ANY,
    }
    wrong = signed_in.post(f"{url}/enable", json={"digest": p.digest, "settings": {"token": "bad-token-1"}})
    assert wrong.json()["status"] == "off" and wrong.json()["connection"]["message"] == "The token was refused."
    assert wrong.json()["settings"][0]["set"] and "bad-token-1" not in wrong.text  # kept for the next try
    with SessionLocal() as db:
        assert store.running(db, user) == [] and sources.for_user(db, user) == []
    on = signed_in.post(f"{url}/enable", json={"digest": p.digest, "settings": {"token": "good"}}).json()
    assert on["status"] == "on" and on["connection"] == {"ok": True, "message": "Signed in as Asha", "at": ANY}
    assert "demo.go" in [a["key"] for a in signed_in.get("/api/plugins").json()["actions"]]

    # New settings that do not work stop it until it connects again.
    broken = signed_in.put(f"{url}/settings", json={"values": {"token": "bad-token-2"}}).json()
    assert broken["status"] == "connect" and broken["connection"]["message"] == "The token was refused."
    r = signed_in.post("/api/actions/run", json={"action": "demo.go", "job_id": make_job(user)})
    assert r.status_code == 422 and "not connected" in r.json()["detail"]
    assert "demo.go" not in [a["key"] for a in signed_in.get("/api/plugins").json()["actions"]]
    assert signed_in.put(f"{url}/settings", json={"values": {"token": "good"}}).json()["status"] == "on"
    assert signed_in.post(f"{url}/connect").json()["status"] == "on"

    off = signed_in.post(f"{url}/disable").json()
    assert off["status"] == "off" and off["connection"] is None
    assert signed_in.post(f"{url}/connect").status_code == 409
    activity = signed_in.get("/api/activity")
    assert {"plugin.connection_failed", "plugin.connected", "plugin.on"} <= {
        a["action"] for a in activity.json()["audit"]
    }
    assert "bad-token" not in activity.text


def test_a_changed_plugin_needs_a_new_yes_and_a_new_connection(user, service):
    p = add(LOGIN, **SERVICE)
    with session_scope() as db:
        store.save_settings(db, user, p, {"token": "good"})
        assert store.turn_on(db, user, p, p.digest)["ok"]
    newer = add(LOGIN + "# changed\n", **SERVICE)
    with session_scope() as db:
        assert store.status(db, user, newer) == "changed"
        assert store.turn_on(db, user, newer, newer.digest)["ok"] and store.status(db, user, newer) == "on"


def test_a_failed_connection_never_shows_the_secret(user, service):
    code = "def check(ctx, info):\n    ctx.fail('Refused ' + ctx.settings['token'])\n" + CODE
    p = add(code, **SERVICE)
    with session_scope() as db:
        store.save_settings(db, user, p, {"token": "s3cret-value"})
        result = store.turn_on(db, user, p, p.digest)
    assert result["message"] == "Refused [hidden]" and not result["ok"]


def test_a_plugin_that_uses_the_ai_model_checks_it_first(user, fake_llm):
    p = add(access={"ai": True})
    with session_scope() as db:
        result = store.turn_on(db, user, p, p.digest, None)
        assert not result["ok"] and "NVIDIA API key" in result["message"] and store.status(db, user, p) == "off"
        llm = fake_llm({"Ping": {"ok": True}})
        assert store.turn_on(db, user, p, p.digest, lambda: llm.client)["ok"] and store.status(db, user, p) == "on"
    assert llm.calls and llm.calls[0][0] == "Ping"


def test_the_feed_and_webhook_check_their_address():
    feed = load(store.INCLUDED / "job-feed", True)
    web = httpx.MockTransport(lambda r: httpx.Response(200, text=RSS))
    got = host.call(feed, "check", {}, {"url": "https://b.example/rss"}, user_id=1, transport=web).value
    assert got == "The feed answers and lists 3 entries."
    gone = httpx.MockTransport(lambda r: httpx.Response(404, text="no"))
    with pytest.raises(host.PluginError, match="no feed at this address"):
        host.call(feed, "check", {}, {"url": "https://b.example/rss"}, user_id=1, transport=gone)

    sent = []
    hook = load(store.INCLUDED / "webhook", True)
    took = httpx.MockTransport(lambda r: sent.append(json.loads(r.content)) or httpx.Response(200, text="ok"))
    for style, key in (("JSON", "message"), ("Slack", "text"), ("Discord", "content")):
        host.call(hook, "check", {}, {"url": "https://hooks.example/T/1", "format": style}, user_id=1, transport=took)
        assert "Career Agent is connected" in sent[-1][key]
    with pytest.raises(host.PluginError, match="refused the test message"):
        host.call(hook, "check", {}, {"url": "https://hooks.example/T/1", "format": "JSON"}, user_id=1, transport=gone)


# --- Apify -----------------------------------------------------------------------------------
# Apify is paid per run, so since 2026-12-28 the plugin reads LinkedIn jobs only, and only with the user's opt-in.
ITEMS = [
    {
        "positionName": "Backend Engineer",
        "company": "Acme",
        "url": "https://www.linkedin.com/jobs/view/1",
        "description": "<p>Python and Django</p>",
        "location": "Pune",
        "postedAt": "2026-12-20",
    },
    {"title": "Data Engineer", "companyName": {"name": "Bolt"}, "jobUrl": "https://in.linkedin.com/jobs/view/2", "isRemote": True},
    {"title": "From a career site", "company": "X", "url": "https://acme.example/jobs/3"},
    {"title": "No company", "url": "https://www.linkedin.com/jobs/view/4"},
]  # fmt: skip
LINKEDIN_ACTOR = {"id": "A1", "username": "asha", "name": "linkedin-jobs", "title": "My LinkedIn job finder"}
CAREERS_ACTOR = {"id": "C1", "username": "asha", "name": "career-sites", "title": "Career site jobs"}


class FakeApify:
    """Apify's API as far as the plugin uses it. The token "good" works."""

    def __init__(self, runs=True, lists=True, items=ITEMS):
        self.runs, self.lists, self.items, self.seen = runs, lists, items, []
        self.records = {
            "acts/asha~linkedin-jobs": LINKEDIN_ACTOR,
            "acts/A1": LINKEDIN_ACTOR,
            "acts/asha~career-sites": CAREERS_ACTOR,
            "acts/C1": CAREERS_ACTOR,
            "actor-tasks/T9": {"id": "T9", "name": "daily", "actId": "L1"},
            "acts/L1": {"id": "L1", "username": "someone", "name": "linkedin-jobs-scraper"},
            "actor-tasks/asha~daily": {"id": "T2", "username": "asha", "name": "daily", "actId": "A1"},
            "actor-tasks/T2": {"id": "T2", "username": "asha", "name": "daily", "actId": "A1"},
        }
        self.listed = {
            "acts": [
                LINKEDIN_ACTOR,
                {"id": "L1", "username": "someone", "name": "linkedin-jobs-scraper"},
                CAREERS_ACTOR,
                {"id": "L2", "username": "other", "name": "jobs", "title": "Indeed Jobs Scraper"},
            ],
            "actor-tasks": [{"id": "T2", "username": "asha", "name": "daily", "actName": "linkedin-jobs"}],
        }

    def __call__(self, r: httpx.Request) -> httpx.Response:
        path, query = r.url.path.removeprefix("/v2/"), dict(r.url.params)
        self.seen.append((r.method, path, query))
        if r.headers.get("authorization") != "Bearer good":
            return httpx.Response(401, json={"error": {"type": "token-not-valid", "message": "Invalid token"}})
        if path == "users/me":
            return httpx.Response(200, json={"data": {"id": "U1", "username": "asha"}})
        if path in self.records:
            return httpx.Response(200, json={"data": self.records[path]})
        if path in self.listed and r.method == "GET":
            return httpx.Response(200, json={"data": {"items": self.listed[path] if self.lists else []}})
        if path.endswith("/runs/last") and self.runs and query == {"status": "SUCCEEDED"}:
            return httpx.Response(200, json={"data": {"defaultDatasetId": "D1", "finishedAt": "2026-12-21T05:00:00Z"}})
        if path == "datasets/D1":
            return httpx.Response(200, json={"data": {"itemCount": len(self.items)}})
        if path == "datasets/D1/items":
            start = int(query["offset"])
            return httpx.Response(200, json=self.items[start : start + int(query["limit"])])
        if r.method == "POST" and path.endswith("/runs"):
            return httpx.Response(201, json={"data": {"id": "R2"}})
        return httpx.Response(404, json={"error": {"type": "record-not-found"}})


def apify(function, settings, api=None):
    plugin = load(store.INCLUDED / "apify", True)
    values = {"token": "good", "source": "asha/linkedin-jobs", "max_items": 200, "start": False, "linkedin": True}
    return host.call(
        plugin, function, {}, values | settings, user_id=1, transport=httpx.MockTransport(api or FakeApify())
    )


@pytest.mark.parametrize(
    "source",
    [
        "asha/linkedin-jobs",
        "asha~linkedin-jobs",
        "A1",
        "https://apify.com/asha/linkedin-jobs",
        "https://console.apify.com/actors/A1/input",
    ],
)
def test_apify_signs_in_and_finds_the_actor(source):
    said = apify("check", {"source": source}).value
    assert said == (
        "Signed in to Apify as asha. The latest finished run of My LinkedIn job finder, on 2026-12-21, found 4 items."
    )


@pytest.mark.parametrize(
    ("settings", "words"),
    [
        ({"token": "wrong"}, "did not accept the API token"),
        ({"source": "asha/missing"}, "has no Actor or task"),
        ({"source": "asha/career-sites"}, "does not collect LinkedIn jobs. Career Agent uses Apify only for LinkedIn"),
        ({"source": "T9", "linkedin": False}, "Turn on “Allow Actors that collect from LinkedIn”"),
    ],
)
def test_apify_explains_what_is_wrong(settings, words):
    with pytest.raises(host.PluginError, match=words):
        apify("check", settings)


def test_apify_lists_the_linkedin_actors_the_token_can_open_when_the_name_is_wrong():
    with pytest.raises(host.PluginError) as e:
        apify("check", {"source": "8g85VvTc8VFiIZI5t"})
    assert str(e.value).endswith(
        "Enter one of these: asha/daily (a task), asha/linkedin-jobs, someone/linkedin-jobs-scraper. Or choose a "
        "LinkedIn jobs Actor in Apify Store that needs no LinkedIn sign-in, run it once, then enter its name here."
    )  # never the career-site or Indeed Actors
    with pytest.raises(host.PluginError, match="has no LinkedIn Actors or tasks yet"):
        apify("check", {"source": "Job Search"}, FakeApify(lists=False))
    with pytest.raises(host.PluginError) as e:
        apify("check", {"source": "8g85VvTc8VFiIZI5t", "linkedin": False})
    assert "Turn on “Allow Actors that collect from LinkedIn”" in str(e.value) and "asha/" not in str(e.value)
    for source in ("asha/daily", "Daily"):  # as suggested, and as Apify Console shows it
        said = apify("check", {"source": source}).value
        assert said.endswith("The latest finished run of daily, on 2026-12-21, found 4 items.")
    said = apify("check", {"source": "my linkedin job finder"}).value
    assert said.endswith("of My LinkedIn job finder, on 2026-12-21, found 4 items.")


def test_apify_without_a_finished_run_connects_but_says_so():
    said = apify("check", {}, FakeApify(runs=False)).value
    assert "has not finished a run yet" in said and "Run it once in Apify Console" in said


def test_apify_jobs_join_the_search(user, monkeypatch):
    api = FakeApify()
    got = apify("search", {"start": True}, api)
    titles = [(j["title"], j["company"]) for j in got.value]
    assert titles == [("Backend Engineer", "Acme"), ("Data Engineer", "Bolt")] and got.value[1]["remote"] is True
    assert "1 items had no title" in got.log and "1 items were not LinkedIn jobs" in got.log
    assert "Started a new run" in got.log
    assert ("POST", "acts/A1/runs", {"maxItems": "200"}) in api.seen and all(
        q.get("token") is None for _, _, q in api.seen
    )
    one = FakeApify()
    apify("search", {"max_items": 1, "start": True}, one)
    assert [q["limit"] for _, p, q in one.seen if p.endswith("/items")] == ["1"]
    assert [q for m, _, q in one.seen if m == "POST"] == [{"maxItems": "1"}]  # charged for no more than it reads

    # Through the app's own job source, as a search runs it.
    monkeypatch.setattr(host, "call", partial(host.call, transport=httpx.MockTransport(FakeApify())))
    p = load(store.INCLUDED / "apify", True)
    ctx = SearchContext(None, SearchPlan(["Backend Engineer"], []), {"max_age_days": 1}, {})
    settings = {"token": "good", "source": "A1", "linkedin": True}
    jobs = sources._search(p, p.manifest.sources[0], settings, user, "", ctx)
    assert [(j.source, j.title, j.description, j.posted_at.day) for j in jobs[:1]] == [
        ("Apify", "Backend Engineer", "Python and Django", 20)
    ]


# What godata/linkedin-jobs-scraper returns, as seen in a real run's dataset.
LINKEDIN = {
    "title": "MERN Stack Developer",
    "companyName": "Kite Labs",
    "companyUrl": "https://in.linkedin.com/company/kite-labs",
    "location": "Indore, Madhya Pradesh, India",
    "postedDate": "2026-12-23",
    "postedAtTimestamp": "2026-12-23T09:15:00+00:00",
    "salary": {"min": 600000, "max": 900000, "currency": "INR", "period": "YEAR", "text": "₹6L - ₹9L/yr"},
    "descriptionText": "React, Node.js and MongoDB",
    "jobUrl": "https://www.linkedin.com/jobs/view/4511111111",
    "isRemote": False,
}
CAREER_SITE = {  # what a career-site Actor returns: free to read directly, so not bought through Apify
    "title": "QA Engineer",
    "companyName": "Fabrikam",
    "jobUrl": "https://boards.greenhouse.io/fabrikam/jobs/9",
    "postedAt": "2026-12-17",
}


def test_apify_reads_only_linkedin_jobs_and_only_when_the_user_allows_them():
    indeed = {"title": "On Indeed", "company": "Y", "url": "https://in.indeed.com/viewjob?jk=1"}
    got = apify("search", {"source": "T9"}, FakeApify(items=[LINKEDIN, indeed, CAREER_SITE]))
    assert [j["title"] for j in got.value] == ["MERN Stack Developer"]
    assert "2 items were not LinkedIn jobs" in got.log
    job = got.value[0]
    assert (job["posted_at"], job["salary"], job["location"]) == (
        "2026-12-23T09:15:00+00:00",
        "₹6L - ₹9L/yr",
        "Indore, Madhya Pradesh, India",
    )
    with pytest.raises(host.PluginError, match="Allow Actors that collect from LinkedIn"):
        apify("search", {"source": "T9", "linkedin": False}, FakeApify(items=[LINKEDIN]))
    with pytest.raises(host.PluginError, match="does not collect LinkedIn jobs"):
        apify("search", {"source": "C1"}, FakeApify(items=[CAREER_SITE]))


def test_apify_keeps_the_jobs_it_read_when_a_new_run_is_refused():
    class NoCredits(FakeApify):
        def __call__(self, r):
            if r.method == "POST":
                return httpx.Response(402, json={"error": {"message": "You have reached your monthly usage limit."}})
            return super().__call__(r)

    got = apify("search", {"start": True}, NoCredits())
    assert len(got.value) == 2
    assert "Apify did not start a new run: You have reached your monthly usage limit." in got.log


# --- workflows -------------------------------------------------------------------------------
def enabled(db, user, **kw):
    plugin = add(**kw)
    store.turn_on(db, user, plugin, plugin.digest)


def workflow(db, user, steps, trigger="job.shortlisted", **conditions):
    db.add(
        Automation(
            user_id=user,
            name="Test",
            trigger=trigger,
            conditions=conditions,
            steps=automation.clean_steps(steps, trigger),
        )
    )
    db.flush()


def runs() -> list[AutomationRun]:
    with SessionLocal() as db:
        return list(db.scalars(select(AutomationRun).order_by(AutomationRun.id)))


def work() -> None:
    for r in runs():
        if r.state == "queued":
            automation.execute(r.id)


def test_a_workflow_runs_once_per_job_and_passes_results_on(user, make_job):
    code = "def go(ctx, event):\n    return {'message': str([p['message'] for p in event['previous']]) + event['job']['title']}\n"
    job_id = make_job(user, status="new")
    with session_scope() as db:
        enabled(db, user, code=code)
        workflow(db, user, [{"action": "demo.go"}, {"action": "demo.go"}], min_match=70)
        workflow(db, user, [{"action": "demo.go"}], min_match=90)
        workflow(db, user, [{"action": "demo.go"}], title_words=["designer"])
        for status in ("shortlisted", "saved", "shortlisted"):
            set_status(db, db.get(Job, job_id), status, "agent")
    work()
    [r] = runs()
    assert r.state == "done" and r.steps[1]["message"] == "['[]Backend Engineer']Backend Engineer"


def test_an_action_that_reaches_people_always_waits_for_the_user(signed_in, user, make_job):
    reaches = [SPEC["actions"][0] | {"reaches_people": True}]
    job_id = make_job(user, status="pending")
    with session_scope() as db:
        enabled(db, user, actions=reaches)
        # The user did not tick "ask first", and it asks all the same.
        workflow(db, user, [{"action": "demo.go", "ask_first": False}], "application.submitted")
        set_status(db, db.get(Job, job_id), "applied", "user")
    [r] = runs()
    for _ in range(100):  # the app's own worker picks it up
        if (r := runs()[0]).state == "waiting":
            break
        time.sleep(0.1)
    assert r.state == "waiting" and r.steps[0]["state"] == "asking"
    assert signed_in.get("/api/dashboard").json()["waiting_steps"] == 1
    [step] = signed_in.get("/api/approvals").json()["steps"]
    assert signed_in.post(f"/api/workflow-runs/{step['id']}/decision", json={"choice": "approve"}).status_code == 200
    for _ in range(100):
        if (r := runs()[0]).state == "done":
            break
        time.sleep(0.1)
    assert r.state == "done" and r.steps[0]["message"].startswith("hello")
    assert signed_in.post(f"/api/workflow-runs/{r.id}/decision", json={"choice": "approve"}).status_code == 409


def test_an_action_that_starts_reaching_people_later_is_held(user, make_job):
    job_id = make_job(user)
    with session_scope() as db:
        enabled(db, user)
        workflow(db, user, [{"action": "demo.go"}])
        enabled(db, user, actions=[SPEC["actions"][0] | {"reaches_people": True}])
        emit(db, user, "job.shortlisted", db.get(Job, job_id))
    work()
    assert runs()[0].state == "failed" and "approval first" in runs()[0].error


def test_declined_failed_and_retried(user, make_job):
    code = (
        "def go(ctx, event):\n    f = ctx.folder / 'tries'\n    n = int(f.read_text()) if f.exists() else 0\n"
        "    f.write_text(str(n + 1))\n    if n == 0: ctx.fail('Service is down')\n    return {'message': 'ok'}\n"
    )
    shutil.rmtree(host.data_folder(user, "demo"), ignore_errors=True)
    job_id = make_job(user)
    with session_scope() as db:
        enabled(db, user, code=code)
        workflow(db, user, [{"action": "demo.go"}])
        workflow(db, user, [{"action": "core.set-status", "inputs": {"status": "Saved"}, "ask_first": True}])
        emit(db, user, "job.shortlisted", db.get(Job, job_id))
    work()
    failed, asking = runs()
    assert failed.state == "failed" and failed.error == "Service is down" and asking.state == "waiting"
    with SessionLocal() as db:
        automation.decide(db, db.get(AutomationRun, failed.id), "retry")
        automation.decide(db, db.get(AutomationRun, asking.id), "decline")
        with pytest.raises(PluginProblem):
            automation.decide(db, db.get(AutomationRun, asking.id), "approve")
    work()
    assert [r.state for r in runs()] == ["done", "declined"]
    with SessionLocal() as db:
        assert db.scalar(select(Job)).status == "shortlisted"


def test_built_in_actions_keep_the_users_choices(user, make_job):
    new, applied = make_job(user, status="new"), make_job(user, status="applied")
    steps = [{"action": "core.set-status", "inputs": {"status": "Not interested"}}]
    with session_scope() as db:
        workflow(db, user, steps, "job.found")
        for i in (new, applied):
            emit(db, user, "job.found", db.get(Job, i))
    work()
    with SessionLocal() as db:
        assert db.get(Job, new).status == "dismissed" and db.get(Job, applied).status == "applied"
    with pytest.raises(PluginProblem, match="must be one of"):
        automation.clean_steps([{"action": "core.set-status", "inputs": {"status": "Applied"}}])
    with pytest.raises(PluginProblem, match="works on one job"):
        automation.clean_steps(steps, "search.finished")


def test_a_restart_never_repeats_a_step_by_itself(user, make_job):
    job_id = make_job(user)
    with session_scope() as db:
        enabled(db, user)
        workflow(db, user, [{"action": "demo.go"}])
        emit(db, user, "job.shortlisted", db.get(Job, job_id))
        r = db.scalar(select(AutomationRun))
        r.state, r.steps = "running", [{**r.steps[0], "state": "running"}]
    automation.recover()
    work()
    assert runs()[0].state == "failed" and "Check whether it already happened" in runs()[0].error


def test_running_an_action_from_a_job(signed_in, user, make_job):
    p = add()
    signed_in.post("/api/plugins/demo/enable", json={"digest": p.digest})
    assert "demo.go" in [a["key"] for a in signed_in.get("/api/plugins").json()["actions"]]
    assert signed_in.post("/api/actions/run", json={"action": "demo.go"}).status_code == 422  # which job?
    job_id = make_job(user)
    r = signed_in.post("/api/actions/run", json={"action": "demo.go", "job_id": job_id, "inputs": {"word": "you"}})
    assert r.status_code == 200
    for _ in range(100):
        [seen] = signed_in.get(f"/api/workflow-runs?job_id={job_id}").json()
        if seen["state"] == "done":
            break
        time.sleep(0.1)
    assert seen["state"] == "done" and seen["steps"][0]["message"] == "hello you"


def test_workflows_can_be_edited_and_deleted(signed_in, user):
    body = {
        "name": "Mine",
        "trigger": "job.scored",
        "min_match": 80,
        "steps": [{"action": "core.set-status", "inputs": {"status": "Saved"}}],
    }
    made = signed_in.post("/api/workflows", json=body).json()
    assert made["steps"][0]["label"] == "Change the job's status" and made["min_match"] == 80
    off = signed_in.put(f"/api/workflows/{made['id']}", json=body | {"enabled": False}).json()
    assert off["enabled"] is False
    assert signed_in.post("/api/workflows", json=body | {"steps": [{"action": "nope.x"}]}).status_code == 422
    assert signed_in.post("/api/workflows", json=body | {"trigger": "job.exploded"}).status_code == 422
    assert signed_in.post(f"/api/workflows/{made['id']}/run", json={}).status_code == 422
    assert signed_in.delete(f"/api/workflows/{made['id']}").json() == {"ok": True}
    assert signed_in.get("/api/workflows").json() == []


def test_two_workers_never_run_the_same_step_twice(user, make_job):
    code = "import time\ndef go(ctx, event):\n    f = ctx.folder / 'n'\n    f.write_text((f.read_text() if f.exists() else '') + 'x')\n    time.sleep(0.3)\n    return {'message': f.read_text()}\n"
    shutil.rmtree(host.data_folder(user, "demo"), ignore_errors=True)
    job_id = make_job(user)
    with session_scope() as db:
        enabled(db, user, code=code)
        workflow(db, user, [{"action": "demo.go"}])
        emit(db, user, "job.shortlisted", db.get(Job, job_id))
    [r] = runs()
    pair = [threading.Thread(target=automation.execute, args=(r.id,)) for _ in range(2)]
    [t.start() for t in pair]
    [t.join() for t in pair]
    assert runs()[0].state == "done" and runs()[0].steps[0]["message"] == "x"
