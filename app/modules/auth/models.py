import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum


class OAuthProvider(StrEnum):
    google = "google"
    apple = "apple"


class UserIdentity(UUIDPk, CreatedAt, Base):
    """A Google/Apple account linked to a user (provider + the token's `sub`)."""

    __tablename__ = "user_identities"
    __table_args__ = (UniqueConstraint("provider", "subject"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[OAuthProvider] = mapped_column(pg_enum(OAuthProvider, "oauth_provider"))
    subject: Mapped[str] = mapped_column(String(255))


class RefreshToken(UUIDPk, CreatedAt, Base):
    """Single-use refresh tokens, stored hashed. Each refresh rotates to a new token in
    the same family; presenting an already-rotated token revokes the whole family
    (it was likely stolen)."""

    __tablename__ = "refresh_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    family_id: Mapped[uuid.UUID] = mapped_column(index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
