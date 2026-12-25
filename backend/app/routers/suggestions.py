"""Contribution write-path endpoints (API contract §3).

- `POST /utilities/suggest` — the **single write path** for map data (create/edit/delete a
  point). A regular USER's submission is stored `PENDING` (**202**); a MODERATOR/ADMIN's is
  recorded already `APPROVED` (`reviewed_by = self`) and **merged immediately** via
  `apply_suggestion` (**201** with the affected `point_id`). This is also the moderator/admin
  **delete button** on the utility card — a `DELETE_POINT` that auto-approves; there is no REST
  `DELETE`. An `EDIT_POINT`/`DELETE_POINT` is **409** when the caller already has a PENDING
  suggestion for that point (staff exempt — theirs never queue).
- `GET /me/suggestions` — the caller's own submissions and their resolution status.

Kept in its own router (not `utilities.py`, which owns reads + voting) so the contribution
path is cohesive. Both handlers are thin wrappers over `app.db.suggestions`: `suggest` calls
`submit_suggestion` — which owns the DB-dependent validation, the upload claim, the staff
auto-merge and the commit — and only maps the outcome onto 201 vs 202; `list_my_suggestions` calls
`list_my_suggestions_page` and only shapes its rows. The submit service is shared so the
console's point screens submit through the *same* path instead of a second one.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.ratelimit import rate_limit
from app.db.models import SuggestionStatus, User
from app.db.session import get_db
from app.db.suggestions import list_my_suggestions_page, submit_suggestion
from app.schemas.common import error_responses
from app.schemas.suggestions import (
    MySuggestionItem,
    MySuggestionsResponse,
    SuggestRequest,
    SuggestResponse,
)

router = APIRouter(
    tags=["suggestions"], responses=error_responses(400, 401, 403, 404, 409, 413, 429, 500, 503)
)


@router.post(
    "/utilities/suggest",
    response_model=SuggestResponse,
    response_model_exclude_none=True,
    # Moderators/admins are exempt: this is the *only* write path for point data, and their
    # submissions auto-merge — a curation session fixing more than 20 points in an hour is the
    # job, not abuse.
    dependencies=[Depends(rate_limit("suggest", key="user", exempt_elevated=True))],
)
def suggest(
    body: SuggestRequest,
    response: Response,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> SuggestResponse:
    """Submit a create/edit/delete suggestion (202 for users; 201 auto-merge for mods/admins)."""
    outcome = submit_suggestion(db, body=body, user=user)
    if outcome.merged:
        response.status_code = status.HTTP_201_CREATED
        return SuggestResponse(message="Applied.", point_id=outcome.point_id)
    response.status_code = status.HTTP_202_ACCEPTED
    return SuggestResponse(message="Suggestion submitted.")


@router.get("/me/suggestions", response_model=MySuggestionsResponse)
def list_my_suggestions(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: Annotated[SuggestionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MySuggestionsResponse:
    """List the caller's own suggestions (newest first), optionally filtered by status."""
    rows, total = list_my_suggestions_page(
        db, user_id=user.id, status=status_filter, limit=limit, offset=offset
    )
    items = [MySuggestionItem.from_row(row, point_name) for row, point_name in rows]
    return MySuggestionsResponse(items=items, total=total)
