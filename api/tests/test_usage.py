"""Daily usage against a real Mongo (skipped without TEST_MONGODB_URI)."""

import asyncio

import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from shortlist import monid, monid_service, usage

pytestmark = pytest.mark.anyio
E = "sft/free/linkedin/enrich"


async def test_reserve_stops_at_limit(mongo_db):
    user = ObjectId()
    results = [await usage.reserve(mongo_db, user, E, 30) for _ in range(32)]
    assert results.count(True) == 30 and results[-1] is False
    assert (await usage.used_today(mongo_db, user))[E] == 30


async def test_concurrent_reserves_never_exceed_limit(mongo_db):
    user = ObjectId()
    results = await asyncio.gather(*(usage.reserve(mongo_db, user, E, 30) for _ in range(45)))
    assert results.count(True) == 30
    assert (await usage.used_today(mongo_db, user))[E] == 30


async def test_users_and_days_are_separate(mongo_db):
    a, b = ObjectId(), ObjectId()
    for _ in range(30):
        await usage.reserve(mongo_db, a, E, 30, date="2026-12-17")
    assert await usage.reserve(mongo_db, a, E, 30, date="2026-12-17") is False
    assert await usage.reserve(mongo_db, b, E, 30, date="2026-12-17") is True
    assert await usage.reserve(mongo_db, a, E, 30, date="2026-12-18") is True


async def test_release_and_mark_exhausted(mongo_db):
    user = ObjectId()
    await usage.reserve(mongo_db, user, E, 30)
    await usage.release(mongo_db, user, E)
    assert (await usage.used_today(mongo_db, user))[E] == 0
    await usage.mark_exhausted(mongo_db, user, E, 30)
    assert await usage.reserve(mongo_db, user, E, 30) is False


async def test_same_person_cannot_be_added_twice(mongo_db):
    doc = {"user_id": ObjectId(), "table_id": ObjectId(), "linkedin_url": "https://www.linkedin.com/in/invented"}
    await mongo_db.people.insert_one(dict(doc))
    with pytest.raises(DuplicateKeyError):
        await mongo_db.people.insert_one(dict(doc))


class FakeClient:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = 0

    async def run(self, provider, endpoint, body):
        self.calls += 1
        return monid.RunResult(self.outcome, provider_status=429 if self.outcome is monid.Outcome.RATE_LIMITED else 200)


async def test_monid_429_is_the_truth(mongo_db):
    user = ObjectId()
    await monid_service.run_counted(mongo_db, user, monid.LINKEDIN_ENRICH, {"url": "x"}, client=FakeClient(monid.Outcome.RATE_LIMITED))
    assert (await usage.used_today(mongo_db, user))[E] == 30
    with pytest.raises(monid_service.DailyLimitReached):
        await monid_service.run_counted(mongo_db, user, monid.LINKEDIN_ENRICH, {"url": "x"}, client=FakeClient(monid.Outcome.OK))


async def test_fetch_is_not_counted(mongo_db):
    user = ObjectId()
    await monid_service.run_counted(mongo_db, user, monid.FETCH_PAGE, {"urls": ["https://example.com"]}, client=FakeClient(monid.Outcome.OK))
    assert await usage.used_today(mongo_db, user) == {}


async def test_no_key_gives_the_call_back(mongo_db):
    user = ObjectId()
    await mongo_db.users.insert_one({"_id": user, "clerk_id": "user_x"})
    with pytest.raises(monid_service.NoMonidKey):
        await monid_service.run_counted(mongo_db, user, monid.LINKEDIN_ENRICH, {"url": "x"})
    assert (await usage.used_today(mongo_db, user)).get(E, 0) == 0


async def test_disallowed_endpoint_refused_before_counting(mongo_db):
    user = ObjectId()
    with pytest.raises(monid.NotAllowed):
        await monid_service.run_counted(mongo_db, user, ("sft", "/paid/thing"), {})
    assert await usage.used_today(mongo_db, user) == {}
