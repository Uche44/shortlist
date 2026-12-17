import pytest

from shortlist import ai, emails
from shortlist.emails import Brief, Claim, Draft, check
from shortlist.facts import Fact, person_facts

USER = [
    Fact(id="u1", about="user", category="work", text="Cut failed transfers from 2.1% to 0.4% at Kudipay", source="CV"),
    Fact(id="u2", about="user", category="project", text="Wrote ledgerkit, an open-source ledger library", source="CV"),
    Fact(id="u3", about="user", category="skill", text="Knows Go", source="CV"),
]
PERSON = person_facts({"person": {"name": "Bola Invented", "title": "Head of Payments", "company": "Paystream", "bio": "I care about reliable payouts."}})


def brief(**kw):
    return Brief("job", "Looking for a backend role.", USER, "Bola Invented", PERSON, [], kw.get("never", []))


def good_draft(**changes):
    body = (
        "Hi Bola, I saw you're Head of Payments at Paystream and care about reliable payouts. "
        "At Kudipay I cut failed transfers from 2.1% to 0.4%. Would you be open to a short chat? "
        "Are you hiring backend engineers this year?"
    )
    d = dict(
        subject="Reliable payouts",
        body=body,
        claims=[
            Claim(text="Head of Payments at Paystream", fact_id="p1"),
            Claim(text="cut failed transfers from 2.1% to 0.4%", fact_id="u1"),
        ],
        connection_found=True,
        connection_note="Both work on payout reliability.",
    )
    d.update(changes)
    return Draft(**d)


def test_good_draft_passes():
    assert check(good_draft(), brief()) == []


def test_unknown_fact_id():
    d = good_draft(claims=[Claim(text="Paystream", fact_id="p99"), Claim(text="Kudipay", fact_id="u1")])
    assert any("doesn't exist" in p for p in check(d, brief()))


def test_claim_not_in_body():
    d = good_draft(claims=[Claim(text="led a team of 40", fact_id="u1"), Claim(text="Paystream", fact_id="p1")])
    assert any("word for word" in p for p in check(d, brief()))


def test_invented_number():
    d = good_draft(body=good_draft().body + " I also saved 3 million naira.")
    assert any("3" in p and "isn't in any fact" in p for p in check(d, brief()))


def test_too_many_user_facts():
    body = "Kudipay. ledgerkit. Go. Paystream."
    d = good_draft(body=body, claims=[Claim(text=t, fact_id=i) for t, i in [("Kudipay", "u1"), ("ledgerkit", "u2"), ("Go", "u3"), ("Paystream", "p1")]])
    assert any("one or two facts" in p for p in check(d, brief()))


def test_too_long():
    d = good_draft(body=good_draft().body + " word" * 120)
    assert any("words" in p for p in check(d, brief()))


def test_claiming_they_are_hiring():
    d = good_draft(body=good_draft().body.replace("Are you hiring backend engineers this year?", "I know you're hiring backend engineers."))
    assert any("hiring" in p for p in check(d, brief()))


def test_never_mention():
    assert any("never-mention" in p for p in check(good_draft(), brief(never=["Kudipay"])))


@pytest.mark.anyio
async def test_retries_once_then_gives_up(monkeypatch):
    calls = []

    async def fake_generate(cfg, system, user, schema):
        calls.append(user)
        return ai.AIResult(good_draft(claims=[]), cfg.provider, cfg.model, cfg.model)

    monkeypatch.setattr(ai, "generate", fake_generate)
    w = await emails.write(ai.AIConfig("groq", "m", "k"), brief())
    assert w.draft is None and len(calls) == 2
    assert "failed these checks" in calls[1]


@pytest.mark.anyio
async def test_returns_checked_draft(monkeypatch):
    async def fake_generate(cfg, system, user, schema):
        return ai.AIResult(good_draft(), cfg.provider, cfg.model, "served-model")

    monkeypatch.setattr(ai, "generate", fake_generate)
    w = await emails.write(ai.AIConfig("groq", "m", "k"), brief())
    assert w.draft is not None and w.attempts == 1 and w.model_served == "served-model"


def test_person_data_goes_in_data_blocks():
    prompt = emails._prompt(brief(), None)
    assert '<data source="linkedin-profile-facts">' in prompt
    assert "reliable payouts" in prompt.split('<data source="linkedin-profile-facts">')[1]
