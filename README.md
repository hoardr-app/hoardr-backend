# Hoardr backend

FastAPI modular monolith for the Hoardr app — see `../ARCHITECTURE.md` §6–§10.

The API contract is **`../hoardr/mock-server/openapi.yaml`**: the mobile app's TypeScript
client is generated from it, so this backend implements the same paths, operationIds,
camelCase field names and *schema names* (the app references `components["schemas"]["Item"]`
etc.). `tests/contract/` fails on drift.

**Status:** Phase A is implemented — auth (password + Google/Apple), `/me`, collections,
tag categories/values, items, item photos, catalog scan/search (30 of 81 contract
operations). Every other operation is registered and answers `501 not_implemented`
(`app/core/stubs.py`); the contract test prints current coverage.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Docker (or Podman: `make COMPOSE=podman-compose …`).

```bash
uv sync
cp .env.example .env
make up            # postgres+postgis, redis, S3 (SeaweedFS), mailpit, api :8000, worker, beat
make migrate seed  # schema + media bucket + demo user + demo catalog
curl localhost:8000/health
open http://localhost:8000/docs
```

Demo login: `demo@hoardr.app` / `password123`. Scannable barcodes: `0045496590741`,
`5702017415498`, `0820650850813`, `0045557340018` (same as the mock server).

Running the API on the host instead: `make services`, then `make dev` and `make worker`.

Pointing the app at it: `API_BASE_URL=http://10.0.2.2:8000/api/v1` (Android emulator) or
`http://localhost:8000/api/v1` (iOS simulator). Uploads go straight to S3 via pre-signed
URLs signed for `S3_PRESIGN_ENDPOINT_URL` — set it to `http://10.0.2.2:9000` for the
emulator (or your LAN IP for a device), and `S3_PUBLIC_BASE_URL` to match.

## Checks

```bash
make lint typecheck test   # ruff, mypy --strict, pytest (needs postgres + redis running)
make check-migrations      # models vs. migrations (also in CI)
make openapi               # writes openapi.json — what the app's codegen will consume
```

Tests create and migrate a separate `<db>_test` database; each test runs in a rolled-back
transaction. S3, OAuth token verification, catalog providers and Celery dispatch are faked.

## Layout

```
app/
  core/       config, error envelope, ApiModel (camelCase), auth deps, storage, pagination,
              client-id idempotency, OpenAPI shaping, stub helper
  db/         declarative base, async session, model registry (for Alembic)
  modules/    one package per domain: router (thin) → service (rules) → schemas / models
    auth users collection catalog          ← implemented
    social notifications wishlist matching trades   ← implemented
    trust_safety badges                              ← stubs
  workers/    Celery app, tasks (photo moderation, S3 cleanup, catalog refresh), dispatch
alembic/      migrations — every schema change ships as one (`make revision m="…"`)
scripts/      seed_dev.py
tests/        unit/, integration/, contract/
```

## Conventions (all from the contract)

- **Errors** are always `{"error": {"code", "message", "details"}}`. Validation failures are
  `400 invalid_request` with per-field details — never 422. Raise `AppError` (helpers in
  `app/core/errors.py`).
- **Visibility:** read your own resources or other users' public ones; writes are
  owner-only; anything you can't see is a 404 (not 403), and malformed ids in paths are 404s.
  Other users only see approved photos and never `activeTradeId`.
- **Client-generated ids** on creates (`app/core/idempotency.py`): new id → 201, replay by
  the owner → 200 with the original, someone else's id → 409 `id_conflict`.
- **Pagination:** `{data, nextCursor}`, keyset cursors over `(created_at, id)`
  (`app/core/pagination.py`) — ready for the feed/notification endpoints.
- **Locked items:** `items.active_trade_id` set ⇒ no delete/move/take-off-trade, and the
  collection can't go private/untradeable/deleted (409 `item_in_trade`). Accepting a trade
  sets it; cancelling or completing the trade clears it (completing also deletes the items).
- **Slow work** (moderation, S3 deletes, push fan-out) goes through
  `app/workers/dispatch.py` after the transaction commits.

## Implementing a stubbed module

1. Add models + `make revision m="…"`, review the migration.
2. Write schemas named exactly as in `openapi.yaml`, a service, and real routes with the
   same `operation_id`s; delete the matching `add_stubs` entries.
3. `make test` — the contract test now checks that operation's shapes too.

## Deviations and notes

- **S3 in dev is SeaweedFS**, not MinIO: MinIO no longer publishes container images. It's
  mapped to `localhost:9000`, and the bucket is created by `make seed`.
- **pwdlib** (argon2) instead of passlib, which is unmaintained.
- Creating a private collection without `isTradeable` defaults it to untradeable rather
  than rejecting the request (the mock returns 400).
- OAuth sign-in links to an existing account only when the provider marks the email
  verified; otherwise the new account gets a placeholder address.
- Catalog: our own barcode index first, then providers (`CATALOG_PROVIDERS`, UPCItemDB by
  default); hits are stored in `catalog_items`, misses are remembered in Redis for a day.
  IGDB is a skeleton until credentials are configured.
- `openapi.yaml` has unquoted `?` in flow mappings, which strict YAML parsers (PyYAML)
  reject; the contract test uses ruamel.yaml. Quoting those descriptions would fix it.
- Moderation auto-approves after `MODERATION_DEV_DELAY_SECONDS`; wire a real provider into
  `app/workers/tasks/photos.py`.
