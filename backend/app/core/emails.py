"""Email address handling for account identity.

Pure helpers (no FastAPI/DB imports), used wherever `users.email` is written or looked up so
stored values and query keys agree.
"""


def normalize_email(email: str) -> str:
    """Canonical form for `users.email` (the account identity).

    Emails are treated case-insensitively: trim surrounding whitespace and lower-case, so a
    single account isn't fragmented by casing across login, admin-bootstrap, and (later) OAuth.
    """
    return email.strip().lower()
