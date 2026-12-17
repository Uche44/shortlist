"""Monid REST client. Only the free endpoints in ALLOWED can ever be called.

Response shapes were confirmed with live calls on 2026-12-17; invented copies
are in tests/fixtures/. Re-run `python -m shortlist.m1.probe` to check again.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx

BASE_URL = "https://api.monid.ai/v1"
# /run can answer synchronously after a long lookup: search-by-description and
# people/enrich take 55-85 s at p95 (from /inspect metrics, 2026-12-17).
TIMEOUT = httpx.Timeout(150.0, connect=10.0)

SEARCH_BY_DESCRIPTION = ("sft", "/free/people/search-by-description")
LINKEDIN_SEARCH = ("sft", "/free/linkedin/search")
LINKEDIN_ENRICH = ("sft", "/free/linkedin/enrich")
WORK_EMAIL = ("sft", "/free/people/enrich")
FETCH_PAGE = ("tinyfish", "/free/fetch")

ALLOWED: frozenset[tuple[str, str]] = frozenset(
    {SEARCH_BY_DESCRIPTION, LINKEDIN_SEARCH, LINKEDIN_ENRICH, WORK_EMAIL, FETCH_PAGE}
)
# These share the 30-calls-a-day limit per endpoint.
DAILY_LIMITED = frozenset({SEARCH_BY_DESCRIPTION, LINKEDIN_SEARCH, LINKEDIN_ENRICH, WORK_EMAIL})


class MonidError(Exception):
    """A Monid call failed. Never includes the API key."""


class NotAllowed(MonidError):
    pass


class KeyRejected(MonidError):
    pass


class Outcome(StrEnum):
    OK = "ok"  # provider answered 2xx: use `output`
    NOT_FOUND = "not_found"  # provider 404: a normal result
    RATE_LIMITED = "rate_limited"  # provider 429: daily limit, try tomorrow
    FAILED = "failed"  # anything else: offer a retry


@dataclass
class RunResult:
    outcome: Outcome
    output: Any = None
    provider_status: int | None = None
    run_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


def check_allowed(provider: str, endpoint: str) -> None:
    if (provider, endpoint) not in ALLOWED:
        raise NotAllowed(f"Monid endpoint not allowed: {provider} {endpoint}")


class MonidClient:
    def __init__(
        self,
        api_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_every: float = 3.0,
        max_wait: float = 240.0,
    ) -> None:
        if not api_key.startswith("monid_live_"):
            raise MonidError("That doesn't look like a Monid key (it should start with monid_live_)")
        self._http = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=TIMEOUT,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        self._poll_every = poll_every
        self._max_wait = max_wait

    async def __aenter__(self) -> MonidClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def inspect(self, provider: str, endpoint: str) -> dict[str, Any]:
        check_allowed(provider, endpoint)
        resp = await self._post("/inspect", {"provider": provider, "endpoint": endpoint})
        if resp.status_code in (401, 403):
            raise KeyRejected("Monid rejected the key")
        if resp.status_code != 200:
            raise MonidError(f"Monid /inspect returned HTTP {resp.status_code}")
        return resp.json()

    async def run(self, provider: str, endpoint: str, body: dict[str, Any]) -> RunResult:
        check_allowed(provider, endpoint)
        resp = await self._post("/run", {"provider": provider, "endpoint": endpoint, "input": {"body": body}})
        if resp.status_code == 429:
            return RunResult(Outcome.RATE_LIMITED, provider_status=429)
        if resp.status_code >= 500:
            # e.g. people/enrich answers 503 when busy; Monid says retry a minute later
            return RunResult(Outcome.FAILED, provider_status=resp.status_code)
        if resp.status_code not in (200, 202):
            raise MonidError(f"Monid /run returned HTTP {resp.status_code}")
        data = resp.json()
        if resp.status_code == 200:
            return _parse_run(data)
        run_id = data.get("runId") or data.get("id")
        if not run_id:
            raise MonidError("Monid said the run is in progress but gave no run id")
        return await self._wait(str(run_id))

    async def _wait(self, run_id: str) -> RunResult:
        deadline = time.monotonic() + self._max_wait
        while True:
            await asyncio.sleep(self._poll_every)
            try:
                resp = await self._http.get(f"/runs/{run_id}")
            except httpx.HTTPError as exc:
                raise MonidError(f"Couldn't reach Monid ({type(exc).__name__})") from None
            if resp.status_code != 200:
                raise MonidError(f"Monid /runs returned HTTP {resp.status_code}")
            data = resp.json()
            if str(data.get("status", "")).upper() in ("COMPLETED", "FAILED"):
                return _parse_run(data)
            if time.monotonic() > deadline:
                return RunResult(Outcome.FAILED, run_id=run_id, raw=data)

    async def _post(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        try:
            return await self._http.post(path, json=payload)
        except httpx.HTTPError as exc:
            raise MonidError(f"Couldn't reach Monid ({type(exc).__name__})") from None


def _parse_run(data: dict[str, Any]) -> RunResult:
    """COMPLETED only means the provider answered; providerResponse.httpStatus says how."""
    run_id = data.get("runId") or data.get("id")
    status = str(data.get("status", "COMPLETED")).upper()
    provider_response = data.get("providerResponse") or {}
    http_status = provider_response.get("httpStatus")
    output = data.get("output", provider_response.get("body"))
    if status == "FAILED" or http_status is None:
        return RunResult(Outcome.FAILED, output, http_status, run_id, data)
    if 200 <= http_status < 300:
        return RunResult(Outcome.OK, output, http_status, run_id, data)
    if http_status == 404:
        return RunResult(Outcome.NOT_FOUND, None, http_status, run_id, data)
    if http_status == 429:
        return RunResult(Outcome.RATE_LIMITED, None, http_status, run_id, data)
    return RunResult(Outcome.FAILED, None, http_status, run_id, data)
