"""Wire schemas for `POST /uploads/presigned-url` (API contract §4).

We store **images only** — a `PROOF` is a photo of an ownership document, not a generic file — so
`file_type` is a two-value discriminator that only selects the key namespace (see
`app.core.storage.KEY_PREFIXES`). Uploads use a presigned **POST policy** (size + content-type
capped server-side), so the response carries the form `upload_fields` the client must POST
alongside the file, plus the `s3_key` it later embeds in a suggestion payload (`image_s3_keys` /
`proof_of_ownership_s3_key`).
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

# Only the sanitized extension of `file_name` survives into the key (the basename is a
# server-generated UUID), so this bound just keeps an absurd string out of the MIME guess.
MAX_FILE_NAME_LENGTH = 255


class UploadFileType(StrEnum):
    IMAGE = "IMAGE"  # a point photo
    PROOF = "PROOF"  # a photo of an ownership document


class PresignedUrlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_type: UploadFileType
    file_name: str = Field(min_length=1, max_length=MAX_FILE_NAME_LENGTH)


class PresignedUrlResponse(BaseModel):
    upload_url: str
    upload_fields: dict[str, str]  # form fields to POST alongside the file (multipart/form-data)
    s3_key: str
