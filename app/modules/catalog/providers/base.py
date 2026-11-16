"""The common interface every third-party catalog source implements (ARCHITECTURE.md
§6.2). Results are normalized into `catalog_items`, so the rest of the app never
cares which API an entry came from."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from app.modules.catalog.models import CatalogSource


@dataclass(frozen=True)
class ProviderResult:
    source: CatalogSource
    external_id: str
    name: str
    image_url: str | None = None
    estimated_value: Decimal | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    barcodes: tuple[str, ...] = ()


class CatalogProvider(Protocol):
    name: str

    async def search(self, query: str) -> list[ProviderResult]: ...
    async def lookup(self, external_id: str) -> ProviderResult | None: ...
    async def by_barcode(self, gtin13: str) -> ProviderResult | None: ...
