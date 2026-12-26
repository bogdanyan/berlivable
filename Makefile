# Runs both apps together. Commands for one package: backend/Makefile and web/package.json.
# Works with GNU make 3.81, the version of macOS.

# `make dev PORT=5200 API_PORT=8200` runs a second checkout beside the first.
API_PORT ?= 8000
PORT ?= 5173
# The browser tests start their own web server, so they never test another checkout's.
E2E_PORT ?= 5273
export API_PORT PORT

FEEDS = berlin_toilets berlin_fountains berlin_cool_rooms

.PHONY: help setup data data-live dev dev-readonly check check-backend check-web \
	prod-migrate prod-seed prod-reader prod-plan prod-apply release tools local-database ports

help: ## List available commands
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(firstword $(MAKEFILE_LIST)) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

# --- Set up ---------------------------------------------------------------------------------------

setup: tools ## Install everything and prepare the local database. Safe to repeat
	cd backend && uv sync --locked
	@$(MAKE) --no-print-directory local-database
	cd web && npm ci
	cd web && npx playwright install chromium webkit
	$(MAKE) -C backend up
	@$(WAIT_FOR_DATABASE)
	$(MAKE) -C backend migrate
	cd backend && uv run python -m app.db.seed --reference-only
	$(MAKE) -C backend seed-users
	@echo
	@echo 'Ready. Load the open data with "make data", then start both apps with "make dev".'

tools:
	@for tool in docker uv node npm; do \
		command -v $$tool >/dev/null || { echo "$$tool is missing. See docs/DEVELOPMENT.md."; exit 1; }; \
	done
	@node -e 'process.exit(parseInt(process.versions.node) < 24 ? 1 : 0)' || \
		{ echo "Node.js 24 or newer is needed, this is $$(node --version)."; exit 1; }
	@docker compose version >/dev/null 2>&1 || { echo 'Docker Compose is missing.'; exit 1; }
	@docker info >/dev/null 2>&1 || { echo 'Docker is not running. Start it and try again.'; exit 1; }

# On an empty volume PostgreSQL restarts once while it sets itself up, so it must answer twice.
WAIT_FOR_DATABASE = cd backend && uv run python -c "$$WAIT_FOR_DATABASE_SCRIPT"
define WAIT_FOR_DATABASE_SCRIPT
import sys, time
from sqlalchemy import create_engine, text
from app.core.config import get_settings

engine = create_engine(get_settings().database_url, connect_args={"connect_timeout": 3})
answers = 0
for _ in range(60):
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        answers += 1
        if answers == 2:
            sys.exit()
    except Exception as error:
        answers, last = 0, error
    engine.dispose()
    time.sleep(1)
sys.exit(f"The database does not answer: {last}")
endef
export WAIT_FOR_DATABASE_SCRIPT

# Stops every command that writes when DATABASE_URL, from the environment or backend/.env, points
# at another machine.
local-database:
	@cd backend && uv run python -c "$$LOCAL_DATABASE_SCRIPT"
define LOCAL_DATABASE_SCRIPT
import sys
from sqlalchemy import make_url
from app.core.config import get_settings

url = make_url(get_settings().database_url)
hosts = {url.host, *(url.query.get(key) for key in ("host", "hostaddr") if key in url.query)}
remote = [str(host) for host in hosts - {"localhost", "127.0.0.1"}]
if remote:
    sys.exit(f"Refused: DATABASE_URL points at {remote[0]}. This command writes to a local database only.")
endef
export LOCAL_DATABASE_SCRIPT

# --- Open data ------------------------------------------------------------------------------------

berlin_toilets_FILE = berlin_toilets_wfs.json
berlin_fountains_FILE = berlin_trinkwasserbrunnen_wfs.json
berlin_cool_rooms_FILE = berlin_cool_rooms_wfs.json

# $(call import,feed,extra arguments for the plan). Stops at the first error.
define import
$(MAKE) -C backend ingest-plan SOURCE=$(1) OUT=build/ingest/$(1).json $(2)
$(MAKE) -C backend ingest-apply SOURCE=$(1) PLAN=build/ingest/$(1).json

