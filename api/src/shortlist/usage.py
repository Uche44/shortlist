"""Daily call counting. Reserve with one atomic update; never read-then-write.

Our count can drift if the user also uses their Monid key elsewhere, so a 429
from Monid is the truth: `mark_exhausted` then sets the count to the limit.
"""

from __future__ import annotations

from datetime import UTC, datetime

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from shortlist import config

MONID_DAILY_LIMIT = 30
AI = "ai"


def usage_date(now: datetime | None = None) -> str:
    # Monid doesn't say when its daily limit resets; UTC midnight is a guess to confirm.
    return (now or datetime.now(UTC)).strftime("%Y-%m-%d")


def ai_daily_cap() -> int:
    return int(config.env("AI_DAILY_CAP_PER_USER", "200"))


async def reserve(db: AsyncDatabase, user_id: ObjectId, endpoint: str, limit: int, *, date: str | None = None) -> bool:
    """Take one call from today's allowance. False when none are left."""
    flt = {"user_id": user_id, "endpoint": endpoint, "date": date or usage_date(), "count": {"$lt": limit}}
    for _ in range(2):  # two first calls of the day can race on the insert; the loser retries once
        try:
            await db.daily_usage.find_one_and_update(flt, {"$inc": {"count": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
            return True
        except DuplicateKeyError:
            # Either the limit is reached (filter didn't match, upsert hit the unique index)
            # or another request inserted today's row first. Check which.
            row = await db.daily_usage.find_one({k: v for k, v in flt.items() if k != "count"})
            if row and row["count"] >= limit:
                return False
    return False


async def release(db: AsyncDatabase, user_id: ObjectId, endpoint: str, *, date: str | None = None) -> None:
    """Give a reserved call back when it was never sent."""
    await db.daily_usage.update_one(
        {"user_id": user_id, "endpoint": endpoint, "date": date or usage_date(), "count": {"$gt": 0}},
        {"$inc": {"count": -1}},
    )


async def mark_exhausted(db: AsyncDatabase, user_id: ObjectId, endpoint: str, limit: int, *, date: str | None = None) -> None:
    await db.daily_usage.update_one(
        {"user_id": user_id, "endpoint": endpoint, "date": date or usage_date()},
        {"$max": {"count": limit}},
        upsert=True,
    )


async def used_today(db: AsyncDatabase, user_id: ObjectId, *, date: str | None = None) -> dict[str, int]:
    rows = await db.daily_usage.find({"user_id": user_id, "date": date or usage_date()}).to_list()
    return {row["endpoint"]: row["count"] for row in rows}
