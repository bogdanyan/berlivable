"""The ingest CLI: plan a run into a file, then apply that file.

```bash
make ingest-plan                                                    # the live feed
make ingest-plan FIXTURE=tests/fixtures/berlin_toilets_wfs.json     # offline, from the capture
make ingest-plan OUT=/tmp/plan.json                                 # pick where the plan lands
make ingest-apply PLAN=/tmp/plan.json                               # apply exactly that plan
```

⚠️ **stdout is a summary; the plan is the file.** A run's decisions are hundreds of records long
and nobody reviews that in a terminal — so planning prints counts and a path, and writes the whole
per-record change list to JSON (`app.ingest.plan`). Reviewing means opening the file.

⚠️ **The preview is the review**: `--apply --plan FILE` applies the items in that
file rather than re-planning, so what commits is what was read. Each item is still re-checked
against the database first — a plan built against a map that has since moved is *refused per item*,
not applied blind. `--apply` **without** `--plan` plans and applies in one pass, which is the shape
the background runner takes and is not the operator path: nobody sees the plan.

⚠️ **A mode is named, never assumed**: an invocation with neither `--dry-run` nor `--apply` is a
usage error. Planning is the harmless half, but silently defaulting to it turns a scripted apply
that lost its flag into a successful no-op, which reads exactly like a feed with nothing new.

An apply is **N transactions, not one** — `submit_suggestion` commits per call (rule 1). That is
deliberate: a record that fails costs itself and not the 400 before it, and re-running finishes the
job, because everything already merged now hashes equal.
"""

import argparse
import json
import logging
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import APIError
from app.core.logging import EventCategory, configure_logging, log_event
from app.db.models import (
    Cluster,
    ImportItemStatus,
    ImportRunStatus,
    SuggestionType,
    User,
    UserRole,
    UtilityPointSource,
)
from app.db.seed import CLUSTER_NAME
from app.db.session import session_scope
from app.ingest.accounts import importer_account
from app.ingest.hours import HOURS_LABEL
from app.ingest.matching import MatchBand, RunState
from app.ingest.merge import (
    ActionKind,
    PlannedAction,
    adopt_point,
    apply_action,
    apply_removal,
    log_conflicts,
    mark_seen,
    plan_record,
    proposed_removals,
)
from app.ingest.models import IngestError, NormalizedRecord
from app.ingest.plan import (
    APPLIED_ACTIONS,
    PLAN_VERSION,
    PlanDocument,
    PlanItem,
    build_document,
)
from app.ingest.sources import SOURCES, Source, get_source
from app.schemas.suggestions import SuggestRequest

logger = logging.getLogger(__name__)

#: Where a plan lands when `--out` says nothing. Gitignored.
PLAN_DIR = Path("build/ingest")

#: Items an apply never touches in any way — they are decisions for a human (rules 4 and 5), and
#: The console is where they are taken.
_DECISIONS = frozenset({ActionKind.CONFLICT, ActionKind.REMOVE})

#: What costs an item and nothing more. ⚠️ `SQLAlchemyError` belongs here with the rest: two
#: overlapping applies race on the ledger's uniqueness, and an `IntegrityError` escaping the loop
#: would abort the run *and* skip the rollback, leaving every later record to fail against a
#: poisoned session.
_ITEM_FAILURES = (APIError, ValidationError, IngestError, SQLAlchemyError)

#: What an apply tells a caller that is keeping per-item records (the `app.ingest.runner`): the
#: item's **position in the document** — a natural key is not unique, a feed may list a place
#: twice — the item, what became of it, and why, for the two outcomes that need explaining.
ItemReport = Callable[[int, PlanItem, ImportItemStatus, str | None], None]


def load_raw(source: Source, fixture: Path | None) -> Any:
    """The feed, from the network or from a committed capture."""
    if fixture is None:
        return source.fetch()
    try:
        return json.loads(fixture.read_text(encoding="utf-8"))
    except OSError as exc:
        raise IngestError(f"cannot read fixture {fixture}: {exc}") from exc
    except ValueError as exc:
        raise IngestError(f"fixture {fixture} is not JSON: {exc}") from exc


