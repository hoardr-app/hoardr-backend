from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession, RedisDep
from app.modules.catalog import schemas, service
from app.modules.catalog.providers import CatalogProvider, build_providers

router = APIRouter(prefix="/catalog", tags=["catalog"])


@lru_cache
def get_providers() -> list[CatalogProvider]:
    return build_providers(get_settings())


@router.post("/scan", operation_id="scanBarcode", response_model=schemas.CatalogItem)
async def scan_barcode(
    body: schemas.ScanRequest,
    _: CurrentUser,
    session: DbSession,
    redis: RedisDep,
    providers: Annotated[list[CatalogProvider], Depends(get_providers)],
) -> schemas.CatalogItem:
    item = await service.scan(session, redis, providers, body.barcode)
    return service.catalog_item_out(item)


@router.get("/search", operation_id="searchCatalog", response_model=schemas.CatalogItemList)
async def search_catalog(
    q: Annotated[str, Query(min_length=2)], _: CurrentUser, session: DbSession
) -> schemas.CatalogItemList:
    items = await service.search(session, q.strip())
    return schemas.CatalogItemList(data=[service.catalog_item_out(i) for i in items])
