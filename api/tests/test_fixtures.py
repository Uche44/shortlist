"""Parsing against invented copies of real Monid responses (shapes from 2026-12-17)."""

import json
from pathlib import Path

import httpx
import pytest

from shortlist import monid
from shortlist.facts import person_facts
from shortlist.m1.run import people_from_search

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / f"monid_{name}.json").read_text())


@pytest.mark.parametrize("name", ["search-by-description", "linkedin-search", "linkedin-enrich", "fetch"])
def test_live_shapes_parse_as_ok(name):
    result = monid._parse_run(load(name))
    assert result.outcome is monid.Outcome.OK and result.provider_status == 200
    assert result.run_id == "invented-runId"


@pytest.mark.parametrize("name", ["search-by-description", "linkedin-search"])
def test_people_from_search(name):
    people = people_from_search(monid._parse_run(load(name)).output)
    assert len(people) == 2
    assert all(p["linkedinUrl"].startswith("https://www.linkedin.com/in/") for p in people)


def test_person_facts_from_live_profile_shape():
    output = monid._parse_run(load("linkedin-enrich")).output
    texts = [f.text for f in person_facts(output)]
    assert texts[0] == "Current role: Head of Engineering at Examplepay"
    assert "Experience: Head of Engineering at Examplepay (2020-01 to now)" in texts
    assert "Education: BSc Computer Science, Example University" in texts
    assert "Skills listed: Go, Python, PostgreSQL" in texts
    assert not any("avatar" in t or "followers" in t for t in texts)


@pytest.mark.anyio
async def test_503_from_run_is_a_retryable_failure():
    transport = httpx.MockTransport(lambda r: httpx.Response(503, json={}))
    async with monid.MonidClient("monid_live_x", transport=transport) as client:
        result = await client.run(*monid.WORK_EMAIL, {"url": "https://www.linkedin.com/in/invented"})
    assert result.outcome is monid.Outcome.FAILED and result.provider_status == 503
