"""Suggestion → live-data merge (the write-path core).

`apply_suggestion` promotes an **approved** `UtilityPointSuggestion` into the live tables:
CREATE builds a new `utility_points` row, EDIT applies the delta, DELETE soft-removes. It is
the single merge implementation shared by two callers:

- **Submit** — a MODERATOR/ADMIN submission auto-approves and merges *immediately*
  (`app.routers.suggestions`).
- **Review** — a moderator approving a *pending user* submission runs the same merge.

Around it sit the two halves of the workflow, each extracted so that every surface is a *client* of
one implementation rather than a second one:

- the **submit path** — `submit_suggestion`, reached by `POST /utilities/suggest` and by the
  console's point screens (`app.panel.points`);
- the **review path** — `list_suggestions_page` and `resolve_suggestion`, reached by
  `app.routers.moderation` and the console's queue (`app.panel.routes`).

Their docstrings carry the orderings that make them correct. Unlike the merge, both *do* commit,
because a post-commit storage step is part of each operation.

Contract (the merge):
- Does **not** commit — the caller owns the transaction (mirrors the rest of the DB helpers).
- `suggested_data` is re-parsed from the stored JSONB via `SuggestedData` so a persisted row
  gets the same typed coercion the request did (e.g. `"HH:MM:SS"` → `time`) — and is
  re-validated against today's schema, which `_parse_stored_payload` reports as a 400.
- **Delta semantics (EDIT):** a scalar field is written only when supplied (`is not None`);
  a supplied collection (`tags` / `operating_hours` / `image_s3_keys`) **replaces** the point's
  set (an empty list clears it), an absent one leaves it untouched. Because keys are stored
  `exclude_none`, "clear an optional scalar to null" is out of scope (absent == unchanged).
- **`updated_at`** is bumped explicitly on DELETE and on any EDIT that actually changes a field
  (a no-op edit does not advance it); the column has no `onupdate`, and CREATE inherits the
  `now()` server default. This is the freshness contract (real edits/deletes bump it, votes
  and no-op edits do not).
- EDIT/DELETE load the target `FOR UPDATE` filtered to `is_active` — the lock serializes
  concurrent approvals on the same point, and the filter enforces the target invariant here (not
  only in the submit router), which matters for the review path where a target may be deleted
  between submit and approval.
- **Ownership:** a suggestion carrying `proof_of_ownership_s3_key` sets `is_owner_verified` on
  CREATE/EDIT — a moderator approving the merge *is* the verification.
- **Upload confirmation (done at submit):** a suggestion's keys (`image_s3_keys`,
  `proof_of_ownership_s3_key`) are promoted out of the disposable staging namespace by
  `promote_submitted_keys` the moment the suggestion is *submitted*, and the promoted key is what
  gets stored. The merge still calls `confirm_object` on whatever it keeps — a no-op for an
  already-promoted key, so it costs nothing and remains the backstop for keys still in staging.
  Uploads that were never submitted stay staged and are reclaimed by the lifecycle rule
  (`storage.ensure_lifecycle_rules`); the objects of a *rejected* suggestion are reclaimed
  explicitly (`suggestion_object_keys` → `discard_released_objects`).
- **Storage side effects come last.** Promotion is not transactional, so it runs only after every
  check that could still reject the merge has passed; a merge that raises must leave the bucket as
  it found it. Nothing here deletes: objects an approved edit dropped are released by
  `discard_released_objects`, which the caller runs *after* the commit.
- **Key entitlement:** `validate_upload_keys` accepts only the submitter's own upload — staged, or
  promoted (which is what a stored key looks like) — or an already-confirmed key still
  referenced by a point (how an edit keeps an existing image). It runs at submit *and* here, because
  a stored PENDING row can outlive the state it was validated against.
- **Payload shape is not re-checked field by field** — that is the wire models' job. The
  stored row is rebuilt into a full `SuggestRequest` here, so both the field bounds and the
  per-`suggestion_type` rules hold again at merge time; `_parse_stored_payload` turns a payload that
  no longer validates into a 400 rather than a 500. See its docstring for why the *request* model,
  not `SuggestedData`, is the one to re-parse.
"""

import logging
from collections.abc import Callable
from typing import NamedTuple

from geoalchemy2.elements import WKTElement
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import conflict, forbidden, not_found, validation_error
from app.core.logging import EventCategory, log_event
from app.core.storage import (
    confirm_object,
    confirmed_key,
    delete_object_quietly,
    is_confirmed_key,
    is_confirmed_key_of,
    is_staged_key_of,
)
from app.db.models import (
    Cluster,
    OperatingHours,
    SuggestionStatus,
    SuggestionType,
    Tag,
    User,
    UserRole,
    UtilityPoint,
    UtilityPointImage,
    UtilityPointSuggestion,
    UtilityPointTag,
)
from app.db.points import point_coordinates
from app.schemas.suggestions import (
    MAX_S3_KEY_LENGTH,
    SuggestedData,
    SuggestedHours,
    SuggestedTag,
    SuggestRequest,
)

logger = logging.getLogger(__name__)

_PRIVILEGED = (UserRole.MODERATOR, UserRole.ADMIN)


class SubmitOutcome(NamedTuple):
    """What a submission did: queued for review, or merged on the spot. `point_id` is set only
    when it merged (a PENDING row has produced no point yet)."""

    merged: bool
    point_id: int | None


