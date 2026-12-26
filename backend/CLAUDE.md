@README.md

# Rules for changing the backend

How the API behaves is in `docs/API.md`. This file holds only what the code must respect. Breaking
one of these rules usually fails quietly; the reasons are in the module docstrings.

**Search**
- Both search endpoints filter through `PointQuery`. Add filters only there, or counts and places
  disagree.
- `_open_now_expression` checks the season before the hours. Keep that order.
- The cluster grid is computed from the bbox alone (`core/grid.py`), never from a zoom level.

**Writes**
- Change places only through `suggestions.submit_suggestion` and `resolve_suggestion`.
- The one-pending-suggestion rule exists twice: in the submit check and in
  `_pending_suggestion_expression` (`routers/utilities.py`). Change both.
- Check the bounding box at submit, never at merge.
- Never rename or delete a tag.
- Change roles and active state only through `db/accounts.py`. It revokes tokens and protects the
  last active admin.

**Uploads**
- Promote keys to `confirmed/` at submit, and run `validate_upload_keys` at submit and at merge.
- Delete objects only after the commit, through `discard_released_objects`.

**Security**
- A table that a public route reads belongs in `TABLES` of `db/reader.py`, or the public site cannot read
  it.
- Sign-in failures must be indistinguishable. Keep the login bounds in the handler, not the schema.
- API tokens carry no `scope`, console tokens carry `panel`; each side refuses the other. Rolling a
  console session keeps its `iat`.
- Console mutations are POSTs behind `csrf_protect`; a sub-router declares it itself. The CSP
  forbids inline script and style, and HTMX is vendored.
- Console screens hold no write logic; they call `db/` and `ingest/runner.py`.
- Rate limits are counted per process: run one uvicorn worker.

**Logging**
- Emit events with `log_event(...)`. Log a hash before sign-in and the `user_id` after, never an
  email or IP.
- Middleware is pure ASGI, and `RequestContextMiddleware` is added last. Mutate `RequestContext`;
  never `set()` it again.

**Sample data**
- `seed()` creates no users and never updates a row. Dev and demo accounts are local-only.
- Tests rely on properties of `POINTS`; read the note there before editing it.

**Import**
- Adapters declare their CRS and are registered in `sources.py`. An incomplete feed stops the run;
  one bad feature is skipped.
- Hours and season parsing is all-or-nothing per value; unreadable text goes to the description.
- Identity is location plus the source's own text, never our display name or an unstable feed id.
- The merge compares the last snapshot with the new one. Add new payload fields to
  `MERGEABLE_FIELDS`.
- A place and its ledger row commit together, one transaction per record.
- Never adopt a place the source did not import. Conflicts and removals wait for an admin.
- An admin can link a record only to a place a person added, never to one from another dataset
  (`adoption_refusal`). Linking copies nothing, so the second dataset's details would be lost.
- `RunState` always covers the whole feed, even when applying in chunks.
- One active run per source, enforced by a unique index. An ended run stays ended.
- Run timestamps use `statement_timestamp()`, not `now()`.

**Migrations and tests**
- `make revision m="…"` autogenerates a migration; review it. Revision ids are at most 32 characters.
- Upload tests skip silently without MinIO.
- Use the `log_records` fixture, not `caplog`. Console tests must send an `Origin` header.
- The import worker's thread is not tested; check it with
  `uv run python -m app.ingest.runner --source <key>`.

## Task notes

Each task edits only its own section.

### T2 Backend for public hosting

- `PUBLIC_ROUTES` in `main.py` is the allowlist for `PUBLIC_READ_ONLY`. A new or renamed public
  route must be named there and in `tests/test_public_read_only.py`.
- Never rely on a session-level `SET` or startup options at runtime; a transaction pooler drops
  them. `search_path` is a database setting made in `alembic/env.py`.
- PostGIS is in `extensions` on fresh databases (tests) and in `public` on the Docker image's own
  database (dev, CI). Support both: never write a schema name in front of a PostGIS object.
- Read the caller's IP only through `core/clientip.py`.

### T3 Date and time in search

- `_local_time_parts` is the only source of the moment for both search endpoints.
- `at` is already local to each point's cluster. Never convert it through UTC.

### T12 Import: new opening-hours formats

- `season.split_season` runs before `hours.parse_opening_hours`. It refuses a period when the rest of
  the text speaks about another part of the year, or when the period may be a closing time.
- When two groups name the same day, one may be an exception, and the value stays text.
  `_refuse_exceptions` lists the clear cases that are read.
- `_FROST_CLOSURE` in `berlin_toilets.py` keeps "24h" for toilets that close in frost. It is a product
  decision; the note stays in the description.
- Feeds reuse their own numbers. `_release_reassigned_ids` clears moved ids before an apply writes.
- After refreshing the saved feeds, add the texts that changed to `berlin_hours_previous.json`.

### T13 Import: texts in German

- Every word an adapter adds to a place is German. Suggestion reasons, plans, logs and the console stay
  English.
- When you change such a word, add the old one to `_EARLIER` in `ingest/wording.py`. Otherwise the
  merge takes the new wording for a change at the source and overwrites corrections.
- The web app translates exactly `Kostenlos` (`web/src/features/place/PlacePage.tsx`). Change both
  together.
