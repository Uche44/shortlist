import json
from pathlib import Path

import pytest

from shortlist import details

FIXTURES = Path(__file__).parent / "fixtures"


def cands():
    return [
        details.Candidate("work", "Backend Engineer at Examplepay, 2024 to now", [{"label": "CV", "quote": "x"}]),
        details.Candidate("work", "Backend Engineer at Examplepay, 2023 to now", [{"label": "LinkedIn"}]),
        details.Candidate("skill", "Go, Python", [{"label": "CV", "quote": "y"}]),
        details.Candidate("skill", "Go, Python, Postgres", [{"label": "LinkedIn"}]),
        details.Candidate("project", "Wrote ledgerkit", [{"label": "GitHub", "quote": "z"}]),
    ]


def test_merge_only_uses_existing_text():
    merge = details._Merge(
        duplicates=[details._Group(fact_ids=[2, 3], keep_id=3), details._Group(fact_ids=[99], keep_id=99)],
        conflicts=[details._Conflict(question="When did you start at Examplepay?", fact_ids=[0, 1])],
    )
    facts = details.apply_merge(cands(), merge)
    texts = {c.text for c in cands()}
    assert all(f["text"] in texts for f in facts)
    assert len(facts) == 3
    conflict = next(f for f in facts if f["conflict"])
    assert [o["text"] for o in conflict["conflict"]["options"]] == [cands()[0].text, cands()[1].text]
    skills = next(f for f in facts if f["category"] == "skill")
    assert skills["text"] == "Go, Python, Postgres" and [s["label"] for s in skills["sources"]] == ["CV", "LinkedIn"]


def test_merge_ignores_reused_and_unknown_ids():
    merge = details._Merge(
        duplicates=[details._Group(fact_ids=[0, 1], keep_id=7)],
        conflicts=[details._Conflict(question="?", fact_ids=[0, 0])],  # one id twice is not a conflict
    )
    facts = details.apply_merge(cands(), merge)
    assert not any(f["conflict"] for f in facts)
    assert len(facts) == 4  # 0+1 merged, then 2, 3, 4


def test_linkedin_facts_from_live_shape():
    output = json.loads((FIXTURES / "monid_linkedin-enrich.json").read_text())["output"]
    facts = details.linkedin_facts(output)
    assert facts[0].text == "Head of Engineering at Examplepay, 2020 to now"
    assert facts[1].text == "Head of Engineering at Examplepay, 2020 to 2022"
    assert any(f.category == "skill" and f.text == "Go, Python, PostgreSQL" for f in facts)
    assert all(f.sources == [{"label": "LinkedIn"}] for f in facts)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("linkedin.com/in/amara-nwankwo", "https://www.linkedin.com/in/amara-nwankwo"),
        ("https://ng.linkedin.com/in/amara/", "https://www.linkedin.com/in/amara"),
        ("https://evil.com/in/x", None),
        ("https://linkedin.com.evil.com/in/x", None),
        ("https://www.linkedin.com/company/x", None),
    ],
)
def test_normalize_linkedin_url(raw, expected):
    assert details.normalize_linkedin_url(raw) == expected


def test_link_rules():
    assert details.normalize_link("github.com/amaranw") == "https://github.com/amaranw"
    assert details.normalize_link("javascript:alert(1)") is None
    assert details.normalize_link("localhost") is None
    assert details.link_label("https://github.com/x") == "GitHub"
    assert details.link_label("https://www.amara.dev/blog") == "amara.dev"
