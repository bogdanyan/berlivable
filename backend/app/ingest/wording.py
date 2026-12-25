"""The words the import adds to a place, and the earlier English ones they replace.

The merge reads a changed field as a change at the source. A field that differs only in **our**
words is no such change: it is updated, but never over a correction somebody made here.
"""

import re

#: `(field, earlier start of a line, its current form)`. Applied in order.
_EARLIER = tuple(
    (field, re.compile(rf"^{pattern}", re.M), current)
    for field, pattern, current in (
        ("name", "Public toilet: ", "Öffentliche Toilette: "),
        ("name", "Public drinking fountain: ", "Öffentlicher Trinkbrunnen: "),
        ("description", "Operated by ", "Betreiber: "),
        ("description", "Model: ", "Modell: "),
        ("description", r"Installed (?=\d{4}\.$)", "Aufgestellt "),
        ("description", "Opening hours: ", "Öffnungszeiten: "),
        ("description", "Operating period: ", "Betriebszeitraum: "),
        ("description", "Currently out of service: ", "Derzeit außer Betrieb: "),
        ("fees_desc", "Free$", "Kostenlos"),
        ("fees_desc", "Payment: ", "Zahlung: "),
        ("fees_desc", r"(\d+)\.(\d\d) €", r"\1,\2 €"),
    )
)


def only_wording_changed(field: str, before: object, after: object) -> bool:
    """Whether `before` and `after` say the same thing, once in the earlier words."""
    if not isinstance(before, str) or not isinstance(after, str):
        return False
    for name, pattern, current in _EARLIER:
        if name == field:
            before = pattern.sub(current, before)
    return before == after
