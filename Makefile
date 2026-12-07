# Distributed payments: developer commands. Run `make help` to list them.
PYTHON ?= python3.13
VENV   ?= .venv
BIN    := $(VENV)/bin

.DEFAULT_GOAL := help
.PHONY: help install lint format test test-unit test-memory report clean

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

test-unit: ## Run the local rules only (state machine, double entry)
	$(BIN)/pytest -v tests/unit

test-memory: ## Run the scenarios with all services in one process
	$(BIN)/pytest -v tests/memory

report: ## Run the tests and write reports/tests.html
	$(BIN)/pytest -v --html=reports/tests.html --self-contained-html

clean: ## Remove the virtual environment, caches and reports
	rm -rf $(VENV) reports .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
