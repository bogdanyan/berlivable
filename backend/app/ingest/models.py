"""The shared vocabulary of the ingest pipeline: one normalized record, and its failure type.

`NormalizedRecord` is what every adapter produces and everything downstream consumes — the
source-agnostic boundary of the pipeline. It deliberately carries a **validated**
`SuggestedData` rather than a loose dict: normalizing 510 records is the moment to discover that
one of them violates a field bound, not the moment a suggestion is submitted.
"""

from dataclasses import dataclass

from app.schemas.suggestions import SuggestedData


class IngestError(RuntimeError):
    """An ingest run cannot continue: an unusable response, an undeclared CRS, an unknown source.

    Not an `APIError` — nothing here is reached from a request. The console router translates it
    where it needs to be shown; the CLI just reports it.
    """


@dataclass(frozen=True)
class NormalizedRecord:
    """One feed record, in our own shape.

    ⚠️ `payload.cluster_id` is deliberately **unset**. A cluster id is a database fact, and
    `normalize()` is pure and offline — the planner supplies it when it builds the
    `SuggestRequest`, which is also where a `CREATE_POINT` first requires it.
    """

    #: The source's own identifier, or `None` when it publishes none. Trusted for matching **only**
    #: where the adapter sets `external_id_is_stable` (rule 2).
    external_id: str | None
    #: Adapter-derived, non-null: what identifies this place when the identifier cannot be trusted.
    #: ⚠️ Derived from the **source's** text, never from `payload.name` — a display name is our
    #: formatting choice, and keying identity on it re-identifies every row the day it is tuned.
    natural_key: str
    #: Over the payload below — equal hashes mean "nothing changed", checked before any diffing.
    content_hash: str
    #: What we would write. Its dump **is** the snapshot the ledger stores and the three-way merge
    #: diffs between runs (rule 3): the merge compares what we derived then against what we derive
    #: now, so a source field no column maps cannot cost a run an update it has nothing to apply.
    payload: SuggestedData
