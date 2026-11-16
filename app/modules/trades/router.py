"""Trade lifecycle (Phase C): one resource from proposal (versions[]) to completion,
answered from the caller's side. Accepting locks items via Item.active_trade_id, which
the collection module already enforces. Not built yet — see app/core/stubs.py."""

from fastapi import APIRouter

from app.core.stubs import add_stubs

router = APIRouter(tags=["trades"])

add_stubs(
    router,
    [
        ("GET", "/me/tradeable-items", "listMyTradeableItems"),
        ("GET", "/users/{userId}/tradeable-items", "listUserTradeableItems"),
        ("GET", "/users/{userId}/trades", "listUserTradeHistory"),
        ("GET", "/trades", "listTrades"),
        ("POST", "/trades", "proposeTrade"),
        ("GET", "/trades/action-count", "getTradeActionCount"),
        ("GET", "/trades/{tradeId}", "getTrade"),
        ("POST", "/trades/{tradeId}/counter", "counterTrade"),
        ("POST", "/trades/{tradeId}/accept", "acceptTrade"),
        ("POST", "/trades/{tradeId}/decline", "declineTrade"),
        ("POST", "/trades/{tradeId}/withdraw", "withdrawTrade"),
        ("POST", "/trades/{tradeId}/proof-photos/upload-url", "createTradeProofUploadTicket"),
        ("POST", "/trades/{tradeId}/confirm-received", "confirmTradeReceived"),
        ("POST", "/trades/{tradeId}/cancel", "cancelTrade"),
        ("POST", "/trades/{tradeId}/rating", "rateTrade"),
    ],
)
