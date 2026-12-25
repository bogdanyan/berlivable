"""The persisted plan, the single-flight lock and the recovery of a run that died.

These tests defend against the two ways this
subsystem can strand itself: a source locked by a run nobody is working on, and a plan that lives in
one process's memory so the container that reviews it is not the one that built it.

The feed is the same committed capture the suite uses, sliced small — a run's *lifecycle* does
not change between six records and 510.
"""

import copy
import datetime
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import DateTime, cast, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.db.models import (
    Cluster,
    ImportItemStatus,
    ImportRun,
    ImportRunStatus,
    UtilityPoint,
    UtilityPointSource,
)
from app.db.seed import CLUSTER_NAME
from app.ingest import run as ingest_run
from app.ingest import runner
from app.ingest.berlin_toilets import BerlinToiletsSource
from app.ingest.models import IngestError

FIXTURE = Path(__file__).parent / "fixtures" / "berlin_toilets_wfs.json"
SLICE = 6


@pytest.fixture(scope="module")
def source() -> BerlinToiletsSource:
    return BerlinToiletsSource()


@pytest.fixture(scope="module")
def raw() -> dict:
    capture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    features = copy.deepcopy(capture["features"][:SLICE])
    # The counters travel with the slice: a feed whose numbers disagree with its contents is a
    # truncated feed, and `wfs.normalize` refuses it outright.
    return {
        **{key: value for key, value in capture.items() if key != "features"},
        "features": features,
        "numberMatched": len(features),
        "numberReturned": len(features),
        "totalFeatures": len(features),
    }


@pytest.fixture
def records(source: BerlinToiletsSource, raw: dict) -> list:
    return source.normalize(raw)


@pytest.fixture
def cluster(seeded_db: Session) -> Cluster:
    return seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))


def other_source(key: str = "another_feed") -> SimpleNamespace:
    """A stand-in for a second adapter: `open_run` only ever asks a source its key and its name."""
    return SimpleNamespace(key=key, display_name="Another feed")


def imported_points(session: Session) -> list[UtilityPoint]:
    """Only the imported ones — the seed's 24 points share the map."""
    return list(
        session.scalars(
            select(UtilityPoint)
            .join(UtilityPointSource, UtilityPointSource.utility_point_id == UtilityPoint.id)
            .order_by(UtilityPoint.id)
        ).all()
    )


class TestSingleFlight:
    """Two admins, two containers, one source. Postgres decides, not Python."""

    def test_a_second_run_on_one_source_is_refused(self, seeded_db, source) -> None:
        first = runner.open_run(seeded_db, source)

        with pytest.raises(APIError) as refused:
            runner.open_run(seeded_db, source)

        assert refused.value.status_code == 409
        assert source.display_name in refused.value.message
        assert runner.in_flight_run(seeded_db, source.key).id == first.id

    def test_the_refusal_leaves_the_session_usable(self, seeded_db, source) -> None:
        # The whole reason the insert goes through a SAVEPOINT: a 409 is an ordinary answer the
        # console renders, and a poisoned session would turn it into a 500 on the next statement.
        runner.open_run(seeded_db, source)
        with pytest.raises(APIError):
            runner.open_run(seeded_db, source)

        assert seeded_db.scalar(select(Cluster.name).where(Cluster.name == CLUSTER_NAME))

    def test_a_run_of_another_source_is_unaffected(self, seeded_db, source) -> None:
        runner.open_run(seeded_db, source)

        assert runner.open_run(seeded_db, other_source()).id

    @pytest.mark.parametrize(
        "ending", [ImportRunStatus.DONE, ImportRunStatus.FAILED, ImportRunStatus.CANCELLED]
    )
    def test_a_finished_run_frees_the_source(self, seeded_db, source, ending) -> None:
        first = runner.open_run(seeded_db, source)
        first.status = ending
        seeded_db.commit()

        second = runner.open_run(seeded_db, source)

        assert second.id != first.id
        assert runner.in_flight_run(seeded_db, source.key).id == second.id

    def test_an_applying_run_still_holds_the_source(self, seeded_db, source) -> None:
        run = runner.open_run(seeded_db, source)
        run.status = ImportRunStatus.APPLYING
        seeded_db.commit()

        with pytest.raises(APIError):
            runner.open_run(seeded_db, source)


