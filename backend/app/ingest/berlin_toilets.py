"""Berlin public toilets (`toiletten`), refreshed from the districts yearly.

Field mapping:

| Feed | Ours |
|---|---|
| `standort` | `NAME_PREFIX + short_location(...)` → `name`; the **full** text → `address` |
| `bezirk` | appended to `address` |
| geometry | `coordinates`, reprojected from EPSG:25833 |
| `oeffnungszeiten` | a leading `"April-Oktober"` → `season`; the rest → `operating_hours` |
| — | where the rest does not parse, the text itself → `description` (and see `_FROST_CLOSURE`) |
| `modelltyp`, `betreiber` | `description` — German label, the value verbatim |
| `nutzungsentgelt`, `zahlungsart` | `fees_desc` |
| `barrierefrei` | `is_accessible` |
| `wickeltisch` | the `baby_changing` tag |
| `symbol` | part of the **`natural_key`** (see below); no column wants it |
| `vertrag`, `barrierearm` | read but not mapped — nothing in the schema wants them |

⚠️ `external_id_is_stable = False`. The feed's `fid` runs from 2 to 7055 across 537 records, which
is the signature of an export ordinal: matching on it would duplicate every place the day the
districts re-export. It is still recorded, and the merge **rewrites** it when the natural key
re-matches.

⚠️ **`natural_key` is built from the raw `standort` and `symbol`, never from `name`.** The name is
*our* formatting — the prefix and the trim are product decisions that will be tuned. Keying identity
on it would silently re-identify every ledger row the day someone adjusts the wording, and every
place would import a second time.

⚠️ **`symbol` is in the key because a `standort` is an address, not a place.** Berlin publishes two
facilities at one address twice over — a *Berliner Toilette* and a free `Pissoir` about 4 m away, at
Trakehner Allee (fids 162 / 274) and at S-Bhf. Olympiastadion (273 / 276). On `standort` alone the
four collapse into two keys, and the second of each pair spends every run as a conflict a human must
answer: created, it makes two ledger rows share one key and *both* records then resolve ambiguously
for ever; dismissed, the place never lands. `symbol` is the feed's own coarse type — `Hauptlogo`,
`Hauptlogo (nicht UP)`, `Nebenlogo`, `Pissoir` — so it separates exactly those pairs and nothing
else, and being the **source's** text it is bound by the same rule as `standort` above.

`barrierearm` ("low-barrier") is deliberately ignored: `is_accessible` is a promise about step-free
access, and the feed keeps it apart from `barrierefrei`. Only the
stricter field earns the flag.
"""

import re

from app.ingest import sources
from app.ingest.hours import HOURS_LABEL, parse_opening_hours
from app.ingest.keys import content_hash, natural_key
from app.ingest.models import NormalizedRecord
from app.ingest.season import split_season
from app.ingest.text import short_location
from app.ingest.wfs import BerlinWfsSource
from app.schemas.suggestions import (
    MAX_ADDRESS_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_FEES_DESC_LENGTH,
    MAX_NAME_LENGTH,
    SuggestedData,
    SuggestedHours,
    SuggestedTag,
)

#: Every record is a toilet; a changing table earns the second tag. Both exist in the seeded
#: vocabulary — an unknown tag name would be refused at submit, not here.
TOILET_TAG = "toilet"
BABY_CHANGING_TAG = "baby_changing"

_YES = "ja"
#: Seven decimals is ~1 cm — far past the feed's accuracy, and enough that the same input always
#: hashes the same way.
_COORDINATE_PRECISION = 7
_WHITESPACE = re.compile(r"\s+")

#: What a card title says this place is. Per source, because the other feeds say something else.
NAME_PREFIX = "Öffentliche Toilette: "
#: The fee text for a toilet that costs nothing. ⚠️ The web app translates exactly this word
#: (`web/src/features/place/PlacePage.tsx`); change both together.
FREE = "Kostenlos"
#: What is left for the trimmed location once the prefix has had its share of the field bound.
_TITLE_LENGTH = MAX_NAME_LENGTH - len(NAME_PREFIX)

#: `"24h\\n Winterschließzeit bei Temperaturen unter 4 bis 5 Grad Minus oder …"`.
#: ⚠️ A product decision, not a parse: closing in frost cannot be stored as hours, so the place
#: keeps its 24 hours and the whole text stays in `description`. It reads "open now" in a frost
#: spell. To reverse the decision, delete this pattern and `_hours_despite_frost`.
_FROST_CLOSURE = re.compile(
    r"24h\s+Winterschließzeit bei Temperaturen unter \d+(?: bis \d+)? Grad Minus"
    r"(?: oder langanhaltende[mnr] Frost)?\.?",
    re.IGNORECASE,
)


