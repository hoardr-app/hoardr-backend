import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPk, pg_enum


class CatalogSource(StrEnum):
    igdb = "igdb"
    bricklink = "bricklink"
    tcg = "tcg"
    upc = "upc"
    manual = "manual"


class CatalogItem(UUIDPk, Base):
    """Hoardr's normalized cache of third-party catalog entries (ARCHITECTURE.md §6.2):
    matching/search/stats read this table, never the providers directly."""

    __tablename__ = "catalog_items"
    __table_args__ = (
        UniqueConstraint("source", "external_id"),
        Index(
            "ix_catalog_items_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    source: Mapped[CatalogSource] = mapped_column(pg_enum(CatalogSource, "catalog_source"))
    external_id: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(500))
    image_url: Mapped[str | None] = mapped_column(String(2048))
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    cached_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CatalogBarcode(Base):
    """GTIN-13 → catalog entry. Scanners report UPC-A as 12 digits; we normalize to 13."""

    __tablename__ = "catalog_barcodes"

    barcode: Mapped[str] = mapped_column(String(14), primary_key=True)
    catalog_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("catalog_items.id", ondelete="CASCADE"), index=True
    )
