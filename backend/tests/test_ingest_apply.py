"""End to end: plan a feed against the database, apply the plan, run it again.

Every case here is a way a careless import
loses somebody's data: re-creating what a moderator removed, overwriting a contributor's correction
with a stale feed value, duplicating 510 places the day the districts re-export their ids.

The input is a **slice** of the committed capture (`tests/fixtures/berlin_toilets_wfs.json`), with
the paging counters rewritten so `wfs.normalize`'s completeness check still passes: applying is one
transaction per record, and the behaviour under test is identical at eight records and at 510.
"""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Cluster,
    SuggestionStatus,
    SuggestionType,
    UserRole,
    UtilityPoint,
    UtilityPointSource,
    UtilityPointSuggestion,
)
from app.db.seed import CLUSTER_NAME
from app.db.suggestions import submit_suggestion
from app.ingest.accounts import IMPORTER_EMAIL, importer_account
from app.ingest.berlin_fountains import BerlinFountainsSource
from app.ingest.berlin_toilets import BerlinToiletsSource
from app.ingest.keys import split_key
from app.ingest.matching import (
    AMBIGUOUS_SCORE,
    MIN_NAME_SIMILARITY,
    MatchBand,
    RunState,
    _name_similarity,
    _score,
)
from app.ingest.merge import ActionKind, adopt_point, plan_record
from app.ingest.models import NormalizedRecord
from app.ingest.plan import PlanDocument, PlanItem
from app.ingest.run import _record_planned, apply_document, plan_run, read_plan, write_plan
from app.schemas.suggestions import SuggestedData, SuggestRequest

FIXTURE = Path(__file__).parent / "fixtures" / "berlin_toilets_wfs.json"
#: The *second* feed, used only by `TestCrossFeed` — what one source does to another's points.
FOUNTAINS_FIXTURE = Path(__file__).parent / "fixtures" / "berlin_trinkwasserbrunnen_wfs.json"
SLICE = 8


