import uuid
from typing import Literal

from app.core.schemas import ApiModel
from app.modules.trades.schemas import TradeItem, TradePartner


class MatchedItem(ApiModel):
    item: TradeItem
    wishlist_entry_id: uuid.UUID
    want_title: str
    match_kind: Literal["catalog", "title"]
    similarity: float


class Match(ApiModel):
    user: TradePartner
    they_have: list[MatchedItem]
    you_have: list[MatchedItem]
    is_mutual: bool


class MatchList(ApiModel):
    data: list[Match]
