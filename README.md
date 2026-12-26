# Berlivable

[![Backend](https://github.com/bogdanyan/berlivable/actions/workflows/backend.yml/badge.svg?branch=main)](https://github.com/bogdanyan/berlivable/actions/workflows/backend.yml)
[![Web](https://github.com/bogdanyan/berlivable/actions/workflows/web.yml/badge.svg?branch=main)](https://github.com/bogdanyan/berlivable/actions/workflows/web.yml)

**Open the app: [berlivable.vercel.app](https://berlivable.vercel.app)**

Berlivable is a map of everyday services in the city: toilets, drinking water, cool rooms, Wi-Fi,
baby-changing tables, device charging and water for dogs.

**The problem:** information about these services is scattered and incomplete. Each dataset has its
own format, opening hours are often free text, and some services have no open data at all. People who
notice a mistake have no simple way to correct it.

**The solution:** one platform that combines open data with contributions from the community. It
shows what is available nearby and open at a given time, and names the source of every place. It is
built for Berlin and can take in further datasets and kinds of services.

**Status:** online as a preview for the Open Data competition in Berlin, and still in development.

## Key features

- **One answer from several datasets.** Opening hours and seasons, often published as free text, become
  data that can be searched, so "open now" works across all sources.
- **New data sources plug in.** Each dataset is one small plugin. More Berlin data, or another
  publisher's, can join the same map.
- **People can improve open data.** The backend accepts corrections, and later updates from the city
  keep them.
- **Any day can be checked.** Choose a summer day in the middle of winter, and the map shows what is
  open then.

## Components

The backend exposes a REST API. The web app is its first client; a mobile app is a possible second one.
[Architecture](docs/ARCHITECTURE.md)

### Backend

**Purpose:** collects the open data, keeps it up to date and serves it to any client.

- **Data sources as plugins:** a plugin only describes its source. Matching, updating, review and source
  credits are shared by all. [How it works](backend/README.md#data-sources-as-plugins)
- **Safe updates:** only what changed at the source is updated, so corrections are kept. A person
  approves every update and confirms every removal.
- **Contributions:** the API supports accounts, new places, corrections, ratings and photos. Moderators
  review what users suggest.
- **Admin console:** for reviewing suggestions and managing places, users and imports.

**Technologies:** Python, FastAPI, SQLAlchemy, PostgreSQL with PostGIS

**More:** [Backend README](backend/README.md) · [API](docs/API.md)

### Web app

**Purpose:** helps people in Berlin find a place quickly, without an account.

- **List and map** share the same filters: kind of help, open now, wheelchair accessible and more.
- **Date and time picker** for planning ahead and for seasonal places such as drinking fountains.
- **Place details** with hours, season, fees, directions and the source of the data.
- **Privacy:** no analytics and no sign-in. Sharing the location is optional.

Contributing is not offered in the web app yet; those controls are marked as future features.

**Technologies:** React, TypeScript, Vite, TanStack Query, MapLibre GL, base map from basemap.de

**More:** [Web app README](web/README.md) · [Screens and features](docs/FUNCTIONAL.md)

#### Accessibility

The target is WCAG 2.2 AA:

- Everything can be used with a keyboard, and the list is the text alternative to the map.
- Larger text, light and dark themes, and support for the system's contrast and motion settings.
- Automated accessibility tests run in Chromium and WebKit, the engine of Safari.

[Details, tests and known limits](web/README.md#accessibility)

### Mobile app

**Purpose:** a native client for use on the go. It's a subject for further development and it is not a part of this repository.

The API is independent of client and map provider, so a mobile app can use it without changes to the
backend's design.

## Open data

| Dataset | Places |
|---|---|
| [Öffentliche Toiletten](https://daten.berlin.de/datensaetze/offentliche-toiletten-wfs-ad2c0c24) | about 540 |
| [Trinkwasserbrunnen](https://daten.berlin.de/datensaetze/trinkwasserbrunnen-wfs-47dba2c3) | about 240 |
| [Kühle Räume (Hitzeschutz)](https://daten.berlin.de/datensaetze/kuhle-raume-hitzeschutz-wfs-89e7079b) | about 140 |

All real places come from these datasets, including Wi-Fi (some cool rooms) and baby changing (about
a quarter of the toilets). Updates are started by hand; there is no fixed schedule.
[How to update](backend/README.md#update-the-open-data)

## Quick start

You need Docker, [uv](https://docs.astral.sh/uv/), Node.js 24 or newer and `make`.

```bash
make setup    # installs everything and prepares the database
make data     # loads saved copies of the three city datasets
make dev      # app on http://localhost:5173, API on http://localhost:8000/docs
```

More commands, ports and debugging: [Development guide](docs/DEVELOPMENT.md).

## Project documents

- [Development guide](docs/DEVELOPMENT.md)
- [Deployment guide](docs/DEPLOYMENT.md)
- [Screens and features](docs/FUNCTIONAL.md)
- [Architecture and hosting](docs/ARCHITECTURE.md)
- [API](docs/API.md) and [database schema](docs/db_schema.dbml)
- [Goal, plan and status](docs/PROGRESS.md)
- [Feedback on the open data](docs/OPEN_DATA_FEEDBACK.md), in German for the data provider

## Licence

© 2026 Bogdan Vasilenko. Licensed under the EUPL, version 1.2.

- **Code**, including configuration, tests and interface texts: [EUPL-1.2](LICENSE)
- **Documentation and images:** [CC BY 4.0](LICENSE-content). The logo and the icons were made with
  Claude Code, an AI tool.
- **Data, map services, libraries and fonts:** [THIRD_PARTY.md](THIRD_PARTY.md)
