"""Password hashing & policy for local (email/password) accounts.

argon2id via **argon2-cffi**. Pure module — no FastAPI or DB imports — so it stays trivially
unit-testable, mirroring `app.core.security`.

Hashes only ever leave here as strings (PHC-format `$argon2id$...`), stored in
`users.password_hash`; plaintext is never persisted or logged. A tiny CLI
(`python -m app.core.passwords <plaintext>`) prints a hash for the `ADMIN_PASSWORD_HASH`
bootstrap env var, so plaintext never has to live in config.
"""

import sys

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

# Default parameters are argon2id with sensible memory/time costs.
_hasher = PasswordHasher()

# Minimal password policy — the API contract only says "weak new password" -> 400.
MIN_PASSWORD_LENGTH = 8


def hash_password(plain: str) -> str:
    """Return an argon2id PHC-format hash of the given plaintext password."""
    return _hasher.hash(plain)


def verify_password(plain: str, stored_hash: str) -> bool:
    """Return True iff `plain` matches `stored_hash`; False on any mismatch/invalid hash."""
    try:
        return _hasher.verify(stored_hash, plain)
    except (Argon2Error, InvalidHashError):
        # VerifyMismatchError (wrong password) subclasses Argon2Error; InvalidHashError
        # (malformed/empty stored hash) subclasses ValueError, so both are caught explicitly.
        return False


def is_strong_password(plain: str) -> bool:
    """Strength check: at least `MIN_PASSWORD_LENGTH` characters."""
    return len(plain) >= MIN_PASSWORD_LENGTH


def main() -> None:
    """CLI: hash a plaintext password so an operator can set `ADMIN_PASSWORD_HASH`."""
    if len(sys.argv) != 2:
        sys.exit("usage: python -m app.core.passwords <plaintext-password>")
    print(hash_password(sys.argv[1]))


if __name__ == "__main__":
    main()
