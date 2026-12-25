"""Which place is this record? The tiered resolver behind every re-import.

⚠️ **Identity is location, not the identifier**. A WFS `fid` is frequently an
export ordinal, so the tiers run cheapest-and-safest first and each one is allowed to decide
*nothing*:

1. **`external_id`** — only where the adapter sets `external_id_is_stable`. None of the three
   Berlin feeds does, so this tier exists, is tested, and is currently never taken in production.
2. **`natural_key`** — the record's geohash cell **and its eight neighbours**
   (`keys.neighboring_keys`), because the key is a grid and two points 40 m apart can fall either
   side of a boundary.
3. **Spatial scoring** — points within `MATCH_RADIUS_M`, scored on distance, name and tag overlap.
   Two of those three are also **vetoes**, because a weighted sum cannot express "whatever else
   agrees, this is not the same place": a candidate whose name has nothing in common with the
   record's is dropped (`MIN_NAME_SIMILARITY`), and so is one whose tags contradict it outright
   (`_tags_contradict`).

The result is a **band**, and the middle one decides nothing on purpose: `AMBIGUOUS` is a conflict
a human resolves, never a write. Two further rules make a run's decisions safe as a set rather than
one at a time:

⚠️ **A point this source has never imported is never claimed automatically.** A tier-3 match onto a
point with no ledger row is a conflict even at a high score — that point is somebody's contribution
(or another feed's), and silently adopting it would let an import take ownership of hand-entered
data on a coincidence of geography. With a ledger row it is a genuine re-match, and the merge
re-keys the row it found.

⚠️ **One record per ledger row per run.** Two records resolving to the same row are both conflicts;
without that, the second would overwrite what the first just merged and the feed's own duplicate
would look like an update.
"""

import logging
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import ColumnElement, and_, cast, func, select
from sqlalchemy.orm import Session, aliased

from app.db.models import Tag, UtilityPoint, UtilityPointSource, UtilityPointTag
from app.ingest.keys import neighboring_keys, slugify_name, split_key
from app.ingest.models import NormalizedRecord
from app.ingest.sources import Source

logger = logging.getLogger(__name__)

#: How far tier 3 looks. A place whose coordinate moved further than this between exports is not
#: something a scorer should claim to recognize.
MATCH_RADIUS_M = 75.0
#: Beyond a handful, the extras are neither the match nor the reason it was ambiguous.
MAX_CANDIDATES = 5

#: Score weights. Distance leads because it is the one signal no formatting choice can move; the
#: name matters nearly as much because two toilets 20 m apart are common in Berlin.
_WEIGHT_DISTANCE = 0.45
_WEIGHT_NAME = 0.40
_WEIGHT_TAGS = 0.15

#: Band thresholds over the weighted score. `HIGH` merges, `AMBIGUOUS` goes to a human, below
#: `AMBIGUOUS` the record is simply new.
HIGH_SCORE = 0.75
AMBIGUOUS_SCORE = 0.45

#: ⚠️ **The name is a veto, not just a term.** Distance and a shared tag alone put any two toilets
#: within 75 m at ~0.5, so without this floor ordinary urban density becomes a permanent conflict
#: list: a park with four separate toilets would produce four conflicts that no run could ever
#: resolve. Two places whose names have nothing in common are not the same
#: place however close they stand — and tier 2 already caught the case where the name *is* the same.
MIN_NAME_SIMILARITY = 0.5


class MatchTier(StrEnum):
    """Which tier decided — carried into the plan document, so a reviewer sees *why*."""

    EXTERNAL_ID = "external_id"
    NATURAL_KEY = "natural_key"
    SPATIAL = "spatial"
    NONE = "none"


class MatchBand(StrEnum):
    HIGH = "high"
    AMBIGUOUS = "ambiguous"
    LOW = "low"


