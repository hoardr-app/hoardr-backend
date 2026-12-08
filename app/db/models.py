"""Imports every module's models so Base.metadata is complete (Alembic, tests)."""

from app.modules.auth.models import RefreshToken, UserIdentity
from app.modules.catalog.models import CatalogBarcode, CatalogItem
from app.modules.collection.models import (
    Collection,
    Item,
    ItemPhoto,
    ItemTag,
    TagCategory,
    TagValue,
)
from app.modules.users.models import Follow, User

__all__ = [
    "CatalogBarcode",
    "CatalogItem",
    "Collection",
    "Follow",
    "Item",
    "ItemPhoto",
    "ItemTag",
    "RefreshToken",
    "TagCategory",
    "TagValue",
    "User",
    "UserIdentity",
]
