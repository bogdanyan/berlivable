"""The `Source` protocol and the registry every other layer looks a source up in.

A source is the *only* place anything source-specific lives: its endpoint, its licence, its CRS,
whether its identifiers can be trusted, and how its fields become ours. Everything downstream of
`normalize()` — matching, merging, the console — is source-agnostic, which is what makes adding the
drinking-water and cool-rooms feeds one file each.

A `Protocol` rather than an ABC: `BerlinWfsSource` is the shared base three adapters happen to
have, not a requirement. A CSV or file source implements the same attributes and the same two
methods — the whole protocol below — and needs no base class at all.
"""

from typing import Any, Protocol, runtime_checkable

from app.ingest.models import IngestError, NormalizedRecord


@runtime_checkable
class Source(Protocol):
    """One external dataset, and everything the pipeline needs to know about it."""

    #: Stable machine key. Stored on every ledger row and typed on the CLI — never renamed, or the
    #: ledger stops naming where its rows came from.
    key: str
    display_name: str
    #: Licence identifier, plus the attribution the licence *demands* — `None` where it demands
    #: none, which is the case for all three Berlin feeds (DL-DE/Zero-2.0 is a public-domain
    #: dedication). Declared per source so adopting an ODbL feed later is a data change.
    licence: str
    attribution: str | None
    #: The EPSG code the source publishes in. Declared, then verified against the response — see
    #: `app.ingest.crs`.
    source_crs: int
    #: ⚠️ Whether `external_id` may be used for matching at all (rule 2). False wherever the
    #: identifier could be an export ordinal, which is the default assumption, not the exception.
    external_id_is_stable: bool
    #: Whether this feed is published *by the operator of the places in it* — a district listing its
    #: own toilets, Wasserbetriebe its own fountains. Such a record satisfies the same claim a
    #: contributor's `proof_of_ownership_s3_key` does, so an imported point gets
    #: `is_owner_verified`. ⚠️ `False` is the default assumption: a third-party aggregator
    #: republishing someone else's places asserts nothing about ownership. Set it, and the flag is
    #: only ever *set* — see `merge._mark_owner_verified`, which never clears it.
    marks_owner_verified: bool

    def fetch(self) -> Any:
        """Retrieve the raw payload. The only method that touches the network."""
        ...

    def normalize(self, raw: Any) -> list[NormalizedRecord]:
        """Turn a raw payload into records. **Pure** — no network, no database, no clock."""
        ...


#: Populated at import time by `_register`. Ordered, so the console lists sources predictably.
SOURCES: dict[str, Source] = {}


def register(source: Source) -> Source:
    """Add a source to the registry, refusing a duplicate key."""
    if source.key in SOURCES:
        raise IngestError(f"duplicate source key: {source.key!r}")
    SOURCES[source.key] = source
    return source


def get_source(key: str) -> Source:
    """Look a source up by key, naming the alternatives on a miss — this is a CLI-facing error."""
    try:
        return SOURCES[key]
    except KeyError:
        known = ", ".join(sorted(SOURCES)) or "none registered"
        raise IngestError(f"unknown source {key!r} (known: {known})") from None


def _register_builtin_sources() -> None:
    """Import the adapters for their `register(...)` side effect.

    Deferred into a function called at the bottom of the module because the adapters import this
    module for `register` — importing them at the top would be a cycle.
    """
    from app.ingest import (  # noqa: F401  (imported for registration)
        berlin_cool_rooms,
        berlin_fountains,
        berlin_toilets,
    )


_register_builtin_sources()
