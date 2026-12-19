"""Trades (Phase C): one row per trade, from the first offer to the ratings.

Terms live in `TradeVersion`s (the offer is version 1, each counteroffer the next) whose
items are *snapshots* — a trade's history must still read correctly after the items have
left their givers' collections. Accepting locks the live items through
`Item.active_trade_id`; completing deletes them from their givers' collections.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CreatedAt, UUIDPk, pg_enum, utcnow
from app.modules.collection.models import ConditionGrade
from app.modules.users.models import ModerationStatus


class TradeStatus(StrEnum):
    proposed = "proposed"
    accepted = "accepted"
    completed = "completed"
    declined = "declined"
    withdrawn = "withdrawn"
    expired = "expired"
    cancelled = "cancelled"


OPEN_STATUSES = (TradeStatus.proposed, TradeStatus.accepted)


class TradeClosedReason(StrEnum):
    timed_out = "timed_out"
    items_unavailable = "items_unavailable"
    blocked = "blocked"


class Trade(UUIDPk, CreatedAt, Base):
    __tablename__ = "trades"
    __table_args__ = (
        CheckConstraint("proposer_id <> recipient_id", name="no_self_trade"),
        # "My trades, most recently updated first" from either side.
        Index("ix_trades_proposer_updated", "proposer_id", "updated_at", "id"),
        Index("ix_trades_recipient_updated", "recipient_id", "updated_at", "id"),
        # The expiry sweep only ever looks at open offers.
        Index("ix_trades_expires_at", "expires_at", postgresql_where=text("status = 'proposed'")),
        Index(
            "ix_trades_completed",
            "completed_at",
            "id",
            postgresql_where=text("status = 'completed'"),
        ),
    )

    proposer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recipient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[TradeStatus] = mapped_column(
        pg_enum(TradeStatus, "trade_status"), default=TradeStatus.proposed
    )
    # While proposed: whoever has to respond, i.e. didn't write the current version.
    awaiting_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Latest version's createdAt + 14 days, while proposed.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    closed_reason: Mapped[TradeClosedReason | None] = mapped_column(
        pg_enum(TradeClosedReason, "trade_closed_reason")
    )
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    def other(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.recipient_id if user_id == self.proposer_id else self.proposer_id


class TradeVersion(UUIDPk, CreatedAt, Base):
    """One set of terms. The latest version (highest `number`) is the current terms."""

    __tablename__ = "trade_versions"
    __table_args__ = (UniqueConstraint("trade_id", "number"),)

    trade_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(SmallInteger)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    message: Mapped[str | None] = mapped_column(String(500))


class TradeVersionItem(UUIDPk, Base):
    """An item in a version's terms, as it was when the terms were written. `owner_id` is
    who gives it. `item_id` deliberately has no foreign key: it stays as the item's id after
    the item is gone (traded away or deleted), because the history still names it."""

    __tablename__ = "trade_version_items"
    __table_args__ = (
        UniqueConstraint("version_id", "item_id"),
        Index("ix_trade_version_items_item", "item_id"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_versions.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    item_id: Mapped[uuid.UUID] = mapped_column()
    position: Mapped[int] = mapped_column(SmallInteger)
    title: Mapped[str] = mapped_column(String(300))
    condition_grade: Mapped[ConditionGrade | None] = mapped_column(
        pg_enum(ConditionGrade, "condition_grade")
    )
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Cover photo (approved) at the time; the object stays in storage for the history.
    photo_key: Mapped[str | None] = mapped_column(String(512))


class TradeConfirmation(Base):
    """ "I received their items", with the proof photo."""

    __tablename__ = "trade_confirmations"

    trade_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trades.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    photo_key: Mapped[str] = mapped_column(String(512), unique=True)
    moderation_status: Mapped[ModerationStatus] = mapped_column(
        pg_enum(ModerationStatus, "moderation_status"), default=ModerationStatus.pending
    )
    confirmed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class TradeRating(Base):
    """What `rater_id` thought of their partner, once per trade."""

    __tablename__ = "trade_ratings"
    __table_args__ = (
        CheckConstraint("score BETWEEN 1 AND 5", name="score_range"),
        Index("ix_trade_ratings_ratee", "ratee_id"),
    )

    trade_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trades.id", ondelete="CASCADE"), primary_key=True
    )
    rater_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    ratee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    score: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
