# API contract

Base path: `/api/v1`. JSON only. `GET /health` sits outside it.

The OpenAPI schema (`/docs`, `/openapi.json`) is authoritative for field names, types and bounds.
This file holds what a schema cannot say.

With `PUBLIC_READ_ONLY`, as on the public site, only `/health` and the routes marked **public**
exist. Everything else is a 404, including `/docs`, `/openapi.json` and a wrong method on a public
route.

## Conventions

- **Coordinates** are `[longitude, latitude]`; `bbox` is `[min_lon, min_lat, max_lon, max_lat]`. The
  only exception is `user_location`: `{ "lat", "lon" }`.
- **Sign-in** is a bearer token. A required role is a minimum: MODERATOR also admits ADMIN. An
  invalid token is a 401 on `POST /utilities/search` and `GET /utilities/{id}` too, although they
  need none.
- **Photos** are written as storage keys (`*_s3_key`) and read as temporary URLs.
- **Unknown fields** are a 400 when suggesting, uploading, resolving a suggestion, or creating a
  user or tag. Elsewhere they are ignored.
- **`X-Request-ID`** is on every response. Send your own (`[A-Za-z0-9._-]`, up to 64 characters) to
  trace a request.
- Responses over 500 bytes are gzipped on request. Request bodies are limited to 64 KiB.

## Errors

Every error has the same shape. `message` is for people; do not parse it.

```json
{ "error": { "code": "NOT_FOUND", "message": "…" } }
```

| Status | Code | Note |
|---|---|---|
| 400 | `VALIDATION_ERROR` | Also for schema errors; there is no 422 |
| 401 | `UNAUTHENTICATED` | Same message for every cause |
| 403 | `FORBIDDEN` | |
| 404 | `NOT_FOUND` | Also for removed places |
| 405 | `METHOD_NOT_ALLOWED` | |
| 409 | `CONFLICT` | |
| 413 | `PAYLOAD_TOO_LARGE` | |
| 429 | `RATE_LIMITED` | `Retry-After` in seconds |
| 500 | `INTERNAL_ERROR` | |
| 503 | `SERVICE_UNAVAILABLE` | Storage or Google unreachable; try again |

## Rate limits

| Route | Per | Limit |
|---|---|---|
| Both search routes together | IP | 600 in 5 minutes |
| `POST /auth/login` | email / IP | 5 / 20 in 15 minutes |
| `POST /auth/google` | IP | 20 in 15 minutes |
| `POST /users` | IP | 5 per hour; staff exempt |
| `POST /auth/change-password` | user | 10 per hour |
| `POST /uploads/presigned-url` | user | 60 per hour |
| `POST /utilities/suggest` | user | 20 per hour; staff exempt |
| `POST /utilities/{id}/vote` | user | 120 per hour |

## 1. Authentication

| Route | Does |
|---|---|
| `POST /auth/login` | Email and password for a token. Any failure is a 401, including malformed input |
| `POST /auth/google` | Google ID token for the same kind of token; creates the account on first use |
| `POST /auth/change-password` | Changes the password and ends all sessions |
| `POST /auth/logout` | Ends all sessions of the user |
| `GET /me` | The signed-in user |

## 2. Places

### `POST /utilities/search`: public

All blocks are optional.

```json
{
  "user_location": { "lat": 52.52, "lon": 13.405 },
  "spatial_filter": { "bbox": [13.3, 52.4, 13.5, 52.6], "radius_meters": 3000 },
  "attribute_filters": { "tags": ["toilet"], "is_open_now": true },
  "at": "2027-07-15T14:00",
  "sort": { "field": "DISTANCE", "order": "ASC" },
  "pagination": { "limit": 50, "offset": 0 }
}
```

- **`attribute_filters`:** `cluster_id`, `tags`, `is_open_now`, `is_accessible`, `is_pet_allowed`,
  `is_owner_verified`, `is_trusted`. Several tags mean all of them. Leave a flag out to ignore it.
- **`is_trusted`:** likes minus dislikes is at least `TRUSTED_MIN_NET_LIKES` (3).
- **`at`:** the moment at which open or closed is judged, as local time in the cluster's timezone.
  Default: now. A UTC offset, a date without a time, or a Unix timestamp is a 400.
- **`sort`:** `DISTANCE`, `LIKES` or `CREATED_AT`. Without `user_location`, a distance sort silently
  becomes id order and `radius_meters` is ignored.
- **`limit`:** 1 to 2000, default 50.

The response is a GeoJSON `FeatureCollection` with `total`, `limit` and `offset`. Each feature has an
`id` and these properties: `name`, `tags` (names only), `is_open_now`, `distance_meters`, `likes`,
`dislikes`, `user_vote`, `updated_at`.