def submit_suggestion(
    session: Session,
    *,
    body: SuggestRequest,
    user: User,
    # Quoted: `MergeResult` is declared with the merge, further down this module.
    after_merge: "Callable[[Session, MergeResult], None] | None" = None,
) -> SubmitOutcome:
    """Record a create/edit/delete suggestion — **the** implementation of the single write path.

    It lives here for the same reason `resolve_suggestion` does: the console
    authors points too, and it must reach the live tables the way an API client does rather
    than reimplement the sequence. `POST /utilities/suggest` and `app.panel.points` are both
    clients of this function; neither writes a domain table itself.

    The order matters, and is the part a second implementation would get wrong:

    1. **DB-dependent validation** (`_validate_request`) — cluster/tag/target existence, the
       one-pending-per-point rule (`_refuse_second_pending`) and S3-key entitlement. Payload
       *shape* is `SuggestRequest`'s job and has already run.
    2. **Claim the uploads** (`promote_submitted_keys`) once nothing can reject the request.
       Promotion only copies and is not transactional, so a failure here leaves both the bucket and
       the database untouched; what gets stored from here on is the **promoted** key.
    3. **Staff auto-merge or queue.** A MODERATOR/ADMIN submission is recorded already APPROVED and
       merged immediately (`apply_suggestion`); a USER's is stored PENDING for review.
    4. **Commit, then storage.** Like `resolve_suggestion` this commits — `discard_released_objects`
       has to run after it, never inside the transaction. ⚠️ And if anything between 2 and 4 fails,
       the promoted keys are **released on the way out**: promotion is a copy nothing rolls back,
       so without that a failed submission leaves an object in `confirmed/`, where no lifecycle
       rule will ever reach it.

    Unlike the merge it needs the *caller*, not just the row: the staff-only `is_active` gate is
    enforced here because the schema never sees a role.

    `after_merge` is the one extension: a callback run **after** `apply_suggestion` and **before**
    the commit, on the staff auto-merge branch only, receiving the session and the `MergeResult`. It
    exists so the importer can write its `utility_point_sources` row in the same transaction as the
    point it describes — a point whose ledger row is missing would be re-created by the next run, so
    the two must commit or fail together. Raising from the hook therefore aborts the merge with it —
    and the uploads this call promoted, per step 4. It is deliberately *not* a general extension
    point: a second surface wanting one should ask whether its write belongs in this transaction at
    all.
    """
    _validate_request(body, session, user)

    image_keys, proof_key = promote_submitted_keys(
        body.suggested_data.image_s3_keys if body.suggested_data is not None else None,
        body.proof_of_ownership_s3_key,
    )

    try:
        return _store_submission(
            session,
            body=body,
            user=user,
            image_keys=image_keys,
            proof_key=proof_key,
            after_merge=after_merge,
        )
    except Exception:
        # ⚠️ Past the promotion the bucket is ahead of the database, and promotion is not
        # transactional: the merge, the `after_merge` hook or the commit failing would otherwise
        # leave copies in `confirmed/`, which no lifecycle rule ever reaches. Handing them back is
        # safe in both directions because the release is reference-checked — a key another live
        # point or suggestion still uses (the "resubmit your own confirmed key" case, or a failure
        # that happened *after* the commit) is kept, and only the genuine orphan is deleted.
        session.rollback()
        released = (*(image_keys or ()), *((proof_key,) if proof_key else ()))
        try:
            discard_released_objects(session, released)
        except Exception:
            # The reference check is a query, so a database that is down takes this path too — and
            # the caller has to see the failure that actually happened, not the cleanup's.
            logger.warning("could not release promoted uploads %s", released, exc_info=True)
        raise


def _store_submission(
    session: Session,
    *,
    body: SuggestRequest,
    user: User,
    image_keys: list[str] | None,
    proof_key: str | None,
    after_merge: "Callable[[Session, MergeResult], None] | None",
) -> SubmitOutcome:
    """Steps 3 and 4 of `submit_suggestion`: build the row, merge it or queue it, commit.

    Split out only so its caller can own the one thing it cannot undo — the uploads already
    promoted on its behalf.
    """
    suggested_data = (
        body.suggested_data.model_dump(mode="json", exclude_none=True)
        if body.suggested_data is not None
        else None
    )
    if suggested_data is not None and image_keys is not None:
        suggested_data["image_s3_keys"] = image_keys

    suggestion = UtilityPointSuggestion(
        user_id=user.id,
        suggestion_type=body.suggestion_type,
        target_point_id=body.target_point_id,
        suggested_data=suggested_data,
        proof_of_ownership_s3_key=proof_key,
        submitter_reason=body.reason,
    )

    if user.role in _PRIVILEGED:
        # Auto-approve + immediate merge (moderators' suggestions need no review).
        suggestion.status = SuggestionStatus.APPROVED
        suggestion.reviewed_by = user.id
        suggestion.resolved_at = func.now()
        session.add(suggestion)
        result = apply_suggestion(session, suggestion)
        point_id = result.point.id
        if after_merge is not None:
            after_merge(session, result)  # inside the transaction, by contract
        session.commit()  # get_db does not commit for us
        discard_released_objects(session, result.released_keys)  # after the commit, never before
        # The staff fast path writes live map data with no review step in between, so the log line
        # *is* the audit trail for it — the suggestions table records it too, but this is what
        # correlates the change with the request that made it.
        log_event(
            logger,
            logging.INFO,
            "suggestion_auto_merged",
            EventCategory.CONTENT,
            "suggestion auto-merged: %s point_id=%s by user_id=%s",
            body.suggestion_type.value,
            point_id,
            user.id,
            suggestion_type=body.suggestion_type.value,
            point_id=point_id,
            user_id=user.id,
        )
        return SubmitOutcome(merged=True, point_id=point_id)

    session.add(suggestion)
    session.commit()  # get_db does not commit for us
    log_event(
        logger,
        logging.INFO,
        "suggestion_queued",
        EventCategory.CONTENT,
        "suggestion queued: %s suggestion_id=%s target_point_id=%s by user_id=%s",
        body.suggestion_type.value,
        suggestion.id,
        body.target_point_id,
        user.id,
        suggestion_type=body.suggestion_type.value,
        suggestion_id=suggestion.id,
        target_point_id=body.target_point_id,
        user_id=user.id,
    )
    return SubmitOutcome(merged=False, point_id=None)