endef

data: local-database ## Load the saved copies of the three datasets. Needs no network
	$(foreach feed,$(FEEDS),$(call import,$(feed),FIXTURE=tests/fixtures/$($(feed)_FILE)))

data-live: local-database ## Load the three datasets from the city's services
	$(foreach feed,$(FEEDS),$(call import,$(feed)))

# --- Run ------------------------------------------------------------------------------------------

dev: ports ## Run both apps with reload. Ctrl-C stops them
	$(MAKE) -C backend up
	@API="uv run uvicorn app.main:app --reload --port $(API_PORT) --timeout-graceful-shutdown 3" \
		WEB="node_modules/.bin/vite" sh -c "$$RUN_BOTH"

dev-readonly: ports ## Run both apps as in production: read-only API, built web app
	$(MAKE) -C backend up
	cd web && npm run build
	@export PUBLIC_READ_ONLY=true; \
		API="uv run uvicorn app.main:app --port $(API_PORT) --timeout-graceful-shutdown 3" \
		WEB="node_modules/.bin/vite preview" sh -c "$$RUN_BOTH"

# Runs until Ctrl-C or until one app ends, then stops both.
define RUN_BOTH
stop() {
  trap '' INT TERM HUP
  kill $$api $$web 2>/dev/null
  wait
}
trap 'stop; exit 0' INT TERM HUP
(cd backend && exec $$API) & api=$$!
(cd web && exec $$WEB) & web=$$!
while kill -0 $$api 2>/dev/null && kill -0 $$web 2>/dev/null; do sleep 1; done
echo 'One of the apps ended, so the other is stopped too.' >&2
stop
exit 1
endef
export RUN_BOTH

ports:
	@node -e "$$PORTS_SCRIPT" API_PORT=$(API_PORT) PORT=$(PORT)
define PORTS_SCRIPT
const net = require('node:net');
const answers = (port, host) => new Promise((done) => {
  const socket = net.connect({ port, host });
  socket.once('connect', () => { socket.destroy(); done(true); });
  socket.once('error', () => done(false));
});
(async () => {
  for (const argument of process.argv.slice(1)) {
    const [name, port] = argument.split('=');
    if ((await answers(port, '127.0.0.1')) || (await answers(port, '::1'))) {
      console.error('Port ' + port + ' is in use. Stop that program or choose another port with ' + name + '=…');
      process.exitCode = 1;
    }
  }
})();
endef
export PORTS_SCRIPT

# --- Production ------------------------------------------------------------------------------------

# Only these read backend/.env.production. See docs/DEPLOYMENT.md.
PROD = cd backend && uv run --locked python -m app.db.prod

prod-migrate: ## PRODUCTION: create or update the tables. Asks first
	$(PROD) migrate

prod-seed: ## PRODUCTION: add the cluster and the tags. Asks first
	$(PROD) seed

prod-reader: ## PRODUCTION: set up the API's read-only user. Asks first
	$(PROD) reader

prod-plan: ## PRODUCTION: compare with the city's current data. Writes nothing there
	$(PROD) plan

prod-apply: ## PRODUCTION: apply the plans that you have read. Asks first
	$(PROD) apply

release: ## PRODUCTION: publish main as a GitHub release and deploy it. VERSION=1.2.3. Asks first
	@scripts/release.sh "$(VERSION)"

# --- Check ----------------------------------------------------------------------------------------

check: check-backend check-web ## Run all checks of the CI, with the browser tests

check-backend: local-database ## Lint, migrations and tests of the backend
	$(MAKE) -C backend up
	@$(WAIT_FOR_DATABASE)
	cd backend && uv run ruff check .
	cd backend && uv run ruff format --check .
	cd backend && uv run alembic upgrade head
	cd backend && uv run alembic check
	cd backend && uv run pytest

check-web: ## Lint, unit tests, build and browser tests of the web app
	cd web && npm run lint
	cd web && npm test
	cd web && npm run build
	cd web && CI=1 PORT=$(E2E_PORT) npm run e2e
