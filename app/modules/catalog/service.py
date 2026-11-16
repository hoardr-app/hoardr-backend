"""Barcode scan and catalog search over Hoardr's normalized `catalog_items` cache.

A scan checks our own barcode index first, then each configured provider in
order; hits are normalized and stored, so every later scan of that code (by any
user) is a local lookup. Misses are remembered in Redis for a day so a
rate-limited provider isn't asked again on every rescan.
"""

import contextlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import case, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.modules.catalog import schemas
from app.modules.catalog.models import CatalogBarcode, CatalogItem
from app.modules.catalog.providers import CatalogProvider, ProviderResult

log = structlog.get_logger(__name__)

SEARCH_LIMIT = 20
SEARCH_THRESHOLD = 0.3
MISS_TTL_SECONDS = 24 * 3600
_DIGITS = re.compile(r"^\d{8,14}$")


def no_match() -> AppError:
    return AppError("no_catalog_match", "No catalog entry found for this barcode", 404)


def normalize_barcode(raw: str) -> str | None:
    """Scanners report UPC-A as 12 digits; the catalog is keyed by GTIN-13 (UPC-A with a
    leading 0). Returns None for anything that isn't a plausible GTIN."""
    code = raw.strip()
    if not _DIGITS.match(code):
        return None
    return f"0{code}" if len(code) == 12 else code


def catalog_item_out(item: CatalogItem) -> schemas.CatalogItem:
    return schemas.CatalogItem(
        id=item.id,
        source=item.source,
        name=item.name,
        image_url=item.image_url,
        estimated_value=None if item.estimated_value is None else float(item.estimated_value),
        metadata=item.metadata_json or {},
    )


async def upsert_result(session: AsyncSession, result: ProviderResult) -> CatalogItem:
    """Stores a provider result in catalog_items (refreshing it if already cached) and
    indexes its barcodes."""
    values = {
        "source": result.source,
        "external_id": result.external_id,
        "name": result.name,
        "image_url": result.image_url,
        "estimated_value": result.estimated_value,
        "metadata_json": result.metadata,
        "cached_at": datetime.now(UTC),
    }
    stmt = (
        insert(CatalogItem)
        .values(**values)
        .on_conflict_do_update(index_elements=["source", "external_id"], set_=values)
        .returning(CatalogItem.id)
    )
    item_id = (await session.execute(stmt)).scalar_one()
    for barcode in result.barcodes:
        await session.execute(
            insert(CatalogBarcode)
            .values(barcode=barcode, catalog_item_id=item_id)
            .on_conflict_do_nothing()
        )
    item = await session.get(CatalogItem, item_id, populate_existing=True)
    assert item is not None
    return item


async def _cached_miss(redis: Redis, key: str) -> bool:
    try:
        return bool(await redis.exists(key))
    except RedisError:
        return False  # the cache is an optimization, never a dependency


async def scan(
    session: AsyncSession, redis: Redis, providers: Sequence[CatalogProvider], raw_barcode: str
) -> CatalogItem:
    gtin = normalize_barcode(raw_barcode)
    if gtin is None:
        raise no_match()
    stmt = (
        select(CatalogItem)
        .join(CatalogBarcode, CatalogBarcode.catalog_item_id == CatalogItem.id)
        .where(CatalogBarcode.barcode == gtin)
    )
    item = (await session.execute(stmt)).scalar_one_or_none()
    if item is not None:
        return item

    miss_key = f"catalog:miss:{gtin}"
    if await _cached_miss(redis, miss_key):
        raise no_match()
    for provider in providers:
        result = await provider.by_barcode(gtin)
        if result is not None:
            if gtin not in result.barcodes:
                result = ProviderResult(**{**result.__dict__, "barcodes": (*result.barcodes, gtin)})
            item = await upsert_result(session, result)
            await session.commit()
            log.info("catalog_scan_enriched", provider=provider.name, barcode=gtin)
            return item
    with contextlib.suppress(RedisError):
        await redis.set(miss_key, "1", ex=MISS_TTL_SECONDS)
    raise no_match()


async def search(session: AsyncSession, query: str) -> Sequence[CatalogItem]:
    """Entries whose name contains the query, or is trigram-similar to it (≥ 0.3), best
    first. Case- and accent-insensitive."""
    name = func.lower(func.unaccent(CatalogItem.name))
    needle = func.lower(func.unaccent(literal(query)))
    score = case(
        (func.strpos(name, needle) > 0, literal(1.0)),
        else_=func.similarity(name, needle),
    )
    stmt = (
        select(CatalogItem)
        .where(score >= SEARCH_THRESHOLD)
        .order_by(score.desc(), CatalogItem.name)
        .limit(SEARCH_LIMIT)
    )
    return (await session.execute(stmt)).scalars().all()