def feed_summary(records: list[NormalizedRecord], cluster: Cluster) -> dict[str, Any]:
    """The shape of the feed itself, before identity enters into it — the dry-run summary.

    Every record goes through `SuggestRequest` here rather than at submit time, because a payload
    that cannot become a suggestion is an adapter bug, and an adapter bug should surface on the
    whole feed at once instead of on record 407 of a run that has already merged 406. It is also
    what turns the CRS trap into a number on this summary rather than a 400 nobody can act on.
    """
    refusals: list[str] = []
    outside: list[str] = []
    shapes: Counter[str] = Counter()
    tags: Counter[str] = Counter()

    for record in records:
        payload = record.payload.model_copy(update={"cluster_id": cluster.id})
        try:
            SuggestRequest(suggestion_type=SuggestionType.CREATE_POINT, suggested_data=payload)
        except ValidationError as exc:
            refusals.append(f"{record.natural_key}: {exc.errors()[0]['msg']}")
            continue

        lon, lat = payload.coordinates or (0.0, 0.0)
        if not cluster.contains(lon=lon, lat=lat):
            outside.append(f"{record.natural_key}: [{lon}, {lat}]")

        hours = payload.operating_hours or []
        if not hours:
            shapes["no hours"] += 1
        elif all(rule.is_24h for rule in hours):
            shapes["always open"] += 1
        else:
            shapes["scheduled"] += 1
        if payload.description and HOURS_LABEL in payload.description:
            shapes["hours as text"] += 1
        for tag in payload.tags or []:
            tags[tag.name] += 1

    return {
        "records": len(records),
        "usable": len(records) - len(refusals),
        "refused": refusals,
        "outside_cluster": outside,
        "hours": dict(shapes),
        "tags": dict(tags),
        "with_external_id": sum(1 for record in records if record.external_id is not None),
        "distinct_natural_keys": len({record.natural_key for record in records}),
    }


def plan_run(
    session: Session,
    source: Source,
    records: list[NormalizedRecord],
    cluster: Cluster,
    *,
    fixture: Path | None = None,
    on_record: Callable[[int], None] | None = None,
) -> tuple[PlanDocument, list[PlannedAction]]:
    """Resolve every record and assemble the plan document. Reads only — nothing is written.

    One `RunState` is threaded through the whole feed on purpose: its guards are all about pairs of
    records (see `app.ingest.matching`), so they can only be right at the scale of a run.

    `on_record` is handed the number of records resolved so far, which is how the runner beats
    its heartbeat while planning: resolving a 510-record feed is the longest stretch of a run that
    *can* report progress, and a run that reports none looks dead to `fail_stale_run`.
    """
    state = RunState(feed_keys=frozenset(record.natural_key for record in records))
    actions = []
    for record in records:
        actions.append(plan_record(session, source, record, state))
        if on_record is not None:
            on_record(len(actions))
    document = build_document(
        source,
        cluster_id=cluster.id,
        actions=actions,
        removals=proposed_removals(session, source, spoken_for=state.claimed | state.contested),
        feed=feed_summary(records, cluster),
        fixture=None if fixture is None else str(fixture),
    )
    log_conflicts(source, actions)
    log_event(
        logger,
        logging.INFO,
        "ingest_planned",
        EventCategory.OPS,
        "planned %d records from %s: %s",
        len(records),
        source.key,
        document.counts,
        source=source.key,
        records=len(records),
        # Both are *counts*, not the lists the plan file carries: a feed that suddenly refuses 80
        # records or places them outside the cluster is the shape of an upstream change, and that
        # has to be visible to a log query rather than only to whoever opens the JSON.
        refused=len(document.feed["refused"]),
        outside_cluster=len(document.feed["outside_cluster"]),
        **document.counts,
    )
    return document, actions


