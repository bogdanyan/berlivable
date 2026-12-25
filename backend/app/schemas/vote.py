"""Request schema for `POST /utilities/{point_id}/vote` (API contract §3).

The request carries a **three-state** action: `LIKE` / `DISLIKE` / `NONE`. `NONE` clears the
caller's vote (deletes the `user_votes` row), so it is *not* one of the persisted
`vote_type` values — the stored column (`app.db.models.VoteType`) only ever holds
`LIKE`/`DISLIKE`. That's why this is its own request-only enum rather than the model's.

The acknowledgement reuses `MessageResponse` (`app.schemas.common`).
"""

from enum import StrEnum

from pydantic import BaseModel


class VoteAction(StrEnum):
    LIKE = "LIKE"
    DISLIKE = "DISLIKE"
    NONE = "NONE"  # clears the caller's vote


class VoteRequest(BaseModel):
    vote_type: VoteAction
