"""The console's Imports tab — the review that stands between a feed and the map.

What these tests defend is the promise the importer
rests on: **nothing reaches the map that an admin did not see first**, and the two kinds of item a
machine must not decide (a proposed removal, an ambiguous identity) reach it one at a time.

The feed is the committed capture sliced to six records, like `test_ingest_runs.py` — a review
screen does not behave differently at 510. The **worker thread is never started** here: the suite
owns the background path, so these tests plan through `runner.plan_into_run` and drive the console
from `PLANNED` onwards, which is exactly the request boundary the console adds.

Harness notes, as in `test_panel_users.py`: `TestClient` sends no `Origin`, which the panel's
same-origin check treats as a failure, so every unsafe request passes `_origin()`; and
`follow_redirects=False` throughout, because the 303 is usually the answer being tested.
"""

import copy
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.core.passwords import hash_password
from app.db.models import (
    Cluster,
    ImportItemDecision,
    ImportItemStatus,
    ImportRun,
    ImportRunItem,
    ImportRunStatus,
    SuggestionType,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointSource,
)
from app.db.seed import CLUSTER_NAME
from app.db.suggestions import submit_suggestion
from app.ingest import runner
from app.ingest.accounts import importer_account
from app.ingest.merge import ActionKind
from app.ingest.plan import MAX_CHANGED_SHARE, PlanItem, anomalies
from app.ingest.sources import get_source
from app.panel import IMPORTS_PATH, PANEL_PREFIX
from app.panel.csrf import CSRF_COOKIE
from app.panel.session import SESSION_COOKIE, mint_session_token
from app.schemas.suggestions import SuggestRequest

FIXTURE = Path(__file__).parent / "fixtures" / "berlin_toilets_wfs.json"
SEARCH_URL = "/api/v1/utilities/search"
SLICE = 6
PASSWORD = "panel-imports-test-password"


# --------------------------------------------------------------------------------------
# Harness
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def capture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def source():
    """The **registered** adapter, because that is what the routes look up by key."""
    return get_source("berlin_toilets")


def _payload(capture: dict, features: list[dict]) -> dict:
    """A feed carrying exactly these features, with its counters rewritten to match — a feed whose
    counters disagree with its contents is a truncated feed, which `wfs.normalize` refuses."""
    return {
        **{key: value for key, value in capture.items() if key != "features"},
        "features": features,
        "numberMatched": len(features),
        "numberReturned": len(features),
        "totalFeatures": len(features),
    }


@pytest.fixture
def feed(capture: dict):
    """A well-formed slice of the capture; `drop` removes records to provoke a removal."""

    def build(count: int = SLICE, *, drop: int = 0) -> dict:
        return _payload(capture, copy.deepcopy(capture["features"][: count - drop]))

    return build


def _two_facilities_at_one_address(capture: dict) -> list[dict]:
    """Two records sharing a natural key but not a content hash — a second place at one address.

    ⚠️ Fabricated, and it has to be: Berlin's own such pairs (a Berliner Toilette and a pissoir at
    Trakehner Allee, and the same again at S-Bhf. Olympiastadion) do not collide, because
    `symbol` joined the key. The rule outlives the feed that taught it, so the collision is built
    by hand — same `standort` and same `symbol`, a different price.
    """
    first = copy.deepcopy(capture["features"][0])
    second = copy.deepcopy(first)
    second["id"] = "toiletten.90001"
    second["properties"] = {**second["properties"], "fid": 90001, "nutzungsentgelt": 1.5}
    return [first, second]


@pytest.fixture
def cluster(seeded_db: Session) -> Cluster:
    return seeded_db.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))


@pytest.fixture
def admin(seeded_db: Session) -> User:
    return _make_user(seeded_db, UserRole.ADMIN)


@pytest.fixture
def signed_in(client: TestClient, admin: User) -> str:
    return _sign_in(client, admin)


def _make_user(db: Session, role: UserRole) -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        username=uuid.uuid4().hex[:12],
        role=role,
        password_hash=hash_password(PASSWORD),
    )
    db.add(user)
    db.flush()
    return user


def _origin(client: TestClient) -> dict[str, str]:
    return {"Origin": str(client.base_url)}


def _sign_in(client: TestClient, user: User) -> str:
    client.get(f"{PANEL_PREFIX}/login")
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    client.cookies.set(SESSION_COOKIE, mint_session_token(user), path=PANEL_PREFIX)
    return token


def _post(client: TestClient, url: str, csrf: str, **data: str):
    return client.post(
        url, data={**data, "_csrf": csrf}, headers=_origin(client), follow_redirects=False
    )


def plan(db: Session, source, cluster: Cluster, payload: dict) -> ImportRun:
    """A run sitting at `PLANNED`, the state the console takes over from."""
    run = runner.open_run(db, source)
    runner.plan_into_run(db, run, source, cluster, source.normalize(payload))
    return run


