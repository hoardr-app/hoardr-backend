"""Trade shapes. Everything is answered from the caller's side ("youGive" / "youGet",
"by: you | partner"), so the app never has to work out which participant it is."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.core.schemas import ApiModel
from app.modules.collection.models import ConditionGrade
from app.modules.trades.models import TradeStatus
from app.modules.users.schemas import UserSummary

__all__ = ["TradeStatus"]  # the enum is part of the contract's schema names


class TradeItem(ApiModel):
    id: uuid.UUID
    title: str
    condition_grade: ConditionGrade | None
    estimated_value: float | None
    photo_url: str | None
    is_available: bool
    is_changed: bool


class TradeItemList(ApiModel):
    data: list[TradeItem]


class TradePartner(ApiModel):
    id: uuid.UUID
    display_name: str
    avatar_url: str | None
    rating_average: float | None
    rating_count: int
    completed_trade_count: int


Side = Literal["you", "partner"]
TradeAction = Literal[
    "accept", "counter", "decline", "withdraw", "confirm_received", "cancel", "rate"
]
ClosedReason = Literal["timed_out", "items_unavailable", "blocked"]


class TradeVersion(ApiModel):
    id: uuid.UUID
    number: int
    by: Side
    you_give: list[TradeItem]
    you_get: list[TradeItem]
    message: str | None
    created_at: datetime


class TradeConfirmation(ApiModel):
    confirmed_at: datetime
    photo_url: str | None


class TradeRating(ApiModel):
    score: int
    comment: str | None
    created_at: datetime


class TradeConfirmations(ApiModel):
    you: TradeConfirmation | None
    partner: TradeConfirmation | None


class TradeCancellation(ApiModel):
    by: Side
    reason: str
    cancelled_at: datetime


class TradeRatings(ApiModel):
    you: TradeRating | None
    partner: TradeRating | None


class Trade(ApiModel):
    id: uuid.UUID
    partner: TradePartner
    status: TradeStatus
    you_give: list[TradeItem]
    you_get: list[TradeItem]
    versions: list[TradeVersion]
    current_version_id: uuid.UUID
    turn: Side | None
    needs_you: bool
    allowed_actions: list[TradeAction]
    closed_by: Side | None
    closed_reason: ClosedReason | None
    confirmations: TradeConfirmations
    cancellation: TradeCancellation | None
    ratings: TradeRatings
    expires_at: datetime | None
    accepted_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TradePage(ApiModel):
    data: list[Trade]
    next_cursor: str | None


class TradeActionCount(ApiModel):
    count: int


class TradeHistoryItem(ApiModel):
    title: str
    photo_url: str | None


class TradeHistoryEntry(ApiModel):
    id: uuid.UUID
    partner: UserSummary
    gave: list[TradeHistoryItem]
    received: list[TradeHistoryItem]
    rating: TradeRating | None
    completed_at: datetime


class TradeHistoryPage(ApiModel):
    data: list[TradeHistoryEntry]
    next_cursor: str | None


# ---- requests ----

Message = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class TradeTermsRequest(ApiModel):
    """1-20 distinct item ids per side (ids are strings in the contract; one that isn't
    ours can't match an item, which is an `item_unavailable` like any other)."""

    you_give: list[str] = Field(min_length=1, max_length=20)
    you_get: list[str] = Field(min_length=1, max_length=20)
    message: Message | None = None


class ProposeTradeRequest(TradeTermsRequest):
    id: uuid.UUID | None = Field(
        default=None,
        description="Optional client-generated id: repeating the request returns the trade.",
    )
    partner_id: str


class CounterTradeRequest(TradeTermsRequest):
    id: uuid.UUID | None = Field(
        default=None,
        description="Optional client-generated id for the new version; a repeat returns the trade.",
    )


class AcceptTradeRequest(ApiModel):
    version_id: str


class ConfirmReceivedRequest(ApiModel):
    photo_key: str


class CancelTradeRequest(ApiModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RateTradeRequest(ApiModel):
    score: int = Field(ge=1, le=5, strict=True)  # a JSON integer, not "5"
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
