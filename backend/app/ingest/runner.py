"""Import runs: the persisted plan, its lifecycle, and the thread that drives it.

`run.py` keeps a plan in a **file**. Nothing about *what* a run decides differs here —
`plan_run` and `apply_document` are the same functions — only where the plan lives, so the console
can build it in one request, review it in another and apply it in a third, on a different container.

Four things this module exists to get right:

⚠️ **One run per source at a time, decided by Postgres.** `uq_import_runs_in_flight` is a partial
unique index over `RUNNING | PLANNED | APPLYING`, so two admins pressing Sync on two processes
produce one run and one 409 — `start_run` turns the loser's `IntegrityError` into
`errors.conflict`. A `PLANNED` run holds the lock because a plan awaiting approval is a claim on
the source; `cancel_run` is how that claim is given up, so walking away from a plan never wedges
anything.

⚠️ **The worker owns its session.** `session_scope()` inside the thread, never the request's — a
`Session` is not thread-safe, and the request that started the run has long since returned and
closed its own. Only `run_id` and the source key cross the boundary; every ORM object is loaded on
the far side.

⚠️ **A killed process must be recoverable.** A restart takes the worker thread with it,
leaving a row `RUNNING` that nothing will ever finish and a lock nobody holds. `heartbeat_at` is how
that is told apart from a slow run, and `fail_stale_run` is the lever (the console has a button for
it).

⚠️ **Per-item status is written as the apply proceeds**, not at the end: `submit_suggestion` commits
per call, so an apply that dies halfway has already recorded which records made it.
"""

import datetime
import logging
import threading
from collections.abc import Callable

from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import APIError, conflict, not_found, validation_error
from app.core.logging import EventCategory, configure_logging, log_event
from app.db.models import (
    IN_FLIGHT_RUN_STATUSES,
    Cluster,
    ImportItemDecision,
    ImportItemStatus,
    ImportRun,
    ImportRunItem,
    ImportRunStatus,
    User,
)
from app.db.session import session_scope
from app.ingest.merge import ActionKind, adoption_refusal
from app.ingest.plan import PLAN_VERSION, PlanDocument, PlanItem
from app.ingest.run import apply_document, plan_run, resolve_cluster
from app.ingest.sources import Source, get_source

logger = logging.getLogger(__name__)

#: Signature of the thread starter `start_run` calls. Tests replace it to run the body inline.
Spawn = Callable[[int, str], None]

#: A run nobody is working on any more. Nothing may move a run out of one of these — a terminal
#: status has already released the source, and a second run may be holding it by now.
TERMINAL_RUN_STATUSES = (
    ImportRunStatus.DONE,
    ImportRunStatus.FAILED,
    ImportRunStatus.CANCELLED,
)

#: Item actions an apply writes without asking anyone — the planner already decided them. Stored as
#: the strings `import_run_items.action` carries (`app.db` must not import `app.ingest`).
_WINDOW_ACTIONS = frozenset(
    kind.value for kind in (ActionKind.CREATE, ActionKind.UPDATE, ActionKind.SKIP)
)

#: The two an apply may not touch until a human has answered them (rules 4 and 5).
_DECIDABLE_ACTIONS = frozenset(kind.value for kind in (ActionKind.CONFLICT, ActionKind.REMOVE))


def _now():
    """The **statement's** clock, not the transaction's.

    ⚠️ `func.now()` is `transaction_timestamp()`, and a worker holds one transaction across the
    whole fetch-and-plan stretch — so a heartbeat written with it lands already minutes old, and
    `fail_stale_run` reads a live run as dead. Every timestamp this module writes is the moment it
    is written.
    """
    return func.statement_timestamp()


def _heartbeat_every() -> int:
    """How many records pass between heartbeats, never zero."""
    return max(get_settings().ingest_heartbeat_items, 1)


def beat(session: Session, run: ImportRun) -> None:
    """Say the worker is still alive — and commit it, since a heartbeat nobody can read is none.

    ⚠️ Always called *from* the work (a planned record, an applied item), never from a timer: the
    point is to prove the worker is making progress, and a timer thread would keep ticking happily
    beside a loop that had wedged.
    """
    run.heartbeat_at = _now()
    session.commit()


# --------------------------------------------------------------------------------------
# Starting a run
# --------------------------------------------------------------------------------------


