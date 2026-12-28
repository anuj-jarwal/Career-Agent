import pytest

from app.geo import location_fit
from app.net.fetch import FetchError, assert_public, is_blocked_portal
from app.sources.base import SearchPlan, title_passes
from app.text import find_skills, has_term, html_to_text, parse_experience, parse_salary, redact_contacts

INDIA = {"locations": ["Bengaluru", "Pune"], "country": "India", "work_modes": ["remote", "hybrid", "onsite"]}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Requires 3-5 years of experience in Python", (3, 5)),
        ("Minimum 4+ years experience", (4, None)),
        ("5 to 8 yrs experience", (5, 8)),
        ("We have 25 years of experience serving banks.", (None, None)),
        ("Our company was founded 12 years ago", (None, None)),
        ("", (None, None)),
    ],
)
def test_experience(text, expected):
    assert parse_experience(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pay: 12-18 LPA", (1.2e6, 1.8e6, "INR")),
        ("₹12–18 LPA", (1.2e6, 1.8e6, "INR")),
        ("$100,000 - $140,000 per year", (1e5, 1.4e5, "USD")),
        ("$90k-$120k", (9e4, 1.2e5, "USD")),
        ("$90 - $170 per hour", (None, None, "")),
        ("raised $10 - $20 million", (None, None, "")),
        ("₹80,000 - ₹1,00,000 per month", (960000, 1200000, "INR")),
    ],
)
def test_salary(text, expected):
    assert parse_salary(text) == expected


def test_ordinary_words_are_not_skills():
    text = "Go to market with the rest of the team. Excel in R&D. Spring 2024 cohort. A node in a network. ASAP."
    assert find_skills(text) == []


def test_skill_boundaries():
    assert not has_term("I know Java", "JavaScript") and not has_term("JavaScript", "Java")
    assert not has_term("C++ and C#", "C") and has_term("C++ and C#", "C++") and has_term("uses k8s", "Kubernetes")


def test_contacts_are_removed_but_dates_stay():
    out = redact_contacts("Call +91 98765 01234 or a.b@x.com, linkedin.com/in/me. Worked 2019 - 2023.")
    assert "98765" not in out and "@" not in out and "linkedin.com" not in out and "2019 - 2023" in out


@pytest.mark.parametrize(
    ("job", "ok"),
    [
        (("Bangalore, KA", "", []), True),
        (("Mumbai", "onsite", []), False),
        (("Serbia", "remote", ["Serbia"]), False),
        (("", "remote", ["Engineer LATAM"]), False),
        (("APAC", "remote", ["APAC"]), True),
        (("Worldwide", "remote", []), True),
    ],
)
def test_location(job, ok):
    assert (location_fit(*job, INDIA)[0] > 0) is ok


def test_title_filter():
    plan = SearchPlan(["Backend Engineer", "Python Developer"], [], ["intern"])
    assert title_passes("Sr. Back-End Developer, Payments", plan) and title_passes("Software Engineer (Python)", plan)
    assert not title_passes("Sales Engineer", plan) and not title_passes("Backend Engineer Intern", plan)


def test_html_keeps_lists_and_drops_scripts():
    assert html_to_text("<p>Hi</p><script>x()</script><ul><li>One</li><li>Two</li></ul>") == "Hi\n\n- One\n- Two"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://169.254.169.254/latest",
        "http://10.0.0.5/",
        "file:///etc/passwd",
        "http://[::1]/",
        "https://example.com:8443/",
    ],
)
def test_private_addresses_are_refused(url):
    with pytest.raises(FetchError):
        assert_public(url)


def test_portals_that_forbid_automation():
    assert is_blocked_portal("https://www.linkedin.com/jobs/view/1") and is_blocked_portal(
        "https://in.indeed.com/viewjob?jk=1"
    )
    assert not is_blocked_portal("https://notlinkedin.com/")


def test_salary_labels_use_familiar_units():
    from app.text import salary_label

    assert salary_label(1_200_000, 1_800_000, "INR") == "₹12–18 lakh a year"
    assert salary_label(9_000_000, 12_000_000, "INR") == "₹90–120 lakh a year"
    assert salary_label(135_000, 155_000, "USD") == "$135k–155k a year"
    assert salary_label(None, 60_000, "EUR") == "€60k a year" and salary_label(None, None, "USD") == ""
