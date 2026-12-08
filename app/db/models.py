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
from app.modules.notifications.models import Device, Notification
from app.modules.social.models import Comment, Post, PostReaction
from app.modules.trades.models import (
    Trade,
    TradeConfirmation,
    TradeRating,
    TradeVersion,
    TradeVersionItem,
)
from app.modules.users.models import Follow, User
from app.modules.wishlist.models import WishlistEntry

__all__ = [
    "CatalogBarcode",
    "CatalogItem",
    "Collection",
    "Comment",
    "Device",
    "Follow",
    "Item",
    "ItemPhoto",
    "ItemTag",
    "Notification",
    "Post",
    "PostReaction",
    "RefreshToken",
    "TagCategory",
    "TagValue",
    "Trade",
    "TradeConfirmation",
    "TradeRating",
    "TradeVersion",
    "TradeVersionItem",
    "User",
    "UserIdentity",
    "WishlistEntry",
]