def apply_document(
    session: Session,
    source: Source,
    document: PlanDocument,
    cluster: Cluster,
    *,
    on_item: ItemReport | None = None,
    only: frozenset[int] | None = None,
    approved: Mapping[int, int | None] | None = None,
) -> dict[str, int]:
    """Apply a plan's create/update items, one transaction each, and report what happened.

    ⚠️ **Every item is re-checked before it is written.** The plan may have been read yesterday, and
    a point it names may have been edited, removed or imported since; re-resolving the record and
    comparing the decision is what keeps a stale plan from overwriting a newer truth. A disagreement
    is counted as `stale` and skipped — never applied, never fatal.

    `on_item` is how the runner persists per-item status without a second copy of that re-check: the
    CLI passes nothing and gets the counts it always got, while the runner passes a reporter that
    stamps each item's row as the loop reaches it. An item needing a human decision nobody has
    taken is never reported, because nothing happened to it.

    `only` is the **window**: the item positions this call may touch, so the console applies 510
    records over several short requests instead of one that runs for minutes. ⚠️ It narrows the
    *loop* and nothing else — `_plan_state`, `planned_claims` and the `seen_hashes` walk below are
    all built from the **whole** document, because every guard in `matching.RunState` is about pairs
    of records across a feed. A window that also narrowed the state would have the re-check decide
    differently from the plan and count perfectly good items `stale`.

    `approved` carries the decisions: the positions of conflicts and proposed removals an admin
    approved, each mapped to the point they chose (a conflict adopting an existing place) or `None`
    (a removal, or a conflict to create as a new place). A *rejected* item is not here — a
    rejection is a no-op the console stamps itself.
    """
    approved = approved or {}
    importer = importer_account(session)
    if importer.role not in (UserRole.MODERATOR, UserRole.ADMIN):
        # Checked once, not per record: a service account that cannot auto-merge would fail all 510
        # writes identically, and that is a run-wide misconfiguration, not 510 bad records.
        raise IngestError(
            f"the importer account ({importer.email}) is {importer.role.value}, "
            "not MODERATOR — its writes would only be queued"
        )
    session.commit()  # the account exists in its own right; a failing record must not undo it
    _release_reassigned_ids(session, source, document)

    outcome = Counter({"applied": 0, "stale": 0, "failed": 0})
    state = _plan_state(document)
    # ⚠️ The ledger rows the plan handed out, rebuilt rather than accumulated: apply order is the
    # file's reading order and only some items are re-checked, so `RunState.claimed` would
    # otherwise be sparser here than it was at plan time and a guard could read differently.
    planned_claims = {
        item.ledger_id
        for item in document.items
        if item.ledger_id is not None and item.action is not ActionKind.REMOVE
    }
    ledger_rows = _ledger_by_id(session, source)
    # ⚠️ Rebuilt like `planned_claims`, but **positionally**: `seen_hashes` is the only guard whose
    # answer depends on where in the feed a record sits, so it is replayed as the loop advances
    # rather than assembled up front. Handing every item the whole document's keys would make the
    # *first* copy of a shared key read as a duplicate of its own sibling.
    seen_hashes: dict[str, set[str]] = {}

    def report(
        index: int, item: PlanItem, status: ImportItemStatus, detail: str | None = None
    ) -> None:
        if on_item is not None:
            on_item(index, item, status, detail)

    for index, item in enumerate(document.items):
        # The keys the plan had already seen when it reached this item — taken before the walk
        # advances past it, and advanced for **every** item, windowed or not.
        planned_hashes = {key: set(hashes) for key, hashes in seen_hashes.items()}
        _record_planned(seen_hashes, item)
        if only is not None and index not in only:
            continue
        state.seen_hashes = planned_hashes
        if item.action in _DECISIONS:
            if index not in approved:
                # ⚠️ Untouchable without a decision, and the *ledger* half is the subtle part: a
                # conflict item carries its payload so a reviewer can see what the record wanted,
                # and writing that payload into the row of the point it was confused with would
                # silently re-identify that point — leaving the map showing one place and the
                # ledger describing another.
                continue
            _apply_decided(
                session,
                index,
                item,
                point_id=approved[index],
                source=source,
                cluster=cluster,
                importer=importer,
                state=state,
                planned_claims=planned_claims,
                outcome=outcome,
                report=report,
            )
            continue
        record = _record_from_item(item) if item.content_hash else None
        if record is None:
            # A plain skip: the record is unchanged. `_mark_plain_skips_seen` still re-keys its
            # ledger row below.
            report(index, item, ImportItemStatus.SKIPPED)
            continue

        # ⚠️ Minus this item's own row: the plan already recorded the claim this re-check is
        # about, and leaving it in would have `matching._claim` refuse the item as a duplicate of
        # itself. Every *other* item's claim stays, exactly as the plan saw it.
        state.claimed = planned_claims - {item.ledger_id}
        fresh = plan_record(session, source, record, state)
        if item.action not in APPLIED_ACTIONS:
            # A skip carrying a payload: nothing to merge, but its row is still re-keyed and marked
            # as seen. (A plain skip has no payload at all and left the loop above.)
            if fresh.kind is not ActionKind.SKIP:
                _note_stale(index, item, fresh, source=source, outcome=outcome, report=report)
            else:
                if fresh.match.ledger is not None:
                    mark_seen(session, fresh.match.ledger, record, rewrite_snapshot=True)
                report(index, item, ImportItemStatus.SKIPPED)
            continue

        if not _agrees(item, fresh):
            _note_stale(index, item, fresh, source=source, outcome=outcome, report=report)
            continue

        try:
            apply_action(session, fresh, source=source, cluster=cluster, importer=importer)
            outcome["applied"] += 1
            report(index, item, ImportItemStatus.APPLIED)
        except _ITEM_FAILURES as exc:
            _note_failure(session, index, item, exc, source=source, outcome=outcome, report=report)

    _mark_plain_skips_seen(session, document, ledger_rows, only=only)
    session.commit()
    log_event(
        logger,
        logging.INFO,
        "ingest_applied",
        EventCategory.OPS,
        "applied %d records from %s (%d stale, %d failed)",
        outcome["applied"],
        source.key,
        outcome["stale"],
        outcome["failed"],
        source=source.key,
        **outcome,
    )
    return dict(outcome)


