"""Trade lifecycle (Phase C): one resource from proposal (versions[]) to completion,
answered from the caller's side. Accepting locks items via Item.active_trade_id, which
the collection module already enforces."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.pagination import PageParams, page_params
from app.modules.collection.schemas import PhotoUploadTicket, PhotoUploadTicketRequest
from app.modules.trades import schemas
from app.modules.trades import service as svc
from app.modules.users import service as users_svc
from app.workers.dispatch import moderate_trade_proof_later, push_later

router = APIRouter(tags=["trades"])

Page = Annotated[PageParams, Depends(page_params)]


async def expire_stale_offers(user: CurrentUser, session: DbSession) -> None:
    """Offers nobody answered for 14 days expire; until a scheduled sweep exists, that's
    checked before every /trades request."""
    notifications = await svc.expire_stale(session, user)
    if notifications:
        await session.commit()
        for n in notifications:
            push_later(n.id)


Expiring = [Depends(expire_stale_offers)]

# Mutations answer with the trade as it is now, and replays of earlier requests with 200.
_TRADE: dict[int | str, dict[str, Any]] = {
    200: {"model": schemas.Trade, "description": "The trade, as it is now"}
}


async def _respond(
    outcome: svc.Outcome,
    session: DbSession,
    user: CurrentUser,
    storage: StorageDep,
) -> schemas.Trade:
    await session.commit()
    for n in outcome.notifications:
        push_later(n.id)
    return await svc.trade_out(session, outcome.trade, user, storage)


def _created(response: Response, outcome: svc.Outcome) -> None:
    response.status_code = status.HTTP_201_CREATED if outcome.changed else status.HTTP_200_OK


@router.get(
    "/users/{userId}/trades",
    operation_id="listUserTradeHistory",
    response_model=schemas.TradeHistoryPage,
)
async def list_user_trade_history(
    userId: str, params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.TradeHistoryPage:
    target = await users_svc.get_user(session, userId, user)
    return await svc.list_history(session, target, user, storage, params)


@router.get(
    "/trades",
    operation_id="listTrades",
    response_model=schemas.TradePage,
    dependencies=Expiring,
)
async def list_trades(
    box: Annotated[Literal["action", "waiting", "closed"], Query()],
    params: Page,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.TradePage:
    return await svc.list_trades(session, user, storage, box, params)


@router.post(
    "/trades",
    operation_id="proposeTrade",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Trade,
    responses=_TRADE,
    dependencies=Expiring,
)
async def propose_trade(
    body: schemas.ProposeTradeRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Trade:
    outcome = await svc.propose(session, user, body)
    _created(response, outcome)
    return await _respond(outcome, session, user, storage)


@router.get(
    "/trades/action-count",
    operation_id="getTradeActionCount",
    response_model=schemas.TradeActionCount,
    dependencies=Expiring,
)
async def get_trade_action_count(user: CurrentUser, session: DbSession) -> schemas.TradeActionCount:
    return await svc.action_count(session, user)


@router.get(
    "/trades/{tradeId}",
    operation_id="getTrade",
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def get_trade(
    tradeId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user)
    return await svc.trade_out(session, trade, user, storage)


@router.post(
    "/trades/{tradeId}/counter",
    operation_id="counterTrade",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Trade,
    responses=_TRADE,
    dependencies=Expiring,
)
async def counter_trade(
    tradeId: str,
    body: schemas.CounterTradeRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user, lock=True)
    outcome = await svc.counter(session, user, trade, body)
    _created(response, outcome)
    return await _respond(outcome, session, user, storage)


@router.post(
    "/trades/{tradeId}/accept",
    operation_id="acceptTrade",
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def accept_trade(
    tradeId: str,
    body: schemas.AcceptTradeRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Trade:
    return await _respond(await svc.accept(session, user, tradeId, body), session, user, storage)


@router.post(
    "/trades/{tradeId}/decline",
    operation_id="declineTrade",
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def decline_trade(
    tradeId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user, lock=True)
    return await _respond(await svc.decline(session, user, trade), session, user, storage)


@router.post(
    "/trades/{tradeId}/withdraw",
    operation_id="withdrawTrade",
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def withdraw_trade(
    tradeId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user, lock=True)
    return await _respond(await svc.withdraw(session, user, trade), session, user, storage)


@router.post(
    "/trades/{tradeId}/proof-photos/upload-url",
    operation_id="createTradeProofUploadTicket",
    status_code=status.HTTP_201_CREATED,
    response_model=PhotoUploadTicket,
    dependencies=Expiring,
)
async def create_trade_proof_upload_ticket(
    tradeId: str,
    body: PhotoUploadTicketRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> PhotoUploadTicket:
    trade = await svc.get_trade(session, tradeId, user)
    return await svc.create_proof_ticket(user, trade, storage)


@router.post(
    "/trades/{tradeId}/confirm-received",
    operation_id="confirmTradeReceived",
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def confirm_trade_received(
    tradeId: str,
    body: schemas.ConfirmReceivedRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user, lock=True)
    outcome = await svc.confirm_received(session, user, trade, body, storage)
    out = await _respond(outcome, session, user, storage)
    if outcome.changed:
        moderate_trade_proof_later(trade.id, user.id)
    return out


@router.post(
    "/trades/{tradeId}/cancel",
    operation_id="cancelTrade",
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def cancel_trade(
    tradeId: str,
    body: schemas.CancelTradeRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user, lock=True)
    return await _respond(await svc.cancel(session, user, trade, body), session, user, storage)


@router.post(
    "/trades/{tradeId}/rating",
    operation_id="rateTrade",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Trade,
    dependencies=Expiring,
)
async def rate_trade(
    tradeId: str,
    body: schemas.RateTradeRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Trade:
    trade = await svc.get_trade(session, tradeId, user, lock=True)
    return await _respond(await svc.rate(session, user, trade, body), session, user, storage)