@dataclass
class RunState:
    """What a run remembers between records — three guards that only make sense at feed scale,
    plus the bookkeeping that keeps a conflict from also reading as a removal.

    ⚠️ `feed_keys` is the whole feed's natural keys, known **before** the first record is resolved.
    It is what stops a record claiming a point that another record of the same feed owns: Berlin
    lists five separate toilets around the Olympiastadion, 8 to 45 m apart, whose `standort` strings
    share a long prefix. Scored pairwise they look like one place that moved; but each of them is
    another record's exact key, and a point whose ledger key is still in this feed is spoken for.
    Without this the five collapse into one and then swap data on alternate runs forever.
    """

    #: Every `natural_key` in the feed being planned.
    feed_keys: frozenset[str]
    #: Ledger rows already resolved to, so two records cannot claim one imported place.
    claimed: set[int] = field(default_factory=set)
    #: Keys already planned → every `content_hash` planned under each. A key alone cannot say
    #: whether a second record is the same place listed twice or a second facility that happens to
    #: share the key, and only the first of those may be refused a place of its own.
    seen_hashes: dict[str, set[str]] = field(default_factory=dict)
    #: ⚠️ Ledger rows a **conflict** pointed at — accounted for by this run, but claimed by nobody.
    #: The distinction from `claimed` is the whole point: a conflict must not block a later record
    #: from matching that row exactly at tier 2, but it must stop `merge.proposed_removals` calling
    #: the row absent. Without it a record we cannot identify proposes deleting the very place it
    #: was scored against — the plan saying "unsure what this is" and "remove it" at once.
    contested: set[int] = field(default_factory=set)


@dataclass(frozen=True)
class Candidate:
    """A point the resolver considered, with everything a human needs to judge it."""

    point_id: int
    name: str
    distance_m: float
    score: float
    is_active: bool
    ledger_id: int | None


@dataclass(frozen=True)
class Match:
    """What the record resolved to. `ledger` is set only for a `HIGH` band — the merge's input."""

    tier: MatchTier
    band: MatchBand
    ledger: UtilityPointSource | None = None
    candidates: tuple[Candidate, ...] = ()
    #: Why this is not a match, in words a reviewer can act on. Set on `AMBIGUOUS` only.
    note: str | None = None
    #: Whether the matched point is still live. ⚠️ Carried because the ledger is read *without* an
    #: active filter: a soft-deleted point still matches, and the merge has to know not to edit it.
    point_is_active: bool = True

    @property
    def point_id(self) -> int | None:
        return None if self.ledger is None else self.ledger.utility_point_id


def resolve_record(
    session: Session, source: Source, record: NormalizedRecord, state: RunState
) -> Match:
    """Resolve one record against the ledger and the map. Reads only; writes are the merge's job.

    `state` is the run's memory and must be the **same object** for every record of a feed — see
    `RunState` for the three things it prevents, none of which one record can see on its own.
    """
    lon, lat = _coordinates(record)

    if source.external_id_is_stable and record.external_id is not None:
        distance = _distance_to(lon, lat)
        row = session.execute(
            select(UtilityPointSource, UtilityPoint.name, UtilityPoint.is_active, distance)
            .join(UtilityPoint, UtilityPoint.id == UtilityPointSource.utility_point_id)
            .where(
                UtilityPointSource.source == source.key,
                UtilityPointSource.external_id == record.external_id,
            )
        ).first()
        if row is not None:
            ledger, name, is_active, distance_m = row
            # ⚠️ A single-element `candidates`, not the empty default — an ambiguous return
            # clears `Match.ledger` (see `_claim`), so this is the only way `merge._conflict` can
            # still learn which row a claim collision was about and add it to `RunState.contested`.
            # Without it, a tier-1 collision proposes removing the very place it named.
            candidate = Candidate(
                point_id=ledger.utility_point_id,
                name=name,
                distance_m=round(distance_m, 1),
                score=1.0,  # the id matched exactly; nothing here scored it
                is_active=is_active,
                ledger_id=ledger.id,
            )
            return _claim(MatchTier.EXTERNAL_ID, ledger, state, (candidate,), is_active=is_active)

    key_match = _match_by_natural_key(session, source, record, lon=lon, lat=lat)
    if key_match is not None:
        if key_match.ledger is None:
            return key_match  # ambiguous: several rows share the name in this neighbourhood
        return _claim(
            MatchTier.NATURAL_KEY,
            key_match.ledger,
            state,
            key_match.candidates,
            is_active=key_match.point_is_active,
        )

    return _match_by_score(session, source, record, lon=lon, lat=lat, state=state)


