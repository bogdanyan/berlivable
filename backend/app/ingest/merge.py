"""The three-way merge: what a run would do to each record, and how it does it.

⚠️ **Three-way, on the last-imported snapshot**. An `EDIT_POINT` carries only the
fields where *source-then* differs from *source-now*, so a contributor's correction to a field the
feed did not touch survives every refresh, and an unchanged feed is a no-op that bumps no
`updated_at`. Overwrite semantics would destroy contributions on every run — which is the whole
reason `utility_point_sources.snapshot` exists.

⚠️ **The importer is a client of the write path, not a second one** (rule 1). Every create and
every update is a `SuggestRequest` submitted through `suggestions.submit_suggestion` as a MODERATOR
service account, so it inherits bbox validation, tag resolution, key entitlement, the `updated_at`
bump and the `content` log events. Two consequences shape this module: `submit_suggestion`
**commits per call**, so an apply is N transactions and is resumable rather than atomic; and the
ledger row is written **inside** that commit through the `after_merge` hook, so a point and the row
that identifies it can never disagree.

⚠️ **Never delete implicitly** (rule 5). A ledger row no record *accounted for* becomes a
*proposed* removal that a human decides on; nothing here removes anything. Accounted for is wider
than merged into: a row some record could not be told apart from was still recognized by this feed,
so a conflict suppresses the removal it would otherwise imply.
"""

import datetime
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import EventCategory, log_event
from app.db.models import (
    Cluster,
    SuggestionType,
    User,
    UtilityPoint,
    UtilityPointSource,
)
from app.db.suggestions import MergeResult, submit_suggestion
from app.ingest.matching import Match, MatchBand, MatchTier, RunState, resolve_record
from app.ingest.models import IngestError, NormalizedRecord
from app.ingest.sources import Source
from app.ingest.wording import only_wording_changed
from app.schemas.suggestions import SuggestedData, SuggestRequest

logger = logging.getLogger(__name__)

#: The payload fields a source may move. `image_s3_keys` is absent because no feed publishes
#: photographs; `cluster_id` because placement is ours, not the source's; `is_active` because
#: removal is a decision, never a diff.
MERGEABLE_FIELDS = (
    "name",
    "description",
    "address",
    "coordinates",
    "fees_desc",
    "is_accessible",
    "is_pet_allowed",
    "tags",
    "season",
    "operating_hours",
)
#: Compared and re-sent **whole**: a supplied collection replaces on merge, which is what lets a
#: withdrawn tag or a withdrawn schedule actually go.
#:
#: ⚠️ **`season` belongs here, not with the scalars**. It *is* a collection in
#: `SuggestedData` for exactly this reason: a feed that stops publishing a season must be able to
#: put the point back to year-round, and only a collection can send the `[]` that does it. Listing
#: it as a scalar would also be quietly wrong in the other direction — two seasons are compared
#: as whole lists, so `[5, 10]` → `[4, 10]` is one change, not two.
_COLLECTION_FIELDS = frozenset({"tags", "operating_hours", "season"})


class ActionKind(StrEnum):
    """What a run would do with one record — one vocabulary for the CLI, the plan document and
    the persisted run items."""

    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"
    CONFLICT = "conflict"
    #: The one kind no record produces: it comes from a **ledger row** the feed stopped mentioning
    #: (`proposed_removals`), and only an operator's decision acts on it.
    REMOVE = "remove"


@dataclass(frozen=True)
class PlannedAction:
    """One record's decision, before anything is written. The unit the plan document renders."""

    kind: ActionKind
    record: NormalizedRecord
    match: Match
    #: `{field: (before, after)}` for an UPDATE — exactly what the `EDIT_POINT` will carry.
    changes: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    #: Why, when the kind alone does not say it (a skipped removal, a conflict's reason).
    note: str | None = None
    #: A SKIP whose stored snapshot no longer matches what we derive. Nothing to merge, but the
    #: ledger is rewritten so the next run does not re-diff it forever.
    snapshot_stale: bool = False
    #: A CONFLICT that is an earlier record of this run over again, byte for byte — so there is
    #: nothing left to create. What `runner._decision_target` refuses a creation on.
    feed_duplicate: bool = False
    #: A CONFLICT whose `natural_key` is **already spoken for** — by a ledger row of this source or
    #: by another record of this run. Creating it would leave two rows under one key, which is the
    #: permanently-ambiguous state; the other thing `runner._decision_target` refuses on.
    key_taken: bool = False

    @property
    def ledger_id(self) -> int | None:
        return None if self.match.ledger is None else self.match.ledger.id

    @property
    def point_id(self) -> int | None:
        return self.match.point_id


