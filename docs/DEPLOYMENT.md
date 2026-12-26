# Deployment guide

How to put Berlivable online with [Neon](https://neon.com) for the database and
[Vercel](https://vercel.com) for the web app and the API. Do the steps in order. How the parts fit
together is in [ARCHITECTURE.md](ARCHITECTURE.md#hosting).

First set up the project locally, see the [development guide](DEVELOPMENT.md).

**Releases decide what is online.** Work is merged into `main`, which changes nothing in public.
`make release` publishes `main` as a GitHub release and moves the branch `production` to it. Vercel
deploys that branch. Nothing else may write to `production`.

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
make prod-migrate
make prod-seed
make prod-plan
make prod-apply
make prod-reader
```

| Command | What it does |
|---|---|
| `prod-migrate` | Creates the tables |
| `prod-seed` | Adds the cluster and the tags, no places |
| `prod-plan` | Downloads the city's data and writes three plans |
| `prod-apply` | Adds the places, after you have read the plans |
| `prod-reader` | Sets up the read-only user of the API and prints its address |

- Before `prod-apply`, check in the output of `prod-plan` that `refused` and `outside cluster` are 0
  and that there are about 540 toilets, 240 fountains and 140 cool rooms. The details are in
  `backend/build/ingest/production/`.
- `stale=1` for the cool rooms is expected: Rathaus Pankow is also a toilet, and
  [two datasets in one place](PROGRESS.md#to-do-merge-places-from-several-datasets) need a decision.
- If `prod-apply` is interrupted, wait a minute, then run `prod-plan` and `prod-apply` again.
- Copy the address that `prod-reader` prints for step 3. It is shown only once. Running the command
  again makes a new password, and the site stops working until Vercel has it.

Never run other commands of `backend/Makefile` against this database. `seed`, `seed-users` and
`seed-demo` add invented places or accounts.

## 3. Create the site

1. Publish the first release. This also creates the branch `production`:

   ```bash
   make release VERSION=0.9.0
   ```

2. In Vercel, import the GitHub repository. Leave the root directory at the top of the repository:
   [vercel.json](../vercel.json) describes both services and the region.
3. Add these environment variables before the first deployment. Choose *Production* only while adding
   them; it cannot be changed later for secret ones, only by deleting and adding them again:

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | The address from `make prod-reader` |
   | `DATABASE_TRANSACTION_POOLER` | `true` |
   | `PUBLIC_READ_ONLY` | `true` |
   | `ENVIRONMENT` | `production` |
   | `CLIENT_IP_HEADER` | `X-Forwarded-For` |
   | `JWT_SECRET` | The output of `openssl rand -hex 32` |

4. Deploy. The first deployment uses `main`, which equals the release.
5. Vercel only accepts a branch that it has deployed. Under *Deployments*, *Create Deployment*, deploy
   the branch `production` once.
6. In the project's settings, open *Environments*, *Production*, *Branch Tracking*. Change `main` to
   `production` and save.

- From then on, only a release updates the site. Changed variables need a new deployment.
- Without `PUBLIC_READ_ONLY` or `JWT_SECRET` the API does not start. Previews of other branches
  therefore show the web app without places.
- *Git Fork Protection* is on by default. Keep it on, and never authorize a deployment of a pull request that you have not
  read: its code could read the variables.

## 4. Protect the site

In the project, open *Firewall*:

| Setting | Value |
|---|---|
| Custom rule | Path starts with `/api`: rate limit, fixed window, 600 requests in 300 seconds per IP, then *Too Many Requests (429)* |
| AI Bots | Deny |
| Bot Protection | Log. Switch to *Challenge* only if the traffic shows a need |

Changes take effect only after *Review Changes* and *Publish*.

**In an emergency,** such as a flood of requests: *Firewall*, menu `⋯`, *Enable Attack Mode*. Each
visitor then passes a short check. It switches itself off after the time you choose.

## 5. Check the result

```bash
SITE=https://….vercel.app
for page in / /places/1 /licenses.md /fonts/Inter-OFL.txt /api/v1/tags /api/v1/utilities/1 \
  /panel /api/v1/auth/login; do
  curl -s -o /dev/null -w "%{http_code} $page\n" "$SITE$page"
done
```

The last two must answer 404 and all others 200.

- `curl -sI $SITE/` shows a `content-security-policy`.
- The map loads in the light and the dark theme, and the search finds places on a phone and a desktop.
- In Vercel's logs, the line `application started` shows `public_read_only: true` and
  `db_transaction_pooler: true`.
- In the logs, requests from two networks, for example Wi-Fi and mobile data, have different values of
  `client_ip_hash`, and a repeated request has the same one. Otherwise visitors share one rate limit.
- A request with a false address, `curl -H 'X-Forwarded-For: 1.2.3.4' $SITE/api/v1/tags`, keeps the
  `client_ip_hash` of your other requests.
- The function runs in `fra1`.
- The hosting text on `/legal` matches the setup.

## Update the data

Run `make prod-plan`, read the plans, then run `make prod-apply`.

These commands apply additions and changes only. Removals and unclear matches stay in the plan and
are not applied.

## Update the application

1. Merge the changes into `main` and wait for the checks.
2. If they add a migration, run `make prod-migrate`. The running version must still work with the new
   tables.
3. Run `make release VERSION=…`. It refuses if a check of `main` has failed or is still running, lists
   the changes and asks first. The release notes come from the pull requests; edit them on GitHub.

| Version | Use |
|---|---|
| `0.9.0`, `0.9.1`, … | Before the competition entry |
| `1.0-competition` | The entry itself |
| `1.0.1`, `1.1.0`, … | Corrections and new features after it |

The app shows its version below the navigation, on a phone at the end of the Settings page. In Vercel, a
deployment shows only its commit; the release on GitHub names the same one.

A release made on GitHub's website alone changes nothing online, because it does not move
`production`.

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
