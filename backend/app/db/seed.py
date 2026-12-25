"""Seed the database with the Berlin cluster, the tag set, and demo utility points.

Idempotent and non-destructive: every entity is get-or-created by its natural key, so
`make seed` is safe to run repeatedly. `seed(session)` is a pure function (no commit) so
integration tests can call it inside a rolled-back transaction; `main()` wraps it in a
committing `session_scope()` for the `python -m app.db.seed` CLI.

Reference data (`seed`) creates no users: accounts are their own layer, `seed_accounts`
(`make seed-users`), because the two are wanted at different times — a reseed of the map must not
touch logins, and provisioning the first admin must not depend on wanting 24 demo points. Nothing
about accounts runs unless `--users` is passed.

The CLI shapes. `--reference-only` stands alone; the others compose as layers:

    python -m app.db.seed --reference-only  # cluster and tags, no places
    python -m app.db.seed                 # reference data only        (make seed)
    python -m app.db.seed --users         # accounts only              (make seed-users)
    python -m app.db.seed --demo          # reference data + demo activity  (make seed-demo)
    python -m app.db.seed --users --demo  # both

`seed_demo_activity` is the third, **local-only** layer: demo accounts sharing one published
password, votes, and a pending moderation queue — everything a walkthrough needs and nothing the
test suite should see. It runs only from `python -m app.db.seed --demo` (`make seed-demo`), which
is why `seed()` keeps its user-free contract: the `seeded_db` fixture is built on it.
"""

import argparse
import datetime
import logging
import struct
import zlib
from dataclasses import dataclass, field

from geoalchemy2.elements import WKTElement
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import get_settings
from app.core.emails import normalize_email
from app.core.errors import APIError
from app.core.logging import configure_logging
from app.core.passwords import hash_password
from app.core.usernames import generate_username
from app.db.accounts import add_user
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
    UtilityPointImage,
    UtilityPointSuggestion,
    UtilityPointTag,
    VoteType,
)
from app.db.session import session_scope
from app.schemas.suggestions import (
    SuggestedData,
    SuggestedHours,
    SuggestedTag,
    SuggestRequest,
)

logger = logging.getLogger(__name__)

CLUSTER_NAME = "Berlin Agglomeration"
CLUSTER_TIMEZONE = "Europe/Berlin"
# The cluster's extent: Berlin proper plus Potsdam and the inner ring, as (W, S, E, N).
# A submitted coordinate outside it is a 400, and the app refuses it before sending — so this is a
# product boundary, not a tuning knob.
CLUSTER_BOUNDS = (12.80, 52.15, 13.95, 52.80)

# Machine key -> human display label. Keys follow the db_schema.dbml examples ('wifi',
# 'toilet').
TAGS: dict[str, str] = {
    "wifi": "Free WiFi",
    "toilet": "Public Toilet",
    "drinking_water": "Drinking Water",
    "device_charging": "Device Charging",
    "baby_changing": "Baby Changing",
    "cooling": "Cooling Spot",
    "dog_bowl": "Dog Bowl",
}

# day_of_week: 0 = Sunday .. 6 = Saturday (per db_schema.dbml).
_WEEKDAYS = (1, 2, 3, 4, 5)  # Mon-Fri
_ALL_DAYS = (0, 1, 2, 3, 4, 5, 6)
_MIDNIGHT = datetime.time(0, 0)


@dataclass(frozen=True)
class HoursSpec:
    """One operating-hours rule expanded across `days`."""

    days: tuple[int, ...]
    open: datetime.time = _MIDNIGHT
    close: datetime.time = _MIDNIGHT
    is_24h: bool = False