def open_run(
    session: Session,
    source: Source,
    *,
    created_by: User | None = None,
    status: ImportRunStatus = ImportRunStatus.RUNNING,
) -> ImportRun:
    """Claim the source and return the new run row, committed.

    ⚠️ The insert goes through a SAVEPOINT so the single-flight collision costs *this statement*
    and not the caller's transaction: a 409 has to leave the request's session usable, and a failed
    INSERT otherwise poisons it until rollback.

    `status` exists for the CLI, which arrives holding a plan it read from a file and opens the run
    at `PLANNED` — the same status the background path lands on, and the only one `apply_run`
    accepts.
    """
    run = ImportRun(
        source=source.key,
        status=status,
        created_by=None if created_by is None else created_by.id,
    )
    try:
        with session.begin_nested():
            session.add(run)
            session.flush()
    except IntegrityError as exc:
        log_event(
            logger,
            logging.WARNING,
            "ingest_run_refused",
            EventCategory.OPS,
            "a run of %s is already in flight",
            source.key,
            source=source.key,
        )
        raise conflict(
            f"An import of {source.display_name} is already in flight. "
            "Wait for it to finish, or cancel it."
        ) from exc
    session.commit()
    log_event(
        logger,
        logging.INFO,
        "ingest_run_started",
        EventCategory.OPS,
        "import run %d of %s opened as %s",
        run.id,
        source.key,
        run.status.value,
        source=source.key,
        run_id=run.id,
        status=run.status.value,
        user_id=run.created_by,
    )
    return run


def start_run(
    session: Session,
    source: Source,
    *,
    created_by: User | None = None,
    spawn: Spawn | None = None,
) -> ImportRun:
    """Open a run and hand it to a background thread that fetches, plans and stops at `PLANNED`.

    Returns as soon as the row is committed — the caller (the Sync button) polls the row. Only
    the id and the source key are handed over; the thread loads everything else in its own session.
    """
    run = open_run(session, source, created_by=created_by)
    (spawn or _spawn)(run.id, source.key)
    return run


def _spawn(run_id: int, source_key: str) -> None:
    threading.Thread(
        target=plan_in_background,
        args=(run_id, source_key),
        name=f"ingest-{source_key}-{run_id}",
        daemon=True,
    ).start()


def plan_in_background(run_id: int, source_key: str) -> None:
    """The worker body: fetch the feed, plan it into the run, leave it `PLANNED`.

    Catches **everything**, because this is a thread's top frame: an exception escaping here is
    printed to stderr and forgotten, and the run stays `RUNNING` until someone notices the source is
    wedged. A failure has to become a `FAILED` row with a message on it instead.
    """
    try:
        with session_scope() as session:
            source = get_source(source_key)
            run = session.get(ImportRun, run_id)
            if run is None or run.status is not ImportRunStatus.RUNNING:
                # Cancelled or failed between the insert and the thread getting scheduled.
                return
            cluster = resolve_cluster(session)
            records = source.normalize(source.fetch())
            # ⚠️ The fetch is the one stretch of a run with no heartbeat in it: an adapter's
            # `fetch()` is a protocol method with nowhere to call back into. Everything after it
            # beats as it goes, so `INGEST_RUN_STALE_SECONDS` only has to cover the download.
            beat(session, run)
            plan_into_run(session, run, source, cluster, records)
    except Exception as exc:  # noqa: BLE001 - thread top frame; see the docstring
        _fail_detached(run_id, source_key, exc)


def _log_abandoned(run: ImportRun, source_key: str, phase: str) -> None:
    """A worker finished work into a run somebody else had already ended.

    One event for both phases — a discarded plan and an apply whose outcome the row will not carry
    — because they are one condition: this run stopped being ours while we were working, and
    something an operator can see has to say so. The row itself keeps whoever ended it.
    """
    log_event(
        logger,
        logging.WARNING,
        "ingest_run_abandoned",
        EventCategory.OPS,
        "import run %d of %s was %s by the time it finished %s",
        run.id,
        source_key,
        run.status.value,
        phase,
        source=source_key,
        run_id=run.id,
        status=run.status.value,
    )


def _fail_detached(run_id: int, source_key: str, exc: BaseException) -> None:
    """Record a failure from a **new** session: the one that raised may be unusable."""
    try:
        with session_scope() as session:
            run = session.get(ImportRun, run_id)
            # ⚠️ Not a run somebody already ended: a worker that raises *because* its run was
            # cancelled must not rewrite that cancellation as a failure — and the source may be
            # held by a second run by now, which a status flip here would collide with.
            if run is not None and run.status not in TERMINAL_RUN_STATUSES:
                fail_run(session, run, str(exc))
    except Exception:  # noqa: BLE001 - the database itself is the thing that just failed
        log_event(
            logger,
            logging.ERROR,
            "ingest_run_failed",
            EventCategory.OPS,
            "import run %d of %s failed, and so did recording that",
            run_id,
            source_key,
            exc_info=exc,
            source=source_key,
            run_id=run_id,
        )


# --------------------------------------------------------------------------------------
# Planning and applying
# --------------------------------------------------------------------------------------


