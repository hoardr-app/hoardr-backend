# syntax=docker/dockerfile:1
FROM docker.io/library/python:3.13-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY . .

FROM docker.io/library/python:3.13-slim-bookworm AS runtime
RUN useradd --create-home --uid 10001 hoardr
WORKDIR /app
COPY --from=build --chown=hoardr:hoardr /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER hoardr
EXPOSE 8000
# Migrations are a separate deploy step (`alembic upgrade head`), never run on boot.
CMD ["gunicorn", "app.main:app", "-k", "uvicorn.workers.UvicornWorker", "-b", "0.0.0.0:8000", "-w", "4"]