@dataclass(frozen=True)
class PointSpec:
    name: str
    lon: float
    lat: float
    tags: tuple[str, ...]
    # Optional short note per assigned tag, specific to this point (e.g. what charger types
    # the device_charging tag covers here). Keys must be a subset of `tags` (enforced below).
    tag_notes: dict[str, str] = field(default_factory=dict)
    description: str | None = None
    address: str | None = None
    fees_desc: str | None = None
    is_accessible: bool = False
    is_pet_allowed: bool = False
    # Set on the handful of points that stand in for a business having claimed its own entry: it is
    # what the *submitted by owner* search filter matches, and the card's "Verified by owner" chip.
    # The seed carries no proof documents — the flag is what a merged ownership claim would have
    # left behind.
    is_owner_verified: bool = False
    # Seasonal availability, inclusive months — `None` on both is year-round, which is
    # every other point here. Set as a pair; the DB check refuses half a season.
    season_start_month: int | None = None
    season_end_month: int | None = None
    hours: tuple[HoursSpec, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        # Catch note keys that don't name an assigned tag (typos, or a tag left out of `tags`)
        # at import time — otherwise _build_point would silently drop the note.
        unknown = set(self.tag_notes) - set(self.tags)
        if unknown:
            raise ValueError(
                f"PointSpec {self.name!r}: tag_notes keys not in tags: {sorted(unknown)}"
            )


# Demo points cover every tag and, deliberately, every "open now" shape the later search
# logic must handle: always-open (24h), no-hours (unknown), partial-week (closed weekends),
# an overnight span (close_time < open_time), and a plain daily schedule.
#
# Four properties of this set are *load-bearing for the tests*, so keep them when editing. The
# first two are asserted here, the last two serve UI tests, which drive a real app
# against a seeded backend and so cannot fabricate its own empty state:
#   - `baby_changing` and `dog_bowl` never co-occur on one point (test_search_filters uses that
#     pair as the AND-filter combination that must match nothing);
#   - nothing but Alexanderplatz itself sits within 600 m of Alexanderplatz (the tight-radius
#     case in test_search);
#   - `toilet` and `dog_bowl` never co-occur either (a UI test's empty category
#     pair);
#   - no owner-verified point is *both* pet-friendly and step-free (a UI test's
#     empty flag combination).
POINTS: tuple[PointSpec, ...] = (
    PointSpec(
        name="Alexanderplatz Public WiFi",
        description="Free public WiFi hotspot on the square.",
        address="Alexanderplatz, 10178 Berlin",
        lon=13.4132,
        lat=52.5219,
        tags=("wifi",),
        is_accessible=True,
        hours=(HoursSpec(days=_ALL_DAYS, is_24h=True),),  # always open
    ),
    PointSpec(
        name="Kottbusser Tor Drinking Fountain",
        description="Public drinking-water fountain.",
        address="Kottbusser Tor, 10999 Berlin",
        lon=13.4180,
        lat=52.4990,
        tags=("drinking_water",),
        is_accessible=True,
        is_pet_allowed=True,
        hours=(),  # no hours provided -> open state unknown
    ),
    PointSpec(
        name="Hauptbahnhof Public Toilets",
        description="Staffed public toilets with baby-changing facilities.",
        address="Europaplatz 1, 10557 Berlin",
        lon=13.3690,
        lat=52.5250,
        tags=("toilet", "baby_changing"),
        tag_notes={"toilet": "Wheelchair-accessible stall; €0.50 coin needed."},
        fees_desc="€0.50 per entry, coins only. Baby-changing is free.",
        is_accessible=True,
        hours=(  # weekdays only -> closed on weekends
            HoursSpec(days=_WEEKDAYS, open=datetime.time(6, 0), close=datetime.time(22, 0)),
        ),
    ),
    PointSpec(
        name="Friedrichshain Night Charging Café",
        description="Late-night café with power outlets and WiFi.",
        address="Revaler Str. 99, 10245 Berlin",
        lon=13.4530,
        lat=52.5075,
        tags=("device_charging", "wifi"),
        tag_notes={"device_charging": "Outlet only — bring your own charger."},
        fees_desc="Free for guests; one drink minimum after 22:00.",
        is_owner_verified=True,
        hours=(  # overnight span: opens 20:00, closes 04:00 next day
            HoursSpec(days=(5, 6), open=datetime.time(20, 0), close=datetime.time(4, 0)),
        ),
    ),
    PointSpec(
        name="Tiergarten Cooling & Dog Spot",
        description="Shaded cooling area with a dog water bowl.",
        address="Großer Tiergarten, 10785 Berlin",
        lon=13.3500,
        lat=52.5145,
        tags=("cooling", "dog_bowl"),
        is_pet_allowed=True,
        hours=(  # plain daily schedule
            HoursSpec(days=_ALL_DAYS, open=datetime.time(8, 0), close=datetime.time(20, 0)),
        ),
    ),
    PointSpec(
        name="Mauerpark Drinking Fountain",
        description="Fountain by the flea-market entrance, with a low bowl for dogs.",
        address="Bernauer Str. 63, 13355 Berlin",
        lon=13.4025,
        lat=52.5410,
        tags=("drinking_water", "dog_bowl"),
        is_pet_allowed=True,
        hours=(),
    ),
    PointSpec(
        name="Görlitzer Park Dog Bowl Station",
        description="Refill point with a permanent dog bowl next to the playground.",
        address="Görlitzer Str. 1, 10997 Berlin",
        lon=13.4380,
        lat=52.4950,
        tags=("dog_bowl", "drinking_water"),
        tag_notes={"dog_bowl": "Bowl is emptied overnight — refill from the tap."},
        is_pet_allowed=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(6, 0), close=datetime.time(22, 0)),),
    ),
    PointSpec(
        name="Zoologischer Garten Station Toilets",
        description="Staffed station toilets with a baby-changing table.",
        address="Hardenbergplatz 11, 10787 Berlin",
        lon=13.3325,
        lat=52.5070,
        tags=("toilet", "baby_changing"),
        tag_notes={"toilet": "€1.00 entry, redeemable against a purchase in the shop."},
        fees_desc="€1.00 entry, redeemable against a purchase in the station shop.",
        is_accessible=True,
        is_owner_verified=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(5, 0), close=datetime.time(23, 0)),),
    ),
    PointSpec(
        name="Potsdamer Platz Mall Charging Lounge",
        description="Seating area with charging pillars and air conditioning.",
        address="Alte Potsdamer Str. 7, 10785 Berlin",
        lon=13.3760,
        lat=52.5096,
        tags=("device_charging", "wifi", "cooling"),
        tag_notes={"device_charging": "USB-C and USB-A; no Schuko sockets."},
        fees_desc="Free to use; no purchase required.",
        is_accessible=True,
        is_owner_verified=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(10, 0), close=datetime.time(21, 0)),),
    ),
    PointSpec(
        name="Neukölln Library Study Corner",
        description="Quiet desks with sockets, WiFi and toilets on the same floor.",
        address="Karl-Marx-Str. 66, 12043 Berlin",
        lon=13.4390,
        lat=52.4810,
        tags=("wifi", "device_charging", "toilet"),
        is_accessible=True,
        hours=(HoursSpec(days=_WEEKDAYS, open=datetime.time(10, 0), close=datetime.time(19, 0)),),
    ),
    PointSpec(
        name="Charlottenburg Palace Garden Fountain",
        description="Drinking fountain inside the palace gardens.",
        address="Spandauer Damm 20, 14059 Berlin",
        lon=13.2960,
        lat=52.5210,
        tags=("drinking_water",),
        is_pet_allowed=True,
        # The demo set's one **seasonal** point, and the shape the fountain feed carries:
        # May–October, and no hours at all — so it also stands for the ordering rule, reading
        # `is_open_now: false` out of season where an hours-first evaluation would say `null`.
        season_start_month=5,
        season_end_month=10,
        hours=(),
    ),
    PointSpec(
        name="Tempelhofer Feld Water Point",
        description="Water point on the old runway; dog bowl attached.",
        address="Tempelhofer Damm, 12101 Berlin",
        lon=13.4020,
        lat=52.4730,
        tags=("drinking_water", "dog_bowl"),
        is_accessible=True,
        is_pet_allowed=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(6, 0), close=datetime.time(21, 0)),),
    ),
    PointSpec(
        name="Rathaus Schöneberg Baby Care Room",
        description="Dedicated baby-care room next to the accessible toilet.",
        address="John-F.-Kennedy-Platz, 10825 Berlin",
        lon=13.3430,
        lat=52.4840,
        tags=("baby_changing", "toilet"),
        tag_notes={"baby_changing": "Key from the reception desk in the entrance hall."},
        is_accessible=True,
        hours=(HoursSpec(days=_WEEKDAYS, open=datetime.time(8, 0), close=datetime.time(18, 0)),),
    ),
    PointSpec(
        name="Ostkreuz Station WiFi & Charging",
        description="Platform-level sockets and free station WiFi.",
        address="Sonntagstr. 2, 10245 Berlin",
        lon=13.4690,
        lat=52.5030,
        tags=("wifi", "device_charging"),
        is_accessible=True,
        hours=(HoursSpec(days=_ALL_DAYS, is_24h=True),),
    ),
    PointSpec(
        name="Volkspark Humboldthain Shade Grove",
        description="Deep shade under old trees; dog bowl by the northern path.",
        address="Hochstr. 39, 13357 Berlin",
        lon=13.3840,
        lat=52.5460,
        tags=("cooling", "dog_bowl"),
        is_pet_allowed=True,
        hours=(),
    ),
    PointSpec(
        name="Spandau Altstadt Public Toilet",
        description="Automated public toilet on the pedestrian street.",
        address="Carl-Schurz-Str. 2, 13597 Berlin",
        lon=13.2010,
        lat=52.5350,
        tags=("toilet",),
        is_accessible=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(8, 0), close=datetime.time(20, 0)),),
    ),
    PointSpec(
        name="Wedding Community Cooling Room",
        description="Air-conditioned room opened during heat warnings; water and WiFi.",
        address="Pankstr. 47, 13357 Berlin",
        lon=13.3620,
        lat=52.5490,
        tags=("cooling", "drinking_water", "wifi"),
        tag_notes={"cooling": "Open on heat-warning days; check the notice on the door."},
        is_accessible=True,
        hours=(HoursSpec(days=_WEEKDAYS, open=datetime.time(9, 0), close=datetime.time(17, 0)),),
    ),
    PointSpec(
        name="Treptower Park Riverside Bowl",
        description="Dog bowl kept filled by the kiosk on the Spree promenade.",
        address="Puschkinallee, 12435 Berlin",
        lon=13.4690,
        lat=52.4880,
        tags=("dog_bowl",),
        is_pet_allowed=True,
        hours=(),
    ),
    PointSpec(
        name="Südkreuz Station Night Toilets",
        description="Toilets that stay open through the night for late arrivals.",
        address="Hildegard-Knef-Platz 1, 10829 Berlin",
        lon=13.3650,
        lat=52.4750,
        tags=("toilet",),
        is_accessible=True,
        hours=(  # overnight span, every day
            HoursSpec(days=_ALL_DAYS, open=datetime.time(22, 0), close=datetime.time(6, 0)),
        ),
    ),
    PointSpec(
        name="Kreuzberg Late-Night Kiosk Charging",
        description="Kiosk with an outdoor socket bar and open WiFi.",
        address="Oranienstr. 190, 10999 Berlin",
        lon=13.4230,
        lat=52.4970,
        tags=("device_charging", "wifi"),
        hours=(  # overnight span, Thu-Sat only
            HoursSpec(days=(4, 5, 6), open=datetime.time(18, 0), close=datetime.time(3, 0)),
        ),
    ),
    PointSpec(
        name="Botanischer Garten Misting Area",
        description="Misting installation and a drinking tap near the greenhouses.",
        address="Königin-Luise-Str. 6, 14195 Berlin",
        lon=13.3050,
        lat=52.4510,
        tags=("cooling", "drinking_water"),
        is_accessible=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(9, 0), close=datetime.time(19, 0)),),
    ),
    PointSpec(
        name="Friedrichstraße Station Baby Changing",
        description="Changing table inside the accessible toilet on the main concourse.",
        address="Georgenstr. 14, 10117 Berlin",
        lon=13.3870,
        lat=52.5200,
        tags=("baby_changing", "toilet"),
        is_accessible=True,
        hours=(HoursSpec(days=_ALL_DAYS, open=datetime.time(6, 0), close=datetime.time(23, 0)),),
    ),
    # The last two are the *showcase* points: every card field filled, with gallery images
    # (`DEMO_IMAGES` below). Both are businesses that claimed their own entry, which is the story
    # the card's "Verified by owner" chip tells.
    # ⚠️ The names are invented; the addresses are real streets. Anything published from these
    # screenshots must read as sample data, not as a listing of an actual business.
    PointSpec(
        name="Café Kranzberg",
        description="Corner café with sockets at every table, fast WiFi and a bowl by the door.",
        address="An der Spandauer Brücke 8, 10178 Berlin",
        lon=13.4020,
        lat=52.5232,
        # No `toilet` here on purpose: a UI test can use toilet+dog_bowl as the
        # tag pair that must match nothing.
        tags=("wifi", "device_charging", "dog_bowl"),
        tag_notes={
            "wifi": "Open network, no password — ask at the counter if it drops.",
            "device_charging": "Schuko sockets at every table, plus two USB-C ports at the bar.",
            "dog_bowl": "Fresh water bowl by the entrance, refilled through the day.",
        },
        fees_desc="Free for guests — one drink minimum if you stay to work.",
        is_owner_verified=True,
        is_pet_allowed=True,
        # Step at the door (an Altbau corner unit). Also load-bearing — see the Späti below.
        is_accessible=False,
        hours=(
            HoursSpec(days=_WEEKDAYS, open=datetime.time(7, 30), close=datetime.time(19, 0)),
            HoursSpec(days=(0, 6), open=datetime.time(9, 0), close=datetime.time(18, 0)),
        ),
    ),
    PointSpec(
        name="Späti am Monbijoupark",
        description="Late-night kiosk with a charging bar by the window and WiFi for customers.",
        address="Oranienburger Str. 4, 10178 Berlin",
        lon=13.3993,
        lat=52.5236,
        tags=("device_charging", "wifi", "drinking_water"),
        tag_notes={
            "device_charging": "Charging bar along the window seat — Schuko and USB-A.",
            "wifi": "Free for customers; the password is printed on the receipt.",
            "drinking_water": "Tap-water refill at the counter, free with any purchase.",
        },
        fees_desc="Charging and WiFi are free. Water refill is free with any purchase.",
        is_owner_verified=True,
        is_accessible=True,
        # ⚠️ Pets off, and the café above is step-free off, so that *no* owner-verified point is
        # both — the combination a UI test can use to reach the empty state.
        is_pet_allowed=False,
        hours=(  # overnight span, every day
            HoursSpec(days=_ALL_DAYS, open=datetime.time(8, 0), close=datetime.time(2, 0)),
        ),
    ),
)


