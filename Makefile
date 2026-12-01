# Common tasks. Run `make` to list them.
.DEFAULT_GOAL := help
SCRAPER_PY := scraper/.venv/bin/python
BACKEND_PY := backend/.venv/bin/python

.PHONY: help setup db scrape board analytics test lint

help: ## list the tasks
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  make %-10s %s\n", $$1, $$2}'

setup: ## create the virtual environments and install dependencies
	python3 -m venv scraper/.venv && scraper/.venv/bin/pip install -r scraper/requirements-dev.txt
	python3 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt
	test -f .env || cp .env.example .env

db: ## start Postgres in Docker
	docker compose up -d

scrape: ## run the full scraper once
	cd scraper && .venv/bin/python main.py

board: ## serve the board at http://localhost:8000
	backend/.venv/bin/uvicorn app:app --app-dir backend --port 8000 --reload

analytics: ## rebuild the dbt models behind the insights page
	cd analytics && DBT_PROFILES_DIR=. .venv/bin/dbt snapshot && DBT_PROFILES_DIR=. .venv/bin/dbt build

test: ## run the scraper tests
	cd scraper && .venv/bin/python -m pytest tests -q

lint: ## lint all Python code
	scraper/.venv/bin/ruff check .
