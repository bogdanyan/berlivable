"""Parsing German opening-hours text into `SuggestedHours`, or refusing to.

Berlin's feeds write `oeffnungszeiten` as free text. What is read:

| Shape | Example |
|---|---|
| always open | `"24h"` |
| days and a window | `"Mo-Sa 07:00-22:00"`, `"Mo, Di: 10-13 Uhr"`, `"Montag bis Freitag 7-15"` |
| every day | `"6-20 Uhr"`, `"Täglich 07:00-19:00"`, `"tgl. 6-22 Uhr"` |
| the weekend | `"WE 10:00 - 17:00 Uhr"` |
| several groups on one line | `"Di-Fr 10:00-19:00, Sa 11:00-15:00"`, `"Mo-Do 9-17 Fr 9-15"` |
| several windows a day | `"Mo,Di,Do 10:00-13:00, 14:00-17:00"` |
| a closed day | `"Mo: 10-18 Uhr, Di: Geschlossen, Mi-So: 10-18 Uhr"` |

Groups are separated by a line break, `;`, `,`, or by the next day name alone.

⚠️ **A window with no days of its own continues the group before it**, and only the *first* one of a
value means every day. `"Mo, Di, Do: 10-13 Uhr; 14-17 Uhr"` is a lunch break on three days, not
three days plus an afternoon everybody gets.

⚠️ **A value parses all-or-nothing.** One part we cannot read and the entire string is carried
verbatim into `description` instead, with no rules at all: an "open now" badge that is confidently
wrong is worse than one that is absent.

Therefore unparsed:

- anything qualified in prose: `"(je nach Raumbelegung)"`, `"(und nach Vereinbarung)"`
- holidays: `"Sa, So, Feiertage: 10-20 Uhr"` is refused **whole**; the schema has no holidays
- hours that differ by season: a place has one season and one week
- typing errors that leave a doubt: `"Mo Mi,Do 10-15"` may lack a comma or a dash
- a day named by two groups, where one may be an exception: `"Mo-Fr 8-18, Do 8-14"`,
  `"Do 8-14, Mo-Fr 8-18"` or `"Mo-Fr 14-18, Mi 9-12"`. Adding the two up would publish hours that do
  not exist. `_refuse_exceptions` holds the clear cases that are read

⚠️ An **operating period** is not hours and is not read here: `app.ingest.season` takes it off a
value before it reaches this parser.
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

#: What an adapter writes in front of hours it keeps as text in `description`.
HOURS_LABEL = "Öffnungszeiten:"

#: Each day by its abbreviation or its full name; the first two letters identify it either way.
#: `Sonnabend` is left out: it is a Saturday that starts like a Sunday.
_DAY = (
    r"(?:Mo(?:ntag)?|Di(?:enstag)?|Mi(?:ttwoch)?|Do(?:nnerstag)?|Fr(?:eitag)?|Sa(?:mstag)?"
    r"|So(?:nntag)?)(?![^\W\d_])"
)
_TO = r"\s*(?:[-–]|bis\b)\s*"
#: `7`, `07`, `7:30`, `7.30` — the feed uses all four, sometimes within one value.
_TIME = r"\d{1,2}(?:[:.]\d{2})?"
#: An `Uhr` may follow either end, or neither. En dash appears alongside the hyphen.
_RANGE = rf"(?P<open>{_TIME})\s*(?:Uhr)?{_TO}(?P<close>{_TIME})\s*(?:Uhr\b)?"

#: `Mo`, `Mo-Fr`, `Mo, Di, Do`, and `Mo, Mi-Fr` — one day, a range, a list, or a list of ranges.
#: ⚠️ Every member has to be a **day this vocabulary names**: the head is what refuses
#: `"Sa, So, Feiertage: …"` whole, which is the all-or-nothing rule doing its job rather than a gap.
_SPAN = rf"{_DAY}(?:{_TO}{_DAY})?"
_DAILY = r"(?:Täglich\b|tgl\.)"
_WEEKEND = r"WE\b"
_HEAD = rf"(?:{_DAILY}|{_WEEKEND}|{_SPAN}(?:\s*,\s*{_SPAN})*)"

#: One group: its days, a window or "closed", and what ends it — a comma, the end of the line, or
#: the next group's days.
_GROUP = re.compile(
    rf"\s*(?:(?P<days>{_HEAD})\s*:?\s*)?(?:(?P<closed>geschlossen\b)|{_RANGE})\s*"
    rf"(?:,\s*|$|(?={_HEAD}))",
    re.I,
)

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
    groups: list[list[SuggestedHours]] = []
    closed: set[int] = set()
    # The days a headless window takes. Every day to begin with — a value that never names one
    # applies to all seven — and then whatever the last group that *did* name its days used.
    days = _ALL_DAYS
    try:
        for line in lines:
            for match in _groups(line):
                if match.group("days"):
                    days = _expand_days(match.group("days"))
                if match.group("closed"):
                    if not match.group("days"):
                        raise ValueError(f"closed, but not when: {line!r}")
                    closed.update(days)
                    continue
                group = _window_rules(match, days)
                _refuse_exceptions(groups, group)
                groups.append(group)
        rules = [rule for group in groups for rule in group]
        if any(rule.day_of_week in closed for rule in rules):
            raise ValueError("a day is both open and closed")
    except ValueError:
        return HoursParse(unparsed=text)

    # Two groups can name the same day and window ("Mo-Fr 8-18" then "Mo 8-18"); the schema refuses
    # exact duplicates, and they say the same thing, so collapse rather than refuse the value.
    # Keyed by hand because a pydantic model is not hashable.
    seen: dict[tuple[int, bool, datetime.time, datetime.time], SuggestedHours] = {}
    for rule in rules:
        seen.setdefault((rule.day_of_week, rule.is_24h, rule.open_time, rule.close_time), rule)
    # ⚠️ Sorted, not in the order the groups happened to arrive. The rule set is what identity and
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


def _groups(line: str) -> list[re.Match[str]]:
    """The groups of one line, which must cover all of it. `ValueError` for any other shape."""
    groups: list[re.Match[str]] = []
    position = 0
    while position < len(line):
        match = _GROUP.match(line, position)
        if not match:
            raise ValueError(f"unrecognized opening-hours line: {line!r}")
        groups.append(match)
        position = match.end()
    return groups


def _window_rules(match: re.Match[str], days: tuple[int, ...]) -> list[SuggestedHours]:
    opens = _parse_time(match.group("open"))
    closes = _parse_time(match.group("close"))
    # `0-24 Uhr` and `00:00-00:00` both mean all day. The schema refuses a zero-length window, so
    # this has to become the `is_24h` rule it describes rather than a window nobody can be open for.
    always_open = opens == closes
    return [_rule(day, opens=opens, closes=closes, always_open=always_open) for day in days]


def _refuse_exceptions(earlier: list[list[SuggestedHours]], group: list[SuggestedHours]) -> None:
    """`ValueError` where `group` may replace an earlier group's window instead of adding to it.

    Rules add up, so an exception cannot be expressed. On a day both groups name, `group` may:

    - repeat the same window
    - add a separate window, if both groups name the same days (a lunch break)
    - contain the earlier window, if it names fewer days: the specific day extends the general rule
    """
    days = {rule.day_of_week for rule in group}
    for other_group in earlier:
        other_days = {rule.day_of_week for rule in other_group}
        if not days & other_days:
            continue
        # Every rule of a group has the same window.
        opens, closes = _minutes(group[0])
        other_opens, other_closes = _minutes(other_group[0])
        same = (opens, closes) == (other_opens, other_closes)
        separate = closes <= other_opens or other_closes <= opens
        contains = opens <= other_opens and other_closes <= closes
        if not (same or (separate and days == other_days) or (contains and days < other_days)):
            raise ValueError("a group may be an exception to an earlier one")


def _minutes(rule: SuggestedHours) -> tuple[int, int]:
    """A window in minutes from its day's midnight; one that ends the next day runs past 1440."""
    opens = rule.open_time.hour * 60 + rule.open_time.minute
    closes = rule.close_time.hour * 60 + rule.close_time.minute
    return opens, closes if closes > opens else closes + 24 * 60


def _expand_days(head: str) -> tuple[int, ...]:
    """A group's day head to the days it names.

    Duplicates are left in — `parse_opening_hours` collapses identical rules anyway, and a feed
    writing `"Mo, Mo-Fr"` is odd rather than wrong.
    """
    if re.fullmatch(_DAILY, head, re.I):
        return _ALL_DAYS
    if re.fullmatch(_WEEKEND, head, re.I):
        return _expand_span("Sa", "So")
    days: list[int] = []
    for part in head.split(","):
        span = re.split(_TO, part.strip(), maxsplit=1, flags=re.I)
        days.extend(_expand_span(span[0], span[1] if len(span) > 1 else None))
    return tuple(days)


def _expand_span(start: str, end: str | None) -> tuple[int, ...]:
    """`Mo`, or `Mo-Sa` inclusive. Ranges run in German week order, so `Sa-So` is a weekend."""
    first = _WEEK_ORDER.index(start[:2].capitalize())
    if end is None:
        return (_DAY_OF_WEEK[_WEEK_ORDER[first]],)
    last = _WEEK_ORDER.index(end[:2].capitalize())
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
