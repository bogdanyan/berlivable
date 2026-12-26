"""Where a point's data came from — the read side of the ledger.

Two surfaces ask this question: `GET /utilities/{point_id}`, so a client's card can credit the
feed at the bottom, and the console's point screen. One module, so they cannot answer differently.

⚠️ **The credit is rendered from the adapter registry, joined through the ledger row — there is no
`sources` table**. Licence, attribution, endpoint and CRS are *behaviour*
living in the adapter, so a table would duplicate them, drift from them, and owe a migration per
new feed. `utility_point_sources.source` is a machine key into `SOURCES` exactly as `tags.name` is
a key into the vocabulary.

⚠️ **A contributed point has no ledger row, not a sentinel "user" source.** So the absence of a
credit is the answer, and the *client* is what renders it as "Community" — nothing here invents a
source that does not exist.

Nothing in this module writes. It is imported by a read path, which is why `importer_user_id`
locates the service account **without** creating it: provisioning an account on a card view would
be a write nobody asked for.
"""

from dataclasses import dataclass

from sqlalchemy import ColumnElement, exists, or_, select
from sqlalchemy.orm import Session

from app.core.emails import normalize_email
from app.db.models import (
    SuggestionStatus,
    User,
    UtilityPoint,
    UtilityPointSource,
    UtilityPointSuggestion,
)
from app.ingest.accounts import IMPORTER_EMAIL
from app.ingest.sources import SOURCES


@dataclass(frozen=True)
class PointCredit:
    """One point's provenance, as both surfaces need it."""

    #: The registry key of the adapter — the machine name, stable across display-name changes.
    key: str
    #: The adapter's `display_name`, or the bare key when the adapter is no longer registered.
    name: str
    licence: str | None
    #: What the licence *demands* be shown, `None` where it demands none — which is the case for
    #: all three Berlin feeds (DL-DE/Zero-2.0 is a public-domain dedication). Rendered only when
    #: non-null, which is what makes adopting an ODbL or CC-BY feed a data change, not a code one.
    attribution: str | None
    #: Whether contributors have changed this point since it was imported.
    has_community_edits: bool


def point_credit(session: Session, point_id: int) -> PointCredit | None:
    """This point's source, or `None` if it was contributed rather than imported.

    ⚠️ **A ledger row naming an adapter nobody registers any more degrades, it does not raise.** A
    retired source must not 500 a card: the key is shown as the name and the licence fields go
    null, which is honest — the row says where the data came from, and only the adapter knew the
    rest.

    ⚠️ **A point may carry rows from more than one feed, and the *first* one is the credit.** Only
    `(point, source)` is unique in the database; `merge.adoption_refusal` is what keeps a second
    feed off an imported point, and it does not touch rows that already exist. One card line cannot
    name two feeds, so it names the one that brought the place here; a later feed identified a place
    that already existed. The order is explicit because the answer must not move: `mark_seen`
    rewrites `last_seen_at` on every run, so an unordered read could credit a different feed between
    two views of the same card. `first_seen_at` is written once and never touched, and `id` settles
    two rows written in the same run.
    """
    row = session.scalar(
        select(UtilityPointSource)
        .where(UtilityPointSource.utility_point_id == point_id)
        .order_by(UtilityPointSource.first_seen_at, UtilityPointSource.id)
        .limit(1)
    )
    if row is None:
        return None
    source = SOURCES.get(row.source)
    return PointCredit(
        key=row.source,
        name=source.display_name if source is not None else row.source,
        licence=source.licence if source is not None else None,
        attribution=source.attribution if source is not None else None,
        has_community_edits=session.scalar(
            select(community_edits_expression(session)).where(UtilityPoint.id == point_id)
        )
        or False,
    )


def community_edits_expression(session: Session) -> ColumnElement[bool]:
    """Whether anyone but the importer has written to the row's point.

    A correlated expression on `UtilityPoint.id`, shaped like `utilities._user_vote_expression`, so
    the detail read stays one round trip. Two disjuncts, because "not the feed" has two shapes:

    - **An approved suggestion by somebody else.** Every write to a point goes through
      `submit_suggestion` (rule 1), so those rows *are* the list of changes — including ones a
      snapshot diff cannot see, like an added photograph. That is also why this is not a
      field-by-field diff against the ledger snapshot: a diff would re-run merge logic on every
      card open and drift whenever a normalizer changes.
    - **A `created_by` that is not the importer.** A `CREATE_POINT` row carries no
      `target_point_id` — it has no target, it *makes* one — so a point a contributor created and
      an admin later **adopted** into a feed would otherwise read as pure source data. The
      feed took that place over; it did not author it.

    ⚠️ A **moderator's console edit counts as community**, because it is equally not the feed
    talking — the line the card draws separates "the source said so" from "a person here said so",
    not staff from users. A **vote** is not a write and does not count: liking a place asserts the
    data is right, which is the opposite of changing it.
    """
    importer_id = importer_user_id(session)
    if importer_id is None:
        # Nothing was ever imported by an account that does not exist, so every author is somebody
        # else. Kept as explicit predicates rather than a `true()` short-circuit: a point with no
        # approved suggestions and a null `created_by` has still had nobody but the feed touch it.
        author_is_not_importer = UtilityPointSuggestion.user_id.is_not(None)
        creator_is_not_importer = UtilityPoint.created_by.is_not(None)
    else:
        author_is_not_importer = UtilityPointSuggestion.user_id != importer_id
        creator_is_not_importer = UtilityPoint.created_by != importer_id

    return or_(
        creator_is_not_importer,
        # A named column: the public API's user may not read all of them (`app.db.reader`).
        exists(UtilityPointSuggestion.target_point_id).where(
            UtilityPointSuggestion.target_point_id == UtilityPoint.id,
            UtilityPointSuggestion.status == SuggestionStatus.APPROVED,
            author_is_not_importer,
        ),
    )


def importer_user_id(session: Session) -> int | None:
    """The import service account's id, or `None` — **never created here.**

    `accounts.importer_account` is get-or-create and belongs to the write path. A read must not
    provision a MODERATOR seat as a side effect of somebody opening a card, so this is the lookup
    half on its own.
    """
    return session.scalar(select(User.id).where(User.email == normalize_email(IMPORTER_EMAIL)))
