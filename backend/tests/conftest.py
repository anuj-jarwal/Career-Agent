from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

# Set before the app is imported: tests must never touch real data, a real key or backend/.env.
_DIR = tempfile.mkdtemp(prefix="career-agent-test-")
os.environ["CAREER_AGENT_DATA"] = _DIR
os.environ["CAREER_AGENT_ENV_FILE"] = os.path.join(_DIR, ".env")
for _name in ("MONGODB_URI", "VOYAGE_API_KEY"):
    os.environ.pop(_name, None)
os.environ["NVIDIA_API_KEY"] = "test-key-not-real"
os.environ["SCHEDULER_ENABLED"] = "false"
sys.path.insert(0, str(Path(__file__).parent))

import httpx  # noqa: E402
import pytest  # noqa: E402
import samples  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, engine, init_db, session_scope  # noqa: E402
from app.llm.client import LLM  # noqa: E402
from app.models import Job, Profile, Resume, User  # noqa: E402
from app.schemas import ProfileData  # noqa: E402

HEADERS = {"X-Requested-With": "career-agent"}


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


@pytest.fixture
def profile() -> ProfileData:
    return ProfileData.model_validate(
        {
            "contact": {
                "name": "Asha Example",
                "email": "asha.example@example.com",
                "phone": "+91 98765 01234",
                "location": "Pune, India",
                "links": ["https://linkedin.com/in/asha-example-demo"],
            },
            "current_role": "Backend Developer",
            "total_years": 5.9,
            "level": "Mid level",
            "summary": "Backend developer with 4 years of experience building web services in Python and Django.",
            "skills": [
                {"category": "Languages", "items": ["Python", "SQL"]},
                {"category": "Frameworks", "items": ["Django", "Flask"]},
                {"category": "Data", "items": ["PostgreSQL", "Redis"]},
            ],
            "experience": [
                {
                    "id": "e1",
                    "title": "Backend Developer",
                    "company": "Northwind Parcel",
                    "location": "Pune",
                    "start": "Mar 2023",
                    "current": True,
                    "technologies": ["Django", "Celery", "Redis"],
                    "bullets": [
                        {
                            "id": "e1b1",
                            "text": "Built REST APIs in Django for parcel booking used by 40 branch offices.",
                        },
                        {
                            "id": "e1b2",
                            "text": "Moved nightly report jobs to Celery with Redis, which cut the run time from 3 hours to 25 minutes.",
                        },
                    ],
                },
                {
                    "id": "e2",
                    "title": "Software Engineer",
                    "company": "Bluepeak Retail",
                    "location": "Pune",
                    "start": "Jan 2021",
                    "end": "Feb 2023",
                    "technologies": ["Flask", "Docker"],
                    "bullets": [{"id": "e2b1", "text": "Packaged services with Docker for the staging servers."}],
                },
            ],
            "projects": [],
            "education": [{"degree": "B.E. Computer Engineering", "institution": "Pune University", "year": "2020"}],
            "certifications": [
                {"name": "AWS Certified Cloud Practitioner", "issuer": "Amazon Web Services", "year": "2022"}
            ],
        }
    )


@pytest.fixture
def user() -> int:
    from app.security import hash_password

    with session_scope() as db:
        u = User(email="asha@example.com", password_hash=hash_password("correct horse battery"))
        db.add(u)
        db.flush()
        return u.id


@pytest.fixture
def candidate(user, profile) -> int:
    with session_scope() as db:
        r = Resume(user_id=user, filename="asha.docx", sha256="0" * 64, path="", raw_text=samples.RESUME_TEXT)
        db.add(r)
        db.flush()
        db.add(
            Profile(
                user_id=user,
                resume_id=r.id,
                data=profile.model_dump(),
                analysis={"strengths": [], "suggested_roles": []},
            )
        )
    return user


JOB_TEXT = (
    "Acme Cloud is hiring a Backend Engineer in Pune. You will build and run APIs in Python and Django that serve our billing product.\n"
    "Requirements:\n- 3-6 years of experience with Python\n- Django and PostgreSQL\n- Kubernetes and Terraform in production\n"
    "Nice to have: Redis, Kafka.\nWe value clear writing and steady delivery. To apply, email your resume to careers@acmecloud.example "
    "or use the form on our career page. For accommodation requests because of a disability, write to access@acmecloud.example.\n"
)


@pytest.fixture
def make_job() -> Callable[..., Job]:
    def make(user_id: int, **kw) -> int:
        with session_scope() as db:
            j = Job(
                **(
                    {
                        "user_id": user_id,
                        "fingerprint": os.urandom(8).hex(),
                        "company": "Acme Cloud",
                        "title": "Backend Engineer",
                        "location": "Pune",
                        "description": JOB_TEXT,
                        "apply_url": "https://boards.greenhouse.io/acmecloud/jobs/1",
                        "status": "shortlisted",
                        "sources": [{"source": "Greenhouse", "url": "https://boards.greenhouse.io/acmecloud/jobs/1"}],
                        "match": {
                            "score": 74,
                            "matched": [{"skill": "Python"}, {"skill": "Django"}],
                            "missing": [{"skill": "Kubernetes"}, {"skill": "Terraform"}],
                        },
                        "match_score": 74,
                    }
                    | kw
                )
            )
            db.add(j)
            db.flush()
            return j.id

    return make


class FakeLLM:
    """Answers by schema name. A value may be a dict, a list used in turn, or a function of the prompt."""

    def __init__(self, answers: dict):
        self.answers, self.calls = answers, []
        self.client = LLM("test-key-not-real", transport=httpx.MockTransport(self._reply))

    def _reply(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        self.calls.append((name, body["messages"][-1]["content"], body))
        answer = self.answers[name]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(body["messages"][-1]["content"])
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}], "usage": {}}
        )


@pytest.fixture
def fake_llm():
    return FakeLLM


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, headers=HEADERS) as c:
        yield c


@pytest.fixture
def signed_in(client, candidate):
    r = client.post("/api/auth/login", json={"email": "asha@example.com", "password": "correct horse battery"})
    assert r.status_code == 200
    return client