class TestThePlanSurvives:
    """A plan built in one request, read in the next — on another container, in another process."""

    def test_a_plan_is_readable_from_another_session(
        self, seeded_db, db_connection: Connection, source, cluster, records
    ) -> None:
        run = runner.open_run(seeded_db, source)
        planned = runner.plan_into_run(seeded_db, run, source, cluster, records)

        # A second Session over the same committed state is what the poll after a restart sees:
        # nothing of this plan lives in the process that built it.
        elsewhere = Session(bind=db_connection, join_transaction_mode="create_savepoint")
        try:
            reread = elsewhere.get(ImportRun, run.id)
            rebuilt = runner.document_of(reread, runner.item_rows(elsewhere, reread), source)
        finally:
            elsewhere.close()

        assert reread.status is ImportRunStatus.PLANNED
        assert reread.counts == planned.counts
        assert reread.feed["records"] == SLICE
        assert rebuilt.items == planned.items

    def test_the_run_is_planned_and_stamped(self, seeded_db, source, cluster, records) -> None:
        run = runner.open_run(seeded_db, source)
        document = runner.plan_into_run(seeded_db, run, source, cluster, records)

        assert run.status is ImportRunStatus.PLANNED
        assert run.cluster_id == cluster.id
        assert run.planned_at is not None
        assert run.counts["create"] == SLICE
        assert len(runner.item_rows(seeded_db, run)) == len(document.items)

    def test_a_stored_plan_applies_from_its_rows_alone(
        self, seeded_db, db_connection: Connection, source, cluster, records
    ) -> None:
        run = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, run, source, cluster, records)

        # ⚠️ The apply is given no document: the rows *are* the plan, which is the whole point:
        # the request that applies is not the one that planned.
        elsewhere = Session(bind=db_connection, join_transaction_mode="create_savepoint")
        try:
            outcome = runner.apply_run(elsewhere, elsewhere.get(ImportRun, run.id), source, cluster)
            applied = imported_points(elsewhere)
        finally:
            elsewhere.close()

        assert outcome["applied"] == SLICE
        assert len(applied) == SLICE
        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.DONE

    def test_each_item_records_what_happened_to_it(
        self, seeded_db, source, cluster, records
    ) -> None:
        run = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, run, source, cluster, records)
        runner.apply_run(seeded_db, run, source, cluster)

        statuses = [row.status for row in runner.item_rows(seeded_db, run)]
        assert statuses == [ImportItemStatus.APPLIED] * SLICE

    def test_a_failed_record_does_not_cost_the_stamps_before_it(
        self, seeded_db, source, cluster, records, monkeypatch
    ) -> None:
        # ⚠️ The one that is easy to get wrong: `apply_document` rolls the session back around a
        # record it could not merge, and a stamp still pending when that happens is discarded —
        # leaving a point on the map beside a row saying it was never applied.
        run = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, run, source, cluster, records)
        monkeypatch.setattr(ingest_run, "apply_action", _failing_on(3))

        outcome = runner.apply_run(seeded_db, run, source, cluster)

        assert outcome == {"applied": SLICE - 1, "stale": 0, "failed": 1}
        seeded_db.expire_all()
        statuses = [row.status for row in runner.item_rows(seeded_db, run)]
        assert statuses[:3] == [ImportItemStatus.APPLIED] * 2 + [ImportItemStatus.FAILED]
        assert ImportItemStatus.PLANNED not in statuses

    def test_the_heartbeat_is_the_moment_it_was_written(
        self, seeded_db, source, cluster, records
    ) -> None:
        # `func.now()` is the *transaction's* clock, and a worker holds one transaction across the
        # fetch and the plan — so a heartbeat written with it lands already minutes old and
        # `fail_stale_run` reads a live run as dead. Sampling the transaction's own start is what
        # tells the two clocks apart: with `now()` these would be equal.
        run = runner.open_run(seeded_db, source)
        opened = seeded_db.scalar(select(cast(func.transaction_timestamp(), DateTime)))

        runner.plan_into_run(seeded_db, run, source, cluster, records)

        assert run.heartbeat_at > opened
        assert run.planned_at > opened

    def test_a_plan_applied_from_a_file_still_describes_itself(
        self, seeded_db, source, cluster, records
    ) -> None:
        # The CLI's path (`--apply --plan`): the plan came from a file, so nothing planned *into*
        # the run — and without its summary the "last run" reports every hand-run import as
        # having planned nothing.
        document, _ = ingest_run.plan_run(seeded_db, source, records, cluster)
        run = runner.open_run(seeded_db, source, status=ImportRunStatus.PLANNED)
        runner.store_document(seeded_db, run, document)

        runner.apply_run(seeded_db, run, source, cluster, document=document)

        assert run.counts == document.counts
        assert run.cluster_id == cluster.id
        assert run.feed["records"] == SLICE
        rebuilt = runner.document_of(run, runner.item_rows(seeded_db, run), source)
        assert rebuilt.cluster_id == cluster.id

    def test_an_unchanged_second_run_marks_its_items_skipped(
        self, seeded_db, source, cluster, records
    ) -> None:
        first = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, first, source, cluster, records)
        runner.apply_run(seeded_db, first, source, cluster)

        second = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, second, source, cluster, records)
        outcome = runner.apply_run(seeded_db, second, source, cluster)

        assert second.counts["skip"] == SLICE
        assert outcome["applied"] == 0
        assert {row.status for row in runner.item_rows(seeded_db, second)} == {
            ImportItemStatus.SKIPPED
        }
        assert len(imported_points(seeded_db)) == SLICE


