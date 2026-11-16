# Plan: Scaffold the Hoardr FastAPI backend (`hoardr-backend/`)

## Context

The React Native app (`hoardr/`) is built through Phase C (trading) against a throwaway Node mock server. `hoardr/mock-server/openapi.yaml` (~90 operations) is declared the **contract** the real backend must implement so the app needs no code changes when it switches over (`hoardr/mock-server/README.md` → "How to retire this"). `hoardr-backend/` is an empty git repo (branch `main`, no commits).

Goal: stand up the backend described in `ARCHITECTURE.md` §6–§9 (FastAPI modular monolith, SQLAlchemy 2.0 async, Alembic, Celery + Redis, Postgres + PostGIS, S3-compatible storage), with:
- every layer wired up and working end-to-end,
- a **working Phase A slice**: auth, `/me`, collections, tag categories/values, items, item photos, catalog scan/search,
- every other domain module created as a stub (router registered, endpoints return 501).

Decisions made with the user: **skeleton + Phase A slice**, **uv + Python 3.13**.

Where `ARCHITECTURE.md` §7/§8 and `openapi.yaml` disagree (e.g. tag categories, single `trades` resource with `versions[]`, error codes), **the contract wins**. The architecture doc is a guide.

## Contract conventions the scaffold must implement (from openapi.yaml + mock `src/http.js`)

