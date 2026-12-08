import uuid
from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schemas import ApiModel
from app.modules.catalog.schemas import CatalogItem
from app.modules.wishlist.models import WishlistPriority

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class WishlistEntry(ApiModel):
    id: uuid.UUID
    catalog_item_id: uuid.UUID | None
    catalog_item: CatalogItem | None
    title: str
    priority: WishlistPriority
    notes: str | None
    match_count: int
    created_at: datetime


class WishlistEntryList(ApiModel):
    data: list[WishlistEntry]


class CreateWishlistEntryRequest(ApiModel):
    """Exactly one of catalogItemId / title."""

    id: uuid.UUID | None = None
    catalog_item_id: uuid.UUID | None = None
    title: Title | None = None
    priority: WishlistPriority = WishlistPriority.normal
    notes: str | None = Field(default=None, max_length=300)


class UpdateWishlistEntryRequest(ApiModel):
    title: Title | None = None
    priority: WishlistPriority | None = None
    notes: str | None = Field(default=None, max_length=300)
