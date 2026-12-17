"""Verify the Clerk session JWT on every request.

Settings:
  CLERK_ISSUER               your Clerk Frontend API URL, e.g. https://example.clerk.accounts.dev
  CLERK_AUTHORIZED_PARTIES   comma-separated origins allowed in the `azp` claim, e.g. http://localhost:3000
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

from shortlist import config

JWKS_TTL = 3600.0
JWKS_MIN_REFRESH = 30.0  # don't let unknown `kid`s make us hammer Clerk
LEEWAY = 5  # seconds of clock skew


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class ClerkSettings:
    issuer: str
    authorized_parties: frozenset[str]

    @classmethod
    def from_env(cls) -> ClerkSettings:
        issuer = config.require_env("CLERK_ISSUER").rstrip("/")
        parties = frozenset(p.strip().rstrip("/") for p in (config.env("CLERK_AUTHORIZED_PARTIES") or "").split(",") if p.strip())
        if not parties:
            raise RuntimeError("CLERK_AUTHORIZED_PARTIES is not set (e.g. http://localhost:3000)")
        return cls(issuer, parties)


class JWKSCache:
    def __init__(self, url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._url = url
        self._transport = transport
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0

    async def get(self, kid: str) -> Any:
        age = time.monotonic() - self._fetched_at
        if kid not in self._keys or age > JWKS_TTL:
            if age > JWKS_MIN_REFRESH or not self._keys:
                await self._refresh()
        if kid not in self._keys:
            raise AuthError("Unknown signing key")
        return self._keys[kid]

    async def _refresh(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=10.0, transport=self._transport) as http:
                resp = await http.get(self._url)
            resp.raise_for_status()
            keys = resp.json().get("keys", [])
        except (httpx.HTTPError, ValueError):
            raise AuthError("Couldn't load Clerk signing keys") from None
        self._keys = {k["kid"]: jwt.PyJWK(k).key for k in keys if k.get("kid") and k.get("kty") == "RSA"}
        self._fetched_at = time.monotonic()


class ClerkVerifier:
    def __init__(self, settings: ClerkSettings, jwks: JWKSCache | None = None) -> None:
        self.settings = settings
        self.jwks = jwks or JWKSCache(f"{settings.issuer}/.well-known/jwks.json")

    async def verify(self, token: str) -> str:
        """Return the Clerk user id (`sub`) or raise AuthError."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("Malformed token") from None
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise AuthError("Unexpected token algorithm")
        key = await self.jwks.get(header["kid"])
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self.settings.issuer,
                leeway=LEEWAY,
                options={"require": ["exp", "nbf", "iat", "iss", "sub"], "verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise AuthError(f"Invalid token ({type(exc).__name__})") from None
        azp = claims.get("azp")
        if azp is not None and azp.rstrip("/") not in self.settings.authorized_parties:
            raise AuthError("Token is for another site")
        if claims.get("sts") == "pending":
            raise AuthError("Session is not active")
        sub = claims["sub"]
        if not isinstance(sub, str) or not sub.startswith("user_"):
            raise AuthError("Token has no user")
        return sub
