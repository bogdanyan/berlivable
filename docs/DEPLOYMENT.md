# Deployment guide

How to put Berlivable online with [Neon](https://neon.com) for the database and
[Vercel](https://vercel.com) for the web app and the API. Do the steps in order. How the parts fit
together is in [ARCHITECTURE.md](ARCHITECTURE.md#hosting).

First set up the project locally, see the [development guide](DEVELOPMENT.md).

**Secrets:** the database addresses hold passwords. Keep them only in `backend/.env.production`,
which Git ignores, and in Vercel's settings.

## 1. Create the database

1. In Neon, create a project in the region **AWS Europe Central 1 (Frankfurt)**. The region cannot be
   changed later. Choose Postgres 16 or newer and no additional services.
2. In the settings of the compute, set the minimum and maximum size to **0.25 CU**.
3. Press *Connect*, switch **connection pooling off** and copy the address. Its host name must not
   contain `-pooler`.
4. Create the file `backend/.env.production`:

   ```bash
   DATABASE_URL='postgresql://…'
   ```

## 2. Fill the database

Run these in the root folder. Each command that writes shows the database and asks you to type
`production`.

```bash
make prod-migrate   # creates the tables
make prod-seed      # adds the cluster and the tags, no places
make prod-plan      # downloads the city's data and writes three plans
make prod-apply     # adds the places, after you have read the plans
make prod-reader    # sets up the API's read-only user and prints its address
```

- Before `prod-apply`, check in the output of `prod-plan` that `refused` and `outside cluster` are 0
  and that there are about 540 toilets, 240 fountains and 140 cool rooms. The details are in
  `backend/build/ingest/production/`.
- `stale=1` for the cool rooms is expected: Rathaus Pankow is also a toilet, and
  [two datasets in one place](PROGRESS.md#to-do-merge-places-from-several-datasets) need a decision.
- Copy the address that `prod-reader` prints for step 3. It is shown only once. Running the command
  again makes a new password, and the site stops working until Vercel has it.

Never run other commands of `backend/Makefile` against this database. `seed`, `seed-users` and
`seed-demo` add invented places or accounts.

## 3. Create the site

1. In Vercel, import the GitHub repository. Leave the root directory at the top of the repository:
   [vercel.json](../vercel.json) describes both services and the region.
2. Add these environment variables for *Production* and *Preview* before the first deployment:

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | The address from `make prod-reader` |
   | `DATABASE_TRANSACTION_POOLER` | `true` |
   | `PUBLIC_READ_ONLY` | `true` |
   | `ENVIRONMENT` | `production` |
   | `CLIENT_IP_HEADER` | `X-Forwarded-For` |
   | `JWT_SECRET` | The output of `openssl rand -hex 32` |

3. Deploy. From then on, each push to `main` updates the site. Changed variables need a new deployment.

Services are a beta feature of Vercel. If they do not work, use two projects: one with the root
directory `backend`, and one with `web` that forwards `/api/*` to the first.

## 4. Protect the site

In the project, open *Firewall*:

| Setting | Value |
|---|---|
| Custom rule | Path starts with `/api`: rate limit, fixed window, 600 requests in 300 seconds per IP, then deny |
| AI Bots | Deny |
| Bot Protection | Log. Switch to *Challenge* only if the traffic shows a need |

**In an emergency,** such as a flood of requests: *Firewall*, menu `⋯`, *Enable Attack Mode*. Each
visitor then passes a short check. It switches itself off after the time you choose.

## 5. Check the result

```bash
SITE=https://….vercel.app
for path in / /places/1 /licenses.md /fonts/Inter-OFL.txt /api/v1/tags /panel /api/v1/auth/login; do
  curl -s -o /dev/null -w "%{http_code} $path\n" "$SITE$path"
done
```

The last two must answer 404 and all others 200. If `/api/v1/auth/login` answers anything else,
`PUBLIC_READ_ONLY` is not set: correct it at once.

- `curl -sI $SITE/` shows a `content-security-policy`.
- The map loads in the light and the dark theme, and the search finds places on a phone and a desktop.
- In Vercel's logs, the line `application started` shows `public_read_only: true` and
  `db_transaction_pooler: true`.
- In the logs, requests from two networks, for example Wi-Fi and mobile data, have different values of
  `client_ip_hash`, and a repeated request has the same one. Otherwise visitors share one rate limit.
- The function runs in `fra1`.
- The hosting text on `/legal` matches the setup.

## Update the data

```bash
make prod-plan      # then read the plans
make prod-apply
```

These commands apply additions and changes only. Removals and unclear matches stay in the plan and
are not applied.

## Update the application

- **Code:** merge to `main`.
- **Database changes:** if the change adds a migration, run `make prod-migrate` before merging. The
  running version must still work with the new tables.
- **Undo:** *Instant Rollback* on the project's overview page returns to the previous deployment. It
  does not change the database. Neon can restore the database to a moment in the last 6 hours.

## Free limits

A service that uses up its limit stops. Do not set up monitoring that calls the API regularly: it
keeps the database awake.

| Service | Per month | Where to read it |
|---|---|---|
| Neon | 100 compute hours (400 hours awake at 0.25 CU), 5 GB traffic | Project dashboard |
| Vercel | 4 hours of processor time, 1 million requests, 100 GB traffic to visitors, 10 GB from the services | *Usage* |

The dates for checking are in [PROGRESS.md](PROGRESS.md#risks).
