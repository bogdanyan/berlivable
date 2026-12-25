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

The last part covers **`at`**, the moment a caller chooses. Its dates are fixed, and the tests that
compare it with now rely on `now()` standing still within the test's transaction.
"""

import datetime

import pytest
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


# --- a chosen moment (`at`) ---------------------------------------------------------

NINE, NOON, TEN_PM = datetime.time(9), datetime.time(12), datetime.time(22)
TWO_AM, THREE_AM = datetime.time(2), datetime.time(3)
MIDNIGHT = datetime.time(0)
SUNDAY, MONDAY, THURSDAY, FRIDAY, SATURDAY = 0, 1, 4, 5, 6


def _cluster(db: Session, timezone: str = "Europe/Berlin") -> int:
    cluster = Cluster(name=f"At Test Cluster {timezone}", timezone=timezone)
    db.add(cluster)
    db.flush()
    return cluster.id


def _state_at(client, cluster_id: int, at: str) -> bool | None:
    """The state of the cluster's only point, after checking that the filter agrees with it."""

    def search(**filters: bool) -> dict:
        body = {"at": at, "attribute_filters": {"cluster_id": cluster_id, **filters}}
        resp = client.post(SEARCH_URL, json=body)
        assert resp.status_code == 200, resp.text
        return resp.json()

    (feature,) = search()["features"]
    state = feature["properties"]["is_open_now"]
    assert search(is_open_now=True)["total"] == (state is True)
    assert search(is_open_now=False)["total"] == (state is False)
    return state


@pytest.mark.parametrize("hours_on_file", [True, False])
def test_a_fountain_is_open_in_july_and_closed_in_february(
    client, db_session: Session, hours_on_file: bool
) -> None:
    cluster_id = _cluster(db_session)
    rules = [(day, MIDNIGHT, MIDNIGHT, True) for day in range(7)] if hours_on_file else []
    _make_seasonal_point(db_session, cluster_id, "fountain", season=(5, 10), rules=rules)
    db_session.flush()

    assert _state_at(client, cluster_id, "2027-07-15T14:00") is (True if hours_on_file else None)
    assert _state_at(client, cluster_id, "2027-02-15T14:00") is False
    # The season turns at local midnight.
    assert _state_at(client, cluster_id, "2027-04-30T23:59:59") is False
    assert _state_at(client, cluster_id, "2027-05-01T00:00") is (True if hours_on_file else None)
    assert _state_at(client, cluster_id, "2027-10-31T23:59:59") is (True if hours_on_file else None)
    assert _state_at(client, cluster_id, "2027-11-01T00:00") is False


@pytest.mark.parametrize(
    ("rule", "at", "expected"),
    [
        # Same day, to the second: the opening time counts, the closing time does not.
        ((THURSDAY, NINE, NOON, False), "2027-07-15T08:59:59", False),
        ((THURSDAY, NINE, NOON, False), "2027-07-15T09:00", True),
        ((THURSDAY, NINE, NOON, False), "2027-07-15T11:59:59.999999", True),
        ((THURSDAY, NINE, NOON, False), "2027-07-15T12:00", False),
        ((THURSDAY, NINE, NOON, False), "2027-07-16T10:00", False),
        # Overnight: the evening part, midnight, the early-morning part.
        ((THURSDAY, TEN_PM, TWO_AM, False), "2027-07-15T01:00", False),
        ((THURSDAY, TEN_PM, TWO_AM, False), "2027-07-15T21:59:59", False),
        ((THURSDAY, TEN_PM, TWO_AM, False), "2027-07-15T22:00", True),
        ((THURSDAY, TEN_PM, TWO_AM, False), "2027-07-16T00:00", True),
        ((THURSDAY, TEN_PM, TWO_AM, False), "2027-07-16T01:59:59", True),
        ((THURSDAY, TEN_PM, TWO_AM, False), "2027-07-16T02:00", False),
        # Across the week boundary, where day 6 is followed by day 0.
        ((SATURDAY, TEN_PM, TWO_AM, False), "2027-07-17T23:00", True),
        ((SATURDAY, TEN_PM, TWO_AM, False), "2027-07-18T01:00", True),
        ((SATURDAY, TEN_PM, TWO_AM, False), "2027-07-18T23:00", False),
        ((SUNDAY, TEN_PM, TWO_AM, False), "2027-07-19T01:00", True),
        ((MONDAY, TEN_PM, TWO_AM, False), "2027-07-19T01:00", False),
        # Across New Year: 31 December 2027 is a Friday.
        ((FRIDAY, TEN_PM, TWO_AM, False), "2027-12-31T23:00", True),
        ((FRIDAY, TEN_PM, TWO_AM, False), "2028-01-01T01:00", True),
        # The clock skips this hour on 28 March 2027 and repeats it on 31 October 2027. Both days
        # are Sundays, and the time is judged as it was written.
        ((SUNDAY, TWO_AM, THREE_AM, False), "2027-03-28T02:30", True),
        ((SUNDAY, TWO_AM, THREE_AM, False), "2027-03-28T03:30", False),
        ((SUNDAY, TWO_AM, THREE_AM, False), "2027-10-31T02:30", True),
        ((SUNDAY, TWO_AM, THREE_AM, False), "2027-10-31T01:30", False),
    ],
)
def test_hours_are_judged_at_the_chosen_moment(
    client, db_session: Session, rule: Rule, at: str, expected: bool
) -> None:
    cluster_id = _cluster(db_session)
    _make_point(db_session, cluster_id, "place", [rule])
    db_session.flush()

    assert _expected_open_now([rule], datetime.datetime.fromisoformat(at)) is expected
    assert _state_at(client, cluster_id, at) is expected