class BerlinToiletsSource(BerlinWfsSource):
    key = "berlin_toilets"
    #: The service's own `ServiceIdentification/Title`, behind its publisher — see the naming rule
    #: on `BerlinWfsSource.display_name`.
    display_name = "Geoportal Berlin — Öffentliche Toiletten"
    service_name = "toiletten"
    type_name = "toiletten:toiletten"

    def _record(self, properties: dict, *, lon: float, lat: float) -> NormalizedRecord | None:
        standort = (properties.get("standort") or "").strip()
        if not standort:
            return None  # a place we cannot name is a place nobody can be sent to

        lon = round(lon, _COORDINATE_PRECISION)
        lat = round(lat, _COORDINATE_PRECISION)
        months, schedule = split_season(properties.get("oeffnungszeiten"))
        hours = parse_opening_hours(schedule)

        payload = SuggestedData(
            name=f"{NAME_PREFIX}{short_location(standort, max_length=_TITLE_LENGTH)}",
            description=_description(properties, unparsed_hours=hours.unparsed),
            address=_address(standort, properties.get("bezirk")),
            coordinates=[lon, lat],
            fees_desc=_fees(properties),
            is_accessible=(properties.get("barrierefrei") or "").strip().casefold() == _YES,
            tags=_tags(properties),
            season=months,
            operating_hours=list(hours.rules or _hours_despite_frost(hours.unparsed)) or None,
        )
        external_id = properties.get("fid")
        return NormalizedRecord(
            external_id=None if external_id is None else str(external_id),
            # ⚠️ The source's own text, not `payload.name`, and the *type* as well as the address —
            # see the module docstring for both halves.
            natural_key=natural_key(lon, lat, f"{standort} {_symbol(properties)}"),
            content_hash=content_hash(payload.model_dump(mode="json", exclude_none=True)),
            payload=payload,
        )


def _hours_despite_frost(unparsed: str | None) -> tuple[SuggestedHours, ...]:
    """The 24-hour week of a value that qualifies it only by frost — see `_FROST_CLOSURE`."""
    if unparsed is None or not _FROST_CLOSURE.fullmatch(unparsed):
        return ()
    return parse_opening_hours("24h").rules


def _symbol(properties: dict) -> str:
    """The feed's coarse facility type, for the natural key only — see the module docstring.

    An empty string where the feed is silent, which is a value like any other: it keys those
    records together, which is exactly what `standort` alone did for all of them.
    """
    return " ".join((properties.get("symbol") or "").split())


def _address(standort: str, bezirk: str | None) -> str:
    """The full location description, plus the district — the feed's nearest thing to an address.

    The district is the one useful field with no column of its own, and it belongs here rather than
    in `description`: it is *where the place is*, and the console's point browser searches this.
    """
    district = (bezirk or "").strip()
    full = " ".join(standort.split())
    return f"{full}, {district}"[:MAX_ADDRESS_LENGTH] if district else full[:MAX_ADDRESS_LENGTH]


def _tags(properties: dict) -> list[SuggestedTag]:
    tags = [SuggestedTag(name=TOILET_TAG)]
    if (properties.get("wickeltisch") or "").strip().casefold() == _YES:
        tags.append(SuggestedTag(name=BABY_CHANGING_TAG))
    return tags


def _fee_amount(value: object) -> float | None:
    """`nutzungsentgelt` as a number, or `None` when it is not one.

    ⚠️ The feed publishes it as JSON `int`/`float` today (or `null`), but it is
    district-maintained free text upstream, and German decimals are written with a comma. Formatting
    a `"0,50"` with `:.2f` is a `ValueError` that takes the whole run down — so the type is
    established here rather than assumed at the format string.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def _fees(properties: dict) -> str | None:
    """`"Kostenlos"`, `"0,50 € (Karte/App)"`, or nothing at all when the feed is silent.

    A value that is neither a number nor empty is carried **verbatim** ("auf Anfrage"): a person can
    read what the formatter could not, and dropping it would lose the only thing the feed said about
    the price.
    """
    fee = properties.get("nutzungsentgelt")
    payment = (properties.get("zahlungsart") or "").strip()
    suffix = f" ({payment})" if payment else ""
    if fee is None:
        return f"Zahlung: {payment}" if payment else None
    amount = _fee_amount(fee)
    if amount is None:
        text = " ".join(str(fee).split())
        return (text + suffix)[:MAX_FEES_DESC_LENGTH] if text else FREE
    if not amount:
        return FREE  # "0,00 €" reads like a price, not like free
    price = f"{amount:.2f}".replace(".", ",")
    return f"{price} €{suffix}"[:MAX_FEES_DESC_LENGTH]


def _description(properties: dict, *, unparsed_hours: str | None) -> str | None:
    """The feed's prose, in the order a reader wants it: what it is, who runs it, when it opens.

    The hours line is the one that matters — it is how the records whose opening times no parser
    should guess at still tell a user something. Its whitespace is collapsed because the source
    embeds newlines and trailing blank lines inside the value.

    Bounded like `name` and `address` are: every part of this is upstream free text, and a field
    bound the feed overruns must cost that one record, never the run.
    """
    parts: list[str] = []
    for field in ("modelltyp", "betreiber"):
        value = (properties.get(field) or "").strip()
        if value:
            parts.append(value if field == "modelltyp" else f"Betreiber: {value}")
    if unparsed_hours:
        parts.append(f"{HOURS_LABEL} {_WHITESPACE.sub(' ', unparsed_hours).strip()}")
    return "\n".join(f"{part.rstrip('.')}." for part in parts)[:MAX_DESCRIPTION_LENGTH] or None


sources.register(BerlinToiletsSource())
