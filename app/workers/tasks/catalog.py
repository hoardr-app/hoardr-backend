import structlog

from app.workers.celery_app import celery_app

log = structlog.get_logger(__name__)


@celery_app.task(name="catalog.refresh_stale_items")
def refresh_stale_items() -> None:
    """Re-fetch catalog_items whose cached_at is older than CATALOG_CACHE_TTL_SECONDS
    from their provider (prices drift). Not built yet: needs providers' lookup()."""
    log.info("catalog_refresh_skipped", reason="not implemented")
