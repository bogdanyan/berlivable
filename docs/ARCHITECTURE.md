# Architecture

```
Browser ── web app (static files)
   │
   └─ /api/* ── FastAPI ── PostgreSQL + PostGIS
                   │
                   ├─ /panel   admin console
                   ├─ import   Berlin WFS feeds
                   └─ S3       photos (MinIO locally)
```

| Part | Technology |
|---|---|
| Web app | React, TypeScript, Vite, TanStack Query, MapLibre GL |
| API and console | Python, FastAPI, SQLAlchemy, GeoAlchemy2, Jinja2, HTMX |
| Database | PostgreSQL with PostGIS |
| Base map | basemap.de vector tiles; OpenFreeMap as fallback |

## Principles

- **Coordinates are the truth**, addresses are extra text. Geometry is WGS 84 (EPSG:4326) and served
  as GeoJSON in `[longitude, latitude]` order.
- **The API is independent of client and map provider.** The web app is its first client; a mobile app
  may follow.
- **One write path.** App, console and importer all submit suggestions. A user's suggestion waits for
  review, a staff member's is applied at once. The rules for limits, timestamps and photos therefore
  exist once.
- **Open or closed is decided on the server** for lists and counts, in the cluster's timezone.

## Reading places

Lists and close-up maps load places; far-out map views load exact counts on a grid, because a limited
page of places cannot give a correct count. Both [routes](API.md#2-places) share one filter
definition, so the numbers always agree.

## Writing places

1. A photo goes straight to storage with a short-lived signed upload. Unused uploads expire after a
   day.
2. The suggestion is submitted, and its photos are moved to permanent storage.
3. A moderator approves or rejects it. Approval merges it into the live place.

Removing a place hides it; the record stays, so an import does not create it again.

## Data import

The Berlin feeds are WFS services published under DL-DE Zero 2.0.

**Steps:** fetch, normalise, match, plan, approve, apply.

1. **The importer is a client of the write path.** It submits suggestions as a service account.
2. **Identity is location, not the feed's id.** The feeds renumber their records. Matching uses
   location and the source's text, and leaves unclear cases to a person.
3. **Three-way merge.** The last imported version of each place is stored. Only fields that changed
   in the source are updated, so local corrections survive.
4. **The preview is the review.** The plan is stored, and exactly that plan is applied.
5. **Nothing is removed implicitly.** A place missing from the feed is proposed for removal.

Coordinates arrive in EPSG:25833 and are converted. German opening hours and seasons become
structured data; text that cannot be read safely stays in the description. An incomplete feed stops
the import.

## Accounts and security

- Sign-in with email and password or Google; both give the same token. Roles are USER, MODERATOR
  and ADMIN. A role change, logout or deactivation revokes existing tokens.
- The console uses its own cookie session, separate from API tokens, with CSRF protection and a
  strict content security policy.
- Requests are limited in size and rate. Errors share one format and never expose internals.
- Logs are structured. Request logs hash IP addresses, and sign-in logs hash emails.

## Hosting

Planned; T9 sets it up. `make dev-readonly` runs the same setup locally.

| Part | Where |
|---|---|
| Web app | Vercel project, root directory `web/` |
| API | Second Vercel project, root directory `backend/` |
| Database | Neon in Frankfurt |

- **One address.** The web project forwards `/api/*` to the API, so no cross-origin setup is needed.
- **Production is read-only.** Only the public read routes are available. Console, sign-in and write
  routes are not.
- **The console runs locally**, if needed against the production database. Its imports run in a
  background thread, which serverless functions do not support.
- **The database sleeps** after 5 minutes without requests and wakes with the next one.

## Decisions

| Decision | Reason |
|---|---|
| Static single-page app | No server rendering needed; free to host |
| MapLibre with basemap.de | Free, no access key, official open geodata |
| Neon for the database | Its terms allow private persons; it has PostGIS and wakes by itself |
| Filters in the URL | Any view can be shared and survives a reload |
| Selectable date and time | Seasonal places can be explored in winter |
| No public accounts, no analytics | The app stores no personal data of visitors |
