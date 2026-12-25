"""External data ingestion — public feeds imported through the ordinary write path.

An **adapter** per source declares its endpoint, licence, coordinate reference system and whether
its identifiers can be trusted, then fetches and normalizes records into the same payload shape a
human contributor submits (`app.schemas.suggestions.SuggestedData`). Everything downstream of
`normalize()` is source-agnostic.

Five rules this package rests on — see *Data import* in
`docs/ARCHITECTURE.md`:

1. **The importer is a client of the suggestion write path, not a second one.** It builds a
   `SuggestRequest` and submits it as a MODERATOR service account, inheriting bbox validation, tag
   resolution, `updated_at`, key entitlement and the `content` log events.
2. ⚠️ **Identity is location, not the identifier.** A WFS `fid` is frequently an export ordinal, so
   the ledger stores a nullable `external_id` *and* a non-null `natural_key`, and matching is tiered
   and scored with an explicit ambiguous band that decides nothing.
3. **Three-way merge on the last-imported snapshot**, so a user's edit to a field the source did not
   touch survives a re-import.
4. **The preview is the review**, persisted before approval and applied unchanged.
5. ⚠️ **Never delete implicitly** — absence from a feed proposes a removal, it does not perform one.

`app.ingest.run` is the command-line entry point, `app.ingest.runner` the console's.
"""