def _apply_decided(
    session: Session,
    index: int,
    item: PlanItem,
    *,
    point_id: int | None,
    source: Source,
    cluster: Cluster,
    importer: User,
    state: RunState,
    planned_claims: set[int],
    outcome: Counter[str],
    report: ItemReport,
) -> None:
    """Carry out the one thing an admin decided about an item the planner refused to decide.

    Three shapes, all of them re-checked like every other item — the decision was taken against a
    plan, and the database may have moved since:

    - a **proposed removal** → a `DELETE_POINT` (`merge.apply_removal`), which refuses a target
      that has vanished or was already removed, failing this item alone;
    - a **conflict adopted onto a point** → the ledger row and nothing else (`merge.adopt_point`);
    - a **conflict to create as a new place** → the ordinary create path, from a `CREATE` action
      synthesized off the re-resolved match.

    ⚠️ For a conflict the re-check asks whether it is **still a conflict**. If the database now
    resolves the record cleanly, the ambiguity the admin ruled on is gone — their answer was to a
    question that no longer exists, so it is `stale` rather than applied blind.
    """
    try:
        if item.action is ActionKind.REMOVE:
            if item.point_id is None:  # pragma: no cover - a removal always names its point
                raise IngestError(f"removal item {item.natural_key} names no point")
            apply_removal(session, source=source, point_id=item.point_id, importer=importer)
            outcome["applied"] += 1
            report(index, item, ImportItemStatus.APPLIED)
            return

        record = _record_from_item(item)
        state.claimed = planned_claims - {item.ledger_id}
        fresh = plan_record(session, source, record, state)
        if fresh.kind is not ActionKind.CONFLICT:
            _note_stale(index, item, fresh, source=source, outcome=outcome, report=report)
            return

        if point_id is None:
            if fresh.key_taken:
                # ⚠️ Asked again here, off the **re-checked** action rather than the stored item —
                # the decision and the write are different requests, and another run may have
                # created the place that takes this key in between. The same shape as
                # `merge.adoption_refusal`, which is likewise asked at decision time and again at
                # apply time. Creating anyway is not a bad row but an unidentifiable one: see
                # `runner._decision_target`.
                raise IngestError(
                    f"another place is already imported as {item.natural_key!r}; creating this one "
                    "would leave two the feed can never tell apart"
                )
            # ⚠️ `ledger=None`, not `fresh.match` as it stands. A conflict's match can still carry
            # a ledger row — the duplicate-natural-key branch keeps its HIGH-band match — and
            # `apply_action` hands that row straight to `upsert_ledger`, which writes to the row it
            # is given and never looks one up. Passing it would re-key *another* point's row to
            # this record and leave the point we just created with none, so the next run would
            # create it again.
            apply_action(
                session,
                PlannedAction(ActionKind.CREATE, record, replace(fresh.match, ledger=None)),
                source=source,
                cluster=cluster,
                importer=importer,
            )
        else:
            adopt_point(session, source, record, point_id=point_id)
        outcome["applied"] += 1
        report(index, item, ImportItemStatus.APPLIED)
    except _ITEM_FAILURES as exc:
        _note_failure(session, index, item, exc, source=source, outcome=outcome, report=report)