@pytest.fixture(scope="module")
def raw() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def fountains_raw() -> dict:
    return json.loads(FOUNTAINS_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def source() -> BerlinToiletsSource:
    return BerlinToiletsSource()


@pytest.fixture
def feed(raw: dict) -> Callable[..., dict]:
    """A well-formed slice of the capture, optionally reshaped per test."""

    Reshape = Callable[[list[dict]], list[dict]]

    def build(
        count: int = SLICE, *, edit: Reshape | None = None, fids: list[int] | None = None
    ) -> dict:
        if fids is None:
            features = copy.deepcopy(raw["features"][:count])
        else:
            by_fid = {feature["properties"]["fid"]: feature for feature in raw["features"]}
            features = copy.deepcopy([by_fid[fid] for fid in fids])
        if edit is not None:
            features = edit(features)
        return {
            **{key: value for key, value in raw.items() if key != "features"},
            "features": features,
            # ⚠️ Rewritten together with the slice: a feed whose counters disagree with its
            # contents is refused outright, and rightly — that is what a truncated feed looks like.
            "numberMatched": len(features),
            "numberReturned": len(features),
            "totalFeatures": len(features),
        }

    return build


@pytest.fixture
def fountain(fountains_raw: dict):
    """One fountain, placed and named where the test needs it — a whole feed and its record.

    Its own builder rather than a second `feed`: this feed is never sliced, only ever moved next to
    something the toilets feed already imported.
    """

    def build(*, coordinates: list[float], standort: str) -> SimpleNamespace:
        feature = copy.deepcopy(fountains_raw["features"][0])
        feature["geometry"]["coordinates"] = coordinates  # the feed's own CRS, EPSG:25833 metres
        feature["properties"]["standort"] = standort
        payload = {
            **{key: value for key, value in fountains_raw.items() if key != "features"},
            "features": [feature],
            "numberMatched": 1,
            "numberReturned": 1,
            "totalFeatures": 1,
        }
        return SimpleNamespace(feed=payload, record=BerlinFountainsSource().normalize(payload)[0])

    return build


@pytest.fixture
def run(seeded_db: Session, source: BerlinToiletsSource):
    """Plan, and optionally apply, one feed against the seeded database."""
    cluster = cluster_of(seeded_db)

    def go(payload: dict, *, apply: bool = False) -> tuple[PlanDocument, dict[str, int]]:
        records = source.normalize(payload)
        document, _ = plan_run(seeded_db, source, records, cluster)
        outcome = apply_document(seeded_db, source, document, cluster) if apply else {}
        return document, outcome

    return go


def second_facility(features: list[dict]) -> list[dict]:
    """A second facility at the first record's address — a colliding natural key, deliberately.

    ⚠️ Fabricated, and it has to be. Berlin really does publish two places at one `standort` (a
    Berliner Toilette and a pissoir, twice over), but the adapter keys on `symbol` too,
    so those four are four keys and do not collide. The *rule* still has to hold for the next
    feed that has no such field: same `standort` **and** same `symbol`, so the key is shared, and a
    different price, so the content hash is not.
    """
    twin = copy.deepcopy(features[0])
    twin["id"] = "toiletten.90001"
    twin["properties"] = {**twin["properties"], "fid": 90001, "nutzungsentgelt": 1.5}
    return [*features, twin]


def kinds(document: PlanDocument) -> dict[str, int]:
    """Counts with the zeros dropped — what a test actually asserts on."""
    return {name: count for name, count in document.counts.items() if count}


def items(document: PlanDocument, action: ActionKind) -> list:
    return [item for item in document.items if item.action is action]


def plan_fountains(session: Session, built: SimpleNamespace) -> tuple[PlanDocument, dict[str, int]]:
    """Plan and apply the fountain — the second source arriving into a map the first one built."""
    fountains = BerlinFountainsSource()
    cluster = cluster_of(session)
    document, _ = plan_run(session, fountains, [built.record], cluster)
    return document, apply_document(session, fountains, document, cluster)


def points(session: Session) -> list[UtilityPoint]:
    """Only the imported ones: the seed's 24 points share the map and must be ignored."""
    return list(
        session.scalars(
            select(UtilityPoint)
            .join(UtilityPointSource, UtilityPointSource.utility_point_id == UtilityPoint.id)
            .order_by(UtilityPoint.id)
        ).all()
    )


class TestFirstRun:
    def test_a_first_run_creates_every_record(self, run, feed, seeded_db: Session) -> None:
        document, outcome = run(feed(), apply=True)

        assert kinds(document) == {"create": SLICE}
        assert outcome["applied"] == SLICE
        assert len(points(seeded_db)) == SLICE

    def test_the_ledger_records_what_the_source_said(self, run, feed, seeded_db: Session) -> None:
        run(feed(2), apply=True)

        rows = seeded_db.scalars(select(UtilityPointSource)).all()
        assert len(rows) == 2
        for row in rows:
            assert row.source == "berlin_toilets"
            assert row.natural_key and row.content_hash
            # ⚠️ The snapshot is the normalized payload — what a write consists of — so the next
            # run's diff is source-then against source-now.
            assert row.snapshot["name"].startswith("Öffentliche Toilette: ")
            assert "coordinates" in row.snapshot
            assert row.external_id is not None  # recorded, though never trusted for matching

    def test_points_are_attributed_to_the_importer(self, run, feed, seeded_db: Session) -> None:
        run(feed(1), apply=True)

        importer = importer_account(seeded_db)
        assert importer.email == IMPORTER_EMAIL
        assert importer.role is UserRole.MODERATOR
        assert importer.password_hash is None  # neither sign-in path can reach this account
        assert points(seeded_db)[0].created_by == importer.id

    def test_the_write_goes_through_the_suggestion_path(self, run, feed, seeded_db) -> None:
        """Rule 1: not a second write path. Each create leaves an auto-approved suggestion row
        carrying its provenance, exactly like a moderator's own console edit."""
        run(feed(1), apply=True)

        suggestion = seeded_db.scalars(select(UtilityPointSuggestion)).one()
        assert suggestion.suggestion_type is SuggestionType.CREATE_POINT
        assert suggestion.status is SuggestionStatus.APPROVED
        assert "Berlin" in (suggestion.submitter_reason or "")


class TestRerun:
    def test_an_unchanged_feed_writes_nothing(self, run, feed, seeded_db: Session) -> None:
        run(feed(), apply=True)
        before = {point.id: point.updated_at for point in points(seeded_db)}

        document, outcome = run(feed(), apply=True)

        assert kinds(document) == {"skip": SLICE}
        assert outcome["applied"] == 0
        assert {point.id: point.updated_at for point in points(seeded_db)} == before
        assert len(points(seeded_db)) == SLICE

    def test_a_skip_carries_no_payload(self, run, feed) -> None:
        """The reviewable-file rule: hundreds of unchanged records must not bury the few that
        changed, so an unchanged skip is one line with no payload and no diff."""
        run(feed(), apply=True)
        document, _ = run(feed())

        skips = items(document, ActionKind.SKIP)
        assert skips and all(item.payload is None and item.changes is None for item in skips)

    def test_only_the_changed_field_is_proposed(self, run, feed, seeded_db: Session) -> None:
        run(feed(), apply=True)

        def raise_the_fee(features: list[dict]) -> list[dict]:
            features[0]["properties"]["nutzungsentgelt"] = 1.5
            return features

        document, outcome = run(feed(edit=raise_the_fee), apply=True)

        assert kinds(document) == {"update": 1, "skip": SLICE - 1}
        update = items(document, ActionKind.UPDATE)[0]
        assert set(update.changes) == {"fees_desc"}
        assert update.changes["fees_desc"].after == "1,50 € (Bargeld)"
        assert outcome["applied"] == 1
        assert seeded_db.get(UtilityPoint, update.point_id).fees_desc == "1,50 € (Bargeld)"

    def test_a_contributors_edit_survives_the_refresh(self, run, feed, seeded_db: Session) -> None:
        """⚠️ Rule 3, and the whole reason for the snapshot. The feed never mentioned this
        description; an overwrite-style import would destroy it on every run."""
        run(feed(), apply=True)
        point = points(seeded_db)[0]
        importer = importer_account(seeded_db)
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.EDIT_POINT,
                target_point_id=point.id,
                suggested_data=SuggestedData(description="Ask the attendant for the key."),
            ),
            user=importer,
        )

        def raise_the_fee(features: list[dict]) -> list[dict]:
            features[0]["properties"]["nutzungsentgelt"] = 2
            return features

        document, _ = run(feed(edit=raise_the_fee), apply=True)

        assert set(items(document, ActionKind.UPDATE)[0].changes) == {"fees_desc"}
        seeded_db.refresh(point)
        assert point.description == "Ask the attendant for the key."
        assert point.fees_desc == "2,00 € (Bargeld)"

    def test_a_withdrawn_tag_is_removed(self, run, feed, seeded_db: Session) -> None:
        """A supplied collection replaces, which is what makes a lost `wickeltisch` actually go."""
        run(feed(), apply=True)

        def drop_the_changing_table(features: list[dict]) -> list[dict]:
            features[0]["properties"]["wickeltisch"] = "nein"
            return features

        document, _ = run(feed(edit=drop_the_changing_table), apply=True)

        update = items(document, ActionKind.UPDATE)[0]
        assert [tag["name"] for tag in update.changes["tags"].after] == ["toilet"]
        point = seeded_db.get(UtilityPoint, update.point_id)
        assert [link.tag.name for link in point.tag_links] == ["toilet"]


