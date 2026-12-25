"""What a moderator needs *besides* the submitted payload to decide an EDIT or a DELETE.

A suggestion row names its target with an integer and, for an `EDIT_POINT`, carries a delta —
which on its own is unreviewable. The proposed values have nothing to compare them against, and a
`DELETE_POINT`'s payload is empty by contract, so the detail page could say a point should go and
never say *which*. This module produces the two things the template renders above the payload:

- **`target`** — the point the suggestion is about, enough of it to recognise the place.
- **`changes`** — for an `EDIT_POINT`, one `current → proposed` row per field the delta actually
  carries and actually changes.

⚠️ **Console-only, and deliberately not on `ModerationSuggestionItem`**, which is the JSON
moderation API's wire model: this is a presentation of data the API already returns, so putting it
there would extend a published contract to serve one HTML page.

⚠️ **The payload is read as a plain dict, never re-parsed through `SuggestedData`.** A stored row
can predate a schema tightening — `apply_suggestion` reports exactly that case as a 400
(`_parse_stored_payload`) — and a detail page that could not render it would leave a moderator
unable to *reject* the row that needs rejecting. So every reader here tolerates a wrong-typed or
unknown value, and anything this module skips is still visible in the raw payload card below it.

The field list and its semantics mirror `db.suggestions._edit_point`, which is what approval
actually runs: scalars are written when supplied, and a supplied collection **replaces** the
point's set rather than merging into it. That last part is stated in the output (`replaces`),
because "tags: water" next to "tags: water, wifi" reads as an addition and is a deletion.

`ordered_payload` is the third thing this module gives the page, and the only one that touches the
raw payload card: `suggested_data` is `jsonb`, whose keys Postgres returns sorted by length then
bytes, an order nothing chose. It is re-read in `SuggestedData`'s order, which
is also the order the diff table and the authoring form use.
"""

import datetime
from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from app.core.storage import confirmed_key
from app.db.models import SuggestionType, UtilityPoint, UtilityPointSuggestion
from app.db.points import point_coordinates
from app.panel import MONTH_NAMES
from app.schemas.suggestions import SuggestedData

#: 0 = Sunday, per `db_schema.dbml` — the same table the point form renders from.
_DAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")

#: The contract's own field order, which is the order the detail page renders a payload in.
_FIELD_ORDER = tuple(SuggestedData.model_fields)


def ordered_payload(data: Any) -> Any:
    """A stored `suggested_data` with its keys in the contract's order rather than the database's.

    ⚠️ **`suggested_data` is `jsonb`, and Postgres does not keep insertion order** — it stores an
    object's keys sorted by length, then bytewise. Unsorted, the card would read `name, tags,
    season, address, cluster_id, …`, which separates fields
    that belong together (`season` from the `operating_hours` it qualifies, `coordinates` from
    `cluster_id`). Sorting by `SuggestedData`'s own field order puts every field where the schema
    puts it, for free and for all of them — this is not a rule about one field.

    ⚠️ **Ordering only.** Nothing is dropped, coerced or re-parsed, and a key the schema no longer
    knows sorts to the end rather than disappearing — a stored row can predate a tightening, and
    the page that has to let a moderator *reject* it must still show it whole (see the module
    docstring). Anything that is not a mapping is handed back untouched.
    """
    if not isinstance(data, dict):
        return data
    return dict(
        sorted(
            data.items(),
            key=lambda item: (
                _FIELD_ORDER.index(item[0]) if item[0] in _FIELD_ORDER else len(_FIELD_ORDER),
                item[0],
            ),
        )
    )


class Change(NamedTuple):
    """One row of the proposed-changes table."""

    field: str
    #: What the point says today: a string, or a list of them for a collection.
    current: str | list[str]
    #: What approval would write.
    proposed: str | list[str]
    #: True for `tags`/`operating_hours`/`image_s3_keys`, where the merge *replaces* the set.
    replaces: bool


class ReviewContext(NamedTuple):
    """`target` is `None` for a `CREATE_POINT` (there is nothing to compare against); `changes`
    is `None` for anything that is not an `EDIT_POINT`, which the template reads as "do not draw
    the table at all" — distinct from an empty list, which means an edit whose delta changes
    nothing visible."""

    target: dict[str, Any] | None
    changes: list[Change] | None


def review_context(
    session: Session, suggestion: UtilityPointSuggestion, point: UtilityPoint | None
) -> ReviewContext:
    """Build the detail page's target card and, for an EDIT, its diff."""
    if suggestion.suggestion_type is SuggestionType.CREATE_POINT:
        return ReviewContext(target=None, changes=None)

    target = _target(session, suggestion, point)
    if suggestion.suggestion_type is not SuggestionType.EDIT_POINT or point is None:
        return ReviewContext(target=target, changes=None)
    return ReviewContext(target=target, changes=_changes(session, suggestion, point))


def _target(
    session: Session, suggestion: UtilityPointSuggestion, point: UtilityPoint | None
) -> dict[str, Any]:
    """The place, or the fact that it is no longer there.

    A missing row is said rather than hidden: the suggestion is still resolvable (rejecting it is
    the usual answer), and a page that 500s on it would strand the queue behind a row nobody can
    clear.
    """
    if point is None:
        return {"id": suggestion.target_point_id, "found": False}
    lon, lat = point_coordinates(session, point.id)
    return {
        "id": point.id,
        "found": True,
        "name": point.name,
        "address": point.address or "",
        "coordinates": _coordinates(lon, lat),
        "season": _season_line(point.season_start_month, point.season_end_month),
        "is_active": point.is_active,
    }


