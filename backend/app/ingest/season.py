"""Reading an operating period out of a feed's German text, or refusing to.

A place has one season, held as two months. The feeds state it in two ways:

- the fountains, in a field of their own: `"Betriebszeit: Mai bis Oktober"`
- the cool rooms and toilets, as the first line of the opening hours: `"Geöffnet: 01.06.-31.08."`,
  `"01.06. - 31.08.:"` or `"April-Oktober"`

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

from app.ingest.hours import parse_opening_hours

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

_MONTH_NAME = "|".join(sorted(MONTHS, key=len, reverse=True))
_MONTH_RANGE = (
    rf"(?P<from_name>{_MONTH_NAME})\.?\s*(?:[-–]|bis\b)\s*(?P<to_name>{_MONTH_NAME})\b\.?"
)
_DATE_RANGE = (
    r"\d{1,2}\.(?P<from_month>\d{1,2})\.\s*(?:[-–]|bis\b)\s*\d{1,2}\.(?P<to_month>\d{1,2})\."
)
#: The period at the start of a value: alone on its line, or a date range directly before a day
#: name. The day numbers are discarded: a season is deliberately month-granular.
#: ⚠️ A month range never shares its line. `"April-Sept. 07:00-22:00"` is one of several schedules.
_LEADING_PERIOD = re.compile(
    rf"\s*(?:geöffnet\s*:?\s*)?(?:"
    rf"{_DATE_RANGE}[^\S\n]*:?[^\S\n]*(?:\n|$|(?=(?:Mo|Di|Mi|Do|Fr|Sa|So)(?![^\W\d_])))"
    rf"|{_MONTH_RANGE}[^\S\n]*:?[^\S\n]*(?:\n|$))",
    re.IGNORECASE,
)
#: Signs that the text after the period speaks about another part of the year, so that the period
#: alone is not the season.
_OTHER_PERIOD = re.compile(
    rf"\d{{1,2}}\.\d{{1,2}}\.|\b(?:{_MONTH_NAME})\b|\bsonst\b|übrige|ganzjährig|außerhalb"
    r"|sommer|winter|frühling|frühjahr|herbst",
    re.IGNORECASE,
)
#: Signs that the period may be when the place is closed. It is a season only beside readable hours.
_CLOSING = re.compile(r"geschlossen|schließ|pause|ferien", re.IGNORECASE)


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


def split_season(raw: str | None) -> tuple[list[int] | None, str]:
    """Take a leading operating period off an opening-hours value: its months, and the rest.

    The period qualifies the hours printed under it, so it has to come off before `app.ingest.hours`
    can read what is left. The season stands even where those hours cannot be read.

    Returns `(None, text)` unchanged when there is no such period, when it names a month nobody has,
    when the rest speaks about another part of the year, or when the period may be a closing time:
    `"November-März\\ngeschlossen"`. `"ab 01.05: Di: 14:00 - 16:00 Uhr"` and
    `"Mo - Fr: 13:00 - 18:00 Uhr (bis 28.08. geöffnet)"` are hours text with a date in them.
    """
    text = raw or ""
    match = _LEADING_PERIOD.match(text)
    if match is None:
        return None, text
    rest = text[match.end() :]
    if match.group("from_name"):
        start = MONTHS[match.group("from_name").casefold()]
        end = MONTHS[match.group("to_name").casefold()]
    else:
        start, end = int(match.group("from_month")), int(match.group("to_month"))
    if not (1 <= start <= 12 and 1 <= end <= 12) or _OTHER_PERIOD.search(rest):
        return None, text
    if _CLOSING.search(rest) and not parse_opening_hours(rest).rules:
        return None, text
    return [start, end], rest