@dataclass
class SeedSummary:
    cluster_created: bool
    tags_created: int
    points_created: int
    points_skipped: int


def _get_or_create_cluster(session: Session) -> tuple[Cluster, bool]:
    cluster = session.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    if cluster is not None:
        return cluster, False
    min_lon, min_lat, max_lon, max_lat = CLUSTER_BOUNDS
    cluster = Cluster(
        name=CLUSTER_NAME,
        timezone=CLUSTER_TIMEZONE,
        min_lon=min_lon,
        min_lat=min_lat,
        max_lon=max_lon,
        max_lat=max_lat,
    )
    session.add(cluster)
    session.flush()
    return cluster, True


def _get_or_create_tags(session: Session) -> tuple[dict[str, Tag], int]:
    tags: dict[str, Tag] = {}
    created = 0
    for name, display_name in TAGS.items():
        tag = session.scalar(select(Tag).where(Tag.name == name))
        if tag is None:
            tag = Tag(name=name, display_name=display_name)
            session.add(tag)
            created += 1
        tags[name] = tag
    session.flush()
    return tags, created


def _build_point(spec: PointSpec, cluster: Cluster, tags: dict[str, Tag]) -> UtilityPoint:
    return UtilityPoint(
        name=spec.name,
        description=spec.description,
        address=spec.address,
        geom=WKTElement(f"POINT({spec.lon} {spec.lat})", srid=4326),
        cluster_id=cluster.id,
        fees_desc=spec.fees_desc,
        season_start_month=spec.season_start_month,
        season_end_month=spec.season_end_month,
        is_accessible=spec.is_accessible,
        is_pet_allowed=spec.is_pet_allowed,
        is_owner_verified=spec.is_owner_verified,
        tag_links=[
            UtilityPointTag(tag=tags[key], description=spec.tag_notes.get(key)) for key in spec.tags
        ],
        operating_hours=[
            OperatingHours(
                day_of_week=day,
                is_24h=rule.is_24h,
                open_time=rule.open,
                close_time=rule.close,
            )
            for rule in spec.hours
            for day in rule.days
        ],
    )


