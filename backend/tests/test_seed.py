"""Seed script tests: content correctness and idempotency.

Runs against the `db_session` fixture (SAVEPOINT-isolated, rolled back per test), so
`seed()` is exercised without committing to the shared test database.

The demo layer (`seed_demo_activity`) is covered here too, and so is the accounts layer
(`seed_accounts`). Both are gated on `ENVIRONMENT=local`, so those tests pin the environment
explicitly (`local_environment`) rather than depending on what the runner happens to export — CI's
value is not the suite's business. The accounts tests pin `ADMIN_EMAIL`/`ADMIN_PASSWORD_HASH` for
the same reason, but on the Settings *object*: a developer's `backend/.env` supplies those from a
file, which no amount of environment patching can hide.
"""

from collections.abc import Iterator
from contextlib import nullcontext

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.passwords import hash_password, verify_password
from app.db.models import (
    Cluster,
    OperatingHours,
    SuggestionStatus,
    SuggestionType,
    Tag,
    User,
    UserRole,
    UserVote,
    UtilityPoint,
    UtilityPointSuggestion,
    VoteType,
)
from app.db.seed import (
    CLUSTER_NAME,
    CLUSTER_TIMEZONE,
    DEMO_ACCOUNTS,
    DEMO_CONTRIBUTOR_EMAIL,
    DEMO_MODERATOR_EMAIL,
    DEMO_PASSWORD,
    DEV_ACCOUNTS,
    POINTS,
    TAGS,
    PointSpec,
    main,
    seed,
    seed_accounts,
    seed_demo_activity,
    seed_reference,
)
from app.db.suggestions import apply_suggestion


def _count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def test_reference_seed_creates_cluster_and_tags_but_no_places(db_session: Session) -> None:
    summary = seed_reference(db_session)

    assert summary.cluster_created
    assert summary.tags_created == len(TAGS)
    assert _count(db_session, Cluster) == 1
    assert _count(db_session, Tag) == len(TAGS)
    assert _count(db_session, UtilityPoint) == 0
    assert _count(db_session, User) == 0

    again = seed_reference(db_session)
    assert not again.cluster_created
    assert again.tags_created == 0