def _changes(
    session: Session, suggestion: UtilityPointSuggestion, point: UtilityPoint
) -> list[Change]:
    """One row per field the delta both supplies and changes.

    Unchanged fields are dropped rather than rendered grey: an edit typically touches one field,
    and a twelve-row table with one interesting line makes the moderator find it.
    """
    data = suggestion.suggested_data or {}
    if not isinstance(data, dict):  # a payload shape no version of ours ever wrote
        return []

    rows: list[Change] = []
    for field, current in (
        ("name", point.name),
        ("description", point.description or ""),
        ("address", point.address or ""),
        ("fees_desc", point.fees_desc or ""),
        ("cluster_id", point.cluster_id),
        ("is_accessible", point.is_accessible),
        ("is_pet_allowed", point.is_pet_allowed),
        ("is_active", point.is_active),
    ):
        if field not in data:
            continue
        _append(rows, field, current, data[field])

    if "coordinates" in data:
        lon, lat = point_coordinates(session, point.id)
        _append(rows, "coordinates", _coordinates(lon, lat), _proposed_coordinates(data))

    if "tags" in data:
        _append(rows, "tags", _point_tags(point), _payload_tags(data["tags"]), replaces=True)

    if "season" in data:
        # Like the other collections, `season` replaces — and `[]` is the meaningful clear, so
        # the row has to render "year-round" rather than an empty cell. Next to the hours, which
        # it qualifies.
        _append(
            rows,
            "season",
            _season_line(point.season_start_month, point.season_end_month),
            _payload_season(data["season"]),
            replaces=True,
        )

    if "operating_hours" in data:
        _append(
            rows,
            "operating_hours",
            _point_hours(point),
            _payload_hours(data["operating_hours"]),
            replaces=True,
        )

    if "image_s3_keys" in data:
        current_keys = [image.s3_key for image in point.images]
        proposed_keys = _strings(data["image_s3_keys"])
        # `_edit_point` keeps an image whose key arrives either staged or already promoted, so
        # compare on the confirmed form or a resubmitted gallery reads as a wholesale replacement.
        if sorted(map(confirmed_key, current_keys)) != sorted(map(confirmed_key, proposed_keys)):
            rows.append(
                Change(
                    field="image_s3_keys",
                    current=current_keys,
                    proposed=proposed_keys,
                    replaces=True,
                )
            )

    return rows


def _append(
    rows: list[Change],
    field: str,
    current: Any,
    proposed: Any,
    *,
    replaces: bool = False,
) -> None:
    """Add the row unless the two sides agree — the comparison is on the **displayed** values, so
    what the table omits is exactly what a moderator would have read as identical."""
    shown_current = _display(current)
    shown_proposed = _display(proposed)
    if shown_current == shown_proposed:
        return
    rows.append(
        Change(field=field, current=shown_current, proposed=shown_proposed, replaces=replaces)
    )


def _display(value: Any) -> str | list[str]:
    """Anything the payload or the point can hold, as text the template escapes as-is."""
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return ""
    return str(value)


def _coordinates(lon: float, lat: float) -> str:
    """`lon, lat` — the project's axis order, spelled out so a swap is visible on the page."""
    return f"{lon}, {lat}"


def _proposed_coordinates(data: dict[str, Any]) -> str:
    value = data.get("coordinates")
    if isinstance(value, list) and len(value) == 2:
        return _coordinates(value[0], value[1])
    return _display(value)


def _season_line(start: Any, end: Any) -> str:
    """`May – October`, or `year-round` when the point has no season."""
    if not isinstance(start, int) or not isinstance(end, int):
        return "year-round"
    if not (1 <= start <= 12 and 1 <= end <= 12):
        return f"{start} – {end}"
    return f"{MONTH_NAMES[start - 1]} – {MONTH_NAMES[end - 1]}"


def _payload_season(value: Any) -> str:
    if isinstance(value, list) and len(value) == 2:
        return _season_line(value[0], value[1])
    return "year-round" if value == [] else _display(value)  # type: ignore[return-value]


def _point_tags(point: UtilityPoint) -> list[str]:
    return sorted(_tag_line(link.tag.name, link.description) for link in point.tag_links)


def _payload_tags(value: Any) -> str | list[str]:
    if not isinstance(value, list):
        return _display(value)
    return sorted(
        _tag_line(item.get("name", "?"), item.get("description"))
        if isinstance(item, dict)
        else str(item)
        for item in value
    )


def _tag_line(name: str, note: str | None) -> str:
    return f"{name} — {note}" if note else str(name)


def _point_hours(point: UtilityPoint) -> list[str]:
    return sorted(
        _hours_line(row.day_of_week, row.is_24h, row.open_time, row.close_time)
        for row in point.operating_hours
    )


def _payload_hours(value: Any) -> str | list[str]:
    if not isinstance(value, list):
        return _display(value)
    lines: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            lines.append(str(item))
            continue
        lines.append(
            _hours_line(
                item.get("day_of_week"),
                bool(item.get("is_24h")),
                item.get("open_time"),
                item.get("close_time"),
            )
        )
    return sorted(lines)


def _hours_line(day: Any, is_24h: bool, open_time: Any, close_time: Any) -> str:
    name = _DAY_NAMES[day] if isinstance(day, int) and 0 <= day <= 6 else f"day {day}"
    if is_24h:
        return f"{name} 24h"
    return f"{name} {_clock(open_time)}–{_clock(close_time)}"


def _clock(value: Any) -> str:
    """`HH:MM`, from a `time` (the ORM row) or the `"HH:MM:SS"` a JSON payload stores."""
    if isinstance(value, datetime.time):
        return value.strftime("%H:%M")
    text = str(value)
    return text[:5] if len(text) >= 5 else text


def _strings(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else [str(value)]