def seed_reference(session: Session) -> SeedSummary:
    """Insert the Berlin cluster and the tag set, and no places. Idempotent; does not commit.

    For a database whose places all come from the open data, such as production.
    """
    _, cluster_created = _get_or_create_cluster(session)
    _, tags_created = _get_or_create_tags(session)
    logger.info(
        "reference seed complete: cluster_created=%s tags_created=%d",
        cluster_created,
        tags_created,
    )
    return SeedSummary(cluster_created, tags_created, points_created=0, points_skipped=0)


def seed(session: Session) -> SeedSummary:
    """Insert the Berlin cluster, tag set, and demo points. Idempotent; does not commit."""
    cluster, cluster_created = _get_or_create_cluster(session)
    tags, tags_created = _get_or_create_tags(session)

    points_created = 0
    points_skipped = 0
    for spec in POINTS:
        # Get-or-create by name: an existing point is left untouched — so edits to a spec's
        # data (tags, hours, tag_notes) do NOT propagate to a DB that was already seeded.
        # To see spec changes locally, reseed from a clean DB (`docker compose down -v`).
        exists = session.scalar(
            select(UtilityPoint.id).where(
                UtilityPoint.cluster_id == cluster.id,
                UtilityPoint.name == spec.name,
            )
        )
        if exists is not None:
            points_skipped += 1
            continue
        session.add(_build_point(spec, cluster, tags))
        points_created += 1
    session.flush()

    summary = SeedSummary(
        cluster_created=cluster_created,
        tags_created=tags_created,
        points_created=points_created,
        points_skipped=points_skipped,
    )
    logger.info(
        "seed complete: cluster_created=%s tags_created=%d points_created=%d points_skipped=%d",
        summary.cluster_created,
        summary.tags_created,
        summary.points_created,
        summary.points_skipped,
    )
    return summary


