# What the app does

This describes the finished app. What is built so far is in [PROGRESS.md](PROGRESS.md).

## Terms

- **Place:** one location offering one or more kinds of help. It has a name, coordinates, tags,
  flags, hours, an optional season, fees and photos (up to 3), a rating, and a source. The API path
  calls it a *utility*, the database and the console a *point*.
- **Tag:** a kind of help. A place may add a short note to each of its tags.
- **Cluster:** a region with a timezone and a bounding box. There is one, the Berlin agglomeration.
- **Open now:** open, closed, or hours unknown. Outside its season a place is closed, even if its
  hours are unknown.
- **Trusted place:** likes minus dislikes is at least 3. Calculated, never stored.
- **Source:** the imported dataset, or *Community* for a contributed place.
- **Last updated** changes when information changes. A like changes only *last confirmed*.

## Tags

| Tag | Label | Action on Home | Open data |
|---|---|---|---|
| `device_charging` | Charging | Charge devices | none yet |
| `toilet` | Toilet | Find toilets | yes |
| `drinking_water` | Drinking water | Refill bottle | yes |
| `wifi` | Wi‑Fi | Find Wi‑Fi | some cool rooms |
| `baby_changing` | Baby changing | Change diapers | some toilets |
| `cooling` | Cooling | Beat the heat | yes |
| `dog_bowl` | Dog bowl | Feed a dog | none yet |

A tag without places shows "No open data yet", not a failed search.

## Filters

Home, Filters and Map share one filter state, stored in the address, so a link reproduces a view.

| Filter | Default | Meaning |
|---|---|---|
| Tags | none | A place must have all selected tags |
| Open now | on | Open at the selected date and time; hides unknown hours |
| Wheelchair accessible | off | Step-free access |
| Pet-friendly | off | Pets are welcome |
| Submitted by owner | off | Published by whoever runs the place, including the city |
| Trusted places | off | See *Terms*. Not supported yet |
| Sort | distance | Distance, or rating. Without a location the list is sorted by rating |
| Date and time | now | Judges season and hours at that moment |

**Date and time:** offered on Home and Map. While a time other than now is set, a notice names it and
offers a reset. If a season hides places, the list says so and offers the picker.

## Screens

| Screen | Address | Content |
|---|---|---|
| Home | `/` | Tag tiles, sorting, link to Filters, date and time, list of places |
| Filters | `/filters` | The five flags, *Apply* and *Reset* |
| Map | `/map` | The same results on a map, with quick filters and a preview of the selected place |
| Place | `/places/:id` | See below |
| Suggest | `/suggest` | Shown, not supported yet |
| Settings | `/settings` | Language, theme (dark by default), text size, location, account (not supported yet), data sources, accessibility, imprint and privacy. On a phone also the version, which a desktop shows below the navigation |
| Accessibility | `/accessibility` | What the app offers, what is tested, known limits, how to report a barrier |

- **Navigation:** Home, Map, Suggest and Settings, at the bottom on phones and at the side from
  1024 px, where the list also sits beside the map.
- **List item:** name (up to two lines), tag icons, distance if known, open state, last updated.
- **Map:** opens on the user's location if known and near Berlin, otherwise on the whole city. Far out it shows
  counts, closer in single places.
- **Place, in this order:** name, description and address; distance, open state, last updated and
  flags; directions (opens a maps provider in a new tab) and *View on map*; tags with notes; season,
  hours and fees; suggest an edit or removal; rating; photos; source.
- **Onboarding:** shown once per browser and can be skipped: an introduction, then why location
  helps. A link to a specific screen goes straight there.
- **Text size:** normal or large, stored in the browser. On iOS the app also follows the text size of the
  system. The larger of the two counts.
- **Location is optional.** Without it there are no distances, and nothing else is lost. The map shows
  its accuracy as a circle. If it is only approximate, Home, Settings and the locate button on the map
  say so.

## Shown but not supported yet

A tap shows "Will be supported in future versions" / "Wird in künftigen Versionen unterstützt":

- signing in and registering
- adding a place, and the list of own suggestions
- suggesting an edit or a removal
- rating a place (the counts are shown)
- the filter *Trusted places*, because it needs ratings. An address that contains it is read without it

The backend already supports all of these; the public site does not offer them.

## Admin console

Staff use it in a browser at `/panel`. It runs locally, not on the public site.

- **Moderators** review suggestions, create, edit, remove and restore places, and add tags.
- **Admins** also manage users and imports.
- **Imports** are started and approved by hand ([how](../backend/README.md#update-the-open-data)).
