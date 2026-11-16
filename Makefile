# Uses `docker compose`; with Podman, run `make COMPOSE=podman-compose ...`.
COMPOSE ?= docker compose
RUN = uv run

.PHONY: up down services dev worker migrate revision check-migrations seed test lint fmt typecheck openapi

up:        ## full stack in containers (api on :8000)
	$(COMPOSE) up -d --build
down:
	$(COMPOSE) down
services:  ## only Postgres/Redis/S3, for running the API on the host
	$(COMPOSE) up -d postgres redis s3 mailpit
dev:       ## API on the host with reload (needs `make services` and a .env)
	$(RUN) uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
worker:
	$(RUN) celery -A app.workers.celery_app worker --loglevel=INFO

migrate:
	$(RUN) alembic upgrade head
revision:  ## make revision m="add wishlist"
	$(RUN) alembic revision --autogenerate -m "$(m)"
check-migrations:  ## fails if models and migrations disagree
	$(RUN) alembic check
seed:
	$(RUN) python -m scripts.seed_dev

test:
	$(RUN) pytest
lint:
	$(RUN) ruff check . && $(RUN) ruff format --check .
fmt:
	$(RUN) ruff check --fix . && $(RUN) ruff format .
typecheck:
	$(RUN) mypy app scripts
openapi:   ## writes openapi.json (what the app's codegen will consume)
	$(RUN) python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2))" > openapi.json