def apply_all(
    client: TestClient, csrf: str, db: Session, run: ImportRun, *, confirmed: bool = True
):
    """Press Apply until the run stops asking for more — the chunk loop, without a browser."""
    url = f"{IMPORTS_PATH}/runs/{run.id}/apply"
    response = _post(client, url, csrf, **({"confirm": "1"} if confirmed else {}))
    for _ in range(50):  # a bound, so a loop that never ends fails instead of hanging
        db.expire_all()
        if db.get(ImportRun, run.id).status is not ImportRunStatus.APPLYING:
            break
        response = _post(client, url, csrf)
    return response


def imported_points(db: Session) -> list[UtilityPoint]:
    """Only the imported ones — the seed's 24 points share the map."""
    return list(
        db.scalars(
            select(UtilityPoint)
            .join(UtilityPointSource, UtilityPointSource.utility_point_id == UtilityPoint.id)
            .order_by(UtilityPoint.id)
        ).all()
    )


def items_by_action(db: Session, run: ImportRun, action: ActionKind) -> list:
    return [row for row in runner.item_rows(db, run) if row.action == action.value]


def search_names(client: TestClient) -> set[str]:
    features = client.post(SEARCH_URL, json={}).json()["features"]
    return {feature["properties"]["name"] for feature in features}


# --------------------------------------------------------------------------------------
# Access: the tab is ADMIN-only
# --------------------------------------------------------------------------------------


def test_a_moderator_cannot_reach_the_import_screens(client: TestClient, seeded_db: Session):
    _sign_in(client, _make_user(seeded_db, UserRole.MODERATOR))

    for path in (IMPORTS_PATH, f"{IMPORTS_PATH}/runs/1"):
        assert client.get(path, follow_redirects=False).status_code == 403


def test_a_moderator_is_not_offered_the_imports_link(client: TestClient, seeded_db: Session):
    _sign_in(client, _make_user(seeded_db, UserRole.MODERATOR))

    assert IMPORTS_PATH not in client.get(f"{PANEL_PREFIX}/").text


def test_every_import_route_refuses_a_moderator(client: TestClient, seeded_db: Session):
    """The whole router, walked: the ADMIN floor is on every route, not on the ones remembered.

    Asserted behaviourally and with a valid CSRF token, so the only refusal left to observe is the
    role check — the navigation hiding the tab is decoration, not a control.
    """
    from app.panel import imports as imports_routes

    csrf = _sign_in(client, _make_user(seeded_db, UserRole.MODERATOR))
    checked = 0
    for route in imports_routes.router.routes:
        path = (
            route.path.replace("{run_id}", "1")
            .replace("{item_id}", "1")
            .replace("{source_key}", "berlin_toilets")
        )
        for method in sorted(route.methods):
            response = client.request(
                method,
                f"{PANEL_PREFIX}{path}",
                data={"_csrf": csrf} if method != "GET" else None,
                headers=_origin(client),
                follow_redirects=False,
            )
            assert response.status_code == 403, f"{method} {path}"
            checked += 1

    assert checked >= 8, "the walk found too few routes — it is not testing anything"


def test_an_unsafe_import_request_needs_its_csrf_token(
    client: TestClient, seeded_db: Session, admin: User
):
    _sign_in(client, admin)

    refused = client.post(
        f"{IMPORTS_PATH}/berlin_toilets/sync", headers=_origin(client), follow_redirects=False
    )
    assert refused.status_code == 403


# --------------------------------------------------------------------------------------
# The source list and starting a run
# --------------------------------------------------------------------------------------


def test_the_source_list_shows_every_registered_adapter(
    client: TestClient, seeded_db: Session, signed_in: str, source
):
    page = client.get(IMPORTS_PATH).text

    assert source.display_name in page
    assert source.licence in page
    assert "never imported" in page


def test_sync_starts_a_run_and_goes_to_watch_it(
    client: TestClient, seeded_db: Session, signed_in: str, source, monkeypatch
):
    # The worker is the runner's; what the console adds is the button, the row it opens and where it
    # sends you.
    started: list[tuple] = []
    monkeypatch.setattr(runner, "_spawn", lambda run_id, key: started.append((run_id, key)))

    response = _post(client, f"{IMPORTS_PATH}/{source.key}/sync", signed_in)

    run = runner.in_flight_run(seeded_db, source.key)
    assert run is not None
    assert run.created_by is not None
    assert started == [(run.id, source.key)]
    assert response.status_code == 303
    assert response.headers["location"] == f"{IMPORTS_PATH}/runs/{run.id}"


