"""Application settings: the only place that reads the environment.

Keys and other private values come from backend/.env, which git ignores. A real environment variable with the
same name wins over the file. User data lives in a per-user data directory outside the project folder.
"""

from __future__ import annotations

import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import BeforeValidator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = Path(os.environ.get("CAREER_AGENT_ENV_FILE") or PROJECT_ROOT / "backend" / ".env")


def default_data_dir() -> Path:
    override = os.environ.get("CAREER_AGENT_DATA")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "CareerAgent"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "career-agent"


DATA_DIR = default_data_dir()


def _without_placeholder(value: object) -> object:
    """A value left as in .env.example, such as your_nvidia_api_key, counts as not set."""
    return "" if isinstance(value, str) and re.match(r"(mongodb(\+srv)?://)?your_", value.strip(), re.I) else value


# A private value. It never appears when the settings are printed, and redact() removes it from log lines.
Private = Annotated[str, BeforeValidator(_without_placeholder), Field(repr=False)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8-sig",  # Notepad and PowerShell may add a byte-order mark
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,  # an error message about a setting must not repeat its value
    )

    # LLM
    nvidia_api_key: Private = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    model_strong: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    model_fast: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    llm_requests_per_minute: int = 36
    llm_timeout_seconds: float = 45
    llm_max_attempts: int = 4

    # Server
    public_base_url: str = "http://localhost:8000"
    allowed_hosts: str = "localhost,127.0.0.1,testserver"
    database_url: Private = ""
    session_days: int = 14
    max_upload_mb: int = 10
    scheduler_enabled: bool = True

    # Optional integrations. Each can also be set from the Settings page.
    google_client_id: Private = ""
    google_client_secret: Private = ""
    linkedin_client_id: Private = ""
    linkedin_client_secret: Private = ""
    adzuna_app_id: Private = ""
    adzuna_app_key: Private = ""
    jooble_api_key: Private = ""
    rapidapi_key: Private = ""
    wikimedia_contact: Private = ""  # an email address or web page; Wikidata answers only clients that give one

    # MongoDB
    mongodb_uri: Private = ""  # holds a password
    mongodb_database: str = Field("career_agent", pattern=r"^[A-Za-z0-9_-]{1,38}$")
    voyage_api_key: Private = ""  # a MongoDB Atlas model API key, for search by meaning
    voyage_base_url: str = "https://ai.mongodb.com/v1"
    model_embedding: str = "voyage-4-lite"

    @property
    def data_dir(self) -> Path:
        return DATA_DIR

    @property
    def files_dir(self) -> Path:
        return DATA_DIR / "files"

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{(DATA_DIR / 'career_agent.db').as_posix()}"

    @property
    def host_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]


PRIVATE = tuple(name for name, field in Settings.model_fields.items() if not field.repr)


@lru_cache
def get_settings() -> Settings:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    return settings
