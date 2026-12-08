"""Trades: one row per negotiation, from the first offer to the ratings.

A trade has an ordered list of versions (the offer and its counteroffers). Each version
snapshots the items on both sides, so the terms can't change under anyone: the snapshot
rows deliberately have no FK to `items`, because completed trades delete what was given
and the history still has to show it.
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
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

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


class ClosedReason(StrEnum):
    timed_out = "timed_out"
    items_unavailable = "items_unavailable"
    blocked = "blocked"


class Trade(UUIDPk, CreatedAt, Base):
    __tablename__ = "trades"
    __table_args__ = (
        CheckConstraint("proposer_id <> recipient_id", name="distinct_parties"),
        # "My trades, most recently updated first", for either side.
        Index("ix_trades_proposer_updated", "proposer_id", "updated_at", "id"),
        Index("ix_trades_recipient_updated", "recipient_id", "updated_at", "id"),
        # The completed-trade history.
        Index("ix_trades_status_completed", "status", "completed_at", "id"),
    )

    proposer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recipient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[TradeStatus] = mapped_column(
        pg_enum(TradeStatus, "trade_status"), default=TradeStatus.proposed
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who declined, withdrew or cancelled (null for expiry).
    closed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    closed_reason: Mapped[ClosedReason | None] = mapped_column(
        pg_enum(ClosedReason, "trade_closed_reason")
    )
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    versions: Mapped[list["TradeVersion"]] = relationship(
        lazy="selectin", order_by="TradeVersion.number", cascade="all, delete-orphan"
    )
    confirmations: Mapped[list["TradeConfirmation"]] = relationship(
        lazy="selectin", cascade="all, delete-orphan"
    )
    ratings: Mapped[list["TradeRating"]] = relationship(
        lazy="selectin", cascade="all, delete-orphan"
    )

    @property
    def participant_ids(self) -> tuple[uuid.UUID, uuid.UUID]:
        return self.proposer_id, self.recipient_id

    def partner_of(self, user_id: uuid.UUID) -> uuid.UUID:
        return self.recipient_id if user_id == self.proposer_id else self.proposer_id

    @property
    def current(self) -> "TradeVersion":
        """The latest terms."""
        return self.versions[-1]


class TradeVersion(UUIDPk, CreatedAt, Base):
    """One set of terms: the original offer (number 1) or a counteroffer."""

    __tablename__ = "trade_versions"
    __table_args__ = (UniqueConstraint("trade_id", "number"),)

    trade_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    message: Mapped[str | None] = mapped_column(Text)

    items: Mapped[list["TradeVersionItem"]] = relationship(
        lazy="selectin", order_by="TradeVersionItem.position", cascade="all, delete-orphan"
    )

    def given_by(self, user_id: uuid.UUID) -> list["TradeVersionItem"]:
        return [i for i in self.items if i.owner_id == user_id]


class TradeVersionItem(UUIDPk, Base):
    """An item as it was when these terms were proposed. `owner_id` is the giver."""

    __tablename__ = "trade_version_items"
    __table_args__ = (
        UniqueConstraint("version_id", "item_id"),
        # Accepting a trade expires every other open offer containing its items.
        Index("ix_trade_version_items_item", "item_id"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trade_versions.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    item_id: Mapped[uuid.UUID] = mapped_column()  # no FK: the item leaves on completion
    position: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300))
    condition_grade: Mapped[ConditionGrade | None] = mapped_column(
        pg_enum(ConditionGrade, "condition_grade")
    )
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    photo_key: Mapped[str | None] = mapped_column(String(512))


class TradeConfirmation(Base):
    """ "I received their items", with the proof photo. One per participant."""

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


class TradeRating(UUIDPk, CreatedAt, Base):
    """What `rater` thought of `ratee` after a completed trade. Append-only."""

    __tablename__ = "trade_ratings"
    __table_args__ = (
        UniqueConstraint("trade_id", "rater_id"),
        CheckConstraint("score BETWEEN 1 AND 5", name="score_range"),
        Index("ix_trade_ratings_ratee", "ratee_id"),
    )

    trade_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trades.id", ondelete="CASCADE"))
    rater_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    ratee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    score: Mapped[int] = mapped_column(SmallInteger)
    comment: Mapped[str | None] = mapped_column(Text)
