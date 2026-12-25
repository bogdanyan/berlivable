"""Wire schemas for the contribution write path (API contract §3).

`POST /utilities/suggest` is the **single write path** for map data: a `suggestion_type`
(`CREATE_POINT` / `EDIT_POINT` / `DELETE_POINT`) plus a `suggested_data` payload. A
suggestion carries *all* the utility-point information, so
`SuggestedData` covers the full writable field set — every field optional because an
`EDIT_POINT` is a partial delta (only supplied fields change; supplied collections replace).

This is the enforcement point for **payload shape**, leaving the router only the checks
that need the database (does the cluster exist, do the tag names exist, is the target still
active, is the caller entitled to these S3 keys). Three rules drive the constraints here:

- **`extra="forbid"` on every write model.** A typo in a write payload must fail loudly; silently
  dropping an unknown key means a contributor's edit vanishes with a 202. (Search deliberately does
  the opposite — see `app.schemas.search` — because a read filter should tolerate a newer client.)
- **Every string and collection is bounded.** The DB columns are unbounded `varchar`/`jsonb`, so
  these caps are application policy, not a mirror of a DB constraint. `image_s3_keys` carries the
  **max 3 images** rule (docs/FUNCTIONAL.md), which `db_schema.dbml` explicitly leaves to the
  application layer.
- **Per-type coherence lives in `SuggestRequest`'s model validator**, so a payload that cannot
  become a valid point is rejected at the door rather than persisted as an unmergeable PENDING row.

⚠️ These models are re-validated against the *stored* JSONB at merge time
(`app.db.suggestions.apply_suggestion`), so tightening anything here can invalidate an existing
PENDING row. That path catches the failure and reports it as a 400 that leaves the suggestion
PENDING for a moderator to reject — see the note there before loosening or tightening again.

The request reuses the persisted enums (`SuggestionType` / `SuggestionStatus` from
`app.db.models`) — their values are the wire values, so no request-only mirror is needed
(unlike the vote enum, whose `NONE` is not a stored value).

`GET /me/suggestions` returns `MySuggestionsResponse` — the caller's own submissions and
their resolution status.
"""

import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db.models import SuggestionStatus, SuggestionType, UtilityPointSuggestion
from app.schemas.common import UtcDatetime

# Field bounds. Generous enough for real content, small enough that a single suggestion can't be
# used as free storage — the row lands in an unconstrained JSONB column.
MAX_NAME_LENGTH = 200
MAX_DESCRIPTION_LENGTH = 2000
MAX_ADDRESS_LENGTH = 500
MAX_FEES_DESC_LENGTH = 1000
MAX_TAG_NAME_LENGTH = 50
MAX_TAG_NOTE_LENGTH = 200
MAX_S3_KEY_LENGTH = 512
# The submitter's note on *why*. Deliberately the same bound as the moderator's
# `resolution_reason` — the two sides of one conversation should have the same room.
MAX_SUBMITTER_REASON_LENGTH = 1000

# Collection bounds.
MAX_IMAGES = 3  # docs/FUNCTIONAL.md: photos, up to 3
MAX_TAGS = 20
MAX_HOURS_RULES = 21  # up to three opening windows per weekday

# Longitude/latitude bounds (EPSG:4326), applied in `[lon, lat]` order per the axis-order
# convention. Without these a point can be written outside the projection's valid domain.
_LON_RANGE = (-180.0, 180.0)
_LAT_RANGE = (-90.0, 90.0)


