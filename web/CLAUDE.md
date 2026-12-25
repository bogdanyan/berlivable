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

`/gallery` shows every component in all its states. Add new shared components there.

**Pages**
- The shell brings the navigation, `<main>` and the brand header, and moves the focus to the `<h1>`
  after navigation. Pages render no `<main>`.
- `Page` is for the four main destinations; `width="full"` and `titleStyle="hidden"` suit the map.
  `DetailScaffold` is for pages opened from them: back link, title and `actions` that stay in view.
  Its route needs `handle: { detail: true }`, which hides the bottom bar below 1024 px.
- *Back* and the navigation read the filters from the address, so links to `/filters` and
  `/places/:id` must carry them too.
- A main destination keeps its scroll position while its filters change.

**Which component** (all in `src/ui/`)
- Action: `PrimaryButton`, `SecondaryButton`, `TextButton`, `IconButton`. `to` or `href` makes a real
  link. `ButtonRow` puts buttons side by side.
- Place: `PlaceListTile`; `InfoChips` for facts, `TagDetailRow` for its tags, `RatingButtons`.
- Tag filter: `CategoryTile` in a `CategoryGrid` on Home, `TagToggle` above the map. `TagIconTile`
  only shows a tag.
- Flags: `ToggleSettingRow` on Filters, `FilterPill` above the map. Sort and the link to Filters:
  `RowSelect` and `RowButton` in `RowControls`.
- Settings: `ThemeSwitch`, `LanguageSwitch`, `ActionSettingRow`. Date and time: `TextField` with a
  native type.
- Feedback: `LoadingState`, `ErrorState`, `EmptyState`. `Notice` for a chosen date, or for an error
  above older results. `useToast()` for a short confirmation, never as the only place for an action.
- `StatusBadge` is for the review of a suggestion, not for facts about a place.

**Styles**
- `--color-text-accent` for text, icons and frames; `--color-accent` only as a fill, with
  `--color-on-accent` on it. `--color-border-control` where the border alone shows the control.
- `tokens.css` holds each theme twice. `tokens.test.ts` compares the copies and checks the contrast.
- `useTheme()` returns the theme on screen, for code that cannot use tokens, such as the map.
- The script in `index.html` applies the stored theme. A content security policy must allow it.
- `Icon` holds the interface icons, drawn for this project. Add new ones on the same 24 px grid.

### T5 Home, filters, date picker

**Shared parts** (no required props; they read the URL)
- `PlaceList`, `WhenControl` and `WhenNotice` also stand on the map page. `PlaceList` brings its own
  heading, states and date picker. `WhenControl` fills its container.
- To offer the picker elsewhere, render `WhenDialog` and stop rendering it in `onClose`.

**Date and time**
- `at` is a Berlin clock reading. Convert "now" with `berlinTime()` and format `at` with `formatAt()`;
  never pass it to `new Date()` without a timezone.
- With `at` set, texts must not say "now": use `flagKey()` for the flag, `open.then` for a place.
- Changing `at` refetches the list and the map.
- Season check: the search does not return seasons. `PlaceList` counts the same filters at the same
  weekday and time in July. More places there means that many are closed only for their season.

**List**
- Infinite queries use the key `['search', request, 'pages']`, because their data has another shape
  than a single answer.
- Queries set `networkMode: 'always'`; otherwise an offline request looks like endless loading.
- A tag has no open data if a search for it alone, without flags, finds nothing.
- A control that disappears when used hands the focus on: to the list, the first new place, or
  `WhenControl`.

**Filters**
- *Apply* goes back first and then replaces that entry, so the previous page gets the new filters and
  the history no extra entry.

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
