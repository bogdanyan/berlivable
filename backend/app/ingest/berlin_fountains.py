"""Berlin drinking fountains (`trinkwasserbrunnen`), run by the Berliner Wasserbetriebe.

Seasonal: the fountains are switched on from May to October and are dry the rest of the year.

Field mapping:

| Feed | Ours |
|---|---|
| `standort` | `NAME_PREFIX + short_location(...)` → `name`; the **full** text → `address` |
| `bezirk`, `postleitzahl` | appended to `address` |
| geometry | `coordinates`, reprojected from EPSG:25833 |
| `informationen` | `season` where the operating period parses, else the text into `description` |
| `trinkbrunnenart`, `baujahr` | `description` — German label, the value verbatim |
| `einschraenkungen` | leads `description`, **and takes the hours away** (see below) |
| `nummer` | `external_id` — recorded, never matched on |
| — | `fees_desc` is always `"Kostenlos"`: the dataset's own definition of a public fountain |
| the BWB link in `informationen` | read, not mapped — identical on all 242, so it is card noise |

⚠️ **A fountain is `is_24h`, but only while it is in season *and* in service.** Street furniture
has no opening times, so seven 24h rules are the truthful weekly schedule — *until* the feed says
the thing is broken. `is_open_now` is `CASE(out_of_season → false, has_hours → is_open, else null)`
and every schedule row is an **open** window, so "closed for repairs" cannot be expressed; a 24h
week on a fountain with `einschraenkungen` would therefore print **Open now** over a fountain
somebody has taped shut. Dropping the hours answers *unknown* instead: an absent answer
beats a confidently wrong one. Out of season the season arm still answers `false`, broken or not.
(The domain model has no "temporarily closed" state.)

⚠️ **The season is parsed, not hardcoded** — in `app.ingest.season`, which is where both feeds that
publish an operating period read it from (the cool rooms add a second shape beside this one, and an
adapter must never import another adapter). All 242 records carry the same sentence, so `[5, 10]`
as a constant would work today and would still be here the year the Wasserbetriebe shorten the
season. When the wording stops parsing the record keeps **no season and no hours** and the text
goes to `description` verbatim — the same all-or-nothing rule `app.ingest.hours` follows.

⚠️ `external_id_is_stable = False` (inherited). `nummer` looks like a real Wasserbetriebe key —
242 distinct values over 1…243 — but rule 2's default assumption is that an identifier in a feed
is an export ordinal until proven otherwise, and being wrong about that duplicates every fountain
on the map. It is recorded, and the resolver rewrites it when the natural key re-matches.

⚠️ **`natural_key` is built from the raw `standort`**, never from `name` — see
`app.ingest.berlin_toilets` for the full reasoning. It is also what makes the display prefix free
to tune: two fountains in the Bürgerpark share a trimmed title and are still two identities.
"""

import re

from app.ingest import sources
from app.ingest.hours import parse_opening_hours
from app.ingest.keys import content_hash, natural_key
from app.ingest.models import NormalizedRecord
from app.ingest.season import SeasonParse
from app.ingest.season import parse_named_season as parse_season
from app.ingest.text import short_location
from app.ingest.wfs import BerlinWfsSource
from app.schemas.suggestions import (
    MAX_ADDRESS_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_NAME_LENGTH,
    SuggestedData,
    SuggestedHours,
    SuggestedTag,
)

#: Every record is drinking water and nothing else — the feed has no second dimension to tag on.
DRINKING_WATER_TAG = "drinking_water"

#: What a card title says this place is. ⚠️ **"Öffentlicher" first**, deliberately: the
#: map mixes public utilities with cafés and shops, and the prefix is what makes a fountain
#: read as a public service at a glance rather than as a water feature.
NAME_PREFIX = "Öffentlicher Trinkbrunnen: "
#: What is left for the trimmed location once the prefix has had its share of the field bound.
_TITLE_LENGTH = MAX_NAME_LENGTH - len(NAME_PREFIX)

#: Seven decimals is ~1 cm — far past the feed's accuracy, and enough that the same input always
#: hashes the same way.
_COORDINATE_PRECISION = 7
_WHITESPACE = re.compile(r"\s+")

#: Constant across the feed, and stated by the dataset itself ("kostenlos und öffentlich
#: zugänglich"). Written here rather than read from a field because there is no field.
#: ⚠️ The web app translates exactly this word (`web/src/features/place/PlacePage.tsx`).
FEES = "Kostenlos"
OPERATOR = "Berliner Wasserbetriebe"

#: Sanity bounds on `baujahr`. A year outside them is a typo or a sentinel, not a build date.
_YEAR_RANGE = (1800, 2100)