# --------------------------------------------------------------------------------------
# Accounts (opt-in: `make seed-users`)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AccountSpec:
    email: str
    role: UserRole


# The fixed dev logins, alongside the env-driven admin and sharing its `ADMIN_PASSWORD_HASH` —
# one password to remember for all three. **Local-only** for exactly that reason: the addresses are
# guessable, so anywhere reachable they would turn one leaked password into a MODERATOR login as
# well as the admin's. `seed_accounts` is what enforces it.
DEV_ACCOUNTS: tuple[AccountSpec, ...] = (
    AccountSpec("moderator@moderator.com", UserRole.MODERATOR),
    AccountSpec("test@test.com", UserRole.USER),
)


@dataclass
class AccountsSummary:
    created: int
    dev_accounts_skipped: bool = False


def _bootstrap_account(
    session: Session,
    *,
    email: str,
    password_hash: str,
    role: UserRole,
) -> bool:
    """Get-or-create one account from a *pre-computed* hash. Idempotent; never updates.

    Returns True only when a row is inserted. Does not commit (caller owns the transaction).
    """
    email = normalize_email(email)

    existing = session.scalar(select(User.id).where(User.email == email))
    if existing is not None:
        logger.info("account already exists, leaving unchanged: email=%s", email)
        return False

    session.add(
        User(
            email=email,
            username=generate_username(email),
            password_hash=password_hash,
            role=role,
        )
    )
    session.flush()
    logger.info("bootstrapped account: email=%s role=%s", email, role.value)
    return True


def bootstrap_admin(
    session: Session,
    *,
    email: str | None = None,
    password_hash: str | None = None,
) -> bool:
    """Get-or-create the initial ADMIN from a *pre-computed* password hash. Idempotent.

    `email`/`password_hash` default to `settings.admin_email` / `settings.admin_password_hash`.
    A no-op returning False when either is unset (bootstrap is opt-in) or the account already
    exists; returns True only when a new admin row is inserted. Does not commit (caller owns the
    transaction). The hash is precomputed by the operator (`python -m app.core.passwords ...`),
    so plaintext never reaches this process.

    This is first-run provisioning only: it never *updates* an existing admin. Re-running with a
    changed `ADMIN_PASSWORD_HASH` is a deliberate no-op — rotate the password via
    `POST /auth/change-password`, not by re-seeding.
    """
    settings = get_settings()
    email = email if email is not None else settings.admin_email
    password_hash = password_hash if password_hash is not None else settings.admin_password_hash
    if not email or not password_hash:
        return False
    return _bootstrap_account(
        session, email=email, password_hash=password_hash, role=UserRole.ADMIN
    )


