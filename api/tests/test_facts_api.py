"""Facts and details routes against a real Mongo (skipped without TEST_MONGODB_URI)."""

import pytest

from shortlist import ai, details

pytestmark = pytest.mark.anyio


def h(clerk, sub="user_alice"):
    return {"authorization": f"Bearer {clerk.token(sub=sub)}"}


async def seed(api, clerk, mongo_db, sub="user_alice"):
    await api.get("/me", headers=h(clerk, sub))
    user = await mongo_db.users.find_one({"clerk_id": sub})
    await mongo_db.facts.insert_many([
        {"user_id": user["_id"], "category": "work", "text": "Engineer at Examplepay", "sources": [{"label": "CV"}], "confirmed": False, "conflict": None},
        {"user_id": user["_id"], "category": "work", "text": "Started 2024", "sources": [{"label": "CV"}], "confirmed": False,
         "conflict": {"question": "When did you start?", "options": [
             {"text": "Started 2024", "sources": [{"label": "CV"}]},
             {"text": "Started 2023", "sources": [{"label": "LinkedIn"}]}]}},
    ])
    return user


async def test_facts_flow(api, clerk, mongo_db):
    await seed(api, clerk, mongo_db)
    facts = (await api.get("/me/facts", headers=h(clerk))).json()
    assert len(facts) == 2
    conflict = next(f for f in facts if f["conflict"])

    assert (await api.post("/me/facts/confirm", headers=h(clerk))).status_code == 409

    resolved = await api.post(f"/me/facts/{conflict['id']}/resolve", json={"option": 1}, headers=h(clerk))
    assert resolved.json()["text"] == "Started 2023" and resolved.json()["conflict"] is None

    plain = next(f for f in facts if not f["conflict"])
    edited = await api.patch(f"/me/facts/{plain['id']}", json={"text": "Senior Engineer at Examplepay"}, headers=h(clerk))
    assert [s["label"] for s in edited.json()["sources"]] == ["CV", "You"]

    assert (await api.post("/me/facts/confirm", headers=h(clerk))).status_code == 204
    assert all(f["confirmed"] for f in (await api.get("/me/facts", headers=h(clerk))).json())


async def test_facts_are_private(api, clerk, mongo_db):
    await seed(api, clerk, mongo_db)
    fact_id = (await api.get("/me/facts", headers=h(clerk))).json()[0]["id"]
    bob = h(clerk, "user_bob")
    assert (await api.get("/me/facts", headers=bob)).json() == []
    assert (await api.patch(f"/me/facts/{fact_id}", json={"text": "hacked"}, headers=bob)).status_code == 404
    assert (await api.delete(f"/me/facts/{fact_id}", headers=bob)).status_code == 404
    assert (await api.post(f"/me/facts/{fact_id}/resolve", json={"option": 0}, headers=bob)).status_code == 404


async def test_details_validation(api, clerk):
    resp = await api.post("/me/details", data={"linkedin_url": "https://evil.com/in/x"}, headers=h(clerk))
    assert resp.status_code == 422
    resp = await api.post("/me/details", files={"cv": ("cv.exe", b"x")}, headers=h(clerk))
    assert resp.status_code == 422
    assert (await api.post("/me/details", data={}, headers=h(clerk))).status_code == 422


async def test_details_reads_cv_and_samples(api, clerk, mongo_db, monkeypatch):
    calls = []

    async def fake_generate(cfg, system, user, schema):
        calls.append(schema.__name__)
        if schema.__name__ == "_QuotedList":
            assert "803 555 0199" not in user  # phone stripped before the AI sees it
            value = schema(facts=[
                {"category": "work", "text": "Cut failed transfers to 0.4%", "quote": "cut failed transfers from 2.1% to 0.4%"},
                {"category": "work", "text": "Invented award", "quote": "Won the Nobel prize"},
            ])
        else:
            value = schema(description="Short and friendly.")
        return ai.AIResult(value, "groq", "m", "m")

    monkeypatch.setattr(ai, "generate", fake_generate)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_x")
    cv_text = open("examples/cv.example.md", "rb").read().replace(b"\n", b"\r\n")
    monkeypatch.setattr(details.cv, "read_bytes", lambda name, data: data.decode())
    resp = await api.post(
        "/me/details",
        files={"cv": ("cv.pdf", cv_text, "application/pdf")},
        data={"samples": ["Hi Tunde, quick one.", "Hey Mira, loved the talk."]},
        headers=h(clerk),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["added"] == 1  # the unquotable fact was dropped
    facts = (await api.get("/me/facts", headers=h(clerk))).json()
    assert facts[0]["text"] == "Cut failed transfers to 0.4%" and facts[0]["sources"] == [{"label": "CV"}]
    me = (await api.get("/me", headers=h(clerk))).json()
    assert me["writing_style"] == "Short and friendly."
    assert me["usage"]["ai"]["used"] == 2
