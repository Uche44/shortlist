import time

import jwt
import pytest

from shortlist import auth

ISSUER = "https://invented-app.clerk.accounts.dev"


@pytest.mark.anyio
async def test_valid_token(clerk, verifier):
    assert await verifier.verify(clerk.token()) == "user_alice"


@pytest.mark.anyio
async def test_jwks_is_cached(clerk, verifier):
    await verifier.verify(clerk.token())
    await verifier.verify(clerk.token(sub="user_bob"))
    assert clerk.jwks_requests == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": int(time.time()) - 120},
        {"nbf": int(time.time()) + 120},
        {"iss": "https://evil.example"},
        {"azp": "https://evil.example"},
        {"sub": "org_123"},
        {"sts": "pending"},
    ],
)
async def test_rejected_claims(clerk, verifier, overrides):
    with pytest.raises(auth.AuthError):
        await verifier.verify(clerk.token(**overrides))


@pytest.mark.anyio
async def test_rejects_other_signing_key(clerk, verifier):
    from cryptography.hazmat.primitives.asymmetric import rsa

    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    token = jwt.encode({"sub": "user_x", "iss": ISSUER, "iat": now, "nbf": now, "exp": now + 60}, other, algorithm="RS256", headers={"kid": clerk.kid})
    with pytest.raises(auth.AuthError):
        await verifier.verify(token)


@pytest.mark.anyio
async def test_rejects_hs256_and_none(clerk, verifier):
    now = int(time.time())
    claims = {"sub": "user_x", "iss": ISSUER, "iat": now, "nbf": now, "exp": now + 60}
    hs = jwt.encode(claims, "an-hmac-secret-that-is-32-bytes!", algorithm="HS256", headers={"kid": clerk.kid})
    none = jwt.encode(claims, None, algorithm="none", headers={"kid": clerk.kid})
    for token in (hs, none, "not-a-jwt"):
        with pytest.raises(auth.AuthError):
            await verifier.verify(token)


@pytest.mark.anyio
async def test_unknown_kid(clerk, verifier):
    now = int(time.time())
    token = jwt.encode({"sub": "user_x", "iss": ISSUER, "iat": now, "nbf": now, "exp": now + 60}, clerk.key, algorithm="RS256", headers={"kid": "other"})
    with pytest.raises(auth.AuthError):
        await verifier.verify(token)