def seed_accounts(session: Session) -> AccountsSummary:
    """The user seed: the env-driven initial ADMIN, plus `DEV_ACCOUNTS` under ENVIRONMENT=local.

    Opt-in (`make seed-users`) and kept out of `seed()`, whose user-free contract the `seeded_db`
    fixture depends on. Idempotent throughout — every account is get-or-created by email and none
    is ever updated, so a reseed cannot overwrite a password somebody has since rotated.

    All of it hangs off `ADMIN_PASSWORD_HASH`: with the env vars unset this is a no-op, which is
    the intended production default (provision the first admin deliberately, or not at all).
    Does not commit; the caller owns the transaction.
    """
    settings = get_settings()
    created = int(bootstrap_admin(session))

    if settings.environment != "local":
        logger.warning("dev accounts skipped: environment=%s (local only)", settings.environment)
        return AccountsSummary(created, dev_accounts_skipped=True)

    password_hash = settings.admin_password_hash
    if not password_hash:
        logger.warning("dev accounts skipped: ADMIN_PASSWORD_HASH is unset")
        return AccountsSummary(created, dev_accounts_skipped=True)

    for spec in DEV_ACCOUNTS:
        created += int(
            _bootstrap_account(
                session, email=spec.email, password_hash=password_hash, role=spec.role
            )
        )

    logger.info("accounts seeded: created=%d", created)
    return AccountsSummary(created)


# --------------------------------------------------------------------------------------
# Demo activity (opt-in: `make seed-demo`)
# --------------------------------------------------------------------------------------

# Shared plaintext for every demo account — deliberately printable in the docs, which is
# exactly why `seed_demo_activity` refuses to run outside ENVIRONMENT=local.
DEMO_PASSWORD = "DemoPass!2026"


@dataclass(frozen=True)
class DemoAccountSpec:
    email: str
    name: str
    surname: str
    role: UserRole = UserRole.USER


# The first entry is the demo moderator (the account that works the queue); the second is the
# demo contributor whose pending suggestions fill it. The rest exist to give votes a spread.
DEMO_ACCOUNTS: tuple[DemoAccountSpec, ...] = (
    DemoAccountSpec("demo.moderator@example.com", "Mara", "Keller", UserRole.MODERATOR),
    DemoAccountSpec("demo.user@example.com", "Tomas", "Weber"),
    DemoAccountSpec("demo.ines@example.com", "Ines", "Roth"),
    DemoAccountSpec("demo.pavel@example.com", "Pavel", "Novak"),
    DemoAccountSpec("demo.sofia@example.com", "Sofia", "Ricci"),
    DemoAccountSpec("demo.jonas@example.com", "Jonas", "Lind"),
)
DEMO_MODERATOR_EMAIL = DEMO_ACCOUNTS[0].email
DEMO_CONTRIBUTOR_EMAIL = DEMO_ACCOUNTS[1].email


@dataclass
class DemoActivitySummary:
    users_created: int
    votes_created: int
    suggestions_created: int
    skipped: bool = False


def _demo_suggestions(cluster_id: int, points: list[UtilityPoint]) -> list[SuggestRequest]:
    """The pending queue, built through the wire schema.

    Constructing `SuggestRequest` rather than hand-writing JSONB is the point: `apply_suggestion`
    re-validates a stored row through this same model, so anything this function can build is
    guaranteed to still be mergeable when the demo moderator approves it.
    """
    by_name = {point.name: point for point in points}

    def target(name: str, fallback: int) -> UtilityPoint:
        # Fall back positionally: a demo DB where someone already deleted the named point should
        # still get a queue rather than a KeyError.
        return by_name.get(name) or points[fallback]

    edit_target = target("Kottbusser Tor Drinking Fountain", 0)
    delete_target = target("Spandau Altstadt Public Toilet", -1)
    return [
        SuggestRequest(
            suggestion_type=SuggestionType.CREATE_POINT,
            suggested_data=SuggestedData(
                name="Wilmersdorf Rooftop Charging Deck",
                description="Rooftop terrace with sockets, shade sails and free WiFi.",
                address="Blissestr. 5, 10713 Berlin",
                coordinates=[13.3130, 52.4870],
                cluster_id=cluster_id,
                is_accessible=True,
                tags=[
                    SuggestedTag(name="device_charging", description="Sockets along the railing."),
                    SuggestedTag(name="wifi"),
                    SuggestedTag(name="cooling"),
                ],
                operating_hours=[
                    SuggestedHours(
                        day_of_week=day,
                        open_time=datetime.time(11, 0),
                        close_time=datetime.time(23, 0),
                    )
                    for day in _ALL_DAYS
                ],
            ),
        ),
        SuggestRequest(
            suggestion_type=SuggestionType.EDIT_POINT,
            target_point_id=edit_target.id,
            suggested_data=SuggestedData(
                description="Fountain runs from April to October; frost-shut in winter.",
                fees_desc="Free.",
                tags=[
                    SuggestedTag(name="drinking_water"),
                    SuggestedTag(name="dog_bowl", description="Bowl chained to the base."),
                ],
            ),
        ),
        SuggestRequest(
            suggestion_type=SuggestionType.DELETE_POINT,
            target_point_id=delete_target.id,
        ),
    ]