class TestIdentity:
    def test_renumbered_ids_rematch_and_are_rewritten(self, run, feed, seeded_db: Session) -> None:
        """⚠️ The failure the importer is built around: a full re-export renumbers every `fid`.
        Matching on it would create a second copy of all 510 places."""
        run(feed(), apply=True)
        before = {row.external_id for row in seeded_db.scalars(select(UtilityPointSource))}

        def renumber(features: list[dict]) -> list[dict]:
            for offset, feature in enumerate(features):
                feature["properties"]["fid"] = 90_000 + offset
            return features

        document, outcome = run(feed(edit=renumber), apply=True)

        assert kinds(document) == {"skip": SLICE}
        assert outcome["applied"] == 0
        assert len(points(seeded_db)) == SLICE
        after = {row.external_id for row in seeded_db.scalars(select(UtilityPointSource))}
        assert after != before
        assert after == {str(90_000 + offset) for offset in range(SLICE)}

    def test_ids_that_move_between_places_do_not_collide(
        self, run, feed, seeded_db: Session
    ) -> None:
        """A renumbered feed reuses its own numbers, so a place's new id is still on another row
        when it is written — in an update as well as in a skip."""
        run(feed(), apply=True)
        ids = [feature["properties"]["fid"] for feature in feed()["features"]]
        expected: dict[str, str] = {}

        def rotate(features: list[dict]) -> list[dict]:
            for offset, feature in enumerate(features):
                feature["properties"]["fid"] = ids[(offset + 1) % len(ids)]
                expected[feature["properties"]["standort"]] = str(feature["properties"]["fid"])
            for feature in features[:3]:
                feature["properties"]["nutzungsentgelt"] = 1.5
            return features

        document, outcome = run(feed(edit=rotate), apply=True)

        assert kinds(document) == {"update": 3, "skip": SLICE - 3}
        assert outcome == {"applied": 3, "stale": 0, "failed": 0}
        rows = seeded_db.scalars(select(UtilityPointSource)).all()
        by_address = {
            seeded_db.get(UtilityPoint, row.utility_point_id).address: row.external_id
            for row in rows
        }
        for standort, external_id in expected.items():
            [found] = [v for k, v in by_address.items() if k.startswith(" ".join(standort.split()))]
            assert found == external_id

    def test_a_nudged_coordinate_still_matches(self, run, feed, seeded_db: Session) -> None:
        """A correction that crosses a geohash boundary. The key is a grid, so the lookup asks the
        cell *and its neighbours* — without that, this is a duplicate."""
        from app.ingest.keys import geohash

        run(feed(), apply=True)
        original = seeded_db.scalars(select(UtilityPointSource)).first()
        assert original is not None
        cell_before, _ = split_key(original.natural_key)

        def nudge(features: list[dict]) -> list[dict]:
            # ~40 m east and north, in the feed's own metre-based CRS (EPSG:25833).
            east, north = features[0]["geometry"]["coordinates"]
            features[0]["geometry"]["coordinates"] = [east + 40, north + 40]
            return features

        moved = feed(edit=nudge)
        records = BerlinToiletsSource().normalize(moved)
        lon, lat = records[0].payload.coordinates
        assert geohash(lon, lat) != cell_before  # the premise: the cell really did change

        document, outcome = run(moved, apply=True)

        assert kinds(document) == {"update": 1, "skip": SLICE - 1}
        assert set(items(document, ActionKind.UPDATE)[0].changes) == {"coordinates"}
        assert outcome["applied"] == 1
        assert len(points(seeded_db)) == SLICE

    def test_neighbouring_toilets_stay_separate_places(self, run, feed, seeded_db) -> None:
        """⚠️ The Olympiastadion cluster, from the real feed: seven separate facilities within a
        few dozen metres, whose `standort` strings all begin "Olympiastadion". Scored pairwise on
        distance alone they read as one place that keeps moving — so the name is a veto, and a
        point another record of the same feed owns is never a candidate. Get this wrong and the
        seven collapse into one, then swap each other's data on alternate runs forever."""
        olympia = feed(fids=[162, 171, 200, 202, 203, 273, 275])

        first, outcome = run(olympia, apply=True)
        second, _ = run(olympia, apply=True)

        assert kinds(first) == {"create": 7}
        assert outcome["applied"] == 7
        assert kinds(second) == {"skip": 7}  # converged after one run, with nothing left flapping
        assert len(points(seeded_db)) == 7

    def test_a_conflicts_ledger_row_is_left_alone(self, run, feed, seeded_db: Session) -> None:
        """⚠️ Two *different* facilities sharing a natural key: one is created, its twin is a
        conflict. The twin carries its payload for review — and writing that payload into the
        created point's ledger row would leave the map showing one place and the ledger describing
        the other, which the next run reads as an edit."""
        both = feed(fids=[162], edit=second_facility)

        document, outcome = run(both, apply=True)

        assert kinds(document) == {"create": 1, "conflict": 1}
        assert outcome["applied"] == 1
        row = seeded_db.scalars(select(UtilityPointSource)).one()
        created = next(item for item in document.items if item.action is ActionKind.CREATE)
        assert row.external_id == created.external_id == "162"
        assert row.content_hash == created.content_hash  # the twin's payload never landed here
        assert row.snapshot == created.payload.model_dump(mode="json", exclude_none=True)
        assert kinds(run(both)[0]) == {"skip": 1, "conflict": 1}  # and it stays that way

    def test_berlins_two_facilities_at_one_address_each_get_a_place(
        self, run, feed, seeded_db: Session
    ) -> None:
        """⚠️ The four records the key was widened for: a Berliner Toilette and a free pissoir
        about 4 m apart, at Trakehner Allee (162 / 274) and at S-Bhf. Olympiastadion (273 / 276).
        Keyed on `standort` alone the second of each pair was a conflict on every run — never
        imported, or imported into a permanent ambiguity between two rows sharing one key. With
        `symbol` in the key they are four ordinary creates that converge after one run."""
        pairs = feed(fids=[162, 274, 273, 276])

        first, outcome = run(pairs, apply=True)
        second, _ = run(pairs, apply=True)

        assert kinds(first) == {"create": 4}
        assert outcome["applied"] == 4
        assert kinds(second) == {"skip": 4}  # and no conflict comes back on the next run
        assert len(points(seeded_db)) == 4

    def test_a_place_listed_twice_is_created_once(self, run, feed) -> None:
        def duplicate_the_first(features: list[dict]) -> list[dict]:
            twin = copy.deepcopy(features[0])
            twin["properties"]["fid"] = 99_999
            return [*features, twin]

        document, outcome = run(feed(edit=duplicate_the_first), apply=True)

        assert kinds(document) == {"create": SLICE, "conflict": 1}
        assert outcome["applied"] == SLICE
        conflict = items(document, ActionKind.CONFLICT)[0]
        assert "twice" in conflict.note
        # ⚠️ The payload is identical and only the `fid` moved — which `content_hash` excludes, so
        # the copy hashes the same as the original and there is nothing left to create.
        assert conflict.feed_duplicate is True

    def test_two_facilities_sharing_a_key_are_not_the_feed_repeating_itself(
        self, run, feed, seeded_db: Session, source
    ) -> None:
        """⚠️ A shared natural key is not proof of a shared place, and the two cases are still told
        apart — by their `content_hash`, the question asked instead of a candidate *count*. What
        the answer unlocks is the difference: this record is a second facility, so the reviewer is
        told the feed cannot separate the two rather than that there is nothing to create."""
        both = feed(fids=[162], edit=second_facility)
        document, _ = plan_run(seeded_db, source, source.normalize(both), cluster_of(seeded_db))
        conflict = items(document, ActionKind.CONFLICT)[0]
        assert conflict.feed_duplicate is False  # the hashes differ; it is not the same record
        assert conflict.key_taken is True  # but the key is the first record's, and stays so
        assert "shares this key but differs" in conflict.note

    def test_a_place_that_could_never_be_told_apart_again_is_not_created(
        self, run, feed, seeded_db: Session, source
    ) -> None:
        """⚠️ The one decision no later decision undoes. Two ledger rows under one key sit ~4 m
        apart, so `nearest <= MATCH_RADIUS_M < runner_up` fails and tier 2 answers AMBIGUOUS for
        **both** records on every future run — neither place ever takes a feed edit again. The
        create is therefore refused even when an admin approved it, and the record stays out until
        the adapter has a key that separates the two (`berlin_toilets` added `symbol` for exactly
        these pairs). One place imported and recognized beats two that are lost to each other.
        """
        both = feed(fids=[162], edit=second_facility)
        document, _ = plan_run(seeded_db, source, source.normalize(both), cluster_of(seeded_db))
        conflict = items(document, ActionKind.CONFLICT)[0]

        outcome = apply_document(
            seeded_db,
            source,
            document,
            cluster_of(seeded_db),
            approved={index: None for index, item in enumerate(document.items) if item is conflict},
        )

        assert outcome == {"applied": 1, "stale": 0, "failed": 1}
        assert len(points(seeded_db)) == 1
        rows = seeded_db.scalars(select(UtilityPointSource)).all()
        assert {row.external_id for row in rows} == {"162"}
        # And the record that *did* land stays identifiable: the next run recognizes it and does
        # nothing, which is the whole of what the refusal bought.
        second, _ = plan_run(seeded_db, source, source.normalize(both), cluster_of(seeded_db))
        assert kinds(second) == {"skip": 1, "conflict": 1}

    def test_a_stable_id_collision_still_contests_its_row(
        self, run, feed, seeded_db: Session
    ) -> None:
        """⚠️ Tier 1 (`external_id`) is dead in production — no adapter declares a stable id — so
        this is exercised directly rather than through a feed. `_claim` clears `Match.ledger` on a
        collision, leaving `candidates` as the only way `merge._conflict` learns which row was
        contested. Without them the row a second record collided with stays out of
        `RunState.contested`, and `proposed_removals` later calls it absent."""
        run(feed(1), apply=True)
        point_id = points(seeded_db)[0].id

        source = SimpleNamespace(key="tier1_test", external_id_is_stable=True)
        ledger = UtilityPointSource(
            utility_point_id=point_id,
            source=source.key,
            external_id="stable-1",
            natural_key="u000000|elsewhere",
            content_hash="irrelevant",
            snapshot={},
        )
        seeded_db.add(ledger)
        seeded_db.flush()

        # Pre-claimed, as if an earlier record in this same run had already resolved to it — the
        # collision `_claim` is built to refuse.
        state = RunState(feed_keys=frozenset(), claimed={ledger.id})
        record = NormalizedRecord(
            external_id="stable-1",
            natural_key="u111111|somewhere-else",
            content_hash="whatever",
            payload=SuggestedData(name="Somewhere Else", coordinates=[13.5, 52.5]),
        )

        action = plan_record(seeded_db, source, record, state)

        assert action.kind is ActionKind.CONFLICT
        assert ledger.id in state.contested


