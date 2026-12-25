"""Tri-state open-now tests for `POST /utilities/search` (including seasons).

Open-now is time-dependent, so these tests read the DB's *own* Berlin wall clock once
(the same reference the endpoint uses) and build points relative to it, keeping assertions
deterministic regardless of when the suite runs. An independent Python oracle
(`_expected_open_now`) cross-checks the SQL result across whichever branch the current time
exercises — including the overnight-into-next-day path — without depending on the run time.

Points live in a dedicated cluster so `cluster_id` isolates them from the seeded dataset
(whose open state is itself time-dependent).

The half at the bottom covers **seasonal availability**, whose one rule that cannot be
inferred from the hours cases is the *ordering*: out of season the answer is a concrete `false`
even for a point with no schedule at all. The wrapping season is asserted against
`_out_of_season_expression` over all twelve months, because a run-date-relative fixture can only
ever exercise one side of New Year.
"""

import datetime

from geoalchemy2.elements import WKTElement
from sqlalchemy import literal, select, text
from sqlalchemy.orm import Session

from app.db.models import Cluster, OperatingHours, UtilityPoint
from app.routers.utilities import _out_of_season_expression

SEARCH_URL = "/api/v1/utilities/search"

# One operating-hours rule: (day_of_week, open_time, close_time, is_24h).
Rule = tuple[int, datetime.time, datetime.time, bool]


def _berlin_now(db: Session) -> datetime.datetime:
    """The naive Berlin wall-clock instant the endpoint evaluates against."""
    return db.execute(text("SELECT (now() AT TIME ZONE 'Europe/Berlin')")).scalar_one()


def _dow(ref: datetime.datetime) -> int:
    """day_of_week in the schema's convention (0 = Sunday), from a Python datetime."""
    return (ref.weekday() + 1) % 7


def _time_at(ref: datetime.datetime, hours: float) -> datetime.time:
    return (ref + datetime.timedelta(hours=hours)).time()


def _expected_open_now(rules: list[Rule], ref: datetime.datetime) -> bool | None:
    """Independent oracle for the tri-state rule (mirrors db_schema.dbml)."""
    if not rules:
        return None
    t = ref.time()
    today = _dow(ref)
    yesterday = (today + 6) % 7
    for dow, open_t, close_t, is_24h in rules:
        if dow == today:
            if is_24h:
                return True
            if open_t <= close_t and open_t <= t < close_t:
                return True
            if open_t > close_t and t >= open_t:  # overnight, evening part
                return True
        if dow == yesterday and open_t > close_t and t < close_t:  # overnight, morning part
            return True
    return False


def _make_point(db: Session, cluster_id: int, name: str, rules: list[Rule]) -> None:
    db.add(
        UtilityPoint(
            name=name,
            geom=WKTElement("POINT(13.40 52.52)", srid=4326),
            cluster_id=cluster_id,
            operating_hours=[
                OperatingHours(day_of_week=d, open_time=o, close_time=c, is_24h=h)
                for d, o, c, h in rules
            ],
        )
    )


def _build_fixtures(db: Session) -> tuple[int, dict[str, list[Rule]], datetime.datetime]:
    ref = _berlin_now(db)
    today = _dow(ref)
    other_day = (today + 2) % 7  # neither today nor yesterday
    yesterday = (today + 6) % 7

    midnight = datetime.time(0, 0)
    wide_open, wide_close = datetime.time(0, 0), datetime.time(23, 59)

    specs: dict[str, list[Rule]] = {
        "always_24h": [(today, midnight, midnight, True)],
        "no_hours": [],
        # Window around now on both today+yesterday so it's open whether or not it wraps midnight.
        "open_window": [
            (today, _time_at(ref, -2), _time_at(ref, 2), False),
            (yesterday, _time_at(ref, -2), _time_at(ref, 2), False),
        ],
        "closed_other_day": [(other_day, wide_open, wide_close, False)],
        "closed_future": [(today, _time_at(ref, 3), _time_at(ref, 5), False)],
        # A real overnight span on both relevant days; the oracle decides its expected state.
        "overnight": [
            (today, datetime.time(20, 0), datetime.time(4, 0), False),
            (yesterday, datetime.time(20, 0), datetime.time(4, 0), False),
        ],
    }

    cluster = Cluster(name="OpenNow Test Cluster", timezone="Europe/Berlin")
    db.add(cluster)
    db.flush()
    for name, rules in specs.items():
        _make_point(db, cluster.id, name, rules)
    db.flush()
    return cluster.id, specs, ref


