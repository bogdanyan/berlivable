"""Reading opening hours and seasons, across two wordings of the same feeds.

`fixtures/berlin_hours_previous.json` holds the earlier `oeffnungszeiten` text of every imported
place whose text differs in the committed feeds, by source and current `natural_key`.
"""

import json
from pathlib import Path

import pytest

from app.ingest.berlin_toilets import BerlinToiletsSource
from app.ingest.hours import parse_opening_hours
from app.ingest.season import split_season
from app.ingest.sources import get_source

FIXTURES = Path(__file__).parent / "fixtures"
FEEDS = {
    "berlin_toilets": "berlin_toilets_wfs.json",
    "berlin_cool_rooms": "berlin_cool_rooms_wfs.json",
}
PREVIOUS = json.loads((FIXTURES / "berlin_hours_previous.json").read_text(encoding="utf-8"))

DAYS = ("So", "Mo", "Di", "Mi", "Do", "Fr", "Sa")
FROST = (
    "24h\n Winterschließzeit bei Temperaturen unter 4 bis 5 Grad Minus oder langanhaltenden Frost "
)


def week(text: str) -> dict[str, list[str]]:
    """The parsed week as `{"Mo": ["09:00-17:00"]}`; empty when the text is refused."""
    parsed = parse_opening_hours(text)
    assert (parsed.unparsed is None) == bool(parsed.rules)
    days: dict[str, list[str]] = {}
    for rule in parsed.rules:
        window = "24h" if rule.is_24h else f"{rule.open_time:%H:%M}-{rule.close_time:%H:%M}"
        days.setdefault(DAYS[rule.day_of_week], []).append(window)
    return days


def on(days: str, *windows: str) -> dict[str, list[str]]:
    return {day: list(windows) for day in days.split()}


