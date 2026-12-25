"""Moderation review endpoints (API contract §5).

- `GET /moderation/suggestions` — the review queue.
- `PATCH /moderation/suggestions/{id}/resolve` — APPROVE (merge into the live map) or REJECT,
  persisting an optional `resolution_reason` the submitter later sees in `GET /me/suggestions`.

This is the second half of the write path: the submit router lets anyone *submit*, this lets a
moderator decide. Both handlers are thin: the queue query and the decision itself live in
`app.db.suggestions` (`list_suggestions_page` / `resolve_suggestion`), which the console screen
calls too — so there is exactly one implementation of "suggestion → live data" *and* one of "a
moderator decided".

Kept in its own router (the counterpart of `suggestions.py`, which owns the submitter's side) and
mounted under `settings.api_v1_prefix` like every other versioned router.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.deps import require_min_role
from app.db.models import (
    SuggestionStatus,
    User,
    UserRole,
)
from app.db.session import get_db
from app.db.suggestions import list_suggestions_page, resolve_suggestion
from app.schemas.common import MessageResponse, error_responses
from app.schemas.moderation import (
    ModerationSuggestionItem,
    ModerationSuggestionsResponse,
    ResolveAction,
    ResolveRequest,
)

router = APIRouter(
    tags=["moderation"], responses=error_responses(400, 401, 403, 404, 409, 413, 500, 503)
)


@router.get("/moderation/suggestions", response_model=ModerationSuggestionsResponse)
def list_suggestions(
    _moderator: Annotated[User, Depends(require_min_role(UserRole.MODERATOR))],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[SuggestionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ModerationSuggestionsResponse:
    """List suggestions for review (newest first), optionally filtered by status.

    Unfiltered by default — the queue view passes `status=PENDING`, while an audit view wants the
    resolved ones too.
    """
    rows, total = list_suggestions_page(db, status=status_filter, limit=limit, offset=offset)
    items = [ModerationSuggestionItem.from_row(row, username) for row, username in rows]
    return ModerationSuggestionsResponse(items=items, total=total)


@router.patch("/moderation/suggestions/{suggestion_id}/resolve", response_model=MessageResponse)
def resolve(
    body: ResolveRequest,
    moderator: Annotated[User, Depends(require_min_role(UserRole.MODERATOR))],
    db: Annotated[Session, Depends(get_db)],
    suggestion_id: Annotated[int, Path(ge=1)],
) -> MessageResponse:
    """Approve (and merge) or reject a pending suggestion.

    Everything that makes this correct — the row lock, the PENDING-only 409, merging *before* the
    bookkeeping, and the post-commit reference-checked object release — lives in
    `db.suggestions.resolve_suggestion`, which the console calls too. This handler is the JSON
    surface of it and nothing more. (Hence the name: `resolve_suggestion` belongs to the service.)
    """
    resolve_suggestion(
        db,
        suggestion_id=suggestion_id,
        moderator=moderator,
        approve=body.action is ResolveAction.APPROVE,
        reason=body.reason,
    )
    return MessageResponse(message="Suggestion resolved.")