- Base path `/api/v1`. Bearer JWT auth. Each route's `operation_id` = the contract's `operationId`.
- **camelCase JSON**: one shared `ApiModel` base (`alias_generator=to_camel`, `populate_by_name=True`), and responses serialized by alias.
- **Error envelope** `{"error": {"code", "message", "details"}}` for everything. Validation failures are **400 `invalid_request`** (not FastAPI's 422), with per-field `details`. Other codes: `not_found`, `unauthorized`, `email_taken`, `invalid_credentials`, `invalid_refresh_token`, `invalid_id_token`, `collection_name_taken`, `name_taken`, `item_in_trade`, `no_catalog_match`, `id_conflict`, `not_implemented` (stubs). Override the generated OpenAPI so it lists `Error` responses instead of 422s.
- **Client-generated UUIDs on creates** (collections, items, tag categories, tag values): if the id is new, create it (201). If the same user already owns it, return the existing row (200). If someone else owns it, return 409 `id_conflict`. One shared helper for all four.
- **Visibility**: anyone can read the owner's own resources and other users' public collections. Others get 404 for private collections and see only approved photos. Every write is owner-only, and a non-owner gets 404 (IDOR: ARCHITECTURE §10).
- **Cursor pagination** `{data, nextCursor}` with `limit` 1–50 (default 20), using a keyset cursor (base64url of `createdAt`+`id`). Built in `core/` now; Phase A lists aren't paginated, so Phase B is the first user.
- IDs are UUIDs, serialized as strings. Timestamps are `timestamptz`, serialized as ISO-8601.

## Repository layout

```
hoardr-backend/
  pyproject.toml  uv.lock  .python-version  Makefile  README.md
  .env.example  .gitignore  .dockerignore  Dockerfile  docker-compose.yml
  .github/workflows/ci.yml
  alembic.ini
  alembic/            env.py (async), versions/0001_initial.py
  app/
    main.py           app factory: routers under /api/v1, exception handlers, middleware, /health
    core/
      config.py       pydantic-settings Settings (DB, Redis, S3, JWT, OAuth client ids, providers)
      errors.py       AppError(code, message, status, details) + handlers (incl. 400 validation remap)
      schemas.py      ApiModel base, Page[T], DataList[T]
      pagination.py   keyset cursor encode/decode + paginate helper
      security.py     argon2 hashing (pwdlib), JWT encode/decode (PyJWT), refresh token gen/hash
      deps.py         get_db, get_current_user, get_redis, get_storage
      idempotency.py  resolve_client_id helper
      storage.py      S3 client (boto3): presign_put, presign_get/public URL, head_object, delete
      logging.py      structlog JSON + request-id middleware
      openapi.py      custom OpenAPI (drop 422, attach Error responses)
    db/
      base.py         DeclarativeBase, naming convention, UUID PK + timestamp mixins
      session.py      async engine + async_sessionmaker
    modules/
      auth/           router, service, schemas, models (RefreshToken, UserIdentity), oauth.py (Google/Apple verifiers)
      users/          /me GET/PATCH implemented; avatar + /users/* stubbed; User model
      collection/     collections, tag categories/values, items, item photos, stats
      catalog/        router, service, models (CatalogItem, CatalogBarcode), providers/ (base, local, upcitemdb, igdb)
      wishlist/ matching/ trades/ trust_safety/ social/ notifications/ badges/   ← stubs
    workers/
      celery_app.py   Celery app + beat schedule (placeholder entries)
      tasks/photos.py moderate_photo (pluggable ModerationProvider; dev = auto-approve after countdown)
      tasks/catalog.py refresh_catalog_item (stub)
  scripts/seed_dev.py demo user + catalog entries (ported from mock-server/src/data/catalogSeed.js) so the demo barcodes work
  tests/
    conftest.py       test DB (alembic upgrade once per session; each test in a rolled-back transaction), httpx AsyncClient, auth helpers, fake storage/OAuth verifiers
    unit/  integration/  contract/
```

Each module has the same files: `router.py`, `service.py`, `schemas.py`, and `models.py` where it owns tables. Routers stay thin; services hold the business rules and raise `AppError`.

## Data model (Alembic `0001_initial`)

The migration enables the `postgis` and `pg_trgm` extensions, then creates:

| Table | Key columns / constraints |
|---|---|
| `users` | id, email (unique on `lower(email)`), password_hash nullable, display_name, avatar_key, avatar_moderation_status, bio, trust_score, location `geography(Point)` nullable (GiST index), created_at |
| `user_identities` | user_id, provider (`google`/`apple`), subject; unique(provider, subject) |
| `refresh_tokens` | id, user_id, token_hash (unique), family_id, expires_at, revoked_at, replaced_by_id |
| `collections` | id, user_id, name, visibility, is_tradeable, item_kind, layout_json, created_at; unique(user_id, lower(name)); check NOT (private AND tradeable) |
| `tag_categories` | id, collection_id, name, created_at; unique(collection_id, lower(name)) |
| `tag_values` | id, category_id, label, position; unique(category_id, lower(label)) |
| `items` | id, collection_id, catalog_item_id FK nullable, title, notes, condition_grade enum nullable, estimated_value numeric, is_open_to_trade, active_trade_id uuid nullable (FK added with the trades table in Phase C), created_at, updated_at; GIN tsvector on title/notes; partial index where is_open_to_trade; GIN trigram on title (needed for Phase C matching) |
| `item_tags` | item_id, category_id, value_id; PK(item_id, category_id) |
| `item_photos` | id, item_id, s3_key, moderation_status, is_ownership_proof, created_at |
| `catalog_items` | id, source enum, external_id, name, image_url, estimated_value, metadata_json, cached_at; unique(source, external_id); GIN trigram on name |
| `catalog_barcodes` | barcode PK, catalog_item_id |

Physical items need a condition grade. That rule depends on another row (the collection), so services enforce it, along with these business rules: changing a collection to private or untradeable takes its items off trade; a locked item (`active_trade_id` set) can't be changed (409 `item_in_trade`); moving an item clears its tags; tag value positions are renumbered after a delete or reorder.

## Phase A endpoints (implemented)

- **auth**:
  - `signup` (201, 409 `email_taken`), `login`, `refreshToken` (rotates the token; reusing a revoked token revokes its whole family), `oauthSignIn`.
  - OAuth checks Google ID tokens with `google-auth` against `GOOGLE_CLIENT_IDS`, and Apple ID tokens with PyJWT's `PyJWKClient` against Apple's JWKS and `APPLE_AUDIENCES`. The first sign-in creates the user.
  - Access JWT lasts about 15 minutes. Refresh token is opaque, about 30 days, and stored as a SHA-256 hash.
- **users**: `getMe`, `updateMe`.
- **collection**:
  - collections: `listMyCollections`, `createCollection`, `getCollection`, `updateCollection`, `deleteCollection`, `getCollectionStats`. `itemCount`, `totalEstimatedValue` and `coverPhotoUrl` come from aggregate subqueries. `completionPercent` is null.
  - tags: `listTagCategories`, `createTagCategory`, `renameTagCategory`, `deleteTagCategory`, `createTagValue`, `reorderTagValues`, `renameTagValue`, `deleteTagValue`.
  - items: `listItems`, `createItem`, `getItem`, `updateItem`, `deleteItem`.
  - photos: `createPhotoUploadTicket`, `attachPhoto`, `deletePhoto`.
    - **Photo flow**: the ticket is a presigned S3 PUT for key `items/{itemId}/{uuid}.jpg` (content type `image/jpeg`, expires in about 15 minutes).
    - On attach, check that the key has that item's prefix and exists (`head_object`), otherwise 400. Then insert the photo as `pending` and enqueue `moderate_photo`.
    - Photo URLs are built from `S3_PUBLIC_BASE_URL` (in production that's the CDN).
- **catalog**:
  - `scanBarcode` order: look up `catalog_barcodes`, then the Redis cache, then each configured provider's `by_barcode`. Normalize the result, upsert it into `catalog_items`, cache it with a TTL. No match is 404 `no_catalog_match`.
  - `searchCatalog`: `q` needs at least 2 characters. Match on `ILIKE %q%` or `similarity(name, q) >= 0.3`, best first, at most 20 results.
  - `CatalogProvider` protocol: `search`, `lookup`, `by_barcode`. Providers: `LocalProvider` (DB), `UPCItemDBProvider` (httpx, enabled by config), and `IGDBProvider` (a skeleton that is turned off unless Twitch credentials are set).

## Stubbed modules

`users` (avatar, `/users/*`, follow), `social` (feed, posts, comments, reactions), `notifications` (+ devices), `wishlist`, `matching`, `trades`, `trust_safety` (reports, blocks) and `badges` each register their contract paths with the correct `operation_id`. Every stub raises `AppError("not_implemented", 501)`. Request/response schemas get filled in when each module is implemented.

## Infra / tooling

- **Dependencies (uv)**:
  - runtime: fastapi, uvicorn[standard], gunicorn, pydantic-settings, sqlalchemy[asyncio], asyncpg, alembic, geoalchemy2, celery[redis], redis, boto3, httpx, pyjwt[crypto], pwdlib[argon2], google-auth, structlog, sentry-sdk (on only when `SENTRY_DSN` is set).
  - dev: pytest, pytest-asyncio, ruff, mypy, pyyaml, boto3-stubs[s3], celery-types.
  - `passlib` is replaced with `pwdlib` because passlib is unmaintained. It still uses argon2, per §6.1.
- **docker-compose.yml** (dev, §9.1):
  - services: `postgres` (postgis/postgis:17-3.5), `redis:7`, `minio` (S3 stand-in) + a one-shot `createbuckets`, `mailpit` (the maintained successor to Mailhog), `api` (uvicorn --reload on :8000), `worker`, `beat`.
  - `S3_PUBLIC_BASE_URL` / presign endpoint can be configured, so the Android emulator can use `10.0.2.2`.
- **Dockerfile**: multi-stage build, uv sync `--frozen --no-dev`, non-root user, runs gunicorn with uvicorn workers.
- **Makefile**: `up`, `down`, `migrate`, `revision`, `seed`, `test`, `lint`, `typecheck`, `fmt`, `openapi` (dumps `/openapi.json`).
- **CI** (`.github/workflows/ci.yml`), following §9.3:
  - ruff → mypy → `alembic upgrade head` + `alembic check` (catches schema drift) → pytest.
  - postgis + redis run as service containers. S3 is faked in tests.
  - Image build/deploy and Terraform are out of scope for this scaffold.
- Migrations run explicitly (`make migrate`). The app never migrates when it starts.

## Tests

- **unit**: security (hashing, JWT, refresh rotation), cursor encoding, idempotency helper, catalog normalization, error handler shape.
- **integration** (httpx against the app with a real Postgres):
  - every Phase A endpoint's happy path, plus the contract's error codes;
  - client-id replay returns 200, and another user's id returns 409;
  - IDOR coverage: user B gets 404 on user A's private collection, items and tag writes;
  - visibility: others see only approved photos;
  - `item_in_trade` locks (set `active_trade_id` directly);
  - 400 for validation errors, never 422.
  - Fakes replace OAuth token verification and S3.
- **contract** (`tests/contract/test_openapi_contract.py`):
  - loads `../hoardr/mock-server/openapi.yaml` (path overridable with `HOARDR_CONTRACT_PATH`; skipped if the file is missing);
  - checks that every contract `operationId` exists in the app's OpenAPI with the same method and path;
  - for implemented operations, checks that each response schema's required properties and field names (camelCase) match.
  - This is the drift guard from §10, and it shows which stubbed operations are still left to build.

## Verification

1. `make up && make migrate && make seed`, then `curl localhost:8000/health`.
2. `make lint typecheck test`: all pass, including the contract test.
3. Manual run with curl:
   - signup → create a collection (repeat with the same `id` to get 200) → create an item → `upload-url` → `curl -X PUT` a JPEG to the presigned MinIO URL → `attachPhoto` (`pending`) → after the worker runs, `getItem` shows the photo `approved`;
   - `scanBarcode` with `0045496590741` returns Zelda TotK;
   - `searchCatalog?q=zeld` returns results;
   - a stubbed route, e.g. `GET /api/v1/feed`, returns 501 with the error envelope.
4. Optional end-to-end with the app: run it with `API_BASE_URL=http://10.0.2.2:8000/api/v1` (Android emulator) and go through signup → collection → scan → add item with photo. Leave `hoardr/` itself unchanged; repointing codegen and retiring the mock is a separate step after Phases B/C exist.

Out of scope: Terraform, deploy pipelines, real moderation/IGDB credentials, Phase B/C business logic, and git commits (only if asked).