def _note_failure(
    session: Session,
    index: int,
    item: PlanItem,
    exc: Exception,
    *,
    source: Source,
    outcome: Counter[str],
    report: ItemReport,
) -> None:
    """One bad record costs itself. The run has already committed everything before it, and
    re-running picks up exactly where this left off."""
    session.rollback()
    outcome["failed"] += 1
    # ⚠️ After the rollback, never before: the stamp is a write like any other, and one made inside
    # the doomed transaction would be undone along with the record.
    report(index, item, ImportItemStatus.FAILED, str(exc))
    log_event(
        logger,
        logging.ERROR,
        "ingest_item_failed",
        EventCategory.OPS,
        "record %s could not be applied: %s",
        item.natural_key,
        exc,
        source=source.key,
        natural_key=item.natural_key,
    )


def _plan_state(document: PlanDocument) -> RunState:
    """The run state the plan was built with, rebuilt from the file.

    ⚠️ `REMOVE` items are excluded, and that is the whole subtlety: their natural keys are the ones
    the current feed **stopped** publishing (`merge.proposed_removals`), so feeding them back in
    would have `matching._owned_by_another_record` hide a candidate from a record that was scored
    against it at plan time — and the operator's reviewed create or update would be dropped as
    `stale` for no reason the database can account for.
    """
    return RunState(
        feed_keys=frozenset(
            item.natural_key for item in document.items if item.action is not ActionKind.REMOVE
        )
    )


def _record_planned(seen: dict[str, set[str]], item: PlanItem) -> None:
    """Advance the `RunState.seen_hashes` walk past one item, exactly as planning advanced it.

    ⚠️ This is `merge.plan_record`'s own bookkeeping replayed from the file, and it has to match it
    rule for rule or the re-check answers a different question from the plan:

    - a `REMOVE` item contributes nothing, for `_plan_state`'s reason — its key is one the feed
      **stopped** publishing, so it was never seen by this run at all;
    - an **AMBIGUOUS** item contributes nothing either, because `plan_record` returns its conflict
      *before* reaching the bookkeeping. A key a record could not be identified under is not a key
      that record took;
    - everything else records its `content_hash` under its `natural_key`. A plain skip carries no
      hash (494 unchanged records must not bury the five that matter), so it registers the key with
      an empty set: the key is what the guard turns on, and `feed_duplicate` — the only thing the
      hashes themselves decide — is settled at decision time off the stored item, never here.
    """
    if item.action is ActionKind.REMOVE or item.band is MatchBand.AMBIGUOUS:
        return
    hashes = seen.setdefault(item.natural_key, set())
    if item.content_hash is not None:
        hashes.add(item.content_hash)


def _note_stale(
    index: int,
    item: PlanItem,
    fresh: PlannedAction,
    *,
    source: Source,
    outcome: Counter[str],
    report: ItemReport,
) -> None:
    """The database no longer says what the plan said. Counted and named, never applied."""
    outcome["stale"] += 1
    report(
        index,
        item,
        ImportItemStatus.STALE,
        f"planned {item.action.value}, the database now says {fresh.kind.value}",
    )
    log_event(
        logger,
        logging.WARNING,
        "ingest_item_stale",
        EventCategory.OPS,
        "plan item %s is stale: planned %s, now %s",
        item.natural_key,
        item.action.value,
        fresh.kind.value,
        source=source.key,
        natural_key=item.natural_key,
        planned=item.action.value,
        current=fresh.kind.value,
    )


