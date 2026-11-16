"""Client-generated ids on creates (offline-first app, see openapi.yaml `CreateItemRequest.id`).

The app retries creates after a lost response, so repeating a create with an id
the caller already owns must return the original (200) instead of a duplicate.
An id owned by someone else is a 409 `id_conflict`.
"""

import uuid
from collections.abc import Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import conflict
from app.db.base import Base


async def find_replay[M: Base](
    session: AsyncSession,
    model: type[M],
    client_id: uuid.UUID | None,
    is_own: Callable[[M], bool],
) -> M | None:
    """Returns the existing row for a replayed create, or None if this is a fresh create."""
    if client_id is None:
        return None
    existing = await session.get(model, client_id)
    if existing is None:
        return None
    if is_own(existing):
        return existing
    raise conflict("id_conflict", "This id is already in use")