def plan_into_run(
    session: Session,
    run: ImportRun,
    source: Source,
    cluster: Cluster,
    records: list,
) -> PlanDocument | None:
    """Resolve every record, store the plan as rows, and land the run on `PLANNED`.

    Returns `None` when the run was ended underneath the worker — see the lock below.
    """
    document, _ = plan_run(session, source, records, cluster, on_record=_progress(session, run))

    # ⚠️ Re-read under a row lock before writing anything, and only carry on from `RUNNING`.
    # Planning takes as long as the feed does, and an admin may have failed this run as stale in
    # the meantime — with a second run started beside it. An unconditional flip would resurrect a
    # terminal row into `PLANNED`, which either collides with that second run's hold on
    # `uq_import_runs_in_flight` or, worse, leaves two plans for one source.
    session.refresh(run, with_for_update=True)
    if run.status is not ImportRunStatus.RUNNING:
        session.rollback()
        _log_abandoned(run, source.key, "planning; the plan is discarded")
        return None

    store_document(session, run, document)
    run.status = ImportRunStatus.PLANNED
    run.planned_at = _now()
    run.heartbeat_at = _now()
    session.commit()
    log_event(
        logger,
        logging.INFO,
        "ingest_run_planned",
        EventCategory.OPS,
        "import run %d of %s planned %d items: %s",
        run.id,
        source.key,
        len(document.items),
        document.counts,
        source=source.key,
        run_id=run.id,
        **document.counts,
    )
    return document


def apply_run(
    session: Session,
    run: ImportRun,
    source: Source,
    cluster: Cluster,
    document: PlanDocument | None = None,
    *,
    limit: int | None = None,
) -> dict[str, int]:
    """Apply a stored plan, stamping each item's fate on its row as it goes.

    `document` is the plan already in hand (the CLI's file); omit it and the rows are the plan,
    which is the console's path and the point of the whole step.

    `limit` is the **chunk**: apply at most that many items and leave the run `APPLYING` if more
    remain, so no single console request runs for the minutes 510 records take. Without it the
    whole plan is applied in one call and the run always ends — the CLI's behaviour, unchanged.
    Per-item status is what makes a chunked apply resumable, and it is also what makes two admins
    pressing Apply at once harmless: the second applier's items are re-checked against what the
    first already wrote and counted `stale`.

    ⚠️ **`PLANNED` only, decided under a row lock** — or `APPLYING` for a *continuation*, which is
    the one caller allowed to find the run already in flight. Applying a run somebody cancelled, or
    one an admin failed as stale with a second run already started beside it, would write a plan
    nobody approved and re-take a source lock that is no longer ours. That refusal is a 409 like
    `cancel_run`'s and is deliberately raised *before* the try — a run in the wrong state has not
    failed, and must not be stamped `FAILED`.

    ⚠️ **And the *exits* are guarded like the entry**, because the `APPLYING` commit below releases
    that lock: an apply is the long stretch where a stale heartbeat gets a run failed by an admin
    (`APPLYING` is recoverable, by design — the worker may be gone), and an unconditional ending
    would then stamp a terminal row with an outcome nobody is waiting for.
    """
    session.refresh(run, with_for_update=True)
    resumable = limit is not None and run.status is ImportRunStatus.APPLYING
    if run.status is not ImportRunStatus.PLANNED and not resumable:
        raise conflict(f"Run {run.id} is {run.status.value}, not a plan ready to apply.")

    rows = item_rows(session, run)
    if document is None:
        document = document_of(run, rows, source)

    window = pending_apply_indexes(rows)
    if limit is not None:
        window = window[:limit]
    # Only the approved decisions cross into the apply: a rejection is a no-op `decide_item` has
    # already stamped, and an undecided conflict or removal is nobody's to act on (rule 5).
    approved = {
        index: rows[index].decision_point_id
        for index in window
        if rows[index].decision is ImportItemDecision.APPROVED
    }

    try:
        # ⚠️ Inside the try, commit included: the flip is a write like any other and can fail (the
        # single-flight index is still watching), and one that escaped here would leave the run
        # `PLANNED` on a poisoned session — a 500 where everything else about this lock gives a 409.
        run.status = ImportRunStatus.APPLYING
        run.heartbeat_at = _now()
        session.commit()
        outcome = apply_document(
            session,
            source,
            document,
            cluster,
            on_item=_stamp(session, run, rows),
            only=None if limit is None else frozenset(window),
            approved=approved,
        )
    except Exception as exc:
        # Anything at all: an apply that dies without landing the run somewhere terminal leaves the
        # source locked by a run nobody is working on. The rollback first, because the failure may
        # have left the session unusable and `fail_run` has to be able to commit.
        session.rollback()
        # ⚠️ Not a run somebody already ended (`_fail_detached`'s rule, for its reason). The test is
        # *terminal*, not `APPLYING`: a failure of the flip itself leaves the row `PLANNED`, and
        # that one is genuinely ours to fail — it is the whole point of the flip being in the try.
        session.refresh(run, with_for_update=True)
        if run.status in TERMINAL_RUN_STATUSES:
            _log_abandoned(run, source.key, "applying; the failure is not recorded on it")
        else:
            fail_run(session, run, str(exc))
        raise

    # The other half of the entry guard: an admin may have failed this run as stale while the apply
    # ran, with a second run already taking the source. Writing `DONE` unconditionally would
    # resurrect a terminal row, stamp success over that failure and leave the admin's `error` text
    # sitting beside it. What was applied stays applied either way — every record and every item
    # stamp committed as it went — so the outcome is still returned; only the *ending* is not ours.
    session.refresh(run, with_for_update=True)
    if run.status is not ImportRunStatus.APPLYING:
        session.rollback()
        _log_abandoned(run, source.key, "applying; its outcome is not recorded on it")
        return outcome

    if limit is not None and pending_apply_indexes(item_rows(session, run)):
        # A chunk, and there is more to write: the run stays `APPLYING` and holds its source until
        # the console asks again. The heartbeat is what keeps that from reading as a dead worker —
        # nothing else beats between two requests.
        run.heartbeat_at = _now()
        session.commit()
        return outcome

    # Whatever the apply never reached — the conflicts and proposed removals nobody decided — is
    # left `PLANNED` deliberately: that is the honest state, and the decision buttons look for it.
    run.status = ImportRunStatus.DONE
    run.finished_at = _now()
    run.heartbeat_at = _now()
    session.commit()
    log_event(
        logger,
        logging.INFO,
        "ingest_run_applied",
        EventCategory.OPS,
        "import run %d of %s applied %d records (%d stale, %d failed)",
        run.id,
        source.key,
        outcome["applied"],
        outcome["stale"],
        outcome["failed"],
        source=source.key,
        run_id=run.id,
        **outcome,
    )
    return outcome


