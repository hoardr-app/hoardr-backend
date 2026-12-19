"""All slow or bursty work runs here, never in the request cycle (ARCHITECTURE.md §6.1)."""

from celery import Celery
from celery.schedules import crontab

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "hoardr",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=[
        "app.workers.tasks.photos",
        "app.workers.tasks.catalog",
        "app.workers.tasks.push",
        "app.workers.tasks.trades",
    ],
)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    beat_schedule={
        "refresh-stale-catalog-items": {
            "task": "catalog.refresh_stale_items",
            "schedule": crontab(hour=3, minute=0),
        },
        "expire-stale-trade-offers": {
            "task": "trades.expire_stale",
            "schedule": crontab(minute=7),
        },
        # v2: trade-chain detection (§6.3).
    },
)
