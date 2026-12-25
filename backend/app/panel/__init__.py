"""Admin & moderator web console.

A server-rendered back-office living inside this service — Jinja2 + HTMX over a cookie session,
mounted at `/panel`, **outside** `api_v1_prefix` and inside `RequestContextMiddleware` so every
panel request still carries a correlation id and an access line.

Two rules the package rests on:

1. **The panel is a client, not a second write path.** Every mutation goes through the same service
   layer the API reaches (`apply_suggestion`, the resolve path, `POST /tags`, the role
   change), because the invariants live there. Nothing here writes a domain table directly.
2. **The versioned JSON API stays bearer-only.** The cookie is resolved by `app.panel.session`
   alone, and the token it carries is marked `scope="panel"` — which `decode_access_token` rejects
   for every other caller. A cookie honored on the API would make every route CSRF-reachable.

This module deliberately imports nothing: it holds the constants the submodules share, so
importing one of them never drags the router in.
"""

PANEL_PREFIX = "/panel"
LOGIN_PATH = f"{PANEL_PREFIX}/login"
DASHBOARD_PATH = f"{PANEL_PREFIX}/"
STATIC_PATH = f"{PANEL_PREFIX}/static"
SUGGESTIONS_PATH = f"{PANEL_PREFIX}/suggestions"
POINTS_PATH = f"{PANEL_PREFIX}/points"
USERS_PATH = f"{PANEL_PREFIX}/users"
TAGS_PATH = f"{PANEL_PREFIX}/tags"
IMPORTS_PATH = f"{PANEL_PREFIX}/imports"

# Month labels for the season controls, indexed 1–12 by `MONTH_NAMES[month - 1]`. Shared so
# the authoring form and the review diff cannot name a month two different ways.
MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