def _mark_plain_skips_seen(
    session: Session,
    document: PlanDocument,
    rows: dict[int, UtilityPointSource],
    *,
    only: frozenset[int] | None = None,
) -> None:
    """Bookkeeping for the unchanged records: still here, and re-keyed to what the feed now calls
    them.

    ⚠️ The re-key is not cosmetic. An unchanged place whose `fid` was renumbered hashes **equal** —
    the identifier is not part of the payload — so it arrives here as a plain skip, and this is the
    only place its new id gets recorded. Skip it and the ledger's `external_id` column ages into
    fiction. `last_seen_at` rides along, which is what lets a later run's reviewer tell "the feed
    stopped listing this place" from "nobody has run an import since".
    """
    for index, item in enumerate(document.items):
        if only is not None and index not in only:
            # A chunked apply re-keys the skips in *its* window; the next chunk takes the rest.
            continue
        if item.action is not ActionKind.SKIP or item.content_hash is not None:
            continue
        row = rows.get(item.ledger_id or -1)
        if row is not None:
            row.last_seen_at = func.now()
            row.external_id = item.external_id
            row.natural_key = item.natural_key


def _release_reassigned_ids(session: Session, source: Source, document: PlanDocument) -> None:
    """Clear each `external_id` the feed now gives to another place, before anything is written.

    A renumbered feed hands place A the number place B still holds, and the unique index
    refuses that write until B is re-keyed. Cleared up front, the order of the records stops
    mattering. Only for ids nobody matches on; the apply writes the new ones. Commits, because one
    failing record rolls the session back.
    """
    if source.external_id_is_stable:
        return
    current = {item.external_id: item for item in document.items if item.external_id is not None}
    for row in _ledger_by_id(session, source).values():
        item = current.get(row.external_id or "")
        if item and item.ledger_id != row.id and item.natural_key != row.natural_key:
            row.external_id = None
    session.commit()


def _ledger_by_id(session: Session, source: Source) -> dict[int, UtilityPointSource]:
    rows = session.scalars(
        select(UtilityPointSource).where(UtilityPointSource.source == source.key)
    ).all()
    return {row.id: row for row in rows}


def _agrees(item: PlanItem, fresh: PlannedAction) -> bool:
    """Does the database still say what the plan said? Kind, target and fields must all match."""
    if item.action is not fresh.kind or item.point_id != fresh.point_id:
        return False
    if item.action is ActionKind.UPDATE:
        planned = {name: change.after for name, change in (item.changes or {}).items()}
        return planned == {name: after for name, (_, after) in fresh.changes.items()}
    return True


def _record_from_item(item: PlanItem) -> NormalizedRecord:
    """Rebuild the normalized record an item was planned from — the file is self-contained."""
    if item.payload is None or item.content_hash is None:  # pragma: no cover - guarded by callers
        raise IngestError(f"plan item {item.natural_key} carries no payload")
    return NormalizedRecord(
        external_id=item.external_id,
        natural_key=item.natural_key,
        content_hash=item.content_hash,
        payload=item.payload,
    )


def read_plan(path: Path, source: Source) -> PlanDocument:
    """Load a saved plan, refusing one that is not this source's or not this format."""
    try:
        document = PlanDocument.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise IngestError(f"cannot read plan {path}: {exc}") from exc
    except ValidationError as exc:
        raise IngestError(f"{path} is not a plan document: {exc.errors()[0]['msg']}") from exc
    if document.version != PLAN_VERSION:
        raise IngestError(f"plan {path} is version {document.version}, expected {PLAN_VERSION}")
    if document.source != source.key:
        raise IngestError(f"plan {path} is for source {document.source!r}, not {source.key!r}")
    return document


def write_plan(document: PlanDocument, out: Path | None) -> Path:
    """Persist the plan and return where it went."""
    if out is None:
        stamp = document.planned_at.strftime("%Y%m%dT%H%M%SZ")
        out = PLAN_DIR / f"{document.source}-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        document.model_dump_json(indent=2, exclude_none=True) + "\n",
        encoding="utf-8",
    )
    return out


def resolve_cluster(session: Session) -> Cluster:
    """The cluster a plan is placed in."""
    cluster = session.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    if cluster is None:
        raise IngestError(f"cluster {CLUSTER_NAME!r} not found — run `make seed` first")
    return cluster


