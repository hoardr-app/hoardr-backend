"""Tradeable-item lists and wishlist ↔ open-to-trade matching (Phase C; multi-party
chains in v2, ARCHITECTURE.md §6.3)."""

from fastapi import APIRouter

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.modules.matching import schemas
from app.modules.matching import service as svc
from app.modules.trades.schemas import TradeItemList
from app.modules.users import service as users_svc

router = APIRouter(tags=["matching"])


@router.get(
    "/me/tradeable-items", operation_id="listMyTradeableItems", response_model=TradeItemList
)
async def list_my_tradeable_items(
    user: CurrentUser, session: DbSession, storage: StorageDep
) -> TradeItemList:
    return await svc.list_tradeable(session, user, storage)


@router.get(
    "/users/{userId}/tradeable-items",
    operation_id="listUserTradeableItems",
    response_model=TradeItemList,
)
async def list_user_tradeable_items(
    userId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> TradeItemList:
    target = await users_svc.get_user(session, userId, user)
    return await svc.list_tradeable(session, target, storage)


@router.get(
    "/matches/suggested", operation_id="listSuggestedMatches", response_model=schemas.MatchList
)
async def list_suggested_matches(
    user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.MatchList:
    return schemas.MatchList(data=await svc.suggested_matches(session, user, storage))
