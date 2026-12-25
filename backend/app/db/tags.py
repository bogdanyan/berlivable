"""Tag vocabulary writes (shared with the console).

One function, for the reason suggestions have one service: `POST /tags` and the console's tag
screen must not be two implementations of an **append-only** vocabulary. The subtlety worth sharing
is small but real — the duplicate pre-check exists for the message, the unique constraint exists
for the race, and only the pair of them gives a moderator "that name is taken" instead of a 500.

There is deliberately no update and no delete: `tags.name` is a machine key stored inside
suggestion payloads and client-side filters (see `backend/CLAUDE.md` *Writes*).
"""

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import conflict
from app.db.models import Tag

logger = logging.getLogger(__name__)


def add_tag(session: Session, *, name: str, display_name: str) -> Tag:
    """Append a tag to the vocabulary and commit, or raise the 409 conflict envelope.

    Commits, unlike most of this layer: both callers want the row usable immediately (the API
    returns it, the console redirects to a page that lists it) and neither has anything else in
    the transaction.
    """
    # Pre-check for the ordinary duplicate so the caller gets the specific message; the unique
    # constraint below still arbitrates a concurrent insert this misses.
    if _name_taken(session, name):
        raise conflict("Tag name already exists.")

    tag = Tag(name=name, display_name=display_name)
    session.add(tag)
    try:
        session.flush()
    except IntegrityError as exc:
        # Only reachable on a race with another moderator creating the same name in between.
        # The rollback is what makes the 409 *recoverable*: the console catches it and re-renders
        # the tag list from this same session, and a session left in a failed transaction answers
        # every subsequent query with `PendingRollbackError` — a 500 page instead of the inline
        # "that name is taken" this branch exists to produce.
        session.rollback()
        logger.info("Tag-insert raced on a duplicate name: %s", name)
        raise conflict("Tag name already exists.") from exc

    session.commit()  # get_db does not commit for us
    session.refresh(tag)  # load the server-generated id
    return tag


def _name_taken(session: Session, name: str) -> bool:
    """Its own function so a test can stand where the race does — see `test_panel_users`."""
    return session.scalar(select(Tag.id).where(Tag.name == name)) is not None