@dataclass(frozen=True)
class ProposedRemoval:
    """A ledger row this run's feed did not mention. Reported, never acted on (rule 5)."""

    ledger_id: int
    point_id: int
    name: str
    natural_key: str
    last_seen_at: datetime.datetime | None


def diff_snapshot(before: dict[str, Any], after: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """The fields where *source-then* differs from *source-now* — the whole of rule 3.

    Both sides are normalized payload dumps (`SuggestedData.model_dump(mode="json",
    exclude_none=True)`), so this compares what a write would have consisted of then against what
    it would consist of now — never the feed's raw records, and never the live point.

    ⚠️ **A scalar the source dropped cannot be cleared.** `SuggestedData` reads a missing field as
    "unchanged", so there is no way to null a `description` through the write path; withdrawing a
    value therefore leaves the last one we imported standing. Collections are different — a
    supplied list *replaces* — so an emptied `tags` is sent as `[]` and really goes.
    """
    changes: dict[str, tuple[Any, Any]] = {}
    for name in MERGEABLE_FIELDS:
        old = before.get(name)
        new = after.get(name)
        if name in _COLLECTION_FIELDS:
            if (old or []) != (new or []):
                changes[name] = (old or [], new or [])
        elif new is not None and old != new:
            changes[name] = (old, new)
    return changes


def plan_record(
    session: Session, source: Source, record: NormalizedRecord, state: RunState
) -> PlannedAction:
    """Resolve one record and decide what would happen to it. Reads only — nothing is written.

    `state` carries the run's memory (see `matching.RunState`), and every guard in it exists to stop
    a *pair* of records doing something neither would do alone. Planning writes nothing, so without
    it a feed that lists a toilet twice would plan two creates that only collide once applied.
    """
    match = resolve_record(session, source, record, state)

    # ⚠️ Whether anything else already answers to this record's `natural_key`, asked **before** the
    # bookkeeping below adds it. Tier 2 sets `MatchTier.NATURAL_KEY` only when a ledger row of this
    # source carries this key or one of its neighbours (`_claim` keeps the tier when it downgrades a
    # claim collision), and `seen_hashes` is the same question about this run's own records. A
    # conflict answering "yes" may not be created as a new place — see `runner._decision_target`.
    # ⚠️ A tier-1 match reads `False`: no adapter sets `external_id_is_stable`, and one that does
    # owes this question its own answer rather than inheriting a silence.
    key_taken = match.tier is MatchTier.NATURAL_KEY or record.natural_key in state.seen_hashes

    if match.band is MatchBand.AMBIGUOUS:
        return _conflict(record, match, state, note=match.note, key_taken=key_taken)

    planned = state.seen_hashes.get(record.natural_key)
    if planned is not None:
        # ⚠️ The guard covers **every** kind, not just creates. Berlin's feed really does list a
        # place twice (two Olympiastadion rows share a `standort`), and if the second copy were
        # allowed to update what the first just wrote, the point would flip between the twins'
        # values on alternate runs forever — a change to `updated_at` and a queue entry each time.
        #
        # ⚠️ But a shared key is not proof of a shared place, and the two cases are answered
        # differently. An **equal** `content_hash` is the same record again — there is nothing to
        # create, because the first copy is already planned. A **differing** one is a second
        # facility, which a reviewer may create as its own place; `content_hash` excludes
        # `external_id`, so the feed's renumbering cannot make one look like the other. Membership
        # is tested against every hash planned under the key, so a third copy of the first is
        # still caught.
        duplicate = record.content_hash in planned
        planned.add(record.content_hash)
        return _conflict(
            record,
            match,
            state,
            note=(
                "the feed lists this place twice; only the first copy is planned"
                if duplicate
                else "another record of this feed shares this key but differs — a second place at "
                "one address, or the same one listed twice with edits"
            ),
            feed_duplicate=duplicate,
            key_taken=True,
        )
    state.seen_hashes[record.natural_key] = {record.content_hash}

    if match.ledger is None:
        return PlannedAction(ActionKind.CREATE, record, match)

    state.claimed.add(match.ledger.id)

    if not match.point_is_active:
        # ⚠️ The row is what makes a moderator's removal stick: the place is recognized, and
        # nothing is created or edited. Re-creating it here is the single worst thing this
        # subsystem could do, because the removal was a human decision about a real place.
        return PlannedAction(
            ActionKind.SKIP,
            record,
            match,
            note="a moderator removed this point; not re-created",
        )

    if match.ledger.content_hash == record.content_hash:
        return PlannedAction(ActionKind.SKIP, record, match)

    changes = diff_snapshot(match.ledger.snapshot, _snapshot_of(record))
    if not changes:
        # The hash moved but nothing mergeable did — a scalar the feed withdrew, which the write
        # path cannot clear. Re-store the snapshot so this is not re-diffed on every future run.
        return PlannedAction(
            ActionKind.SKIP,
            record,
            match,
            note="the source changed only fields an edit cannot apply",
            snapshot_stale=True,
        )
    for name in _corrected_here(session, match.ledger, changes):
        del changes[name]
    if not changes:
        return PlannedAction(
            ActionKind.SKIP,
            record,
            match,
            note="only the import's own wording changed, and the text was corrected here",
            snapshot_stale=True,
        )
    return PlannedAction(ActionKind.UPDATE, record, match, changes=changes)


def _corrected_here(
    session: Session, row: UtilityPointSource, changes: dict[str, tuple[Any, Any]]
) -> list[str]:
    """Fields where only our own wording moved, and the live place no longer says what we wrote.

    The source did not change them, so the correction stays, as it does for any untouched field.
    """
    reworded = [name for name, sides in changes.items() if only_wording_changed(name, *sides)]
    if not reworded:
        return []
    live = session.execute(
        select(*(getattr(UtilityPoint, name) for name in reworded)).where(
            UtilityPoint.id == row.utility_point_id
        )
    ).one()
    return [name for name, value in zip(reworded, live, strict=True) if value != changes[name][0]]


def _conflict(
    record: NormalizedRecord,
    match: Match,
    state: RunState,
    *,
    note: str | None,
    feed_duplicate: bool = False,
    key_taken: bool = False,
) -> PlannedAction:
    """A decision for a human — and the one piece of bookkeeping a conflict still owes the run.

    ⚠️ Every ledger row this record was weighed against is **accounted for**, though none of them
    is claimed: the record does describe one of those places, so `proposed_removals` must not go on
    to report them as absent from the feed. Claiming them would be worse — a
    later record matching one of them exactly at tier 2 would then be refused as a duplicate.
    """
    state.contested.update(
        candidate.ledger_id for candidate in match.candidates if candidate.ledger_id is not None
    )
    if match.ledger is not None:
        state.contested.add(match.ledger.id)
    return PlannedAction(
        ActionKind.CONFLICT,
        record,
        match,
        note=note,
        feed_duplicate=feed_duplicate,
        key_taken=key_taken,
    )


def apply_action(
    session: Session,
    action: PlannedAction,
    *,
    source: Source,
    cluster: Cluster,
    importer: User,
) -> int:
    """Merge one planned action and return the point id. **Commits** — one transaction per record.

    The commit is `submit_suggestion`'s, not ours: the importer is a MODERATOR, so the submission
    auto-approves and merges in the same call. The ledger row rides along in that transaction via
    `after_merge`, which is what makes a crashed run resumable — every committed point already has
    the row that will recognize it next time.
    """
    if action.kind is ActionKind.CREATE:
        payload = action.record.payload.model_copy(update={"cluster_id": cluster.id})
        body = SuggestRequest(
            suggestion_type=SuggestionType.CREATE_POINT,
            suggested_data=payload,
            reason=_reason(source),
        )
    elif action.kind is ActionKind.UPDATE:
        body = SuggestRequest(
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=action.point_id,
            suggested_data=SuggestedData(
                **{name: new for name, (_, new) in action.changes.items()}
            ),
            reason=_reason(source, fields=action.changes),
        )
    else:  # pragma: no cover - the CLI only ever applies the two above
        raise ValueError(f"{action.kind.value} actions are not applied")

    def record_ledger(inner: Session, result: MergeResult) -> None:
        # The row is never looked up: an UPDATE resolved to one moments ago and a CREATE cannot
        # have one, since the point it writes did not exist until this transaction.
        upsert_ledger(
            inner, source, action.record, point_id=result.point.id, row=action.match.ledger
        )
        _mark_owner_verified(source, result.point)

    outcome = submit_suggestion(session, body=body, user=importer, after_merge=record_ledger)
    if not outcome.merged or outcome.point_id is None:  # pragma: no cover - importer is staff
        raise RuntimeError("the importer account is not privileged; its writes were only queued")
    return outcome.point_id


def apply_removal(session: Session, *, source: Source, point_id: int, importer: User) -> int:
    """An **approved** proposed removal: a `DELETE_POINT` through the ordinary write path.

    The only way anything in this subsystem removes a point, and it takes an admin's individual
    decision to get here (rule 5). A `PlannedAction` is deliberately not the input — a removal comes
    from a *ledger row* the feed stopped mentioning, so there is no `NormalizedRecord` behind it.

    ⚠️ **The ledger row stays.** It is what makes the removal stick: the next run recognizes the
    place, sees an inactive point and plans a skip ("a moderator removed this point"). Deleting the
    row would have the very next import re-create what an admin just removed.

    A target that has vanished or was already removed makes `submit_suggestion` refuse — the merge
    loads a DELETE's target filtered to `is_active` — and that is intended: the failure costs this
    item alone.
    """
    body = SuggestRequest(
        suggestion_type=SuggestionType.DELETE_POINT,
        target_point_id=point_id,
        reason=f"No longer published by {source.display_name}; removal approved in the console.",
    )
    outcome = submit_suggestion(session, body=body, user=importer)
    if not outcome.merged or outcome.point_id is None:  # pragma: no cover - importer is staff
        raise RuntimeError("the importer account is not privileged; its writes were only queued")
    return outcome.point_id


def adopt_point(
    session: Session, source: Source, record: NormalizedRecord, *, point_id: int
) -> UtilityPointSource:
    """ "This record **is** point N" — the answer that actually resolves an identity conflict.

    Writes the ledger row for `(point, source)` and **nothing else**. That is the whole design:
    the point keeps every field it has, because the record is being identified, not merged — and
    the snapshot stored here is what the *next* run's three-way merge diffs against, so the feed
    takes over from this moment forward without ever overwriting what is already on the map.

    The one field it *does* touch is `is_owner_verified`, and only ever to set it: a feed whose
    publisher operates the places in it says the same thing a proof-of-ownership document does, and
    which half of a resolved conflict a point arrived through should not decide whether the map
    trusts it. Setting a boolean is additive — nothing a contributor wrote is overwritten.

    ⚠️ **Refused when that point already belongs to another record of this source.**
    `uq_point_sources_point_source` allows one row per (point, source), so adopting a point whose
    row carries a different `natural_key` would rewrite that row — silently re-identifying the
    place and stranding whichever record used to own it. That is a decision to undo, not to make.

    Commits, like every other per-item write here (rule 1's consequence): one item, one transaction.
    """
    refusal = adoption_refusal(session, source, point_id=point_id, natural_key=record.natural_key)
    if refusal is not None:
        raise IngestError(refusal)
    row = _ledger_row_of(session, source, point_id)
    row = upsert_ledger(session, source, record, point_id=point_id, row=row)
    point = session.get(UtilityPoint, point_id)
    if point is not None:
        _mark_owner_verified(source, point)
    session.commit()
    return row


def _mark_owner_verified(source: Source, point: UtilityPoint) -> None:
    """Set `is_owner_verified` when this feed's publisher operates the places it lists.

    ⚠️ **Set only, never cleared.** The flag has a second author — a contributor's approved
    `proof_of_ownership_s3_key` — so clearing it for a source that does not mark its points would
    quietly revoke somebody's proof. It is also the one ingest write that is *not* derived from the
    three-way merge: it is a property of the source, not of the record, so it has no snapshot to
    diff and does not belong in `MERGEABLE_FIELDS`.
    """
    if source.marks_owner_verified and not point.is_owner_verified:
        point.is_owner_verified = True


def adoption_refusal(
    session: Session, source: Source, *, point_id: int, natural_key: str
) -> str | None:
    """Why this record may not be adopted onto this point — or `None` if it may.

    One definition with two callers, deliberately: the console asks it **when the decision is
    taken**, so an admin is told immediately rather than discovering it as a failed item an apply
    later, and `adopt_point` asks it again at apply time, because the decision and the write are
    different requests and the map moves in between.

    ⚠️ The first refusal is the load-bearing one. `uq_point_sources_point_source` allows one ledger
    row per (point, source), so adopting a point whose row carries a **different** `natural_key`
    would rewrite that row — silently re-identifying the place and stranding whichever record used
    to own it. Berlin's Olympiastadion twins reach this every run: the second listing resolves to
    the point the first already owns, and "same place" there is a decision to undo, not to make.

    ⚠️ **A point another feed imported is refused too.** Adoption copies nothing, so this record's
    tags, hours and flags would never reach the map, the card would credit only the other feed, and
    a removal approved for one feed would hide the place of both. Linking is for a place a person
    added. Two feeds need a merge field by field, which does not exist yet.
    """
    row = _ledger_row_of(session, source, point_id)
    if row is not None and row.natural_key != natural_key:
        return (
            f"Point {point_id} is already imported from {source.key} as {row.natural_key!r}. "
            "Dismiss this item instead, or resolve that record first."
        )
    if row is None:
        other = session.scalar(
            select(UtilityPointSource.source)
            .where(UtilityPointSource.utility_point_id == point_id)
            .order_by(UtilityPointSource.id)
            .limit(1)
        )
        if other is not None:
            return (
                f"Point {point_id} was imported from another dataset ({other}). Places from two "
                "datasets cannot be merged yet, and linking them would lose this record's details. "
                "Create it as a different place instead."
            )
    point = session.get(UtilityPoint, point_id)
    if point is None or not point.is_active:
        return f"Point {point_id} no longer exists or has been removed."
    return None


def _ledger_row_of(session: Session, source: Source, point_id: int) -> UtilityPointSource | None:
    """This source's ledger row for a point, if it has one — the pair is unique."""
    return session.scalar(
        select(UtilityPointSource).where(
            UtilityPointSource.source == source.key,
            UtilityPointSource.utility_point_id == point_id,
        )
    )


def mark_seen(
    session: Session,
    row: UtilityPointSource,
    record: NormalizedRecord,
    *,
    rewrite_snapshot: bool = False,
) -> None:
    """Bookkeeping for a record that produced no suggestion: still here, and possibly re-keyed.

    ⚠️ The re-key rewrites `external_id`: a feed that renumbers
    its ids matches on the natural key and its new ids are recorded on the spot, so the identifier
    tier is usable again for any source that later declares it stable.

    `rewrite_snapshot` covers the skip that had nothing to merge — a scalar the source withdrew,
    which no edit can clear — so the next run does not re-diff it forever.
    """
    row.last_seen_at = func.now()
    row.external_id = record.external_id
    row.natural_key = record.natural_key
    if rewrite_snapshot:
        row.content_hash = record.content_hash
        row.snapshot = _snapshot_of(record)


def upsert_ledger(
    session: Session,
    source: Source,
    record: NormalizedRecord,
    *,
    point_id: int,
    row: UtilityPointSource | None,
) -> UtilityPointSource:
    """Write what the source last said about this point — in the caller's transaction.

    ⚠️ `external_id` and `natural_key` are **rewritten** on every pass, which is the point of the
    two-identifier design: a feed that renumbers its ids re-matches on the key and gets its new id
    recorded, and a place whose name or coordinate drifted gets re-keyed to where it is now.

    `row` is the existing ledger row or `None` to insert one, and is **required** rather than
    looked up here: every caller has just resolved the record and knows the answer, so a query
    would be one wasted round-trip per applied record on every import. A future caller that does
    not know must select on `(utility_point_id, source)` — the pair `uq_point_sources_point_source`
    makes unique — rather than passing `None` and silently inserting a second row.
    """
    if row is None:
        row = UtilityPointSource(utility_point_id=point_id, source=source.key)
        session.add(row)
    row.external_id = record.external_id
    row.natural_key = record.natural_key
    row.content_hash = record.content_hash
    row.snapshot = _snapshot_of(record)
    # Server-side `now()`, like every other timestamp here: the run's clock is a different machine's
    # in deployment, and `last_seen_at` is compared against rows written by other runs.
    row.last_seen_at = func.now()
    return row


def proposed_removals(
    session: Session, source: Source, *, spoken_for: set[int]
) -> list[ProposedRemoval]:
    """Live imported points this run's feed did not mention.

    ⚠️ Proposed, never performed (rule 5) — an absent record is as likely to be a feed glitch as a
    demolished toilet, which is why `wfs.normalize` refuses a partial feed outright: a silent
    server-side cap would otherwise arrive here as a few hundred "removals".

    `spoken_for` is every ledger row the run accounted for — `RunState.claimed` **and**
    `RunState.contested`, since a row some record could not be told apart from is not a row the
    feed stopped publishing. Points that are already inactive are left out too: they were removed
    once, and re-proposing them every run would bury the removals that are actually new.
    """
    conditions = [UtilityPointSource.source == source.key, UtilityPoint.is_active.is_(True)]
    if spoken_for:
        conditions.append(UtilityPointSource.id.notin_(spoken_for))
    rows = session.execute(
        select(UtilityPointSource, UtilityPoint.name)
        .join(UtilityPoint, UtilityPoint.id == UtilityPointSource.utility_point_id)
        .where(*conditions)
        .order_by(UtilityPointSource.id)
    ).all()
    return [
        ProposedRemoval(
            ledger_id=row.id,
            point_id=row.utility_point_id,
            name=name,
            natural_key=row.natural_key,
            last_seen_at=row.last_seen_at,
        )
        for row, name in rows
    ]


def log_conflicts(source: Source, actions: Sequence[PlannedAction]) -> None:
    """One warning for the run, not one per record — a conflict is normal, a hundred is a signal."""
    conflicts = [action for action in actions if action.kind is ActionKind.CONFLICT]
    if not conflicts:
        return
    log_event(
        logger,
        logging.WARNING,
        "ingest_conflicts",
        EventCategory.OPS,
        "%d records from %s need a human decision",
        len(conflicts),
        source.key,
        source=source.key,
        conflicts=len(conflicts),
    )


def _snapshot_of(record: NormalizedRecord) -> dict[str, Any]:
    """The ledger's `snapshot`: the normalized payload, which is what the merge diffs.

    ⚠️ Must stay exactly what `content_hash` was computed over in the adapter, or an unchanged feed
    would hash equal while diffing non-empty (or the reverse, which is worse).
    """
    return record.payload.model_dump(mode="json", exclude_none=True)


def _reason(source: Source, fields: dict[str, tuple[Any, Any]] | None = None) -> str:
    """The submitter's note on the suggestion — the row's only explanation of where it came from.

    Worth the characters: these merge instantly and land in the moderation history beside human
    submissions, where "why did this point change overnight" has to be answerable without the CLI.
    """
    if fields is None:
        return f"Imported from {source.display_name}."
    return f"Updated from {source.display_name}: {', '.join(sorted(fields))}."