def _validate_request(body: SuggestRequest, session: Session, user: User) -> None:
    """The **database-dependent** half of validation, run at submit so a stored PENDING row stays
    mergeable.

    Payload shape — required fields per `suggestion_type`, field bounds, the max-3-images cap — is
    enforced by `SuggestRequest` itself; everything left here needs a query or the caller:
    does the referenced cluster/tag/point exist, does this contributor already have a pending
    request for it, is the caller entitled to these S3 keys, and may they touch `is_active` at all.
    """
    data = body.suggested_data
    if data is not None and data.is_active is not None and user.role not in _PRIVILEGED:
        # A field permission, not a malformed payload — hence 403, like `POST /users`' refusal to
        # let a USER mint a moderator. Restoring a point a moderator deleted is a staff decision.
        raise forbidden("Only staff may set is_active.")

    validate_upload_keys(
        session,
        image_keys=data.image_s3_keys if data is not None else None,
        proof_key=body.proof_of_ownership_s3_key,
        user_id=user.id,
    )
    if body.suggestion_type is not SuggestionType.CREATE_POINT:
        # EDIT/DELETE target an existing point. Re-asserted under a row lock inside the merge,
        # since a target valid now may be soft-deleted before a moderator approves. A restore is
        # the one submission whose target is *expected* to be inactive — see `_locked_point`.
        conditions = [UtilityPoint.id == body.target_point_id]
        if data is None or data.is_active is None:
            conditions.append(UtilityPoint.is_active.is_(True))
        if session.scalar(select(UtilityPoint.id).where(*conditions)) is None:
            raise not_found("Utility point not found.")
        _refuse_second_pending(session, body, user)

    if data is not None:
        # CREATE requires a cluster_id (schema-enforced); an EDIT may supply one to move the point.
        cluster = _validate_cluster(session, data.cluster_id) if data.cluster_id else None
        _validate_placement(session, body, data, cluster)
        if data.tags is not None:
            _validate_tags(session, data.tags)


def _refuse_second_pending(session: Session, body: SuggestRequest, user: User) -> None:
    """One PENDING suggestion per contributor per point, **whatever its type** — a pending edit
    blocks a removal and the other way round.

    A second request is nearly always the same person saying the same thing again, and it costs
    the queue two rows a moderator has to reconcile by hand: approving both applies the first
    edit and then the second on top of it, and an edit plus a removal are simply contradictory.
    Refusing here rather than merging them keeps the queue one-row-per-claim.

    ⚠️ Staff are exempt, for the same reason the `suggest` rate limit exempts them
    (`exempt_elevated=True`): their submissions auto-approve and never leave a PENDING row, and
    the console authors points through this very service — without the exemption a moderator's
    console edit would 409 against a *user's* queued row, i.e. the queue would block the person
    whose job is to clear it.

    `CREATE_POINT` has no target and never reaches this (the caller gates on it); two proposals
    for the same new place are genuinely two claims, and only a moderator can see they are one.
    """
    if user.role in _PRIVILEGED:
        return
    existing = session.scalar(
        select(UtilityPointSuggestion.id).where(
            UtilityPointSuggestion.user_id == user.id,
            UtilityPointSuggestion.target_point_id == body.target_point_id,
            UtilityPointSuggestion.status == SuggestionStatus.PENDING,
        )
    )
    if existing is not None:
        raise conflict("You already have a pending request for this place.")


def _validate_tags(session: Session, tags: list[SuggestedTag]) -> None:
    """Referenced tag names must exist (else 400). Uniqueness is a schema rule."""
    for name in {t.name for t in tags}:
        if session.scalar(select(Tag.id).where(Tag.name == name)) is None:
            raise validation_error(f"Unknown tag: {name}.")


def _validate_cluster(session: Session, cluster_id: int) -> Cluster:
    """A referenced cluster must exist (else 400) — surfaced at submit, like tag names."""
    cluster = session.get(Cluster, cluster_id)
    if cluster is None:
        raise validation_error(f"Unknown cluster_id: {cluster_id}.")
    return cluster


def _validate_placement(
    session: Session,
    body: SuggestRequest,
    data: SuggestedData,
    cluster: Cluster | None,
) -> None:
    """A point must end up inside its cluster's box — whichever half of the pair an edit moves.

    ⚠️ **A placement is a cluster *and* a coordinate, and an `EDIT_POINT` may supply either one
    alone.** Each on its own relocates the point relative to a box: a coordinate with no
    `cluster_id` is checked against the cluster the point is already in, and a `cluster_id` with no
    coordinate is checked against the coordinate the point already has. Checking only the first
    left the box escapable by omission in the other direction — an edit could move a point into a
    cluster whose box does not contain it.

    An edit that supplies neither is not a placement change and is not checked.
    """
    coordinates = data.coordinates
    if cluster is None and coordinates is None:
        return

    # Whichever half the edit omitted comes from the target point. A CREATE supplies both (the
    # schema requires them), so it never reaches these lookups.
    if body.target_point_id is not None:
        if cluster is None:
            cluster = session.scalar(
                select(Cluster)
                .join(UtilityPoint, UtilityPoint.cluster_id == Cluster.id)
                .where(UtilityPoint.id == body.target_point_id)
            )
        elif coordinates is None:
            coordinates = point_coordinates(session, body.target_point_id)

    if cluster is not None and coordinates is not None:
        _validate_within_bounds(cluster, coordinates)


