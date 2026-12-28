"""The guard must catch every kind of invented claim, and must not fire on honest rewording."""

import pytest

from app.llm.guard import certificate_claims, check

SRC = "Built REST APIs in Django for parcel booking used by 40 branch offices. Celery, Redis"


def kinds(new, source=SRC, **kw):
    return {v.kind for v in check(new, source, **kw)}


@pytest.mark.parametrize(
    "text",
    [
        "Built Django REST APIs for parcel booking, used by 40 branch offices.",
        "Developed parcel booking APIs in Django for 40 offices.",
        "Built REST APIs with Django that support parcel booking in forty branch offices.",
    ],
)
def test_honest_rewording_passes(text):
    assert kinds(text) == set()


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Built REST APIs in Django used by 400 branch offices.", "number"),
        ("Built REST APIs in Django used by 40% of branch offices.", "number"),
        ("Built REST APIs in Django on Kubernetes for 40 offices.", "skill"),
        ("Built REST APIs in Django and k8s for 40 offices.", "skill"),
        ("Built REST APIs in Django for DHL parcel booking.", "name"),
        ("Led development of REST APIs in Django for 40 offices.", "seniority"),
        ("Built REST APIs in Django, improving booking for 40 offices.", "outcome"),
        ("Applied extensive Django skills to build REST APIs.", "inflation"),
    ],
)
def test_invented_claims_are_caught(text, kind):
    assert kind in kinds(text)


def test_skill_named_only_by_the_job_post_is_caught():
    assert "skill" in kinds("Built APIs in Django with Istio.", terms=["Istio"])


def test_scaled_numbers_are_equal():
    assert kinds("Handled 10,000 orders", "Handled 10k orders") == set()
    assert "number" in kinds("Handled 100k orders", "Handled 10k orders")


def test_context_excuses_employer_name_but_not_skills_of_the_candidate():
    assert kinds("I built Django APIs and want to join Acme Cloud.", context="Acme Cloud Backend Engineer") == set()
    assert "skill" in kinds("I ran Terraform.", context="Acme Cloud Backend Engineer")


@pytest.mark.parametrize(
    "text",
    [
        "Backend developer with 6 years of experience building web services in Python and Django.",
        "I have six years of Python experience.",
        "Python developer with 6+ years in the field.",
    ],
)
def test_total_years_are_not_credited_to_a_tool(text):
    source = "Backend developer with 4 years of experience building web services in Python and Django.\n6 years of experience"
    assert "tenure" in kinds(text, source)


@pytest.mark.parametrize(
    "text",
    [
        "Backend developer with 6 years of experience. Skilled in Python and Django.",
        "I have six years of backend experience, including four years building web services in Python.",
        "4 years of experience building web services in Python and Django.",
        "I have six years of total experience and have built REST APIs in Django.",
        "I have six years of experience, most recently building web services in Django.",
    ],
)
def test_years_the_resume_states_are_fine(text):
    source = "Backend developer with 4 years of experience building web services in Python and Django.\n6 years of experience"
    assert "tenure" not in kinds(text, source)


@pytest.mark.parametrize(
    "text",
    [
        "Built REST APIs in Django, which kept our services reliable.",
        "That taught me how to keep data pipelines dependable.",
        "Built REST APIs in Django, ensuring smooth parcel booking.",
    ],
)
def test_invented_lessons_and_effects_are_caught(text):
    assert "outcome" in kinds(text)


def test_a_certificate_is_not_proof_of_use():
    evidence, practice = "Built APIs in Django\nAWS Certified Cloud Practitioner", "Built APIs in Django"
    assert certificate_claims("Works with Django and AWS.", evidence, practice)
    assert not certificate_claims(
        "Works with Django. Holds the AWS Certified Cloud Practitioner certification.", evidence, practice
    )


def test_a_change_stated_plainly_supports_a_stronger_verb():
    source = "Moved report jobs to Celery and the run time came down from 3 hours to 25 minutes."
    assert not kinds("Cut report run time from 3 hours to 25 minutes by moving jobs to Celery.", source)
    assert "number" in kinds("Cut report run time from 3 hours to 5 minutes by moving jobs to Celery.", source)
