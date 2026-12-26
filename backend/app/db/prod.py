"""The `make prod-*` commands: the only ones meant for the production database.

They read its address from `backend/.env.production` and nowhere else, so no local command reaches
it by accident. Each one that writes names its target and asks first. See `docs/DEPLOYMENT.md`.
"""

import argparse
import os
import secrets
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import URL, NullPool, create_engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.db.models import ImportRunStatus
from app.db.reader import ROLE, grant_reader, reader_exists, set_up_reader
from app.ingest import runner
from app.ingest.plan import PlanDocument

ENV_FILE = Path(".env.production")
PLAN_DIR = Path("build/ingest/production")
SOURCES = ("berlin_toilets", "berlin_fountains", "berlin_cool_rooms")


def read_url(env_file: Path = ENV_FILE) -> URL:
    """The owner's direct connection. Accepts the address as Neon shows it."""
    value = dotenv_values(env_file, interpolate=False).get("DATABASE_URL")
    if not value:
        sys.exit(f"DATABASE_URL is missing in backend/{env_file}. See docs/DEPLOYMENT.md.")
    try:
        url = make_url(value)
    except ArgumentError:
        sys.exit(f"DATABASE_URL in backend/{env_file} is not a database address.")
    if not url.host or not url.database:
        sys.exit(f"DATABASE_URL in backend/{env_file} names no host or no database.")
    if {"host", "hostaddr", "service"} & url.query.keys():
        # They would win over the host that `confirm` shows.
        sys.exit(f"DATABASE_URL in backend/{env_file} must name its host only once.")
    if "-pooler" in url.host:
        sys.exit("Use the direct connection here: the host name without `-pooler`.")
    return url.set(drivername="postgresql+psycopg")


def pooled_reader_url(url: URL, password: str) -> URL:
    """The address for the public API: the reader, through Neon's transaction pooler."""
    endpoint, _, domain = (url.host or "").partition(".")
    return url.set(username=ROLE, password=password, host=f"{endpoint}-pooler.{domain}")


def confirm(url: URL, action: str) -> None:
    print(f"\nPRODUCTION  {url.database} on {url.host}\n{action}")
    try:
        answer = input('Type "production" to continue: ')
    except EOFError:
        answer = ""
    if answer.strip() != "production":
        sys.exit("Stopped. Nothing was written.")


def run(url: URL, *command: str) -> None:
    """Run one of the ordinary commands against production. Ends here if it fails."""
    environment = os.environ | {
        "DATABASE_URL": url.render_as_string(hide_password=False),
        "DATABASE_TRANSACTION_POOLER": "false",
        "ENVIRONMENT": "production",
        "LOG_SQL": "false",
    }
    sys.stdout.flush()  # keeps the order of the output when it goes to a file
    result = subprocess.run([sys.executable, "-m", *command], env=environment)
    if result.returncode:
        sys.exit(result.returncode)


def migrate(url: URL) -> None:
    confirm(url, "Creates or updates the tables.")
    run(url, "alembic", "upgrade", "head")
    with create_engine(url, poolclass=NullPool).begin() as connection:
        if reader_exists(connection):
            grant_reader(connection)


def seed(url: URL) -> None:
    confirm(url, "Adds the cluster and the tags. No places.")
    run(url, "app.db.seed", "--reference-only")


def reader(url: URL) -> None:
    confirm(
        url,
        f"Sets up the read-only user {ROLE} with a new password. An older password stops working.",
    )
    password = secrets.token_urlsafe(32)
    with create_engine(url, poolclass=NullPool).begin() as connection:
        set_up_reader(connection, password)
    address = pooled_reader_url(url, password).render_as_string(hide_password=False)
    print(f"\nDATABASE_URL for Vercel. It is shown only once:\n\n{address}\n")


def plan(url: URL) -> None:
    print(f"Reads from {url.database} on {url.host}. Writes nothing there.")
    # A source that fails must not leave an older plan behind.
    for source in SOURCES:
        (PLAN_DIR / f"{source}.json").unlink(missing_ok=True)
    for source in SOURCES:
        out = PLAN_DIR / f"{source}.json"
        run(url, "app.ingest.run", "--source", source, "--dry-run", "--out", str(out))
    print(f"\nRead the plans in backend/{PLAN_DIR}/, then run `make prod-apply`.")


def release(url: URL, source: str) -> None:
    """End an import that was interrupted, which would block its dataset for good."""
    with Session(create_engine(url, poolclass=NullPool)) as session:
        stuck = runner.in_flight_run(session, source)
        if stuck is not None and stuck.status is ImportRunStatus.APPLYING:
            try:
                runner.fail_stale_run(session, stuck.id)
            except APIError as error:
                sys.exit(f"{source}: {error}")
            session.commit()


def apply(url: URL) -> None:
    paths = {source: PLAN_DIR / f"{source}.json" for source in SOURCES}
    if missing := [str(path) for path in paths.values() if not path.exists()]:
        sys.exit(f"No plan at {', '.join(missing)}. Run `make prod-plan` first.")
    lines = []
    for source, path in paths.items():
        document = PlanDocument.model_validate_json(path.read_text(encoding="utf-8"))
        counts = Counter(item.action.value for item in document.items)
        made = datetime.fromtimestamp(path.stat().st_mtime).strftime("%d %b %H:%M")
        summary = ", ".join(f"{count} {action}" for action, count in sorted(counts.items()))
        lines.append(f"  {source}, planned {made}: {summary or 'empty'}")
    confirm(
        url,
        "Applies the additions and changes of these plans, not removals or conflicts:\n"
        + "\n".join(lines),
    )
    for source, path in paths.items():
        release(url, source)
        run(url, "app.ingest.run", "--source", source, "--apply", "--plan", str(path))


COMMANDS = {"migrate": migrate, "seed": seed, "reader": reader, "plan": plan, "apply": apply}


def main() -> None:
    parser = argparse.ArgumentParser(description="Work on the production database.")
    parser.add_argument("command", choices=COMMANDS)
    COMMANDS[parser.parse_args().command](read_url())


if __name__ == "__main__":
    main()