class BerlinFountainsSource(BerlinWfsSource):
    key = "berlin_fountains"
    #: ⚠️ The **publisher**, not the operator: the fountains are Berliner Wasserbetriebe's, but the
    #: dataset is the Senate's, and a credit names whoever stands behind the *data*.
    display_name = "Geoportal Berlin — Trinkwasserbrunnen"
    service_name = "trinkwasserbrunnen"
    type_name = "trinkwasserbrunnen:trinkwasserbrunnen"

    def _record(self, properties: dict, *, lon: float, lat: float) -> NormalizedRecord | None:
        standort = (properties.get("standort") or "").strip()
        if not standort:
            return None  # a place we cannot name is a place nobody can be sent to

        lon = round(lon, _COORDINATE_PRECISION)
        lat = round(lat, _COORDINATE_PRECISION)
        season = parse_season(properties.get("informationen"))
        restriction = _restriction(properties)

        payload = SuggestedData(
            name=f"{NAME_PREFIX}{short_location(standort, max_length=_TITLE_LENGTH)}",
            description=_description(
                properties, restriction=restriction, unparsed_season=season.unparsed
            ),
            address=_address(standort, properties.get("bezirk"), properties.get("postleitzahl")),
            coordinates=[lon, lat],
            fees_desc=FEES,
            tags=[SuggestedTag(name=DRINKING_WATER_TAG)],
            season=season.months,
            operating_hours=_hours(season, restriction=restriction),
        )
        external_id = properties.get("nummer")
        return NormalizedRecord(
            external_id=None if external_id is None else str(external_id),
            # ⚠️ The source's own text, not `payload.name` — see the module docstring.
            natural_key=natural_key(lon, lat, standort),
            content_hash=content_hash(payload.model_dump(mode="json", exclude_none=True)),
            payload=payload,
        )


def _hours(season: SeasonParse, *, restriction: str | None) -> list[SuggestedHours] | None:
    """Seven 24h rules for a fountain that is running, and nothing at all for one that is not.

    ⚠️ Built through `parse_opening_hours("24h")` rather than by hand: that is the one place a
    24h week is constructed, and it emits the rules in the canonical order `content_hash` is
    order-sensitive about. A local list comprehension would be a second definition of the same
    week, free to drift out of that order and re-hash all 242 records when it did.
    """
    if season.months is None or restriction:
        return None
    return list(parse_opening_hours("24h").rules)


def _restriction(properties: dict) -> str | None:
    """The feed's out-of-service note, collapsed — the one field here that churns between runs.

    That is correct rather than unfortunate: a fountain going out of service *is* a change, and the
    three-way merge turns it into an `EDIT_POINT` carrying this field and the hours, leaving every
    other field a contributor may have corrected alone.
    """
    text = (properties.get("einschraenkungen") or "").strip()
    return _WHITESPACE.sub(" ", text) or None


def _address(standort: str, bezirk: str | None, postleitzahl: object) -> str:
    """The full location description, plus postcode and district.

    Unlike the toilets feed this one publishes a real postcode, so the result reads close to a
    postal address — and the console's point browser searches this column.
    """
    full = " ".join(standort.split())
    locality = " ".join(part for part in (_postcode(postleitzahl), (bezirk or "").strip()) if part)
    return f"{full}, {locality}"[:MAX_ADDRESS_LENGTH] if locality else full[:MAX_ADDRESS_LENGTH]


def _postcode(value: object) -> str:
    """`12349` (the feed publishes it as JSON `int`) as text, or nothing if it is not a postcode.

    ⚠️ `bool` is excluded explicitly — it is an `int` in Python, and `True` is not an address.
    """
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    text = " ".join(str(value or "").split())
    return text if text.isdigit() else ""


def _year(value: object) -> int | None:
    """`baujahr` as a year, or `None` when it is not one — the feed is district-maintained text
    upstream, so the type is established here rather than assumed at the format string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        year = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        year = int(value.strip())
    else:
        return None
    return year if _YEAR_RANGE[0] <= year <= _YEAR_RANGE[1] else None


def _description(
    properties: dict, *, restriction: str | None, unparsed_season: str | None
) -> str | None:
    """The feed's prose, with the one line that changes a decision first.

    An out-of-service note leads, because it is the difference between walking somewhere and not;
    the model, the operator and the build year follow as context. The operating period only appears
    here when it could **not** be read — a parsed one is the `season`, and repeating it as text
    would be the same fact twice.

    Bounded like `name` and `address` are: every part of this is upstream free text, and a field
    bound the feed overruns must cost that one record, never the run.
    """
    parts: list[str] = []
    if restriction:
        parts.append(f"Derzeit außer Betrieb: {restriction}")
    model = _WHITESPACE.sub(" ", (properties.get("trinkbrunnenart") or "").strip())
    if model:
        parts.append(f"Modell: {model}")
    parts.append(f"Betreiber: {OPERATOR}")
    year = _year(properties.get("baujahr"))
    if year:
        parts.append(f"Aufgestellt {year}")
    if unparsed_season:
        parts.append(f"Betriebszeitraum: {_WHITESPACE.sub(' ', unparsed_season).strip()}")
    return "\n".join(f"{part.rstrip('.')}." for part in parts)[:MAX_DESCRIPTION_LENGTH] or None


sources.register(BerlinFountainsSource())
