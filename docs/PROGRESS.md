# Plan and progress

What we are building, why, and who does what. This is the status of record. The working rules are in
[CLAUDE.md](../CLAUDE.md).

## Goal

Berlivable enters the
[Open-Data-Ideenwettbewerb Berlin 2026/27](https://www.berlin.de/moderne-verwaltung/e-government/open-data-wettbewerb-1730431.php)
as a free, non-commercial web app. It turns three separate city datasets into one answer to an
everyday question: where is the nearest toilet, drinking water or cool room that is open now?

**Our key strength** is the backend: each data source is a plugin, and people's corrections survive
later updates from the city. The submission texts and the README lead with this. See
[Data sources as plugins](../backend/README.md#data-sources-as-plugins).

**The entry is finished when** anyone can open a public address on a phone or a desktop, in German or
English, find a place, see where the information comes from, and look at a summer day in the middle
of winter.

**Not part of it:** public accounts and contributions, a mobile app, analytics. The backend can do
the first; the web app only shows them as future features.

## Competition rules that shape the work

| Rule | What it means for us |
|---|---|
| Entry by 15 Jan 2027, 23:59, by email | Feature freeze 10 Jan, submit 13 Jan |
| Reachable at the deadline and for the jury on 15 Feb; award on 26 May | The free limits must last (T9) |
| At least one dataset from daten.berlin.de, all of them linked | Toilets, drinking fountains, cool rooms |
| Complete source code, with server and data preparation, under an open licence | EUPL-1.2, and CC BY 4.0 for texts and images |
| Seasonal entries need screenshots, a video or a selectable date | The date and time picker is a core feature (T3, T5) |
| Use of AI is named, with the tool, its purpose and how the result was checked | A field in the form (T10) |
| Sources outside daten.berlin.de are named, with link and licence | The map services, in [THIRD_PARTY.md](../THIRD_PARTY.md) |
| No personal data of others | No public accounts, no analytics |

**Scoring:** relevance 25, use of data 20, creativity 20, clarity, design and accessibility 20,
technology and reuse 15. Accessibility, the German interface and careful data handling are therefore
core work, not polish.

**If time runs short,** cut in this order: onboarding, list beside the map on desktop, dark base map.
Never cut the date picker, the German interface or accessibility.

## Order of work

One task is one branch and one pull request. Technical decisions and their reasons are in
[ARCHITECTURE.md](ARCHITECTURE.md), and screen behaviour is in [FUNCTIONAL.md](FUNCTIONAL.md).

| Wave | Tasks | Starts after |
|---|---|---|
| 0 | T1 | |
| 1 | T2, T3, T4, T12 in parallel | T1 |
| 2 | T5, T6, T7 in parallel | T4 |
| 3 | T8, T13 in parallel | T2, T3, T5, T6, T7, T12 |
| 4 | T9, T10, T14 in parallel | T8, T13 |
| 5 | T11 | T9, T10, T14 |

## T1 Repository and contracts

**Status:** done

- **Owns:** root files, `docs/`, the scaffold of `web/`.
- **Delivers:** backend, licences, CI, API types, design tokens, filter state, `ComingSoon`,
  translations setup, fixtures, shared docs.
- **Done when:** both CI workflows pass, no secret is found, and the docs name no file or command
  that does not exist.

## T2 Backend for public hosting

**Status:** done

- **Owns:** `backend/app/main.py`, `backend/app/core/`, `backend/app/db/session.py`,
  `backend/app/db/seed.py`, `backend/alembic/env.py`, and their tests.
- **Delivers:**
  - `PUBLIC_READ_ONLY` setting: mounts only `/health`, `GET /tags`, `GET /clusters`, both search
    routes and `GET /utilities/{id}`.
  - PostGIS in a schema named `extensions` (`search_path` is `public, extensions`), with
    autogenerate still clean.
  - Connections through a transaction pooler: `NullPool` and `prepare_threshold=None`.
  - Client IP from a trusted forwarded header when configured, so visitors behind a proxy do not
    share one rate limit.
  - `--reference-only` seed: cluster and tags, no places.
- **Done when:** a test walks the routes in read-only mode and finds only the allowed ones; the
  default mode still serves `/panel`; migrations run with PostGIS in `extensions`; the reference seed
  creates 0 places.

## T3 Date and time in search

**Status:** done

- **Owns:** `backend/app/routers/utilities.py`, `backend/app/schemas/search.py`, and their tests.
- **Delivers:** both search endpoints judge season and hours at `at` instead of now.
- **Done when:** a fountain is open for a July `at` and closed for a February one; overnight hours
  work; cluster counts still add up to the search total with `at` set.

## T12 Import: new opening-hours formats

**Status:** done

- **Owns:** `backend/app/ingest/`, and the import tests and saved feeds in `backend/tests/`.
- **Why:** the city changed how it writes some opening hours. With the live data of 25 Dec 2026, 25
  known places would lose their structured hours (17 toilets, 8 cool rooms) and 8 cool rooms their
  season, so "open now" would be wrong or unknown for them.
- **Delivers:**
  - Reading the new texts, for example `Geöffnet: 01.06.-31.08. Mo-Do 09:00-17:00 Fr 09:00-15:00`:
    a season behind a leading word, and several day groups on one line.
  - A rule for `24h Winterschließzeit bei Temperaturen unter 4 bis 5 Grad Minus …`. Closing in frost
    cannot be stored as hours, so the place keeps its 24 hours and the frost note stays in the
    description.
  - A review of the other hours that still end up as text: 109 of 537 toilets and 36 of 140 cool
    rooms.
  - Refreshed saved copies of the feeds, with the old formats still covered by tests.
- **Done when:** updating from the old saved copies to the live data loses no hours or season that
  the source still states in a readable form, and unreadable text is still kept as text.

## T4 App shell and design system

**Status:** done

- **Owns:** `web/src/ui/`, `web/src/app/`, `web/src/theme/`.
- **Delivers:** navigation for both widths, theme and language switches, buttons, cards, chips, tag
  icons, loading, error and empty states, and a gallery page.
- **Done when:** the gallery shows every component in both themes, and axe reports no serious issue.

## T5 Home, filters, date picker

**Status:** done

- **Owns:** `web/src/features/home/`, `web/src/features/filters/`, `web/src/features/when/`.
- **Done when:** the list sorts, filters and pages; refusing location leaves the page usable;
  reloading keeps the whole state from the URL.

## T6 Map

**Status:** done

- **Owns:** `web/src/features/map/`.
- **Delivers:** counts and clustered places, preview of the selected place, recenter button, fallback
  base map. The building rules are in the *T6* notes of `web/CLAUDE.md`.
- **Base map styles** (free, no key):
  - light: `https://sgx.geodatenzentrum.de/gdz_basemapde_vektor/styles/bm_web_col.json`
  - dark (beta): `https://basemap.de/data/produkte/web_vektor/styles/bm_web_drk.json`
  - fallback: `https://tiles.openfreemap.org/styles/liberty` and `/dark`
- **Done when:** Playwright covers pan, zoom, a tap on a bubble and on a pin, and the theme switch,
  in Chromium and WebKit.

## T7 Place, suggest, settings, onboarding

**Status:** done

- **Owns:** `web/src/features/place/`, `web/src/features/suggest/`, `web/src/features/settings/`,
  `web/src/features/onboarding/`.
- **Delivers:** also the data sources page, and the imprint and privacy page with placeholders (T9
  fills them).
- **Done when:** every unsupported control shows the badge and sends no request, and each place names
  its source.

## T8 Local run and integration

**Status:** done

- **Owns:** a root `Makefile`, a development guide in `docs/`, and `.github/workflows/web.yml`. Fixes go
  to the package concerned.
- **Delivers:**
  - Root commands: `make setup`, `make data` (saved feeds), `make data-live`, `make dev` (both apps),
    `make dev-readonly` (as in production), `make check` (all checks, including Playwright).
  - Playwright in CI: a second job in the web workflow runs the browser tests in Chromium and WebKit,
    and keeps the traces of failed tests.
  - Editor configurations for debugging both apps.
  - Every screen checked against the real API, in both languages and themes, and with the API stopped.
  - The console's import and place editing checked by hand.
  - A pass over all docs.
  - On a phone, the "location blocked" message no longer covers the map credit.
- **Done when:** a fresh clone reaches a working app using only the guide, all checks pass in both
  modes, the browser tests pass in CI, and the project owner has approved the local app.

## T13 Import: texts in German

**Status:** done

- **Owns:** `backend/app/ingest/` and the import tests in `backend/tests/`.
- **Why:** the import adds English words to German data, such as `Public toilet: …`,
  `Public drinking fountain: …`, `Operated by …`, `Model:`, `Installed` and `Opening hours:`. They
  show in the German interface.
- **Delivers:** the import writes these words in German. The web app's special case for `Free` in
  `web/src/features/place/` is changed to match.
- **Done when:** no English word added by the import is left, and an update of already imported places
  changes their texts without creating duplicates.

## T14 Accessibility

**Status:** done

- **Owns:** the parts of `web/src/`, `web/e2e/`, `web/index.html` and `web/eslint.config.js` named below,
  and the accessibility texts in both README files.
- **Why:** design and accessibility give up to 20 points. The default look stays as it is.
- **Delivers:**
  - Text size *Normal* or *Large* in the settings. On iOS the app follows the system's text size.
  - A check mark on selected tags, and a clear selected state in high-contrast mode.
  - Stronger borders and muted text when the system asks for more contrast.
  - An accessibility statement at `/accessibility`, and a short one in the README files.
  - For screen readers: German names are marked as German, and Safari announces lists.
  - On a phone held sideways, more height for the map. Messages stay for 8 seconds.
- **Done when:** the default text sizes and layout are unchanged, the browser tests cover large text,
  high contrast and the statement, and the project owner has approved the look. The check on an iPhone
  is part of T11.

## T9 Production deployment

**Status:** in progress

- **Owns:** Vercel configuration, `prod-*` make targets, a deployment guide in `docs/`. The project
  owner creates the accounts and follows the guide.
- **Vercel setup, tried first:** one project with [Services](https://vercel.com/docs/services) (beta),
  so that the backend has no public address of its own. One `vercel.json` in the root folder sends
  `/api/*` to `backend/` (entry `app.main:app`) and the rest to `web/`. Keep it if the API runs in
  Frankfurt, sees each visitor's IP and serves only the public read routes. Otherwise use two projects,
  where the web project forwards `/api/*` to the API.
- **Bot protection in Vercel's firewall:** with two projects, set it on both.
  - A rate limit on `/api`: 600 requests in 5 minutes per IP. Test that visitors are counted
    separately.
  - AI crawlers are blocked.
  - Bot Protection only logs. Switch it to challenge if the logs show a need.
  - The guide explains Attack Mode, the emergency switch.
- **Database:** a Neon project in Frankfurt; the region cannot be changed later. Its terms allow private
  persons. It sleeps after 5 minutes without requests and wakes with the next one. PostGIS is in the
  schema `extensions`. The API uses the transaction pooler (the host name with `-pooler`); migrations,
  imports and the local console use the direct connection.
- **Data:** cluster and tags from the reference seed, then the three live feeds, planned and reviewed
  before applying. Never run `make seed`, `seed-users` or `seed-demo` against production.
- **API:** region Frankfurt (`fra1`), with `ENVIRONMENT=production`, `PUBLIC_READ_ONLY=true`,
  `DATABASE_TRANSACTION_POOLER=true`, `CLIENT_IP_HEADER` and a random `JWT_SECRET`. Check which header
  and hop count carry the visitor's IP, so that visitors do not share one rate limit. Check
  that `SHOW search_path` through the pooler includes `extensions`.
- **Releases:** only `make release` changes the public site. It publishes `main` as a GitHub release.
- **Prepared:** `vercel.json`, the `prod-*` commands, the read-only database user and the
  [deployment guide](DEPLOYMENT.md). The production database holds the places.
  The site is at <https://berlivable.vercel.app>. **Open:** the remaining checks in the guide.
- **Imprint and privacy:** `/legal` has its texts in both languages. After the deployment, compare the
  hosting paragraph with the real setup.
- **Licences:** the site serves `licenses.md` (made by the web build) and both font licences.
- **Free limits per month:** Neon gives 100 compute hours, about 400 hours awake at the smallest size,
  and 5 GB of traffic. Vercel gives 4 hours of processor time and 100 GB of traffic. A service that
  runs out stops. Limit the compute size to the smallest, send no regular requests that keep the
  database awake, and describe in the guide where to read the usage.
- **Safety:** only `prod-*` commands read the production settings, and each asks before writing.
- **Done when:** the public address works on a phone and a desktop; about 920 places are live and
  none of the invented ones; `/panel` and `/api/v1/auth/login` answer 404.

## T10 Submission material

**Status:** not started

- **Owns:** `README.md`, and a data description, form drafts and screenshots in `docs/`.
- **Delivers:**
  - The final README, and a description of the datasets, processing steps and known data problems.
  - Drafts for the form in German: a short description (up to 1,500 characters), the dataset list with
    links, and feedback on the data, taken from
    [OPEN_DATA_FEEDBACK.md](OPEN_DATA_FEEDBACK.md). No ZIP files: the
    organiser's mail system rejects them.
  - Screenshots in German, including a summer view.
- **The project owner** writes the methodology field and the declarations.

## T11 Final check

**Status:** not started

- **Owns:** no feature code.
- **Done when:** Playwright, axe and Lighthouse pass against production in both languages, both
  themes, at 390 px and 1440 px; on an iPhone, the app follows the system's text size and VoiceOver
  announces the lists; about 20 places match the source data; the project owner has approved
  texts and design and holds the rights to the logo; the release is tagged `v1.0-competition`; the
  entry is sent and confirmed.

## Risks

| Risk | Response |
|---|---|
| A free limit is used up and the site stops | Usage checked monthly, on 13 Jan and on 14 Feb; then pay for use |
| The base map is slow, or its dark beta style disappears | Fallback style |
| The first request is slow on free hosting | Loading states; measured in T9 |
| A feed changes or fails | Import before the freeze; every update is reviewed before it is applied |
| A local command reaches production by mistake | Separate `prod-*` commands that ask first |

## Not planned yet

Public accounts and contributions in the web app, comments, problem reports, more cities, offline
maps, scheduled imports, map-based editing in the console.

### To do: merge places from several datasets

One location can be in two datasets, such as the toilet and the cool room in Rathaus Pankow. They
stay two places, and the import refuses to link them. A merge needs:

- **Control by hand:** an admin compares both records in the console and chooses the value for each
  field.
- **Hours per service,** because the toilet and the cool room open at different times.
- **All sources** named on the place.
- **Later updates** that respect the choices, and a removal from one dataset that keeps what the other
  still lists.
