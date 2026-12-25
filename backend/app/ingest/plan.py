"""The plan document: what a run *would* do, as a file a human reads and an apply consumes.

⚠️ **The preview is the review, and it must be the thing that gets applied**. A
dry run writes this document; `--apply --plan <file>` applies **its** items rather than re-planning,
so what commits is what was approved. Recomputing at apply time would commit something nobody saw —
the feed can move between the two, and on a 510-record import nobody would notice which of them did.

It is a Pydantic model rather than an ad-hoc dict because it is a **contract with three readers**:
the operator reading JSON, `--apply --plan` parsing it back, and the runner and console, which
persist these items as `import_run_items` and render them in the console. Every actionable item
therefore carries the whole `payload` and its `content_hash` — enough to rebuild the record it came
from, so applying needs the file and the database, never the feed a second time.

⚠️ Conflicts and proposed removals live **here and nowhere else**: they are not rows in the
moderation queue. The importer is staff, so `submit_suggestion` cannot produce a PENDING row for it;
a conflict has no approvable payload (the open question is *identity*, not content); and a queued
`DELETE_POINT` would be decidable by any moderator with no view of the run behind it. The runner
gives them rows and the console the buttons; an undecided conflict is re-derived identically by the
next run, because nothing is written for it.
"""

import datetime
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.ingest.matching import MatchBand, MatchTier
from app.ingest.merge import ActionKind, PlannedAction, ProposedRemoval
from app.ingest.sources import Source
from app.schemas.suggestions import SuggestedData

#: The plan format's own version, stamped on every document. `--apply --plan` refuses anything
#: else: an item shape that changed under a saved file is exactly the case where guessing is worse
#: than stopping.
PLAN_VERSION = 1


class FieldChange(BaseModel):
    """One field an update would move. Both sides, because the review is the diff."""

    model_config = ConfigDict(extra="forbid")

    before: Any = None
    after: Any = None


class CandidateOut(BaseModel):
    """A point the resolver weighed — what judging a conflict needs, without the database."""

    model_config = ConfigDict(extra="forbid")

    point_id: int
    name: str
    distance_m: float
    score: float
    is_active: bool
    imported_before: bool


class PlanItem(BaseModel):
    """One record's decision. Which fields are set depends on `action` — see `from_action`."""

    model_config = ConfigDict(extra="forbid")

    action: ActionKind
    natural_key: str
    tier: MatchTier = MatchTier.NONE
    band: MatchBand = MatchBand.LOW
    external_id: str | None = None
    point_id: int | None = None
    ledger_id: int | None = None
    #: The display name a reviewer scans the file by — ours for a create, the point's for a match.
    name: str | None = None
    note: str | None = None
    #: Set on create/update/stale-skip: the full normalized payload and its digest, which is what
    #: makes this file applicable on its own. A plain skip carries neither — 494 unchanged records
    #: must not bury the five that matter.
    content_hash: str | None = None
    payload: SuggestedData | None = None
    changes: dict[str, FieldChange] | None = None
    candidates: list[CandidateOut] | None = None
    #: ⚠️ A CONFLICT this feed already listed, byte for byte. It is what says "there is nothing to
    #: create" — read by `runner._decision_target` **and** by `import_run.html`, which is the only
    #: way the button and the refusal can agree. `False` reads as creatable.
    feed_duplicate: bool = False
    #: ⚠️ A CONFLICT whose `natural_key` something else already answers to. The *other* half of
    #: "may this be created as a new place", read by the same two places for the same reason: a
    #: second ledger row under one key is the permanently-ambiguous state, where both records
    #: conflict on every future run and neither point ever takes a feed edit again. Also absent
    #: from older plans, and `False` likewise reads as creatable — re-plan rather than decide.
    key_taken: bool = False

    @classmethod
    def from_action(cls, action: PlannedAction) -> "PlanItem":
        detailed = action.kind is not ActionKind.SKIP or action.snapshot_stale
        return cls(
            action=action.kind,
            natural_key=action.record.natural_key,
            tier=action.match.tier,
            band=action.match.band,
            external_id=action.record.external_id,
            point_id=action.point_id,
            ledger_id=action.ledger_id,
            name=action.record.payload.name,
            note=action.note,
            content_hash=action.record.content_hash if detailed else None,
            payload=action.record.payload if detailed else None,
            changes=(
                {
                    name: FieldChange(before=before, after=after)
                    for name, (before, after) in action.changes.items()
                }
                if action.changes
                else None
            ),
            candidates=(
                [
                    CandidateOut(
                        point_id=candidate.point_id,
                        name=candidate.name,
                        distance_m=candidate.distance_m,
                        score=candidate.score,
                        is_active=candidate.is_active,
                        imported_before=candidate.ledger_id is not None,
                    )
                    for candidate in action.match.candidates
                ]
                if action.kind is ActionKind.CONFLICT
                else None
            ),
            feed_duplicate=action.feed_duplicate,
            key_taken=action.key_taken,
        )

    @classmethod
    def removal(cls, removal: ProposedRemoval) -> "PlanItem":
        """A ledger row the feed stopped mentioning. Carries no payload — there is nothing to
        write, only a decision to take (rule 5)."""
        seen = "never" if removal.last_seen_at is None else f"{removal.last_seen_at:%Y-%m-%d %H:%M}"
        return cls(
            action=ActionKind.REMOVE,
            natural_key=removal.natural_key,
            point_id=removal.point_id,
            ledger_id=removal.ledger_id,
            name=removal.name,
            note=f"absent from the feed; last seen {seen}",
        )