def _get_or_create_demo_users(session: Session) -> tuple[dict[str, User], int]:
    """Get-or-create every demo account by email. All share one hash of `DEMO_PASSWORD`."""
    users: dict[str, User] = {}
    created = 0
    password_hash: str | None = None
    for spec in DEMO_ACCOUNTS:
        email = normalize_email(spec.email)
        user = session.scalar(select(User).where(User.email == email))
        if user is None:
            if password_hash is None:
                password_hash = hash_password(DEMO_PASSWORD)  # argon2 is slow; hash once
            user = add_user(
                session,
                email=email,
                role=spec.role,
                password_hash=password_hash,
                name=spec.name,
                surname=spec.surname,
            )
            created += 1
        users[spec.email] = user
    session.flush()
    return users, created


# The showcase points' ratings are **stated, not generated**. They sit ~600 m from `SIM_LOCATION`,
# so they head the distance-sorted Home list and are the cards a demo or a screenshot actually
# opens — and the spread formula below happened to answer 1 like / 2 dislikes for Café Kranzberg,
# i.e. a red 33% on the first card anyone sees. 5/1 is deliberately not 6/0: a place with no
# dislike at all reads as seeded rather than rated. Six demo accounts, so 5 + 1 uses each exactly
# once, which is the most this table can ask for.
SHOWCASE_VOTES: dict[str, tuple[int, int]] = {
    "Café Kranzberg": (5, 1),
    "Späti am Monbijoupark": (5, 1),
}


def _seed_demo_votes(session: Session, users: dict[str, User], points: list[UtilityPoint]) -> int:
    """Spread LIKE/DISLIKE over the points, then recompute the denormalized counts."""
    voters = [users[spec.email] for spec in DEMO_ACCOUNTS]
    created = 0
    for index, point in enumerate(points):
        # Deterministic, uneven distribution — enough spread that sorting by LIKES is a demo.
        likes = (index * 5 + 3) % (len(voters) + 1)
        dislikes = min((index * 2) % 3, len(voters) - likes)
        if point.name in SHOWCASE_VOTES:
            likes, dislikes = SHOWCASE_VOTES[point.name]
        for offset, voter in enumerate(voters[: likes + dislikes]):
            existing = session.get(UserVote, (voter.id, point.id))
            if existing is not None:
                continue
            session.add(
                UserVote(
                    user_id=voter.id,
                    utility_point_id=point.id,
                    vote_type=VoteType.LIKE if offset < likes else VoteType.DISLIKE,
                )
            )
            created += 1
    session.flush()

    # Recompute from the rows rather than counting as we insert, so a re-run over a partially
    # voted DB still lands on the truth. A LIKE is also a freshness signal (the contract:
    # `last_confirmed_at`, never `updated_at`).
    tallies = session.execute(
        select(
            UserVote.utility_point_id,
            func.count().filter(UserVote.vote_type == VoteType.LIKE),
            func.count().filter(UserVote.vote_type == VoteType.DISLIKE),
            func.max(UserVote.updated_at).filter(UserVote.vote_type == VoteType.LIKE),
        ).group_by(UserVote.utility_point_id)
    ).all()
    by_id = {point.id: point for point in points}
    for point_id, like_count, dislike_count, last_liked_at in tallies:
        point = by_id.get(point_id)
        if point is None:
            continue
        point.like_count = like_count
        point.dislike_count = dislike_count
        point.last_confirmed_at = last_liked_at
    session.flush()
    return created


def _seed_demo_suggestions(session: Session, author: User, requests: list[SuggestRequest]) -> int:
    """Insert the pending queue. No S3 keys, so seeding never touches object storage."""
    existing = session.scalar(
        select(func.count())
        .select_from(UtilityPointSuggestion)
        .where(UtilityPointSuggestion.user_id == author.id)
    )
    if existing:
        return 0
    for request in requests:
        session.add(
            UtilityPointSuggestion(
                user_id=author.id,
                suggestion_type=request.suggestion_type,
                target_point_id=request.target_point_id,
                suggested_data=(
                    request.suggested_data.model_dump(mode="json", exclude_none=True)
                    if request.suggested_data is not None
                    else None
                ),
                status=SuggestionStatus.PENDING,
            )
        )
    session.flush()
    return len(requests)


# Which demo points get images, and how many. A handful only: the card's gallery is what needs
# demoing, not every list tile. Counts are even because the gallery is a two-column grid.
DEMO_IMAGES: dict[str, int] = {
    "Friedrichshain Night Charging Café": 2,
    "Hauptbahnhof Public Toilets": 2,
    "Café Kranzberg": 2,
    "Späti am Monbijoupark": 2,
}

# Gradient ends for the generated placeholders, cycled per image (RGB).
_DEMO_IMAGE_COLORS: tuple[tuple[tuple[int, int, int], tuple[int, int, int]], ...] = (
    ((38, 62, 92), (86, 124, 138)),
    ((92, 62, 48), (152, 116, 84)),
    ((44, 74, 62), (110, 148, 116)),
)


