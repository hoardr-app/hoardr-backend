"""Generic UPC/EAN lookup — the fallback for toys, figurines and retro tech that no
specialty API covers. The trial endpoint needs no key but is heavily rate-limited
(results are cached in catalog_items + Redis, so each barcode is fetched once)."""

from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import structlog

from app.modules.catalog.models import CatalogSource
from app.modules.catalog.providers.base import ProviderResult

log = structlog.get_logger(__name__)


class UPCItemDBProvider:
    name = "upcitemdb"

    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=5.0)

    async def search(self, query: str) -> list[ProviderResult]:
        return []  # lookup-only API

    async def lookup(self, external_id: str) -> ProviderResult | None:
        return await self.by_barcode(external_id)

    async def by_barcode(self, gtin13: str) -> ProviderResult | None:
        try:
            response = await self._client.get(f"{self._base_url}/lookup", params={"upc": gtin13})
        except httpx.HTTPError as exc:
            log.warning("upcitemdb_unreachable", error=str(exc))
            return None
        if response.status_code != 200:
            # 404 = unknown code; 429 = rate-limited. Either way: no match right now.
            log.info("upcitemdb_miss", status=response.status_code, barcode=gtin13)
            return None
        items = response.json().get("items") or []
        return self._normalize(items[0], gtin13) if items else None

    @staticmethod
    def _normalize(raw: dict[str, Any], gtin13: str) -> ProviderResult:
        price = raw.get("lowest_recorded_price")
        try:
            value = Decimal(str(price)) if price else None
        except InvalidOperation:
            value = None
        images = raw.get("images") or []
        metadata = {k: raw[k] for k in ("brand", "category", "model") if raw.get(k)}
        return ProviderResult(
            source=CatalogSource.upc,
            external_id=str(raw.get("ean") or gtin13),
            name=str(raw.get("title") or gtin13),
            image_url=images[0] if images else None,
            estimated_value=value,
            metadata=metadata,
            barcodes=(gtin13,),
        )
