"""Shapes shared by the trading-related modules (matching now, trades later)."""

import uuid

from app.core.schemas import ApiModel
from app.modules.collection.models import ConditionGrade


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
