"""Trade lifecycle (Phase C): one resource from proposal (versions[]) to completion,
answered from the caller's side. Business rules live in service.py."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.pagination import PageParams, page_params
from app.modules.collection.schemas import PhotoUploadTicket, PhotoUploadTicketRequest
from app.modules.trades import schemas
from app.modules.trades import service as svc
from app.modules.users import service as users_svc
from app.modules.users.models import User
from app.workers.dispatch import moderate_trade_proof_later, push_later

router = APIRouter(tags=["trades"])

Page = Annotated[PageParams, Depends(page_params)]


def _replay(what: str) -> dict[int | str, dict[str, Any]]:
    return {
        200: {
            "model": schemas.Trade,
            "description": f"Replay of an earlier {what} with the same id; returns the trade",
        }
    }


async def fresh_user(user: CurrentUser, session: DbSession) -> User:
    """Offers unanswered for 14 days expire. The worker sweeps them too, but expiring the
    caller's own first means the boxes and actions are right between sweeps."""
    notes = await svc.expire_stale(session, user.id)
    if notes:
        await session.commit()
        for n in notes:
            push_later(n.id)
    return user


TradeUser = Annotated[User, Depends(fresh_user)]


async def _respond(
    outcome: svc.Outcome,
    user: User,
    session: DbSession,
    storage: StorageDep,
    response: Response,
    *,
    created_status: int | None = None,
) -> schemas.Trade:
    """Serializes, commits, then pushes (workers must never see uncommitted rows).
    `created_status` set: 201 for a fresh create, 200 for a replay; unset: always 200."""
    out = await svc.trade_out(session, user, outcome.trade, storage)
    await session.commit()
    for n in outcome.notifications:
        push_later(n.id)
    if created_status is not None:
        response.status_code = created_status if outcome.created else status.HTTP_200_OK
    return out


@router.get(
    "/users/{userId}/trades",
    operation_id="listUserTradeHistory",
    response_model=schemas.TradeHistoryPage,
)
async def list_user_trade_history(
    userId: str, params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.TradeHistoryPage:
    target = await users_svc.get_user(session, userId, user)
    return await svc.list_history(session, target, user, params, storage)


@router.get("/trades", operation_id="listTrades", response_model=schemas.TradePage)
async def list_trades(
    box: Annotated[schemas.TradeBox, Query()],
    params: Page,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.TradePage:
    return await svc.list_trades(session, user, box, params, storage)


@router.post(
    "/trades",
    operation_id="proposeTrade",
    response_model=schemas.Trade,
    status_code=status.HTTP_201_CREATED,
    responses=_replay("proposal"),
)
async def propose_trade(
    body: schemas.ProposeTradeRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
    response: Response,
) -> schemas.Trade:
    outcome = await svc.propose(session, user, body)
    return await _respond(
        outcome, user, session, storage, response, created_status=status.HTTP_201_CREATED
    )


@router.get(
    "/trades/action-count",
    operation_id="getTradeActionCount",
    response_model=schemas.TradeActionCount,
)
async def get_trade_action_count(user: TradeUser, session: DbSession) -> schemas.TradeActionCount:
    return await svc.action_count(session, user)


@router.get("/trades/{tradeId}", operation_id="getTrade", response_model=schemas.Trade)
async def get_trade(
    tradeId: str, user: TradeUser, session: DbSession, storage: StorageDep
) -> schemas.Trade:
    trade = await svc.get_trade(session, user, tradeId)
    return await svc.trade_out(session, user, trade, storage)


@router.post(
    "/trades/{tradeId}/counter",
    operation_id="counterTrade",
    response_model=schemas.Trade,
    status_code=status.HTTP_201_CREATED,
    responses=_replay("counter"),
)
async def counter_trade(
    tradeId: str,
    body: schemas.CounterTradeRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
    response: Response,
) -> schemas.Trade:
    outcome = await svc.counter(session, user, tradeId, body)
    return await _respond(
        outcome, user, session, storage, response, created_status=status.HTTP_201_CREATED
    )


@router.post("/trades/{tradeId}/accept", operation_id="acceptTrade", response_model=schemas.Trade)
async def accept_trade(
    tradeId: str,
    body: schemas.AcceptTradeRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
    response: Response,
) -> schemas.Trade:
    outcome = await svc.accept(session, user, tradeId, body)
    return await _respond(outcome, user, session, storage, response)


@router.post("/trades/{tradeId}/decline", operation_id="declineTrade", response_model=schemas.Trade)
async def decline_trade(
    tradeId: str, user: TradeUser, session: DbSession, storage: StorageDep, response: Response
) -> schemas.Trade:
    outcome = await svc.decline(session, user, tradeId)
    return await _respond(outcome, user, session, storage, response)


@router.post(
    "/trades/{tradeId}/withdraw", operation_id="withdrawTrade", response_model=schemas.Trade
)
async def withdraw_trade(
    tradeId: str, user: TradeUser, session: DbSession, storage: StorageDep, response: Response
) -> schemas.Trade:
    outcome = await svc.withdraw(session, user, tradeId)
    return await _respond(outcome, user, session, storage, response)


@router.post(
    "/trades/{tradeId}/proof-photos/upload-url",
    operation_id="createTradeProofUploadTicket",
    response_model=PhotoUploadTicket,
    status_code=201,
)
async def create_trade_proof_upload_ticket(
    tradeId: str,
    body: PhotoUploadTicketRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
) -> PhotoUploadTicket:
    return await svc.create_proof_ticket(session, user, tradeId, storage)


@router.post(
    "/trades/{tradeId}/confirm-received",
    operation_id="confirmTradeReceived",
    response_model=schemas.Trade,
)
async def confirm_trade_received(
    tradeId: str,
    body: schemas.ConfirmReceivedRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
    response: Response,
) -> schemas.Trade:
    outcome = await svc.confirm_received(session, user, tradeId, body, storage)
    out = await _respond(outcome, user, session, storage, response)
    if outcome.confirmed_now:
        moderate_trade_proof_later(outcome.trade.id, user.id)
    return out


@router.post("/trades/{tradeId}/cancel", operation_id="cancelTrade", response_model=schemas.Trade)
async def cancel_trade(
    tradeId: str,
    body: schemas.CancelTradeRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
    response: Response,
) -> schemas.Trade:
    outcome = await svc.cancel(session, user, tradeId, body)
    return await _respond(outcome, user, session, storage, response)


@router.post(
    "/trades/{tradeId}/rating",
    operation_id="rateTrade",
    response_model=schemas.Trade,
    status_code=201,
)
async def rate_trade(
    tradeId: str,
    body: schemas.RateTradeRequest,
    user: TradeUser,
    session: DbSession,
    storage: StorageDep,
    response: Response,
) -> schemas.Trade:
    outcome = await svc.rate(session, user, tradeId, body)
    return await _respond(outcome, user, session, storage, response)