class TestGroups:
    @pytest.mark.parametrize(
        "text,expected",
        [
            (
                "Mo-Do 09:00-17:00 Fr 09:00-15:00",
                on("Mo Di Mi Do", "09:00-17:00") | on("Fr", "09:00-15:00"),
            ),
            (
                "Mo, Mi 10:00-16:00, Di, Do 10:00-17:00, Fr 10:00-14:00",
                on("Mo Mi", "10:00-16:00") | on("Di Do", "10:00-17:00") | on("Fr", "10:00-14:00"),
            ),
            (
                "Mo-Do, So 16:00-00:00, Fr-Sa 16:00- 02:00",
                on("Mo Di Mi Do So", "16:00-00:00") | on("Fr Sa", "16:00-02:00"),
            ),
            (
                "Mo-Fr: 13-19 Uhr,\nSa: 10-19 Uhr",
                on("Mo Di Mi Do Fr", "13:00-19:00") | on("Sa", "10:00-19:00"),
            ),
            (
                "Mo,Di 10:00-13:00, 14:00-17:00\nFr 10:00-14:00",
                on("Mo Di", "10:00-13:00", "14:00-17:00") | on("Fr", "10:00-14:00"),
            ),
            (
                "Mo-Fr 8:00 - 18:00 Uhr; WE 10:00 - 17:00 Uhr\n\n",
                on("Mo Di Mi Do Fr", "08:00-18:00") | on("Sa So", "10:00-17:00"),
            ),
            (
                "Mo: 10:30 - 18:30 Uhr, Di: Geschlossen, Mi-So: 10:30 - 18:30 Uhr",
                on("Mo Mi Do Fr Sa So", "10:30-18:30"),
            ),
            ("Montag bis Freitag 7:30-15:30\n\n", on("Mo Di Mi Do Fr", "07:30-15:30")),
            ("Mo, Mi, Fr: 12:00 bis 15:00 Uhr", on("Mo Mi Fr", "12:00-15:00")),
            ("Täglich 07:00-19:00", on(" ".join(DAYS), "07:00-19:00")),
            ("tgl. 6-22 Uhr", on(" ".join(DAYS), "06:00-22:00")),
        ],
    )
    def test_read(self, text, expected):
        assert week(text) == expected

    @pytest.mark.parametrize(
        "text",
        [
            # Restrictions and exceptions, which no week can hold.
            "Mo,Di,Do 10:00-15:00\n(und nach Vereinbarung)",
            "Mo-Fr 09:00-17:00 (je nach Raumbelegung)",
            "Mo-Fr 08:00-23:00\nSa, So, Feiertag 10:00-22:00",
            "Mo-Fr 13:00-18:00\nGeschlossen: ab 28.08.2026",
            "Fr 14:00-17:00  \ngeschlossen: in den Schulferien",
            "Mo-Sa 12:00-14:00 \nSo bis 14:00 (nach dem Gottesdienst)",
            "an Hitzewarntagen \nMo-Fr: 09:00-16:00",
            "nur während Betriebsablauf 8- 14 Uhr",
            # One week per season.
            "April-Sept. 07:00 -22:00 \nOkt. - März 08:00-20:00",
            "Oktober-März 7.30-18.00 Uhr; April bis September 7.30-20.00 Uhr",
            # A comma or a dash may be missing.
            "Mo Mi,Do 10:00-15:00\nDi 13:00-15:00",
            # Typing errors.
            "Mo-Do 6-16 Uhr, Fr-7-15 Uhr",
            "Mo-Di: 9-19 Uhr\nDo-Sa: 9-18 Uhe",
            # A group that shortens or shifts a day already named.
            "Mo-Fr 8-18, Do 8-14",
            "Täglich 8-20, So 10-18",
            "Mo-Fr 8-16, Do 10-18",
            # The same with the specific day first.
            "Do 8-14, Mo-Fr 8-18",
            "So 10-18\nTäglich 8-20",
            # Extra hours, or instead of the others?
            "Mo-Fr 14-18, Mi 9-12",
            "Mi 9-12; Mo-Fr 14-18",
            "Mo-Mi 9-12, Mi-Fr 14-18",
            # Days without a window, a day both open and closed, "closed" without a day.
            "Mo-Fr 8-16, Sa",
            "Mo-So 10-18, Mo geschlossen",
            "geschlossen",
            "Sonnabend 10-14 Uhr",
        ],
    )
    def test_refused_whole(self, text):
        assert week(text) == {}
        assert parse_opening_hours(text).unparsed == text.strip()

    def test_a_group_may_extend_a_day(self):
        assert week("Mo-Fr 10:00-15:00\nDo 10:00-18:00")["Do"] == ["10:00-15:00", "10:00-18:00"]

    def test_the_same_days_may_have_a_second_window(self):
        expected = on("Mo Di", "09:00-12:00", "14:00-18:00")
        assert week("Mo-Di 9-12, 14-18") == expected
        assert week("Mo-Di 9-12\nMo, Di 14-18") == expected

    def test_a_window_may_be_repeated(self):
        assert week("Mo 8-18, Mo-Fr 8-18") == on("Mo Di Mi Do Fr", "08:00-18:00")