def _open_now_by_name(client, cluster_id: int) -> dict[str, bool | None]:
    body = client.post(SEARCH_URL, json={"attribute_filters": {"cluster_id": cluster_id}}).json()
    return {f["properties"]["name"]: f["properties"]["is_open_now"] for f in body["features"]}


def test_open_now_tristate_matches_oracle(client, db_session: Session) -> None:
    cluster_id, specs, ref = _build_fixtures(db_session)
    states = _open_now_by_name(client, cluster_id)

    # Unambiguous anchors that do not depend on the oracle.
    assert states["always_24h"] is True
    assert states["no_hours"] is None
    assert states["open_window"] is True
    assert states["closed_other_day"] is False
    assert states["closed_future"] is False

    # Every point (incl. the overnight one) agrees with the independent oracle.
    for name, rules in specs.items():
        assert states[name] == _expected_open_now(rules, ref), name


def test_open_now_filter_true_returns_open_only(client, db_session: Session) -> None:
    cluster_id, specs, ref = _build_fixtures(db_session)
    expected_open = {n for n, r in specs.items() if _expected_open_now(r, ref) is True}

    body = client.post(
        SEARCH_URL,
        json={"attribute_filters": {"cluster_id": cluster_id, "is_open_now": True}},
    ).json()
    names = {f["properties"]["name"] for f in body["features"]}
    assert names == expected_open
    assert body["total"] == len(expected_open)
    assert "no_hours" not in names  # unknown excluded


def test_open_now_filter_false_returns_closed_only(client, db_session: Session) -> None:
    cluster_id, specs, ref = _build_fixtures(db_session)
    expected_closed = {n for n, r in specs.items() if _expected_open_now(r, ref) is False}

    body = client.post(
        SEARCH_URL,
        json={"attribute_filters": {"cluster_id": cluster_id, "is_open_now": False}},
    ).json()
    names = {f["properties"]["name"] for f in body["features"]}
    assert names == expected_closed
    assert "no_hours" not in names  # unknown excluded (neither open nor closed)


# --- seasonal availability ----------------------------------------------------------


def _make_seasonal_point(
    db: Session,
    cluster_id: int,
    name: str,
    *,
    season: tuple[int, int] | None,
    rules: list[Rule],
) -> None:
    start, end = season if season else (None, None)
    db.add(
        UtilityPoint(
            name=name,
            geom=WKTElement("POINT(13.40 52.52)", srid=4326),
            cluster_id=cluster_id,
            season_start_month=start,
            season_end_month=end,
            operating_hours=[
                OperatingHours(day_of_week=d, open_time=o, close_time=c, is_24h=h)
                for d, o, c, h in rules
            ],
        )
    )


def _build_season_fixtures(db: Session) -> tuple[int, datetime.datetime]:
    """Points whose season is expressed relative to the DB's own current month.

    `this_month` is guaranteed in season and `other_month` guaranteed out of it, whenever the
    suite runs — the same trick the hours fixtures play with the wall clock.
    """
    ref = _berlin_now(db)
    this_month = ref.month
    other_month = (this_month + 5) % 12 + 1  # never equal to this_month
    open_24h: list[Rule] = [(_dow(ref), datetime.time(0, 0), datetime.time(0, 0), True)]

    cluster = Cluster(name="Season Test Cluster", timezone="Europe/Berlin")
    db.add(cluster)
    db.flush()

    specs: list[tuple[str, tuple[int, int] | None, list[Rule]]] = [
        ("in_season_open", (this_month, this_month), open_24h),
        ("in_season_no_hours", (this_month, this_month), []),
        ("off_season_24h", (other_month, other_month), open_24h),
        ("off_season_no_hours", (other_month, other_month), []),
        ("year_round_24h", None, open_24h),
        ("year_round_no_hours", None, []),
    ]
    for name, season, rules in specs:
        _make_seasonal_point(db, cluster.id, name, season=season, rules=rules)
    db.flush()
    return cluster.id, ref


