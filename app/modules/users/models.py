from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import Float, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum


class ModerationStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class User(UUIDPk, CreatedAt, Base):
    __tablename__ = "users"
    __table_args__ = (Index("uq_users_email_lower", text("lower(email)"), unique=True),)

    email: Mapped[str] = mapped_column(String(320))
    # Null for accounts that only ever signed in with Google/Apple.
    password_hash: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(50))
    bio: Mapped[str | None] = mapped_column(Text)
    avatar_key: Mapped[str | None] = mapped_column(String(512))
    avatar_moderation_status: Mapped[ModerationStatus | None] = mapped_column(
        pg_enum(ModerationStatus, "moderation_status")
    )
    # Materialized aggregate of trade ratings (ARCHITECTURE.md §6.4); null until rated.
    trust_score: Mapped[float | None] = mapped_column(Float)
    # For "nearby collectors" (PostGIS); GiST index comes with geoalchemy2's spatial_index.
    location: Mapped[object | None] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=True)
    )
