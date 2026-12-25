# Web app

The public client: a static single-page app in React and strict TypeScript, built with Vite. The map
uses MapLibre GL.

- Run it together with the backend: [docs/DEVELOPMENT.md](../docs/DEVELOPMENT.md)
- What each screen does: [docs/FUNCTIONAL.md](../docs/FUNCTIONAL.md)
- The API it uses: [docs/API.md](../docs/API.md)
- Rules for changing the code: [CLAUDE.md](CLAUDE.md)

## Run

You need Node.js 24 or newer and a [running backend](../backend/README.md). Tests need no backend.

```bash
npm ci
npm run dev          # :5173, forwards /api to :8000; change with PORT and API_PORT
npm run lint         # ESLint and Prettier; `npm run format` fixes
npm test             # Vitest
npm run build        # type check and production build
npm run e2e          # Playwright; first time: npx playwright install chromium webkit
```

## Update the API types

After a change to the backend's API, export its schema and generate the types:

```bash
cd ../backend && uv run python -c "
import json, pathlib
from app.main import app
schema = json.dumps(app.openapi(), indent=4, ensure_ascii=False)
pathlib.Path('../web/src/api/openapi.json').write_text(schema + '\n')"
cd ../web && npm run api:types
```

## Layout

| Path                           | Holds                                                                     |
| ------------------------------ | ------------------------------------------------------------------------- |
| `src/app/`                     | Providers, routes, app shell                                              |
| `src/api/`                     | `client.ts`; generated `openapi.json` and `types.ts` (never edit by hand) |
| `src/state/`                   | `filters.ts` (state in the URL), `tags.ts` (tag registry)                 |
| `src/theme/`                   | `tokens.css`, `global.css`, `theme.ts`, fonts                             |
| `src/ui/`                      | Shared components and icons, shown at `/gallery`                          |
| `src/features/<area>/`         | One folder per screen                                                     |
| `src/i18n/{de,en}/<area>.json` | Translations, one file per area                                           |
| `src/test/`                    | Test setup, and `fixtures/` with real API responses                       |
| `e2e/`                         | Playwright tests                                                          |
