"""Berlin cool rooms (`kuehle_raeume`), the city's heat-protection register.

The places are **indoor venues** rather than street furniture: libraries, churches, community
centres and town halls that open their doors during a heatwave. Two entries can legitimately share a
building, and the feed carries real opening hours, an accessibility grade and amenity prose.

Field mapping:

| Feed | Ours |
|---|---|
| `kuehle_raeume` | `short_location(...)` → `name`; untrimmed → `description` when it differs |
| `adresse`, `bezirk` | `address` |
| geometry | `coordinates`, reprojected from EPSG:25833 |
| `oeffnungszeiten` | a leading `"01.06. - 31.08.:"` line → `season`; the rest → the hours |
| `hinweis` | `description` — **and** the source of the amenity tags |
| `rollstuhlgerechter_zugang` | `is_accessible` |
| `id` | `external_id` — recorded, never matched on |
| `link` | read but not mapped — the *district's* page, shared by up to 22 places |
| — | no `fees_desc`: the feed says nothing about price, and "Free" would be our claim, not its |

⚠️ **`is_accessible` is exact equality, never a substring test.** Three of the four values contain
the word `rollstuhlgerecht` and only one of them means it: `eingeschränkt rollstuhlgerecht` (27
records) and `nicht rollstuhlgerecht` (13) both read as a match to `in`. And "limited" does not earn
the flag — `is_accessible` is a promise about step-free access, the same call the toilets adapter
made on `barrierearm`.

⚠️ **The amenity tags are mined from `hinweis`, which is upstream free text**, so the rules are
narrow on purpose: sentence by sentence, and never from a sentence carrying a negation. 15 of the
`WC` mentions in this feed are *accessibility* statements — "Es ist kein rollstuhlgerechtes WC
vorhanden" — and a keyword match without `_NEGATION` would tag every one of them as a toilet. The
mapping is pinned by a regression table over all 126 records, so a re-worded feed fails a test
rather than the map.

⚠️ `external_id_is_stable = False` (inherited). `id` runs 1…126 with no gaps, which is an export
ordinal wearing an identifier's name. It is recorded, and the resolver rewrites it when the natural
key re-matches.

⚠️ **`natural_key` is built from the raw `kuehle_raeume` text**, never from `name` — see
`app.ingest.berlin_toilets` for the full reasoning. It is also what keeps the two venues at
Bat-Yam-Platz 1 (a seniors' centre and a library, 50 m apart in one complex) two identities.
"""

import re

from app.ingest import sources
from app.ingest.hours import parse_opening_hours
from app.ingest.keys import content_hash, natural_key
from app.ingest.models import NormalizedRecord
from app.ingest.season import split_dated_season
from app.ingest.text import short_location
from app.ingest.wfs import BerlinWfsSource
from app.schemas.suggestions import (
    MAX_ADDRESS_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_NAME_LENGTH,
    SuggestedData,
    SuggestedTag,
)

#: What every record is. The feed's whole subject is heat relief, so this is its identity rather
#: than a property of it — unlike everything in `_AMENITY_TAGS`, which is read out of prose.
COOLING_TAG = "cooling"

#: Seven decimals is ~1 cm — far past the feed's accuracy, and enough that the same input always
#: hashes the same way.
_COORDINATE_PRECISION = 7
_WHITESPACE = re.compile(r"\s+")

#: The one value that means step-free. Compared with `casefold`, because 3 of 126 records
#: capitalize it — and by **equality**, because two of the other values contain it.
_ACCESSIBLE = "rollstuhlgerecht"

#: Amenities `hinweis` states in prose, and the tag each earns. Narrow patterns: `Toilette` and
#: `WC` are the words for a toilet, `Sitzgelegenheiten` (seating) and `Spiele` (games) have no tag
#: and get none invented for them. No `device_charging` rule either — not one record mentions a
#: socket, and a rule with no evidence behind it is a guess about the next export.
_AMENITY_TAGS = (
    ("toilet", re.compile(r"toilett|\bWC\b", re.IGNORECASE)),
    ("drinking_water", re.compile(r"trinkwasser|wasserspender", re.IGNORECASE)),
    ("wifi", re.compile(r"w-?lan\b|wifi", re.IGNORECASE)),
    ("baby_changing", re.compile(r"wickelti|wickelm", re.IGNORECASE)),
)
#: ⚠️ What makes the mining safe enough to do at all. A sentence that negates or qualifies says the
#: amenity is **missing**, and the feed is full of them — "Es ist kein rollstuhlgerechtes WC
#: vorhanden", "Ein rollstuhlgerechtes WC ist nicht vorhanden", "Das WC ist nur eingeschränkt mit
#: Rollstühlen nutzbar". Skipping the whole sentence is deliberately blunt: it also drops
#: "Die Toiletten sind nicht rollstuhlgerecht zugänglich", where a toilet does exist, and that is
#: the right way to be wrong — a tag the map does not show costs less than one it shows falsely.
_NEGATION = re.compile(r"\bkein\w*\b|\bnicht\b|eingeschränkt", re.IGNORECASE)
#: Sentence-ish. German prose here is one statement per line or per full stop, and the mining has to
#: be per statement — a note reads "Es gibt Trinkwasser […]. Es ist kein rollstuhlgerechtes WC
#: vorhanden.", where one sentence grants and the next denies.
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n")


