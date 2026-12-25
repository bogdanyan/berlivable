# Third-party material

The material below is not part of Berlivable's own [licences](README.md#licence); each item keeps its
own.

## Data

| Dataset | Publisher | Licence | In this repository |
|---|---|---|---|
| [Öffentliche Toiletten](https://daten.berlin.de/datensaetze/offentliche-toiletten-wfs-ad2c0c24) | Geoportal Berlin | [DL-DE Zero 2.0](https://www.govdata.de/dl-de/zero-2-0) | Test capture |
| [Trinkwasserbrunnen](https://daten.berlin.de/datensaetze/trinkwasserbrunnen-wfs-47dba2c3) | Geoportal Berlin | DL-DE Zero 2.0 | Test capture |
| [Kühle Räume (Hitzeschutz)](https://daten.berlin.de/datensaetze/kuhle-raume-hitzeschutz-wfs-89e7079b) | Geoportal Berlin | DL-DE Zero 2.0 | Test capture |

The captures are in `backend/tests/fixtures/`. Responses derived from them are in
`web/src/test/fixtures/`.

The datasets are provided by the Senatsverwaltung für Stadtentwicklung, Bauen und Wohnen Berlin.

## Map services

The map uses them. The browser loads them at run time; nothing is included here.

| Service | Licence | Credit to show on the map |
|---|---|---|
| [basemap.de Web Vektor](https://basemap.de/web-vektor/) | CC BY 4.0 | © GeoBasis-DE / [BKG](https://www.bkg.bund.de) (year) [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| [OpenFreeMap](https://openfreemap.org) (fallback) | Data: ODbL 1.0 | [OpenFreeMap](https://openfreemap.org) [© OpenMapTiles](https://www.openmaptiles.org/), data from [OpenStreetMap](https://www.openstreetmap.org/copyright) |

## Code and fonts included in this repository

| Component | Licence | Path |
|---|---|---|
| [htmx](https://htmx.org) 2.0.4 | 0BSD | `backend/app/panel/static/htmx.min.js` |
| Fredoka, Inter (fonts) | [SIL OFL 1.1](https://openfontlicense.org) | `web/src/theme/fonts/`, with the licence texts |

## Direct dependencies

Installed by the package managers and not included here. The exact versions, including indirect
dependencies, are in `backend/uv.lock` and `web/package-lock.json`.

**Backend**

| Licence | Packages |
|---|---|
| MIT | FastAPI, SQLAlchemy, GeoAlchemy2, Alembic, pydantic-settings, PyJWT, argon2-cffi, pyproj |
| BSD-3-Clause | Uvicorn, Jinja2 |
| Apache-2.0 | boto3, google-auth, requests, python-multipart |
| LGPL-3.0-only | psycopg |
| Unlicense | email-validator |

**Web**

| Licence | Packages |
|---|---|
| MIT | React, React Router, TanStack Query, i18next, react-i18next |
| BSD-3-Clause | MapLibre GL JS |

Development tools (pytest, Ruff, TypeScript, Vite, Vitest, Playwright, axe, ESLint, Prettier and
others) are used unmodified and are not part of the running application.