def _match_by_natural_key(
    session: Session, source: Source, record: NormalizedRecord, *, lon: float, lat: float
) -> Match | None:
    """Tier 2. `None` means "no row carries this name around here", not "no match" — tier 3 follows.

    ⚠️ Read **irrespective of `utility_points.is_active`**: a moderator's removal soft-deletes the
    point and leaves this row, which is exactly what stops the next run re-creating the place.
    """
    distance = _distance_to(lon, lat)
    rows = session.execute(
        select(UtilityPointSource, UtilityPoint.name, UtilityPoint.is_active, distance)
        .join(UtilityPoint, UtilityPoint.id == UtilityPointSource.utility_point_id)
        .where(
            UtilityPointSource.source == source.key,
            UtilityPointSource.natural_key.in_(neighboring_keys(record.natural_key)),
        )
        .order_by(distance)
        .limit(MAX_CANDIDATES)
    ).all()
    if not rows:
        return None

    candidates = tuple(
        Candidate(
            point_id=ledger.utility_point_id,
            name=name,
            distance_m=round(distance_m, 1),
            # The key matched exactly; the score column is what a *reviewer* reads, so it says
            # "this is a key match" rather than re-deriving a number nothing here decided on.
            score=1.0,
            is_active=is_active,
            ledger_id=ledger.id,
        )
        for ledger, name, is_active, distance_m in rows
    )
    if len(rows) == 1:
        return Match(
            MatchTier.NATURAL_KEY,
            MatchBand.HIGH,
            rows[0][0],
            candidates,
            point_is_active=rows[0][2],
        )

    # Several places share this name in this neighbourhood. The nearest wins only when it is the
    # only plausible one; otherwise the feed is telling us something we cannot resolve alone.
    nearest, runner_up = rows[0][3], rows[1][3]
    if nearest <= MATCH_RADIUS_M < runner_up:
        return Match(
            MatchTier.NATURAL_KEY,
            MatchBand.HIGH,
            rows[0][0],
            candidates,
            point_is_active=rows[0][2],
        )
    return Match(
        MatchTier.NATURAL_KEY,
        MatchBand.AMBIGUOUS,
        candidates=candidates,
        note=f"{len(rows)} imported places share this name within {runner_up:.0f} m",
    )


