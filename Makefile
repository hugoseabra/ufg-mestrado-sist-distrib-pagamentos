# Distributed payments: developer commands. Run `make help` to list them.
PYTHON ?= python3.13
VENV   ?= .venv
BIN    := $(VENV)/bin

.DEFAULT_GOAL := help
.PHONY: help battery evidence local-up local-down test-local test-load-scenarios up-regions down-regions install lint format test test-load test-unit test-memory test-postgres pg-up pg-down up down test-scenarios stats rehearsal rehearsal-down report clean

help: ## List the available commands
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  %-14s %s\n", $$1, $$2}'

install: ## Create the virtual environment and install the dependencies
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install --quiet --upgrade pip
	$(BIN)/pip install --quiet ".[dev]"

lint: ## Check formatting, style and docstrings
	$(BIN)/ruff format --check .
	$(BIN)/ruff check .

format: ## Rewrite the files in the project format
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

test: ## Run every test level available without containers
	$(BIN)/pytest -v

test-load: ## Zoom 5: measure R = S / (1 - U) in process (about a minute)
	$(BIN)/pytest -v -m load tests/memory

test-unit: ## Run the local rules only (state machine, double entry)
	$(BIN)/pytest -v tests/unit

test-memory: ## Run the scenarios with all services in one process
	$(BIN)/pytest -v tests/memory

PG_DSN ?= postgresql://postgres:postgres@localhost:55432/ledger
COMPOSE  := docker compose -f infra/compose/docker-compose.yml
REHEARSE := docker compose -f infra/rehearsal/docker-compose.patroni.yml

pg-up: ## Start a single PostgreSQL for the ledger adapter tests (port 55432)
	@docker info >/dev/null 2>&1 || { echo "Docker is not running: start Docker Desktop first"; exit 1; }
	@docker rm -f ledger-pg-test >/dev/null 2>&1 || true
	docker run -d --rm --name ledger-pg-test -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=ledger -p 55432:5432 postgres:17
	@echo "waiting for PostgreSQL on port 55432..."
	@for i in $$(seq 1 60); do \
		docker exec ledger-pg-test pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && { echo "ready"; exit 0; }; \
		sleep 1; \
	done; echo "PostgreSQL did not start; logs:"; docker logs --tail 30 ledger-pg-test; exit 1

pg-down: ## Stop the PostgreSQL used by the adapter tests
	-docker stop ledger-pg-test

test-postgres: ## Run the ledger store tests against PostgreSQL (needs make pg-up)
	LEDGER_DSN=$(PG_DSN) $(BIN)/pytest -v tests/integration

REGIONS := $(COMPOSE) -f infra/compose/docker-compose.region-b.yml --profile region-b

battery: ## Phase 8: everything up, the battery three times, HTML reports in reports/
	$(MAKE) up-regions
	BIN=$(BIN) scripts/battery.sh

evidence: ## Everything up, each container scenario once, terminal output saved in reports/evidence/
	$(MAKE) up-regions
	BIN=$(BIN) scripts/evidence.sh

PATRONI_PY ?= python3
LOCAL_SCENARIOS := tests/scenarios/test_ride_containers.py tests/scenarios/test_communication_containers.py \
	tests/scenarios/test_holds_containers.py tests/scenarios/test_integration_containers.py \
	tests/scenarios/test_replication_containers.py

local-up: ## Linux as root, no Docker: ledger cluster and services as processes (infra/local)
	$(PATRONI_PY) infra/local/cluster.py up
	BIN=$(BIN) infra/local/platform.sh up

local-down: ## Stop the local processes and remove their data
	infra/local/platform.sh down
	$(PATRONI_PY) infra/local/cluster.py down

test-local: ## Scenarios against the local processes, with the real two-sided network cut
	export PATRONI_PY=$(PATRONI_PY); . infra/local/scenario.env && $(BIN)/pytest -v -s -m "scenario and not load" $(LOCAL_SCENARIOS) \
		--deselect tests/scenarios/test_replication_containers.py::test_partition_minority_refuses_writes

up-regions: ## Start the platform plus the second region and the bridge (Zoom 6)
	$(REGIONS) up -d --build --wait

down-regions: ## Stop both regions and remove their volumes
	$(REGIONS) down -v

up: ## Build and start the whole platform in containers
	$(COMPOSE) up -d --build --wait

down: ## Stop the platform and remove its volumes
	$(COMPOSE) down -v

test-scenarios: ## Run the scenarios against the platform in containers (needs make up)
	$(BIN)/pytest -v -s -m "scenario and not load" tests/scenarios

test-load-scenarios: ## Zoom 5 in containers: R = S / (1 - U) through the gateway (minutes)
	$(BIN)/pytest -v -s -m "scenario and load" tests/scenarios

stats: ## Show the memory each container uses
	docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}"

rehearsal: ## Start the five-node Patroni group and run the quorum rehearsal
	$(REHEARSE) build
	$(REHEARSE) up -d --wait
	$(BIN)/pytest -v -m rehearsal tests/rehearsal

rehearsal-down: ## Stop the Patroni rehearsal and remove its volumes
	$(REHEARSE) down -v

report: ## Run the tests and write reports/tests.html
	$(BIN)/pytest -v --html=reports/tests.html --self-contained-html

clean: ## Remove the virtual environment, caches and reports
	rm -rf $(VENV) reports .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
