import pytest

from shortlist import crypto


def test_roundtrip_and_not_plaintext():
    token = crypto.encrypt("monid_live_secret", "user1")
    assert "monid_live_secret" not in token
    assert crypto.decrypt(token, "user1") == "monid_live_secret"


def test_bound_to_user():
    token = crypto.encrypt("monid_live_secret", "user1")
    with pytest.raises(crypto.KeyDecryptError):
        crypto.decrypt(token, "user2")


def test_nonce_differs():
    assert crypto.encrypt("k", "u") != crypto.encrypt("k", "u")


def test_bad_secret(monkeypatch):
    monkeypatch.setenv("KEY_ENCRYPTION_SECRET", "short")
    with pytest.raises(RuntimeError, match="32 random bytes"):
        crypto.encrypt("k", "u")
