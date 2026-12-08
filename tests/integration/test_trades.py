import uuid
from datetime import timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.modules.collection.models import Item
from app.modules.trades.models import TradeConfirmation, TradeVersion
from app.modules.users.models import ModerationStatus
from tests.conftest import (
    Account,
    Dispatched,
    FakeStorage,
    assert_error,
    make_collection,
    make_item,
    signup,
)

Json = dict[str, Any]


async def listing(client: AsyncClient, who: Account, title: str = "Thing", **body: Any) -> str:
    """An item open to trade, in its own public, tradeable collection. Returns its id."""
    c = await make_collection(client, who)
    body.setdefault("isOpenToTrade", True)
    return str((await make_item(client, who, c["id"], title=title, **body))["id"])


async def propose(
    client: AsyncClient,
    who: Account,
    partner: Account,
    give: list[str],
    get: list[str],
    **extra: Any,
) -> Json:
    body = {"partnerId": partner.id, "youGive": give, "youGet": get, **extra}
    r = await client.post("/trades", json=body, headers=who.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def act(client: AsyncClient, who: Account, trade_id: str, action: str, **body: Any) -> Any:
    return await client.post(f"/trades/{trade_id}/{action}", json=body or None, headers=who.headers)


async def ok(client: AsyncClient, who: Account, trade_id: str, action: str, **body: Any) -> Json:
    r = await act(client, who, trade_id, action, **body)
    assert r.status_code in (200, 201), r.text
    return dict(r.json())


async def fetch(client: AsyncClient, who: Account, trade_id: str) -> Json:
    r = await client.get(f"/trades/{trade_id}", headers=who.headers)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def accept(client: AsyncClient, who: Account, trade: Json) -> Json:
    return await ok(client, who, trade["id"], "accept", versionId=trade["currentVersionId"])


async def confirm(client: AsyncClient, storage: FakeStorage, who: Account, trade_id: str) -> Json:
    r = await act(client, who, trade_id, "proof-photos/upload-url", contentType="image/jpeg")
    assert r.status_code == 201, r.text
    key = r.json()["photoKey"]
    storage.objects.add(key)
    return await ok(client, who, trade_id, "confirm-received", photoKey=key)


async def inbox(client: AsyncClient, who: Account) -> list[Json]:
    r = await client.get("/notifications", headers=who.headers)
    return list(r.json()["data"])


async def completed_trade(
    client: AsyncClient, storage: FakeStorage, alice: Account, bob: Account
) -> tuple[Json, str, str]:
    a_item, b_item = await listing(client, alice, "Alice's"), await listing(client, bob, "Bob's")
    trade = await propose(client, alice, bob, [a_item], [b_item])
    await accept(client, bob, trade)
    await confirm(client, storage, alice, trade["id"])
    done = await confirm(client, storage, bob, trade["id"])
    return done, a_item, b_item


# ---- proposing ----


async def test_propose_shape_and_both_sides(
    client: AsyncClient, dispatched: Dispatched, alice: Account, bob: Account
) -> None:
    a_item = await listing(client, alice, "Charizard", conditionGrade="near_mint")
    b_item = await listing(client, bob, "Blastoise")
    trade = await propose(client, alice, bob, [a_item], [b_item], message="  Swap?  ")

    assert trade["status"] == "proposed" and trade["partner"]["id"] == bob.id
    assert (
        trade["partner"]["ratingAverage"] is None and trade["partner"]["completedTradeCount"] == 0
    )
    assert [i["id"] for i in trade["youGive"]] == [a_item]
    assert [i["id"] for i in trade["youGet"]] == [b_item]
    assert trade["youGive"][0]["conditionGrade"] == "near_mint"
    assert trade["youGive"][0]["isAvailable"] and not trade["youGive"][0]["isChanged"]
    (v,) = trade["versions"]
    assert v["number"] == 1 and v["by"] == "you" and v["message"] == "Swap?"
    assert trade["currentVersionId"] == v["id"]
    assert trade["turn"] == "partner" and trade["needsYou"] is False
    assert trade["allowedActions"] == ["withdraw"]
    assert trade["closedBy"] is None and trade["closedReason"] is None
    assert trade["confirmations"] == {"you": None, "partner": None}
    assert trade["cancellation"] is None and trade["ratings"] == {"you": None, "partner": None}
    assert trade["expiresAt"] is not None and trade["acceptedAt"] is None

    # ...and from the recipient's side everything is mirrored.
    theirs = await fetch(client, bob, trade["id"])
    assert [i["id"] for i in theirs["youGive"]] == [b_item]
    assert [i["id"] for i in theirs["youGet"]] == [a_item]
    assert theirs["versions"][0]["by"] == "partner" and theirs["partner"]["id"] == alice.id
    assert theirs["turn"] == "you" and theirs["needsYou"] is True
    assert theirs["allowedActions"] == ["accept", "counter", "decline"]

    (n,) = await inbox(client, bob)
    assert n["type"] == "trade_offer_received" and n["actor"]["id"] == alice.id
    assert n["tradeId"] == trade["id"] and n["preview"] == "Swap?"
    assert n["link"] == f"hoardr://trades/{trade['id']}"
    assert dispatched.pushed == [uuid.UUID(n["id"])]


async def test_propose_is_idempotent_on_client_id(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    a_item, b_item = await listing(client, alice), await listing(client, bob)
    tid = str(uuid.uuid4())
    first = await propose(client, alice, bob, [a_item], [b_item], id=tid)
    assert first["id"] == tid
    body = {"id": tid, "partnerId": bob.id, "youGive": [a_item], "youGet": [b_item]}
    again = await client.post("/trades", json=body, headers=alice.headers)
    assert again.status_code == 200 and again.json()["id"] == tid
    assert len(await inbox(client, bob)) == 1  # no second notification

    # Someone else's id is a conflict, not a replay.
    assert_error(await client.post("/trades", json=body, headers=bob.headers), 409, "id_conflict")


async def test_propose_validation(client: AsyncClient, alice: Account, bob: Account) -> None:
    a_item, b_item = await listing(client, alice), await listing(client, bob)

    def post(**over: Any) -> Any:
        body = {"partnerId": bob.id, "youGive": [a_item], "youGet": [b_item], **over}
        return client.post("/trades", json=body, headers=alice.headers)

    assert_error(await post(partnerId=alice.id), 400, "invalid_request")
    assert_error(await post(partnerId=str(uuid.uuid4())), 404, "not_found")
    assert_error(await post(partnerId="nope"), 404, "not_found")
    assert_error(await post(youGive=[]), 400, "invalid_request")
    assert_error(await post(youGet=[b_item, b_item]), 400, "invalid_request")
    assert_error(
        await post(youGive=[a_item] * 1 + [str(uuid.uuid4())] * 21), 400, "invalid_request"
    )
    assert_error(await post(message="x" * 501), 400, "invalid_request")
    assert_error(
        await client.post("/trades", json={}, headers=alice.headers), 400, "invalid_request"
    )
    assert_error(await client.post("/trades", json={}), 401, "unauthorized")


async def test_propose_rejects_items_that_cant_be_traded(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    mine, theirs = await listing(client, alice), await listing(client, bob)
    closed = await listing(client, bob, "Closed", isOpenToTrade=False)
    stranger = await signup(client)
    elses = await listing(client, stranger)
    private = await make_collection(client, bob, visibility="private", isTradeable=False)
    hidden = (await make_item(client, bob, private["id"], title="Hidden"))["id"]

    async def attempt(give: list[str], get: list[str]) -> Json:
        r = await client.post(
            "/trades",
            json={"partnerId": bob.id, "youGive": give, "youGet": get},
            headers=alice.headers,
        )
        return assert_error(r, 409, "item_unavailable")

    # not open to trade, in a private collection, not the partner's, or not mine
    assert (await attempt([mine], [closed]))["details"] == {"itemIds": [closed]}
    assert (await attempt([mine], [hidden]))["details"] == {"itemIds": [hidden]}
    assert (await attempt([mine], [elses]))["details"] == {"itemIds": [elses]}
    assert (await attempt([theirs], [theirs]))["details"] == {"itemIds": [theirs]}
    junk = "not-a-uuid"
    assert (await attempt([mine], [theirs, junk]))["details"] == {"itemIds": [junk]}
    # Nothing was created along the way.
    r = await client.get("/trades", params={"box": "waiting"}, headers=alice.headers)
    assert r.json() == {"data": [], "nextCursor": None}


# ---- negotiating ----


async def test_counter_flow(client: AsyncClient, alice: Account, bob: Account) -> None:
    a1, a2 = await listing(client, alice, "A1"), await listing(client, alice, "A2")
    b1, b2 = await listing(client, bob, "B1"), await listing(client, bob, "B2")
    trade = await propose(client, alice, bob, [a1], [b1])

    # It's bob's turn, so alice can't counter her own offer.
    assert_error(
        await act(client, alice, trade["id"], "counter", youGive=[a1, a2], youGet=[b1]),
        409,
        "not_your_turn",
    )
    # Same items is no counteroffer.
    assert_error(
        await act(client, bob, trade["id"], "counter", youGive=[b1], youGet=[a1]),
        400,
        "invalid_request",
    )
    vid = str(uuid.uuid4())
    countered = await ok(
        client, bob, trade["id"], "counter", id=vid, youGive=[b1, b2], youGet=[a1], message="+B2"
    )
    assert [v["number"] for v in countered["versions"]] == [1, 2]
    assert countered["currentVersionId"] == vid and countered["versions"][1]["by"] == "you"
    assert [i["id"] for i in countered["youGive"]] == [b1, b2]
    assert countered["turn"] == "partner" and countered["allowedActions"] == ["withdraw"]

    r = await act(client, bob, trade["id"], "counter", id=vid, youGive=[b1, b2], youGet=[a1])
    assert r.status_code == 200 and r.json()["currentVersionId"] == vid  # replay
    assert_error(
        await act(client, alice, trade["id"], "counter", id=vid, youGive=[a1], youGet=[b1]),
        409,
        "id_conflict",
    )

    mine = await fetch(client, alice, trade["id"])
    assert mine["turn"] == "you" and mine["needsYou"] and mine["versions"][1]["by"] == "partner"
    assert [i["id"] for i in mine["youGet"]] == [b1, b2]
    types = [n["type"] for n in await inbox(client, alice)]
    assert types == ["trade_countered"]

    # Back and forth: alice counters again with a2 instead.
    again = await ok(client, alice, trade["id"], "counter", youGive=[a2], youGet=[b1, b2])
    assert again["versions"][2]["number"] == 3 and again["turn"] == "partner"


async def test_decline_and_withdraw(client: AsyncClient, alice: Account, bob: Account) -> None:
    a_item, b_item = await listing(client, alice), await listing(client, bob)
    t1 = await propose(client, alice, bob, [a_item], [b_item])
    t2 = await propose(client, alice, bob, [a_item], [b_item])

    # Only the side whose turn it is can decline; only the other side can withdraw.
    assert_error(await act(client, alice, t1["id"], "decline"), 409, "not_your_turn")
    assert_error(await act(client, bob, t1["id"], "withdraw"), 409, "not_your_turn")

    declined = await ok(client, bob, t1["id"], "decline")
    assert declined["status"] == "declined" and declined["closedBy"] == "you"
    assert declined["allowedActions"] == [] and declined["turn"] is None
    assert (await fetch(client, alice, t1["id"]))["closedBy"] == "partner"
    assert (await ok(client, bob, t1["id"], "decline"))["status"] == "declined"  # idempotent
    assert_error(await act(client, alice, t1["id"], "withdraw"), 409, "trade_closed")
    assert_error(await act(client, alice, t1["id"], "decline"), 409, "trade_closed")
    assert_error(
        await act(client, bob, t1["id"], "accept", versionId=t1["currentVersionId"]),
        409,
        "trade_closed",
    )

    withdrawn = await ok(client, alice, t2["id"], "withdraw")
    assert withdrawn["status"] == "withdrawn" and withdrawn["closedBy"] == "you"
    assert (await ok(client, alice, t2["id"], "withdraw"))["status"] == "withdrawn"
    assert_error(await act(client, bob, t2["id"], "decline"), 409, "trade_closed")
    kinds = sorted(n["type"] for n in await inbox(client, alice) + await inbox(client, bob))
    assert kinds == [
        "trade_declined",
        "trade_offer_received",
        "trade_offer_received",
        "trade_withdrawn",
    ]


async def test_boxes_and_action_count(client: AsyncClient, alice: Account, bob: Account) -> None:
    a1, a2 = await listing(client, alice), await listing(client, alice)
    b1, b2 = await listing(client, bob), await listing(client, bob)
    t1 = await propose(client, alice, bob, [a1], [b1])
    t2 = await propose(client, alice, bob, [a2], [b2])
    await ok(client, bob, t2["id"], "decline")

    async def ids(who: Account, box: str) -> list[str]:
        r = await client.get("/trades", params={"box": box}, headers=who.headers)
        assert r.status_code == 200, r.text
        return [t["id"] for t in r.json()["data"]]

    async def count(who: Account) -> int:
        return int((await client.get("/trades/action-count", headers=who.headers)).json()["count"])

    assert await ids(bob, "action") == [t1["id"]] and await count(bob) == 1
    assert await ids(alice, "action") == [] and await count(alice) == 0
    assert await ids(alice, "waiting") == [t1["id"]] and await ids(bob, "waiting") == []
    assert await ids(alice, "closed") == [t2["id"]] == await ids(bob, "closed")

    await accept(client, bob, t1)  # accepted + unconfirmed needs both of them
    assert await ids(alice, "action") == [t1["id"]] and await count(alice) == 1
    assert await ids(bob, "action") == [t1["id"]] and await count(bob) == 1

    assert_error(
        await client.get("/trades", params={"box": "nope"}, headers=alice.headers),
        400,
        "invalid_request",
    )
    assert_error(await client.get("/trades", headers=alice.headers), 400, "invalid_request")


async def test_trade_list_paginates_most_recently_updated_first(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    made = []
    for _ in range(3):
        made.append(
            await propose(
                client, alice, bob, [await listing(client, alice)], [await listing(client, bob)]
            )
        )
    got = []
    cursor = None
    while True:
        params: dict[str, Any] = {"box": "waiting", "limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = (await client.get("/trades", params=params, headers=alice.headers)).json()
        got += [t["id"] for t in page["data"]]
        cursor = page["nextCursor"]
        if not cursor:
            break
    assert got == [t["id"] for t in reversed(made)]


# ---- accepting ----


async def test_accept_locks_items_and_expires_competing_offers(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    carol = await signup(client)
    a_item, b_item = await listing(client, alice, "Alice's"), await listing(client, bob, "Bob's")
    c_item = await listing(client, carol, "Carol's")
    main = await propose(client, alice, bob, [a_item], [b_item])
    rival = await propose(client, carol, bob, [c_item], [b_item])  # also wants Bob's item
    other = await propose(client, carol, alice, [c_item], [a_item])  # and Alice's
    unrelated_item = await listing(client, bob, "Else")
    unrelated = await propose(client, carol, bob, [c_item], [unrelated_item])

    # Accepting is the recipient's call, on the terms they saw.
    assert_error(
        await act(client, alice, main["id"], "accept", versionId=main["currentVersionId"]),
        409,
        "not_your_turn",
    )
    assert_error(
        await act(client, bob, main["id"], "accept", versionId=str(uuid.uuid4())),
        409,
        "offer_changed",
    )
    assert_error(await act(client, bob, main["id"], "accept"), 400, "invalid_request")

    accepted = await accept(client, bob, main)
    assert accepted["status"] == "accepted" and accepted["acceptedAt"] is not None
    assert accepted["turn"] is None and accepted["needsYou"] is True
    assert accepted["allowedActions"] == ["confirm_received", "cancel"]
    # Retrying after a lost response gives the same answer.
    assert (await accept(client, bob, main))["status"] == "accepted"

    for item_id, owner in ((a_item, alice), (b_item, bob)):
        r = await client.get(f"/items/{item_id}", headers=owner.headers)
        assert r.json()["activeTradeId"] == main["id"]
        assert_error(
            await client.patch(
                f"/items/{item_id}", json={"isOpenToTrade": False}, headers=owner.headers
            ),
            409,
            "item_in_trade",
        )

    # Every other open offer containing those items is expired, silently for the items'
    # owners' sake: both sides are told. Unrelated offers carry on.
    for trade in (rival, other):
        t = await fetch(client, carol, trade["id"])
        assert t["status"] == "expired" and t["closedReason"] == "items_unavailable"
        assert t["closedBy"] is None and t["allowedActions"] == []
    assert (await fetch(client, carol, unrelated["id"]))["status"] == "proposed"
    expired = [n for n in await inbox(client, carol) if n["type"] == "trade_expired"]
    assert len(expired) == 2 and {n["tradeId"] for n in expired} == {rival["id"], other["id"]}
    assert "trade_accepted" in [n["type"] for n in await inbox(client, alice)]

    # The items can't go into new offers while locked.
    r = await client.post(
        "/trades",
        json={"partnerId": bob.id, "youGive": [c_item], "youGet": [b_item]},
        headers=carol.headers,
    )
    assert_error(r, 409, "item_unavailable")
    r = await client.get(f"/users/{bob.id}/tradeable-items", headers=carol.headers)
    locked = next(i for i in r.json()["data"] if i["id"] == b_item)
    assert locked["isAvailable"] is False


async def test_accept_fails_when_an_item_stopped_being_tradeable(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    a_item, b_item, b2 = (
        await listing(client, alice),
        await listing(client, bob),
        await listing(client, bob),
    )
    trade = await propose(client, alice, bob, [a_item], [b_item])
    countered = await ok(client, bob, trade["id"], "counter", youGive=[b_item, b2], youGet=[a_item])
    r = await client.patch(f"/items/{a_item}", json={"isOpenToTrade": False}, headers=alice.headers)
    assert r.status_code == 200, r.text

    seen = await fetch(client, alice, trade["id"])
    # Only the live terms say so; past versions always show their items as available.
    assert [i["isAvailable"] for i in seen["youGive"]] == [False]
    assert [i["isAvailable"] for i in seen["youGet"]] == [True, True]
    assert [i["isAvailable"] for i in seen["versions"][0]["youGive"]] == [True]
    assert [i["isAvailable"] for i in seen["versions"][1]["youGive"]] == [False]
    err = assert_error(
        await act(client, alice, trade["id"], "accept", versionId=countered["currentVersionId"]),
        409,
        "item_unavailable",
    )
    assert err["details"] == {"itemIds": [a_item]}
    assert (await fetch(client, alice, trade["id"]))["status"] == "proposed"


async def test_edited_items_are_flagged_but_keep_their_snapshot(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    a_item, b_item = await listing(client, alice, "Original"), await listing(client, bob)
    trade = await propose(client, alice, bob, [a_item], [b_item])
    await client.patch(f"/items/{a_item}", json={"title": "Renamed"}, headers=alice.headers)
    seen = await fetch(client, bob, trade["id"])
    (item,) = seen["youGet"]
    assert item["title"] == "Original" and item["isChanged"] is True
    assert seen["youGive"][0]["isChanged"] is False


# ---- completing ----


async def test_full_lifecycle_to_completion_and_history(
    client: AsyncClient,
    dispatched: Dispatched,
    storage: FakeStorage,
    session: AsyncSession,
    alice: Account,
    bob: Account,
) -> None:
    a_item, b_item = await listing(client, alice, "Alice's"), await listing(client, bob, "Bob's")
    trade = await propose(client, alice, bob, [a_item], [b_item])
    await accept(client, bob, trade)

    # No confirmation without an uploaded proof photo.
    r = await act(client, alice, trade["id"], "proof-photos/upload-url", contentType="image/png")
    assert_error(r, 400, "invalid_request")
    assert_error(
        await act(client, alice, trade["id"], "confirm-received", photoKey="nope"),
        400,
        "invalid_request",
    )
    r = await act(client, alice, trade["id"], "proof-photos/upload-url", contentType="image/jpeg")
    ticket = r.json()
    assert r.status_code == 201 and ticket["photoKey"].startswith(
        f"trades/{trade['id']}/{alice.id}/"
    )
    assert_error(  # signed up, never uploaded
        await act(client, alice, trade["id"], "confirm-received", photoKey=ticket["photoKey"]),
        400,
        "invalid_request",
    )
    storage.objects.add(ticket["photoKey"])
    # ...and the key must be one of *your* tickets for *this* trade.
    foreign = f"trades/{trade['id']}/{bob.id}/{uuid.uuid4().hex}.jpg"
    storage.objects.add(foreign)
    assert_error(
        await act(client, alice, trade["id"], "confirm-received", photoKey=foreign),
        400,
        "invalid_request",
    )

    first = await ok(client, alice, trade["id"], "confirm-received", photoKey=ticket["photoKey"])
    assert first["status"] == "accepted" and first["needsYou"] is False
    assert first["confirmations"]["you"]["photoUrl"] == f"https://cdn.test/{ticket['photoKey']}"
    assert first["confirmations"]["partner"] is None and first["allowedActions"] == []
    assert dispatched.trade_proofs == [(uuid.UUID(trade["id"]), uuid.UUID(alice.id))]
    # Retrying after a lost response changes nothing (and doesn't re-moderate).
    again = await ok(client, alice, trade["id"], "confirm-received", photoKey=ticket["photoKey"])
    assert again["confirmations"]["you"] is not None and len(dispatched.trade_proofs) == 1
    assert_error(
        await act(client, alice, trade["id"], "proof-photos/upload-url", contentType="image/jpeg"),
        409,
        "trade_closed",
    )
    assert "trade_confirmed" in [n["type"] for n in await inbox(client, bob)]

    # Bob sees alice's confirmation, but her photo only once moderation approves it.
    assert (await fetch(client, bob, trade["id"]))["confirmations"]["partner"]["photoUrl"] is None
    await session.execute(
        update(TradeConfirmation).values(moderation_status=ModerationStatus.approved)
    )
    seen = await fetch(client, bob, trade["id"])
    assert seen["confirmations"]["partner"]["photoUrl"] == f"https://cdn.test/{ticket['photoKey']}"
    assert seen["needsYou"] is True and seen["allowedActions"] == ["confirm_received", "cancel"]

    done = await confirm(client, storage, bob, trade["id"])
    assert done["status"] == "completed" and done["completedAt"] is not None
    assert done["allowedActions"] == ["rate"] and done["needsYou"] is False
    assert "trade_completed" in [n["type"] for n in await inbox(client, alice)]

    # What each side gave left their collection; the trade still shows it.
    assert (
        await session.scalar(
            select(Item).where(Item.id.in_([uuid.UUID(a_item), uuid.UUID(b_item)]))
        )
        is None
    )
    for who, item_id in ((alice, a_item), (bob, b_item)):
        assert (await client.get(f"/items/{item_id}", headers=who.headers)).status_code == 404
    assert [i["title"] for i in done["youGive"]] == ["Bob's"]
    assert [i["title"] for i in done["youGet"]] == ["Alice's"]
    assert (await fetch(client, alice, trade["id"]))["youGive"][0]["isChanged"] is False

    # Completed trades show up on both profiles, from each owner's side.
    for owner, partner, gave, received in (
        (alice, bob, "Alice's", "Bob's"),
        (bob, alice, "Bob's", "Alice's"),
    ):
        r = await client.get(f"/users/{owner.id}/trades", headers=partner.headers)
        (entry,) = r.json()["data"]
        assert entry["id"] == trade["id"] and entry["partner"]["id"] == partner.id
        assert [i["title"] for i in entry["gave"]] == [gave]
        assert [i["title"] for i in entry["received"]] == [received]
        assert entry["rating"] is None and entry["completedAt"] == done["completedAt"]
        profile = (await client.get(f"/users/{owner.id}", headers=partner.headers)).json()
        assert profile["completedTradeCount"] == 1
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/trades", headers=bob.headers), 404, "not_found"
    )


async def test_trade_history_only_lists_completed_and_paginates(
    client: AsyncClient, storage: FakeStorage, alice: Account, bob: Account
) -> None:
    ids = [(await completed_trade(client, storage, alice, bob))[0]["id"] for _ in range(3)]
    open_trade = await propose(
        client, alice, bob, [await listing(client, alice)], [await listing(client, bob)]
    )
    got = []
    cursor = None
    for _ in range(5):
        params: dict[str, Any] = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (
            await client.get(f"/users/{alice.id}/trades", params=params, headers=bob.headers)
        ).json()
        got += [e["id"] for e in page["data"]]
        cursor = page["nextCursor"]
        if not cursor:
            break
    assert got == list(reversed(ids)) and open_trade["id"] not in got


# ---- cancelling ----


async def test_cancel_unlocks_items(
    client: AsyncClient, storage: FakeStorage, alice: Account, bob: Account
) -> None:
    a_item, b_item = await listing(client, alice), await listing(client, bob)
    trade = await propose(client, alice, bob, [a_item], [b_item])
    assert_error(await act(client, alice, trade["id"], "cancel", reason="x"), 409, "trade_closed")
    await accept(client, bob, trade)

    assert_error(await act(client, alice, trade["id"], "cancel"), 400, "invalid_request")
    assert_error(
        await act(client, alice, trade["id"], "cancel", reason="  "), 400, "invalid_request"
    )
    cancelled = await ok(client, alice, trade["id"], "cancel", reason="  Can't meet up  ")
    assert cancelled["status"] == "cancelled" and cancelled["closedBy"] == "you"
    assert cancelled["cancellation"]["by"] == "you"
    assert cancelled["cancellation"]["reason"] == "Can't meet up"
    assert cancelled["allowedActions"] == []
    assert (await fetch(client, bob, trade["id"]))["cancellation"]["by"] == "partner"
    # Idempotent for whoever cancelled; a closed trade for anyone else.
    assert (await ok(client, alice, trade["id"], "cancel", reason="again"))["status"] == "cancelled"
    assert_error(
        await act(client, bob, trade["id"], "cancel", reason="me too"), 409, "trade_closed"
    )
    assert_error(
        await act(client, bob, trade["id"], "confirm-received", photoKey="k"), 409, "trade_closed"
    )

    for item_id, owner in ((a_item, alice), (b_item, bob)):
        assert (await client.get(f"/items/{item_id}", headers=owner.headers)).json()[
            "activeTradeId"
        ] is None
    (n,) = [n for n in await inbox(client, bob) if n["type"] == "trade_cancelled"]
    assert n["preview"] == "Can't meet up"
    # Free again: the items can go into a new offer.
    await propose(client, alice, bob, [a_item], [b_item])


async def test_cannot_cancel_after_confirming_receipt(
    client: AsyncClient, storage: FakeStorage, alice: Account, bob: Account
) -> None:
    trade = await propose(
        client, alice, bob, [await listing(client, alice)], [await listing(client, bob)]
    )
    await accept(client, bob, trade)
    await confirm(client, storage, alice, trade["id"])
    assert_error(
        await act(client, alice, trade["id"], "cancel", reason="changed my mind"),
        409,
        "already_confirmed",
    )
    # Bob hasn't confirmed, so he still can.
    assert (await ok(client, bob, trade["id"], "cancel", reason="not received"))[
        "status"
    ] == "cancelled"


# ---- rating ----


async def test_rating(
    client: AsyncClient, storage: FakeStorage, session: AsyncSession, alice: Account, bob: Account
) -> None:
    trade, _, _ = await completed_trade(client, storage, alice, bob)
    tid = trade["id"]
    bad = {"score": 0}, {"score": 6}, {"score": "5"}, {}, {"score": 5, "comment": "x" * 501}
    for body in bad:
        assert_error(await act(client, alice, tid, "rating", **body), 400, "invalid_request")

    r = await act(client, alice, tid, "rating", score=5, comment="  Great!  ")
    assert r.status_code == 201, r.text
    rated = r.json()
    assert rated["ratings"]["you"]["score"] == 5 and rated["ratings"]["you"]["comment"] == "Great!"
    assert rated["ratings"]["partner"] is None and rated["allowedActions"] == []
    assert_error(await act(client, alice, tid, "rating", score=1), 409, "already_rated")
    assert (await fetch(client, bob, tid))["ratings"]["partner"]["score"] == 5
    assert (await fetch(client, bob, tid))["allowedActions"] == ["rate"]

    (n,) = [n for n in await inbox(client, bob) if n["type"] == "trade_rated"]
    assert n["rating"] == 5 and n["preview"] == "Great!"

    await ok(client, bob, tid, "rating", score=2)
    profile = (await client.get(f"/users/{bob.id}", headers=alice.headers)).json()
    assert profile["ratingAverage"] == 5.0 and profile["ratingCount"] == 1
    assert (await client.get("/me", headers=bob.headers)).json()["trustScore"] == 5.0
    assert (await client.get("/me", headers=alice.headers)).json()["trustScore"] == 2.0
    # Alice sees what bob gave her in the history on her profile.
    (entry,) = (await client.get(f"/users/{alice.id}/trades", headers=bob.headers)).json()["data"]
    assert entry["rating"]["score"] == 2
    (entry,) = (await client.get(f"/users/{bob.id}/trades", headers=alice.headers)).json()["data"]
    assert entry["rating"]["score"] == 5 and entry["rating"]["comment"] == "Great!"


async def test_rating_average_and_partner_reputation(
    client: AsyncClient, storage: FakeStorage, alice: Account, bob: Account
) -> None:
    carol = await signup(client)
    for rater, score in ((alice, 5), (carol, 4)):
        trade, _, _ = await completed_trade(client, storage, rater, bob)
        await ok(client, rater, trade["id"], "rating", score=score)
    profile = (await client.get(f"/users/{bob.id}", headers=alice.headers)).json()
    assert profile["ratingAverage"] == 4.5 and profile["ratingCount"] == 2
    assert profile["completedTradeCount"] == 2

    # Trade partners carry the same numbers.
    fresh = await propose(
        client, alice, bob, [await listing(client, alice)], [await listing(client, bob)]
    )
    assert fresh["partner"]["ratingAverage"] == 4.5 and fresh["partner"]["ratingCount"] == 2
    assert fresh["partner"]["completedTradeCount"] == 2


async def test_cannot_rate_before_completion(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    trade = await propose(
        client, alice, bob, [await listing(client, alice)], [await listing(client, bob)]
    )
    assert_error(await act(client, alice, trade["id"], "rating", score=5), 409, "trade_closed")
    await accept(client, bob, trade)
    assert_error(await act(client, alice, trade["id"], "rating", score=5), 409, "trade_closed")


# ---- access and expiry ----


async def test_only_participants_can_see_or_touch_a_trade(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    eve = await signup(client)
    trade = await propose(
        client, alice, bob, [await listing(client, alice)], [await listing(client, bob)]
    )
    tid = trade["id"]
    assert_error(await client.get(f"/trades/{tid}", headers=eve.headers), 404, "not_found")
    for action, body in (
        ("counter", {"youGive": [str(uuid.uuid4())], "youGet": [str(uuid.uuid4())]}),
        ("accept", {"versionId": trade["currentVersionId"]}),
        ("decline", None),
        ("withdraw", None),
        ("proof-photos/upload-url", {"contentType": "image/jpeg"}),
        ("confirm-received", {"photoKey": "k"}),
        ("cancel", {"reason": "x"}),
        ("rating", {"score": 5}),
    ):
        r = await client.post(f"/trades/{tid}/{action}", json=body, headers=eve.headers)
        assert_error(r, 404, "not_found")
    for bogus in (str(uuid.uuid4()), "nope"):
        assert_error(await client.get(f"/trades/{bogus}", headers=alice.headers), 404, "not_found")
    # Nothing happened to it.
    assert (await fetch(client, alice, tid))["status"] == "proposed"
    r = await client.get("/trades", params={"box": "waiting"}, headers=eve.headers)
    assert r.json()["data"] == []
    assert (await client.get("/trades/action-count", headers=eve.headers)).json() == {"count": 0}
    assert_error(await client.get(f"/trades/{tid}"), 401, "unauthorized")


async def test_unanswered_offers_expire_after_14_days(
    client: AsyncClient, session: AsyncSession, alice: Account, bob: Account
) -> None:
    a1, a2 = await listing(client, alice), await listing(client, alice)
    b1, b2 = await listing(client, bob), await listing(client, bob)
    stale = await propose(client, alice, bob, [a1], [b1])
    fresh = await propose(client, alice, bob, [a2], [b2])
    # A counteroffer restarts the clock, so only the *latest* version's age counts.
    await ok(client, bob, stale["id"], "counter", youGive=[b1, b2], youGet=[a1])
    await session.execute(
        update(TradeVersion)
        .where(TradeVersion.trade_id == uuid.UUID(stale["id"]))
        .values(created_at=utcnow() - timedelta(days=15))
    )
    await session.execute(
        update(TradeVersion)
        .where(TradeVersion.trade_id == uuid.UUID(fresh["id"]))
        .values(created_at=utcnow() - timedelta(days=13))
    )

    r = await client.get("/trades", params={"box": "closed"}, headers=alice.headers)
    (expired,) = r.json()["data"]
    assert expired["id"] == stale["id"] and expired["status"] == "expired"
    assert expired["closedReason"] == "timed_out" and expired["closedBy"] is None
    assert expired["expiresAt"] is None and expired["allowedActions"] == []
    assert (await fetch(client, alice, fresh["id"]))["status"] == "proposed"
    assert (await fetch(client, alice, fresh["id"]))["expiresAt"] is not None
    # Both sides are told, with the partner as the actor.
    for who, partner in ((alice, bob), (bob, alice)):
        (n,) = [n for n in await inbox(client, who) if n["type"] == "trade_expired"]
        assert n["tradeId"] == stale["id"] and n["actor"]["id"] == partner.id
    assert_error(
        await act(client, alice, stale["id"], "accept", versionId=stale["currentVersionId"]),
        409,
        "trade_closed",
    )
