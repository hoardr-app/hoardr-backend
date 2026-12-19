"""Test harness.

- A separate `<db>_test` database, migrated with Alembic once per run (so tests also
  exercise the migrations).
- Each test runs in one outer transaction that's rolled back afterwards; the app's
  commits become savepoints (join_transaction_mode="create_savepoint").
- Object storage, OAuth verification, catalog providers and Celery dispatch are
  replaced with in-memory fakes. Redis is real (db 15).
"""

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.engine import make_url

_base_url = make_url(
    os.environ.get("DATABASE_URL", "postgresql+asyncpg://hoardr:hoardr@localhost:5432/hoardr")
)
TEST_DB = f"{_base_url.database}_test"
os.environ["DATABASE_URL"] = _base_url.set(database=TEST_DB).render_as_string(hide_password=False)
os.environ["REDIS_URL"] = (
    os.environ.get("REDIS_URL", "redis://localhost:6379/0").rsplit("/", 1)[0] + "/15"
)
os.environ["ENVIRONMENT"] = "test"

import psycopg  # noqa: E402
import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from app.core.redis import get_redis  # noqa: E402
from app.core.storage import get_storage  # noqa: E402
from app.db.session import get_session  # noqa: E402
from app.main import app  # noqa: E402
from app.modules.auth.models import OAuthProvider  # noqa: E402
from app.modules.auth.oauth import VerifiedIdentity, get_id_token_verifier  # noqa: E402
from app.modules.catalog.providers.base import ProviderResult  # noqa: E402
from app.modules.catalog.router import get_providers  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _database() -> None:
    admin = _base_url.set(drivername="postgresql", database="postgres")
    with psycopg.connect(admin.render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], check=True, env=os.environ.copy()
    )


@pytest.fixture
async def session(_database: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(os.environ["DATABASE_URL"])
    async with engine.connect() as conn:
        trans = await conn.begin()
        s = AsyncSession(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield s
        finally:
            await s.close()
            await trans.rollback()
    await engine.dispose()


# ---- fakes ----


class FakeStorage:
    def __init__(self) -> None:
        self.objects: set[str] = set()

    async def presign_put(self, key: str, content_type: str) -> tuple[str, datetime]:
        return f"https://s3.test/{key}?sig=fake", datetime.now(UTC) + timedelta(minutes=15)

    async def exists(self, key: str) -> bool:
        return key in self.objects

    async def delete(self, key: str) -> None:
        self.objects.discard(key)

    def public_url(self, key: str) -> str:
        return f"https://cdn.test/{key}"


class FakeVerifier:
    """Tokens look like "sub|email|verified" — anything else is rejected."""

    async def verify(self, provider: OAuthProvider, token: str) -> VerifiedIdentity:
        from app.core.errors import unauthorized

        parts = token.split("|")
        if len(parts) != 3:
            raise unauthorized("invalid_id_token", "Identity token is missing or invalid")
        sub, email, verified = parts
        return VerifiedIdentity(sub, email or None, verified == "true", None)


@dataclass
class FakeProvider:
    name: str = "fake"
    results: dict[str, ProviderResult] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    async def search(self, query: str) -> list[ProviderResult]:
        return []

    async def lookup(self, external_id: str) -> ProviderResult | None:
        return None

    async def by_barcode(self, gtin13: str) -> ProviderResult | None:
        self.calls.append(gtin13)
        return self.results.get(gtin13)


@dataclass
class Dispatched:
    moderated: list[uuid.UUID] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    pushed: list[uuid.UUID] = field(default_factory=list)
    post_photos: list[uuid.UUID] = field(default_factory=list)
    avatars: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    trade_proofs: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def dispatched(monkeypatch: pytest.MonkeyPatch) -> Dispatched:
    d = Dispatched()
    import app.modules.collection.router as collection_router

    monkeypatch.setattr(collection_router, "moderate_photo_later", d.moderated.append)
    monkeypatch.setattr(collection_router, "delete_objects_later", d.deleted.extend)
    import app.modules.social.router as social_router
    import app.modules.users.router as users_router

    monkeypatch.setattr(social_router, "moderate_post_photo_later", d.post_photos.append)
    monkeypatch.setattr(social_router, "delete_objects_later", d.deleted.extend)
    monkeypatch.setattr(social_router, "push_later", d.pushed.append)
    monkeypatch.setattr(users_router, "push_later", d.pushed.append)

    import app.modules.trades.router as trades_router

    monkeypatch.setattr(trades_router, "push_later", d.pushed.append)
    monkeypatch.setattr(
        trades_router, "moderate_trade_proof_later", lambda t, u: d.trade_proofs.append((t, u))
    )
    monkeypatch.setattr(
        users_router, "moderate_avatar_later", lambda uid, key: d.avatars.append((uid, key))
    )
    monkeypatch.setattr(users_router, "delete_objects_later", d.deleted.extend)
    return d


@pytest.fixture
async def client(
    session: AsyncSession, storage: FakeStorage, provider: FakeProvider, dispatched: Dispatched
) -> AsyncIterator[AsyncClient]:
    async def _session() -> AsyncIterator[AsyncSession]:
        yield session

    redis = get_redis()
    await redis.flushdb()
    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_id_token_verifier] = lambda: FakeVerifier()
    app.dependency_overrides[get_providers] = lambda: [provider]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1") as c:
        yield c
    app.dependency_overrides.clear()


# ---- helpers ----


@dataclass
class Account:
    id: str
    token: str
    refresh_token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


async def signup(client: AsyncClient, email: str | None = None) -> Account:
    email = email or f"u{uuid.uuid4().hex[:8]}@test.dev"
    r = await client.post(
        "/auth/signup", json={"email": email, "password": "password123", "displayName": "Tester"}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    return Account(body["user"]["id"], body["accessToken"], body["refreshToken"])


@pytest.fixture
async def alice(client: AsyncClient) -> Account:
    return await signup(client)


@pytest.fixture
async def bob(client: AsyncClient) -> Account:
    return await signup(client)


async def make_collection(client: AsyncClient, who: Account, **body: Any) -> dict[str, Any]:
    body.setdefault("name", f"Shelf {uuid.uuid4().hex[:6]}")
    r = await client.post("/collections", json=body, headers=who.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def make_item(
    client: AsyncClient, who: Account, collection_id: str, **body: Any
) -> dict[str, Any]:
    body.setdefault("title", "Thing")
    body.setdefault("conditionGrade", "mint")
    r = await client.post(f"/collections/{collection_id}/items", json=body, headers=who.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def lock_item(session: AsyncSession, item_id: str, owner_id: str) -> uuid.UUID:
    """Locks an item the way an accepted trade does, without the API: a bare accepted trade
    between the owner and a throwaway user. (It has no versions, so don't fetch it.)"""
    from sqlalchemy import update

    from app.modules.collection.models import Item
    from app.modules.trades.models import Trade, TradeStatus
    from app.modules.users.models import User

    other = User(email=f"{uuid.uuid4().hex}@lock.test", display_name="Locker")
    session.add(other)
    await session.flush()
    trade = Trade(
        proposer_id=uuid.UUID(owner_id), recipient_id=other.id, status=TradeStatus.accepted
    )
    session.add(trade)
    await session.flush()
    await session.execute(
        update(Item).where(Item.id == uuid.UUID(item_id)).values(active_trade_id=trade.id)
    )
    return trade.id


def assert_error(r: Any, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code, body
    return dict(body["error"])


@pytest.fixture(autouse=True)
def _reset_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()
