import uuid

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.collection.models import Item, ItemPhoto
from tests.conftest import (
    Account,
    Dispatched,
    FakeStorage,
    assert_error,
    make_collection,
    make_item,
)


async def test_item_shape_and_validation(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    item = await make_item(client, alice, c["id"], title="X-Wing", estimatedValue=85, notes="boxed")
    assert set(item) == {
        "id",
        "collectionId",
        "catalogItemId",
        "title",
        "notes",
        "conditionGrade",
        "estimatedValue",
        "isOpenToTrade",
        "activeTradeId",
        "tags",
        "photos",
        "createdAt",
    }
    no_grade = await client.post(
        f"/collections/{c['id']}/items", json={"title": "x"}, headers=alice.headers
    )
    assert assert_error(no_grade, 400, "invalid_request")["details"] == {
        "conditionGrade": "required for physical items"
    }
    negative = await client.post(
        f"/collections/{c['id']}/items",
        json={"title": "x", "conditionGrade": "mint", "estimatedValue": -1},
        headers=alice.headers,
    )
    assert_error(negative, 400, "invalid_request")
    digital = await make_collection(client, alice, itemKind="digital")
    assert (await make_item(client, alice, digital["id"], conditionGrade=None))[
        "conditionGrade"
    ] is None


async def test_open_to_trade_needs_tradeable_collection(
    client: AsyncClient, alice: Account
) -> None:
    c = await make_collection(client, alice, isTradeable=False)
    r = await client.post(
        f"/collections/{c['id']}/items",
        json={"title": "x", "conditionGrade": "mint", "isOpenToTrade": True},
        headers=alice.headers,
    )
    assert_error(r, 400, "invalid_request")


async def test_item_replay(client: AsyncClient, alice: Account, bob: Account) -> None:
    c = await make_collection(client, alice)
    iid = str(uuid.uuid4())
    body = {"id": iid, "title": "x", "conditionGrade": "mint"}
    assert (
        await client.post(f"/collections/{c['id']}/items", json=body, headers=alice.headers)
    ).status_code == 201
    assert (
        await client.post(f"/collections/{c['id']}/items", json=body, headers=alice.headers)
    ).status_code == 200
    bc = await make_collection(client, bob)
    assert_error(
        await client.post(f"/collections/{bc['id']}/items", json=body, headers=bob.headers),
        409,
        "id_conflict",
    )


async def test_move_clears_tags_and_requires_condition(client: AsyncClient, alice: Account) -> None:
    games = await make_collection(client, alice, itemKind="digital")
    shelf = await make_collection(client, alice)
    cat = (
        await client.post(
            f"/collections/{games['id']}/tag-categories",
            json={"name": "Genre"},
            headers=alice.headers,
        )
    ).json()
    val = (
        await client.post(
            f"/tag-categories/{cat['id']}/values", json={"label": "RPG"}, headers=alice.headers
        )
    ).json()
    item = await make_item(
        client,
        alice,
        games["id"],
        conditionGrade=None,
        tags=[{"categoryId": cat["id"], "valueId": val["id"]}],
    )

    no_grade = await client.patch(
        f"/items/{item['id']}", json={"collectionId": shelf["id"]}, headers=alice.headers
    )
    assert_error(no_grade, 400, "invalid_request")
    moved = await client.patch(
        f"/items/{item['id']}",
        json={"collectionId": shelf["id"], "conditionGrade": "loose"},
        headers=alice.headers,
    )
    assert moved.status_code == 200
    assert moved.json()["collectionId"] == shelf["id"] and moved.json()["tags"] == []


async def test_retagging_in_place(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    cat = (
        await client.post(
            f"/collections/{c['id']}/tag-categories", json={"name": "Rarity"}, headers=alice.headers
        )
    ).json()
    a = (
        await client.post(
            f"/tag-categories/{cat['id']}/values", json={"label": "A"}, headers=alice.headers
        )
    ).json()
    b = (
        await client.post(
            f"/tag-categories/{cat['id']}/values", json={"label": "B"}, headers=alice.headers
        )
    ).json()
    item = await make_item(
        client, alice, c["id"], tags=[{"categoryId": cat["id"], "valueId": a["id"]}]
    )
    r = await client.patch(
        f"/items/{item['id']}",
        json={"tags": [{"categoryId": cat["id"], "valueId": b["id"]}]},
        headers=alice.headers,
    )
    assert r.json()["tags"] == [{"categoryId": cat["id"], "valueId": b["id"]}]
    dup = await client.patch(
        f"/items/{item['id']}",
        json={
            "tags": [
                {"categoryId": cat["id"], "valueId": a["id"]},
                {"categoryId": cat["id"], "valueId": b["id"]},
            ]
        },
        headers=alice.headers,
    )
    assert_error(dup, 400, "invalid_request")


async def test_locked_item(
    client: AsyncClient, alice: Account, bob: Account, session: AsyncSession
) -> None:
    c = await make_collection(client, alice)
    other = await make_collection(client, alice)
    item = await make_item(client, alice, c["id"], isOpenToTrade=True)
    trade_id = uuid.uuid4()
    await session.execute(
        update(Item).where(Item.id == uuid.UUID(item["id"])).values(active_trade_id=trade_id)
    )
    for body in ({"isOpenToTrade": False}, {"collectionId": other["id"]}):
        assert_error(
            await client.patch(f"/items/{item['id']}", json=body, headers=alice.headers),
            409,
            "item_in_trade",
        )
    assert_error(
        await client.delete(f"/items/{item['id']}", headers=alice.headers), 409, "item_in_trade"
    )
    assert (
        await client.patch(f"/items/{item['id']}", json={"notes": "fine"}, headers=alice.headers)
    ).status_code == 200
    # Only the owner learns about the trade.
    assert (await client.get(f"/items/{item['id']}", headers=alice.headers)).json()[
        "activeTradeId"
    ] == str(trade_id)
    assert (await client.get(f"/items/{item['id']}", headers=bob.headers)).json()[
        "activeTradeId"
    ] is None


async def test_item_idor(client: AsyncClient, alice: Account, bob: Account) -> None:
    c = await make_collection(client, alice)
    private = await make_collection(client, alice, visibility="private")
    item = await make_item(client, alice, c["id"])
    hidden = await make_item(client, alice, private["id"])
    assert (await client.get(f"/items/{item['id']}", headers=bob.headers)).status_code == 200
    assert_error(await client.get(f"/items/{hidden['id']}", headers=bob.headers), 404, "not_found")
    assert_error(
        await client.patch(f"/items/{item['id']}", json={"title": "mine"}, headers=bob.headers),
        404,
        "not_found",
    )
    assert_error(await client.delete(f"/items/{item['id']}", headers=bob.headers), 404, "not_found")
    bc = await make_collection(client, bob)
    assert_error(
        await client.patch(
            f"/items/{(await make_item(client, bob, bc['id']))['id']}",
            json={"collectionId": c["id"]},
            headers=bob.headers,
        ),
        400,
        "invalid_request",
    )


async def test_photo_flow_and_moderation_visibility(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    storage: FakeStorage,
    dispatched: Dispatched,
    session: AsyncSession,
) -> None:
    c = await make_collection(client, alice)
    item = await make_item(client, alice, c["id"])
    bad_type = await client.post(
        f"/items/{item['id']}/photos/upload-url",
        json={"contentType": "image/png"},
        headers=alice.headers,
    )
    assert_error(bad_type, 400, "invalid_request")
    ticket = await client.post(
        f"/items/{item['id']}/photos/upload-url",
        json={"contentType": "image/jpeg"},
        headers=alice.headers,
    )
    assert ticket.status_code == 201
    key = ticket.json()["photoKey"]
    assert key.startswith(f"items/{item['id']}/")

    not_uploaded = await client.post(
        f"/items/{item['id']}/photos", json={"photoKey": key}, headers=alice.headers
    )
    assert_error(not_uploaded, 400, "invalid_request")
    storage.objects.add(key)
    attached = await client.post(
        f"/items/{item['id']}/photos", json={"photoKey": key}, headers=alice.headers
    )
    assert attached.status_code == 201
    photo = attached.json()
    assert photo["moderationStatus"] == "pending" and photo["url"] == f"https://cdn.test/{key}"
    assert dispatched.moderated == [uuid.UUID(photo["id"])]
    assert_error(
        await client.post(
            f"/items/{item['id']}/photos", json={"photoKey": key}, headers=alice.headers
        ),
        400,
        "invalid_request",
    )

    # Another item's key can't be attached here.
    other = await make_item(client, alice, c["id"])
    assert_error(
        await client.post(
            f"/items/{other['id']}/photos", json={"photoKey": key}, headers=alice.headers
        ),
        400,
        "invalid_request",
    )

    # Pending photos are the owner's only — in the item and in the collection cover.
    assert (
        len((await client.get(f"/items/{item['id']}", headers=alice.headers)).json()["photos"]) == 1
    )
    assert (await client.get(f"/items/{item['id']}", headers=bob.headers)).json()["photos"] == []
    assert (await client.get(f"/collections/{c['id']}", headers=bob.headers)).json()[
        "coverPhotoUrl"
    ] is None
    assert (await client.get(f"/collections/{c['id']}", headers=alice.headers)).json()[
        "coverPhotoUrl"
    ] == photo["url"]
    await session.execute(update(ItemPhoto).values(moderation_status="approved"))
    assert (
        len((await client.get(f"/items/{item['id']}", headers=bob.headers)).json()["photos"]) == 1
    )

    assert (
        await client.delete(f"/items/{item['id']}/photos/{photo['id']}", headers=alice.headers)
    ).status_code == 204
    assert dispatched.deleted == [key]
    assert_error(
        await client.delete(f"/items/{item['id']}/photos/{photo['id']}", headers=alice.headers),
        404,
        "not_found",
    )