def test_reference_only_flag_seeds_no_places(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.db.seed.session_scope", lambda: nullcontext(db_session))
    monkeypatch.setattr("app.db.seed.configure_logging", lambda *args, **kwargs: None)
    monkeypatch.setattr("sys.argv", ["seed", "--reference-only"])

    main()

    assert _count(db_session, Cluster) == 1
    assert _count(db_session, UtilityPoint) == 0


@pytest.mark.parametrize("other", ["--users", "--demo"])
def test_reference_only_flag_refuses_other_layers(
    other: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["seed", "--reference-only", other])
    with pytest.raises(SystemExit):
        main()


def test_point_spec_rejects_tag_notes_for_unassigned_tag() -> None:
    # A note keyed on a tag not in `tags` is a typo/omission — reject at construction rather
    # than silently drop it in _build_point.
    with pytest.raises(ValueError, match="tag_notes"):
        PointSpec(name="Bad", lon=0.0, lat=0.0, tags=("wifi",), tag_notes={"toilet": "x"})


def test_seed_inserts_cluster_tags_and_points(db_session: Session) -> None:
    summary = seed(db_session)

    assert summary.cluster_created is True
    assert summary.tags_created == len(TAGS)
    assert summary.points_created == len(POINTS)
    assert summary.points_skipped == 0

    cluster = db_session.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    assert cluster is not None
    assert cluster.timezone == CLUSTER_TIMEZONE

    tag_names = set(db_session.scalars(select(Tag.name)).all())
    assert set(TAGS) <= tag_names

    assert _count(db_session, UtilityPoint) == len(POINTS)


def test_seed_points_have_tags_and_hours(db_session: Session) -> None:
    seed(db_session)

    points = {
        p.name: p
        for p in db_session.scalars(
            select(UtilityPoint).where(UtilityPoint.cluster_id == _berlin_id(db_session))
        ).all()
    }

    # A 24h point: has hours, all flagged is_24h.
    wifi = points["Alexanderplatz Public WiFi"]
    assert [link.tag.name for link in wifi.tag_links] == ["wifi"]
    assert len(wifi.operating_hours) == 7
    assert all(h.is_24h for h in wifi.operating_hours)

    # A no-hours point: open state unknown.
    fountain = points["Kottbusser Tor Drinking Fountain"]
    assert fountain.operating_hours == []

    # An overnight span: close_time < open_time.
    cafe = points["Friedrichshain Night Charging Café"]
    assert {link.tag.name for link in cafe.tag_links} == {"device_charging", "wifi"}
    assert any(h.close_time < h.open_time for h in cafe.operating_hours)
    # Per-tag notes: the device_charging tag carries a point-specific note, wifi does not.
    cafe_notes = {link.tag.name: link.description for link in cafe.tag_links}
    assert cafe_notes == {"device_charging": "Outlet only — bring your own charger.", "wifi": None}

    # A partial-week point: weekday rows only (no Sunday/Saturday).
    toilets = points["Hauptbahnhof Public Toilets"]
    assert {h.day_of_week for h in toilets.operating_hours} == {1, 2, 3, 4, 5}


def test_seed_is_idempotent(db_session: Session) -> None:
    seed(db_session)
    clusters_before = _count(db_session, Cluster)
    tags_before = _count(db_session, Tag)
    points_before = _count(db_session, UtilityPoint)
    hours_before = _count(db_session, OperatingHours)

    summary = seed(db_session)

    # Second run creates nothing and doesn't raise on unique constraints.
    assert summary.cluster_created is False
    assert summary.tags_created == 0
    assert summary.points_created == 0
    assert summary.points_skipped == len(POINTS)

    assert _count(db_session, Cluster) == clusters_before
    assert _count(db_session, Tag) == tags_before
    assert _count(db_session, UtilityPoint) == points_before
    assert _count(db_session, OperatingHours) == hours_before


def _berlin_id(session: Session) -> int:
    return session.scalar(select(Cluster.id).where(Cluster.name == CLUSTER_NAME))


def test_seed_points_cover_every_tag(db_session: Session) -> None:
    # The demo dataset is what a walkthrough shows; a tag nothing uses is a filter that looks
    # broken, so every tag in TAGS must be assigned somewhere.
    assigned = {name for spec in POINTS for name in spec.tags}
    assert assigned == set(TAGS)


# --- demo activity -----------------------------------------------------------------


@pytest.fixture
def local_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pin `ENVIRONMENT=local`, the only value under which the demo layer does anything."""
    monkeypatch.setenv("ENVIRONMENT", "local")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()  # monkeypatch restores the var; drop the cached Settings with it


def _seeded_points(session: Session) -> list[UtilityPoint]:
    return list(
        session.scalars(
            select(UtilityPoint).where(UtilityPoint.cluster_id == _berlin_id(session))
        ).all()
    )


def test_demo_activity_creates_accounts(db_session: Session, local_environment) -> None:
    seed(db_session)
    summary = seed_demo_activity(db_session)

    assert summary.skipped is False
    assert summary.users_created == len(DEMO_ACCOUNTS)

    moderator = db_session.scalar(select(User).where(User.email == DEMO_MODERATOR_EMAIL))
    assert moderator.role is UserRole.MODERATOR
    assert moderator.username  # generated handle, arbitrated by uq_users_username
    # The published password is what the walkthrough types — it has to actually work.
    assert verify_password(DEMO_PASSWORD, moderator.password_hash) is True

    contributor = db_session.scalar(select(User).where(User.email == DEMO_CONTRIBUTOR_EMAIL))
    assert contributor.role is UserRole.USER


def test_demo_activity_votes_match_the_denormalized_counts(
    db_session: Session, local_environment
) -> None:
    seed(db_session)
    summary = seed_demo_activity(db_session)
    assert summary.votes_created > 0

    for point in _seeded_points(db_session):
        rows = db_session.scalars(
            select(UserVote.vote_type).where(UserVote.utility_point_id == point.id)
        ).all()
        assert point.like_count == sum(1 for v in rows if v is VoteType.LIKE)
        assert point.dislike_count == sum(1 for v in rows if v is VoteType.DISLIKE)
        # A LIKE is a freshness signal (docs/API.md), so it — and only it — sets this.
        assert (point.last_confirmed_at is not None) == (point.like_count > 0)

    # Sorting by rating is a demo case, so the counts must actually differ across points.
    assert len({p.like_count for p in _seeded_points(db_session)}) > 1


def test_demo_activity_fills_the_moderation_queue(db_session: Session, local_environment) -> None:
    seed(db_session)
    seed_demo_activity(db_session)

    contributor = db_session.scalar(select(User).where(User.email == DEMO_CONTRIBUTOR_EMAIL))
    pending = list(
        db_session.scalars(
            select(UtilityPointSuggestion).where(
                UtilityPointSuggestion.user_id == contributor.id,
                UtilityPointSuggestion.status == SuggestionStatus.PENDING,
            )
        ).all()
    )
    assert {s.suggestion_type for s in pending} == {
        SuggestionType.CREATE_POINT,
        SuggestionType.EDIT_POINT,
        SuggestionType.DELETE_POINT,
    }
    # Nothing in the queue references object storage, so seeding never needs MinIO.
    assert all(s.proof_of_ownership_s3_key is None for s in pending)
    assert all("image_s3_keys" not in (s.suggested_data or {}) for s in pending)


def test_demo_queue_entries_are_mergeable(db_session: Session, local_environment) -> None:
    """The demo's whole point is approving them: each stored payload must survive re-validation."""
    seed(db_session)
    seed_demo_activity(db_session)

    contributor = db_session.scalar(select(User).where(User.email == DEMO_CONTRIBUTOR_EMAIL))
    pending = db_session.scalars(
        select(UtilityPointSuggestion)
        .where(UtilityPointSuggestion.user_id == contributor.id)
        .order_by(UtilityPointSuggestion.id)
    ).all()

    for suggestion in pending:
        result = apply_suggestion(db_session, suggestion)
        assert result.point is not None


def test_demo_activity_is_idempotent(db_session: Session, local_environment) -> None:
    seed(db_session)
    seed_demo_activity(db_session)
    users_before = _count(db_session, User)
    votes_before = _count(db_session, UserVote)
    suggestions_before = _count(db_session, UtilityPointSuggestion)

    summary = seed_demo_activity(db_session)

    assert (summary.users_created, summary.votes_created, summary.suggestions_created) == (0, 0, 0)
    assert _count(db_session, User) == users_before
    assert _count(db_session, UserVote) == votes_before
    assert _count(db_session, UtilityPointSuggestion) == suggestions_before


def test_demo_activity_refuses_outside_local(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every demo account shares one published password — it must not exist off a dev machine."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    get_settings.cache_clear()
    try:
        seed(db_session)
        summary = seed_demo_activity(db_session)
    finally:
        get_settings.cache_clear()

    assert summary.skipped is True
    assert _count(db_session, User) == 0
    assert _count(db_session, UserVote) == 0
    assert _count(db_session, UtilityPointSuggestion) == 0


# --- accounts (`make seed-users`) ------------------------------------------------------


@pytest.fixture
def admin_credentials(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Pin the two `ADMIN_*` settings on the cached instance.

    Set on the object rather than the environment because a developer's `backend/.env` supplies
    them from a *file*: `delenv` cannot hide those, so a test that cleared the env would pass in
    CI and fail on their machine (and vice versa).
    """
    password_hash = hash_password("seed-admin-pw-1")
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_email", "seed.admin@example.com")
    monkeypatch.setattr(settings, "admin_password_hash", password_hash)
    yield password_hash


def test_seed_accounts_creates_admin_and_dev_logins(
    db_session: Session, local_environment, admin_credentials: str
) -> None:
    summary = seed_accounts(db_session)

    assert summary.created == 1 + len(DEV_ACCOUNTS)
    assert summary.dev_accounts_skipped is False

    admin = db_session.scalar(select(User).where(User.email == "seed.admin@example.com"))
    assert admin is not None and admin.role == UserRole.ADMIN

    for spec in DEV_ACCOUNTS:
        user = db_session.scalar(select(User).where(User.email == spec.email))
        assert user is not None, spec.email
        assert user.role == spec.role
        # One password for all three — the admin's, so there is a single thing to remember.
        assert verify_password("seed-admin-pw-1", user.password_hash)


def test_seed_accounts_is_idempotent_and_never_updates(
    db_session: Session, local_environment, admin_credentials: str, monkeypatch
) -> None:
    seed_accounts(db_session)
    before = _count(db_session, User)

    # A rotated hash must not be written back over an account somebody already changed.
    monkeypatch.setattr(get_settings(), "admin_password_hash", hash_password("rotated-pw-9"))
    summary = seed_accounts(db_session)

    assert summary.created == 0
    assert _count(db_session, User) == before
    admin = db_session.scalar(select(User).where(User.email == "seed.admin@example.com"))
    assert verify_password("seed-admin-pw-1", admin.password_hash)


def test_seed_accounts_skips_dev_logins_outside_local(
    db_session: Session, admin_credentials: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guessable addresses sharing the admin's password must not exist off a dev machine."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_email", "seed.admin@example.com")
    monkeypatch.setattr(settings, "admin_password_hash", admin_credentials)
    try:
        summary = seed_accounts(db_session)
    finally:
        get_settings.cache_clear()

    # The admin is a production concern and still lands; the convenience logins do not.
    assert summary.created == 1
    assert summary.dev_accounts_skipped is True
    assert _count(db_session, User) == 1


def test_seed_accounts_noop_without_admin_hash(
    db_session: Session, local_environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything hangs off `ADMIN_PASSWORD_HASH` — unset, the whole layer does nothing."""
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_email", None)
    monkeypatch.setattr(settings, "admin_password_hash", None)

    summary = seed_accounts(db_session)

    assert summary.created == 0
    assert _count(db_session, User) == 0


def test_seed_creates_no_users(db_session: Session, local_environment) -> None:
    """The `seeded_db` fixture is built on `seed()` — an account here would exist in every test."""
    seed(db_session)
    assert _count(db_session, User) == 0
