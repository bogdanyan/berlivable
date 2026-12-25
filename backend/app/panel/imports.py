"""Console import screens: the source list, a run's progress, and its review.

**ADMIN-only on every route**, like `app.panel.users` and for a stronger version of the same
reason: this screen writes hundreds of points at once. The navigation hides the tab from a
moderator, but hiding a link is decoration, not a control.

The whole tab exists to put a human between a feed and the map:

- **The summary is shown before anything commits.** Sync builds a plan and stops; nothing is
  written until an admin presses Apply on a page that names every count.
- **Creates and updates are approved in bulk; removals and conflicts are not.** They are skipped by
  default, and each one needs an individual decision — `runner.decide_item` records it, and the
  next Apply carries it out.
- **The circuit breaker survives as a warning.** An anomalous plan shape (`plan.anomalies`) renders
  a banner and costs a second confirm, because an admin approving 510 rows blind is the failure
  mode a summary alone does not fix.
- **Apply is chunked.** One request writes `INGEST_APPLY_CHUNK_ITEMS` items and the page asks
  again, so no request runs for minutes and a dead one resumes from per-item status.

⚠️ **This module holds no query of its own.** Every read and every write is an `app.ingest.runner`
call, exactly as the user screens delegate to `app.db.accounts` — the lifecycle rules (the
single-flight lock, the row locks, the heartbeat) belong with the engine, not in a route.

⚠️ **Two HTMX loops, both server-driven**, because the panel's CSP forbids inline script: while a
run is planning the progress region polls itself, and while it is applying it posts the next chunk
to itself. Each response carries the trigger for the *next* step, so a fragment that has nothing
left to do simply omits it — that is how both loops stop. A run that has left the state its loop
was written for answers `HX-Redirect` instead, and the full page takes over.
"""

import logging
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import not_found, validation_error
from app.db.models import (
    IN_FLIGHT_RUN_STATUSES,
    ImportItemDecision,
    ImportItemStatus,
    ImportRun,
    ImportRunItem,
    ImportRunStatus,
    User,
    UserRole,
)
from app.db.session import get_db
from app.ingest import runner
from app.ingest.merge import ActionKind, adoption_refusal
from app.ingest.models import IngestError
from app.ingest.plan import PlanItem, anomalies
from app.ingest.run import resolve_cluster
from app.ingest.sources import SOURCES, Source, get_source
from app.panel import IMPORTS_PATH
from app.panel.csrf import csrf_protect
from app.panel.session import require_panel_role
from app.panel.templating import render

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(csrf_protect)], include_in_schema=False)

CurrentAdmin = Annotated[User, Depends(require_panel_role(UserRole.ADMIN))]

_PAGE_SIZE = 25

# Mirrors the other browsers' ceiling: `page` reaches SQL as an OFFSET multiplication, and an
# unbounded integer overflows Postgres' bigint there — a 500 for what is a malformed URL.
_MAX_PAGE = 100_000

# The item filter, as it appears in the URL. `ATTENTION` is the default and not a single action:
# the run page opens on the items a human still has to answer, which is the only reason to be here.
_ATTENTION = "ATTENTION"
_ACTION_CHOICES = (_ATTENTION, *(kind.value for kind in ActionKind))
_STATUS_CHOICES = ("ALL", *(status.value for status in ImportItemStatus))

# The two answers a form may carry, matched exactly — `app.ingest.run._DECISIONS` is a
# different thing (the two *actions* that need one).
_DECISION_VALUES = {decision.value: decision for decision in ImportItemDecision}

#: Statuses whose page is worth polling — the run is moving on its own.
_LIVE_STATUSES = (ImportRunStatus.RUNNING, ImportRunStatus.APPLYING)

# How quiet a live run has to go before the page says so, in seconds. A worker beats every
# `INGEST_HEARTBEAT_ITEMS` records through both halves of a run, so a healthy one reads ~0 the
# whole way and anything past a few seconds is already unusual. Deliberately far below
# `ingest_run_stale_seconds`: this is the *observation* that something is wrong, shown while
# nothing may be done about it yet, and the gap between the two is the whole point — without
# it a dead worker is indistinguishable from a slow one until the recovery button appears.
_QUIET_SECONDS = 5