def _demo_image_png(
    width: int, height: int, top: tuple[int, int, int], bottom: tuple[int, int, int]
) -> bytes:
    """Encode a vertical two-tone gradient as an 8-bit RGB PNG, with no dependencies.

    A placeholder that is unmistakably not a photograph beats a stock image pretending to be one.
    """
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # PNG filter type 0 (None) for this scanline
        ratio = y / max(height - 1, 1)
        row = tuple(round(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3))
        for x in range(width):
            shade = 0.82 + 0.18 * (x / max(width - 1, 1))
            raw.extend(round(channel * shade) for channel in row)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def _demo_image_bytes(index: int, point_id: int) -> bytes:
    """The generated PNG for one demo image."""
    top, bottom = _DEMO_IMAGE_COLORS[(point_id + index) % len(_DEMO_IMAGE_COLORS)]
    return _demo_image_png(640, 480, top, bottom)


def _seed_demo_images(session: Session, uploader: User, points: list[UtilityPoint]) -> int:
    """Give a handful of demo points photos, uploaded into the bucket. Idempotent.

    ⚠️ **The one part of seeding that touches storage.** Everything else is pure DB, and the demo
    suggestions deliberately carry no S3 keys — but a point card's gallery cannot be demoed without
    objects a presigned GET can actually resolve. Storage being unreachable is therefore a
    *warning*, not a failure: `make seed-demo` still produces a usable database without photos.

    Keys are written straight into the confirmed namespace under the uploader's own prefix, which
    is exactly where a merged suggestion would have left them — so the entitlement predicates in
    `app.core.storage` still hold for anything that later edits these points.
    """
    by_name = {point.name: point for point in points}
    created = 0
    for name, count in DEMO_IMAGES.items():
        point = by_name.get(name)
        if point is None or point.images:
            continue
        for index in range(count):
            data = _demo_image_bytes(index, point.id)
            # Stable key (no uuid), so a re-run against a bucket that already has the object
            # overwrites it rather than orphaning one.
            key = storage.confirmed_key(
                f"{storage.staging_prefix_for('IMAGE', uploader.id)}demo_{point.id}_{index}.png"
            )
            try:
                storage.put_object(key, data, "image/png")
            except APIError:
                logger.warning(
                    "demo images skipped: object storage unreachable (is `make up` running?)"
                )
                return created
            session.add(
                UtilityPointImage(utility_point_id=point.id, s3_key=key, uploaded_by=uploader.id)
            )
            created += 1
    session.flush()
    return created


def seed_demo_activity(session: Session) -> DemoActivitySummary:
    """Add demo accounts, votes, and a pending moderation queue on top of `seed`. Idempotent.

    Opt-in (`make seed-demo`) and **local-only**: every account shares one published password, so
    running this anywhere reachable would hand out a MODERATOR login. Outside
    `ENVIRONMENT=local` it logs and returns a no-op summary rather than raising — a demo seed is
    never worth failing a deploy over.

    Does not commit; the caller owns the transaction. Requires `seed(session)` to have run.
    """
    settings = get_settings()
    if settings.environment != "local":
        logger.warning(
            "demo activity seed skipped: environment=%s (local only)", settings.environment
        )
        return DemoActivitySummary(0, 0, 0, skipped=True)

    cluster = session.scalar(select(Cluster).where(Cluster.name == CLUSTER_NAME))
    if cluster is None:
        raise RuntimeError(f"cluster {CLUSTER_NAME!r} not found — run seed() first")
    points = list(
        session.scalars(
            select(UtilityPoint)
            .where(UtilityPoint.cluster_id == cluster.id, UtilityPoint.is_active.is_(True))
            .order_by(UtilityPoint.id)
        ).all()
    )

    users, users_created = _get_or_create_demo_users(session)
    votes_created = _seed_demo_votes(session, users, points)
    suggestions_created = _seed_demo_suggestions(
        session,
        users[DEMO_CONTRIBUTOR_EMAIL],
        _demo_suggestions(cluster.id, points),
    )
    images_created = _seed_demo_images(session, users[DEMO_CONTRIBUTOR_EMAIL], points)

    summary = DemoActivitySummary(users_created, votes_created, suggestions_created)
    logger.info(
        "demo activity seeded: users_created=%d votes_created=%d suggestions_created=%d "
        "images_created=%d",
        summary.users_created,
        summary.votes_created,
        summary.suggestions_created,
        images_created,
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the database with demo data.")
    parser.add_argument(
        "--reference-only",
        action="store_true",
        help="seed only the cluster and the tags, no places",
    )
    parser.add_argument(
        "--users",
        action="store_true",
        help="seed accounts instead: the initial ADMIN plus the fixed dev logins (local only)",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="also seed demo accounts, votes and a pending moderation queue (local only)",
    )
    args = parser.parse_args()
    if args.reference_only and (args.users or args.demo):
        parser.error("--reference-only cannot be combined with --users or --demo")

    settings = get_settings()
    configure_logging(
        settings.log_level,
        log_sql=settings.log_sql,
        service=f"{settings.app_name} (seed)",
        environment=settings.environment,
        release=settings.release,
    )
    with session_scope() as session:
        if args.reference_only:
            seed_reference(session)
            return
        # `--users` alone is the accounts-only mode; `--demo` needs the points it votes on, so it
        # brings the reference data back whichever other flags are set.
        if args.demo or not args.users:
            seed(session)
        if args.users:
            seed_accounts(session)
        if args.demo:
            seed_demo_activity(session)


if __name__ == "__main__":
    main()
