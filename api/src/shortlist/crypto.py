"""Encrypt users' Monid keys at rest (rule 2). AES-256-GCM, bound to the user id."""

from __future__ import annotations

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from shortlist import config

VERSION = "v1"


class KeyDecryptError(Exception):
    pass


def _aead() -> AESGCM:
    secret = config.require_env("KEY_ENCRYPTION_SECRET")
    try:
        raw = base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4))
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise RuntimeError(
            "KEY_ENCRYPTION_SECRET must be 32 random bytes, base64-encoded. "
            'Make one with: python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"'
        )
    return AESGCM(raw)


def check_secret() -> None:
    _aead()


def encrypt(plaintext: str, user_id: str) -> str:
    nonce = os.urandom(12)
    sealed = _aead().encrypt(nonce, plaintext.encode(), f"user:{user_id}".encode())
    return f"{VERSION}:" + base64.urlsafe_b64encode(nonce + sealed).decode()


def decrypt(token: str, user_id: str) -> str:
    version, _, payload = token.partition(":")
    if version != VERSION:
        raise KeyDecryptError("Unknown key format")
    blob = base64.urlsafe_b64decode(payload)
    try:
        return _aead().decrypt(blob[:12], blob[12:], f"user:{user_id}".encode()).decode()
    except InvalidTag:
        raise KeyDecryptError("Stored key can't be decrypted") from None
