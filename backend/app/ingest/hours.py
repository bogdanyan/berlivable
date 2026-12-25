"""Parsing German opening-hours text into `SuggestedHours`, or refusing to.

Berlin's feeds write `oeffnungszeiten` as free text. Over the 510 toilets and the 126 cool rooms it
falls into these shapes:

| Shape | Toilets | Cool rooms | Result |
|---|---|---|---|
| `"24h"` | 330 | — | seven `is_24h` rules |
| empty / null | 41 | — | no hours |
| `"Mo-Sa 07:00-22:00\\nSo 10:00-22:00"`, `"Mo-Sa: 10-19 Uhr"` | 46 | 62 | parsed |
| `"Mo - Do: 9-16 Uhr; \\nFr: 9-12 Uhr"` | — | 29 | parsed — `;` is a line break |
| `"Mo, Di, Do: 10-13 Uhr;  14-17 Uhr"` | — | 1 | parsed — the tail line inherits `Mo, Di, Do` |
| `"Mo, Di, Do: 12-19 Uhr"`, `"Mo-Di, Do-Fr: 9-19 Uhr"` | 7 | 6 | parsed — a comma day-list |
| `"Öffnungszeiten Friedhof"`, `"an Hitzetagen ab 30°C"` | 86 | 29 | **unparsed** |

A day range may be written strictly or loosely (`"Mo: 8-16 Uhr"`, `"08:00 Uhr - 20:00 Uhr"`), may
omit its days, and a comma day-list's members may themselves be ranges.

⚠️ **A line with no days of its own continues the line before it**, and only the *first* line of a
value means every day. `"Mo, Di, Do: 10-13 Uhr; 14-17 Uhr"` is a lunch break on three days, not
three days plus a headless afternoon everybody gets: read the other way it publishes Saturday and
Sunday hours the feed never stated, over an office that is shut.

⚠️ **A value parses all-or-nothing.** One line we cannot read and the entire string is carried
verbatim into `description` instead, with no rules at all. Half-parsing `"April-Sept. 07:00-22:00
\\nOkt. - März 08:00-20:00"` would publish summer hours as the year-round truth, and an "open now"
badge that is confidently wrong is worse than one that is absent — the whole point of the feature
is that a person walked somewhere on the strength of it.

Deliberately out of scope, and therefore unparsed: anything qualified in prose (`"(je nach
Raumbelegung)"`, `"bei Veranstaltungen"`), and any day this vocabulary has no name for —
`"Sa, So, Feiertage: 10:00 - 20:00 Uhr"` is refused **whole** rather than read as a weekend,
because a holiday is not a weekday and the schema cannot hold one.

⚠️ An **operating period** is not hours and is not read here: `app.ingest.season` takes a
`"01.06. - 31.08.:"` line off a value before it reaches this parser, and the two month columns
are where it lands.
"""

import datetime
import re
from dataclasses import dataclass

from pydantic import ValidationError

from app.schemas.suggestions import MAX_HOURS_RULES, SuggestedHours

#: German weekday abbreviations in week order, mapped to `day_of_week` (0 = Sunday, per the DBML).
_WEEK_ORDER = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
_DAY_OF_WEEK = {"Mo": 1, "Di": 2, "Mi": 3, "Do": 4, "Fr": 5, "Sa": 6, "So": 0}
_ALL_DAYS = tuple(_DAY_OF_WEEK[day] for day in _WEEK_ORDER)

_ALWAYS_OPEN = "24h"

_DAY = "|".join(_WEEK_ORDER)
#: `7`, `07`, `7:30`, `7.30` — the feed uses all four, sometimes within one value.
_TIME = r"\d{1,2}(?:[:.]\d{2})?"
#: An `Uhr` may follow either end, or neither. En dash appears alongside the hyphen.
_RANGE = rf"(?P<open>{_TIME})\s*(?:Uhr)?\s*[-–]\s*(?P<close>{_TIME})\s*(?:Uhr)?"

#: `Mo`, `Mo-Fr`, `Mo, Di, Do`, and `Mo, Mi-Fr` — one day, a range, a list, or a list of ranges.
#: ⚠️ Every member has to be a **day this vocabulary names**: the head is what refuses
#: `"Sa, So, Feiertage: …"` whole, which is the all-or-nothing rule doing its job rather than a gap.
_SPAN = rf"(?:{_DAY})(?:\s*[-–]\s*(?:{_DAY}))?"
_DAYS = rf"(?P<days>{_SPAN}(?:\s*,\s*{_SPAN})*)"

_WITH_DAYS = re.compile(rf"^{_DAYS}\s*:?\s*{_RANGE}$", re.I)
_EVERY_DAY = re.compile(rf"^{_RANGE}$", re.I)

#: ⚠️ `;` is a line break, not punctuation. Berlin's cool-rooms feed writes its week as
#: `"Mo - Do: 09:00 - 16:00 Uhr; \nFr: 09:00 - 12:00 Uhr"` — sometimes with the newline, sometimes
#: without — and reading a semicolon-joined week as one line refuses 15 perfectly good records.
#: ⚠️ Which is also why a headless line **inherits** rather than meaning every day: the same feed
#: writes a lunch break as `"Mo, Di, Do: 10-13 Uhr;  14-17 Uhr"`, and a `;` that splits a day's
#: two windows is indistinguishable from one that splits two days.
_LINE_BREAK = re.compile(r"[\n;]")

_MIDNIGHT = datetime.time(0, 0)