class TestHumanDecisions:
    def test_a_vanished_record_is_proposed_not_removed(self, run, feed, seeded_db) -> None:
        """⚠️ Rule 5. An absent record is as likely to be a feed glitch as a demolished toilet."""
        run(feed(), apply=True)

        document, outcome = run(feed(SLICE - 1), apply=True)

        assert kinds(document) == {"skip": SLICE - 1, "remove": 1}
        removal = items(document, ActionKind.REMOVE)[0]
        assert removal.payload is None and "absent from the feed" in removal.note
        assert outcome["applied"] == 0
        assert seeded_db.get(UtilityPoint, removal.point_id).is_active is True

    def test_a_removed_point_is_not_re_created(self, run, feed, seeded_db: Session) -> None:
        """⚠️ The ledger is read irrespective of `is_active`: the row outlives the point, and is
        what makes a moderator's decision stick against every future run."""
        run(feed(), apply=True)
        point = points(seeded_db)[0]
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.DELETE_POINT,
                target_point_id=point.id,
                reason="Demolished.",
            ),
            user=importer_account(seeded_db),
        )
        seeded_db.refresh(point)
        assert point.is_active is False

        document, outcome = run(feed(), apply=True)

        assert kinds(document) == {"skip": SLICE}
        assert outcome["applied"] == 0
        assert len(points(seeded_db)) == SLICE
        skipped = next(item for item in document.items if item.point_id == point.id)
        assert "moderator removed this point" in skipped.note

    def test_an_unresolved_rematch_is_not_also_proposed_for_removal(
        self, run, feed, seeded_db: Session
    ) -> None:
        """⚠️ A conflict accounts for the rows it was weighed against. A place whose name *and*
        coordinate both drifted scores into the ambiguous band against its own ledger row — and if
        that row is not recorded as spoken for, the same run also proposes deleting the point the
        record was scored against. The plan would then say "I cannot tell what this is" and "remove
        it" about one place, and a reviewer approving the removal deletes somewhere the feed still
        publishes."""
        run(feed(1), apply=True)

        def drift(features: list[dict]) -> list[dict]:
            # Far enough to score rather than key-match (~50 m of the 75 m radius), renamed enough
            # to miss tier 2 — which is a place the source corrected twice at once, not a new one.
            east, north = features[0]["geometry"]["coordinates"]
            features[0]["geometry"]["coordinates"] = [east + 50, north]
            features[0]["properties"]["standort"] += " Nordseite"
            return features

        document, _ = run(feed(1, edit=drift))

        assert kinds(document) == {"conflict": 1}
        conflict = items(document, ActionKind.CONFLICT)[0]
        assert "too close to call" in conflict.note
        assert any(candidate.imported_before for candidate in conflict.candidates)
        assert len(points(seeded_db)) == 1

    def test_a_point_never_imported_is_a_conflict_not_an_adoption(
        self, run, feed, seeded_db: Session, source
    ) -> None:
        """⚠️ A high-scoring match onto somebody's contribution is still a conflict. Adopting it
        would let an import take ownership of hand-entered data on a coincidence of geography."""
        record = source.normalize(feed(1))[0]
        lon, lat = record.payload.coordinates
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.CREATE_POINT,
                suggested_data=record.payload.model_copy(
                    update={"cluster_id": points_cluster(seeded_db), "coordinates": [lon, lat]}
                ),
            ),
            user=importer_account(seeded_db),
        )

        document, outcome = run(feed(1), apply=True)

        assert kinds(document) == {"conflict": 1}
        conflict = items(document, ActionKind.CONFLICT)[0]
        assert "never imported" in conflict.note
        assert conflict.candidates[0].imported_before is False
        assert outcome["applied"] == 0
        assert not points(seeded_db)  # nothing was created, nothing was adopted