def _report_plan(source: Source, document: PlanDocument, path: Path) -> None:
    """The summary, and only the summary. The per-record detail is in `path`."""
    feed = document.feed
    print(f"\n{source.display_name} ({source.key}) — plan, nothing written")
    print(f"  cluster            {document.cluster_id}")
    print(f"  records            {feed['records']} ({feed['usable']} usable)")
    print(f"  refused            {len(feed['refused'])}")
    print(f"  outside cluster    {len(feed['outside_cluster'])}")
    print(f"  hours              {feed['hours']}")
    print(f"  tags               {feed['tags']}")
    print("  plan               " + "  ".join(f"{k}={v}" for k, v in document.counts.items()))
    print(f"  written to         {path}")
    if document.counts.get(ActionKind.CONFLICT.value) or document.counts.get(
        ActionKind.REMOVE.value
    ):
        print("  ! conflicts and proposed removals need a human decision — see the file")


def main() -> int:
    parser = argparse.ArgumentParser(description="Plan or apply an import from an external source.")
    parser.add_argument("--source", required=True, choices=sorted(SOURCES), help="registry key")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the plan's creates and updates (with --plan, applies that saved plan)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="plan only — the reviewable mode, and write nothing"
    )
    parser.add_argument("--plan", type=Path, help="apply a plan written by an earlier dry run")
    parser.add_argument("--out", type=Path, help="where to write the plan (default build/ingest/)")
    parser.add_argument("--fixture", type=Path, help="read a captured response instead of fetching")
    args = parser.parse_args()

    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are opposites")
    if not args.apply and not args.dry_run:
        # ⚠️ Say which one. Planning is the harmless mode, but defaulting to it means an `--apply`
        # lost from a scripted invocation exits 0 having written nothing, and a job that quietly
        # stops importing looks exactly like a feed with nothing new in it.
        parser.error("say what to do: --dry-run to plan, --apply to write")
    if args.plan is not None and not args.apply:
        parser.error("--plan applies a saved plan; add --apply")

    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_sql=settings.log_sql,
        service=f"{settings.app_name} (ingest)",
        environment=settings.environment,
        release=settings.release,
    )

    try:
        source = get_source(args.source)
        with session_scope() as session:
            cluster = resolve_cluster(session)
            if args.plan is not None:
                document = read_plan(args.plan, source)
                path = args.plan
            else:
                records = source.normalize(load_raw(source, args.fixture))
                document, _ = plan_run(session, source, records, cluster, fixture=args.fixture)
                path = write_plan(document, args.out)
                _report_plan(source, document, path)

            if not args.apply:
                return 0

            # ⚠️ A hand-run apply takes the same single-flight lock and leaves the same history as
            # the console's. Without it an operator at a terminal and an admin at the console
            # can write one source at once, and the console's "last run" would fail to mention the
            # import that just happened. Planning stays file-only: a dry run claims nothing, so
            # exploring a feed never wedges it.
            from app.ingest import runner  # local: `runner` imports this module

            # Opened at PLANNED, which is what `store_document` fills in and the only state
            # `apply_run` accepts: a plan read from a file is a plan like any other, and the run
            # holds the source either way (both statuses are in the in-flight set).
            run = runner.open_run(session, source, status=ImportRunStatus.PLANNED)
            runner.store_document(session, run, document)
            print(f"\napplying {len(document.actionable())} records from {path} as run {run.id}")
            outcome = runner.apply_run(session, run, source, cluster, document=document)
            print("  " + "  ".join(f"{key}={value}" for key, value in outcome.items()))
    except (IngestError, ValidationError, APIError) as exc:
        # `ValidationError` too: `normalize()` builds validated payloads, so an adapter that lets
        # one escape must still end as a reported failure, not a traceback with no summary. And
        # `APIError`, which is how the single-flight lock refuses a second apply — a
        # 409 at the console, a line on stderr here.
        log_event(
            logger,
            logging.ERROR,
            "ingest_failed",
            EventCategory.OPS,
            "ingest source %s failed: %s",
            args.source,
            exc,
            source=args.source,
        )
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