**`is_open_now`** is `true`, `false`, or `null` for unknown hours, judged at `at`. The season is
checked first: outside it the answer is `false`, even without hours on file. Filtering by
`is_open_now: true` also drops unknown hours.

### `POST /utilities/search/clusters`: public

Exact counts on a grid, for far-out map views. It takes the same filters as the search, including
`at`. `spatial_filter.bbox` is required; `sort` and `pagination` are a 400.

```json
{
  "cells": [
    { "count": 37, "centroid": [13.4021, 52.5199], "bbox": [13.3988, 52.5171, 13.4066, 52.523] }
  ],
  "total": 37
}
```

- `total` is the sum of the counts and equals the search `total` for the same filters.
- The grid depends only on `bbox`: its longer side is cut into about 16 cells, and it stays stable
  while panning. Empty cells are left out. There are never more than 24 × 34.
- `centroid` is the average position of the cell's places. It is not a stable key.
- `bbox` is the extent of those places; for a single place it has no area.

### `GET /utilities/{id}`: public

All details of a place. Beyond the search properties:

- `description`, `address`, `coordinates`, `cluster_id`, `fees_desc`, `is_accessible`,
  `is_pet_allowed`, `is_owner_verified`, `images_urls`, `last_confirmed_at`.
- `tags` are objects: `name`, `display_name` and the place's own `description`.
- `schedule` lists the hours: `day_of_week` (0 is Sunday), `is_24h`, `open_time`, `close_time`. A
  closing time before the opening time means the next day.
- `season_start_month` and `season_end_month` are inclusive and may wrap the year. Both `null` means
  all year.
- `source` is `{ key, name, licence, attribution, has_community_edits }` for an imported place, and
  `null` for a contributed one. Show `attribution` whenever it is not `null`.
- `has_pending_suggestion` tells signed-in users whether they already have one waiting.

It returns neither `is_open_now` nor a distance. The client derives open or closed with the rule
above: season first, then schedule, in the cluster's timezone.

`updated_at` changes with the information, `last_confirmed_at` with a like.

## 3. Contributions

| Route | Role | Does |
|---|---|---|
| `POST /utilities/{id}/vote` | USER | `LIKE`, `DISLIKE` or `NONE` |
| `POST /utilities/suggest` | USER | Create, edit or remove a place |
| `GET /me/suggestions` | USER | Own suggestions with status and the moderator's reason |

**`POST /utilities/suggest`** answers 202 when the suggestion waits for review, and 201 when a staff
member's suggestion was applied at once.

| `suggestion_type` | `target_point_id` | `suggested_data` |
|---|---|---|
| `CREATE_POINT` | not allowed | `name`, `coordinates` and `cluster_id` required |
| `EDIT_POINT` | required | Only what changes; at least one change |
| `DELETE_POINT` | required | Not allowed |

- In an edit, a single value overwrites, a list replaces the whole list (`[]` clears it), and an
  absent field stays.
- `season` is `[start_month, end_month]`; `[]` means all year.
- `reason` is the submitter's explanation. On its own it is not a change.
- `proof_of_ownership_s3_key` claims ownership, and is enough for an edit.
- Coordinates must lie inside the cluster's `bounds`.
- A second waiting suggestion by the same user for the same place is a 409; staff are exempt.
- `is_active: true` on an edit restores a removed place; staff only.
- Limits: 3 images, 20 tags, 21 schedule entries.

## 4. Uploads

`POST /uploads/presigned-url` (USER) returns `upload_url`, `upload_fields` and the storage key. Send
the photo to that URL as a multipart form, with the file as the last field. Images only, up to
10 MiB. A photo that is not submitted within about a day is deleted.

## 5. Moderation

| Route | Role | Does |
|---|---|---|
| `GET /moderation/suggestions` | MODERATOR | Suggestions, newest first; filter by `status` |
| `PATCH /moderation/suggestions/{id}/resolve` | MODERATOR | `APPROVE` or `REJECT`, with an optional `reason` |

An approval that can no longer be applied is a 404 or 400, and the suggestion keeps waiting.

## 6. Users

| Route | Role | Does |
|---|---|---|
| `POST /users` | none for USER, ADMIN for staff roles | Creates an account with a password |
| `GET /users` | ADMIN | All accounts |
| `PATCH /users/{id}/role` | ADMIN | Changes a role and ends that user's sessions |

The last active admin cannot be demoted (409). Accounts are deactivated only in the console.

## 7. Metadata

| Route | Role | Does |
|---|---|---|
| `GET /clusters` | public | Regions with `timezone` and `bounds` |
| `GET /tags` | public | All tags with `name` and `display_name` |
| `POST /tags` | MODERATOR | Adds a tag. Names are lowercase snake_case and can never be changed or deleted |
