"""Unit tests for the argon2id password helpers (no DB)."""

from app.core.passwords import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    is_strong_password,
    verify_password,
)


def test_hash_verify_roundtrip() -> None:
    hashed = hash_password("correct-horse-battery")
    assert hashed != "correct-horse-battery"  # never plaintext
    assert hashed.startswith("$argon2id$")
    assert verify_password("correct-horse-battery", hashed) is True


def test_verify_rejects_wrong_password() -> None:
    hashed = hash_password("correct-horse-battery")
    assert verify_password("wrong", hashed) is False


def test_verify_rejects_malformed_hash() -> None:
    assert verify_password("anything", "not-a-real-hash") is False


def test_hash_is_salted_unique() -> None:
    # argon2 embeds a random salt, so the same plaintext hashes differently each time.
    assert hash_password("same") != hash_password("same")


def test_password_strength_boundary() -> None:
    assert is_strong_password("x" * MIN_PASSWORD_LENGTH) is True
    assert is_strong_password("x" * (MIN_PASSWORD_LENGTH - 1)) is False
