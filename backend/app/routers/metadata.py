"""Metadata & configuration endpoints (API contract §7).

The two `GET`s are public, read-only lookups a client uses to scope search (clusters)
and populate its tag filter UI. `POST /tags` extends the tag vocabulary and is the one write
here — MODERATOR (so ADMIN too), because curating the vocabulary is the same editorial job as
curating the points it describes.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import require_min_role
from app.db.models import Cluster, Tag, UserRole
from app.db.session import get_db
from app.db.tags import add_tag
from app.schemas.common import error_responses
from app.schemas.metadata import (
    ClusterListResponse,
    ClusterOut,
    CreateTagRequest,
    TagListResponse,
    TagOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["metadata"], responses=error_responses(500))


@router.get("/clusters", response_model=ClusterListResponse)
def list_clusters(db: Session = Depends(get_db)) -> dict:
    """List clusters so the client can scope search and resolve the default cluster."""
    clusters = db.scalars(select(Cluster).order_by(Cluster.id)).all()
    return {"items": [ClusterOut.from_model(c) for c in clusters]}


@router.get("/tags", response_model=TagListResponse)
def list_tags(db: Session = Depends(get_db)) -> dict:
    """List all tags to populate a client's filter UI (ordered by name)."""
    tags = db.scalars(select(Tag).order_by(Tag.name)).all()
    return {"items": tags}


@router.post(
    "/tags",
    response_model=TagOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_min_role(UserRole.MODERATOR))],
    responses=error_responses(400, 401, 403, 409, 413),
)
def create_tag(
    body: CreateTagRequest,
    db: Annotated[Session, Depends(get_db)],
) -> Tag:
    """Add a tag to the vocabulary. Auth: MODERATOR.

    A new name is immediately usable — `GET /tags` feeds the client's filter UI, and
    `POST /utilities/suggest` validates `suggested_data.tags` against this same table. There is
    deliberately no update or delete: `name` is a machine key that lives in stored suggestion
    payloads and client-side filters, and a delete would strip the tag off every point already
    carrying it.

    A wrapper — `app.db.tags.add_tag` owns the insert, and the console's tag screen is
    its second caller.
    """
    return add_tag(db, name=body.name, display_name=body.display_name)
