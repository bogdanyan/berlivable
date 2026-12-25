"""Reading an operating period out of a feed's German text, or refusing to.

A point has two month columns, and the feeds say so in prose: the drinking fountains publish
`"Betriebszeit: Mai bis Oktober"` in an information field of their own, the cool rooms lead their
opening hours with `"01.06. - 31.08.:"`. Two shapes, one concept, so it lives here rather than in
whichever adapter needed it first — an adapter must never import another adapter, and a second
month table is a second thing to get wrong.

⚠️ **All-or-nothing, exactly like `app.ingest.hours`.** Half-reading an operating period is how a
fountain ends up advertised in February. A shape that does not parse is handed back whole, for the
adapter to carry into `description` where a person can read what the parser would not.

⚠️ **Both shapes are anchored**, and that is the load-bearing part: a sentence that merely mentions
a month is not an operating period. `"Von April bis September an ausgewählten Samstagen und
Sonntagen geöffnet"` describes eight specific dates, and an unanchored month scan would turn it
into "open every day, April to September".
"""

import re
from dataclasses import dataclass

#: German month names, full and in the abbreviations a maintainer might switch to. Written out
#: rather than taken from a locale: `locale.nl_langinfo` depends on what the container has
#: installed, and a feed's German must parse the same on every machine.
MONTHS = {
    "januar": 1,
    "jan": 1,
    "februar": 2,
    "feb": 2,
    "märz": 3,
    "maerz": 3,
    "mrz": 3,
    "april": 4,
    "apr": 4,
    "mai": 5,
    "juni": 6,
    "jun": 6,
    "juli": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "oktober": 10,
    "okt": 10,
    "november": 11,
    "nov": 11,
    "dezember": 12,
    "dez": 12,
}

#: `"Betriebszeit: Mai bis Oktober, Link: https://…"` — the one shape the fountains feed writes,
#: anchored on the label so a sentence that merely mentions a month cannot be read as a period.
_NAMED = re.compile(r"Betriebszeit:\s*(?P<from>[^\W\d_]+)\s+bis\s+(?P<to>[^\W\d_]+)", re.IGNORECASE)

#: `"01.06. - 31.08.:"` — a whole line and nothing else, which is the anchor here. The day numbers
#: are read only to be discarded: a season is deliberately month-granular, because "May to October"
#: is what the sources actually know and a date would be false precision.
_DATED_LINE = re.compile(
    r"^\s*(?P<from_day>\d{1,2})\.(?P<from_month>\d{1,2})\.\s*[-–]\s*"
    r"(?P<to_day>\d{1,2})\.(?P<to_month>\d{1,2})\.\s*:?\s*$"
)


@dataclass(frozen=True)
class SeasonParse:
    """The outcome. At most one side is populated — see `HoursParse`, which is shaped the same."""

    months: list[int] | None = None
    #: The original string, verbatim, when no operating period could be read from it. Destined for
    #: `description`, because a person can read what a parser could not.
    unparsed: str | None = None


def parse_named_season(raw: str | None) -> SeasonParse:
    """`"Betriebszeit: Mai bis Oktober, …"` → `[5, 10]`, or the text handed back unread.

    All-or-nothing, like the hours parser: half-reading an operating period is how a fountain ends
    up advertised in February. The trailing link is not "unread" — it is deliberately dropped, the
    same way the toilets adapter drops the fields no column wants.
    """
    text = (raw or "").strip()
    if not text:
        return SeasonParse()
    match = _NAMED.search(text)
    if not match:
        return SeasonParse(unparsed=text)
    start = MONTHS.get(match.group("from").casefold())
    end = MONTHS.get(match.group("to").casefold())
    if start is None or end is None:
        return SeasonParse(unparsed=text)
    return SeasonParse(months=[start, end])


def split_dated_season(raw: str | None) -> tuple[list[int] | None, str]:
    """Take a leading `"01.06. - 31.08.:"` line off a value, returning its months and the rest.

    A *split* rather than a parse, because in the cool-rooms feed the period and the weekly schedule
    share one field: the season qualifies the hours printed under it, so it has to come off before
    `app.ingest.hours` can read what is left. Nothing else is a season — the line must stand alone,
    so `"Mo - Fr: 13:00 - 18:00 Uhr (bis 28.08. geöffnet)"` and `"ab 01.05: Di: 14:00 - 16:00 Uhr"`
    are hours text with a date in them, not a period, and are handed on untouched.

    Returns `(None, text)` unchanged when there is no such line, so a caller can always parse the
    second element and only has to ask about the first.
    """
    text = raw or ""
    kept: list[str] = []
    months: list[int] | None = None
    for line in text.splitlines():
        match = _DATED_LINE.match(line) if months is None and not kept else None
        if match is None:
            kept.append(line)
            continue
        start, end = int(match.group("from_month")), int(match.group("to_month"))
        if not (1 <= start <= 12 and 1 <= end <= 12):
            kept.append(line)  # a month nobody has is a typo, and the line is then just text
            continue
        months = [start, end]
    return months, "\n".join(kept)
