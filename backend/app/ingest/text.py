"""Turning a feed's German location prose into a card-sized title.

Berlin's WFS feeds name a place by describing *where* it is — "Waltersdorfer Chaussee ggü. 5-7
hinter Groß Ziethener Chaussee", "Park Rostocker Str. (ggü. Hausnr. 42-46)" — rather than by
naming it. Every adapter therefore needs the same trim, and it lives here rather than in one of
them: a rule audited over two whole feeds should not be re-derived per source, and an adapter must
never import another adapter.

⚠️ What the trim produces is **display text only**. A `natural_key` is built from the source's raw
string, never from this — see `app.ingest.models.NormalizedRecord`.
"""

import re

#: ⚠️ Only **unambiguous** positional markers. `am` / `im` / `an der` are deliberately absent: in
#: German they usually belong to the proper name, and cutting on them would turn "Park am
#: Gleisdreieck" into "Park", "Café im Park am Buschkrug" into "Café" and "Bibliothek am Luisenbad"
#: into "Bibliothek": a bare common noun.
_POSITIONAL = (
    r"ggü\.?|gegenüber|vor |hinter |neben |zwischen |in der Nähe|über Zufahrt|Ecke |Mittelinsel"
)
_LOCATION_TAIL = re.compile(rf"(,|\s+({_POSITIONAL}|\()).*$", re.S)
#: A trailing German postcode, with or without the city. Noise in a display name.
_POSTCODE_TAIL = re.compile(r"[\s,]*\b1[0-9]{4}\b(\s+Berlin)?\s*$", re.IGNORECASE)


def short_location(standort: str, *, max_length: int) -> str:
    """A card-sized label from a feed's location description.

    `standort` describes *where* rather than naming a place, so it wraps a card headline to three
    lines and ellipsizes mid-phrase in the nearby list. Everything from the first comma, bracket or
    positional marker is the part that says where relative to something else; dropping it leaves
    the place itself. A string that trims away to nothing keeps its original text — a title is
    worth more than a rule.

    Audited over both feeds it serves: the 510 toilets (median 16 characters, longest 51, two
    landing on a bare common noun — "Grünanlage", "Pizzeria" — both of which keep their full text
    in `address`) and the 242 drinking fountains (median 20, shortest 8, none degenerate).

    ⚠️ Strips ` ,-/` but **never `.`** — a trailing period is load-bearing in German street
    abbreviations, and "Burgstr" is not a word.
    """
    collapsed = " ".join(standort.split())
    trimmed = _LOCATION_TAIL.sub("", _POSTCODE_TAIL.sub("", collapsed)).strip(" ,-/")
    return (trimmed or collapsed)[:max_length]
