import uuid
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum
from app.modules.users.models import ModerationStatus


class ReactionType(StrEnum):
    like = "like"
    love = "love"
    fire = "fire"
    wow = "wow"


class Post(UUIDPk, CreatedAt, Base):
    __tablename__ = "posts"
    __table_args__ = (
        Index("ix_posts_created", "created_at", "id"),
        Index("ix_posts_author_created", "author_id", "created_at", "id"),
    )

    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text, default="")
    photo_key: Mapped[str | None] = mapped_column(String(512), unique=True)
    photo_moderation_status: Mapped[ModerationStatus | None] = mapped_column(
        pg_enum(ModerationStatus, "moderation_status")
    )
    # The linked item is shown as it is now; it goes away (null) with the item.
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("items.id", ondelete="SET NULL"), index=True
    )


class PostReaction(Base):
    """One reaction per user per post; reacting again replaces the type."""

    __tablename__ = "post_reactions"

    post_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    type: Mapped[ReactionType] = mapped_column(pg_enum(ReactionType, "reaction_type"))


class Comment(UUIDPk, CreatedAt, Base):
    __tablename__ = "comments"
    __table_args__ = (Index("ix_comments_post_created", "post_id", "created_at", "id"),)

    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
