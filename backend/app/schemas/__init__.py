"""Pydantic request/response schemas for the API layer.

Kept separate from the SQLAlchemy ORM models in `app/db/models.py`: these define the
wire contract (`docs/API.md`), read off ORM objects via
`from_attributes`, and evolve independently of the storage schema.
"""