def test_out_of_season_is_closed_not_unknown(client, db_session: Session) -> None:
    """The ordering rule: the season is decided before the hours are consulted.

    ⚠️ `off_season_no_hours` is the case that matters. Evaluating the hours first would
    answer `null` there — "nobody filed the hours" — when what we actually know is that the
    place is shut until its season comes round.
    """
    cluster_id, _ = _build_season_fixtures(db_session)
    states = _open_now_by_name(client, cluster_id)

    assert states["in_season_open"] is True
    assert states["off_season_24h"] is False
    assert states["off_season_no_hours"] is False
    # In season, an absent schedule is still unknown — the season arm did not invent an answer.
    assert states["in_season_no_hours"] is None
    # A point with no season is unaffected by the season rule.
    assert states["year_round_24h"] is True
    assert states["year_round_no_hours"] is None


def test_open_now_filter_sees_the_season(client, db_session: Session) -> None:
    cluster_id, _ = _build_season_fixtures(db_session)

    open_body = client.post(
        SEARCH_URL,
        json={"attribute_filters": {"cluster_id": cluster_id, "is_open_now": True}},
    ).json()
    assert {f["properties"]["name"] for f in open_body["features"]} == {
        "in_season_open",
        "year_round_24h",
    }
    assert open_body["total"] == 2

    closed_body = client.post(
        SEARCH_URL,
        json={"attribute_filters": {"cluster_id": cluster_id, "is_open_now": False}},
    ).json()
    assert {f["properties"]["name"] for f in closed_body["features"]} == {
        "off_season_24h",
        "off_season_no_hours",
    }


def _out_of_season_months(db: Session, point_id: int) -> set[int]:
    """The months in which this point reads as out of season, straight from the SQL."""
    return {
        month
        for month in range(1, 13)
        if db.execute(
            select(_out_of_season_expression(literal(month))).where(UtilityPoint.id == point_id)
        ).scalar_one()
    }


def _seasonal_point_id(db: Session, cluster_id: int, season: tuple[int, int] | None) -> int:
    start, end = season if season else (None, None)
    point = UtilityPoint(
        name=f"season {start}-{end}",
        geom=WKTElement("POINT(13.40 52.52)", srid=4326),
        cluster_id=cluster_id,
        season_start_month=start,
        season_end_month=end,
    )
    db.add(point)
    db.flush()
    return point.id


def test_season_membership_over_all_twelve_months(client, db_session: Session) -> None:
    """Both sides of New Year, which a run-date-relative fixture can never cover in one run."""
    cluster = Cluster(name="Season Wrap Cluster", timezone="Europe/Berlin")
    db_session.add(cluster)
    db_session.flush()

    summer = _seasonal_point_id(db_session, cluster.id, (5, 10))
    winter = _seasonal_point_id(db_session, cluster.id, (11, 3))
    single = _seasonal_point_id(db_session, cluster.id, (7, 7))
    year_round = _seasonal_point_id(db_session, cluster.id, None)

    # A plain range: in season May..October inclusive.
    assert _out_of_season_months(db_session, summer) == {1, 2, 3, 4, 11, 12}
    # A wrapping range: in season November..December *and* January..March.
    assert _out_of_season_months(db_session, winter) == {4, 5, 6, 7, 8, 9, 10}
    # A one-month season is inclusive on both ends, so it is not the empty set.
    assert _out_of_season_months(db_session, single) == set(range(1, 13)) - {7}
    # No season is never out of season.
    assert _out_of_season_months(db_session, year_round) == set()