def test_at_is_local_to_each_cluster(client, db_session: Session) -> None:
    """One `at` means the same clock time everywhere, not the same instant."""
    for timezone in ("Europe/Berlin", "Pacific/Honolulu", "Pacific/Kiritimati"):
        cluster_id = _cluster(db_session, timezone)
        _make_seasonal_point(
            db_session, cluster_id, timezone, season=(8, 8), rules=[(SUNDAY, MIDNIGHT, NINE, False)]
        )
        db_session.flush()
        # Sunday 1 August 2027: the neighbouring day is in another month.
        assert _state_at(client, cluster_id, "2027-08-01T00:30") is True, timezone
        assert _state_at(client, cluster_id, "2027-07-31T23:30") is False, timezone


@pytest.mark.parametrize("timezone", ["Europe/Berlin", "Pacific/Honolulu", "Pacific/Kiritimati"])
def test_an_at_equal_to_now_changes_nothing(client, db_session: Session, timezone: str) -> None:
    cluster_id = _cluster(db_session, timezone)
    now = db_session.execute(
        text("SELECT now() AT TIME ZONE :timezone"), {"timezone": timezone}
    ).scalar_one()
    # One place per hour of the week, half of them in season, so a shifted moment is noticed.
    for hour in range(7 * 24):
        opens, closes = datetime.time(hour % 24), datetime.time((hour + 1) % 24)
        season = (now.month, now.month) if hour % 2 == now.hour % 2 else None
        _make_seasonal_point(
            db_session,
            cluster_id,
            f"hour {hour}",
            season=season,
            rules=[(hour // 24, opens, closes, False)],
        )
    db_session.flush()

    for filters in ({}, {"is_open_now": True}, {"is_open_now": False}):
        body = {
            "attribute_filters": {"cluster_id": cluster_id, **filters},
            "pagination": {"limit": 200},
        }
        without = client.post(SEARCH_URL, json=body).json()
        assert client.post(SEARCH_URL, json={**body, "at": now.isoformat()}).json() == without
        assert client.post(SEARCH_URL, json={**body, "at": None}).json() == without
        assert without["total"] == {None: 168, True: 1, False: 167}[filters.get("is_open_now")]


@pytest.mark.parametrize("url", [SEARCH_URL, f"{SEARCH_URL}/clusters"])
@pytest.mark.parametrize(
    "at",
    [
        "2027-07-15T14:00Z",
        "2027-07-15T14:00+02:00",
        "2027-07-15T14:00-00:00",
        "2027-07-15",  # no time
        "1815652800",
        1815652800,
        "2027-02-30T14:00",
        "tomorrow",
        "",
    ],
)
def test_an_at_that_is_not_a_local_date_and_time_is_refused(client, url: str, at: object) -> None:
    body = {"at": at, "spatial_filter": {"bbox": [13.0, 52.0, 14.0, 53.0]}}
    resp = client.post(url, json=body)
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"