class TestOwnerVerified:
    """A feed whose publisher operates the places in it marks them owner-verified.

    The three Berlin feeds do — the districts publish their own toilets, Wasserbetriebe its own
    fountains — which is the same claim a contributor makes with a proof-of-ownership document.
    """

    def test_an_imported_point_is_owner_verified(self, run, feed, seeded_db: Session) -> None:
        run(feed(2), apply=True)

        assert all(point.is_owner_verified for point in points(seeded_db))

    def test_a_source_that_claims_nothing_leaves_the_flag_alone(
        self, run, feed, seeded_db: Session, source
    ) -> None:
        """⚠️ `False` is the default assumption, not the exception: a third-party aggregator
        republishing somebody else's places asserts nothing about who runs them."""
        aggregator = _Aggregator()
        cluster = cluster_of(seeded_db)
        records = aggregator.normalize(feed(2))
        document, _ = plan_run(seeded_db, aggregator, records, cluster)
        apply_document(seeded_db, aggregator, document, cluster)

        assert points(seeded_db)
        assert not any(point.is_owner_verified for point in points(seeded_db))

    def test_the_flag_is_never_cleared(self, run, feed, seeded_db: Session) -> None:
        """⚠️ The flag has a second author — an approved proof of ownership — so a source that
        marks nothing must not quietly revoke somebody's proof on the next refresh."""
        aggregator = _Aggregator()
        cluster = cluster_of(seeded_db)
        document, _ = plan_run(seeded_db, aggregator, aggregator.normalize(feed(1)), cluster)
        apply_document(seeded_db, aggregator, document, cluster)
        point = points(seeded_db)[0]
        point.is_owner_verified = True
        seeded_db.commit()

        def raise_the_fee(features: list[dict]) -> list[dict]:
            features[0]["properties"]["nutzungsentgelt"] = 2
            return features

        refreshed = aggregator.normalize(feed(1, edit=raise_the_fee))
        document, _ = plan_run(seeded_db, aggregator, refreshed, cluster)
        apply_document(seeded_db, aggregator, document, cluster)

        seeded_db.refresh(point)
        assert point.fees_desc == "2,00 € (Bargeld)"  # the refresh really did happen
        assert point.is_owner_verified

    def test_adoption_flips_it_too(self, run, feed, seeded_db: Session, source) -> None:
        """Which half of a resolved conflict a point arrived through must not decide whether the
        map trusts it — so the "this record **is** point N" marks it like a create does."""
        record = source.normalize(feed(1))[0]
        lon, lat = record.payload.coordinates
        outcome = submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.CREATE_POINT,
                suggested_data=record.payload.model_copy(
                    update={"cluster_id": points_cluster(seeded_db), "coordinates": [lon, lat]}
                ),
            ),
            user=importer_account(seeded_db),
        )
        point = seeded_db.get(UtilityPoint, outcome.point_id)
        assert not point.is_owner_verified

        adopt_point(seeded_db, source, record, point_id=point.id)

        seeded_db.refresh(point)
        assert point.is_owner_verified