def _stamp(
    session: Session, run: ImportRun, rows: list[ImportRunItem]
) -> Callable[[int, PlanItem, ImportItemStatus, str | None], None]:
    """The reporter `apply_document` calls per item: write the outcome onto that item's row.

    Position is the join, because a natural key is not unique — a feed that lists one place twice
    is an ordinary case (the matcher plans the second as a skip) and would otherwise stamp the wrong
    row. `document_of` builds items in row order, so index *is* the correspondence.

    ⚠️ **Every stamp commits, one per item.** Batching them would be a lie the next failure tells:
    `apply_document` rolls the session back around a record that could not be merged (one bad
    record costs only itself), and that rollback discards every stamp still pending — so items that
    really were applied would read `PLANNED` for ever, with a point on the map and a row saying it
    was never written. The heartbeat still rides every `INGEST_HEARTBEAT_ITEMS` items, because it
    is one extra column on a commit that is happening anyway.
    """
    every = _heartbeat_every()
    seen = 0

    def stamp(index: int, item: PlanItem, status: ImportItemStatus, detail: str | None) -> None:
        nonlocal seen
        row = rows[index]
        row.status = status
        row.error = detail
        seen += 1
        if seen % every == 0:
            run.heartbeat_at = _now()
        session.commit()

    return stamp


def _progress(session: Session, run: ImportRun) -> Callable[[int], None]:
    """The heartbeat for the *planning* half, beaten every `INGEST_HEARTBEAT_ITEMS` records.

    Planning is reads only, so the commit writes nothing but the heartbeat — and it is what keeps
    a feed that takes minutes to resolve from reading as a dead worker to `fail_stale_run`.
    """
    every = _heartbeat_every()

    def progress(done: int) -> None:
        if done % every == 0:
            beat(session, run)

    return progress


# --------------------------------------------------------------------------------------
# The plan, as rows
# --------------------------------------------------------------------------------------


def store_document(session: Session, run: ImportRun, document: PlanDocument) -> None:
    """Put a plan on a run: the summary on the row, the items as rows in reading order.

    ⚠️ The summary belongs *here*, with the items, and not at the call sites: `cluster_id`,
    `counts` and `feed` are how a run is described before anyone opens it, and the caller that
    stored the items and forgot them (the CLI did) leaves every hand-run import looking as though
    it planned nothing — and `document_of` rebuilding it with `cluster_id=0`.
    """
    run.cluster_id = document.cluster_id
    run.counts = document.counts
    run.feed = document.feed
    session.execute(delete(ImportRunItem).where(ImportRunItem.run_id == run.id))
    if not document.items:
        return
    session.execute(
        insert(ImportRunItem),
        [
            {
                "run_id": run.id,
                "action": item.action.value,
                "status": ImportItemStatus.PLANNED,
                "natural_key": item.natural_key,
                "target_point_id": item.point_id,
                "ledger_id": item.ledger_id,
                # The whole item, so nothing about how a record is described has to be maintained
                # twice. `exclude_none` keeps 500 unchanged records from storing 10 nulls each.
                "item": item.model_dump(mode="json", exclude_none=True),
            }
            for item in document.items
        ],
    )