class SuggestedTag(BaseModel):
    """A tag assignment on a point, with an optional note specific to this point's use of it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_TAG_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_TAG_NOTE_LENGTH)


class SuggestedHours(BaseModel):
    """One operating-hours rule. `day_of_week` is 0=Sunday..6=Saturday (db_schema.dbml);
    an overnight span is `close_time < open_time`. Times parse from `"HH:MM"` / `"HH:MM:SS"`."""

    model_config = ConfigDict(extra="forbid")

    day_of_week: int = Field(ge=0, le=6)
    is_24h: bool = False
    open_time: datetime.time = datetime.time(0, 0)
    close_time: datetime.time = datetime.time(0, 0)

    @model_validator(mode="after")
    def _coherent_window(self) -> "SuggestedHours":
        """Normalize a 24h rule and reject a zero-length window.

        `open_time`/`close_time` are NOT NULL in the schema even when `is_24h` is set, where they
        are ignored — pinning them to 00:00 keeps stored rows canonical instead of carrying values
        that read as meaningful but aren't. When not 24h, equal times would describe a window that
        is open for zero seconds, which is never what a contributor means (a genuinely
        always-open point sets `is_24h`).
        """
        if self.is_24h:
            self.open_time = datetime.time(0, 0)
            self.close_time = datetime.time(0, 0)
        elif self.open_time == self.close_time:
            raise ValueError("open_time and close_time are equal; set is_24h for an all-day rule")
        return self


class SuggestedData(BaseModel):
    """The proposed point payload: a full draft for CREATE, a partial delta for EDIT.

    Every field is optional so an EDIT can carry only what changes. Collections
    (`tags`/`operating_hours`/`image_s3_keys`), when present, **replace** the point's existing
    set on merge; when absent they are left unchanged.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_LENGTH)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LENGTH)
    address: str | None = Field(default=None, max_length=MAX_ADDRESS_LENGTH)
    coordinates: list[float] | None = None  # [lon, lat]
    cluster_id: int | None = Field(default=None, gt=0)
    fees_desc: str | None = Field(default=None, max_length=MAX_FEES_DESC_LENGTH)
    is_accessible: bool | None = None
    is_pet_allowed: bool | None = None
    # **Staff only** — the undelete lever. Soft-deleted points are invisible to
    # `POST /utilities/search` (bbox-driven and active-only), so without this `DELETE_POINT` is a
    # one-way door. Only `true` is accepted (see `SuggestRequest._coherent_for_type`): removal keeps
    # one vocabulary, `DELETE_POINT`. The role check cannot live here — the schema never sees the
    # caller — so it is enforced in `db.suggestions.submit_suggestion`.
    is_active: bool | None = None
    tags: list[SuggestedTag] | None = Field(default=None, max_length=MAX_TAGS)
    image_s3_keys: (
        list[Annotated[str, Field(min_length=1, max_length=MAX_S3_KEY_LENGTH)]] | None
    ) = Field(default=None, max_length=MAX_IMAGES)
    #: Seasonal availability as `[start_month, end_month]`, inclusive, 1–12 and **wrapping**
    #: (`[11, 3]` is a winter season). Beside `operating_hours` because it qualifies them — the
    #: weekly schedule only applies while the place is in season — and every surface that renders
    #: a payload takes its order from this class.
    #: ⚠️ Shaped as a *collection*, unlike the scalar flags above: the stored payload is dumped
    #: with `exclude_none=True`, so a scalar set to null is indistinguishable from an absent one
    #: and a season could never be taken back off a point. `[]` is the clear — back to
    #: year-round — and an absent key leaves the season alone, exactly like `tags`.
    season: list[int] | None = None
    operating_hours: list[SuggestedHours] | None = Field(default=None, max_length=MAX_HOURS_RULES)

    @field_validator("coordinates")
    @classmethod
    def _valid_coordinates(cls, value: list[float] | None) -> list[float] | None:
        """Exactly `[lon, lat]`, each within the EPSG:4326 domain."""
        if value is None:
            return value
        if len(value) != 2:
            raise ValueError("coordinates must be [lon, lat]")
        lon, lat = value
        if not _LON_RANGE[0] <= lon <= _LON_RANGE[1]:
            raise ValueError(f"longitude must be within {_LON_RANGE[0]}..{_LON_RANGE[1]}")
        if not _LAT_RANGE[0] <= lat <= _LAT_RANGE[1]:
            raise ValueError(f"latitude must be within {_LAT_RANGE[0]}..{_LAT_RANGE[1]}")
        return value

    @field_validator("season")
    @classmethod
    def _valid_season(cls, value: list[int] | None) -> list[int] | None:
        """Empty (year-round) or exactly `[start_month, end_month]`, each 1–12.

        Both-or-neither is a rule the read path leans on: its season arm asks
        `season_start_month IS NOT NULL` and would compare a lone end month against NULL,
        falling through to the hours logic without saying so. The database repeats the check
        (`ck_utility_points_season_months`) — this half is what turns it into a 400.
        """
        if value is None or not value:
            return value
        if len(value) != 2:
            raise ValueError("season must be [start_month, end_month], or [] for year-round")
        if not all(1 <= month <= 12 for month in value):
            raise ValueError("season months must be within 1..12")
        return value

    @field_validator("tags")
    @classmethod
    def _unique_tags(cls, value: list[SuggestedTag] | None) -> list[SuggestedTag] | None:
        """One entry per tag name — a duplicate carries two conflicting per-point notes."""
        if value is not None:
            names = [tag.name for tag in value]
            if len(set(names)) != len(names):
                raise ValueError("duplicate tag names")
        return value

    @field_validator("image_s3_keys")
    @classmethod
    def _unique_images(cls, value: list[str] | None) -> list[str] | None:
        """A repeated key would attach the same object to the point twice."""
        if value is not None and len(set(value)) != len(value):
            raise ValueError("duplicate image keys")
        return value

    @field_validator("operating_hours")
    @classmethod
    def _unique_hours(cls, value: list[SuggestedHours] | None) -> list[SuggestedHours] | None:
        """Reject exact-duplicate rules. Several windows on one day stay legal (e.g. a café
        closing over lunch), since `(utility_point_id, day_of_week)` is a non-unique index."""
        if value is not None:
            seen = {(r.day_of_week, r.is_24h, r.open_time, r.close_time) for r in value}
            if len(seen) != len(value):
                raise ValueError("duplicate operating_hours rules")
        return value

    def is_empty(self) -> bool:
        """True when no field was supplied — i.e. this delta would change nothing."""
        return not self.model_dump(exclude_none=True)


