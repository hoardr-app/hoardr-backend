import uuid

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.collection.models import Item
from tests.conftest import Account, Dispatched, assert_error, make_collection, make_item


async def test_create_defaults_and_list(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice, name="LEGO")
    assert c["visibility"] == "public" and c["isTradeable"] and c["itemKind"] == "physical"
    assert c["itemCount"] == 0 and c["totalEstimatedValue"] == 0 and c["coverPhotoUrl"] is None
    second = await make_collection(client, alice, name="Games")
    r = await client.get("/collections", headers=alice.headers)
    assert [x["id"] for x in r.json()["data"]] == [second["id"], c["id"]]  # newest first


async def test_private_defaults_to_untradeable_and_rejects_tradeable(
    client: AsyncClient, alice: Account
) -> None:
    c = await make_collection(client, alice, visibility="private")
    assert c["isTradeable"] is False
    r = await client.post(
        "/collections",
        json={"name": "X", "visibility": "private", "isTradeable": True},
        headers=alice.headers,
    )
    assert_error(r, 400, "invalid_request")


async def test_name_rules(client: AsyncClient, alice: Account, bob: Account) -> None:
    await make_collection(client, alice, name="Cards")
    r = await client.post("/collections", json={"name": " cards "}, headers=alice.headers)
    assert_error(r, 409, "collection_name_taken")
    assert_error(
        await client.post("/collections", json={"name": "   "}, headers=alice.headers),
        400,
        "invalid_request",
    )
    await make_collection(client, bob, name="Cards")  # per user


async def test_client_id_replay_and_conflict(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    cid = str(uuid.uuid4())
    first = await client.post("/collections", json={"id": cid, "name": "A"}, headers=alice.headers)
    assert first.status_code == 201 and first.json()["id"] == cid
    replay = await client.post("/collections", json={"id": cid, "name": "A"}, headers=alice.headers)
    assert replay.status_code == 200 and replay.json()["id"] == cid
    stolen = await client.post("/collections", json={"id": cid, "name": "B"}, headers=bob.headers)
    assert_error(stolen, 409, "id_conflict")
    bad = await client.post(
        "/collections", json={"id": "not-a-uuid", "name": "C"}, headers=alice.headers
    )
    assert_error(bad, 400, "invalid_request")


async def test_visibility_and_idor(client: AsyncClient, alice: Account, bob: Account) -> None:
    public = await make_collection(client, alice)
    private = await make_collection(client, alice, visibility="private")
    assert (
        await client.get(f"/collections/{public['id']}", headers=bob.headers)
    ).status_code == 200
    for path in ("", "/items", "/stats", "/tag-categories"):
        assert_error(
            await client.get(f"/collections/{private['id']}{path}", headers=bob.headers),
            404,
            "not_found",
        )
    # Writes on someone else's (even public) collection are 404s.
    assert_error(
        await client.patch(f"/collections/{public['id']}", json={"name": "x"}, headers=bob.headers),
        404,
        "not_found",
    )
    assert_error(
        await client.delete(f"/collections/{public['id']}", headers=bob.headers), 404, "not_found"
    )
    assert_error(
        await client.post(
            f"/collections/{public['id']}/items",
            json={"title": "x", "conditionGrade": "mint"},
            headers=bob.headers,
        ),
        404,
        "not_found",
    )
    assert_error(
        await client.get("/collections/not-a-uuid", headers=alice.headers), 404, "not_found"
    )


async def test_update_takes_items_off_trade(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    item = await make_item(client, alice, c["id"], isOpenToTrade=True)
    r = await client.patch(
        f"/collections/{c['id']}",
        json={"visibility": "private", "isTradeable": False},
        headers=alice.headers,
    )
    assert r.status_code == 200 and r.json()["visibility"] == "private"
    got = await client.get(f"/items/{item['id']}", headers=alice.headers)
    assert got.json()["isOpenToTrade"] is False
    assert_error(
        await client.patch(
            f"/collections/{c['id']}", json={"isTradeable": True}, headers=alice.headers
        ),
        400,
        "invalid_request",
    )
    assert_error(
        await client.patch(f"/collections/{c['id']}", json={"name": None}, headers=alice.headers),
        400,
        "invalid_request",
    )


async def test_locked_items_block_hiding_and_deleting(
    client: AsyncClient, alice: Account, session: AsyncSession
) -> None:
    c = await make_collection(client, alice)
    item = await make_item(client, alice, c["id"], isOpenToTrade=True)
    await session.execute(
        update(Item).where(Item.id == uuid.UUID(item["id"])).values(active_trade_id=uuid.uuid4())
    )
    assert_error(
        await client.patch(
            f"/collections/{c['id']}", json={"isTradeable": False}, headers=alice.headers
        ),
        409,
        "item_in_trade",
    )
    assert_error(
        await client.delete(f"/collections/{c['id']}", headers=alice.headers), 409, "item_in_trade"
    )
    assert (
        await client.patch(
            f"/collections/{c['id']}", json={"name": "Renamed"}, headers=alice.headers
        )
    ).status_code == 200


async def test_stats_and_totals(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    await make_item(client, alice, c["id"], estimatedValue=10.5, isOpenToTrade=True)
    await make_item(client, alice, c["id"], estimatedValue=4)
    await make_item(client, alice, c["id"])
    stats = (await client.get(f"/collections/{c['id']}/stats", headers=alice.headers)).json()
    assert stats == {
        "itemCount": 3,
        "totalEstimatedValue": 14.5,
        "openToTradeCount": 1,
        "completionPercent": None,
    }
    got = (await client.get(f"/collections/{c['id']}", headers=alice.headers)).json()
    assert got["itemCount"] == 3 and got["totalEstimatedValue"] == 14.5


async def test_delete_cascades_and_schedules_photo_cleanup(
    client: AsyncClient,
    alice: Account,
    storage,
    dispatched: Dispatched,  # type: ignore[no-untyped-def]
) -> None:
    c = await make_collection(client, alice)
    item = await make_item(client, alice, c["id"])
    ticket = (
        await client.post(
            f"/items/{item['id']}/photos/upload-url",
            json={"contentType": "image/jpeg"},
            headers=alice.headers,
        )
    ).json()
    storage.objects.add(ticket["photoKey"])
    await client.post(
        f"/items/{item['id']}/photos", json={"photoKey": ticket["photoKey"]}, headers=alice.headers
    )

    assert (
        await client.delete(f"/collections/{c['id']}", headers=alice.headers)
    ).status_code == 204
    assert_error(await client.get(f"/items/{item['id']}", headers=alice.headers), 404, "not_found")
    assert dispatched.deleted == [ticket["photoKey"]]