class _Aggregator(BerlinToiletsSource):
    """The same feed under a source that claims **no** ownership of what it republishes.

    Fabricated, because all three real adapters mark their points — and the rule that a source
    opting out changes nothing about the flag is exactly the one nothing else would exercise.
    """

    key = "test_aggregator"
    display_name = "Test aggregator"
    marks_owner_verified = False


class TestCrossFeed:
    """⚠️ Berlin's three feeds cover one city, so every source added after the first arrives into a
    map that already has imported points in it. A fountain standing beside a toilet is the shape
    that produces: close, a shared street name, and no possible answer but "a new place"."""

    def test_a_fountain_beside_an_imported_toilet_is_a_new_place(
        self, run, feed, fountain, seeded_db: Session
    ) -> None:
        """The 15 false conflicts the first import planned. Nothing but the tags keeps this pair
        out of the ambiguous band — which the premise asserts, so the test cannot pass by accident
        once the distance or the name stops qualifying."""
        toilet = copy.deepcopy(feed(1)["features"][0])
        east, north = toilet["geometry"]["coordinates"]
        run(feed(1), apply=True)
        imported = points(seeded_db)[0]

        # 5 m away, sharing the street the toilet is named after: the real pairs, reproduced.
        beside = fountain(coordinates=[east + 5, north], standort="Alexanderplatz 1")
        document, outcome = plan_fountains(seeded_db, beside)

        record_tags = {tag.name for tag in beside.record.payload.tags}
        point_tags = frozenset(link.tag.name for link in imported.tag_links)
        similarity = _name_similarity(
            split_key(beside.record.natural_key)[1], point_name=imported.name, ledger=None
        )
        assert not record_tags & point_tags  # {drinking_water} against {toilet, baby_changing}
        assert similarity >= MIN_NAME_SIMILARITY
        score = _score(
            distance_m=5.0, similarity=similarity, record_tags=record_tags, point_tags=point_tags
        )
        assert score >= AMBIGUOUS_SCORE  # without the veto: a conflict, on this run and every one

        assert kinds(document) == {"create": 1}
        assert outcome["applied"] == 1
        assert len(points(seeded_db)) == 2  # two real places, and the map shows both

    def test_a_point_carrying_no_tags_is_still_a_conflict(
        self, run, feed, seeded_db: Session, source
    ) -> None:
        """⚠️ The hole the veto must not open. A contribution with no tags says nothing about what
        kind of place it is, so it contradicts nothing and stays a candidate — otherwise the veto
        would let an import walk straight past the never-adopt-a-contribution rule and create a
        second copy of somebody's point."""
        record = source.normalize(feed(1))[0]
        lon, lat = record.payload.coordinates
        submit_suggestion(
            seeded_db,
            body=SuggestRequest(
                suggestion_type=SuggestionType.CREATE_POINT,
                suggested_data=record.payload.model_copy(
                    update={
                        "cluster_id": points_cluster(seeded_db),
                        "coordinates": [lon, lat],
                        "tags": None,
                    }
                ),
            ),
            user=importer_account(seeded_db),
        )

        document, outcome = run(feed(1), apply=True)

        assert kinds(document) == {"conflict": 1}
        assert "never imported" in items(document, ActionKind.CONFLICT)[0].note
        assert outcome["applied"] == 0
        assert not points(seeded_db)