class TestSeason:
    @pytest.mark.parametrize(
        "text,months,rest",
        [
            ("Geöffnet: 01.06.-31.08.\nMo-Fr 09:00-17:00", [6, 8], "Mo-Fr 09:00-17:00"),
            ("Geöffnet: 01.06.-31.08. Mo-Fr 9-17 Sa 9-15", [6, 8], "Mo-Fr 9-17 Sa 9-15"),
            ("01.06. - 31.08.: \nMo - Fr: 09:00 - 17:00 Uhr", [6, 8], "Mo - Fr: 09:00 - 17:00 Uhr"),
            ("April-Oktober", [4, 10], ""),
            # Closed on one day, not in this period.
            (
                "01.06.-31.08.\nMo geschlossen, Di-So 10-18",
                [6, 8],
                "Mo geschlossen, Di-So 10-18",
            ),
            (
                "April-Oktober \n (während der Öffnungszeiten des Kiosks)",
                [4, 10],
                " (während der Öffnungszeiten des Kiosks)",
            ),
        ],
    )
    def test_read(self, text, months, rest):
        assert split_season(text) == (months, rest)

    @pytest.mark.parametrize(
        "text",
        [
            "geöffnet: ab 01.05.\nDi 14:00-16:00",
            "Geöffnet: April - September, an ausgewählten Samstagen und Sonntagen",
            "April-Sept. 07:00 -22:00 \nOkt. - März 08:00-20:00",
            # The place is open outside the first period too.
            "01.06.-31.08.\nMo-Fr 9-17\n01.09.-31.10.\nMo 9-12",
            "April-Oktober\nMo-Fr 9-17\nNovember-März\nMo 9-12",
            "April-Oktober\nMo-Fr 9-17, sonst nach Vereinbarung",
            "01.06.-31.08.\nMo-Fr 9-17\nab 01.09.2026: Mo 9-12",
            "01.06.-31.08.\nMo-Fr 9-17\nab 01.09.26: Mo 9-12",
            # The place is closed in this period.
            "November-März\ngeschlossen",
            "01.07.-31.08. Mo-Fr geschlossen",
            "01.07.-31.08.\nSommerpause",
            "01.07.-31.08.\nGeschlossen, Auskunft 9-12 Uhr",
        ],
    )
    def test_left_alone(self, text):
        assert split_season(text) == (None, text)


class TestFrost:
    @staticmethod
    def _payload(text: str):
        record = BerlinToiletsSource()._record(
            {"standort": "Boxhagener Platz", "oeffnungszeiten": text}, lon=13.46, lat=52.51
        )
        assert record is not None
        return record.payload

    def test_closing_in_frost_keeps_the_24_hours_and_the_note(self):
        payload = self._payload(FROST)
        assert [rule.is_24h for rule in payload.operating_hours] == [True] * 7
        assert payload.description == f"Öffnungszeiten: {' '.join(FROST.split())}."

    @pytest.mark.parametrize(
        "text", [f"{FROST} und bei Veranstaltungen", "24h, außer bei Frost", "24h\nim Winter zu"]
    )
    def test_any_other_restriction_does_not(self, text):
        payload = self._payload(text)
        assert payload.operating_hours is None
        assert payload.description.startswith("Öffnungszeiten: 24h")


#: Places whose current text no longer states the hours their previous text did.
LOST_HOURS = {
    # "24h" became "April-Oktober": a season, and no word about the time of day.
    "April-Oktober",
    # A separator is missing between "Mo" and "Mi".
    "Mo Mi,Do 10:00-15:00\nDi 13:00-15:00",
}


@pytest.fixture(scope="module")
def current():
    """`(source, natural_key)` → the current text and payload."""
    found = {}
    for key, name in FEEDS.items():
        raw = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
        records = get_source(key).normalize(raw)
        for feature, record in zip(raw["features"], records, strict=True):
            text = feature["properties"]["oeffnungszeiten"]
            found[key, record.natural_key] = (text, record.payload)
    return found


class TestUpdateFromThePreviousWording:
    def test_no_place_loses_what_its_text_still_states(self, current):
        lost = []
        for source, places in PREVIOUS.items():
            for key, before in places.items():
                months, schedule = split_season(before)
                text, payload = current[source, key]
                if months and not payload.season:
                    lost.append((key, text))
                if parse_opening_hours(schedule).rules and not payload.operating_hours:
                    lost.append((key, text))
        assert {text for _, text in lost} == LOST_HOURS
        assert len(lost) == 14

    def test_the_previous_wording_is_still_read(self):
        read = {
            source: (
                sum(bool(parse_opening_hours(split_season(t)[1]).rules) for t in places.values()),
                sum(split_season(t)[0] is not None for t in places.values()),
            )
            for source, places in PREVIOUS.items()
        }
        assert read == {"berlin_toilets": (17, 0), "berlin_cool_rooms": (97, 8)}

    def test_text_that_is_not_read_is_kept(self, current):
        for text, payload in current.values():
            if text and not payload.operating_hours and text.strip() != "April-Oktober":
                kept = " ".join(split_season(text)[1].split()).rstrip(".")
                assert f"Öffnungszeiten: {kept}." in payload.description
