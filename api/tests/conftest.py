import base64
import os
import secrets
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://invented-app.clerk.accounts.dev"
ORIGIN = "http://localhost:3000"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("KEY_ENCRYPTION_SECRET", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
    monkeypatch.setenv("CLERK_ISSUER", ISSUER)
    monkeypatch.setenv("CLERK_AUTHORIZED_PARTIES", ORIGIN)


# --- a fake Clerk ------------------------------------------------------------


class FakeClerk:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "ins_test_kid"
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.jwks = {"keys": [{**jwk, "kid": self.kid, "alg": "RS256", "use": "sig"}]}
        self.jwks_requests = 0

    def transport(self):
        def handler(request):
            self.jwks_requests += 1
            assert str(request.url) == f"{ISSUER}/.well-known/jwks.json"
            return httpx.Response(200, json=self.jwks)

        return httpx.MockTransport(handler)

    def token(self, sub="user_alice", **overrides):
        now = int(time.time())
        claims = {"sub": sub, "iss": ISSUER, "azp": ORIGIN, "iat": now, "nbf": now, "exp": now + 60, "sid": "sess_x", **overrides}
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})


@pytest.fixture
def clerk():
    return FakeClerk()


@pytest.fixture
def verifier(clerk):
    from shortlist import auth

    settings = auth.ClerkSettings.from_env()
    return auth.ClerkVerifier(settings, auth.JWKSCache(f"{ISSUER}/.well-known/jwks.json", transport=clerk.transport()))


# --- a real Mongo, only when TEST_MONGODB_URI is set ---------------------------


@pytest.fixture
async def mongo_db():
    uri = os.environ.get("TEST_MONGODB_URI")
    if not uri:
        pytest.skip("TEST_MONGODB_URI not set (run: docker compose run --rm test)")
    from pymongo import AsyncMongoClient

    from shortlist import db

    client = AsyncMongoClient(uri, tz_aware=True)
    database = client[f"test_{uuid.uuid4().hex[:10]}"]
    await db.ensure_indexes(database)
    yield database
    await client.drop_database(database.name)
    await client.close()


@pytest.fixture
async def api(mongo_db, verifier):
    from shortlist import server

    app = server.create_app(lifespan_enabled=False)
    app.dependency_overrides[server.get_db] = lambda: mongo_db
    app.dependency_overrides[server.get_verifier] = lambda: verifier
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client
