import asyncio

import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.modules.trades import service as trades_service
from app.workers.celery_app import celery_app

# Every model must be registered before the ORM is used in the worker.
from app.db import models  # noqa: F401  # isort: skip

log = structlog.get_logger(__name__)


async def _sweep() -> list[str]:
    # Its own engine: Celery tasks are sync, so each run gets a fresh event loop, and an
    # async engine's pooled connections can't outlive the loop they were opened on.
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            notes = await trades_service.expire_stale(session)
            ids = [str(n.id) for n in notes]
            await session.commit()
            return ids
    finally:
        await engine.dispose()


@celery_app.task(name="trades.expire_stale", autoretry_for=(Exception,), retry_backoff=True)
def expire_stale_trades() -> int:
    """Offers nobody answered within 14 days expire (closedReason timed_out). The API also
    expires a user's own before each of their trade requests; this keeps the rest honest
    and sends the notifications for people who haven't opened the app. Returns how many
    notifications it created."""
    from app.workers.tasks.push import send_notification_push

    ids = asyncio.run(_sweep())
    for notification_id in ids:
        send_notification_push.delay(notification_id)
    log.info("trades_expired", notifications=len(ids))
    return len(ids)
