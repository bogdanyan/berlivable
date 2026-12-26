# Backend

REST API, open data import and admin console: Python, FastAPI and SQLAlchemy on PostgreSQL with
PostGIS. Photos go to S3-compatible storage, locally MinIO.

- Run it together with the web app: [docs/DEVELOPMENT.md](../docs/DEVELOPMENT.md)
- How the API behaves: [docs/API.md](../docs/API.md)
- How the parts fit together: [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md)
- Tables: [docs/db_schema.dbml](../docs/db_schema.dbml)
- Rules for changing the code: [CLAUDE.md](CLAUDE.md)

## Run

You need Docker, [uv](https://docs.astral.sh/uv/) and `make`. Ports 5432, 8000, 9000 and 9001 must
be free. Run everything from `backend/`; `make help` lists all commands.

```bash
make init-seed    # database, storage and 24 invented sample places
make run          # http://localhost:8000, API reference at /docs
make test lint
```

`make init-demo` adds demo accounts, ratings and waiting suggestions; sign in to the console as
`demo.moderator@example.com` with `DemoPass!2026`. `make down` stops the services
and keeps the data; `make nuke` deletes it.

No configuration is needed locally. All settings are explained in `.env.example`; copy it to `.env`
to change one.

For a database without sample places, run `uv run python -m app.db.seed --reference-only` after
`make migrate`: it adds only the cluster and the tags.

## Public hosting

| Setting | Use |
|---|---|
| `PUBLIC_READ_ONLY=true` | Serves only the public read routes; everything else is a 404 |
| `DATABASE_TRANSACTION_POOLER=true` | `DATABASE_URL` points at a transaction pooler |
| `CLIENT_IP_HEADER`, `CLIENT_IP_TRUSTED_HOPS` | Read the visitor's IP from the proxy's header, for rate limits and logs |

The steps are in the [deployment guide](../docs/DEPLOYMENT.md).

Migrations put PostGIS in the schema `extensions` and add it to the database's `search_path`; where
PostGIS is already installed, it stays. They need a direct or session-pooler connection, and a user
that owns the database unless its `search_path` already includes the schema.

## Update the open data

The backend reads three live WFS services of the city. The first import fills the map; every later
one is an update and changes only what changed at the source. Updates are started by hand, in one of
two ways.

| `SOURCE` | Dataset |
|---|---|
| `berlin_toilets` | Public toilets |
| `berlin_fountains` | Drinking fountains |
| `berlin_cool_rooms` | Cool rooms |

### In the admin console

Open *Imports* as an admin and press *Sync* next to a dataset. The console downloads the current
data and shows what would be added, changed or removed. *Apply* writes the additions and changes.
Removals and unclear matches are decided one by one. Nothing is written before you approve it.

### On the command line

```bash
make ingest-plan SOURCE=berlin_toilets OUT=build/toilets.json    # download and compare; writes no places
make ingest-apply SOURCE=berlin_toilets PLAN=build/toilets.json  # apply the reviewed plan
```

The command line applies additions and changes only. To decide removals and unclear matches, press
*Sync* in the console.

### Without a network

`tests/fixtures/` holds a saved copy of each dataset, used by the tests. To import one, add
`FIXTURE=tests/fixtures/berlin_toilets_wfs.json` to `make ingest-plan`.

## Data sources as plugins

Open data comes in many shapes, and it is never complete. The backend is therefore built around one
idea: **every source, including people, feeds the same map in the same way.**

```
City datasets ── plugin per source ──┐
                                     ├─ suggestion ── review ── map
People ───────── app or console ─────┘
```

**A plugin is one Python file** that answers only what is special about its source:

- where the data is, its licence, its publisher and its coordinate system
- how to download it (`fetch`)
- how its fields become a place: name, tags, hours, season, accessibility (`normalize`)

**Everything else is shared** and needs no change: recognising a place that is already known,
updating only what changed, spotting removed places, the review before anything is written, the
admin console, and the source credit on each place. The three current plugins are about 200 lines
each.

**To add a source:**

1. Write `app/ingest/<source>.py`. For a WFS service of the city, extend `BerlinWfsSource` and map
   the fields. For any other format, such as CSV or another API, implement the `Source` protocol in
   `app/ingest/sources.py`.
2. Register it there. It then appears in the console and on the command line.
3. If it brings a new kind of help, add a tag in the console. No database change is needed.
4. Save a copy of the data in `tests/fixtures/` and test the plugin against all of it.

**People are a source too.** Users can add places, correct them, report them for removal and attach
photos; a moderator decides. When the city's data is updated later, a correction stays unless the
city changed that same detail. If a dataset seems to list a place that somebody already added, a
person decides whether it is the same one, so nobody's work is overwritten by accident.

Places from two datasets always stay separate, even at the same address, because each has its own
hours and details.

User contributions work in the backend today. The public web app will offer them in a future version.

## Admin console

`http://localhost:8000/panel` is for reviewing suggestions, editing places, and managing tags, users
and imports. For an account, set `ADMIN_EMAIL` and `ADMIN_PASSWORD_HASH` in `.env` and run
`make seed-users`. Create the hash with `uv run python -m app.core.passwords 'your password'`, and
put it in single quotes. Locally, the command also creates `moderator@moderator.com` and
`test@test.com` with the same password.

## Layout

| Path | Holds |
|---|---|
| `app/main.py` | Application, middleware order, routers |
| `app/core/` | Settings, sign-in, errors, limits, logging, cluster grid, storage |
| `app/db/` | Tables, sessions, sample data, and the shared write logic |
| `app/routers/`, `app/schemas/` | JSON API and its models |
| `app/panel/` | Admin console: one module per screen, templates, static files |
| `app/ingest/` | Import: `berlin_*.py` read a feed, `matching.py`, `merge.py` and `plan.py` decide, `run.py` (command line) and `runner.py` (console) execute |
| `alembic/` | Database migrations |
| `tests/` | Tests, and full copies of the three feeds in `fixtures/`, plus earlier opening-hours texts |

## Logs

One JSON object per line in the terminal of `make run`. Every response has an `X-Request-ID`; its log
lines carry the same `request_id`.