class SuggestRequest(BaseModel):
    """A create/edit/delete suggestion.

    The per-type rules are enforced here rather than in the router because they need no database:
    a payload that could never merge should never become a PENDING row a moderator has to triage.
    """

    model_config = ConfigDict(extra="forbid")

    suggestion_type: SuggestionType
    target_point_id: int | None = Field(default=None, gt=0)
    suggested_data: SuggestedData | None = None
    proof_of_ownership_s3_key: str | None = Field(
        default=None, min_length=1, max_length=MAX_S3_KEY_LENGTH
    )
    #: Free text from the **submitter**, explaining why. Accepted on all three types —
    #: a removal says what happened to the place, an edit or a create can say where the
    #: information came from. Stored as `utility_point_suggestions.submitter_reason` and shown to
    #: the moderator who decides; ⚠️ it is *not* the moderator's `resolution_reason`, and it is
    #: **not a change** (see `_coherent_for_type`).
    reason: str | None = Field(default=None, max_length=MAX_SUBMITTER_REASON_LENGTH)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        """Trim, and treat whitespace-only as "not given".

        A form's empty optional field arrives as `""` or a stray space; storing that would make
        "explained nothing" indistinguishable from "gave no reason" for every reader downstream.
        A bound-violating string is still refused first — the length cap is on the raw value.
        """
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None

    @model_validator(mode="after")
    def _coherent_for_type(self) -> "SuggestRequest":
        if self.suggestion_type is SuggestionType.CREATE_POINT:
            if self.target_point_id is not None:
                raise ValueError("target_point_id must be null for CREATE_POINT")
            data = self.suggested_data
            if data is None or data.name is None or data.coordinates is None:
                raise ValueError("CREATE_POINT requires suggested_data with name and coordinates")
            if data.cluster_id is None:
                # Stated explicitly even with a single cluster — no implicit default, so the
                # payload stays unambiguous once more clusters exist.
                raise ValueError("CREATE_POINT requires suggested_data.cluster_id")
            if data.is_active is not None:
                # A point is created live. Accepting the field here would imply a "draft point"
                # state that nothing else in the system knows about.
                raise ValueError("is_active is not allowed for CREATE_POINT")
        elif self.suggestion_type is SuggestionType.EDIT_POINT:
            if self.target_point_id is None:
                raise ValueError("target_point_id is required for EDIT_POINT")
            if self.suggested_data is not None and self.suggested_data.is_active is False:
                # `is_active` exists to *restore*. Allowing false would make an EDIT a second way
                # to delete a point — same effect, different suggestion_type, so the queue and the
                # history would no longer read "this point was removed" off the type alone.
                raise ValueError("is_active may only be set to true; use DELETE_POINT to remove")
            has_delta = self.suggested_data is not None and not self.suggested_data.is_empty()
            if not has_delta and self.proof_of_ownership_s3_key is None:
                # An edit must actually propose something. A bare ownership claim counts: the proof
                # *is* the change (it flips `is_owner_verified` on merge), which is why this checks
                # the proof key too rather than `suggested_data` alone. An edit with neither merges
                # to nothing and doesn't bump `updated_at` (the freshness contract), so it would
                # occupy the moderation queue for no reason.
                # ⚠️ `reason` deliberately does **not** count. It explains a change; it is not one,
                # and merging it would apply nothing — so an edit carrying only a reason is still
                # the no-op this branch exists to refuse.
                raise ValueError(
                    "EDIT_POINT requires suggested_data with at least one field, "
                    "or a proof_of_ownership_s3_key"
                )
        else:  # DELETE_POINT
            if self.target_point_id is None:
                raise ValueError("target_point_id is required for DELETE_POINT")
            if self.suggested_data is not None and not self.suggested_data.is_empty():
                # The merge ignores it; accepting it would imply an edit-on-delete that never
                # happens. A `proof_of_ownership_s3_key` stays allowed — an owner may back a
                # removal request with evidence.
                raise ValueError("suggested_data is not allowed for DELETE_POINT")
        return self