def item_rows(session: Session, run: ImportRun) -> list[ImportRunItem]:
    """A run's items in insertion order — the order the document was built in."""
    return list(
        session.scalars(
            select(ImportRunItem).where(ImportRunItem.run_id == run.id).order_by(ImportRunItem.id)
        ).all()
    )


def is_pending_apply(row: ImportRunItem) -> bool:
    """Is this row still work an apply would do? The one definition of "left to write".

    Creates, updates and skips are the planner's own business; a conflict or a proposed removal
    only counts once an admin has **approved** it (rule 5). A rejected one is already `SKIPPED`.
    """
    return row.status is ImportItemStatus.PLANNED and (
        row.action in _WINDOW_ACTIONS or row.decision is ImportItemDecision.APPROVED
    )


def pending_apply_indexes(rows: list[ImportRunItem]) -> list[int]:
    """Positions of the items an apply has yet to write — the chunk window, in reading order.

    Positions, not ids, because that is the language `apply_document`'s `only` and `on_item` speak:
    an item is identified by where it sits in the document (`document_of` builds items in row
    order), a natural key being non-unique within a feed.
    """
    return [index for index, row in enumerate(rows) if is_pending_apply(row)]


def pending_apply_count(session: Session, run: ImportRun) -> int:
    """How much of the plan is still unwritten — what tells the console whether to ask again."""
    return len(pending_apply_indexes(item_rows(session, run)))


def pending_write_count(session: Session, run: ImportRun) -> int:
    """How many places an apply would still change: the pending items without the skips."""
    return sum(
        row.action != ActionKind.SKIP.value and is_pending_apply(row)
        for row in item_rows(session, run)
    )


def document_of(
    run: ImportRun, rows: list[ImportRunItem], source: Source | None = None
) -> PlanDocument:
    """Rebuild the plan a run stored — the same `PlanDocument` a dry run would have written.

    This is the whole "storage, not design" claim made good: what comes back out of the database is
    what `--apply --plan` reads out of a file, so `apply_document` cannot tell the two apart. The
    one field that does not survive is `fixture`, which is a CLI provenance note about where a feed
    was read from; a console run is always live.
    """
    source = source or get_source(run.source)
    return PlanDocument(
        version=PLAN_VERSION,
        source=run.source,
        source_display=source.display_name,
        planned_at=run.planned_at or run.started_at,
        cluster_id=run.cluster_id or 0,
        counts=dict(run.counts),
        feed=dict(run.feed),
        items=[PlanItem.model_validate(row.item) for row in rows],
    )


# --------------------------------------------------------------------------------------
# Decisions on the items the planner refused to decide
# --------------------------------------------------------------------------------------


