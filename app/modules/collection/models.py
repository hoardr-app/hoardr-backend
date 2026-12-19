import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum
from app.modules.users.models import ModerationStatus


class CollectionVisibility(StrEnum):
    public = "public"
    private = "private"


class CollectionItemKind(StrEnum):
    physical = "physical"
    digital = "digital"


class ConditionGrade(StrEnum):
    sealed = "sealed"
    mint = "mint"
    near_mint = "near_mint"
    good = "good"
    played = "played"
    loose = "loose"
    signed = "signed"


class Collection(UUIDPk, CreatedAt, Base):
    __tablename__ = "collections"
    __table_args__ = (
        Index("uq_collections_user_name_lower", "user_id", text("lower(name)"), unique=True),
        # Nobody else can see a private collection's items, so they can't be traded.
        CheckConstraint(
            "NOT (visibility = 'private' AND is_tradeable)", name="private_not_tradeable"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    visibility: Mapped[CollectionVisibility] = mapped_column(
        pg_enum(CollectionVisibility, "collection_visibility")
    )
    is_tradeable: Mapped[bool] = mapped_column(Boolean)
    item_kind: Mapped[CollectionItemKind] = mapped_column(
        pg_enum(CollectionItemKind, "collection_item_kind")
    )
    # Shelf/display-case arrangement (ARCHITECTURE.md §7); unused by the API yet.
    layout_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class TagCategory(UUIDPk, CreatedAt, Base):
    __tablename__ = "tag_categories"
    __table_args__ = (
        Index(
            "uq_tag_categories_collection_name_lower",
            "collection_id",
            text("lower(name)"),
            unique=True,
        ),
    )

    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(40))

    collection: Mapped[Collection] = relationship(lazy="joined", innerjoin=True)
    values: Mapped[list["TagValue"]] = relationship(
        back_populates="category",
        order_by="TagValue.position",
        lazy="selectin",
        cascade="all, delete-orphan",
    )


class TagValue(UUIDPk, Base):
    __tablename__ = "tag_values"
    __table_args__ = (
        Index(
            "uq_tag_values_category_label_lower", "category_id", text("lower(label)"), unique=True
        ),
    )

    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tag_categories.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(60))
    # 0-based rank the user arranged (Common=0 < Uncommon=1 < Rare=2).
    position: Mapped[int] = mapped_column(Integer)

    category: Mapped[TagCategory] = relationship(back_populates="values")


class Item(UUIDPk, CreatedAt, Base):
    __tablename__ = "items"
    __table_args__ = (
        # v1 full-text search (ARCHITECTURE.md §7 indexing notes). Written the way
        # Postgres normalizes it, so `alembic check` sees no difference.
        Index(
            "ix_items_search_tsv",
            text(
                "to_tsvector('simple'::regconfig, (COALESCE(title, ''::character varying)::text"
                " || ' '::text) || COALESCE(notes, ''::text))"
            ),
            postgresql_using="gin",
        ),
        # Fuzzy wishlist ↔ item matching (Phase C, pg_trgm).
        Index(
            "ix_items_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
        # Trade-eligible items are a small, hot subset.
        Index("ix_items_open_to_trade", "collection_id", postgresql_where=text("is_open_to_trade")),
    )

    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), index=True
    )
    catalog_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("catalog_items.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    notes: Mapped[str | None] = mapped_column(Text)
    condition_grade: Mapped[ConditionGrade | None] = mapped_column(
        pg_enum(ConditionGrade, "condition_grade")
    )
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    is_open_to_trade: Mapped[bool] = mapped_column(Boolean, default=False)
    # Set while the item is part of an accepted, unfinished trade; such items are
    # locked (409 item_in_trade).
    active_trade_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("trades.id", ondelete="SET NULL"), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    collection: Mapped[Collection] = relationship(lazy="joined", innerjoin=True)
    tags: Mapped[list["ItemTag"]] = relationship(lazy="selectin", cascade="all, delete-orphan")
    photos: Mapped[list["ItemPhoto"]] = relationship(
        lazy="selectin", order_by="ItemPhoto.created_at", cascade="all, delete-orphan"
    )


class ItemTag(Base):
    """At most one value per category per item (the PK enforces it)."""

    __tablename__ = "item_tags"

    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("items.id", ondelete="CASCADE"), primary_key=True
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tag_categories.id", ondelete="CASCADE"), primary_key=True
    )
    value_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tag_values.id", ondelete="CASCADE"), index=True
    )


class ItemPhoto(UUIDPk, CreatedAt, Base):
    __tablename__ = "item_photos"

    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("items.id", ondelete="CASCADE"), index=True
    )
    s3_key: Mapped[str] = mapped_column(String(512), unique=True)
    moderation_status: Mapped[ModerationStatus] = mapped_column(
        pg_enum(ModerationStatus, "moderation_status"), default=ModerationStatus.pending
    )
    is_ownership_proof: Mapped[bool] = mapped_column(Boolean, default=False)