def test_a_second_sync_of_one_source_is_refused(
    client: TestClient, seeded_db: Session, signed_in: str, source, monkeypatch
):
    """Two admins, two containers, one source — the 409 is `start_run`'s and it is shown, not
    swallowed into a friendly no-op."""
    monkeypatch.setattr(runner, "_spawn", lambda run_id, key: None)
    _post(client, f"{IMPORTS_PATH}/{source.key}/sync", signed_in)

    refused = _post(client, f"{IMPORTS_PATH}/{source.key}/sync", signed_in)

    assert refused.status_code == 409
    assert "already in flight" in refused.text


def test_an_unknown_source_is_a_404(client: TestClient, seeded_db: Session, signed_in: str):
    assert _post(client, f"{IMPORTS_PATH}/no_such_feed/sync", signed_in).status_code == 404


def test_a_missing_run_is_a_404(client: TestClient, seeded_db: Session, signed_in: str):
    assert client.get(f"{IMPORTS_PATH}/runs/9999", follow_redirects=False).status_code == 404


# --------------------------------------------------------------------------------------
# Sync, see the summary, approve, and the points reach search
# --------------------------------------------------------------------------------------


class TestReviewThenApply:
    def test_a_plan_is_summarized_before_anything_is_written(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        run = plan(seeded_db, source, cluster, feed())

        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text

        assert f"{SLICE} create" in page
        assert "Planned, nothing written yet" in page
        assert not imported_points(seeded_db)  # the whole point of the screen

    def test_approving_the_plan_puts_the_points_on_the_map(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        run = plan(seeded_db, source, cluster, feed())
        before = search_names(client)

        apply_all(client, signed_in, seeded_db, run)

        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.DONE
        created = imported_points(seeded_db)
        assert len(created) == SLICE
        # They come back from the read path the app uses.
        assert search_names(client) - before == {point.name for point in created}

    def test_an_anomalous_run_demands_a_second_confirm(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        """The circuit breaker, demoted to a warning: a first import changes 100% of the feed, so
        the first press writes nothing and explains itself."""
        run = plan(seeded_db, source, cluster, feed())

        warned = _post(client, f"{IMPORTS_PATH}/runs/{run.id}/apply", signed_in)

        assert warned.status_code == 200
        assert "This run looks unusual" in warned.text
        assert "every record is new" in warned.text
        assert not imported_points(seeded_db)
        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.PLANNED

        confirmed = _post(client, f"{IMPORTS_PATH}/runs/{run.id}/apply", signed_in, confirm="1")

        assert confirmed.status_code == 303
        assert len(imported_points(seeded_db)) == SLICE

    def test_unchanged_places_are_not_counted_as_changes(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        first = plan(seeded_db, source, cluster, feed())
        assert f"Apply {SLICE} changes" in client.get(f"{IMPORTS_PATH}/runs/{first.id}").text
        apply_all(client, signed_in, seeded_db, first)

        again = plan(seeded_db, source, cluster, feed())

        assert "Apply 0 changes" in client.get(f"{IMPORTS_PATH}/runs/{again.id}").text

    def test_a_discarded_plan_frees_its_source(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        run = plan(seeded_db, source, cluster, feed())

        assert _post(client, f"{IMPORTS_PATH}/runs/{run.id}/cancel", signed_in).status_code == 303

        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.CANCELLED
        assert not imported_points(seeded_db)
        assert runner.in_flight_run(seeded_db, source.key) is None

    def test_a_stale_run_can_be_failed_from_the_console(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster
    ):
        """A run whose task was killed holds its source forever."""
        run = runner.open_run(seeded_db, source)
        run.heartbeat_at = _long_ago(seeded_db)
        seeded_db.commit()

        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text
        assert "free the source" in page

        assert (
            _post(client, f"{IMPORTS_PATH}/runs/{run.id}/fail-stale", signed_in).status_code == 303
        )
        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.FAILED
        assert runner.in_flight_run(seeded_db, source.key) is None

    def test_a_beating_run_offers_no_recovery_button(
        self, client: TestClient, seeded_db: Session, signed_in: str, source
    ):
        run = runner.open_run(seeded_db, source)

        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text

        assert "free the source" not in page
        assert "quiet for" not in page
        with pytest.raises(APIError) as refused:
            runner.fail_stale_run(seeded_db, run.id)
        assert refused.value.status_code == 409

    def test_a_quiet_run_says_how_long_before_anything_can_be_done_about_it(
        self, client: TestClient, seeded_db: Session, signed_in: str, source
    ):
        """The gap between noticing and being allowed to act is the whole point of the age.

        A worker beats every `INGEST_HEARTBEAT_ITEMS` records, so a healthy run reads ~0 throughout
        and a climbing number is the earliest sign the task behind it is gone. Without it the page
        is identical for a dead worker and a slow one until the recovery button appears — which is
        how a killed run reads as "hanging".
        """
        from app.core.config import get_settings

        run = runner.open_run(seeded_db, source)
        quiet = get_settings().ingest_run_stale_seconds // 2
        run.heartbeat_at = _seconds_ago(seeded_db, quiet)
        seeded_db.commit()

        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text

        assert f"quiet for {quiet}s" in page
        # Said, but not yet actionable: forcing a run that is merely slow is the failure the
        # threshold prevents, so the button stays away until the age crosses it.
        assert "free the source" not in page
        with pytest.raises(APIError) as refused:
            runner.fail_stale_run(seeded_db, run.id)
        assert refused.value.status_code == 409

    def test_a_finished_run_reports_no_age(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        """`heartbeat_age` is `None` off the live statuses — a plan waiting for a human is not
        quiet, it is finished, and a number climbing beside it would read as a fault."""
        run = plan(seeded_db, source, cluster, feed())
        run.heartbeat_at = _long_ago(seeded_db)
        seeded_db.commit()

        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text

        assert "quiet for" not in page
        assert "free the source" not in page


# --------------------------------------------------------------------------------------
# Proposed removals: never implicit, never in bulk (rule 5)
# --------------------------------------------------------------------------------------


class TestRemovals:
    @pytest.fixture
    def removal_run(self, client, signed_in, seeded_db, source, cluster, feed):
        """A second run over a feed that has stopped publishing one of its records."""
        first = plan(seeded_db, source, cluster, feed())
        apply_all(client, signed_in, seeded_db, first)
        run = plan(seeded_db, source, cluster, feed(drop=1))
        assert run.counts["remove"] == 1
        return run

    def test_an_undecided_removal_does_not_happen(
        self, client: TestClient, seeded_db: Session, signed_in: str, removal_run
    ):
        item = items_by_action(seeded_db, removal_run, ActionKind.REMOVE)[0]
        target = item.target_point_id

        apply_all(client, signed_in, seeded_db, removal_run)

        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, removal_run.id).status is ImportRunStatus.DONE
        assert seeded_db.get(UtilityPoint, target).is_active is True
        # Honest, and what the decision buttons look for: nobody answered, so nothing happened.
        assert seeded_db.get(ImportRunItem, item.id).status is ImportItemStatus.PLANNED

    def test_an_approved_removal_removes_the_point_and_keeps_the_ledger_row(
        self, client: TestClient, seeded_db: Session, signed_in: str, removal_run
    ):
        item = items_by_action(seeded_db, removal_run, ActionKind.REMOVE)[0]
        target = item.target_point_id

        decided = _decide(client, signed_in, removal_run, item, "APPROVED")
        assert decided.status_code == 303
        apply_all(client, signed_in, seeded_db, removal_run)

        seeded_db.expire_all()
        assert seeded_db.get(UtilityPoint, target).is_active is False
        assert seeded_db.get(ImportRunItem, item.id).status is ImportItemStatus.APPLIED
        # ⚠️ The row is what makes the removal stick: the next run recognizes the place and plans
        # a skip instead of re-creating what an admin just removed.
        assert seeded_db.scalar(
            select(UtilityPointSource).where(UtilityPointSource.utility_point_id == target)
        )

    def test_a_dismissed_removal_leaves_the_point_alone(
        self, client: TestClient, seeded_db: Session, signed_in: str, removal_run
    ):
        item = items_by_action(seeded_db, removal_run, ActionKind.REMOVE)[0]
        target = item.target_point_id

        _decide(client, signed_in, removal_run, item, "REJECTED")

        seeded_db.expire_all()
        row = seeded_db.get(ImportRunItem, item.id)
        assert row.status is ImportItemStatus.SKIPPED
        assert row.decision is ImportItemDecision.REJECTED
        assert seeded_db.get(UtilityPoint, target).is_active is True

    def test_a_removal_whose_point_is_already_gone_fails_alone(
        self, client: TestClient, seeded_db: Session, signed_in: str, removal_run
    ):
        """⚠️ A stale plan: the decision was taken against a plan, and a
        moderator removed the point in the meantime. That item fails; its neighbours do not."""
        item = items_by_action(seeded_db, removal_run, ActionKind.REMOVE)[0]
        _decide(client, signed_in, removal_run, item, "APPROVED")
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.DELETE_POINT, target_point_id=item.target_point_id
            ),
            user=importer_account(seeded_db),
        )

        apply_all(client, signed_in, seeded_db, removal_run)

        seeded_db.expire_all()
        rows = runner.item_rows(seeded_db, removal_run)
        failed = [row for row in rows if row.status is ImportItemStatus.FAILED]
        assert [row.id for row in failed] == [item.id]
        assert all(row.status is ImportItemStatus.SKIPPED for row in rows if row.action == "skip")
        assert seeded_db.get(ImportRun, removal_run.id).status is ImportRunStatus.DONE


# --------------------------------------------------------------------------------------
# Conflicts: an identity question, with three answers
# --------------------------------------------------------------------------------------


class TestConflicts:
    @pytest.fixture
    def conflict_run(self, seeded_db, source, cluster, feed):
        """A hand-made point on top of a record: a high score onto data nobody imported is a
        conflict, never an adoption."""
        record = source.normalize(feed(1))[0]
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.CREATE_POINT,
                suggested_data=record.payload.model_copy(update={"cluster_id": cluster.id}),
            ),
            user=importer_account(seeded_db),
        )
        run = plan(seeded_db, source, cluster, feed(1))
        assert run.counts["conflict"] == 1
        return run

    def test_a_conflict_is_shown_with_its_candidates(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        page = client.get(f"{IMPORTS_PATH}/runs/{conflict_run.id}").text

        assert "Weighed against" in page
        assert "never imported" in page
        assert "Same place — link it" in page
        assert "Different place — create it" in page

    def test_linking_a_conflict_to_a_candidate_adopts_it_without_editing_it(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        """The answer that resolves an identity question: the point keeps its data and the ledger
        row makes the *next* run diff against this snapshot."""
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]
        candidate = PlanItem.model_validate(item.item).candidates[0]
        point = seeded_db.get(UtilityPoint, candidate.point_id)
        before = (point.name, point.updated_at)

        _decide(client, signed_in, conflict_run, item, "APPROVED", point_id=str(candidate.point_id))
        apply_all(client, signed_in, seeded_db, conflict_run)

        seeded_db.expire_all()
        ledger = seeded_db.scalar(
            select(UtilityPointSource).where(
                UtilityPointSource.utility_point_id == candidate.point_id
            )
        )
        assert ledger is not None
        assert ledger.natural_key == item.natural_key
        point = seeded_db.get(UtilityPoint, candidate.point_id)
        assert (point.name, point.updated_at) == before  # identified, not merged
        assert len(imported_points(seeded_db)) == 1  # no second point was created

    def test_a_place_of_another_dataset_cannot_be_linked(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        """Linking copies nothing, so the second dataset's details would be lost."""
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]
        point_id = PlanItem.model_validate(item.item).candidates[0].point_id
        # The other dataset brings the place in while this plan waits for its review.
        seeded_db.add(
            UtilityPointSource(
                utility_point_id=point_id,
                source="berlin_cool_rooms",
                external_id="1",
                natural_key="other",
                content_hash="other",
                snapshot={},
            )
        )
        seeded_db.commit()

        page = client.get(f"{IMPORTS_PATH}/runs/{conflict_run.id}").text
        assert "Same place — link it" not in page
        assert "Different place — create it" in page
        assert "imported from another dataset (berlin_cool_rooms)" in page

        refused = _decide(client, signed_in, conflict_run, item, "APPROVED", point_id=str(point_id))
        assert refused.status_code == 400

        assert _decide(client, signed_in, conflict_run, item, "APPROVED").status_code == 303
        apply_all(client, signed_in, seeded_db, conflict_run)
        seeded_db.expire_all()
        rows = seeded_db.scalars(select(UtilityPointSource)).all()
        assert len({row.utility_point_id for row in rows}) == len(rows) == 2

    def test_a_conflict_approved_as_a_new_place_is_created(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]

        _decide(client, signed_in, conflict_run, item, "APPROVED")
        apply_all(client, signed_in, seeded_db, conflict_run)

        seeded_db.expire_all()
        assert seeded_db.get(ImportRunItem, item.id).status is ImportItemStatus.APPLIED
        assert len(imported_points(seeded_db)) == 1

    def test_a_twin_under_one_key_cannot_be_created_however_it_is_asked(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, capture
    ):
        """⚠️ A second facility the feed gives one key is refused, and refused in both places.

        Creating it would succeed and then be unrecoverable: two ledger rows ~4 m apart under one
        key make tier 2 answer AMBIGUOUS for **both** records for ever, so neither point takes a
        feed edit again and no later decision repairs it. The record waits for an adapter that
        separates the two (`berlin_toilets` keys on `symbol`) instead.

        ⚠️ Note what is *not* refused: the hashes differ, so this is not `feed_duplicate` and the
        reviewer is told why rather than being told there is nothing to create.
        """
        pair = _payload(capture, _two_facilities_at_one_address(capture))
        run = plan(seeded_db, source, cluster, pair)
        assert run.counts["conflict"] == 1
        item = items_by_action(seeded_db, run, ActionKind.CONFLICT)[0]
        stored = PlanItem.model_validate(item.item)
        assert (stored.feed_duplicate, stored.key_taken) == (False, True)

        refused = _decide(client, signed_in, run, item, "APPROVED")

        assert refused.status_code == 400
        assert "could never be told apart" in refused.text
        # The console asks the same question off the same stored fields, so the button is not
        # offered either — and the item is still there to dismiss.
        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text
        assert "Different place — create it" not in page
        assert "Dismiss" in page
        assert len(imported_points(seeded_db)) == 0

    def test_a_conflict_whose_key_is_free_keeps_the_button(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        """⚠️ The refusal above is about the **key**, not about conflicts. A record scored against
        a point nobody imported owns its key outright, so creating it is exactly the right answer
        and the console still offers it — the common case the tab exists for."""
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]
        assert PlanItem.model_validate(item.item).key_taken is False

        page = client.get(f"{IMPORTS_PATH}/runs/{conflict_run.id}").text

        assert "Different place — create it" in page

    def test_a_place_the_feed_merely_repeats_cannot_be_created(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, capture
    ):
        """The other half of the same question: an identical record under a moved `fid` is the feed
        listing one place twice. The first copy is already planned, so there is nothing to create —
        and `content_hash` excludes `external_id`, which is what makes the two cases separable."""
        original = capture["features"][0]
        twin = copy.deepcopy(original)
        twin["id"], twin["properties"] = "toiletten.90001", {**twin["properties"], "fid": 90001}
        run = plan(seeded_db, source, cluster, _payload(capture, [original, twin]))
        item = items_by_action(seeded_db, run, ActionKind.CONFLICT)[0]
        assert PlanItem.model_validate(item.item).feed_duplicate is True

        refused = _decide(client, signed_in, run, item, "APPROVED")

        assert refused.status_code == 400
        assert "listing one place twice" in refused.text
        page = client.get(f"{IMPORTS_PATH}/runs/{run.id}").text
        assert "Different place — create it" not in page  # and the console does not offer it

    def test_a_dismissed_conflict_writes_nothing(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]

        _decide(client, signed_in, conflict_run, item, "REJECTED")
        apply_all(client, signed_in, seeded_db, conflict_run)

        seeded_db.expire_all()
        assert seeded_db.get(ImportRunItem, item.id).status is ImportItemStatus.SKIPPED
        assert not imported_points(seeded_db)

    def test_a_point_that_is_not_a_candidate_is_refused(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        """⚠️ The radio group is the UI; this is the control. A hand-made request must not be able
        to bind an imported identity onto an arbitrary point."""
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]
        weighed = {c.point_id for c in PlanItem.model_validate(item.item).candidates}
        elsewhere = seeded_db.scalar(
            select(UtilityPoint.id).where(UtilityPoint.id.notin_(weighed)).order_by(UtilityPoint.id)
        )

        refused = _decide(
            client, signed_in, conflict_run, item, "APPROVED", point_id=str(elsewhere)
        )

        assert refused.status_code == 400
        # Autoescaped, so the apostrophe in the message is not matched literally.
        assert "not one of this record" in refused.text

    def test_a_decision_on_a_finished_run_is_refused(
        self, client: TestClient, seeded_db: Session, signed_in: str, conflict_run
    ):
        item = items_by_action(seeded_db, conflict_run, ActionKind.CONFLICT)[0]
        apply_all(client, signed_in, seeded_db, conflict_run)

        refused = _decide(client, signed_in, conflict_run, item, "APPROVED")

        assert refused.status_code == 409
        assert "not a plan awaiting decisions" in refused.text

    def test_a_create_item_is_not_a_decision_to_take(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        run = plan(seeded_db, source, cluster, feed())
        item = items_by_action(seeded_db, run, ActionKind.CREATE)[0]

        refused = _decide(client, signed_in, run, item, "APPROVED")

        assert refused.status_code == 400


# --------------------------------------------------------------------------------------
# The chunked apply
# --------------------------------------------------------------------------------------


class TestAttentionList:
    @pytest.fixture
    def mixed_run(self, client, signed_in, seeded_db, source, cluster, capture, feed):
        """A run holding one of each kind the attention list gathers: a conflict and a removal."""
        apply_all(client, signed_in, seeded_db, plan(seeded_db, source, cluster, feed(1)))
        # The second record alone: the first is no longer published (a removal) and this one is
        # new to the feed — with a hand-made point already sitting on it (a conflict, never an
        # adoption, since nobody imported that point).
        later = _payload(capture, copy.deepcopy(capture["features"][1:2]))
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.CREATE_POINT,
                suggested_data=source.normalize(later)[0].payload.model_copy(
                    update={"cluster_id": cluster.id}
                ),
            ),
            user=importer_account(seeded_db),
        )
        run = plan(seeded_db, source, cluster, later)
        assert (run.counts["conflict"], run.counts["remove"]) == (1, 1)
        return run

    def test_the_attention_list_pages_over_both_kinds(
        self, client: TestClient, seeded_db: Session, signed_in: str, mixed_run, monkeypatch
    ):
        """⚠️ Paged over the **concatenation**, not per action. With a page that holds one item the
        removal is on page 2 — the regression this pins is the conflicts filling the page and the
        removals being dropped off the end of it, undecidable because they are unreachable.
        """
        from app.panel import imports as imports_routes

        monkeypatch.setattr(imports_routes, "_PAGE_SIZE", 1)
        conflict = items_by_action(seeded_db, mixed_run, ActionKind.CONFLICT)[0]
        removal = items_by_action(seeded_db, mixed_run, ActionKind.REMOVE)[0]

        first = client.get(f"{IMPORTS_PATH}/runs/{mixed_run.id}").text
        second = client.get(f"{IMPORTS_PATH}/runs/{mixed_run.id}?page=2").text

        assert "Page 1 of 2 · 2 items" in first
        assert f"/items/{conflict.id}/decision" in first
        assert f"/items/{removal.id}/decision" not in first
        assert f"/items/{removal.id}/decision" in second
        assert "Remove the point" in second

    def test_both_kinds_share_one_page_when_they_fit(
        self, client: TestClient, seeded_db: Session, signed_in: str, mixed_run
    ):
        """The usual shape, and why the list is not paged per action: a handful of decisions, all
        of them on one screen."""
        page = client.get(f"{IMPORTS_PATH}/runs/{mixed_run.id}").text
        conflict = items_by_action(seeded_db, mixed_run, ActionKind.CONFLICT)[0]
        removal = items_by_action(seeded_db, mixed_run, ActionKind.REMOVE)[0]

        assert "2 items in this list." in page
        assert f"/items/{conflict.id}/decision" in page
        assert f"/items/{removal.id}/decision" in page


class TestChunkedApply:
    def test_a_chunk_leaves_the_run_applying_until_the_last_one(
        self, seeded_db: Session, source, cluster, feed
    ):
        run = plan(seeded_db, source, cluster, feed())

        first = runner.apply_run(seeded_db, run, source, cluster, limit=2)

        assert first["applied"] == 2
        assert run.status is ImportRunStatus.APPLYING
        assert len(runner.pending_apply_indexes(runner.item_rows(seeded_db, run))) == SLICE - 2

        while run.status is ImportRunStatus.APPLYING:
            runner.apply_run(seeded_db, run, source, cluster, limit=2)

        assert run.status is ImportRunStatus.DONE
        assert len(imported_points(seeded_db)) == SLICE

    def test_a_window_decides_what_the_whole_plan_would_have_decided(
        self, seeded_db: Session, source, cluster, feed
    ):
        """⚠️ The trap `only` exists to avoid: every guard in `matching.RunState` is about pairs of
        records across a feed, so a window that also narrowed the state would re-decide items and
        count good ones stale. Berlin's slice includes places metres apart, which is exactly what
        those guards arbitrate."""
        run = plan(seeded_db, source, cluster, feed())

        totals = {"applied": 0, "stale": 0, "failed": 0}
        while run.status in (ImportRunStatus.PLANNED, ImportRunStatus.APPLYING):
            outcome = runner.apply_run(seeded_db, run, source, cluster, limit=1)
            for key, value in outcome.items():
                totals[key] += value

        assert totals == {"applied": SLICE, "stale": 0, "failed": 0}

    def test_the_apply_loop_reports_progress_and_stops_itself(
        self,
        client: TestClient,
        seeded_db: Session,
        signed_in: str,
        source,
        cluster,
        feed,
        monkeypatch,
    ):
        """The HTMX half: while work remains the fragment carries the trigger for the next chunk,
        and the response that finishes the run carries none."""
        monkeypatch.setattr("app.panel.imports.get_settings", lambda: _settings_with_chunk(2))
        run = plan(seeded_db, source, cluster, feed())
        url = f"{IMPORTS_PATH}/runs/{run.id}/apply"

        first = client.post(
            url,
            data={"_csrf": signed_in, "confirm": "1"},
            headers={**_origin(client), "HX-Request": "true"},
            follow_redirects=False,
        )

        assert first.status_code == 200
        assert 'hx-post="' in first.text
        assert "Applying" in first.text

        response = first
        for _ in range(50):
            if "hx-post=" not in response.text:
                break
            response = client.post(
                url,
                data={"_csrf": signed_in},
                headers={**_origin(client), "HX-Request": "true"},
                follow_redirects=False,
            )

        # The last chunk answers `HX-Redirect`, which hands the browser back to the full page.
        assert response.status_code == 204
        assert response.headers["HX-Redirect"] == f"{IMPORTS_PATH}/runs/{run.id}"
        seeded_db.expire_all()
        assert seeded_db.get(ImportRun, run.id).status is ImportRunStatus.DONE
        assert len(imported_points(seeded_db)) == SLICE

    def test_polling_a_planning_run_hands_over_once_it_is_planned(
        self, client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
    ):
        run = runner.open_run(seeded_db, source)

        polling = client.get(f"{IMPORTS_PATH}/runs/{run.id}/progress", follow_redirects=False)
        assert polling.status_code == 200
        assert 'hx-get="' in polling.text

        runner.plan_into_run(seeded_db, run, source, cluster, source.normalize(feed()))
        done = client.get(f"{IMPORTS_PATH}/runs/{run.id}/progress", follow_redirects=False)

        assert done.status_code == 204
        assert done.headers["HX-Redirect"] == f"{IMPORTS_PATH}/runs/{run.id}"


# --------------------------------------------------------------------------------------
# The circuit breaker, as a unit
# --------------------------------------------------------------------------------------


class TestAnomalies:
    def test_a_quiet_run_is_not_anomalous(self):
        counts = {"create": 1, "update": 2, "skip": 500, "conflict": 0, "remove": 0}
        assert anomalies(counts, {"records": 503}) == []

    def test_a_first_import_says_so(self):
        found = anomalies({"create": 510}, {"records": 510})
        assert len(found) == 1
        assert "every record is new" in found[0]
        assert f"{MAX_CHANGED_SHARE:.0%}" in found[0]

    def test_a_feed_that_changed_too_much_is_named_in_numbers(self):
        found = anomalies({"update": 200, "remove": 10}, {"records": 500})
        assert "210 of 500 records would change" in found[0]

    def test_too_many_unidentified_records_is_its_own_warning(self):
        found = anomalies({"conflict": 60, "skip": 440}, {"records": 500})
        assert len(found) == 1
        assert "could not be identified" in found[0]

    def test_an_empty_feed_is_the_loudest_case(self):
        # Every imported place would read as a proposed removal, which is what a moved endpoint or
        # an expired licence looks like.
        assert "no records at all" in anomalies({}, {"records": 0})[0]

    def test_a_run_with_no_feed_summary_is_not_judged(self):
        assert anomalies({}, {}) == []


# --------------------------------------------------------------------------------------
# Helpers that need the app
# --------------------------------------------------------------------------------------


def _decide(
    client: TestClient,
    csrf: str,
    run: ImportRun,
    item,
    decision: str,
    *,
    point_id: str = "",
):
    return _post(
        client,
        f"{IMPORTS_PATH}/runs/{run.id}/items/{item.id}/decision",
        csrf,
        decision=decision,
        point_id=point_id,
    )


def _seconds_ago(db: Session, seconds: int):
    """A timestamp `seconds` in the past on the **database's** clock, which is the one that counts.

    `heartbeat_age` measures against `statement_timestamp()` so the answer does not depend on whose
    machine is asked — a heartbeat built from the test process's clock would drift against it.
    """
    from sqlalchemy import DateTime, cast, func

    # ⚠️ `make_interval`'s arguments positionally: SQLAlchemy's `func` renders keywords as a
    # generic function call, not as Postgres' `secs =>` named notation.
    return db.scalar(
        select(
            cast(
                func.statement_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, seconds),
                DateTime,
            )
        )
    )