class TestPlanDocument:
    def test_a_plan_round_trips_through_a_file(self, run, feed, source, tmp_path) -> None:
        document, _ = run(feed())
        path = write_plan(document, tmp_path / "plan.json")

        reloaded = read_plan(path, source)

        assert reloaded.model_dump() == document.model_dump()
        assert len(reloaded.actionable()) == SLICE

    def test_a_plan_for_another_source_is_refused(self, run, feed, source, tmp_path) -> None:
        document, _ = run(feed(1))
        path = write_plan(document.model_copy(update={"source": "elsewhere"}), tmp_path / "p.json")

        with pytest.raises(Exception, match="not 'berlin_toilets'"):
            read_plan(path, source)

    def test_a_plan_carrying_a_removal_still_applies_its_updates(
        self, run, feed, seeded_db: Session, source
    ) -> None:
        """⚠️ An apply rebuilds the run's state from the file, and a `remove` item's natural key is
        precisely one the feed **stopped** publishing. Counting it as still published hides a
        candidate from the records that are re-checked beside it, so a reviewed update can be
        refused as stale against a database that never moved."""
        run(feed(2), apply=True)

        def rename_first(features: list[dict]) -> list[dict]:
            features[0]["properties"]["standort"] += " Nordseite"
            return features

        # One record drifted (an update it has to apply), the other gone (a removal it must not act
        # on) — the two kinds in one document, which is what the state rebuild has to survive.
        document, _ = run(feed(1, edit=rename_first))
        assert kinds(document) == {"update": 1, "remove": 1}

        outcome = apply_document(seeded_db, source, document, cluster_of(seeded_db))

        assert outcome == {"applied": 1, "stale": 0, "failed": 0}
        assert len(points(seeded_db)) == 2  # the vanished one is still there, awaiting a human

    def test_a_skip_the_database_no_longer_agrees_with_is_counted_stale(
        self, run, feed, seeded_db: Session, source, log_records
    ) -> None:
        """⚠️ Every item is re-checked, *including* the skips that carry a payload — and a
        disagreement is counted and named. Dropping it silently would report a run as fully
        accounted for (`stale=0`) while a record vanished from it and its ledger snapshot went
        unwritten, so it re-diffs to the same non-answer on every future run."""
        run(feed(1), apply=True)

        def withdraw_the_fee(features: list[dict]) -> list[dict]:
            # A scalar the source dropped: the hash moves, but no edit can clear it — so this plans
            # as a skip that still rewrites the ledger's snapshot.
            features[0]["properties"].pop("nutzungsentgelt")
            features[0]["properties"].pop("zahlungsart")
            return features

        document, _ = run(feed(1, edit=withdraw_the_fee))
        assert kinds(document) == {"skip": 1}
        assert "an edit cannot apply" in document.items[0].note
        # The map moves under the reviewed plan: the ledger row goes, so the record no longer
        # resolves to a place this source imported and the skip is not a skip any more.
        seeded_db.delete(seeded_db.scalars(select(UtilityPointSource)).one())
        seeded_db.commit()

        outcome = apply_document(seeded_db, source, document, cluster_of(seeded_db))

        assert outcome == {"applied": 0, "stale": 1, "failed": 0}
        stale = [
            record
            for record in log_records
            if getattr(record, "event", None) == "ingest_item_stale"
        ]
        assert [record.planned for record in stale] == ["skip"]

    def test_an_applied_plan_is_not_applied_twice(self, run, feed, seeded_db, source, tmp_path):
        """⚠️ Every item is re-checked against the database before it writes. Re-applying a spent
        plan finds the records already imported, calls them stale, and creates nothing."""
        document, _ = run(feed(), apply=True)
        path = write_plan(document, tmp_path / "plan.json")

        outcome = apply_document(seeded_db, source, read_plan(path, source), cluster_of(seeded_db))

        assert outcome == {"applied": 0, "stale": SLICE, "failed": 0}
        assert len(points(seeded_db)) == SLICE


