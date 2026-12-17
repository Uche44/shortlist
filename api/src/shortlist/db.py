"""MongoDB access. Use `Scoped` for anything that belongs to a user (rule 8)."""

from __future__ import annotations

from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, AsyncMongoClient, IndexModel
from pymongo.asynchronous.database import AsyncDatabase

from shortlist import config

# Collections that hold a user's data. "Delete all my details" empties these.
USER_COLLECTIONS = ("facts", "tables", "people", "jobs", "daily_usage")

INDEXES: dict[str, list[IndexModel]] = {
    "users": [IndexModel([("clerk_id", ASCENDING)], unique=True)],
    "facts": [IndexModel([("user_id", ASCENDING)])],
    "tables": [IndexModel([("user_id", ASCENDING)])],
    "people": [
        IndexModel([("table_id", ASCENDING), ("linkedin_url", ASCENDING)], unique=True),
        IndexModel([("user_id", ASCENDING), ("table_id", ASCENDING)]),
    ],
    "jobs": [
        IndexModel([("status", ASCENDING), ("run_after", ASCENDING)]),
        IndexModel([("user_id", ASCENDING)]),
    ],
    "daily_usage": [IndexModel([("user_id", ASCENDING), ("endpoint", ASCENDING), ("date", ASCENDING)], unique=True)],
    "do_not_contact": [IndexModel([("hash", ASCENDING)], unique=True)],
}

_client: AsyncMongoClient | None = None


def client() -> AsyncMongoClient:
    global _client
    if _client is None:
        _client = AsyncMongoClient(config.require_env("MONGODB_URI"), tz_aware=True)
    return _client


def database() -> AsyncDatabase:
    return client()[config.env("MONGODB_DB", "shortlist")]


async def ensure_indexes(db: AsyncDatabase) -> None:
    for name, indexes in INDEXES.items():
        await db[name].create_indexes(indexes)


async def close() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None


def object_id(value: str) -> ObjectId | None:
    return ObjectId(value) if ObjectId.is_valid(value) else None


class Scoped:
    """Every read and write adds `user_id`, so one user can't touch another's data."""

    def __init__(self, db: AsyncDatabase, user_id: ObjectId) -> None:
        self._db = db
        self.user_id = user_id

    def _filter(self, flt: dict[str, Any] | None) -> dict[str, Any]:
        return {**(flt or {}), "user_id": self.user_id}

    async def find_one(self, coll: str, flt: dict[str, Any] | None = None) -> dict[str, Any] | None:
        return await self._db[coll].find_one(self._filter(flt))

    async def find(self, coll: str, flt: dict[str, Any] | None = None, *, limit: int = 500) -> list[dict[str, Any]]:
        return await self._db[coll].find(self._filter(flt)).limit(limit).to_list()

    async def insert(self, coll: str, doc: dict[str, Any]) -> ObjectId:
        result = await self._db[coll].insert_one({**doc, "user_id": self.user_id})
        return result.inserted_id

    async def update_one(self, coll: str, flt: dict[str, Any], update: dict[str, Any]) -> int:
        result = await self._db[coll].update_one(self._filter(flt), update)
        return result.matched_count

    async def delete_many(self, coll: str, flt: dict[str, Any] | None = None) -> int:
        result = await self._db[coll].delete_many(self._filter(flt))
        return result.deleted_count
