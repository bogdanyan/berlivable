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

## Accessibility

The target is WCAG 2.2 AA. The app states the same in German and English at `/accessibility`.

**What it offers**

- The list shows the same places as the map, as text.
- The _Wheelchair accessible_ filter is on the Filters page and above the map.
- Everything can be used with a keyboard.
- Larger text in the settings. On iOS the app also follows the text size of the system.
- Light and dark theme; dark is the default. More contrast, high-contrast colours and less motion are respected when the
  system asks for them.

**What is tested:** axe runs on the main pages in Chromium and WebKit, and fails the build on serious
problems. Browser tests cover keyboard use, large text and high-contrast colours. The app is not yet
tested with people who use assistive technology.

**Known limits**

- A screen reader does not read out the single places on the map. The list is the alternative.
- The city's data only confirms wheelchair access. A place without the mark is unknown, not
  inaccessible.
- Names and descriptions of places are in German only.
- The labels of the base map do not grow with the text size.

Report a barrier in the [issues](https://github.com/bogdanyan/berlivable/issues).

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
| `src/theme/`                   | `tokens.css`, `global.css`, `theme.ts`, `textSize.ts`, fonts              |
| `src/ui/`                      | Shared components and icons, shown at `/gallery`                          |
| `src/features/<area>/`         | One folder per screen                                                     |
| `src/i18n/{de,en}/<area>.json` | Translations, one file per area                                           |
| `src/test/`                    | Test setup, and `fixtures/` with real API responses                       |
| `e2e/`                         | Playwright tests                                                          |