def decide_item(
    session: Session,
    run_id: int,
    item_id: int,
    *,
    decision: ImportItemDecision,
    point_id: int | None,
    admin: User,
) -> ImportRunItem:
    """Record an admin's answer on one conflict or proposed removal. **Writes no point.**

    The write happens on Apply, not here, and that is rule 4 again: one review, one commit point,
    and a decision that stays revisable until the moment the plan is applied. A **rejection** is
    stamped `SKIPPED` on the spot, because it is inherently a no-op — nothing later has to act on
    it — and it can still be reconsidered while the run is a plan.

    ⚠️ **Only while the run is `PLANNED`.** A decision on a run that has already been applied, or
    on one somebody cancelled, could never be carried out: `apply_run` refuses anything but a plan.
    Recording it would leave the console showing an answer that no future apply will honour.

    `point_id` is the third answer to a conflict — "this record *is* that point" — and is checked
    against the item's **own candidates**, never taken as given: a hand-edited form must not be
    able to bind an imported identity onto an arbitrary point in the map.
    """
    run = _run_for_update(session, run_id)
    if run.status is not ImportRunStatus.PLANNED:
        raise conflict(f"Run {run_id} is {run.status.value}, not a plan awaiting decisions.")

    row = session.get(ImportRunItem, item_id)
    if row is None or row.run_id != run.id:
        raise not_found(f"Item {item_id} is not part of run {run_id}.")
    if row.action not in _DECIDABLE_ACTIONS:
        raise validation_error(f"A {row.action} item is not a decision to take.")
    # A rejection left the row `SKIPPED`; reconsidering one is the only way back into `PLANNED`.
    revising = (
        row.status is ImportItemStatus.SKIPPED and row.decision is ImportItemDecision.REJECTED
    )
    if row.status is not ImportItemStatus.PLANNED and not revising:
        raise conflict(f"Item {item_id} is already {row.status.value}.")

    item = PlanItem.model_validate(row.item)
    target = _decision_target(item, decision=decision, point_id=point_id)
    if target is not None:
        # Asked here as well as at apply time: an adoption the ledger cannot accept should be
        # refused while the admin is looking at the candidates, not discovered as a failed item.
        refusal = adoption_refusal(
            session, get_source(run.source), point_id=target, natural_key=row.natural_key
        )
        if refusal is not None:
            raise validation_error(refusal)

    row.decision = decision
    row.decided_by = admin.id
    row.decided_at = _now()
    row.decision_point_id = target
    # An approved item goes back into the apply window; a rejected one is finished with.
    row.status = (
        ImportItemStatus.SKIPPED
        if decision is ImportItemDecision.REJECTED
        else ImportItemStatus.PLANNED
    )
    row.error = None
    session.commit()
    log_event(
        logger,
        logging.INFO,
        "ingest_item_decided",
        EventCategory.OPS,
        "%s item %s of run %d was %s",
        row.action,
        row.natural_key,
        run.id,
        decision.value,
        source=run.source,
        run_id=run.id,
        item_id=row.id,
        action=row.action,
        decision=decision.value,
        decision_point_id=target,
        user_id=admin.id,
    )
    return row


def _decision_target(
    item: PlanItem, *, decision: ImportItemDecision, point_id: int | None
) -> int | None:
    """Validate the point an approval names, and refuse the approvals that mean nothing.

    Four refusals, each a thing the apply could not carry out:

    - a point that is **not one of this item's candidates** — see `decide_item`;
    - a point on anything but an approved conflict — a removal's target is the plan's, and a
      rejection acts on nothing;
    - "create it as a new place" on a conflict this feed **already listed byte for byte**
      (`PlanItem.feed_duplicate`, the guard): the first copy is already planned, so creating the
      second would duplicate on purpose what the guard exists to prevent. ⚠️ The question is the
      record's `content_hash`, never its candidate count — a candidate-less conflict is routinely a
      *second facility* the matcher found nothing to weigh against (Berlin publishes a Berliner
      Toilette and a pissoir 4 m apart under one `standort`), and refusing those left two of 510
      toilets unimportable by any run;
    - ⚠️ the same creation on a conflict whose `natural_key` **something else already answers to**
      (`PlanItem.key_taken`): the point would be created fine and then never be identifiable again.
      Two ledger rows under one key make tier 2 answer AMBIGUOUS for **both** records on every
      future run, so neither place takes a feed edit ever again, and no later decision undoes it.
      That is a *second facility the adapter cannot tell apart from the first* — the feed is not
      publishing enough to separate them, and the fix is a discriminating component in the key
      (`berlin_toilets` adds `symbol`), not a point created here.

    `import_run.html` keys its button on the same two stored fields, which is the only way the
    button and the refusal can agree.
    """
    if decision is not ImportItemDecision.APPROVED or item.action is not ActionKind.CONFLICT:
        if point_id is not None:
            raise validation_error("A point may only be chosen when approving a conflict.")
        return None
    if point_id is None:
        # `feed_duplicate` implies `key_taken`, so it is asked first — it is the more specific
        # diagnosis, and "there is nothing to create" is a different sentence from "it could never
        # be identified again".
        if item.feed_duplicate:
            raise validation_error(
                "This conflict is the feed listing one place twice — there is nothing to create. "
                "Dismiss it instead."
            )
        if item.key_taken:
            raise validation_error(
                f"Another place is already imported from this feed as {item.natural_key!r}, so a "
                "point created here could never be told apart from it again. The adapter needs a "
                "key that separates the two places; dismiss this one until it has one."
            )
        return None
    if point_id not in {candidate.point_id for candidate in item.candidates}:
        raise validation_error(f"Point {point_id} is not one of this record's candidates.")
    return point_id


# --------------------------------------------------------------------------------------
# What the console reads
# --------------------------------------------------------------------------------------


def latest_runs(session: Session) -> dict[str, ImportRun]:
    """The newest run of every source that has ever had one, keyed by source — the source list.

    Newest by **id**, not `started_at`: the column is serial, so it orders identically and cannot
    tie, which two runs opened inside the same server-side `now()` can.
    """
    latest = select(func.max(ImportRun.id).label("id")).group_by(ImportRun.source).subquery()
    rows = session.scalars(select(ImportRun).join(latest, ImportRun.id == latest.c.id)).all()
    return {run.source: run for run in rows}


