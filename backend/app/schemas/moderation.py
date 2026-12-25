"""Wire schemas for the moderation review path (API contract §5).

`GET /moderation/suggestions` is the review queue and `PATCH /moderation/suggestions/{id}/resolve`
the decision on one item. Kept out of `schemas/suggestions.py` (the submitter's view of the same
table) because the two audiences differ: a moderator needs the proposed payload, the ownership
proof, and **who** submitted it — none of which `MySuggestionItem` exposes.

`ResolveAction` is a request-only enum (there is no `APPROVE` value in the DB; it maps to the
persisted `SuggestionStatus`), mirroring how `VoteAction` relates to the stored `VoteType`.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from app.core.storage import build_read_url
from app.db.models import SuggestionStatus, SuggestionType, UtilityPointSuggestion
from app.schemas.common import UtcDatetime

MAX_RESOLUTION_REASON_LENGTH = 1000


class ResolveAction(StrEnum):
    """A moderator's decision. APPROVE merges the suggestion into the live map; REJECT does not."""

    APPROVE = "APPROVE"
    REJECT = "REJECT"


class ResolveRequest(BaseModel):
    """`reason` is persisted to `utility_point_suggestions.resolution_reason` — optional, but
    primarily meant for REJECT, where it is what the submitter sees in `GET /me/suggestions`."""

    model_config = ConfigDict(extra="forbid")

    action: ResolveAction
    # Stored verbatim into an unbounded `varchar` and echoed back to the submitter, so bound it.
    reason: str | None = Field(default=None, max_length=MAX_RESOLUTION_REASON_LENGTH)


class ModerationSuggestionItem(BaseModel):
    """One queue entry: everything a moderator needs to judge the submission without a second call.

    Beyond the submitted payload this carries the **submitter** (`user_id`/`username`), signed
    **read URLs** for the proposed images and the ownership proof, and — for already-resolved
    entries — how it was resolved (`reviewed_by`/`resolution_reason`/`resolved_at`).

    The URLs matter for correctness, not convenience: approving a suggestion that carries a proof
    key flips `is_owner_verified`, so the moderator must be able to *see* the document they are
    vouching for. The stored keys are the *promoted* ones, so a pending entry's URLs point
    at objects no lifecycle rule can expire from under the queue; a resolved entry may still 404
    (a REJECT reclaims its objects).
    """

    id: int
    suggestion_type: SuggestionType
    target_point_id: int | None
    suggested_data: dict | None
    proof_of_ownership_s3_key: str | None
    image_urls: list[str]
    proof_of_ownership_url: str | None
    #: The submitter's own explanation. Often the whole case for a `DELETE_POINT`, where the
    #: payload is empty by contract and the type alone says nothing about *why*.
    submitter_reason: str | None
    status: SuggestionStatus
    created_at: UtcDatetime
    user_id: int
    username: str
    reviewed_by: int | None
    resolution_reason: str | None
    resolved_at: UtcDatetime | None

    @classmethod
    def from_row(
        cls, suggestion: UtilityPointSuggestion, username: str
    ) -> "ModerationSuggestionItem":
        """Build an item from a suggestion row joined to its submitter's username.

        Explicit rather than `from_attributes`: `username` lives on `users`, and the suggestion
        model has two FKs into that table (`user_id`, `reviewed_by`), so there is no unambiguous
        relationship to read it through.
        """
        proof_key = suggestion.proof_of_ownership_s3_key
        image_keys = (suggestion.suggested_data or {}).get("image_s3_keys") or []
        return cls(
            id=suggestion.id,
            suggestion_type=suggestion.suggestion_type,
            target_point_id=suggestion.target_point_id,
            suggested_data=suggestion.suggested_data,
            proof_of_ownership_s3_key=proof_key,
            image_urls=[build_read_url(key) for key in image_keys],
            proof_of_ownership_url=build_read_url(proof_key) if proof_key else None,
            submitter_reason=suggestion.submitter_reason,
            status=suggestion.status,
            created_at=suggestion.created_at,
            user_id=suggestion.user_id,
            username=username,
            reviewed_by=suggestion.reviewed_by,
            resolution_reason=suggestion.resolution_reason,
            resolved_at=suggestion.resolved_at,
        )


class ModerationSuggestionsResponse(BaseModel):
    items: list[ModerationSuggestionItem]
    total: int