class SuggestResponse(BaseModel):
    """Acknowledgement. `point_id` is present only on the moderator/admin immediate-merge (201);
    the route sets `response_model_exclude_none=True` so the user 202 body is just `{message}`."""

    message: str
    point_id: int | None = None


class MySuggestionItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    suggestion_type: SuggestionType
    target_point_id: int | None
    status: SuggestionStatus
    #: Display label — derived at read time, never stored. See `from_row`.
    point_name: str | None
    #: What the submitter said when they sent it — their own text, read back.
    submitter_reason: str | None
    resolution_reason: str | None
    created_at: UtcDatetime
    resolved_at: UtcDatetime | None

    @classmethod
    def from_row(
        cls, suggestion: UtilityPointSuggestion, point_name: str | None
    ) -> "MySuggestionItem":
        """Build an item from a suggestion row joined to its target point's name.

        Explicit rather than `from_attributes`, because `point_name` comes from the join in
        `db.suggestions.list_my_suggestions_page` and which side it reads depends on the type:

        - **CREATE_POINT** has no target, so the label is the *submitted* name — the only name that
          exists until a moderator approves it.
        - **EDIT_POINT / DELETE_POINT** take the target point's **current** name, including a point
          the merge has already soft-deleted. An edit proposing a rename therefore still lists under
          the name the point has today, which is what identifies the row to its submitter.

        There is deliberately no fallback between the two: `None` means the label is genuinely
        unknown (a target that no longer resolves, or a stored payload with no name), and a proposed
        name shown in place of a live one would read as fact.
        """
        if suggestion.suggestion_type is SuggestionType.CREATE_POINT:
            point_name = (suggestion.suggested_data or {}).get("name")
        return cls(
            id=suggestion.id,
            suggestion_type=suggestion.suggestion_type,
            target_point_id=suggestion.target_point_id,
            status=suggestion.status,
            point_name=point_name,
            submitter_reason=suggestion.submitter_reason,
            resolution_reason=suggestion.resolution_reason,
            created_at=suggestion.created_at,
            resolved_at=suggestion.resolved_at,
        )


class MySuggestionsResponse(BaseModel):
    items: list[MySuggestionItem]
    total: int
