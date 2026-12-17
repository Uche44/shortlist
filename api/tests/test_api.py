"""API tests against a real Mongo (skipped without TEST_MONGODB_URI)."""

import pytest

from shortlist import crypto, server

pytestmark = pytest.mark.anyio
KEY = "monid_live_invented_key_0123456789"


def h(clerk, sub="user_alice"):
    return {"authorization": f"Bearer {clerk.token(sub=sub)}"}


async def test_health_needs_no_sign_in(api):
    assert (await api.get("/health")).json() == {"ok": True}


async def test_sign_in_required(api, clerk):
    assert (await api.get("/me")).status_code == 401
    assert (await api.get("/me", headers={"authorization": "Bearer nope"})).status_code == 401
    expired = clerk.token(exp=1)
    assert (await api.get("/me", headers={"authorization": f"Bearer {expired}"})).status_code == 401


async def test_first_request_creates_user_once(api, clerk, mongo_db):
    for _ in range(2):
        resp = await api.get("/me", headers=h(clerk))
        assert resp.status_code == 200
    assert await mongo_db.users.count_documents({"clerk_id": "user_alice"}) == 1
    body = resp.json()
    assert body["has_monid_key"] is False
    assert body["usage"]["sft/free/linkedin/enrich"] == {"used": 0, "limit": 30}


async def test_one_user_cannot_read_anothers_table(api, clerk):
    created = await api.post("/tables", json={"name": "Fintech EMs", "goal": "job"}, headers=h(clerk, "user_alice"))
    assert created.status_code == 201
    table_id = created.json()["id"]

    assert (await api.get(f"/tables/{table_id}", headers=h(clerk, "user_alice"))).status_code == 200
    assert (await api.get(f"/tables/{table_id}", headers=h(clerk, "user_bob"))).status_code == 404
    assert (await api.get("/tables", headers=h(clerk, "user_bob"))).json() == []
    assert (await api.delete(f"/tables/{table_id}", headers=h(clerk, "user_bob"))).status_code == 404
    assert (await api.get(f"/tables/{table_id}", headers=h(clerk, "user_alice"))).status_code == 200


async def test_bad_table_id_is_404(api, clerk):
    assert (await api.get("/tables/not-an-id", headers=h(clerk))).status_code == 404


async def test_monid_key_is_encrypted_and_never_returned(api, clerk, mongo_db, monkeypatch):
    async def ok(key):
        return None

    monkeypatch.setattr(server, "_check_key", ok)
    resp = await api.put("/me/monid-key", json={"key": KEY}, headers=h(clerk))
    assert resp.status_code == 204 and KEY not in resp.text

    me = await api.get("/me", headers=h(clerk))
    assert me.json()["has_monid_key"] is True and KEY not in me.text

    user = await mongo_db.users.find_one({"clerk_id": "user_alice"})
    assert KEY not in str(user)
    assert crypto.decrypt(user["monid_key_encrypted"], str(user["_id"])) == KEY

    assert (await api.delete("/me/monid-key", headers=h(clerk))).status_code == 204
    assert (await api.get("/me", headers=h(clerk))).json()["has_monid_key"] is False


async def test_rejected_key_errors_never_echo_it(api, clerk, monkeypatch):
    from shortlist import monid

    async def rejected(key):
        raise monid.KeyRejected("no")

    monkeypatch.setattr(server, "_check_key", rejected)
    resp = await api.put("/me/monid-key", json={"key": KEY}, headers=h(clerk))
    assert resp.status_code == 422 and KEY not in resp.text

    resp = await api.put("/me/monid-key", json={"key": "sk_wrong_prefix_123456"}, headers=h(clerk))
    assert resp.status_code == 422 and "sk_wrong_prefix_123456" not in resp.text

    resp = await api.put("/me/monid-key", json={"key": [KEY]}, headers=h(clerk))  # wrong type
    assert resp.status_code == 422 and KEY not in resp.text


async def test_update_me(api, clerk):
    resp = await api.patch("/me", json={"goal": "job", "never_mention": ["salary"]}, headers=h(clerk))
    assert resp.status_code == 204
    me = (await api.get("/me", headers=h(clerk))).json()
    assert me["goal"] == "job" and me["never_mention"] == ["salary"]
    assert (await api.patch("/me", json={"goal": "spam"}, headers=h(clerk))).status_code == 422


async def test_delete_me_really_deletes(api, clerk, mongo_db):
    await api.post("/tables", json={"name": "t", "goal": "job"}, headers=h(clerk))
    await api.get("/me", headers=h(clerk, "user_bob"))
    alice = await mongo_db.users.find_one({"clerk_id": "user_alice"})
    await mongo_db.facts.insert_one({"user_id": alice["_id"], "text": "x"})
    await mongo_db.people.insert_one({"user_id": alice["_id"], "table_id": "t", "linkedin_url": "u"})

    assert (await api.delete("/me", headers=h(clerk))).status_code == 204
    assert await mongo_db.users.count_documents({"clerk_id": "user_alice"}) == 0
    for name in ("facts", "tables", "people", "jobs", "daily_usage"):
        assert await mongo_db[name].count_documents({"user_id": alice["_id"]}) == 0
    assert await mongo_db.users.count_documents({"clerk_id": "user_bob"}) == 1