class BerlinCoolRoomsSource(BerlinWfsSource):
    key = "berlin_cool_rooms"
    display_name = "Geoportal Berlin — Kühle Räume (Hitzeschutz)"
    service_name = "kuehle_raeume"
    type_name = "kuehle_raeume:kuehle_raeume"

    def _record(self, properties: dict, *, lon: float, lat: float) -> NormalizedRecord | None:
        venue = (properties.get("kuehle_raeume") or "").strip()
        if not venue:
            return None  # a place we cannot name is a place nobody can be sent to

        lon = round(lon, _COORDINATE_PRECISION)
        lat = round(lat, _COORDINATE_PRECISION)
        # ⚠️ The season comes off first: it and the weekly schedule share one field, and the hours
        # parser is all-or-nothing, so a `"01.06. - 31.08.:"` line left in front of them refuses
        # the whole value.
        months, schedule = split_dated_season(properties.get("oeffnungszeiten"))
        hours = parse_opening_hours(schedule)
        title = short_location(venue, max_length=MAX_NAME_LENGTH)

        payload = SuggestedData(
            name=title,
            description=_description(
                properties,
                full_name=venue if title != venue else None,
                unparsed_hours=hours.unparsed,
            ),
            address=_address(properties.get("adresse"), properties.get("bezirk")),
            coordinates=[lon, lat],
            is_accessible=_accessible(properties),
            tags=_tags(properties),
            season=months,
            operating_hours=list(hours.rules) or None,
        )
        external_id = properties.get("id")
        return NormalizedRecord(
            external_id=None if external_id is None else str(external_id),
            # ⚠️ The source's own text, not `payload.name` — see the module docstring.
            natural_key=natural_key(lon, lat, venue),
            content_hash=content_hash(payload.model_dump(mode="json", exclude_none=True)),
            payload=payload,
        )


def _accessible(properties: dict) -> bool:
    """Step-free, or not. See the module docstring for why this is `==` and not `in`."""
    return (properties.get("rollstuhlgerechter_zugang") or "").strip().casefold() == _ACCESSIBLE


def _address(adresse: str | None, bezirk: str | None) -> str:
    """The feed's street address plus its district.

    Unlike the toilets this feed publishes a real postal address (123 of 126 carry a postcode and
    "Berlin"), so the district is the only thing added — and it belongs here rather than in
    `description` because it is *where the place is*, and the console's point browser searches this.
    """
    full = " ".join((adresse or "").split())
    district = (bezirk or "").strip()
    return f"{full}, {district}"[:MAX_ADDRESS_LENGTH] if district else full[:MAX_ADDRESS_LENGTH]


def _tags(properties: dict) -> list[SuggestedTag]:
    """`cooling`, plus whatever `hinweis` says the venue has — see the module docstring."""
    names = [COOLING_TAG]
    note = properties.get("hinweis") or ""
    for sentence in _SENTENCE.split(note):
        if _NEGATION.search(sentence):
            continue
        names.extend(
            tag for tag, pattern in _AMENITY_TAGS if tag not in names and pattern.search(sentence)
        )
    return [SuggestedTag(name=name) for name in names]


def _description(
    properties: dict, *, full_name: str | None, unparsed_hours: str | None
) -> str | None:
    """The feed's prose, in the order a reader wants it: what the place is, then when it opens.

    The venue's untrimmed name leads, but only when the title dropped something — five records,
    where the tail was a wing of a building or the operating association ("(Mittelhof e.V.)"). The
    toilets adapter can leave that to `address`, which holds its full `standort`; here `address` is
    the street address, so this is the only place the original survives.

    Bounded like `name` and `address` are: every part of this is upstream free text, and a field
    bound the feed overruns must cost that one record, never the run.
    """
    parts: list[str] = []
    if full_name:
        parts.append(full_name)
    note = _WHITESPACE.sub(" ", (properties.get("hinweis") or "").strip())
    if note:
        parts.append(note)
    if unparsed_hours:
        parts.append(f"Opening hours: {_WHITESPACE.sub(' ', unparsed_hours).strip()}")
    return "\n".join(f"{part.rstrip('.')}." for part in parts)[:MAX_DESCRIPTION_LENGTH] or None


sources.register(BerlinCoolRoomsSource())
