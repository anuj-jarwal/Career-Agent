"""The free job boards added on 2026-12-28, read from samples shaped like their real feeds, and the source list."""

import json
from datetime import UTC, datetime

import httpx

from app.sources import registry, remote_boards
from app.sources.base import SearchContext, SearchPlan

WORKING_NOMADS = [
    {
        "url": "https://www.workingnomads.com/job/go/2115893/",
        "title": "Senior Full Stack Developer",
        "description": "<p>React, Node.js and MongoDB. $90,000 - $120,000 a year.</p>",
        "company_name": "lemon.io",
        "category_name": "Development",
        "tags": "react,node",
        "location": "Europe, APAC",
        "pub_date": "2026-12-27T14:42:35-05:00",
    },
    {
        "url": "https://www.workingnomads.com/job/go/1/",
        "title": "Payments Operations Specialist",
        "company_name": "YNAB",
    },
]
JOBSPRESSO = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
<item>
  <title>Senior Full Stack Engineer</title>
  <link>https://jobspresso.co/job/senior-full-stack-engineer-vinci/</link>
  <dc:creator><![CDATA[Vinci<br>&#x26b2;&nbsp;Asia-Pacific]]></dc:creator>
  <pubDate>Mon, 28 Dec 2026 05:23:47 +0000</pubDate>
  <description><![CDATA[<p>Short excerpt</p>]]></description>
  <content:encoded><![CDATA[<p>We use <strong>React</strong> and Node.js.</p>]]></content:encoded>
</item>
<item>
  <title>Licensed Customer Experience Specialist</title>
  <link>https://jobspresso.co/job/x/</link>
  <dc:creator><![CDATA[Lemonade<br>&#x26b2;&nbsp;United States]]></dc:creator>
  <pubDate>Mon, 28 Dec 2026 05:22:48 +0000</pubDate>
</item>
</channel>
</rss>"""
REMOTE_FIRST = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item>
  <title>Full Stack Developer - Platform at Storable</title>
  <link>https://remotefirstjobs.com/companies/storable/jobs/full-stack-developer-1</link>
  <description>Location: Seattle, WA (Hybrid). React and Node.js.</description>
  <pubDate>Mon, 28 Dec 2026 03:15:09 +0000</pubDate>
</item>
<item>
  <title>Account Executive - Navy at Virtualitics</title>
  <link>https://remotefirstjobs.com/companies/virtualitics/jobs/ae</link>
  <pubDate>Mon, 28 Dec 2026 03:10:00 +0000</pubDate>
</item>
<item><title>Full Stack Developer with no company</title><link>https://remotefirstjobs.com/x</link></item>
</channel></rss>"""
NODESK = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item>
  <title>Senior Full Stack Developer (Remote) at CrowdStrike</title>
  <link>https://nodesk.co/remote-jobs/crowdstrike-senior-full-stack-developer/</link>
  <description>React &amp; Node.js</description>
  <pubDate>Sat, 26 Dec 2026 04:30:22 +0200</pubDate>
</item>
<item>
  <title>Director, Data &amp; Analytics at iFIT</title>
  <link>https://nodesk.co/remote-jobs/ifit-director/</link>
  <pubDate>Fri, 25 Dec 2026 02:00:22 +0200</pubDate>
</item>
</channel></rss>"""

FEEDS = {
    "www.workingnomads.com": httpx.Response(200, json=WORKING_NOMADS),
    "jobspresso.co": httpx.Response(200, text=JOBSPRESSO),
    "remotefirstjobs.com": httpx.Response(200, text=REMOTE_FIRST),
    "nodesk.co": httpx.Response(200, text=NODESK),
}


def ctx() -> SearchContext:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: FEEDS[r.url.host]))
    return SearchContext(client, SearchPlan(["Full Stack Developer", "MERN Stack Developer"], ["React"]), {}, {})


def test_working_nomads():
    [job] = remote_boards.workingnomads(ctx())
    assert (job.source, job.company, job.title, job.location, job.work_mode) == (
        "Working Nomads",
        "lemon.io",
        "Senior Full Stack Developer",
        "Europe, APAC",
        "remote",
    )
    assert job.posted_at == datetime(2026, 12, 27, 19, 42, 35, tzinfo=UTC)
    assert job.salary[0] == 90000 and "MongoDB" in job.description


def test_jobspresso_reads_the_company_and_region_from_its_feed():
    [job] = remote_boards.jobspresso(ctx())
    assert (job.company, job.title, job.location, job.regions) == (
        "Vinci",
        "Senior Full Stack Engineer",
        "Asia-Pacific",
        ["Asia-Pacific"],
    )
    assert job.description == "We use React and Node.js."  # the full text, not the excerpt
    assert job.posted_at == datetime(2026, 12, 28, 5, 23, 47, tzinfo=UTC)


def test_remote_first_jobs_splits_role_and_company_and_leaves_the_work_style_to_the_text():
    [job] = remote_boards.remotefirstjobs(ctx())
    assert (job.company, job.title, job.work_mode, job.partial) == (
        "Storable",
        "Full Stack Developer - Platform",
        "",
        True,
    )
    assert job.posted_at == datetime(2026, 12, 28, 3, 15, 9, tzinfo=UTC)


def test_nodesk_drops_the_remote_label_from_the_title():
    [job] = remote_boards.nodesk(ctx())
    assert (job.company, job.title, job.description, job.work_mode) == (
        "CrowdStrike",
        "Senior Full Stack Developer",
        "React & Node.js",
        "remote",
    )
    assert job.posted_at == datetime(2026, 12, 26, 2, 30, 22, tzinfo=UTC)


def test_the_source_list_is_free_except_jsearch_which_is_kept_for_naukri():
    keys = {s.key for s in registry.SOURCES}
    assert {"workingnomads", "jobspresso", "remotefirstjobs", "nodesk"} <= keys
    assert [s.key for s in registry.SOURCES if s.paid] == ["jsearch"]
    assert "Naukri" in next(s.note for s in registry.SOURCES if s.key == "jsearch")


# What Youth4work's public search_jobs tool returns, as seen on 2026-12-28.
YOUTH4WORK = {
    "page": 1,
    "results": [
        {
            "id": 251130,
            "title": "Full Stack Developer",
            "company": "Voxvalley Technologies Pvt Ltd",
            "city": "Indore",
            "type": "full-time",
            "experienceYears": "2 - 5",
            "salaryLakhsPerYear": "3-10",
            "skills": "Javascript, Node Dot Js, ReactJS",
            "government": False,
            "posted": "2026-12-27",
            "url": "https://www.cos.youth4work.com/voxvalley/jobs/251130-full-stack-developer-in-indore",
        },
        {"id": 2, "title": "Telecaller", "company": "Bolt", "city": "Indore", "posted": "2026-12-27", "url": "https://www.cos.youth4work.com/b/2"},
        {"id": 3, "title": "Full Stack Developer", "company": "Remote Co", "type": "work-from-home", "posted": "2026-12-28", "url": "https://www.cos.youth4work.com/r/3"},
    ],
}  # fmt: skip


def test_youth4work_searches_the_users_city_and_work_from_home():
    asked = []

    def answer(r: httpx.Request) -> httpx.Response:
        asked.append(json.loads(r.content))
        return httpx.Response(200, json=YOUTH4WORK)

    client = httpx.Client(transport=httpx.MockTransport(answer))
    plan = SearchPlan(["Full-Stack Developer (MERN Stack)", "Full Stack Developer"], ["React"])
    prefs = {"locations": ["Indore"], "work_modes": ["remote", "onsite"]}
    jobs = remote_boards.youth4work(SearchContext(client, plan, prefs, {}))
    assert asked == [  # "(MERN Stack)" dropped: Youth4work needs every word to match, and the same query is asked once
        {"query": "Full Stack Developer", "city": "Indore"},
        {"query": "Full Stack Developer", "type": "work-from-home"},
    ]
    office, home = jobs
    assert (office.source, office.company, office.location, office.work_mode, office.partial) == (
        "Youth4work",
        "Voxvalley Technologies Pvt Ltd",
        "Indore, India",
        "",
        True,
    )
    assert office.salary == (300000, 1000000, "INR") and office.exp_min == 2
    assert office.posted_at == datetime(2026, 12, 27, tzinfo=UTC) and "ReactJS" in office.description
    assert (home.location, home.work_mode) == ("India", "remote")  # the telecaller job is not a fit

    asked.clear()  # someone who would move: all of India too
    remote_boards.youth4work(SearchContext(client, plan, prefs | {"open_to_relocate": True}, {}))
    assert {"query": "Full Stack Developer"} in asked and len(asked) == 3