def _long_ago(db: Session):
    """A heartbeat older than the staleness window."""
    from app.core.config import get_settings

    return _seconds_ago(db, get_settings().ingest_run_stale_seconds + 60)


def _settings_with_chunk(size: int):
    """The real settings with one field moved — the chunk size is the only thing under test."""
    from app.core.config import get_settings

    return get_settings().model_copy(update={"ingest_apply_chunk_items": size})


def test_adopting_a_point_another_record_owns_is_refused_at_decision_time(
    client: TestClient, seeded_db: Session, signed_in: str, source, cluster, feed
):
    """A place the source corrected twice at once — name *and* coordinate — scores into the
    ambiguous band against its own point, which is already imported **under the old key**.

    Linking it there would rewrite that ledger row's `natural_key` and strand the record that owns
    it, so the adoption is refused — ⚠️ **when the decision is taken**, not as a failed item an
    apply later: the admin is looking at the candidate list, and that is the moment to say so.
    """
    first = plan(seeded_db, source, cluster, feed(1))
    apply_all(client, signed_in, seeded_db, first)

    drifted = feed(1)
    east, north = drifted["features"][0]["geometry"]["coordinates"]
    # ~50 m of the 75 m radius: far enough to score rather than key-match, renamed enough to miss
    # the natural-key tier. The matcher calls this shape a conflict; the console has to answer it.
    drifted["features"][0]["geometry"]["coordinates"] = [east + 50, north]
    drifted["features"][0]["properties"]["standort"] += " Nordseite"

    run = plan(seeded_db, source, cluster, drifted)
    item = items_by_action(seeded_db, run, ActionKind.CONFLICT)[0]
    candidate = PlanItem.model_validate(item.item).candidates[0]
    assert candidate.imported_before is True

    refused = _decide(client, signed_in, run, item, "APPROVED", point_id=str(candidate.point_id))

    assert refused.status_code == 400
    assert "already imported from berlin_toilets" in refused.text
    seeded_db.expire_all()
    assert seeded_db.get(ImportRunItem, item.id).decision is None
