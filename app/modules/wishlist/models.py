import uuid
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum


class WishlistPriority(StrEnum):
    high = "high"
    normal = "normal"
    low = "low"


class WishlistEntry(UUIDPk, CreatedAt, Base):
    """What a user wants: a catalog entry (`catalog_item_id` set, `title` is the catalog's
    name) or free text. Wishlists are public."""

    __tablename__ = "wishlist_entries"
    __table_args__ = (
        # Wanting the same thing twice is a 409: same catalog entry...
        Index(
            "uq_wishlist_user_catalog",
            "user_id",
            "catalog_item_id",
            unique=True,
            postgresql_where=text("catalog_item_id IS NOT NULL"),
        ),
        # ...or the same free-text title once normalised (title_key).
        Index(
            "uq_wishlist_user_title_key",
            "user_id",
            "title_key",
            unique=True,
            postgresql_where=text("catalog_item_id IS NULL"),
        ),
        Index("ix_wishlist_user_created", "user_id", "created_at"),
        # Matching runs trigram similarity against wants as well as items.
        Index(
            "ix_wishlist_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    catalog_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("catalog_items.id", ondelete="CASCADE")
    )
    title: Mapped[str] = mapped_column(String(500))
    title_key: Mapped[str] = mapped_column(String(500))
    priority: Mapped[WishlistPriority] = mapped_column(
        pg_enum(WishlistPriority, "wishlist_priority"), default=WishlistPriority.normal
    )
    notes: Mapped[str | None] = mapped_column(Text)