class TestRecovery:
    """A restart kills the process mid-run. The source must not be wedged forever."""

    def test_a_stale_run_is_failed_and_its_source_freed(self, seeded_db, source) -> None:
        run = runner.open_run(seeded_db, source)
        run.heartbeat_at = _long_ago()
        seeded_db.commit()

        recovered = runner.fail_stale_run(seeded_db, run.id)

        assert recovered.status is ImportRunStatus.FAILED
        assert recovered.error
        assert runner.in_flight_run(seeded_db, source.key) is None
        assert runner.open_run(seeded_db, source).id != run.id

    def test_a_run_that_is_still_beating_is_not_recoverable(self, seeded_db, source) -> None:
        # The gate that matters: forcing a live run would leave its worker writing into a row an
        # admin has declared dead, with a second run started beside it.
        run = runner.open_run(seeded_db, source)

        with pytest.raises(APIError) as refused:
            runner.fail_stale_run(seeded_db, run.id)

        assert refused.value.status_code == 409
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.RUNNING

    def test_a_plan_awaiting_a_decision_is_cancelled_not_failed(
        self, seeded_db, source, cluster, records
    ) -> None:
        run = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, run, source, cluster, records)
        run.heartbeat_at = _long_ago()
        seeded_db.commit()

        with pytest.raises(APIError):
            runner.fail_stale_run(seeded_db, run.id)
        runner.cancel_run(seeded_db, run.id)

        assert run.status is ImportRunStatus.CANCELLED
        assert runner.in_flight_run(seeded_db, source.key) is None

    def test_a_run_that_is_not_a_plan_cannot_be_cancelled(self, seeded_db, source) -> None:
        run = runner.open_run(seeded_db, source)

        with pytest.raises(APIError) as refused:
            runner.cancel_run(seeded_db, run.id)

        assert refused.value.status_code == 409

    def test_cancelling_a_run_that_does_not_exist_is_a_404(self, seeded_db) -> None:
        with pytest.raises(APIError) as missing:
            runner.cancel_run(seeded_db, 987654)

        assert missing.value.status_code == 404

    def test_a_run_failed_while_it_was_planning_is_not_resurrected(
        self, seeded_db, source, cluster, records
    ) -> None:
        # The sequence recovery has to survive: an admin declares a slow run dead, a second run
        # takes the source — and *then* the first worker finishes planning. Landing it on PLANNED
        # would either collide with the second run's lock or leave two plans for one source.
        run = runner.open_run(seeded_db, source)
        run.heartbeat_at = _long_ago()
        seeded_db.commit()
        runner.fail_stale_run(seeded_db, run.id)
        second = runner.open_run(seeded_db, source)

        assert runner.plan_into_run(seeded_db, run, source, cluster, records) is None
        assert run.status is ImportRunStatus.FAILED
        assert runner.item_rows(seeded_db, run) == []
        assert runner.in_flight_run(seeded_db, source.key).id == second.id

    def test_a_run_failed_while_it_was_applying_is_not_resurrected(
        self, seeded_db, source, cluster, records, monkeypatch
    ) -> None:
        # The mirror of the test above, on the harder half: `apply_run`'s entry guard takes a row
        # lock, and its own `APPLYING` commit releases it again. An admin may then fail this run as
        # stale — `APPLYING` is recoverable by design — and a second run may take the source, while
        # this one is still working. Landing it on `DONE` would stamp success over that failure and
        # leave the admin's `error` text sitting beside it.
        run = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, run, source, cluster, records)
        second: list[ImportRun] = []
        applied = {"applied": 1, "stale": 0, "failed": 0}

        def ended_underneath(session, *args, **kwargs) -> dict:
            run.heartbeat_at = _long_ago()
            session.commit()
            runner.fail_stale_run(session, run.id)
            second.append(runner.open_run(session, source))
            return applied

        monkeypatch.setattr(runner, "apply_document", ended_underneath)
        outcome = runner.apply_run(seeded_db, run, source, cluster)

        assert run.status is ImportRunStatus.FAILED
        assert "admin" in run.error
        # The source belongs to the second run, and this call reported what it did regardless: the
        # records it merged are committed, whatever the row it can no longer write says.
        assert runner.in_flight_run(seeded_db, source.key).id == second[0].id
        assert outcome == applied

    def test_a_cancelled_plan_cannot_be_applied(self, seeded_db, source, cluster, records) -> None:
        run = runner.open_run(seeded_db, source)
        runner.plan_into_run(seeded_db, run, source, cluster, records)
        runner.cancel_run(seeded_db, run.id)

        with pytest.raises(APIError) as refused:
            runner.apply_run(seeded_db, run, source, cluster)

        assert refused.value.status_code == 409
        # Refused, not failed: the run is fine, it is the request that is out of date.
        assert run.status is ImportRunStatus.CANCELLED
        assert imported_points(seeded_db) == []


