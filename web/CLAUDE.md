@README.md

# Rules for changing the web app

What the screens do is in `docs/FUNCTIONAL.md`. This file holds only what the code must respect.

**State**
- Tags, flags, sort and `at` live only in the URL, through `useFilters()`. Home, Filters and Map
  share them. Defaults are left out of the URL.
- A link between these screens must carry the filters: `` `/map?${serializeFilters(filters)}` ``. A
  plain link drops them.
- The Filters screen edits a draft. *Apply* writes it once; leaving discards it.
- "Open now" is on by default. It also hides places with unknown hours, so an empty result must name
  the active filters before it claims there is nothing here.
- Server data lives in TanStack Query. Never copy it into other state.

**Data**
- Call the API only through `src/api/client.ts`, from the browser's own origin (`/api/v1`).
- Say when a request fails, even if older results stay on screen. An empty list or map must never
  stand in for an error.
- Show `is_open_now: null` as "hours unknown", never as closed.
- The place page works out open or closed itself, as described in `docs/API.md`, at the selected `at`.
- Show `source: null` as "Community".
- Image URLs expire. Do not store them.

**Location**
- Location is optional, and every screen works without it: no distances, and sorting by distance
  falls back to rating.
- Ask for it only after a user action, never on page load.

**Tags**
- Icons, colours and labels come from `src/state/tags.ts`. Unknown tags get the fallback.
- Show the state of a tag control in its frame, not by fading the icon. Category colours have low
  contrast on light backgrounds, so never use them for text.

**Unsupported features**
- `src/ui/ComingSoon.tsx` is the only way such a control responds. It sends no request:
  `<ComingSoon>{(trigger) => <button {...trigger}>…</button>}</ComingSoon>`.

**Languages**
- No visible text in components. Add each key to both `de` and `en`; a test compares them.
- Format dates, times and distances with `Intl` in the active language.

**Accessibility (WCAG 2.2 AA)**
- Everything works by keyboard, with visible focus. Controls are at least 44 px high.
- No meaning by colour alone. The list is the text alternative to the map.
- In the light theme, teal is a fill only: it is too pale for text or for an icon that stands alone.
- Use tokens for colour, spacing and type. Heights are minimums, so enlarged text still fits.
- Respect `prefers-reduced-motion`.

**Tests**
- Unit tests use the fixtures and never need a backend. Playwright mocks `/api` with them too.
- Query by role and visible name, not by class.

## Task notes

Each task edits only its own section. Facts and rules, no history.

### T4 App shell and design system

Not started.

- Layout changes at 1024 px: bottom navigation below, side navigation from there up.
- `data-theme="light|dark"` on `<html>` overrides the system theme. The switch and its stored choice
  are still to be built.
- Text colours below WCAG AA (4.5:1) to fix. Light: muted text (4.2 to 4.8, depending on the
  surface), and all status colours. Dark: brand red, and blue and red on the raised surface.
- Fonts are TTF (about 1 MB). Convert them to WOFF2.

### T5 Home, filters, date picker

Not started. Changing `at` refetches the list and the map.

### T6 Map

Not started. Rules to build to:

- **Zoom 10 and below: server counts** (`/utilities/search/clusters`). **Above 10: real places**
  (`/utilities/search`, limit 2000) in a clustered GeoJSON source. Only one source holds data at a
  time.
- The camera triggers the search; a search never moves the camera.
- Request a padded box and skip a pan inside it, but only if the last answer was complete, the mode
  is the same and, for counts, the zoom is the same.
- Ignore answers that arrive after a newer request.
- If the limit was hit, say that counts are approximate.
- Clustering: radius 26, max zoom 14, at least 2 points. A tap on a bubble zooms in by at least one
  level. Opening a place from its card uses zoom 16.
- Counts and clusters share the same size and colour rules. All pins have one colour; selection
  changes size and brightness.
- Use a cell's extent to choose the zoom and its centroid to choose the target.
- A style change removes sources and layers, so add them again after a theme switch.
- Attribution stays visible, with the wording and links from `THIRD_PARTY.md`. The credit built into
  the basemap.de styles lacks the licence, so set our own. If the base map fails to load, switch to the fallback style.

### T7 Place, suggest, settings, onboarding

Not started.