def _validate_within_bounds(cluster: Cluster, coordinates: list[float]) -> None:
    """A submitted point must fall inside its cluster's box.

    ⚠️ `coordinates` is `[lon, lat]` (GeoJSON order), as everywhere else on the write path.
    A cluster with no box accepts everything — see `Cluster.contains`. The message names the
    cluster because it is the only thing the contributor can act on: the app refuses the same
    coordinate locally, so anything reaching here typed it or came from another client.
    """
    lon, lat = coordinates[0], coordinates[1]
    if not cluster.contains(lon=lon, lat=lat):
        raise validation_error(f"Those coordinates are outside {cluster.name}.")


class ResolveOutcome(NamedTuple):
    """What a resolution did: whether it approved, and the point the merge produced (if any)."""

    approved: bool
    point_id: int | None


def list_suggestions_page(
    session: Session,
    *,
    status: SuggestionStatus | None,
    limit: int,
    offset: int,
) -> tuple[list[tuple[UtilityPointSuggestion, str]], int]:
    """One page of the review queue, newest first, plus the unpaginated total.

    Each row is the suggestion joined to its submitter's username — the join is here rather than in
    either caller because `ModerationSuggestionItem.from_row` needs both halves and the suggestion
    model has two FKs into `users`, so there is no relationship to read it through.
    """
    conditions = [UtilityPointSuggestion.status == status] if status is not None else []

    total = session.scalar(
        select(func.count()).select_from(UtilityPointSuggestion).where(*conditions)
    )
    rows = session.execute(
        select(UtilityPointSuggestion, User.username)
        .join(User, User.id == UtilityPointSuggestion.user_id)
        .where(*conditions)
        .order_by(UtilityPointSuggestion.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [(row, username) for row, username in rows], total or 0


def list_my_suggestions_page(
    session: Session,
    *,
    user_id: int,
    status: SuggestionStatus | None,
    limit: int,
    offset: int,
) -> tuple[list[tuple[UtilityPointSuggestion, str | None]], int]:
    """One page of *one submitter's* own suggestions, newest first, plus the unpaginated total.

    The mirror image of `list_suggestions_page`: same shape, but scoped to a user and joined to the
    **target point's name** instead of the submitter's username — the display label, so the
    client's *My submissions* list reads without a request per row. Two details carry the behavior:

    - the join is a LEFT OUTER join, so a CREATE row (`target_point_id IS NULL`) and a row whose
      target no longer resolves both survive with a `None` name rather than dropping out of the
      page;
    - it is **not** filtered by `is_active` — a DELETE suggestion has to keep naming the point it
      removed, and by the time the submitter reads the list that point is soft-deleted.

    Which of the two names an item ends up showing is `MySuggestionItem.from_row`'s call: the joined
    one for EDIT/DELETE, the submitted payload's for CREATE.
    """
    conditions = [UtilityPointSuggestion.user_id == user_id]
    if status is not None:
        conditions.append(UtilityPointSuggestion.status == status)

    total = session.scalar(
        select(func.count()).select_from(UtilityPointSuggestion).where(*conditions)
    )
    rows = session.execute(
        select(UtilityPointSuggestion, UtilityPoint.name)
        .outerjoin(UtilityPoint, UtilityPoint.id == UtilityPointSuggestion.target_point_id)
        .where(*conditions)
        .order_by(UtilityPointSuggestion.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [(row, point_name) for row, point_name in rows], total or 0


def get_suggestion_with_submitter(
    session: Session, suggestion_id: int
) -> tuple[UtilityPointSuggestion, str, UtilityPoint | None]:
    """One suggestion, its submitter's username and its **target point**, or a 404 — the
    single-row twin of the page query above (the console's detail screen; the JSON API has no
    by-id read).

    The target is what makes an EDIT or a DELETE reviewable: without it the page shows proposed
    values with nothing to compare them against, and a DELETE — whose payload is empty by
    contract — names no place at all. `None` for a `CREATE_POINT`, and also for a target row that
    no longer exists, which the detail page says rather than hiding.

    ⚠️ **Not filtered by `is_active`**, for the reason `list_my_suggestions_page` is not: an
    approved DELETE has soft-deleted its target, and a resolved row must still name what it
    removed. The eager loads are the collections the field-by-field diff reads — without them the
    template would issue a query per collection while rendering.
    """
    row = session.execute(
        select(UtilityPointSuggestion, User.username, UtilityPoint)
        .join(User, User.id == UtilityPointSuggestion.user_id)
        .outerjoin(UtilityPoint, UtilityPoint.id == UtilityPointSuggestion.target_point_id)
        .where(UtilityPointSuggestion.id == suggestion_id)
        .options(
            selectinload(UtilityPoint.tag_links).selectinload(UtilityPointTag.tag),
            selectinload(UtilityPoint.operating_hours),
            selectinload(UtilityPoint.images),
        )
    ).first()
    if row is None:
        raise not_found("Suggestion not found.")
    return row[0], row[1], row[2]


def resolve_suggestion(
    session: Session,
    *,
    suggestion_id: int,
    moderator: User,
    approve: bool,
    reason: str | None,
) -> ResolveOutcome:
    """Approve (and merge) or reject a pending suggestion — **the** implementation of a decision.

    Shared by `PATCH /moderation/suggestions/{id}/resolve` and the console's queue screen, so
    the ordering below exists once. It is the part a second implementation gets wrong:

    - The row is taken `FOR UPDATE`, which serializes two moderators deciding the same suggestion.
      Only a PENDING one can be resolved — a second decision is a 409, not a silent re-merge.
    - **The merge runs before the resolution bookkeeping.** An APPROVE that can no longer merge (the
      target point was deleted meanwhile, a referenced tag/cluster is gone) raises 404/400 out of
      `apply_suggestion` and the suggestion **stays PENDING**, by construction rather than by
      relying on the session being discarded uncommitted.
    - **Storage runs last, after the commit, reference-checked.** A REJECT reclaims the objects the
      submission promoted at submit time — they left the staging namespace to survive the
      queue, so nothing else will ever collect them; an APPROVE reclaims whatever an edit replaced.
      Both go through `discard_released_objects`, which skips a key something else still uses.

    Refusals are the shared `APIError` factories, so the panel renders the HTML error page for the
    exact cases the API answers 404/409 for.
    """
    suggestion = session.scalar(
        select(UtilityPointSuggestion)
        .where(UtilityPointSuggestion.id == suggestion_id)
        .with_for_update()  # serialize two moderators deciding the same suggestion
    )
    if suggestion is None:
        raise not_found("Suggestion not found.")
    if suggestion.status is not SuggestionStatus.PENDING:
        raise conflict("Suggestion has already been resolved.")

    merged_point_id: int | None = None
    if approve:
        merge = apply_suggestion(session, suggestion)
        merged_point_id = merge.point.id
        released = merge.released_keys
    else:
        # Read before the commit expires the row; deleted after it, like every other release.
        released = suggestion_object_keys(suggestion)

    suggestion.status = SuggestionStatus.APPROVED if approve else SuggestionStatus.REJECTED
    suggestion.reviewed_by = moderator.id
    suggestion.resolved_at = func.now()
    suggestion.resolution_reason = reason
    suggestion_type = suggestion.suggestion_type.value

    session.commit()  # get_db does not commit for us
    log_event(
        logger,
        logging.INFO,
        "suggestion_approved" if approve else "suggestion_rejected",
        EventCategory.CONTENT,
        "suggestion %s: suggestion_id=%s point_id=%s by moderator_id=%s",
        "approved" if approve else "rejected",
        suggestion_id,
        merged_point_id,
        moderator.id,
        suggestion_id=suggestion_id,
        suggestion_type=suggestion_type,
        point_id=merged_point_id,
        moderator_id=moderator.id,
        released_objects=len(released),
    )
    # After the commit, never before. The rejected row still carries its keys, so it must not count
    # as a reference to itself — anything else still pointing at an object keeps it.
    discard_released_objects(session, released, exclude_suggestion_id=suggestion_id)
    return ResolveOutcome(approved=approve, point_id=merged_point_id)


class MergeResult(NamedTuple):
    """The outcome of a merge: the affected point, plus keys the merge stopped referencing.

    `released_keys` are only *candidates* for deletion — the caller resolves them through
    `discard_released_objects` after committing, since another point may share a key.
    """

    point: UtilityPoint
    released_keys: tuple[str, ...] = ()


def apply_suggestion(session: Session, suggestion: UtilityPointSuggestion) -> MergeResult:
    """Merge an approved suggestion into the live tables and return the affected point.

    Dispatches on `suggestion_type`. The caller owns the approval bookkeeping
    (`status`/`reviewed_by`/`resolved_at`) and the commit; none of those fields are read here, so
    the bookkeeping may be applied either side of this call — the review path deliberately does it
    *after*, so a merge that raises leaves the suggestion PENDING without relying on the session
    being discarded.
    """
    data = _parse_stored_payload(suggestion)
    # Re-checked here, not just at submit: a PENDING row can outlive the state it was validated
    # against, and the merge is what turns a key into a public URL.
    validate_upload_keys(
        session,
        image_keys=data.image_s3_keys,
        proof_key=suggestion.proof_of_ownership_s3_key,
        user_id=suggestion.user_id,
    )

    if suggestion.suggestion_type is SuggestionType.CREATE_POINT:
        result = _create_point(session, suggestion, data)
    elif suggestion.suggestion_type is SuggestionType.EDIT_POINT:
        result = _edit_point(session, suggestion, data)
    else:  # DELETE_POINT
        result = _delete_point(session, suggestion)

    session.flush()
    return result


def _parse_stored_payload(suggestion: UtilityPointSuggestion) -> SuggestedData:
    """Re-validate the stored row as a whole `SuggestRequest`, reporting failure as a 400.

    A suggestion is validated at submit and merged possibly much later, so the stored payload is
    checked against **today's** schema — which is the point (typed coercion, e.g. `"HH:MM:SS"` →
    `time`), but also a hazard: tightening the models can invalidate a row that was legal when it
    was written. Without this guard a bare `ValidationError` escapes as a 500 mid-approval.

    The row is rebuilt into the *request* model rather than `SuggestedData` alone, because every
    field of `SuggestedData` is optional: parsing it in isolation re-checks bounds but not the
    per-`suggestion_type` rules, so a `CREATE_POINT` missing `coordinates` would pass here and then
    fail on the unpack in `_create_point` — a `TypeError`, i.e. exactly the 500 this exists to
    prevent. `SuggestRequest` is the model that carries those rules.

    Mapping the failure to `validation_error` puts it in the same class as the other "this can no
    longer merge" outcomes (a deleted target, a removed tag): because the review path runs the merge
    *before* the resolution bookkeeping, the suggestion stays PENDING and a moderator can reject it.
    """
    try:
        request = SuggestRequest.model_validate(
            {
                "suggestion_type": suggestion.suggestion_type,
                "target_point_id": suggestion.target_point_id,
                "suggested_data": suggestion.suggested_data,
                "proof_of_ownership_s3_key": suggestion.proof_of_ownership_s3_key,
            }
        )
        # DELETE stores no payload; the callers still read `image_s3_keys` off the result.
        return request.suggested_data or SuggestedData()
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        reason = first.get("msg", "invalid payload")
        detail = f"{location}: {reason}" if location else reason
        # An operational alarm, not a caller error: reaching here means a schema tightening has
        # stranded rows that are already in the queue, and every one of them will fail approval the
        # same way. The moderator only sees one 400 — this is what makes the pattern visible.
        log_event(
            logger,
            logging.WARNING,
            "stale_suggestion_payload",
            EventCategory.OPS,
            "stored suggestion payload no longer valid: suggestion_id=%s (%s)",
            suggestion.id,
            detail,
            suggestion_id=suggestion.id,
            detail=detail,
        )
        raise validation_error(f"Stored suggestion payload is no longer valid ({detail}).") from exc


def _create_point(
    session: Session, suggestion: UtilityPointSuggestion, data: SuggestedData
) -> MergeResult:
    lon, lat = data.coordinates  # presence re-asserted by `_parse_stored_payload`'s SuggestRequest
    # Resolve everything that can still reject this merge *before* touching object storage — a
    # promotion is not transactional, so a later 400 would strand a copy the DB never references.
    cluster_id = _resolve_cluster_id(session, data)
    tag_links = _resolve_tags(session, data.tags or [])
    hours = _build_hours(data.operating_hours or [])
    season = _season_pair(data.season)

    point = UtilityPoint(
        name=data.name,
        description=data.description,
        address=data.address,
        geom=WKTElement(f"POINT({lon} {lat})", srid=4326),
        cluster_id=cluster_id,
        fees_desc=data.fees_desc,
        season_start_month=season[0],
        season_end_month=season[1],
        is_accessible=bool(data.is_accessible),
        is_pet_allowed=bool(data.is_pet_allowed),
        is_owner_verified=_confirm_proof(suggestion),
        created_by=suggestion.user_id,
        tag_links=tag_links,
        operating_hours=hours,
        images=_build_images(data.image_s3_keys or [], suggestion.user_id),
    )
    session.add(point)
    return MergeResult(point)


def _edit_point(
    session: Session, suggestion: UtilityPointSuggestion, data: SuggestedData
) -> MergeResult:
    # An edit carrying `is_active` is the restore: it is the one edit whose target may be a
    # soft-deleted point (`SuggestRequest` has already refused `is_active=false`, so this can only
    # be a revival). Everything else still 404s on a deleted target.
    point = _locked_point(
        session, suggestion.target_point_id, allow_inactive=data.is_active is not None
    )

    # Resolve the rejectable parts of the delta first (see `_create_point`): no storage side effect
    # may happen before a 400 is still possible.
    new_cluster_id = _resolve_cluster_id(session, data) if data.cluster_id is not None else None
    new_tag_links = _resolve_tags(session, data.tags) if data.tags is not None else None

    # Track whether the delta actually touched anything: a no-op edit must NOT bump `updated_at`
    # (that timestamp answers "when did the info last change?" — see the freshness contract).
    changed = False
    if data.name is not None:
        point.name = data.name
        changed = True
    if data.description is not None:
        point.description = data.description
        changed = True
    if data.address is not None:
        point.address = data.address
        changed = True
    if data.coordinates is not None:
        lon, lat = data.coordinates
        point.geom = WKTElement(f"POINT({lon} {lat})", srid=4326)
        changed = True
    if new_cluster_id is not None:
        point.cluster_id = new_cluster_id
        changed = True
    if data.fees_desc is not None:
        point.fees_desc = data.fees_desc
        changed = True
    if data.season is not None:
        # A collection, so it clears: `[]` puts the point back to year-round. Written as a pair
        # because the two columns are both-or-neither (`ck_utility_points_season_months`).
        point.season_start_month, point.season_end_month = _season_pair(data.season)
        changed = True
    if data.is_accessible is not None:
        point.is_accessible = data.is_accessible
        changed = True
    if data.is_pet_allowed is not None:
        point.is_pet_allowed = data.is_pet_allowed
        changed = True
    if data.is_active is not None and point.is_active != data.is_active:
        # Only ever `True` (schema-enforced). A genuine restore counts as a change, so it advances
        # `updated_at` — a point coming back *is* an information change, the same way its removal
        # was one. Restoring an already-active point is not: this is the one target filter the
        # submit path deliberately widens, so a resubmitted restore form must not move the
        # timestamp.
        point.is_active = data.is_active
        changed = True

    # Supplied collections replace the existing set (delete-orphan cascade removes the old rows).
    if new_tag_links is not None:
        point.tag_links = new_tag_links
        changed = True
    if data.operating_hours is not None:
        point.operating_hours = _build_hours(data.operating_hours)
        changed = True

    # Storage work last, once nothing above can raise.
    if _confirm_proof(suggestion):
        point.is_owner_verified = True
        changed = True

    released: tuple[str, ...] = ()
    if data.image_s3_keys is not None:
        # A resubmitted key may arrive staged or already promoted; both denote "keep this image".
        kept = {key for k in data.image_s3_keys for key in (k, confirmed_key(k))}
        released = tuple(img.s3_key for img in point.images if img.s3_key not in kept)
        point.images = _build_images(data.image_s3_keys, suggestion.user_id)
        changed = True

    if changed:
        point.updated_at = func.now()
    return MergeResult(point, released)


def _delete_point(session: Session, suggestion: UtilityPointSuggestion) -> MergeResult:
    point = _locked_point(session, suggestion.target_point_id)
    # Soft delete: the row stays for history but drops out of live search/detail. The point's
    # images stay referenced (the row is retained for history), so nothing is released here.
    point.is_active = False
    point.updated_at = func.now()
    # An owner-requested deletion still carries evidence a moderator acted on — keep it reachable.
    _confirm_proof(suggestion)
    return MergeResult(point)


def validate_upload_keys(
    session: Session,
    *,
    image_keys: list[str] | None,
    proof_key: str | None,
    user_id: int,
) -> None:
    """Reject S3 keys the submitter isn't entitled to attach (400).

    Three admissible shapes, checked without trusting anything but the key layout and the DB:

    - the submitter's **own staged upload** under the namespace matching its purpose — so a
      `proofs/…` key can't be published as a point image, and one user can't attach another's
      upload (or, since it gets promoted, make a copy of someone else's private file);
    - the submitter's **own promoted upload**: submitting promotes a key straight away, so by
      the time the merge re-checks entitlement the key is confirmed but not yet referenced by any
      point. Promotion preserves the `{prefix}/user_{id}/` layout, so this needs no lookup either;
    - an **already-confirmed key still referenced by a point** — an edit replaces the whole image
      list, so keeping an existing image means resubmitting its key, which may have been uploaded
      by somebody else entirely.
    """
    for key in image_keys or []:
        _validate_upload_key(session, key, "IMAGE", user_id)
    if proof_key is not None:
        _validate_upload_key(session, proof_key, "PROOF", user_id)


def _validate_upload_key(session: Session, key: str, file_type: str, user_id: int) -> None:
    # The promoted form is what gets stored and re-parsed at merge, so a key that only fits the
    # schema bound *before* promotion would produce a PENDING row nobody can ever approve.
    if len(confirmed_key(key)) > MAX_S3_KEY_LENGTH:
        raise validation_error(f"Upload key is too long: {key}.")
    if is_staged_key_of(key, file_type, user_id) or is_confirmed_key_of(key, file_type, user_id):
        return
    if is_confirmed_key(key) and session.scalar(
        select(UtilityPointImage.id).where(UtilityPointImage.s3_key == key)
    ):
        return
    raise validation_error(f"Not an available upload key: {key}.")


def promote_submitted_keys(
    image_keys: list[str] | None, proof_key: str | None
) -> tuple[list[str] | None, str | None]:
    """Claim a submission's uploads: promote each key out of staging, return what to store.

    Run at **submit**, once validation can no longer reject the request — that is what bounds the
    staging TTL: an object under `images/`/`proofs/` is then always one nobody ever attached to a
    suggestion, so expiring it cannot touch anything awaiting review. Promotion only copies, so a
    failure here (`confirm_object` raises 503) leaves both the bucket and the database untouched and
    an identical retry available.

    A key whose object **isn't there** is a 400 rather than the merge's forgiving "keep the key":
    the client is mid-flow and can just re-upload, whereas storing a staging key would put a live
    reference inside the namespace the lifecycle rule deletes from — the pending suggestion would
    quietly lose its image a day later. (`confirm_object` signals this by handing back a key that is
    still unpromoted; an already-`confirmed/` key passes through untouched and stays admissible.)

    Takes no session: entitlement is `validate_upload_keys`' job and has already run.
    """
    promoted_images = None if image_keys is None else [_promote(key) for key in image_keys]
    promoted_proof = None if proof_key is None else _promote(proof_key)
    return promoted_images, promoted_proof


def _promote(key: str) -> str:
    promoted = confirm_object(key)
    if not is_confirmed_key(promoted):
        raise validation_error(f"No uploaded object for key: {key}.")
    return promoted


def suggestion_object_keys(suggestion: UtilityPointSuggestion) -> tuple[str, ...]:
    """The promoted objects a suggestion is holding — candidates for reclamation when it's rejected.

    Only `confirmed/` keys: anything still staged belongs to the lifecycle rule (a row written
    before promotion at submit), and deleting it here would duplicate that with no benefit. Read
    **before** the commit that resolves the suggestion, and passed to `discard_released_objects`
    after it.
    """
    payload = suggestion.suggested_data or {}
    keys = list(payload.get("image_s3_keys") or [])
    if suggestion.proof_of_ownership_s3_key is not None:
        keys.append(suggestion.proof_of_ownership_s3_key)
    return tuple(key for key in keys if is_confirmed_key(key))


def discard_released_objects(
    session: Session,
    released_keys: tuple[str, ...],
    *,
    exclude_suggestion_id: int | None = None,
) -> None:
    """Delete promoted objects nothing references any more. Call **after** the commit.

    Deferred past the commit deliberately: deleting inside the transaction would destroy an image
    a rollback then puts back into use. Two callers — an approved edit's replaced images, and a
    rejected suggestion's own uploads (`exclude_suggestion_id` is that suggestion, whose now-dead
    reference must not count as a reason to keep the object).
    """
    deleted, kept = [], []
    for key in released_keys:
        if _key_is_referenced(session, key, exclude_suggestion_id=exclude_suggestion_id):
            kept.append(key)
        else:
            delete_object_quietly(key)
            deleted.append(key)

    if released_keys:
        # Object deletion is a side effect no table records — the row that referenced these keys is
        # already gone by the time we get here. Counts at INFO, keys at DEBUG: "why did this image
        # disappear" is otherwise unanswerable, but the keys are noise in steady state.
        log_event(
            logger,
            logging.INFO,
            "objects_released",
            EventCategory.OPS,
            "released objects: deleted=%s kept=%s",
            len(deleted),
            len(kept),
            deleted_count=len(deleted),
            kept_count=len(kept),
        )
        logger.debug(
            "released object keys: deleted=%s kept=%s",
            deleted,
            kept,
            extra={"deleted_keys": deleted, "kept_keys": kept},
        )


def _key_is_referenced(
    session: Session, key: str, *, exclude_suggestion_id: int | None = None
) -> bool:
    """True if a point image — or another live suggestion — still needs `key`.

    Two points may legitimately share an object, so a release is only safe after a lookup, and a
    *suggestion* can hold a claim on an object too: the same user may name one promoted key on
    two submissions (a retry, or resubmitting their own confirmed key). Both of its columns count,
    but with different lifetimes — and a REJECTED row never counts either way, since its objects
    were reclaimed when it was rejected (treating it as a reference would let two rejected
    suggestions protect each other's key forever, and `confirmed/` has no lifecycle rule to catch
    the leak):

    - `image_s3_keys` (in the JSONB payload, matched with `@>`) counts only while the suggestion is
      **PENDING**. Once it merges, `utility_point_images` is the authority on which images are live
      — the arm above — and the stored payload is just a historical record; leaving it counting
      would keep alive every image any approved edit ever replaced.
    - `proof_of_ownership_s3_key` counts for PENDING **and APPROVED** rows, because nothing else
      ever references a proof: it is the evidence a moderator acted on, and it has to stay
      retrievable for as long as the decision does.

    The queue is small and deliberately unindexed, so this stays a plain scan.
    """
    if session.scalar(select(UtilityPointImage.id).where(UtilityPointImage.s3_key == key)):
        return True

    conditions = [
        or_(
            and_(
                UtilityPointSuggestion.proof_of_ownership_s3_key == key,
                UtilityPointSuggestion.status != SuggestionStatus.REJECTED,
            ),
            and_(
                UtilityPointSuggestion.suggested_data.contains({"image_s3_keys": [key]}),
                UtilityPointSuggestion.status == SuggestionStatus.PENDING,
            ),
        ),
    ]
    if exclude_suggestion_id is not None:
        conditions.append(UtilityPointSuggestion.id != exclude_suggestion_id)
    return session.scalar(select(UtilityPointSuggestion.id).where(*conditions)) is not None


def _locked_point(
    session: Session, point_id: int | None, *, allow_inactive: bool = False
) -> UtilityPoint:
    """Load a point `FOR UPDATE`, or 404 — **active only**, unless this is a restore.

    The row lock serializes concurrent merges on the same point (two approvals racing would
    otherwise lost-update — mirrors the vote endpoint). The `is_active` filter enforces the
    edit/delete target invariant *in the merge itself*, not only in the submit router: this helper
    is also the approval path, where a target valid at submit may have been soft-deleted by
    the time a moderator approves.

    `allow_inactive` is the single exception, and only `_edit_point` passes it — an edit carrying
    `is_active` is *about* the flag, so refusing to load a deleted target would make the restore
    unreachable. Every other merge keeps the invariant.
    """
    conditions = [UtilityPoint.id == point_id]
    if not allow_inactive:
        conditions.append(UtilityPoint.is_active.is_(True))
    point = session.scalar(select(UtilityPoint).where(*conditions).with_for_update())
    if point is None:
        raise not_found("Utility point not found.")
    return point


def _resolve_cluster_id(session: Session, data: SuggestedData) -> int:
    """The point's cluster from an explicit `cluster_id`, validated to exist.

    A `cluster_id` is required (the router enforces presence at submit); this existence check is
    the defensive backstop for the review path, where the referenced cluster could have been removed
    between submission and approval.
    """
    if data.cluster_id is None:
        raise validation_error("cluster_id is required.")
    if session.scalar(select(Cluster.id).where(Cluster.id == data.cluster_id)) is None:
        raise validation_error(f"Unknown cluster_id: {data.cluster_id}.")
    return data.cluster_id


def _resolve_tags(session: Session, tags: list[SuggestedTag]) -> list[UtilityPointTag]:
    """Turn `{name, description}` entries into association objects; unknown names → 400."""
    links: list[UtilityPointTag] = []
    for entry in tags:
        tag = session.scalar(select(Tag).where(Tag.name == entry.name))
        if tag is None:
            raise validation_error(f"Unknown tag: {entry.name}.")
        links.append(UtilityPointTag(tag=tag, description=entry.description))
    return links


def _build_hours(hours: list[SuggestedHours]) -> list[OperatingHours]:
    return [
        OperatingHours(
            day_of_week=rule.day_of_week,
            is_24h=rule.is_24h,
            open_time=rule.open_time,
            close_time=rule.close_time,
        )
        for rule in hours
    ]


def _season_pair(season: list[int] | None) -> tuple[int | None, int | None]:
    """`[start, end]` → the two columns; absent or `[]` → year-round (both null).

    One function so the two writers cannot disagree: the columns are both-or-neither, and the
    read path's season arm keys on `season_start_month IS NOT NULL`.
    """
    if not season:
        return None, None
    return season[0], season[1]


def _build_images(keys: list[str], uploaded_by: int) -> list[UtilityPointImage]:
    """Promote each uploaded object out of staging and store the confirmed key."""
    return [UtilityPointImage(s3_key=confirm_object(key), uploaded_by=uploaded_by) for key in keys]


def _confirm_proof(suggestion: UtilityPointSuggestion) -> bool:
    """Promote the ownership-proof object (if any); report whether the claim is backed by one.

    Rewrites the suggestion's own key to the confirmed one so the evidence a moderator acted on
    stays retrievable (and outside the lifecycle rule's reach) after the merge.
    """
    if suggestion.proof_of_ownership_s3_key is None:
        return False
    suggestion.proof_of_ownership_s3_key = confirm_object(suggestion.proof_of_ownership_s3_key)
    return True
