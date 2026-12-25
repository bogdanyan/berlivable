"""Response schema for point detail (`GET /utilities/{id}`, API contract §2).

The "deep-dive" card view: full attributes, the weekly schedule, image URLs, and vote
counts. Unlike the search list item, this is a plain JSON object (not a GeoJSON Feature),
though `coordinates` keeps the `[longitude, latitude]` axis order (RFC 7946).

`user_vote` is null for anonymous reads. See the router for how stored S3 **keys** become
read **URLs**.
"""

import datetime

from pydantic import BaseModel, ConfigDict, field_serializer

from app.schemas.common import UtcDatetime


class TagWithNote(BaseModel):
    """A tag assigned to this point, with the optional per-point note (charger types, etc.).

    `description` is the note specific to *this* point's use of the tag; `None` when the
    contributor left it blank. `name` is the machine key, `display_name` the human label.
    """

    name: str
    display_name: str
    description: str | None


class ScheduleEntry(BaseModel):
    """One operating-hours row, times rendered as `HH:MM` per the contract examples."""

    model_config = ConfigDict(from_attributes=True)

    day_of_week: int  # 0 = Sunday .. 6 = Saturday
    is_24h: bool
    open_time: datetime.time
    close_time: datetime.time

    @field_serializer("open_time", "close_time")
    def _fmt_time(self, value: datetime.time) -> str:
        return value.strftime("%H:%M")


class PointSourceCredit(BaseModel):
    """Where an imported point's data came from.

    Rendered from the ingest adapter registry, joined through the `utility_point_sources` ledger
    row — there is no `sources` table, so `key` is a machine name into that registry exactly as
    `TagWithNote.name` is one into the tag vocabulary.
    """

    key: str
    #: The adapter's display name, or the bare `key` where the adapter is no longer registered.
    name: str
    licence: str | None
    #: What the licence **demands** be shown, `None` where it demands none. All three Berlin feeds
    #: are DL-DE/Zero-2.0 (a public-domain dedication) and send `null`; a client renders this only
    #: when non-null, which is what makes adopting an ODbL or CC-BY feed a data change.
    attribution: str | None
    #: Whether contributors have written to this point since it was imported, so a client can say
    #: the data is the feed's *plus* local corrections rather than the feed's alone.
    has_community_edits: bool


class PointDetail(BaseModel):
    id: int
    name: str
    description: str | None
    address: str | None
    coordinates: list[float]  # [lon, lat]
    cluster_id: int
    is_accessible: bool
    is_pet_allowed: bool
    is_owner_verified: bool
    fees_desc: str | None
    #: Seasonal availability, inclusive months, **both null = year-round**. Wrapping is
    #: legal (`11`/`3` is a winter season). ⚠️ The card needs these because `GET /utilities/{id}`
    #: carries no `is_open_now` — the client derives it from `schedule`, and without the season
    #: it would call a shut-for-the-winter fountain open.
    season_start_month: int | None
    season_end_month: int | None
    tags: list[TagWithNote]
    images_urls: list[str]
    schedule: list[ScheduleEntry]
    likes: int
    dislikes: int
    # Null for anonymous reads.
    user_vote: str | None = None
    #: Whether **this caller** already has a PENDING suggestion against this point. Like
    #: `user_vote` it is per-caller, and it is `false` for an anonymous read — not because there
    #: is no answer, but because the rule it reports is keyed on a user. The client uses it to
    #: refuse the edit/removal screens up front instead of letting the submit 409; a moderator
    #: reads `false` here because staff are exempt from the rule.
    has_pending_suggestion: bool = False
    #: The external feed this point was imported from. ⚠️ **`null` means contributed, not
    #: unknown** — a hand-entered point has no ledger row, because there is no sentinel "user"
    #: source. The client is what renders that absence ("Community"); nothing here invents one.
    source: PointSourceCredit | None = None
    updated_at: UtcDatetime
    last_confirmed_at: UtcDatetime | None