# --------------------------------------------------------------------------------------
# The source list
# --------------------------------------------------------------------------------------


@router.get("/imports")
def source_list(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Every registered source, its licence, and what its last run did.

    Built from the `SOURCES` registry rather than a list of keys, so the fountains and the cool
    rooms appear here the moment their adapter registers — a new feed is an adapter file and
    nothing else.
    """
    latest = runner.latest_runs(db)
    rows = [
        {
            "source": source,
            "run": latest.get(key),
            "in_flight": key in latest and latest[key].status in IN_FLIGHT_RUN_STATUSES,
        }
        for key, source in sorted(SOURCES.items())
    ]
    return render(request, "imports.html", {"rows": rows}, user=user)


@router.post("/imports/{source_key}/sync")
def sync_source(
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    source_key: Annotated[str, Path(max_length=100)],
) -> Response:
    """Start a run in the background and go watch it.

    The refusal when that source is already in flight is `start_run`'s 409, rendered as the panel's
    error page — deliberately not swallowed into a friendly no-op, because "somebody else is
    importing this right now" is exactly what the operator needs to know.
    """
    source = _source(source_key)
    run = runner.start_run(db, source, created_by=user)
    return RedirectResponse(f"{IMPORTS_PATH}/runs/{run.id}", status_code=303)


# --------------------------------------------------------------------------------------
# One run
# --------------------------------------------------------------------------------------
# ⚠️ Declared before `/{source_key}/sync` would matter only for a source literally called "runs",
# but the ordering is kept explicit anyway — `app.panel.points` has the same note for `new`.


@router.get("/imports/runs/{run_id}")
def run_detail(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    run_id: Annotated[int, Path(ge=1)],
    action: Annotated[str, Query(max_length=20)] = _ATTENTION,
    status: Annotated[str, Query(max_length=20)] = "ALL",
    page: Annotated[int, Query(ge=1, le=_MAX_PAGE)] = 1,
) -> Response:
    """The run: its summary, the banner if its shape is odd, its controls, and its items."""
    run = _run(db, run_id)
    return _render_run(request, user, db, run, action=action, status=status, page=page)


@router.get("/imports/runs/{run_id}/progress")
def run_progress(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    run_id: Annotated[int, Path(ge=1)],
) -> Response:
    """The polled fragment, while a worker is planning.

    Polling reads the database, so a poll landing on a different process than the worker is fine
    by construction. Once the run is no longer planning there is a summary to read and
    decisions to take, which a fragment cannot render — so this hands the browser to the full page.
    """
    run = _run(db, run_id)
    if run.status is not ImportRunStatus.RUNNING:
        return _hx_redirect(f"{IMPORTS_PATH}/runs/{run.id}")
    return _render_progress(request, user, db, run)


@router.post("/imports/runs/{run_id}/apply")
def apply_chunk(
    request: Request,
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    run_id: Annotated[int, Path(ge=1)],
    confirm: Annotated[str, Form()] = "",
) -> Response:
    """Write one chunk of the plan — the bulk approval of its creates and updates, plus whatever
    removals and conflicts have been decided.

    ⚠️ **The anomaly confirm is a second POST**, the interstitial `users.py` uses for a role change
    and for the same reason: the CSP forbids the inline script a `confirm()` dialog needs, and a
    listener in `panel.js` would put the safeguard in the one place a browser extension can remove
    it. The gate is on `PLANNED` only, so the chunk loop — which posts here with no form body —
    carries on without re-confirming what was already confirmed.
    """
    run = _run(db, run_id)
    source = _source(run.source)
    if run.status is ImportRunStatus.PLANNED and not confirm and anomalies(run.counts, run.feed):
        return _render_run(request, user, db, run, confirm=True)

    runner.apply_run(
        db, run, source, resolve_cluster(db), limit=get_settings().ingest_apply_chunk_items
    )
    if request.headers.get("HX-Request") and run.status is ImportRunStatus.APPLYING:
        # More to write: the fragment carries the trigger that asks for the next chunk.
        return _render_progress(request, user, db, run)
    return _hx_or_see_other(request, f"{IMPORTS_PATH}/runs/{run.id}")


@router.post("/imports/runs/{run_id}/items/{item_id}/decision")
def decide(
    user: CurrentAdmin,
    db: Annotated[Session, Depends(get_db)],
    run_id: Annotated[int, Path(ge=1)],
    item_id: Annotated[int, Path(ge=1)],
    decision: Annotated[str, Form()],
    point_id: Annotated[str, Form()] = "",
    back: Annotated[str, Form()] = "",
) -> Response:
    """Answer one conflict or proposed removal. Records the decision; writes no point.

    A plain form and a 303, like every other console mutation — the reloaded page *is* the
    confirmation. `back` carries the filter the admin was looking at, so deciding the third of five
    conflicts does not throw them back to the default list.
    """
    if decision not in _DECISION_VALUES:
        raise validation_error("Unknown decision.")
    runner.decide_item(
        db,
        run_id,
        item_id,
        decision=_DECISION_VALUES[decision],
        point_id=_point_id(point_id),
        admin=user,
    )
    query = f"?{back}" if back else ""
    return RedirectResponse(f"{IMPORTS_PATH}/runs/{run_id}{query}", status_code=303)


@router.post("/imports/runs/{run_id}/cancel")
def cancel(
    db: Annotated[Session, Depends(get_db)],
    user: CurrentAdmin,
    run_id: Annotated[int, Path(ge=1)],
) -> Response:
    """Walk away from a plan, releasing the source. The refusals are `cancel_run`'s."""
    runner.cancel_run(db, run_id)
    return RedirectResponse(f"{IMPORTS_PATH}/runs/{run_id}", status_code=303)


@router.post("/imports/runs/{run_id}/fail-stale")
def fail_stale(
    db: Annotated[Session, Depends(get_db)],
    user: CurrentAdmin,
    run_id: Annotated[int, Path(ge=1)],
) -> Response:
    """Free a source whose run died with its container (the `fail_stale_run`).

    The button only appears once the heartbeat has gone quiet, but the gate that matters is in the
    engine: a run that is merely slow is refused here with a 409, never forced.
    """
    runner.fail_stale_run(db, run_id)
    return RedirectResponse(f"{IMPORTS_PATH}/runs/{run_id}", status_code=303)


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


def _render_run(
    request: Request,
    user: User,
    db: Session,
    run: ImportRun,
    *,
    action: str = _ATTENTION,
    status: str = "ALL",
    page: int = 1,
    confirm: bool = False,
) -> Response:
    """The whole run page. `confirm` swaps the Apply control for the anomaly interstitial.

    An unknown `action` or `status` is no filter rather than an error, the way the user browser
    treats an unknown role: it can only come from a hand-edited URL, and an empty table would be
    the more confusing answer.
    """
    if action not in _ACTION_CHOICES:
        action = _ATTENTION
    if status not in _STATUS_CHOICES:
        status = "ALL"

    rows, total = _items(db, run, action=action, status=status, page=page)
    return render(
        request,
        "import_run.html",
        {
            **_run_context(db, run),
            "rows": rows,
            "total": total,
            "confirm": confirm,
            "filters": {"action": action, "status": status},
            "action_choices": _ACTION_CHOICES,
            "status_choices": _STATUS_CHOICES,
            "query": urlencode({"action": action, "status": status}),
            "page": page,
            "page_count": max(1, -(-total // _PAGE_SIZE)),
        },
        user=user,
    )


def _render_progress(request: Request, user: User, db: Session, run: ImportRun) -> Response:
    """The fragment both loops swap in: where the run is, and what to ask for next."""
    return render(request, "_import_progress.html", _run_context(db, run), user=user)


def _run_context(db: Session, run: ImportRun) -> dict:
    """What every rendering of a run needs — the page and the fragment agree by construction."""
    source = _source(run.source)
    pending = runner.pending_apply_count(db, run)
    # One reading of the heartbeat, used for both the number and the button — see `age_is_stale`.
    age = runner.heartbeat_age(db, run)
    return {
        "run": run,
        "source": source,
        "counts": run.counts or {},
        "feed": run.feed or {},
        "outcome": runner.item_status_counts(db, run),
        "warnings": anomalies(run.counts, run.feed),
        "pending": pending,
        "writes": runner.pending_write_count(db, run),
        "is_live": run.status in _LIVE_STATUSES,
        "is_stale": runner.age_is_stale(age),
        "quiet_for": None if age is None or age < _QUIET_SECONDS else int(age),
        "item_total": sum((run.counts or {}).values()),
    }


def _items(
    db: Session, run: ImportRun, *, action: str, status: str, page: int
) -> tuple[list[tuple], int]:
    """One page of items, each paired with its rehydrated `PlanItem`.

    ⚠️ The `PlanItem` is where everything a reviewer reads lives — the candidates behind a
    conflict, an update's field diff, a create's payload. Re-deriving any of it from the columns
    beside the jsonb is exactly the drift `ImportRunItem` was written to prevent.
    """
    if action == _ATTENTION:
        # Two actions in one list — conflicts first, then removals — paged over the
        # **concatenation** rather than per action. Usually it is one page (5 conflicts in Berlin's
        # 510 toilets), which is the point of showing them together; but a feed that drops fifty
        # places must not render the first 25 and silently swallow the rest, because an item that
        # never reaches the page is an item nobody can decide and Apply will skip.
        offset = (page - 1) * _PAGE_SIZE
        conflicts, conflict_total = runner.item_page(
            db,
            run,
            action=ActionKind.CONFLICT.value,
            status=_status(status),
            limit=_PAGE_SIZE,
            offset=offset,
        )
        removals, removal_total = runner.item_page(
            db,
            run,
            action=ActionKind.REMOVE.value,
            status=_status(status),
            # What the conflicts left of this page, starting where the conflicts ran out.
            limit=_PAGE_SIZE - len(conflicts),
            offset=max(0, offset - conflict_total),
        )
        rows = [*conflicts, *removals]
        total = conflict_total + removal_total
    else:
        rows, total = runner.item_page(
            db,
            run,
            action=action,
            status=_status(status),
            limit=_PAGE_SIZE,
            offset=(page - 1) * _PAGE_SIZE,
        )
    items = [(row, PlanItem.model_validate(row.item)) for row in rows]
    return [(row, item, _link_refusals(db, run, row, item)) for row, item in items], total


def _link_refusals(db: Session, run: ImportRun, row: ImportRunItem, item: PlanItem) -> dict:
    """Why a candidate may not be linked, by point id. The same rule that judges the decision.

    Asked now and not stored in the plan, because the map moves while a plan waits.
    """
    if run.status is not ImportRunStatus.PLANNED or row.action != ActionKind.CONFLICT.value:
        return {}
    source = _source(run.source)
    refusals = {
        candidate.point_id: adoption_refusal(
            db, source, point_id=candidate.point_id, natural_key=row.natural_key
        )
        for candidate in item.candidates
    }
    return {point_id: reason for point_id, reason in refusals.items() if reason}


def _status(status: str) -> ImportItemStatus | None:
    return None if status == "ALL" else ImportItemStatus(status)


def _run(db: Session, run_id: int) -> ImportRun:
    """The run a screen is about, or a 404 page."""
    run = db.get(ImportRun, run_id)
    if run is None:
        raise not_found("Import run not found.")
    return run


def _source(source_key: str) -> Source:
    """The adapter behind a run or a list row.

    A run whose adapter has since been unregistered is a 404 rather than a 500: the row is history
    and nothing can be done with it, which is what a missing page says.
    """
    try:
        return get_source(source_key)
    except IngestError as exc:
        raise not_found(str(exc)) from exc


def _point_id(raw: str) -> int | None:
    """The chosen candidate from a radio group. Empty means "create it as a new place"."""
    if not raw:
        return None
    if not raw.isdigit():
        raise validation_error("Point id must be a number.")
    return int(raw)


def _hx_redirect(url: str) -> Response:
    """Hand an HTMX request to the full page. A 303 would be swallowed by `fetch` and swapped in."""
    response = Response(status_code=204)
    response.headers["HX-Redirect"] = url
    return response


def _hx_or_see_other(request: Request, url: str) -> Response:
    if request.headers.get("HX-Request"):
        return _hx_redirect(url)
    return RedirectResponse(url, status_code=303)
