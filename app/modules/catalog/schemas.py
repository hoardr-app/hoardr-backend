import uuid
from typing import Any

from app.core.schemas import ApiModel
from app.modules.catalog.models import CatalogSource


class CatalogItem(ApiModel):
    id: uuid.UUID
    source: CatalogSource
    name: str
    image_url: str | None
    estimated_value: float | None
    metadata: dict[str, Any]


class CatalogItemList(ApiModel):
    data: list[CatalogItem]


class ScanRequest(ApiModel):
    barcode: str
