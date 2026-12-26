# Development guide

How to run, debug and check the whole project on your own computer. Details of one part are in the
[backend README](../backend/README.md) and the [web README](../web/README.md).

## What you need

- Docker, running
- [uv](https://docs.astral.sh/uv/)
- Node.js 24 or newer
- `make`

The ports 5173, 8000, 5432, 9000 and 9001 must be free, or [changed](#ports).

## First run

```bash
make setup    # packages, test browsers, database, storage, cluster and tags
make data     # the saved copies of the three city datasets
make dev      # app on http://localhost:5173, API on http://localhost:8000/docs
```

`make setup` can be repeated at any time, for example after pulling changes. It deletes no data.

## Commands

Run these in the root folder. `make help` lists them.

| Command | What it does |
|---|---|
| `make dev` | Runs both apps and reloads them when code changes |
| `make dev-readonly` | Runs both apps as in production: only the public read routes, and the built web app |
| `make data` | Loads the saved copies of the datasets |
| `make data-live` | Loads the current datasets from the city's services |
| `make check` | Runs all checks |

- `Ctrl-C` stops both apps. If one of them ends, the other is stopped too.
- The database and the storage keep running. `make -C backend down` stops them and keeps the data;
  `make -C backend nuke` deletes the data.

## Data

- `make data` and `make data-live` add new places and apply changes without asking. Removed places
  and unclear matches wait for a decision in the [admin console](#admin-console).
- `make data` after `make data-live` can turn places back to the older saved state. Run
  `make data-live` again to update them.
- `setup`, `data`, `data-live` and `check` refuse to run when `DATABASE_URL` points at another
  computer.
- Only the `prod-*` commands work on the production database. See the
  [deployment guide](DEPLOYMENT.md).
- For invented sample places, run `make -C backend seed`.

## Admin console

The console is at <http://localhost:8000/panel> while `make dev` runs. It needs an
[account](../backend/README.md#admin-console). `make dev-readonly` does not serve it.

## Ports

| Port | Used by | Change it with |
|---|---|---|
| 5173 | Web app | `PORT` |
| 8000 | API | `API_PORT` |
| 5273 | Web app during the browser tests | `E2E_PORT` |
| 5432 | Database | `backend/.env` |
| 9000, 9001 | Storage and its console | `backend/.env` |

For example: `make dev PORT=5200 API_PORT=8200`.

To run a second checkout with its own data, create `backend/.env` there before `make setup`:

```bash
COMPOSE_PROJECT_NAME=berlivable-2
POSTGRES_PORT=5442
DATABASE_URL=postgresql+psycopg://berlivable:berlivable@localhost:5442/berlivable
MINIO_PORT=9010
MINIO_CONSOLE_PORT=9011
S3_ENDPOINT_URL=http://localhost:9010
```

## Debugging in VS Code

Open the root folder and install the recommended extensions. Stop `make dev` first, because the
configurations use the same ports. The database must be running: `make -C backend up`.

| Configuration | What it does |
|---|---|
| API and web app | Both of the next two |
| API | Runs the API with breakpoints, without reload |
| Web app in Chrome | Runs the web app and opens it in Chrome with breakpoints |
| Backend tests in this file | Runs the open test file with breakpoints |

## Checks

`make check` runs the same checks as the CI, including the browser tests in Chromium and WebKit.
`make check-backend` and `make check-web` run one half. The browser tests start their own web server
and need no API.

To see what a failed browser test did, open its trace in `web/`:

```bash
npx playwright show-trace test-results/<test>/trace.zip
```

In the CI, the traces are attached to the failed run as `playwright-traces`.

## If something fails

| Message | What to do |
|---|---|
| `Port … is in use` | Stop the other program, or choose another [port](#ports) |
| `port is already allocated` from Docker | Another database or storage uses the port. Stop it, or change `backend/.env` |
| `dev accounts skipped: ADMIN_PASSWORD_HASH is unset` | Nothing, unless you need the [admin console](#admin-console) |