def _match_by_score(
    session: Session,
    source: Source,
    record: NormalizedRecord,
    *,
    lon: float,
    lat: float,
    state: RunState,
) -> Match:
    """Tier 3. Scores nearby points; claims only one this source has imported before."""
    ledger = aliased(UtilityPointSource)
    distance = _distance_to(lon, lat)
    rows = session.execute(
        select(UtilityPoint.id, UtilityPoint.name, UtilityPoint.is_active, distance, ledger)
        .outerjoin(
            ledger,
            and_(
                ledger.utility_point_id == UtilityPoint.id,
                ledger.source == source.key,
            ),
        )
        .where(
            func.ST_DWithin(
                cast(UtilityPoint.geom, Geography),
                cast(_center(lon, lat), Geography),
                MATCH_RADIUS_M,
            )
        )
        .order_by(distance)
        .limit(MAX_CANDIDATES)
    ).all()
    if not rows:
        return Match(MatchTier.NONE, MatchBand.LOW)

    tags_by_point = _tags_for(session, [row[0] for row in rows])
    _, record_slug = split_key(record.natural_key)
    record_tags = {tag.name for tag in record.payload.tags or []}

    scored: list[tuple[float, Candidate, UtilityPointSource | None]] = []
    for point_id, name, is_active, distance_m, ledger_row in rows:
        if _owned_by_another_record(ledger_row, record, state):
            continue  # that point is some other record's place — see `RunState.feed_keys`
        point_tags = tags_by_point.get(point_id, frozenset())
        if _tags_contradict(record_tags, point_tags):
            continue  # not this kind of place at all — see `_tags_contradict`
        similarity = _name_similarity(record_slug, point_name=name, ledger=ledger_row)
        if similarity < MIN_NAME_SIMILARITY:
            continue  # a different place that happens to stand nearby — see MIN_NAME_SIMILARITY
        score = _score(
            distance_m=distance_m,
            similarity=similarity,
            record_tags=record_tags,
            point_tags=point_tags,
        )
        scored.append(
            (
                score,
                Candidate(
                    point_id=point_id,
                    name=name,
                    distance_m=round(distance_m, 1),
                    score=round(score, 3),
                    is_active=is_active,
                    ledger_id=None if ledger_row is None else ledger_row.id,
                ),
                ledger_row,
            )
        )
    if not scored:
        return Match(MatchTier.NONE, MatchBand.LOW)  # neighbours, but none of them this place
    scored.sort(key=lambda item: item[0], reverse=True)
    candidates = tuple(candidate for _, candidate, _ in scored)

    best_score, best, best_ledger = scored[0]
    if best_score < AMBIGUOUS_SCORE:
        return Match(MatchTier.NONE, MatchBand.LOW, candidates=candidates)

    if best_ledger is None:
        # See the module docstring: never claim a point this source has not imported.
        return Match(
            MatchTier.SPATIAL,
            MatchBand.AMBIGUOUS,
            candidates=candidates,
            note=(
                f"scores {best_score:.2f} against “{best.name}” at {best.distance_m:.0f} m, "
                "which this source has never imported"
            ),
        )
    if best_score < HIGH_SCORE:
        return Match(
            MatchTier.SPATIAL,
            MatchBand.AMBIGUOUS,
            candidates=candidates,
            note=f"best score {best_score:.2f} is short of {HIGH_SCORE} — too close to call",
        )
    return _claim(MatchTier.SPATIAL, best_ledger, state, candidates, is_active=best.is_active)


def _owned_by_another_record(
    ledger: UtilityPointSource | None, record: NormalizedRecord, state: RunState
) -> bool:
    """Is this candidate the place a *different* record of the same feed identifies?

    ⚠️ The Olympiastadion rule (see `RunState`). A point whose stored key is still published by this
    feed under some other record is that record's, and it will match it exactly at tier 2 — so
    scoring it against this one can only produce a wrong answer.
    """
    if ledger is None:
        return False
    return ledger.natural_key != record.natural_key and ledger.natural_key in state.feed_keys


def _claim(
    tier: MatchTier,
    ledger: UtilityPointSource,
    state: RunState,
    candidates: tuple[Candidate, ...] = (),
    *,
    is_active: bool,
) -> Match:
    """A high-band match, unless this run already gave that ledger row to another record."""
    if ledger.id in state.claimed:
        return Match(
            tier,
            MatchBand.AMBIGUOUS,
            candidates=candidates,
            note="another record in this run already resolved to the same imported place",
        )
    return Match(tier, MatchBand.HIGH, ledger, candidates, point_is_active=is_active)


def _name_similarity(
    record_slug: str, *, point_name: str, ledger: UtilityPointSource | None
) -> float:
    """How alike the two names are, comparing **like with like** wherever that is possible.

    ⚠️ For a point this source imported before, the comparison is source text against the *stored*
    source text (the ledger's own slug) — both derived the same way, so a drifting `standort` is
    measured against what it drifted from. Comparing it to `point.name` instead measures our own
    formatting: the toilets adapter trims four different Olympiastadion locations down to one
    display name, which reads as a perfect match between four different places.

    For a point nobody imported — a contribution — there is no source text to compare with, so a
    display name is all there is, and this is a signal rather than evidence.
    """
    if ledger is not None:
        return SequenceMatcher(None, record_slug, split_key(ledger.natural_key)[1]).ratio()
    return SequenceMatcher(None, record_slug, slugify_name(point_name)).ratio()


