"""Public-handle (`users.username`) generation.

Every account carries a stable, unique `username` — a public handle needed by the future
comments feature. It is supplied at creation or, when omitted, generated here. Pure module (no
FastAPI/DB imports), mirroring `app.core.emails` / `app.core.passwords`.

Generation is **deterministic and race-proof**: the disambiguating suffix is derived from the
account's (already-unique) email, not from a random number plus a "is this taken?" DB lookup — so
there is no check-then-insert window. The DB `uq_users_username` constraint is the sole arbiter of
uniqueness; on the cryptographically negligible chance that two *different* emails yield the same
handle, the caller re-invokes with an incremented `salt` to get a different suffix (see the
insert-retry in `app.routers.users`).
"""

import hashlib
import re

from app.core.emails import normalize_email

# 6-digit numeric suffix (e.g. "JohnD481902"). Wide enough that same-base collisions across
# distinct emails are rare; the salt-based retry handles the residual case regardless.
_SUFFIX_DIGITS = 6
_SUFFIX_MODULUS = 10**_SUFFIX_DIGITS

# Keep the human-readable base from dominating the handle length.
_MAX_BASE_LENGTH = 20

_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


def _sanitize(value: str) -> str:
    """Strip everything but ASCII letters/digits (usernames are a simple handle charset)."""
    return _NON_ALNUM.sub("", value)


def _base(email: str, name: str | None, surname: str | None) -> str:
    """Human-readable stem: `Name` + first letter of surname, else the email local-part, else
    a plain fallback."""
    name_part = _sanitize(name or "")
    if name_part:
        surname_initial = _sanitize(surname or "")[:1]
        base = name_part + surname_initial
    else:
        base = _sanitize(email.split("@", 1)[0])
    base = base or "user"
    return base[:_MAX_BASE_LENGTH]


def generate_username(
    email: str, name: str | None = None, surname: str | None = None, *, salt: int = 0
) -> str:
    """Build a username handle for `email`, deterministically.

    The same `(email, salt)` always yields the same handle. `salt` is the escape hatch the
    insert-retry uses to obtain an alternative when a generated handle collides with a *different*
    account's handle at the DB constraint.
    """
    digest = hashlib.sha256(f"{normalize_email(email)}:{salt}".encode()).digest()
    suffix = int.from_bytes(digest[:4], "big") % _SUFFIX_MODULUS
    return f"{_base(email, name, surname)}{suffix:0{_SUFFIX_DIGITS}d}"
