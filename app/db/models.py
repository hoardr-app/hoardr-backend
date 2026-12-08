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
from app.modules.social.models import Comment, Post, PostReaction
from app.modules.users.models import Follow, User
from app.modules.wishlist.models import WishlistEntry

__all__ = [
    "CatalogBarcode",
    "CatalogItem",
    "Collection",
    "Comment",
    "Follow",
    "Item",
    "ItemPhoto",
    "ItemTag",
    "Post",
    "PostReaction",
    "RefreshToken",
    "TagCategory",
    "TagValue",
    "User",
    "UserIdentity",
    "WishlistEntry",
]
