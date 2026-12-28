"""Keys and passwords come from backend/.env and never reach the source, the browser or the logs."""

from __future__ import annotations

import logging
import re
import sys

import pytest
from sqlalchemy import select

from app import config
from app.config import PRIVATE, PROJECT_ROOT, Settings, get_settings
from app.db import SessionLocal, session_scope
from app.main import _Redacted
from app.models import Resume
from app.mongo import __main__ as mongo_cli
from app.security import get_secret, put_secret, redact

EXAMPLE = PROJECT_ROOT / "backend" / ".env.example"
SKIP = {"node_modules", "__pycache__", ".ruff_cache", ".pytest_cache", ".git"}
REAL_KEY = re.compile(
    r"nvapi-[\w-]{40,}|\b(?:al|pa)-[\w-]{40,}|GOCSPX-[\w-]{20,}|\bAIza[\w-]{30,}|\bya29\.[\w-]{20,}|\bAKIA[0-9A-Z]{16}\b"
    r"|\bsk-[\w-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY"
)


@pytest.fixture
def marked(monkeypatch) -> dict[str, str]:
    """Every private setting holds a value that is easy to recognise."""
    values = {n: f"marker-{n}-7f3a" for n in PRIVATE if n not in ("database_url", "mongodb_uri")}
    for name, value in values.items():
        monkeypatch.setattr(get_settings(), name, value)
    return values


def test_the_tests_do_not_use_the_real_file():
    assert PROJECT_ROOT not in config.ENV_FILE.parents
    assert get_settings().nvidia_api_key == "test-key-not-real" and not get_settings().mongodb_uri


def test_settings_come_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY")
    file = tmp_path / ".env"
    file.write_text(
        "NVIDIA_API_KEY=from-the-file\nMONGODB_URI='mongodb://me:p%40ss@h/?a=1&b=2'\nMODEL_FAST=\n",
        encoding="utf-8-sig",
    )
    s = Settings(_env_file=file)
    assert s.nvidia_api_key == "from-the-file" and s.mongodb_uri == "mongodb://me:p%40ss@h/?a=1&b=2"
    assert s.model_fast  # a blank line keeps the default
    monkeypatch.setenv("NVIDIA_API_KEY", "from-windows")
    assert Settings(_env_file=file).nvidia_api_key == "from-windows"


def test_the_example_lists_every_setting_and_holds_no_values(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY")
    text = EXAMPLE.read_text(encoding="utf-8")
    listed = {n.lower() for n in re.findall(r"^(?:# )?([A-Z][A-Z_]+)=", text, re.M)}
    assert listed == set(Settings.model_fields)
    s = Settings(_env_file=EXAMPLE)
    assert [n for n in PRIVATE if getattr(s, n)] == [], "a placeholder counts as not set"


def test_every_private_setting_is_marked():
    looks_private = {n for n in Settings.model_fields if re.search(r"key$|secret$|_uri$|_id$|password|token$", n)}
    assert looks_private <= set(PRIVATE)


def test_git_ignores_env_files_but_not_the_example():
    lines = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {".env", ".env.*", "*.env"} <= set(lines)
    assert lines.index("!.env.example") > max(lines.index(x) for x in (".env", ".env.*", "*.env"))


def test_no_key_is_written_in_the_project():
    found = []
    for path in PROJECT_ROOT.rglob("*"):
        if SKIP & set(path.parts) or not path.is_file() or path.stat().st_size > 5_000_000:
            continue
        if path == PROJECT_ROOT / "backend" / ".env":
            continue  # the one place for them
        if REAL_KEY.search(path.read_text(encoding="utf-8", errors="ignore")):
            found.append(str(path.relative_to(PROJECT_ROOT)))
    assert found == []


def test_the_dashboard_reads_no_environment():
    for path in (PROJECT_ROOT / "frontend" / "src").rglob("*.ts*"):
        assert not re.search(r"import\.meta\.env|process\.env", path.read_text(encoding="utf-8")), path.name


def test_no_api_answer_holds_a_private_value(signed_in, marked, user, tmp_path):
    (tmp_path / "asha.docx").write_bytes(b"resume")
    with session_scope() as db:
        db.scalars(select(Resume)).one().path = str(tmp_path / "asha.docx")
        put_secret(db, user, "jooble_api_key", "marker-saved-in-settings-7f3a")
    paths = [p for p, ops in signed_in.app.openapi()["paths"].items() if "get" in ops and "{" not in p]
    assert "/api/integrations" in paths and len(paths) > 8
    for path in paths:
        assert "7f3a" not in signed_in.get(path).text, path
    state = signed_in.get("/api/integrations").json()["credentials"]
    assert state["rapidapi_key"] == {"set": True, "from": "environment"}
    assert state["jooble_api_key"] == {"set": True, "from": "settings"}


@pytest.mark.parametrize("path", ["/.env", "/backend/.env", "/..%2f..%2fbackend%2f.env", "/%2e%2e/%2e%2e/backend/.env"])
def test_the_web_server_does_not_serve_the_file(client, path):
    text = client.get(path).text
    assert "NVIDIA_API_KEY" not in text and "MONGODB_URI" not in text


def test_printing_the_settings_or_a_bad_value_shows_no_secret(marked, monkeypatch):
    assert "7f3a" not in repr(get_settings()) + str(get_settings())
    monkeypatch.setenv("LLM_MAX_ATTEMPTS", "marker-in-the-wrong-place")
    with pytest.raises(ValueError) as e:
        Settings()
    assert "llm_max_attempts" in str(e.value) and "wrong-place" not in str(e.value)


def test_log_lines_and_tracebacks_are_cleaned(marked, user):
    with session_scope() as db:
        put_secret(db, user, "google_token", {"access_token": "marker-oauth-7f3a"})
    with SessionLocal() as db:
        get_secret(db, user, "google_token")
    try:
        raise RuntimeError(f"refused {marked['rapidapi_key']} and marker-oauth-7f3a")
    except RuntimeError:
        record = logging.LogRecord("career", 40, "", 0, "key %s", (marked["nvidia_api_key"],), sys.exc_info())
    out = _Redacted(logging.Formatter("%(levelname)s %(message)s")).format(record)
    assert "7f3a" not in out and "ERROR key [hidden]" in out and "RuntimeError: refused [hidden]" in out


def test_anything_shaped_like_a_key_is_cleaned():
    assert redact("nvapi-abc_DEF-123") == "[hidden]"
    assert redact("bad: mongodb+srv://me:pw@c0.net al-" + "k" * 43) == "bad: mongodb+srv://[hidden]@c0.net [hidden]"
    assert redact("Authorization: Bearer abc.def-1 done") == "Authorization: Bearer [hidden] done"


def test_connect_changes_one_line_of_the_file(tmp_path, monkeypatch):
    file = tmp_path / ".env"
    file.write_bytes(EXAMPLE.read_bytes())
    monkeypatch.setattr(mongo_cli, "ENV_FILE", file)
    before = file.read_bytes().splitlines(keepends=True)
    mongo_cli._save("MONGODB_URI", "mongodb://me:pw@h/")
    after = file.read_bytes().splitlines(keepends=True)
    changed = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert [b for _, b in changed] == [b"MONGODB_URI='mongodb://me:pw@h/'\n"]
    assert Settings(_env_file=file).mongodb_uri == "mongodb://me:pw@h/"
    assert [p.name for p in tmp_path.iterdir()] == [".env"]