class TestTheWorker:
    def test_only_ids_cross_the_thread_boundary(self, seeded_db, source) -> None:
        # A `Session` is not thread-safe and the request's is closed by the time the worker runs;
        # handing over anything but ids is how that stops being obvious.
        handed: list[tuple] = []

        run = runner.start_run(seeded_db, source, spawn=lambda *args: handed.append(args))

        assert handed == [(run.id, source.key)]
        assert all(isinstance(value, int | str) for value in handed[0])
        assert run.status is ImportRunStatus.RUNNING

    def test_a_worker_failure_becomes_a_failed_run(
        self, seeded_db, source, monkeypatch, worker_session
    ) -> None:
        run = runner.open_run(seeded_db, source)
        monkeypatch.setattr(
            source.__class__, "fetch", lambda self: (_ for _ in ()).throw(IngestError("feed down"))
        )

        runner.plan_in_background(run.id, source.key)

        assert run.status is ImportRunStatus.FAILED
        assert "feed down" in run.error
        assert runner.in_flight_run(seeded_db, source.key) is None

    def test_a_run_cancelled_before_the_thread_starts_is_left_alone(
        self, seeded_db, source, cluster, records, worker_session
    ) -> None:
        run = runner.open_run(seeded_db, source)
        run.status = ImportRunStatus.CANCELLED
        seeded_db.commit()

        runner.plan_in_background(run.id, source.key)

        assert run.status is ImportRunStatus.CANCELLED
        assert runner.item_rows(seeded_db, run) == []


@pytest.fixture
def worker_session(monkeypatch: pytest.MonkeyPatch, seeded_db: Session):
    """Run the worker body against the test transaction instead of its own connection.

    The thread's real `session_scope()` opens a committing connection of its own, which by
    construction cannot see a fixture's uncommitted seed — so the *plumbing* (thread, own session,
    heartbeat) is verified live against the dev database, and what is pinned here is the body's
    behaviour: a failure becomes a FAILED row, a cancelled run is not planned over.
    """

    @contextmanager
    def scope():
        try:
            yield seeded_db
            seeded_db.commit()
        except Exception:
            seeded_db.rollback()
            raise

    monkeypatch.setattr(runner, "session_scope", scope)


def _failing_on(nth: int):
    """`merge.apply_action`, but the *nth* record of the run cannot be merged."""
    real = ingest_run.apply_action
    seen = 0

    def apply_action(session, action, **kwargs):
        nonlocal seen
        seen += 1
        if seen == nth:
            raise IngestError(f"record {nth} is cursed")
        return real(session, action, **kwargs)

    return apply_action


def _long_ago() -> datetime.datetime:
    """Older than any plausible `INGEST_RUN_STALE_SECONDS`, in the naive UTC the columns use."""
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - datetime.timedelta(days=1)
