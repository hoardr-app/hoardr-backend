"""Trades: offer → counteroffers → accepted → both confirm receipt → completed → ratings.

Two helpers keep the scenarios short: `world` gives alice and bob one tradeable item each
(`world.a`, `world.b`), `propose` has alice offer hers for his.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.modules.notifications.models import Notification
from app.modules.trades import service as trades_service
from app.modules.trades.models import Trade, TradeConfirmation
from app.modules.users.models import ModerationStatus, User
from tests.conftest import (
    Account,
    Dispatched,
    FakeStorage,
    assert_error,
    make_collection,
    make_item,
    signup,
)


async def tradeable(client: AsyncClient, who: Account, title: str, **body: Any) -> dict[str, Any]:
    col = await make_collection(client, who, name=f"Shelf {uuid.uuid4().hex[:6]}")
    return await make_item(client, who, col["id"], title=title, isOpenToTrade=True, **body)


@dataclass
class World:
    alice: Account
    bob: Account
    a: dict[str, Any]  # alice's item
    b: dict[str, Any]  # bob's item


async def world_of(client: AsyncClient, alice: Account, bob: Account) -> World:
    return World(
        alice,
        bob,
        await tradeable(client, alice, "Charizard Base Set", estimatedValue=120),
        await tradeable(client, bob, "Blastoise Base Set", estimatedValue=80),
    )


async def propose(
    client: AsyncClient, w: World, *, give: list[str] | None = None, **body: Any
) -> dict[str, Any]:
    payload = {
        "partnerId": w.bob.id,
        "youGive": give or [w.a["id"]],
        "youGet": [w.b["id"]],
        **body,
    }
    r = await client.post("/trades", json=payload, headers=w.alice.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def act(
    client: AsyncClient,
    who: Account,
    trade: dict[str, Any],
    action: str,
    expect: int = 200,
    **body: Any,
) -> dict[str, Any]:
    r = await client.post(f"/trades/{trade['id']}/{action}", json=body or None, headers=who.headers)
    assert r.status_code == expect, r.text
    return dict(r.json())


async def call(
    client: AsyncClient, who: Account, trade: dict[str, Any], action: str, body: Any = None
) -> Any:
    """The raw response, for the error cases."""
    return await client.post(f"/trades/{trade['id']}/{action}", json=body, headers=who.headers)


async def get_trade(client: AsyncClient, who: Account, trade_id: str) -> dict[str, Any]:
    r = await client.get(f"/trades/{trade_id}", headers=who.headers)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def accepted(client: AsyncClient, w: World) -> dict[str, Any]:
    t = await propose(client, w)
    return await act(client, w.bob, t, "accept", versionId=t["currentVersionId"])


async def confirm(
    client: AsyncClient, storage: FakeStorage, who: Account, trade: dict[str, Any]
) -> dict[str, Any]:
    r = await client.post(
        f"/trades/{trade['id']}/proof-photos/upload-url",
        json={"contentType": "image/jpeg"},
        headers=who.headers,
    )
    assert r.status_code == 201, r.text
    key = r.json()["photoKey"]
    storage.objects.add(key)
    return await act(client, who, trade, "confirm-received", photoKey=key)


async def completed(client: AsyncClient, storage: FakeStorage, w: World) -> dict[str, Any]:
    t = await accepted(client, w)
    await confirm(client, storage, w.alice, t)
    return await confirm(client, storage, w.bob, t)


# ---- proposing ----


async def test_propose_shows_each_side_its_own_view(
    client: AsyncClient, alice: Account, bob: Account, dispatched: Dispatched
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w, message="  Fancy a swap?  ")

    assert t["status"] == "proposed"
    assert [i["id"] for i in t["youGive"]] == [w.a["id"]]
    assert [i["id"] for i in t["youGet"]] == [w.b["id"]]
    assert t["youGive"][0]["title"] == "Charizard Base Set"
    assert t["youGive"][0]["estimatedValue"] == 120
    assert (t["youGive"][0]["isAvailable"], t["youGive"][0]["isChanged"]) == (True, False)
    assert t["partner"]["id"] == bob.id and t["partner"]["ratingAverage"] is None
    assert t["turn"] == "partner" and t["needsYou"] is False
    assert t["allowedActions"] == ["withdraw"]
    assert t["expiresAt"] is not None and t["acceptedAt"] is None and t["closedBy"] is None
    v = t["versions"][0]
    assert (v["number"], v["by"], v["message"]) == (1, "you", "Fancy a swap?")
    assert t["currentVersionId"] == v["id"]

    # Bob sees the mirror image and has something to do.
    mine = await get_trade(client, bob, t["id"])
    assert [i["id"] for i in mine["youGive"]] == [w.b["id"]]
    assert mine["partner"]["id"] == alice.id
    assert mine["turn"] == "you" and mine["needsYou"] is True
    assert mine["allowedActions"] == ["accept", "counter", "decline"]
    assert mine["versions"][0]["by"] == "partner"

    # …and was told, with a push after the commit.
    notes = (await client.get("/notifications", headers=bob.headers)).json()["data"]
    assert [(n["type"], n["tradeId"], n["preview"]) for n in notes] == [
        ("trade_offer_received", t["id"], "Fancy a swap?")
    ]
    assert notes[0]["link"] == f"hoardr://trades/{t['id']}"
    assert len(dispatched.pushed) == 1


async def test_propose_is_idempotent_on_the_client_id(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    tid = str(uuid.uuid4())
    first = await propose(client, w, id=tid)
    assert first["id"] == tid
    again = await client.post(
        "/trades",
        json={"id": tid, "partnerId": bob.id, "youGive": [w.a["id"]], "youGet": [w.b["id"]]},
        headers=alice.headers,
    )
    assert again.status_code == 200 and again.json()["id"] == tid
    assert len((await client.get("/notifications", headers=bob.headers)).json()["data"]) == 1

    r = await client.post(
        "/trades",
        json={"id": tid, "partnerId": alice.id, "youGive": [w.b["id"]], "youGet": [w.a["id"]]},
        headers=bob.headers,
    )
    assert_error(r, 409, "id_conflict")


async def test_propose_validation(client: AsyncClient, alice: Account, bob: Account) -> None:
    w = await world_of(client, alice, bob)
    ok = {"partnerId": bob.id, "youGive": [w.a["id"]], "youGet": [w.b["id"]]}

    async def post(**over: Any) -> Any:
        return await client.post("/trades", json={**ok, **over}, headers=alice.headers)

    assert_error(await post(partnerId=alice.id), 400, "invalid_request")
    assert_error(await post(partnerId=str(uuid.uuid4())), 404, "not_found")
    assert_error(await post(partnerId="nope"), 404, "not_found")
    assert_error(await post(youGive=[]), 400, "invalid_request")
    assert_error(await post(youGet=[w.b["id"], w.b["id"]]), 400, "invalid_request")
    assert_error(await post(youGive=[str(uuid.uuid4())] * 21), 400, "invalid_request")
    assert_error(await post(message="x" * 501), 400, "invalid_request")
    assert (await post(message="   ")).json()["versions"][0]["message"] is None


async def test_propose_rejects_items_that_cannot_be_traded(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    quiet = await make_item(
        client, bob, (await make_collection(client, bob))["id"], title="Not for trade"
    )
    private = await make_collection(client, bob, visibility="private", isTradeable=False)
    hidden = await make_item(client, bob, private["id"], title="Hidden")

    cases = {
        "not open to trade": quiet["id"],
        "private collection": hidden["id"],
        "not theirs": w.a["id"],  # asking bob for alice's own item
        "unknown": str(uuid.uuid4()),
        "not an id": "banana",
    }
    for why, bad in cases.items():
        r = await client.post(
            "/trades",
            json={"partnerId": bob.id, "youGive": [w.a["id"]], "youGet": [w.b["id"], bad]},
            headers=alice.headers,
        )
        err = assert_error(r, 409, "item_unavailable")
        assert err["details"]["itemIds"] == [bad], why
    # Offering something that isn't yours.
    r = await client.post(
        "/trades",
        json={"partnerId": bob.id, "youGive": [w.b["id"]], "youGet": [w.b["id"]]},
        headers=alice.headers,
    )
    assert_error(r, 409, "item_unavailable")


# ---- negotiating ----


async def test_counteroffer_flips_the_turn_and_numbers_versions(
    client: AsyncClient, alice: Account, bob: Account, dispatched: Dispatched
) -> None:
    w = await world_of(client, alice, bob)
    extra = await tradeable(client, bob, "Venusaur Base Set")
    t = await propose(client, w)
    first = t["currentVersionId"]

    # It's bob's turn, not alice's.
    r = await client.post(
        f"/trades/{t['id']}/counter",
        json={"youGive": [w.a["id"]], "youGet": [extra["id"]]},
        headers=alice.headers,
    )
    assert_error(r, 409, "not_your_turn")

    cid = str(uuid.uuid4())
    c = await act(
        client, bob, t, "counter", 201,
        id=cid, youGive=[w.b["id"], extra["id"]], youGet=[w.a["id"]], message="Both of mine?",
    )  # fmt: skip
    assert [v["number"] for v in c["versions"]] == [1, 2]
    assert [v["by"] for v in c["versions"]] == ["partner", "you"]
    assert c["currentVersionId"] == cid != first
    assert [i["id"] for i in c["youGive"]] == [w.b["id"], extra["id"]]
    assert c["turn"] == "partner" and c["allowedActions"] == ["withdraw"]
    # The earlier terms are kept exactly as they were.
    assert [i["id"] for i in c["versions"][0]["youGive"]] == [w.b["id"]]

    # Replaying the same counter changes nothing (200, no second notification).
    again = await client.post(
        f"/trades/{t['id']}/counter",
        json={"id": cid, "youGive": [w.b["id"], extra["id"]], "youGet": [w.a["id"]]},
        headers=bob.headers,
    )
    assert again.status_code == 200 and len(again.json()["versions"]) == 2
    types = [
        n["type"]
        for n in (await client.get("/notifications", headers=alice.headers)).json()["data"]
    ]
    assert types == ["trade_countered"]

    # Now it's alice's turn; she counters, and then it's bob's — not hers again.
    r = await client.post(
        f"/trades/{t['id']}/counter",
        json={"youGive": [w.a["id"]], "youGet": [extra["id"]]},
        headers=alice.headers,
    )
    assert r.status_code == 201
    r = await client.post(
        f"/trades/{t['id']}/counter",
        json={"youGive": [w.a["id"]], "youGet": [w.b["id"]]},
        headers=alice.headers,
    )
    assert_error(r, 409, "not_your_turn")


async def test_counter_must_change_the_items(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)
    r = await client.post(
        f"/trades/{t['id']}/counter",
        json={"youGive": [w.b["id"]], "youGet": [w.a["id"]], "message": "just words"},
        headers=bob.headers,
    )
    assert_error(r, 400, "invalid_request")


async def test_decline_and_withdraw(client: AsyncClient, alice: Account, bob: Account) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)

    assert_error(
        await client.post(f"/trades/{t['id']}/decline", headers=alice.headers), 409, "not_your_turn"
    )
    assert_error(
        await client.post(f"/trades/{t['id']}/withdraw", headers=bob.headers), 409, "not_your_turn"
    )

    d = await act(client, bob, t, "decline")
    assert (d["status"], d["closedBy"], d["allowedActions"], d["needsYou"]) == (
        "declined", "you", [], False,
    )  # fmt: skip
    assert (await get_trade(client, alice, t["id"]))["closedBy"] == "partner"
    await act(client, bob, t, "decline")  # idempotent
    assert_error(
        await call(client, bob, t, "counter", {"youGive": [w.b["id"]], "youGet": [w.a["id"]]}),
        409, "trade_closed",
    )  # fmt: skip

    t2 = await propose(client, w)
    wd = await act(client, alice, t2, "withdraw")
    assert (wd["status"], wd["closedBy"]) == ("withdrawn", "you")
    await act(client, alice, t2, "withdraw")
    assert_error(
        await client.post(
            f"/trades/{t2['id']}/accept",
            json={"versionId": t2["currentVersionId"]},
            headers=bob.headers,
        ),
        409,
        "trade_closed",
    )
    types = {
        n["type"]
        for n in (await client.get("/notifications", headers=alice.headers)).json()["data"]
    }
    assert types == {"trade_declined"}


# ---- accepting ----


async def test_accept_locks_items_and_expires_competing_offers(
    client: AsyncClient, alice: Account, bob: Account, dispatched: Dispatched
) -> None:
    w = await world_of(client, alice, bob)
    carol = await signup(client)
    carols = await tradeable(client, carol, "Pikachu Base Set")
    rival = (
        await client.post(
            "/trades",
            json={"partnerId": alice.id, "youGive": [carols["id"]], "youGet": [w.a["id"]]},
            headers=carol.headers,
        )
    ).json()
    t = await propose(client, w)

    # Not the author, and only the version you saw.
    assert_error(
        await call(client, alice, t, "accept", {"versionId": t["currentVersionId"]}),
        409, "not_your_turn",
    )  # fmt: skip
    stale = str(uuid.uuid4())
    err = assert_error(
        await call(client, bob, t, "accept", {"versionId": stale}),
        409, "offer_changed",
    )  # fmt: skip
    assert err["details"] == {"currentVersionId": t["currentVersionId"]}

    dispatched.pushed.clear()
    a = await act(client, bob, t, "accept", versionId=t["currentVersionId"])
    assert (a["status"], a["needsYou"], a["turn"], a["expiresAt"]) == ("accepted", True, None, None)
    assert a["allowedActions"] == ["confirm_received", "cancel"] and a["acceptedAt"]

    # Both items are locked: the owner sees it, and can't touch the item.
    mine = (await client.get(f"/items/{w.a['id']}", headers=alice.headers)).json()
    assert mine["activeTradeId"] == t["id"]
    r = await client.delete(f"/items/{w.a['id']}", headers=alice.headers)
    assert_error(r, 409, "item_in_trade")
    # The competing offer for the same item expired, and both of them were told.
    lost = await get_trade(client, carol, rival["id"])
    assert (lost["status"], lost["closedReason"], lost["closedBy"]) == (
        "expired", "items_unavailable", None,
    )  # fmt: skip
    types = [
        n["type"]
        for n in (await client.get("/notifications", headers=carol.headers)).json()["data"]
    ]
    assert types.count("trade_expired") == 1
    assert len(dispatched.pushed) == 3  # accepted → alice; expired → carol and alice

    # Retrying the accept after a lost response is harmless.
    pushed = len(dispatched.pushed)
    again = await call(client, bob, t, "accept", {"versionId": t["currentVersionId"]})
    assert again.status_code == 200 and again.json()["status"] == "accepted"
    assert len(dispatched.pushed) == pushed


async def test_accept_fails_when_an_item_has_left(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)
    # Alice takes hers off trade after offering it.
    r = await client.patch(
        f"/items/{w.a['id']}", json={"isOpenToTrade": False}, headers=alice.headers
    )
    assert r.status_code == 200, r.text

    seen = await get_trade(client, bob, t["id"])
    assert [i["isAvailable"] for i in seen["youGet"]] == [False]
    assert [i["isAvailable"] for i in seen["youGive"]] == [True]
    r = await call(client, bob, t, "accept", {"versionId": t["currentVersionId"]})
    err = assert_error(r, 409, "item_unavailable")
    assert err["details"]["itemIds"] == [w.a["id"]]
    assert (await get_trade(client, bob, t["id"]))["status"] == "proposed"


async def test_edits_since_the_offer_are_flagged(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)
    r = await client.patch(
        f"/items/{w.a['id']}", json={"title": "Charizard (holo)"}, headers=alice.headers
    )
    assert r.status_code == 200, r.text
    seen = await get_trade(client, bob, t["id"])
    # The terms still say what was offered; the flag says it has changed since.
    assert (seen["youGet"][0]["title"], seen["youGet"][0]["isChanged"]) == (
        "Charizard Base Set",
        True,
    )
    assert seen["youGive"][0]["isChanged"] is False


# ---- completing ----


async def test_full_lifecycle(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    storage: FakeStorage,
    session: AsyncSession,
    dispatched: Dispatched,
) -> None:
    w = await world_of(client, alice, bob)
    t = await accepted(client, w)

    # Alice confirms with a photo: waiting on bob, who has been told.
    c = await confirm(client, storage, alice, t)
    assert c["status"] == "accepted" and c["needsYou"] is False and c["allowedActions"] == []
    assert c["confirmations"]["you"]["photoUrl"].startswith("https://cdn.test/trades/")
    assert c["confirmations"]["partner"] is None
    assert len(dispatched.trade_proofs) == 1
    # Bob sees she confirmed, but not her photo until moderation approves it.
    b = await get_trade(client, bob, t["id"])
    assert b["confirmations"]["partner"]["photoUrl"] is None and b["needsYou"] is True
    await session.execute(
        update(TradeConfirmation).values(moderation_status=ModerationStatus.approved)
    )
    b = await get_trade(client, bob, t["id"])
    assert b["confirmations"]["partner"]["photoUrl"] is not None

    # Confirming again is idempotent: no second photo, no second moderation.
    again = await client.post(
        f"/trades/{t['id']}/confirm-received", json={"photoKey": "whatever"}, headers=alice.headers
    )
    assert again.status_code == 200 and len(dispatched.trade_proofs) == 1

    done = await confirm(client, storage, bob, t)
    assert done["status"] == "completed" and done["completedAt"]
    assert done["allowedActions"] == ["rate"] and done["needsYou"] is False
    # What each gave left their collection.
    for who, item in ((alice, w.a), (bob, w.b)):
        r = await client.get(f"/items/{item['id']}", headers=who.headers)
        assert_error(r, 404, "not_found")
    # …but the trade still names them.
    seen = await get_trade(client, alice, t["id"])
    assert seen["youGive"][0]["title"] == "Charizard Base Set"
    assert seen["youGive"][0]["id"] == w.a["id"] and seen["youGive"][0]["isChanged"] is False
    types = [
        n["type"]
        for n in (await client.get("/notifications", headers=alice.headers)).json()["data"]
    ]
    assert "trade_completed" in types

    # Ratings: once each, can't be changed, shown to both.
    r = await client.post(
        f"/trades/{t['id']}/rating", json={"score": 5, "comment": " Lovely "}, headers=alice.headers
    )
    assert r.status_code == 201
    assert r.json()["ratings"]["you"]["score"] == 5 and r.json()["allowedActions"] == []
    assert_error(
        await client.post(f"/trades/{t['id']}/rating", json={"score": 1}, headers=alice.headers),
        409, "already_rated",
    )  # fmt: skip
    for bad in (0, 6):
        assert_error(
            await call(client, bob, t, "rating", {"score": bad}),
            400, "invalid_request",
        )  # fmt: skip
    await act(client, bob, t, "rating", 201, score=4)
    n = (await client.get("/notifications", headers=bob.headers)).json()["data"][0]
    assert (n["type"], n["rating"], n["preview"]) == ("trade_rated", 5, "Lovely")
    final = await get_trade(client, bob, t["id"])
    assert (
        final["ratings"]["you"]["score"] == 4 and final["ratings"]["partner"]["comment"] == "Lovely"
    )

    # Reputation shows on profiles and on the partner in the trade.
    p = (await client.get(f"/users/{alice.id}", headers=bob.headers)).json()
    assert (p["ratingAverage"], p["ratingCount"], p["completedTradeCount"]) == (4.0, 1, 1)
    assert final["partner"]["ratingAverage"] == 4.0 and final["partner"]["completedTradeCount"] == 1
    user = await session.get(User, uuid.UUID(bob.id))
    assert user is not None and user.trust_score == 5.0

    # The public history, from each profile owner's side, with the partner's rating of them.
    h = (await client.get(f"/users/{alice.id}/trades", headers=bob.headers)).json()
    assert h["nextCursor"] is None and len(h["data"]) == 1
    e = h["data"][0]
    assert e["id"] == t["id"] and e["partner"]["id"] == bob.id
    assert [i["title"] for i in e["gave"]] == ["Charizard Base Set"]
    assert [i["title"] for i in e["received"]] == ["Blastoise Base Set"]
    assert e["rating"]["score"] == 4 and e["completedAt"] == done["completedAt"]
    hb = (await client.get(f"/users/{bob.id}/trades", headers=alice.headers)).json()["data"][0]
    assert [i["title"] for i in hb["gave"]] == ["Blastoise Base Set"] and hb["rating"]["score"] == 5


async def test_proof_photo_rules(
    client: AsyncClient, alice: Account, bob: Account, storage: FakeStorage
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)
    # Not before it's accepted.
    r = await client.post(
        f"/trades/{t['id']}/proof-photos/upload-url",
        json={"contentType": "image/jpeg"},
        headers=alice.headers,
    )
    assert_error(r, 409, "trade_closed")
    t = await act(client, bob, t, "accept", versionId=t["currentVersionId"])

    r = await client.post(
        f"/trades/{t['id']}/proof-photos/upload-url",
        json={"contentType": "image/png"},
        headers=alice.headers,
    )
    assert_error(r, 400, "invalid_request")
    ticket = (
        await client.post(
            f"/trades/{t['id']}/proof-photos/upload-url",
            json={"contentType": "image/jpeg"},
            headers=alice.headers,
        )
    ).json()
    key = ticket["photoKey"]
    assert key.startswith(f"trades/{t['id']}/{alice.id}/") and key.endswith(".jpg")

    async def confirm_with(who: Account, photo_key: str) -> Any:
        return await client.post(
            f"/trades/{t['id']}/confirm-received", json={"photoKey": photo_key}, headers=who.headers
        )

    # Nothing uploaded yet / someone else's key / another trade's key / junk.
    assert_error(await confirm_with(alice, key), 400, "invalid_request")
    storage.objects.add(key)
    assert_error(await confirm_with(bob, key), 400, "invalid_request")
    other = f"trades/{uuid.uuid4()}/{alice.id}/x.jpg"
    storage.objects.add(other)
    assert_error(await confirm_with(alice, other), 400, "invalid_request")
    assert_error(await confirm_with(alice, f"{key}/../x"), 400, "invalid_request")
    assert (await confirm_with(alice, key)).status_code == 200
    # Once confirmed there's nothing more to upload.
    r = await client.post(
        f"/trades/{t['id']}/proof-photos/upload-url",
        json={"contentType": "image/jpeg"},
        headers=alice.headers,
    )
    assert_error(r, 409, "trade_closed")


async def test_cancel_unlocks_items(
    client: AsyncClient, alice: Account, bob: Account, storage: FakeStorage
) -> None:
    w = await world_of(client, alice, bob)
    t = await accepted(client, w)

    r = await client.post(f"/trades/{t['id']}/cancel", json={"reason": "  "}, headers=alice.headers)
    assert_error(r, 400, "invalid_request")
    c = await act(client, alice, t, "cancel", reason="Changed my mind")
    assert c["status"] == "cancelled" and c["closedBy"] == "you" and c["allowedActions"] == []
    assert c["cancellation"]["by"] == "you" and c["cancellation"]["reason"] == "Changed my mind"
    theirs = await get_trade(client, bob, t["id"])
    assert theirs["cancellation"]["by"] == "partner" and theirs["closedBy"] == "partner"
    await act(client, alice, t, "cancel", reason="again")  # idempotent for the canceller

    for who, item in ((alice, w.a), (bob, w.b)):
        got = (await client.get(f"/items/{item['id']}", headers=who.headers)).json()
        assert got["activeTradeId"] is None
    assert (await client.delete(f"/items/{w.a['id']}", headers=alice.headers)).status_code == 204
    n = (await client.get("/notifications", headers=bob.headers)).json()["data"][0]
    assert (n["type"], n["preview"]) == ("trade_cancelled", "Changed my mind")
    assert_error(
        await client.post(f"/trades/{t['id']}/cancel", json={"reason": "x"}, headers=bob.headers),
        409, "trade_closed",
    )  # fmt: skip


async def test_cannot_cancel_after_confirming(
    client: AsyncClient, alice: Account, bob: Account, storage: FakeStorage
) -> None:
    w = await world_of(client, alice, bob)
    t = await accepted(client, w)
    await confirm(client, storage, alice, t)
    r = await client.post(
        f"/trades/{t['id']}/cancel", json={"reason": "oops"}, headers=alice.headers
    )
    assert_error(r, 409, "already_confirmed")
    # Bob hasn't confirmed, so he still can.
    assert (await act(client, bob, t, "cancel", reason="not received"))["status"] == "cancelled"


async def test_rating_needs_a_completed_trade(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    t = await accepted(client, w)
    assert_error(
        await client.post(f"/trades/{t['id']}/rating", json={"score": 5}, headers=alice.headers),
        409, "trade_closed",
    )  # fmt: skip


# ---- lists ----


async def test_boxes_and_action_count(
    client: AsyncClient, alice: Account, bob: Account, storage: FakeStorage
) -> None:
    w = await world_of(client, alice, bob)
    extra_b = await tradeable(client, bob, "Mewtwo")

    async def box(who: Account, name: str) -> list[str]:
        r = await client.get("/trades", params={"box": name}, headers=who.headers)
        assert r.status_code == 200, r.text
        return [t["id"] for t in r.json()["data"]]

    async def count(who: Account) -> int:
        return int((await client.get("/trades/action-count", headers=who.headers)).json()["count"])

    assert (await count(alice), await count(bob)) == (0, 0)
    offer = await propose(client, w)  # alice → bob
    assert await box(bob, "action") == [offer["id"]] and await box(bob, "waiting") == []
    assert await box(alice, "waiting") == [offer["id"]] and await box(alice, "action") == []
    assert (await count(alice), await count(bob)) == (0, 1)

    # Accepted: both need to confirm, so it's in both "action" boxes.
    t = await act(client, bob, offer, "accept", versionId=offer["currentVersionId"])
    assert (await count(alice), await count(bob)) == (1, 1)
    await confirm(client, storage, alice, t)
    assert await box(alice, "waiting") == [t["id"]] and await box(alice, "action") == []
    assert await box(bob, "action") == [t["id"]]
    await confirm(client, storage, bob, t)
    assert await box(alice, "closed") == [t["id"]] and await box(bob, "closed") == [t["id"]]
    assert (await count(alice), await count(bob)) == (0, 0)

    # Most recently updated first, paged.
    ids = []
    for i in range(3):
        mine = await tradeable(client, alice, f"Card {i}")
        r = await client.post(
            "/trades",
            json={"partnerId": bob.id, "youGive": [mine["id"]], "youGet": [extra_b["id"]]},
            headers=alice.headers,
        )
        ids.append(r.json()["id"])
    page1 = (await client.get("/trades?box=waiting&limit=2", headers=alice.headers)).json()
    assert [t["id"] for t in page1["data"]] == [ids[2], ids[1]] and page1["nextCursor"]
    page2 = (
        await client.get(
            f"/trades?box=waiting&limit=2&cursor={page1['nextCursor']}", headers=alice.headers
        )
    ).json()
    assert [t["id"] for t in page2["data"]] == [ids[0]] and page2["nextCursor"] is None

    assert_error(await client.get("/trades", headers=alice.headers), 400, "invalid_request")
    assert_error(
        await client.get("/trades?box=nope", headers=alice.headers), 400, "invalid_request"
    )


async def test_only_participants_can_see_a_trade(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)
    carol = await signup(client)
    assert_error(await client.get(f"/trades/{t['id']}", headers=carol.headers), 404, "not_found")
    assert_error(await client.get("/trades/not-an-id", headers=alice.headers), 404, "not_found")
    for action, body in (
        ("accept", {"versionId": t["currentVersionId"]}),
        ("decline", None),
        ("withdraw", None),
        ("cancel", {"reason": "x"}),
        ("rating", {"score": 3}),
        ("confirm-received", {"photoKey": "x"}),
    ):
        r = await client.post(f"/trades/{t['id']}/{action}", json=body, headers=carol.headers)
        assert_error(r, 404, "not_found")
    assert (await client.get("/trades?box=action", headers=carol.headers)).json()["data"] == []
    # The trade history is public, but only completed trades are in it.
    h = (await client.get(f"/users/{alice.id}/trades", headers=carol.headers)).json()
    assert h == {"data": [], "nextCursor": None}
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/trades", headers=carol.headers), 404, "not_found"
    )


async def test_history_pages_newest_first(
    client: AsyncClient, alice: Account, bob: Account, storage: FakeStorage
) -> None:
    ids = []
    for i in range(3):
        w = World(
            alice,
            bob,
            await tradeable(client, alice, f"A{i}"),
            await tradeable(client, bob, f"B{i}"),
        )
        ids.append((await completed(client, storage, w))["id"])
    r = (await client.get(f"/users/{alice.id}/trades?limit=2", headers=bob.headers)).json()
    assert [e["id"] for e in r["data"]] == [ids[2], ids[1]] and r["nextCursor"]
    r2 = (
        await client.get(
            f"/users/{alice.id}/trades?limit=2&cursor={r['nextCursor']}", headers=bob.headers
        )
    ).json()
    assert [e["id"] for e in r2["data"]] == [ids[0]] and r2["nextCursor"] is None
    p = (await client.get(f"/users/{bob.id}", headers=alice.headers)).json()
    assert (p["completedTradeCount"], p["ratingAverage"]) == (3, None)


async def test_trade_list_pages_most_recently_updated_first(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    made = [await propose(client, await world_of(client, alice, bob)) for _ in range(3)]
    got: list[str] = []
    cursor = None
    for _ in range(5):
        params: dict[str, Any] = {
            "box": "waiting",
            "limit": 2,
            **({"cursor": cursor} if cursor else {}),
        }
        page = (await client.get("/trades", params=params, headers=alice.headers)).json()
        got += [t["id"] for t in page["data"]]
        cursor = page["nextCursor"]
        if not cursor:
            break
    assert got == [t["id"] for t in reversed(made)]


async def test_rating_average_spans_raters_and_is_on_partners(
    client: AsyncClient, alice: Account, bob: Account, storage: FakeStorage
) -> None:
    carol = await signup(client)
    for rater, score in ((alice, 5), (carol, 4)):
        w = World(
            rater,
            bob,
            await tradeable(client, rater, f"From {score}"),
            await tradeable(client, bob, f"To {score}"),
        )
        done = await completed(client, storage, w)
        r = await client.post(
            f"/trades/{done['id']}/rating", json={"score": score}, headers=rater.headers
        )
        assert r.status_code == 201, r.text
    p = (await client.get(f"/users/{bob.id}", headers=alice.headers)).json()
    assert (p["ratingAverage"], p["ratingCount"], p["completedTradeCount"]) == (4.5, 2, 2)
    fresh = await propose(client, await world_of(client, alice, bob))
    assert fresh["partner"]["ratingAverage"] == 4.5 and fresh["partner"]["ratingCount"] == 2


# ---- expiry ----


async def test_unanswered_offers_expire(
    client: AsyncClient, alice: Account, bob: Account, session: AsyncSession, dispatched: Dispatched
) -> None:
    w = await world_of(client, alice, bob)
    t = await propose(client, w)
    assert (
        utcnow() + timedelta(days=13)
        < datetime.fromisoformat(t["expiresAt"])
        < utcnow() + timedelta(days=15)
    )
    await session.execute(
        update(Trade)
        .where(Trade.id == uuid.UUID(t["id"]))
        .values(expires_at=utcnow() - timedelta(minutes=1))
    )

    # The next request from either side sees it expired, and both are told.
    seen = await get_trade(client, bob, t["id"])
    assert (seen["status"], seen["closedReason"], seen["closedBy"]) == (
        "expired",
        "timed_out",
        None,
    )
    assert seen["allowedActions"] == [] and seen["expiresAt"] is None and seen["needsYou"] is False
    for who in (alice, bob):
        types = [
            n["type"]
            for n in (await client.get("/notifications", headers=who.headers)).json()["data"]
        ]
        assert types.count("trade_expired") == 1
    assert (await client.get("/trades/action-count", headers=bob.headers)).json() == {"count": 0}
    assert_error(
        await call(client, bob, t, "accept", {"versionId": t["currentVersionId"]}),
        409, "trade_closed",
    )  # fmt: skip


async def test_the_sweep_expires_everyones_stale_offers(
    client: AsyncClient, alice: Account, bob: Account, session: AsyncSession
) -> None:
    w = await world_of(client, alice, bob)
    stale = await propose(client, w)
    fresh_item = await tradeable(client, alice, "Fresh")
    fresh = await propose(client, w, give=[fresh_item["id"]])
    await session.execute(
        update(Trade)
        .where(Trade.id == uuid.UUID(stale["id"]))
        .values(expires_at=utcnow() - timedelta(hours=1))
    )
    notes = await trades_service.expire_stale(session)
    assert len(notes) == 2 and {n.trade_id for n in notes} == {uuid.UUID(stale["id"])}
    statuses = {t.id: t.status for t in (await session.scalars(select(Trade))).all()}
    assert statuses[uuid.UUID(stale["id"])] == "expired"
    assert statuses[uuid.UUID(fresh["id"])] == "proposed"
    assert (await session.scalar(select(Notification.id).limit(1))) is not None