class PlanDocument(BaseModel):
    """A whole run's intentions: the counts a human decides on, then every record behind them."""

    model_config = ConfigDict(extra="forbid")

    version: int = PLAN_VERSION
    source: str
    source_display: str
    planned_at: datetime.datetime
    cluster_id: int
    #: Set when the plan was built from a committed capture rather than the live feed — the one
    #: thing that makes two documents of the same source incomparable.
    fixture: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    #: the feed-shape summary (records, refused, outside the cluster, hours and tag spread),
    #: carried through because it answers "is this feed sane" before any item is read.
    feed: dict[str, Any] = Field(default_factory=dict)
    items: list[PlanItem] = Field(default_factory=list)

    def actionable(self) -> list[PlanItem]:
        """Just the items an apply would touch, in file order."""
        return [item for item in self.items if item.action in APPLIED_ACTIONS]


def build_document(
    source: Source,
    *,
    cluster_id: int,
    actions: Sequence[PlannedAction],
    removals: Sequence[ProposedRemoval],
    feed: dict[str, Any],
    fixture: str | None = None,
) -> PlanDocument:
    """Assemble the document. Ordered creates → updates → conflicts → removals → skips.

    That order is the reading order, not the execution order: the four kinds that need attention
    come first, and the hundreds of unchanged records sit at the end where a reviewer can stop.
    """
    items = [PlanItem.from_action(action) for action in actions]
    items.extend(PlanItem.removal(removal) for removal in removals)
    items.sort(key=lambda item: _READING_ORDER[item.action])

    counts = dict.fromkeys((kind.value for kind in ActionKind), 0)
    for item in items:
        counts[item.action.value] += 1

    return PlanDocument(
        source=source.key,
        source_display=source.display_name,
        planned_at=datetime.datetime.now(datetime.UTC),
        cluster_id=cluster_id,
        fixture=fixture,
        counts=counts,
        feed=feed,
        items=items,
    )


#: What `--apply` acts on. Conflicts and removals are decisions, and a skip is already correct.
APPLIED_ACTIONS = frozenset({ActionKind.CREATE, ActionKind.UPDATE})

#: Share of the feed a run may propose to change before it is called anomalous.
MAX_CHANGED_SHARE = 0.20
#: Share of the feed the resolver may fail to identify before the same.
MAX_UNMATCHED_SHARE = 0.10


def anomalies(counts: Mapping[str, int], feed: Mapping[str, Any]) -> list[str]:
    """Is this plan's *shape* plausible? One sentence per thing that is not.

    A **warning, not an abort**: an anomalous run renders a banner and costs the admin a second
    confirm. A human is in the loop, so refusing is the wrong tool, and an admin approving 510 rows
    blind is the failure mode a summary alone does not fix.

    Deliberately over `counts` and `feed` — the two summaries a run row already carries — rather
    than over a `PlanDocument`, so the source list and the pre-apply banner cost no item rows.

    ⚠️ **A source's first import trips this, and that is intended**: every record is a create, so
    the changed share is 100%. The message names that reason, and the second confirm on 510 new
    points is exactly the friction this check exists to add.
    """
    records = feed.get("records")
    if not isinstance(records, int) or records <= 0:
        # No feed summary at all is not an anomaly; an empty feed
        # very much is — it is what a moved endpoint, an expired licence or a broken filter looks
        # like, and every record in the ledger would read as a proposed removal.
        if records == 0:
            return ["the feed returned no records at all — every imported place looks removed"]
        return []

    found: list[str] = []
    changed = sum(
        counts.get(kind.value, 0)
        for kind in (ActionKind.CREATE, ActionKind.UPDATE, ActionKind.REMOVE)
    )
    unmatched = counts.get(ActionKind.CONFLICT.value, 0)

    if changed > records * MAX_CHANGED_SHARE:
        creates = counts.get(ActionKind.CREATE.value, 0)
        why = (
            "every record is new — this source has never been imported"
            if creates == changed == records
            else f"{changed} of {records} records would change"
        )
        found.append(f"{why} (threshold {MAX_CHANGED_SHARE:.0%})")
    if unmatched > records * MAX_UNMATCHED_SHARE:
        found.append(
            f"{unmatched} of {records} records could not be identified "
            f"(threshold {MAX_UNMATCHED_SHARE:.0%})"
        )
    return found


_READING_ORDER = {
    ActionKind.CREATE: 0,
    ActionKind.UPDATE: 1,
    ActionKind.CONFLICT: 2,
    ActionKind.REMOVE: 3,
    ActionKind.SKIP: 4,
}
