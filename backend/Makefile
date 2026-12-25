COMPOSE = docker compose

.PHONY: help up down restart nuke init init-seed init-demo logs run test lint format \
	migrate revision seed seed-users seed-demo s3-lifecycle ingest-plan ingest-apply

# The default feed; override with any key in the registry (app/ingest/sources.py) to plan another.
SOURCE ?= berlin_toilets

help: ## List available targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

# `s3-lifecycle` retries until MinIO and its bucket are ready. `compose up --wait` cannot be used:
# it treats the clean exit of `minio-setup` as a failure.
up: ## Start local stack (Postgres+PostGIS, MinIO + bucket) and apply the S3 lifecycle rule
	$(COMPOSE) up -d
	$(MAKE) s3-lifecycle

down: ## Stop local stack
	$(COMPOSE) down

restart: ## Recreate the local stack (keeps data)
	$(COMPOSE) down && $(MAKE) up

# Drops the volumes, so every row and uploaded object is gone for good.
nuke: ## Stop the stack and DELETE all its data (Postgres + MinIO volumes).  FORCE=1 to skip prompt
	@test "$(FORCE)" = "1" || { \
		printf 'Delete ALL local data (Postgres + MinIO)? [y/N] '; \
		read ans; case "$$ans" in y|Y) ;; *) echo "aborted"; exit 1 ;; esac; \
	}
	$(COMPOSE) down -v

# The three `init` targets are the "bring everything up" ladder — same stack, more data each step.
init: ## Stack up + migrations. Empty schema, no data
	$(MAKE) up
	$(MAKE) migrate

init-seed: ## init + reference data (Berlin cluster, tags, 24 sample places) + the sign-in accounts
	$(MAKE) init
	$(MAKE) seed
	$(MAKE) seed-users

init-demo: ## init + everything in init-seed PLUS demo accounts, votes, pending queue (local only)
	$(MAKE) init
	$(MAKE) seed-demo
	$(MAKE) seed-users

logs: ## Follow local stack logs
	$(COMPOSE) logs -f

run: ## Run the API with autoreload on :8000
	uv run uvicorn app.main:app --reload --port 8000

test: ## Run the test suite (needs the stack up: make up)
	uv run pytest

lint: ## Lint with ruff
	uv run ruff check .

format: ## Format and autofix with ruff
	uv run ruff format . && uv run ruff check --fix .

migrate: ## Apply Alembic migrations (alembic upgrade head)
	uv run alembic upgrade head

revision: ## Autogenerate a migration:  make revision m="message"
	@test -n "$(m)" || { echo 'Usage: make revision m="your message"'; exit 1; }
	uv run alembic revision --autogenerate -m "$(m)"

seed: ## Load the Berlin cluster, tags and sample places — no accounts (needs: up && migrate)
	uv run python -m app.db.seed

# Accounts are their own layer: reseeding the map must not touch logins, and the first admin must
# not depend on wanting the sample places. Needs ADMIN_EMAIL + ADMIN_PASSWORD_HASH in .env.
seed-users: ## Seed accounts: the initial ADMIN + the fixed dev logins (ENVIRONMENT=local only)
	uv run python -m app.db.seed --users

seed-demo: ## seed + demo accounts, votes and a pending moderation queue (ENVIRONMENT=local only)
	uv run python -m app.db.seed --demo

s3-lifecycle: ## Expire staged uploads (images/, proofs/) after S3_STAGING_EXPIRY_DAYS
	uv run python -m app.core.storage

# Downloads the feed, compares it with the map and writes the plan to build/ingest/ (or `OUT=`).
# Writes nothing to the database. Needs `make init-seed` first. `FIXTURE=` reads a saved copy
# instead of the network.
ingest-plan: ## Plan an external import, writing nothing.  [SOURCE=] [FIXTURE=path] [OUT=path]
	uv run python -m app.ingest.run --source $(SOURCE) --dry-run \
		$(if $(FIXTURE),--fixture $(FIXTURE)) $(if $(OUT),--out $(OUT))

# ⚠️ Writes to the map. Always pass `PLAN=`: without it, plan and apply run in one pass and nobody
# reviews the changes. Applies additions and changes only; decide removals and unclear matches in
# the console.
ingest-apply: ## Apply an import plan to the live map.  PLAN=path [SOURCE=] [FIXTURE=path]
	uv run python -m app.ingest.run --source $(SOURCE) --apply \
		$(if $(PLAN),--plan $(PLAN)) $(if $(FIXTURE),--fixture $(FIXTURE))