@dataclass(frozen=True)
class HoursParse:
    """The outcome. At most one side is populated: rules *or* the text we could not read."""

    rules: tuple[SuggestedHours, ...] = ()
    #: The original string, verbatim, when nothing could be made of it — destined for
    #: `description`, because a person can read what a parser could not.
    unparsed: str | None = None


def parse_opening_hours(raw: str | None) -> HoursParse:
    """Parse a feed's opening-hours text, or hand it back unread."""
    text = (raw or "").strip()
    if not text:
        return HoursParse()
    if text.casefold() == _ALWAYS_OPEN:
        return HoursParse(rules=tuple(_rule(day, always_open=True) for day in _ALL_DAYS))

    lines = [line.strip() for line in _LINE_BREAK.split(text) if line.strip()]
    rules: list[SuggestedHours] = []
    # The days a headless line takes. Every day to begin with — a value that never names one applies
    # to all seven — and then whatever the last line that *did* name its days used.
    days = _ALL_DAYS
    try:
        for line in lines:
            days, parsed = _parse_line(line, days)
            rules.extend(parsed)
    except ValueError:
        return HoursParse(unparsed=text)

    # Two lines can name the same day and window ("Mo-Fr 8-18" then "Mo 8-18"); the schema refuses
    # exact duplicates, and they say the same thing, so collapse rather than refuse the value.
    # Keyed by hand because a pydantic model is not hashable.
    seen: dict[tuple[int, bool, datetime.time, datetime.time], SuggestedHours] = {}
    for rule in rules:
        seen.setdefault((rule.day_of_week, rule.is_24h, rule.open_time, rule.close_time), rule)
    # ⚠️ Sorted, not in the order the lines happened to arrive. The rule set is what identity and
    # change detection are computed over (`keys.content_hash` and the ledger `snapshot`), and those
    # are order-**sensitive** by design — see that function. A source that writes the same week as
    # "So 10-22\nMo-Sa 7-22" one year and the other way round the next must not read as a change to
    # every one of its records, so canonical order is produced here rather than forgiven there.
    deduplicated = sorted(
        seen.values(), key=lambda rule: (rule.day_of_week, rule.open_time, rule.close_time)
    )
    if not deduplicated or len(deduplicated) > MAX_HOURS_RULES:
        return HoursParse(unparsed=text)
    return HoursParse(rules=tuple(deduplicated))


def _parse_line(
    line: str, inherited: tuple[int, ...]
) -> tuple[tuple[int, ...], list[SuggestedHours]]:
    """One line to the days it is about and its rules. `ValueError` for any other shape.

    `inherited` is what a line with no day head of its own is about — see `parse_opening_hours`.
    The days are handed back so the next line can inherit from this one in turn.
    """
    match = _WITH_DAYS.match(line)
    if match:
        days = _expand_days(match.group("days"))
    else:
        match = _EVERY_DAY.match(line)
        if not match:
            raise ValueError(f"unrecognized opening-hours line: {line!r}")
        days = inherited

    opens = _parse_time(match.group("open"))
    closes = _parse_time(match.group("close"))
    # `0-24 Uhr` and `00:00-00:00` both mean all day. The schema refuses a zero-length window, so
    # this has to become the `is_24h` rule it describes rather than a window nobody can be open for.
    always_open = opens == closes
    return days, [_rule(day, opens=opens, closes=closes, always_open=always_open) for day in days]


def _expand_days(head: str) -> tuple[int, ...]:
    """`Mo`, `Mo-Sa`, `Mo, Di, Do` or any mixture of the three, to the days they name.

    Duplicates are left in — `parse_opening_hours` collapses identical rules anyway, and a feed
    writing `"Mo, Mo-Fr"` is odd rather than wrong.
    """
    days: list[int] = []
    for part in head.split(","):
        span = [piece.strip() for piece in re.split(r"[-–]", part, maxsplit=1)]
        days.extend(_expand_span(span[0], span[1] if len(span) > 1 else None))
    return tuple(days)


def _expand_span(start: str, end: str | None) -> tuple[int, ...]:
    """`Mo`, or `Mo-Sa` inclusive. Ranges run in German week order, so `Sa-So` is a weekend."""
    canonical = {day.casefold(): day for day in _WEEK_ORDER}
    first = _WEEK_ORDER.index(canonical[start.casefold()])
    if end is None:
        return (_DAY_OF_WEEK[_WEEK_ORDER[first]],)
    last = _WEEK_ORDER.index(canonical[end.casefold()])
    span = range(first, last + 1) if first <= last else [*range(first, 7), *range(0, last + 1)]
    return tuple(_DAY_OF_WEEK[_WEEK_ORDER[index]] for index in span)


def _parse_time(value: str) -> datetime.time:
    """`7`, `07`, `7:30` and `7.30` all arrive here. `24:00` is midnight, not an error."""
    hour_text, _, minute_text = value.replace(".", ":").partition(":")
    hour = int(hour_text)
    minute = int(minute_text) if minute_text else 0
    if hour == 24 and minute == 0:
        return _MIDNIGHT
    if hour > 23 or minute > 59:
        raise ValueError(f"impossible time: {value!r}")
    return datetime.time(hour, minute)


def _rule(
    day: int,
    *,
    opens: datetime.time = _MIDNIGHT,
    closes: datetime.time = _MIDNIGHT,
    always_open: bool = False,
) -> SuggestedHours:
    """Build a rule through the wire schema, so its own validators apply here too."""
    try:
        return SuggestedHours(
            day_of_week=day, is_24h=always_open, open_time=opens, close_time=closes
        )
    except ValidationError as exc:  # pragma: no cover - the callers already exclude these
        raise ValueError(str(exc)) from exc