def item_status_counts(session: Session, run: ImportRun) -> dict[str, int]:
    """What became of a run's items, as a `GROUP BY` — the apply's outcome.

    Read rather than stored (see `ImportRun.counts`): two places to write the same number is one
    place for them to disagree, and during a chunked apply the number moves every request.
    """
    rows = session.execute(
        select(ImportRunItem.status, func.count())
        .where(ImportRunItem.run_id == run.id)
        .group_by(ImportRunItem.status)
    ).all()
    return {status.value: count for status, count in rows}


def item_page(
    session: Session,
    run: ImportRun,
    *,
    action: str | None = None,
    status: ImportItemStatus | None = None,
    limit: int,
    offset: int,
) -> tuple[list[ImportRunItem], int]:
    """One page of a run's items, narrowed by action and status, plus the unpaged total.

    Paged because a feed is hundreds of records and the decisions are five: the run page defaults
    to the items that need attention and the rest is behind the filter.
    """
    conditions = [ImportRunItem.run_id == run.id]
    if action is not None:
        conditions.append(ImportRunItem.action == action)
    if status is not None:
        conditions.append(ImportRunItem.status == status)
    total = session.scalar(select(func.count()).select_from(ImportRunItem).where(*conditions))
    rows = session.scalars(
        select(ImportRunItem)
        .where(*conditions)
        .order_by(ImportRunItem.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total or 0)


def heartbeat_age(session: Session, run: ImportRun) -> float | None:
    """How many seconds ago a run in flight last reported progress — `None` if it is not in flight.

    ⚠️ **Measured in the database**, like `_heartbeat_is_stale` and for the same reason: the worker
    writing the heartbeat and the console reading it are different machines, and a page that
    subtracted its own clock would accuse a healthy worker of being seconds behind.

    Exists so the console can say *how long* a run has been quiet instead of only whether it has
    crossed `ingest_run_stale_seconds`. A worker beats every `INGEST_HEARTBEAT_ITEMS` records, so a
    healthy run reads near zero throughout — which makes a number climbing past a few seconds the
    earliest visible sign that the task behind it is gone, minutes before anything may be done
    about it.
    """
    if run.status not in (ImportRunStatus.RUNNING, ImportRunStatus.APPLYING):
        return None
    age = session.scalar(
        select(func.extract("epoch", _now() - ImportRun.heartbeat_at)).where(ImportRun.id == run.id)
    )
    return None if age is None else float(age)


def run_is_stale(session: Session, run: ImportRun) -> bool:
    """Whether a run in flight has stopped answering — what shows the recovery button.

    The console asks before offering to fail a run, so an admin is not invited to press something
    that answers 409; `fail_stale_run` re-checks it under a row lock, which is the actual control.
    """
    return age_is_stale(heartbeat_age(session, run))


def age_is_stale(age: float | None) -> bool:
    """The threshold, applied to an age `heartbeat_age` already measured.

    Split from the query so a caller that wants to *show* the age costs one round trip rather than
    two, and — the point — so the number a page renders and the number the recovery button keys on
    can never be two different readings of the same clock.
    """
    return age is not None and age >= get_settings().ingest_run_stale_seconds


# --------------------------------------------------------------------------------------
# Ending a run
# --------------------------------------------------------------------------------------


def fail_run(session: Session, run: ImportRun, message: str) -> ImportRun:
    """Terminal failure: the source is free again and the reason is on the row."""
    run.status = ImportRunStatus.FAILED
    run.error = message
    run.finished_at = _now()
    session.commit()
    log_event(
        logger,
        logging.ERROR,
        "ingest_run_failed",
        EventCategory.OPS,
        "import run %d of %s failed: %s",
        run.id,
        run.source,
        message,
        source=run.source,
        run_id=run.id,
    )
    return run


def cancel_run(session: Session, run_id: int) -> ImportRun:
    """Discard a plan nobody is going to apply, releasing the source.

    Only from `PLANNED`: a run still working has a thread behind it that would carry on writing
    into a row marked finished — that case is `fail_stale_run`, which waits for the thread to be
    demonstrably gone.
    """
    run = _run_for_update(session, run_id)
    if run.status is not ImportRunStatus.PLANNED:
        raise conflict(f"Run {run_id} is {run.status.value}, not a plan awaiting a decision.")
    run.status = ImportRunStatus.CANCELLED
    run.finished_at = _now()
    session.commit()
    log_event(
        logger,
        logging.INFO,
        "ingest_run_cancelled",
        EventCategory.OPS,
        "import run %d of %s cancelled",
        run.id,
        run.source,
        source=run.source,
        run_id=run.id,
    )
    return run


def fail_stale_run(session: Session, run_id: int) -> ImportRun:
    """Free a source whose run died with its container.

    ⚠️ Gated on the heartbeat, and that gate is the safety: forcing a run that is merely slow would
    leave a live worker writing into a row somebody has already declared dead, and a second run
    would start beside it. `PLANNED` is deliberately not recoverable this way — it has no worker to
    be stale, it is waiting for a human, and `cancel_run` is how that ends.
    """
    run = _run_for_update(session, run_id)
    if run.status not in (ImportRunStatus.RUNNING, ImportRunStatus.APPLYING):
        raise conflict(f"Run {run_id} is {run.status.value}, not in flight.")
    if not _heartbeat_is_stale(session, run):
        raise conflict(
            f"Run {run_id} was alive within the last "
            f"{get_settings().ingest_run_stale_seconds}s — it is still working."
        )
    fail_run(session, run, "the task running this import stopped answering; failed by an admin")
    log_event(
        logger,
        logging.WARNING,
        "ingest_run_recovered",
        EventCategory.OPS,
        "import run %d of %s was stale and is now FAILED; %s is runnable again",
        run.id,
        run.source,
        run.source,
        source=run.source,
        run_id=run.id,
    )
    return run


def in_flight_run(session: Session, source_key: str) -> ImportRun | None:
    """The run currently holding `source_key`, if any — what the console's Sync button asks."""
    return session.scalar(
        select(ImportRun)
        .where(ImportRun.source == source_key, ImportRun.status.in_(IN_FLIGHT_RUN_STATUSES))
        .order_by(ImportRun.id.desc())
    )


def _heartbeat_is_stale(session: Session, run: ImportRun) -> bool:
    """Compared **in the database**, so the answer does not depend on whose clock is asked — the
    worker writing the heartbeat and the console reading it are different machines."""
    cutoff = datetime.timedelta(seconds=get_settings().ingest_run_stale_seconds)
    return bool(
        session.scalar(
            select(ImportRun.id).where(
                ImportRun.id == run.id, ImportRun.heartbeat_at < _now() - cutoff
            )
        )
    )


def _run_for_update(session: Session, run_id: int) -> ImportRun:
    """Load a run under a row lock: two admins on the same run's buttons decide in turn."""
    run = session.get(ImportRun, run_id, with_for_update=True)
    if run is None:
        raise not_found(f"Import run {run_id} not found.")
    return run


def main() -> int:  # pragma: no cover - an operator entry point, exercised by hand
    """`python -m app.ingest.runner --source <key>`: start a run the way the console will.

    Deliberately thin — it exists so the background path (thread, own session, heartbeat, the
    single-flight refusal) can be exercised without the console, and it prints what a poller
    would see.
    """
    import argparse
    import time

    from app.ingest.sources import SOURCES

    parser = argparse.ArgumentParser(description="Start an import run in the background.")
    parser.add_argument("--source", required=True, choices=sorted(SOURCES))
    parser.add_argument("--apply", action="store_true", help="apply the plan once it is ready")
    args = parser.parse_args()

    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_sql=settings.log_sql,
        service=f"{settings.app_name} (ingest)",
        environment=settings.environment,
        release=settings.release,
    )

    source = get_source(args.source)
    with session_scope() as session:
        try:
            run = start_run(session, source)
        except APIError as exc:
            print(f"error: {exc.message}")
            return 1
        run_id = run.id
    print(f"run {run_id} started; polling")

    while True:  # the console polls over HTMX; this is the same loop with a sleep in it
        time.sleep(1)
        with session_scope() as session:
            run = session.get(ImportRun, run_id)
            if run is None:
                print("error: the run vanished")
                return 1
            print(f"  {run.status.value} {run.counts or ''}")
            if run.status is ImportRunStatus.FAILED:
                print(f"error: {run.error}")
                return 1
            if run.status in TERMINAL_RUN_STATUSES:
                # Somebody else ended it — a cancel, or another process that applied it. Either
                # way there is nothing left to wait for, and polling on would never stop.
                print(f"run {run_id} ended as {run.status.value}")
                return 0
            if run.status is not ImportRunStatus.PLANNED:
                continue
            if not args.apply:
                return 0
            try:
                outcome = apply_run(session, run, source, resolve_cluster(session))
            except APIError as exc:
                # The 409 `apply_run` raises when the run stopped being a plan between this poll's
                # read and its own locked re-read — a cancel, or an admin failing it as stale.
                # Refused, not crashed: `run.py`'s `main()` reports the same case the same way.
                print(f"error: {exc.message}")
                return 1
            print("  " + "  ".join(f"{key}={value}" for key, value in outcome.items()))
            return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
