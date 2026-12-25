# Berlivable

[![Backend](https://github.com/bogdanyan/berlivable/actions/workflows/backend.yml/badge.svg?branch=main)](https://github.com/bogdanyan/berlivable/actions/workflows/backend.yml)
[![Web](https://github.com/bogdanyan/berlivable/actions/workflows/web.yml/badge.svg?branch=main)](https://github.com/bogdanyan/berlivable/actions/workflows/web.yml)

A map of everyday help in Berlin: public toilets, drinking water, cool rooms for hot days, Wi-Fi and
baby-changing tables. It is built on the city's open data.

**Status:** in development. The backend and the web app work locally. The public site is not online yet.

## Built to grow

- **New data sources plug in.** Each dataset is one small plugin. Matching, updating, review and the
  admin console work for every source without change, so more Berlin data, or another publisher's, can
  join the same map.
- **People can improve open data.** The backend lets users add places and suggest corrections, which
  moderators review. Later updates from the city keep these corrections.
- **Every place names its source,** whether a dataset or the community.

[How it works](backend/README.md#data-sources-as-plugins)

## Parts

| Part | What it is | Documentation |
|---|---|---|
| Backend | REST API, database, open data import, admin console | [backend/README.md](backend/README.md) |
| Web app | The public client, for phone and desktop | [web/README.md](web/README.md) |
| Mobile app | A possible further client of the same API; not in this repository | |

## What works where

The backend supports every feature. The web app shows those it does not support yet.

| Feature | Backend | Web app | Public hosting |
|---|---|---|---|
| Find places: list, filters, map, details | yes | yes | planned |
| Sign in, suggest and rate places, upload photos | yes | shown as "future versions" | no |
| Review suggestions, manage places, users and imports | yes, admin console | no | no, runs locally |

## Open data

| Dataset | Places |
|---|---|
| [Öffentliche Toiletten](https://daten.berlin.de/datensaetze/offentliche-toiletten-wfs-ad2c0c24) | about 540 |
| [Trinkwasserbrunnen](https://daten.berlin.de/datensaetze/trinkwasserbrunnen-wfs-47dba2c3) | about 240 |
| [Kühle Räume (Hitzeschutz)](https://daten.berlin.de/datensaetze/kuhle-raume-hitzeschutz-wfs-89e7079b) | about 140 |

All real places come from these datasets, including Wi-Fi (some cool rooms) and baby changing (about
a quarter of the toilets).

**Keeping it up to date:** the backend downloads the current data from the city's services, compares
it with the map, and works out what is new, changed or gone. Someone starts each update and approves
the result; there is no fixed schedule. Only what changed at the source is updated, so corrections
made here are kept. Places that disappeared are removed only after a person confirms it.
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
