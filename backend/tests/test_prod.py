"""The production commands: which database they accept, and that they ask first."""

from pathlib import Path

import pytest
from sqlalchemy import make_url

from app.db import prod

OWNER = "postgresql://owner:p%40ss@ep-blue-1.eu-central-1.aws.neon.tech/berlivable?sslmode=require"


def _env(tmp_path: Path, content: str) -> Path:
    path = tmp_path / ".env.production"
    path.write_text(content)
    return path


def test_the_address_is_used_as_neon_shows_it(tmp_path: Path) -> None:
    url = prod.read_url(_env(tmp_path, f"DATABASE_URL='{OWNER}'\n"))

    assert url.drivername == "postgresql+psycopg"
    assert url.password == "p@ss"
    assert url.query == {"sslmode": "require"}


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "is missing"),
        ("DATABASE_URL=nonsense", "not a database address"),
        ("DATABASE_URL=postgresql:///berlivable", "names no host"),
        (f"DATABASE_URL={OWNER}&host=elsewhere", "only once"),
        ("DATABASE_URL=" + OWNER.replace("ep-blue-1", "ep-blue-1-pooler"), "direct connection"),
    ],
)
def test_an_unusable_address_is_refused(tmp_path: Path, content: str, message: str) -> None:
    with pytest.raises(SystemExit, match=message):
        prod.read_url(_env(tmp_path, content))


def test_the_local_address_is_never_a_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", OWNER)
    with pytest.raises(SystemExit, match="is missing"):
        prod.read_url(tmp_path / "absent")


def test_the_api_gets_the_reader_through_the_pooler() -> None:
    url = prod.pooled_reader_url(make_url(OWNER), "new")

    assert url.host == "ep-blue-1-pooler.eu-central-1.aws.neon.tech"
    assert (url.username, url.password) == (prod.ROLE, "new")
    assert url.query == {"sslmode": "require"}


@pytest.mark.parametrize("command", ["migrate", "seed", "reader"])
@pytest.mark.parametrize("answer", ["", "y", None])
def test_nothing_runs_without_the_word(
    monkeypatch: pytest.MonkeyPatch, command: str, answer: str | None
) -> None:
    def reply(_prompt: str) -> str:
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", reply)
    monkeypatch.setattr(prod, "run", lambda *_: pytest.fail("ran a command"))
    monkeypatch.setattr(prod, "create_engine", lambda *_, **__: pytest.fail("connected"))

    with pytest.raises(SystemExit, match="Nothing was written"):
        prod.COMMANDS[command](make_url(OWNER))


def test_apply_needs_the_plans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prod, "PLAN_DIR", tmp_path)
    monkeypatch.setattr(prod, "run", lambda *_: pytest.fail("ran a command"))

    with pytest.raises(SystemExit, match="prod-plan"):
        prod.apply(make_url(OWNER))
