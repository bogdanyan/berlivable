"""SQLAlchemy ORM models for the utility-map domain.

Mirrors the schema in `docs/db_schema.dbml` (the source of truth). Tables register on
`Base.metadata`, which Alembic autogenerate targets; importing this module (done in
`alembic/env.py`) is what makes the tables visible to migrations.

Notes:
- Coordinates (`utility_points.geom`, SRID 4326) are the spatial source of truth; the GiST
  index is emitted by GeoAlchemy2 (`spatial_index=True`, the default).
- Timestamps are naive `TIMESTAMP` to match the DBML; "open now" is evaluated in the
  cluster timezone at query time, not stored per-column.
"""

import datetime
import enum

from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

# --------------------------------------------------------------------------------------
# Enums (native Postgres enum types; names match the DBML)
# --------------------------------------------------------------------------------------


class UserRole(enum.Enum):
    USER = "USER"
    MODERATOR = "MODERATOR"
    ADMIN = "ADMIN"


class VoteType(enum.Enum):
    LIKE = "LIKE"
    DISLIKE = "DISLIKE"


class SuggestionStatus(enum.Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class SuggestionType(enum.Enum):
    CREATE_POINT = "CREATE_POINT"
    EDIT_POINT = "EDIT_POINT"
    DELETE_POINT = "DELETE_POINT"


class ImportRunStatus(enum.Enum):
    """An import's lifecycle. `RUNNING → PLANNED → APPLYING → DONE | FAILED`, plus `CANCELLED`.

    The first three are the **in-flight** set: exactly one run per source may sit in them (see
    `ImportRun`). `PLANNED` is in flight because a plan awaiting approval is a claim on the source —
    a second plan built beside it would let an admin apply the older of two, which is the thing
    the single-flight rule exists to prevent. `CANCELLED` is how that claim is given up without
    applying.
    """

    RUNNING = "RUNNING"
    PLANNED = "PLANNED"
    APPLYING = "APPLYING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ImportItemStatus(enum.Enum):
    """One planned record's fate. `SKIPPED` covers both "nothing to do" and "not decided"."""

    PLANNED = "PLANNED"
    APPLIED = "APPLIED"
    SKIPPED = "SKIPPED"
    STALE = "STALE"
    FAILED = "FAILED"


class ImportItemDecision(enum.Enum):
    """A human's answer on an item that cannot be decided automatically (rules 4 and 5)."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


# Store enum *values* (not member names, though here they coincide) for stability.
_user_role_enum = Enum(UserRole, name="user_role", values_callable=lambda e: [m.value for m in e])
_vote_type_enum = Enum(VoteType, name="vote_type", values_callable=lambda e: [m.value for m in e])
_suggestion_status_enum = Enum(
    SuggestionStatus, name="suggestion_status", values_callable=lambda e: [m.value for m in e]
)
_suggestion_type_enum = Enum(
    SuggestionType, name="suggestion_type", values_callable=lambda e: [m.value for m in e]
)
_import_run_status_enum = Enum(
    ImportRunStatus, name="import_run_status", values_callable=lambda e: [m.value for m in e]
)
_import_item_status_enum = Enum(
    ImportItemStatus, name="import_item_status", values_callable=lambda e: [m.value for m in e]
)
_import_item_decision_enum = Enum(
    ImportItemDecision, name="import_item_decision", values_callable=lambda e: [m.value for m in e]
)

#: The statuses that hold the single-flight lock, as the partial index's predicate. Written out
#: once here so the model, the migration and `app.ingest.runner` cannot disagree about it.
IN_FLIGHT_RUN_STATUSES = (
    ImportRunStatus.RUNNING,
    ImportRunStatus.PLANNED,
    ImportRunStatus.APPLYING,
)
IN_FLIGHT_RUN_PREDICATE = "status IN ('RUNNING', 'PLANNED', 'APPLYING')"


# --------------------------------------------------------------------------------------
# Core tables
# --------------------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"
    # Explicitly named so the insert-retry in app.routers.users can tell a username collision
    # apart from an email one via the IntegrityError's constraint_name.
    __table_args__ = (UniqueConstraint("username", name="uq_users_username"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    # Public handle (supplied or generated); always present, unique via uq_users_username.
    username: Mapped[str] = mapped_column(String, nullable=False)
    # Optional real-name profile; NULL when the source (Google/bootstrap/admin-provision) has none.
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    surname: Mapped[str | None] = mapped_column(String, nullable=True)
    # NULL = Google-only account (no local login).
    password_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    role: Mapped[UserRole] = mapped_column(
        _user_role_enum, nullable=False, server_default=UserRole.USER.value
    )
    # Bumped on role change / logout / deactivation; embedded in the issued JWT for revocation.
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    # Reversible account suspension. Contributions survive it — a deactivated account simply
    # cannot authenticate; see `app.db.accounts.set_user_active` for the flag-plus-bump rule.
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())


class Cluster(Base):
    __tablename__ = "clusters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    timezone: Mapped[str] = mapped_column(
        String, nullable=False, server_default=text("'Europe/Berlin'")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # The cluster's extent as a bounding box — what a submitted coordinate is checked against
    # (`suggestions._validate_within_bounds`) and what a client reads off `GET /clusters` so
    # it can refuse the same spot before spending a request.
    # ⚠️ **Nullable, and all four together**: a cluster with no box imposes no limit. That is the
    # honest state for a region nobody has drawn yet, and it keeps the check from silently
    # rejecting everything if only some of the four are set.
    min_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_lat: Mapped[float | None] = mapped_column(Float, nullable=True)

    points: Mapped[list["UtilityPoint"]] = relationship(back_populates="cluster")

    @property
    def has_bounds(self) -> bool:
        return None not in (self.min_lon, self.min_lat, self.max_lon, self.max_lat)

    def contains(self, *, lon: float, lat: float) -> bool:
        """Whether a coordinate falls inside the box. A cluster with no box contains everything."""
        if not self.has_bounds:
            return True
        return (
            self.min_lon <= lon <= self.max_lon  # type: ignore[operator]
            and self.min_lat <= lat <= self.max_lat  # type: ignore[operator]
        )


class UtilityPoint(Base):
    __tablename__ = "utility_points"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    geom: Mapped[object] = mapped_column(Geometry(geometry_type="POINT", srid=4326), nullable=False)
    cluster_id: Mapped[int] = mapped_column(Integer, ForeignKey("clusters.id"), nullable=False)
    fees_desc: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Seasonal availability, month granularity — that is what the sources carry
    # ("May to October") and a date would be false precision. **Both null = year-round**.
    # Wrapping is legal: 11 -> 3 is a winter season. The pair is
    # both-or-neither, enforced by `ck_utility_points_season_months`.
    season_start_month: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    season_end_month: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)

    is_accessible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    is_pet_allowed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    is_owner_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    like_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    dislike_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    created_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())
    last_confirmed_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    cluster: Mapped["Cluster"] = relationship(back_populates="points")
    # The single way to reach a point's tags: an association object carrying the tag plus the
    # optional per-point, per-tag description. Reach the `Tag` via `link.tag`.
    tag_links: Mapped[list["UtilityPointTag"]] = relationship(
        back_populates="point", cascade="all, delete-orphan", passive_deletes=True
    )
    operating_hours: Mapped[list["OperatingHours"]] = relationship(
        back_populates="point", cascade="all, delete-orphan", passive_deletes=True
    )
    images: Mapped[list["UtilityPointImage"]] = relationship(
        back_populates="point", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (
        CheckConstraint(
            "(season_start_month IS NULL AND season_end_month IS NULL) OR "
            "(season_start_month BETWEEN 1 AND 12 AND season_end_month BETWEEN 1 AND 12)",
            name="ck_utility_points_season_months",
        ),
    )


# --------------------------------------------------------------------------------------
# Tags (many-to-many)
# --------------------------------------------------------------------------------------


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String, nullable=False)


class UtilityPointTag(Base):
    """One row of the point<->tag join table, modeled as an **association object**.

    A plain many-to-many would hand back bare `Tag` objects and hide this join row. We model
    the row as its own class because it carries data of its own — `description`, the note for
    *this point's* use of *this tag* (e.g. charger types). That extra column is the whole
    reason the association object exists.

    It links two ways: `point` / `tag` turn the FK ids into objects, so reaching a tag is two
    hops — `point.tag_links` (these rows) -> `link.tag` (the shared Tag) -> `.name`, with the
    per-point note on the middle hop as `link.description`. This is the *only* path to a
    point's tags (there is no `secondary=` many-to-many); tag AND-filtering in search is raw
    `EXISTS`, not a relationship.

    Write by attaching these objects, not `Tag`s directly::

        UtilityPoint(tag_links=[UtilityPointTag(tag=wifi_tag, description="Lobby only")])
    """

    __tablename__ = "utility_point_tags"

    utility_point_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("utility_points.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id"), primary_key=True)
    # Short optional note specific to this point's use of this tag (e.g. a charging tag ->
    # "Outlet only — bring your own charger"). Surfaced in the point-detail response.
    description: Mapped[str | None] = mapped_column(String, nullable=True)

    point: Mapped["UtilityPoint"] = relationship(back_populates="tag_links")
    tag: Mapped["Tag"] = relationship()


# --------------------------------------------------------------------------------------
# Operating schedules
# --------------------------------------------------------------------------------------


class OperatingHours(Base):
    __tablename__ = "operating_hours"
    __table_args__ = (Index("ix_operating_hours_point_day", "utility_point_id", "day_of_week"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    utility_point_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("utility_points.id", ondelete="CASCADE"),
        nullable=False,
    )
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)  # 0 = Sunday
    is_24h: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    open_time: Mapped[datetime.time] = mapped_column(Time, nullable=False)
    close_time: Mapped[datetime.time] = mapped_column(Time, nullable=False)

    point: Mapped["UtilityPoint"] = relationship(back_populates="operating_hours")


# --------------------------------------------------------------------------------------
# Interactions & media
# --------------------------------------------------------------------------------------


class UserVote(Base):
    __tablename__ = "user_votes"
    # The composite PK leads with user_id, so it can't serve a lookup keyed only on the point
    # (the per-vote count recompute in the vote endpoint). Index utility_point_id on its own.
    __table_args__ = (Index("ix_user_votes_point", "utility_point_id"),)

    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    utility_point_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("utility_points.id", ondelete="CASCADE"),
        primary_key=True,
    )
    vote_type: Mapped[VoteType] = mapped_column(_vote_type_enum, nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())


class UtilityPointImage(Base):
    __tablename__ = "utility_point_images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    utility_point_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("utility_points.id", ondelete="CASCADE"),
        nullable=False,
    )
    s3_key: Mapped[str] = mapped_column(String, nullable=False)
    uploaded_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())

    point: Mapped["UtilityPoint"] = relationship(back_populates="images")


# --------------------------------------------------------------------------------------
# Moderation state machine (shadow table)
# --------------------------------------------------------------------------------------


class UtilityPointSuggestion(Base):
    __tablename__ = "utility_point_suggestions"
    # The one-pending-per-point rule asks this table the same question twice, on the two
    # hottest paths there are: once per submit (`suggestions._refuse_second_pending`) and once per
    # row of an authenticated `GET /utilities/{id}` (`utilities._pending_suggestion_expression`,
    # a correlated EXISTS). Both key on exactly (user_id, target_point_id, status); the table's
    # only other index is the PK, so without this each of them is a sequential scan that grows
    # with the queue's whole history.
    __table_args__ = (
        Index(
            "ix_suggestions_user_target_status",
            "user_id",
            "target_point_id",
            "status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    suggestion_type: Mapped[SuggestionType] = mapped_column(_suggestion_type_enum, nullable=False)
    # NULL for CREATE_POINT; set for EDIT_POINT / DELETE_POINT.
    target_point_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("utility_points.id"), nullable=True
    )
    # Proposed payload: full draft (CREATE) or partial delta (EDIT); NULL allowed (DELETE).
    suggested_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[SuggestionStatus] = mapped_column(
        _suggestion_status_enum,
        nullable=False,
        server_default=SuggestionStatus.PENDING.value,
    )
    proof_of_ownership_s3_key: Mapped[str | None] = mapped_column(String, nullable=True)
    # The **submitter's** own words: why they are proposing this. Distinct from
    # `resolution_reason` below, which is the *moderator's* note on the decision — the two are
    # written by different people at different times and must never be conflated.
    submitter_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    resolution_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())
    resolved_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)


# --------------------------------------------------------------------------------------
# External data ingestion
# --------------------------------------------------------------------------------------


class UtilityPointSource(Base):
    """Where an imported point came from, and what we last derived from it.

    One row per (point, source): the ledger that makes a re-import safe. `snapshot` is the
    **normalized payload** as of the last import — what we would have written — and the three-way
    merge diffs it against what the feed yields now, proposing only the fields the *source* moved.
    Without it a refresh can only overwrite, destroying every correction a contributor ever made.

    ⚠️ **Two identifiers, on purpose**. `external_id` is the source's own and is
    nullable *and* untrusted — Berlin's toilets feed numbers its 510 features 2…7055, an export
    ordinal that renumbers on every reload. `natural_key` is adapter-derived from the source's own
    location and text and is NOT NULL, because it is what still matches after such a renumbering;
    The merge then rewrites the `external_id` it found.

    ⚠️ **The ledger is read irrespective of `utility_points.is_active`.** A moderator's
    `DELETE_POINT` soft-deletes the point and leaves this row, which is what makes the next run
    recognize the place and do nothing. Match against active points only and every removal comes
    back as a duplicate on the following import.
    """

    __tablename__ = "utility_point_sources"
    __table_args__ = (
        # Unique **where present**: a source that publishes stable ids must not have two rows
        # claiming one, but the many rows with no id at all cannot collide with each other.
        Index(
            "uq_point_sources_external_id",
            "source",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
        # The second matching tier reads exactly this pair. Deliberately **not** unique: two
        # genuinely different places can share a geohash cell and a name, and that is a case for
        # the scorer to resolve, not for the database to refuse mid-import.
        Index("ix_point_sources_natural_key", "source", "natural_key"),
        # One ledger row per point per source — a point imported from a feed has exactly one
        # snapshot in it, and a second would make "what did the source last say?" ambiguous.
        UniqueConstraint("utility_point_id", "source", name="uq_point_sources_point_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    utility_point_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("utility_points.id", ondelete="CASCADE"), nullable=False
    )
    #: The registry key of the adapter (`app.ingest.sources`), e.g. `berlin_toilets`.
    source: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str | None] = mapped_column(String, nullable=True)
    natural_key: Mapped[str] = mapped_column(String, nullable=False)
    #: Digest of `snapshot`. Equal to last run's → nothing to do, no diff, no write. Stored rather
    #: than recomputed so the comparison is one indexed string, not a jsonb walk per record.
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    #: The last-imported **normalized payload** (a `SuggestedData` dump), not the raw feed record.
    #: It is what the merge diffs, because it is what a write would consist of.
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    first_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())
    #: Bumped every run the record is still present. A row whose `last_seen_at` stops advancing is
    #: what proposes a removal — proposes, never performs (rule 5).
    last_seen_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())

    point: Mapped["UtilityPoint"] = relationship()


class ImportRun(Base):
    """One execution of an import: what it planned, what it applied, and whether it is still alive.

    The CLI keeps a plan in a file. This is the same document in the database, so the console can
    build it in one request, review it in another and apply it in a third — on a different
    container.

    ⚠️ **Single-flight per source, enforced by `uq_import_runs_in_flight`.** With several processes,
    two admins can press Sync on two of them within the same second; a lock in Python would
    protect neither from the other. The partial unique index is the whole mechanism — the loser's
    INSERT raises `IntegrityError`, which `app.ingest.runner.start_run` turns into a 409. It is an
    index rather than `SELECT … FOR UPDATE` because on a source's first ever run there is no row to
    lock against.

    ⚠️ **`heartbeat_at` is what makes a killed run recoverable.** A restart stops the process
    mid-run and the worker thread dies with it, leaving a row `RUNNING` that nothing will ever
    finish — and that row holds the lock, so the source is wedged until a human says otherwise.
    `runner.fail_stale_run` is that lever, and it is the reason the column exists.

    `created_by` is nullable: NULL means the CLI ran it, which has no signed-in user.
    """

    __tablename__ = "import_runs"
    __table_args__ = (
        Index(
            "uq_import_runs_in_flight",
            "source",
            unique=True,
            postgresql_where=text(IN_FLIGHT_RUN_PREDICATE),
        ),
        # The console's source list asks for the latest run of each source, and its history page
        # pages one source newest-first.
        Index("ix_import_runs_source_started", "source", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: The adapter's registry key (`app.ingest.sources`), e.g. `berlin_toilets`.
    source: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[ImportRunStatus] = mapped_column(
        _import_run_status_enum, nullable=False, server_default=ImportRunStatus.RUNNING.value
    )
    #: Resolved while planning, so NULL until the run gets that far.
    cluster_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("clusters.id"), nullable=True
    )
    created_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    #: The plan's per-action counts (`create`/`update`/`skip`/`conflict`/`remove`). Apply outcomes
    #: are deliberately *not* stored: they are a GROUP BY over `import_run_items.status`, and two
    #: places to write the same number is one place for them to disagree.
    counts: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    #: the feed-shape summary, carried so the console can answer "is this feed sane" before any
    #: item is read.
    feed: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    #: Why a FAILED run failed, in the words the operator gets.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())
    planned_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime.datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)

    items: Mapped[list["ImportRunItem"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", passive_deletes=True
    )


class ImportRunItem(Base):
    """One record's decision, persisted — a `app.ingest.plan.PlanItem` with a status on it.

    ⚠️ **The body is the `PlanItem` dump, whole, in `item`.** The columns beside it exist only for
    what SQL has to filter, count or join on; everything a reviewer reads is rehydrated with
    `PlanItem.model_validate(row.item)`. That is deliberate: the file path and the database path
    must describe an item *identically*, and a second hand-maintained field list is how they would
    drift apart.

    `target_point_id` is `ON DELETE SET NULL` and `ledger_id` carries no foreign key at all: a run
    is a record of what was decided and has to outlive the rows it names.
    """

    __tablename__ = "import_run_items"
    __table_args__ = (
        # How the console lists a run: by action ("show me the 5 conflicts"), and by status when it
        # resumes a chunked apply.
        Index("ix_import_run_items_run_action", "run_id", "action"),
        Index("ix_import_run_items_run_status", "run_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("import_runs.id", ondelete="CASCADE"), nullable=False
    )
    #: An `app.ingest.merge.ActionKind` value. A plain string, not a fourth enum type: `app.db` must
    #: not import `app.ingest` (the dependency runs the other way), and a new action kind is a
    #: change to the planner, which should not also be a migration.
    action: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[ImportItemStatus] = mapped_column(
        _import_item_status_enum, nullable=False, server_default=ImportItemStatus.PLANNED.value
    )
    #: NULL until a human answers a conflict or a proposed removal.
    decision: Mapped[ImportItemDecision | None] = mapped_column(
        _import_item_decision_enum, nullable=True
    )
    decided_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime.datetime | None] = mapped_column(DateTime, nullable=True)
    #: On an APPROVED **conflict**, the point an admin says this record *is* — the third answer
    #: to an identity question, beside "create it" (NULL) and "dismiss" (a REJECTED decision).
    #: Unset for every other action, and never `target_point_id`: that column mirrors the
    #: `PlanItem`, and on a feed-duplicate conflict it already names the twin's point.
    decision_point_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("utility_points.id", ondelete="SET NULL"), nullable=True
    )
    natural_key: Mapped[str] = mapped_column(String, nullable=False)
    target_point_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("utility_points.id", ondelete="SET NULL"), nullable=True
    )
    ledger_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The `PlanItem` dump: payload, changes, candidates, note, hashes — everything a review reads.
    item: Mapped[dict] = mapped_column(JSONB, nullable=False)
    #: Why this item is STALE or FAILED, per item, because one bad record costs only itself.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    run: Mapped["ImportRun"] = relationship(back_populates="items")