class TestTheApplyWindow:
    """The chunk narrows the loop and **nothing else** — the state every re-check is made against
    has to be the state the plan was made against, or a windowed apply asks a different question
    from the one the reviewer answered."""

    def test_the_state_each_item_is_rechecked_against_ignores_the_window(
        self, run, feed, seeded_db: Session, source, monkeypatch
    ) -> None:
        """⚠️ The guard this pins is `seen_hashes`, the only one whose answer depends on *where* in
        the feed a record sits — so it is replayed positionally rather than built once, and a
        record that shares a key with an earlier one must see that key whether the earlier item was
        written in this request or three requests ago. Accumulated by the loop instead, it is
        emptied by every chunk boundary: the sibling's fresh ledger row then re-resolves the record
        cleanly at tier 2, and a decision an admin took is dropped as `stale` with a point created
        or adopted nowhere.
        """
        document, _ = run(feed(fids=[162], edit=second_facility))
        seen_by_index: dict[tuple[str, int], list[str]] = {}

        def capture(label: str):
            def spy(session, source_, record, state):
                index = next(
                    position
                    for position, item in enumerate(document.items)
                    if item.natural_key == record.natural_key
                    and item.content_hash == record.content_hash
                )
                seen_by_index[(label, index)] = sorted(state.seen_hashes)
                return plan_record(session, source_, record, state)

            return spy

        approved = {
            index: None
            for index, item in enumerate(document.items)
            if item.action is ActionKind.CONFLICT
        }
        monkeypatch.setattr("app.ingest.run.plan_record", capture("whole"))
        apply_document(seeded_db, source, document, cluster_of(seeded_db), approved=approved)

        monkeypatch.setattr("app.ingest.run.plan_record", capture("chunked"))
        for index in range(len(document.items)):
            apply_document(
                seeded_db,
                source,
                document,
                cluster_of(seeded_db),
                approved=approved,
                only=frozenset({index}),
            )

        whole = {index: keys for (label, index), keys in seen_by_index.items() if label == "whole"}
        chunked = {
            index: keys for (label, index), keys in seen_by_index.items() if label == "chunked"
        }
        assert chunked == whole
        # And it is not vacuously equal: the second record really does see the first one's key.
        assert whole[1] and not whole[0]

    @pytest.mark.parametrize(
        "item, expected",
        [
            pytest.param(
                PlanItem(action=ActionKind.CREATE, natural_key="k", content_hash="h"),
                {"k": {"h"}},
                id="a create records its hash under its key",
            ),
            pytest.param(
                # ⚠️ A plain skip carries no payload (494 unchanged records must not bury the five
                # that matter), but it did take the key, and the key is what the guard turns on.
                PlanItem(action=ActionKind.SKIP, natural_key="k"),
                {"k": set()},
                id="a plain skip records the key it has no hash for",
            ),
            pytest.param(
                # ⚠️ `plan_record` returns an ambiguous record's conflict *before* the bookkeeping.
                # A key a record could not be identified under is not a key that record took.
                PlanItem(action=ActionKind.CONFLICT, natural_key="k", band=MatchBand.AMBIGUOUS),
                {},
                id="an ambiguous conflict takes nothing",
            ),
            pytest.param(
                # `_plan_state`'s reason: a removal's key is one the feed **stopped** publishing.
                PlanItem(action=ActionKind.REMOVE, natural_key="k", content_hash="h"),
                {},
                id="a removal takes nothing",
            ),
        ],
    )
    def test_the_replay_follows_plan_records_own_rule(self, item, expected) -> None:
        seen: dict[str, set[str]] = {}

        _record_planned(seen, item)

        assert seen == expected


def cluster_of(session: Session) -> Cluster:
    """The cluster every imported point lands in — what `apply_document` is called with."""
    cluster = session.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    assert cluster is not None
    return cluster


def points_cluster(session: Session) -> int:
    return cluster_of(session).id
