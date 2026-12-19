import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, SmallInteger, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum
from app.modules.social.models import ReactionType


class NotificationType(StrEnum):
    post_reaction = "post_reaction"
    post_comment = "post_comment"
    new_follower = "new_follower"
    trade_offer_received = "trade_offer_received"
    trade_countered = "trade_countered"
    trade_accepted = "trade_accepted"
    trade_declined = "trade_declined"
    trade_withdrawn = "trade_withdrawn"
    trade_expired = "trade_expired"
    trade_confirmed = "trade_confirmed"
    trade_completed = "trade_completed"
    trade_cancelled = "trade_cancelled"
    trade_rated = "trade_rated"
    match_found = "match_found"


class DevicePlatform(StrEnum):
    android = "android"
    ios = "ios"


class Notification(UUIDPk, CreatedAt, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_user_created", "user_id", "created_at", "id"),
        Index("ix_notifications_user_unread", "user_id", postgresql_where=text("read_at IS NULL")),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    type: Mapped[NotificationType] = mapped_column(pg_enum(NotificationType, "notification_type"))
    # Deleting a post/comment takes its notifications with it (the action is undone).
    post_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True
    )
    comment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"), index=True
    )
    trade_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("trades.id", ondelete="CASCADE"), index=True
    )
    reaction: Mapped[ReactionType | None] = mapped_column(pg_enum(ReactionType, "reaction_type"))
    rating: Mapped[int | None] = mapped_column(SmallInteger)
    preview: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str] = mapped_column(String(512))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Device(Base):
    """A push token. A token belongs to one device, so it belongs to one user at a time."""

    __tablename__ = "devices"

    token: Mapped[str] = mapped_column(String(1024), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[DevicePlatform] = mapped_column(pg_enum(DevicePlatform, "device_platform"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