def _tags_contradict(record_tags: set[str], point_tags: frozenset[str]) -> bool:
    """Do the two sides disagree about what kind of place this is?

    ⚠️ **A veto, not a term** — the same reasoning as `MIN_NAME_SIMILARITY`, and against the same
    failure. Tag overlap carries only `_WEIGHT_TAGS` of the score, so two records whose tag sets are
    *disjoint* cannot be pulled out of the ambiguous band by proximity and a shared street name:
    measured on the live feeds, a fountain 5 m from an already-imported toilet sharing its street
    scores 0.69, and since disjoint tags contribute `0.0` at any weight, no weight short of 0.45 —
    heavier than distance — would move it. With several feeds over one city that is a conflict list
    growing with every source added, every item of it answerable only "a new place". A public toilet
    is not a drinking fountain however close it stands.

    ⚠️ **Silence is not disagreement.** A point carrying no tags at all — a bare contribution — says
    nothing about its kind and stays a candidate, or the never-adopt-a-contribution rule acquires a
    hole exactly where it matters. The cost of the veto is the narrow converse: a point whose
    category tag a moderator edited away *and* which then drifts far enough to need tier 3 is
    created a second time rather than raised as a conflict. Tiers 1 and 2 are untouched, so it takes
    both failures at once.
    """
    if not record_tags or not point_tags:
        return False
    return not (record_tags & point_tags)


def _score(
    *,
    distance_m: float,
    similarity: float,
    record_tags: set[str],
    point_tags: frozenset[str],
) -> float:
    """Distance, name and tag overlap, weighted into one 0..1 number.

    Tag overlap is Jaccard, and contributes nothing when neither side carries tags rather than
    scoring a vacuous agreement as a match. A *non-empty* disagreement never reaches here at all —
    `_tags_contradict` has already dropped the candidate.
    """
    proximity = max(0.0, 1.0 - distance_m / MATCH_RADIUS_M)
    union = record_tags | point_tags
    overlap = len(record_tags & point_tags) / len(union) if union else 0.0
    return _WEIGHT_DISTANCE * proximity + _WEIGHT_NAME * similarity + _WEIGHT_TAGS * overlap


def _tags_for(session: Session, point_ids: list[int]) -> dict[int, frozenset[str]]:
    """Tag names per point, for the scorer. One query for the whole candidate set."""
    rows = session.execute(
        select(UtilityPointTag.utility_point_id, Tag.name)
        .join(Tag, Tag.id == UtilityPointTag.tag_id)
        .where(UtilityPointTag.utility_point_id.in_(point_ids))
    ).all()
    grouped: dict[int, set[str]] = {}
    for point_id, name in rows:
        grouped.setdefault(point_id, set()).add(name)
    return {point_id: frozenset(names) for point_id, names in grouped.items()}


def _center(lon: float, lat: float) -> ColumnElement:
    """A 4326 geometry for the record's coordinate. ⚠️ `[lon, lat]`, per the axis convention."""
    return func.ST_SetSRID(func.ST_MakePoint(lon, lat), 4326)


def _distance_to(lon: float, lat: float) -> ColumnElement:
    """Metres between a point's geometry and the record, via the geography cast search also uses."""
    return func.ST_Distance(cast(UtilityPoint.geom, Geography), cast(_center(lon, lat), Geography))


def _coordinates(record: NormalizedRecord) -> tuple[float, float]:
    """`[lon, lat]` off the normalized payload, which `normalize()` guarantees for every record."""
    coordinates = record.payload.coordinates
    if coordinates is None:  # pragma: no cover - an adapter that omits them fails far earlier
        raise ValueError(f"record {record.natural_key} has no coordinates")
    lon, lat = coordinates
    return lon, lat
