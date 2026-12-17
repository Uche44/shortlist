"""Run Monid calls for a signed-in user, with their own key and daily usage counted."""

from __future__ import annotations

from typing import Any

from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase

from shortlist import crypto, monid, usage


class NoMonidKey(Exception):
    pass


class DailyLimitReached(Exception):
    pass


def endpoint_name(endpoint: tuple[str, str]) -> str:
    return f"{endpoint[0]}{endpoint[1]}"


async def user_key(db: AsyncDatabase, user_id: ObjectId) -> str:
    user = await db.users.find_one({"_id": user_id}, {"monid_key_encrypted": 1})
    if not user or not user.get("monid_key_encrypted"):
        raise NoMonidKey()
    return crypto.decrypt(user["monid_key_encrypted"], str(user_id))


async def run_counted(
    db: AsyncDatabase,
    user_id: ObjectId,
    endpoint: tuple[str, str],
    body: dict[str, Any],
    *,
    client: monid.MonidClient | None = None,
) -> monid.RunResult:
    monid.check_allowed(*endpoint)
    name = endpoint_name(endpoint)
    counted = endpoint in monid.DAILY_LIMITED
    if counted and not await usage.reserve(db, user_id, name, usage.MONID_DAILY_LIMIT):
        raise DailyLimitReached()

    try:
        if client is None:
            async with monid.MonidClient(await user_key(db, user_id)) as c:
                result = await c.run(*endpoint, body)
        else:
            result = await client.run(*endpoint, body)
    except NoMonidKey:
        if counted:
            await usage.release(db, user_id, name)
        raise
    # On other errors we keep the reservation: Monid may have counted the call.

    if counted and result.outcome is monid.Outcome.RATE_LIMITED:
        await usage.mark_exhausted(db, user_id, name, usage.MONID_DAILY_LIMIT)
    return result
