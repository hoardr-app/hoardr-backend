"""Shapes of the trading API. Everything is answered from the caller's side: "you" /
"partner", youGive / youGet, so the app never has to work out which participant it is."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, field_validator

from app.core.schemas import ApiModel
from app.modules.collection.models import ConditionGrade
from app.modules.trades.models import TradeClosedReason, TradeStatus
from app.modules.users.schemas import UserSummary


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


class TradeAction(StrEnum):
    accept = "accept"
    counter = "counter"
    decline = "decline"
    withdraw = "withdraw"
    confirm_received = "confirm_received"
    cancel = "cancel"
    rate = "rate"


class TradeBox(StrEnum):
    action = "action"
    waiting = "waiting"
    closed = "closed"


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


class TradeConfirmations(ApiModel):
    you: TradeConfirmation | None
    partner: TradeConfirmation | None


class TradeRating(ApiModel):
    score: int
    comment: str | None
    created_at: datetime


class TradeRatings(ApiModel):
    you: TradeRating | None
    partner: TradeRating | None


class TradeCancellation(ApiModel):
    by: Side
    reason: str
    cancelled_at: datetime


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
    closed_reason: TradeClosedReason | None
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
ItemIds = Annotated[list[str], Field(min_length=1, max_length=20)]


class TradeTermsRequest(ApiModel):
    """1-20 distinct item ids per side; yours in youGive, theirs in youGet."""

    you_give: ItemIds
    you_get: ItemIds
    message: Message | None = None

    @field_validator("you_give", "you_get")
    @classmethod
    def _distinct(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("item ids must be distinct")
        return ids

    @field_validator("message")
    @classmethod
    def _blank_is_none(cls, message: str | None) -> str | None:
        return message or None


class ProposeTradeRequest(TradeTermsRequest):
    id: uuid.UUID | None = None
    partner_id: str


class CounterTradeRequest(TradeTermsRequest):
    id: uuid.UUID | None = None


class AcceptTradeRequest(ApiModel):
    version_id: str


class ConfirmReceivedRequest(ApiModel):
    photo_key: str


class CancelTradeRequest(ApiModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RateTradeRequest(ApiModel):
    score: Annotated[int, Field(ge=1, le=5)]
    comment: Message | None = None

    @field_validator("comment")
    @classmethod
    def _blank_is_none(cls, comment: str | None) -> str | None:
        return comment or None
