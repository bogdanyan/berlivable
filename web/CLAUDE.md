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
- The first position shows while a better one is awaited (`locating`). Code that must act once waits for
  `on` or for the result of `requestLocation()`.
- Never show a rough position as exact: use `isApproximate()` for a hint, and the circle on the map.
- A failed attempt keeps the position already known. Only a refusal clears it.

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
- Settings: `ThemeSwitch`, `TextSizeSwitch`, `LanguageSwitch`, `ActionSettingRow`. Date and
  time: `TextField` with a native type.
- Feedback: `LoadingState`, `ErrorState`, `EmptyState`. `Notice` for a chosen date, or for an error
  above older results. `useToast()` for a short confirmation, never as the only place for an action.
- `StatusBadge` is for the review of a suggestion, not for facts about a place.

**Styles**
- `--color-text-accent` for text, icons and frames; `--color-accent` only as a fill, with
  `--color-on-accent` on it. `--color-border-control` where the border alone shows the control.
- `tokens.css` holds each theme twice. `tokens.test.ts` compares the copies and checks the contrast.
- `useTheme()` returns the theme on screen, for code that cannot use tokens, such as the map.
- Dark is the default, set as `data-theme` in `index.html`; `system` is stored like any other choice.
- The script in `index.html` applies the stored theme and text size. The content security policy in
  `vercel.json` allows it by its hash; `hosting.test.ts` fails when they differ.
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
- A flag in `UNSUPPORTED_FLAGS` (`state/filters.ts`) stays visible behind `ComingSoon` and is dropped from
  the address, so it never reaches the API.

### T6 Map

**Structure** (`src/features/map/`)
- `MapPage` holds the filters and, from 1024 px, the list. It loads `MapSurface` and MapLibre lazily;
  nothing outside that chunk may import `maplibre-gl`, except types.
- `mapController.ts` is the only file that touches MapLibre. `requests.ts` holds the search logic as
  plain functions.

**Search**
- **Zoom 10 and below: server counts** (`/utilities/search/clusters`). **Above 10: real places**
  (`/utilities/search`, limit 2000) in a clustered GeoJSON source. Only one source holds data at a
  time.
- The camera triggers the search; a search never moves the camera.
- Request a padded box and skip a pan inside it, but only if the last answer was complete, the mode
  is the same and, for counts, the zoom is the same.
- The query key ties an answer to its request, so late answers are ignored. After a failure the map
  keeps the older places and a notice says so.
- If the limit was hit, say that counts are approximate.

**Camera and selection**
- Opens on, in this order: the same view after *Back*, `place` in the address at zoom 16, the last
  view of this visit, the person's location, the whole city. A location far from Berlin is not used.
- `place=<id>` is the selected place. Selecting replaces the history entry. The place shows even if
  the filters hide it.
- A tap on a bubble zooms in by at least one level. For a cell, the extent chooses the zoom and the
  centroid the target.
- Enter on the map opens what is nearest to the middle.

**Drawing**
- Clustering: radius 26, max zoom 14, at least 2 points.
- Counts and clusters share the same size and colour rules. All pins have one colour; selection
  changes size and brightness.
- Markers are images drawn in `markers.ts` from the colour tokens, so they need no font server. Use
  symbol layers: the buildings of the base map cover circle layers. Only the accuracy circle around the
  person's position is a fill, because its size is in metres.
- A style change removes sources, layers and images. `addContent` adds them again.

**Base map**
- `baseMap.ts` tries the main style, then the fallback, then a plain background. The fallback is also
  used when the main style loads but its tiles do not.
- Attribution stays visible, with the wording and links from `THIRD_PARTY.md`. The credit built into
  the basemap.de styles lacks the licence, so `Attribution.tsx` sets our own.
- A new map host must be added to `connect-src` in `vercel.json`.

### T7 Place, suggest, settings, onboarding

**Place**
- `place/openState.ts` repeats the rule of `_open_now_expression` in `backend/app/routers/utilities.py`.
  Change both together.
- With `at` set, the open state names that moment; "now" would be wrong.
- Show a flag only when it is true. The import writes `false` also where the source says nothing, so
  "no pets" or "not accessible" would be a claim nobody made.
- Dataset text gets `lang="de"`: `titleLang` on `DetailScaffold`, `noteLang` on `TagDetailRow`. Only
  the import's own word `Kostenlos` is translated.
- An id the API cannot have sends no request.

**Data sources and legal text**
- `settings/sources.ts` repeats names, licences and credits from `THIRD_PARTY.md`. Change both together.
- The legal texts are the `legal` keys in `i18n/{de,en}/settings.json`. Update them when the hosting, the
  logs, the browser storage or the map services change.

**Onboarding**
- `OnboardingGate` looks only at the address the app was opened with, and stores `onboarded` = `yes`
  when the introduction is finished or skipped.
- It does not wait for the location: an unanswered permission prompt must not block the app.

### T8 Local run and integration

- A page that must keep something in view at the bottom sets `--toast-clearance`, so that messages do
  not cover it. The map does this for the credit.
- Names from one dataset start alike, so `PlaceListTile` shows two lines of a name.
- The browser tests use their own Vite cache folder. Without it they cannot start beside `npm run dev`.

### T14 Accessibility

- **Text size:** the root font size is the browser's own, times the larger of two scales: *Large* in the
  settings (1.25) and the text size of iOS. `theme/textSize.ts` measures the second one, only on iOS
  and only above its default of 17 px. Write sizes in `rem` through the type tokens.
- **Selected state:** a selected tag also has a check mark. It lies outside the layout, so selecting
  moves nothing. In `forced-colors` a selected control uses `Highlight` with `HighlightText`, because
  the browser drops tints and shadows there.
- **More contrast:** one block at the end of `tokens.css` mixes the colours of either theme.
- **Lists:** Safari does not announce a list without markers. Give a list of content `role="list"`.
- **Phone held sideways:** the brand header is hidden, and the map buttons stand in a row.
- The statement at `/accessibility` and the *Accessibility* section of the README say the same. Change
  both together, and claim only what is tested.

### T9 Production deployment

- The content security policy forbids inline styles and scripts, and images from other hosts. The
  development server does not send it; check with `make dev-readonly`.
- The build adds the font licences, and on Vercel the link preview's full addresses.
- The version is under the navigation on a desktop and on the Settings page on a phone. The build takes
  it from the release tag of its commit; locally it is `dev`.
- Page addresses contain no dot and do not begin with `panel`. `vercel.json` answers those with 404.
