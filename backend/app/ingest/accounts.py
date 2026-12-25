"""The importer's identity: one MODERATOR service account, get-or-create.

Every point an import writes is attributed to it, which is what makes an imported place
indistinguishable from a staff-authored one *in mechanism* (rule 1: the importer is a client of the
write path) and perfectly distinguishable *in provenance* — `created_by` names this account, and
the moderation history carries its submissions like anyone else's.

⚠️ **A reserved-TLD address** (RFC 2606 `.invalid`). Google sign-in locates an account by verified
email, so a real-looking domain would mean a mailbox someone could one day own resolving to a
MODERATOR seat. `.invalid` can never be registered and never verified, and the row carries no
`password_hash`, so neither sign-in path can reach it: this account is reachable only from inside
this process.

MODERATOR rather than ADMIN, deliberately: staff auto-merge is all the importer needs, and nothing
here should be able to change a role or empty the admin seat.
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.emails import normalize_email
from app.core.logging import EventCategory, log_event
from app.db.accounts import add_user
from app.db.models import User, UserRole

logger = logging.getLogger(__name__)

#: ⚠️ Never change this: it *is* the identity, and a new address would silently create a second
#: account while the points stay attributed to the first.
IMPORTER_EMAIL = "importer@berlivable.invalid"
IMPORTER_USERNAME = "Berlivable Import"
IMPORTER_NAME = "Berlivable"
IMPORTER_SURNAME = "Import"


def importer_account(session: Session) -> User:
    """The account imports write as, created on first use. Flushes; the caller commits.

    Get-or-create by email, like the Google path — a run must not need a provisioning step, and two
    runs racing on an empty database are arbitrated by `users.email`'s unique constraint rather than
    by checking first.

    ⚠️ The loser of that race has to **read the winner's row**, not crash. `add_user` re-raises an
    email collision by design (it only retries a *generated* username), but it rolls its SAVEPOINT
    back first, so the session is still usable and the winning transaction has committed by the
    time the constraint fired — one more select finds it.
    """
    email = normalize_email(IMPORTER_EMAIL)
    user = session.scalar(select(User).where(User.email == email))
    if user is not None:
        return user

    try:
        user = add_user(
            session,
            email=email,
            role=UserRole.MODERATOR,
            name=IMPORTER_NAME,
            surname=IMPORTER_SURNAME,
            supplied_username=IMPORTER_USERNAME,
        )
    except IntegrityError:
        user = session.scalar(select(User).where(User.email == email))
        if user is None:
            raise  # not the race, then — a genuine constraint failure nobody should swallow
        return user
    log_event(
        logger,
        logging.INFO,
        "account_created",
        EventCategory.IDENTITY,
        "importer service account provisioned: user_id=%s",
        user.id,
        user_id=user.id,
        # A third value beside `self-registration` and `admin`: this one is provisioned by code,
        # and a MODERATOR appearing with no actor behind it should be answerable from the logs.
        provisioned_by="ingest",
    )
    return user
