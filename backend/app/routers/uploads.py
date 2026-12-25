"""Presigned upload endpoint (API contract §4).

`POST /uploads/presigned-url` mints a short-lived direct-to-S3 upload URL so clients never stream
binary through the API. The returned `s3_key` is what the caller embeds in a later suggestion
payload (`image_s3_keys` / `proof_of_ownership_s3_key`). Images only — see `app.core.storage`.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.deps import get_current_user
from app.core.errors import validation_error
from app.core.logging import EventCategory, log_event
from app.core.ratelimit import rate_limit
from app.core.storage import content_type_for, generate_upload_post
from app.db.models import User
from app.schemas.common import error_responses
from app.schemas.uploads import PresignedUrlRequest, PresignedUrlResponse

router = APIRouter(tags=["uploads"], responses=error_responses(400, 401, 413, 429, 500, 503))

logger = logging.getLogger(__name__)


# The mint limit is what bounds storage growth: the presigned POST policy pins the exact key,
# so repeated POSTs to one URL overwrite the *same* object — the mint rate therefore is the
# object-creation rate, and the staging TTL makes that ceiling rolling rather than cumulative.
@router.post(
    "/uploads/presigned-url",
    response_model=PresignedUrlResponse,
    dependencies=[Depends(rate_limit("presigned_url", key="user"))],
)
def create_presigned_url(
    body: PresignedUrlRequest,
    user: Annotated[User, Depends(get_current_user)],
) -> PresignedUrlResponse:
    """Return a presigned POST + the key it uploads to (Auth: USER).

    Images only: a `file_name` that doesn't resolve to an `image/*` type is rejected before any URL
    is signed. The returned policy also caps object size (see `app.core.storage.MAX_UPLOAD_BYTES`).
    """
    content_type = content_type_for(body.file_name)
    if content_type is None:
        raise validation_error("Only image uploads are supported.")

    s3_key, upload_url, upload_fields = generate_upload_post(
        body.file_type, body.file_name, user.id, content_type
    )
    # The only server-side record of which key was handed to whom: the object itself is written by
    # the client straight to S3, so without this line an orphan in the staging prefix cannot be
    # traced back to a request.
    log_event(
        logger,
        logging.INFO,
        "upload_url_minted",
        EventCategory.CONTENT,
        "presigned upload minted: %s key=%s for user_id=%s",
        body.file_type.value,
        s3_key,
        user.id,
        file_type=body.file_type.value,
        s3_key=s3_key,
        user_id=user.id,
    )
    return PresignedUrlResponse(upload_url=upload_url, upload_fields=upload_fields, s3_key=s3_key)
