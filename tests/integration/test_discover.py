import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models import CatalogItem, CatalogSource
from app.modules.collection.models import Item
from tests.conftest import Account, assert_error, make_collection, make_item, signup


async def want(client: AsyncClient, who: Account, **body: Any) -> dict[str, Any]:
    r = await client.post("/wishlist", json=body, headers=who.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def tradeable(client: AsyncClient, who: Account, title: str, **body: Any) -> dict[str, Any]:
    col = await make_collection(client, who, name=f"Shelf {uuid.uuid4().hex[:6]}")
    return await make_item(client, who, col["id"], title=title, isOpenToTrade=True, **body)


async def catalog_entry(session: AsyncSession, name: str) -> CatalogItem:
    entry = CatalogItem(source=CatalogSource.manual, external_id=uuid.uuid4().hex, name=name)
    session.add(entry)
    await session.flush()
    return entry


# ---- wishlist ----


async def test_wishlist_crud_and_ordering(client: AsyncClient, alice: Account) -> None:
    low = await want(client, alice, title="Low thing", priority="low")
    normal = await want(client, alice, title="Normal thing")
    high = await want(client, alice, title="High thing", priority="high", notes="  must have ")
    assert high["notes"] == "must have" and high["catalogItemId"] is None
    assert (
        high["catalogItem"] is None and high["matchCount"] == 0 and normal["priority"] == "normal"
    )

    r = await client.get("/wishlist", headers=alice.headers)
    assert [e["id"] for e in r.json()["data"]] == [high["id"], normal["id"], low["id"]]

    r = await client.patch(
        f"/wishlist/{low['id']}",
        json={"title": "Renamed", "priority": "high", "notes": None},
        headers=alice.headers,
    )
    assert r.status_code == 200, r.text
    assert (r.json()["title"], r.json()["priority"], r.json()["notes"]) == ("Renamed", "high", None)
    ids = [e["id"] for e in (await client.get("/wishlist", headers=alice.headers)).json()["data"]]
    assert ids == [high["id"], low["id"], normal["id"]]  # high first, newest first within

    assert (
        await client.delete(f"/wishlist/{normal['id']}", headers=alice.headers)
    ).status_code == 204
    assert_error(
        await client.delete(f"/wishlist/{normal['id']}", headers=alice.headers), 404, "not_found"
    )


async def test_wishlist_validation(
    client: AsyncClient, alice: Account, session: AsyncSession
) -> None:
    entry = await catalog_entry(session, "Zelda")
    for body in (
        {},
        {"title": "a", "catalogItemId": str(entry.id)},
        {"title": "   "},
        {"title": "x" * 121},
        {"title": "!!!"},
        {"title": "ok", "priority": "urgent"},
        {"title": "ok", "notes": "n" * 301},
        {"catalogItemId": str(uuid.uuid4())},
        {"catalogItemId": "nope"},
    ):
        r = await client.post("/wishlist", json=body, headers=alice.headers)
        assert_error(r, 400, "invalid_request")


async def test_catalog_want_and_duplicates(
    client: AsyncClient, alice: Account, session: AsyncSession
) -> None:
    entry = await catalog_entry(session, "Zelda: Tears of the Kingdom")
    w = await want(client, alice, catalogItemId=str(entry.id))
    assert w["title"] == entry.name and w["catalogItem"]["id"] == str(entry.id)
    r = await client.post("/wishlist", json={"catalogItemId": str(entry.id)}, headers=alice.headers)
    err = assert_error(r, 409, "already_wanted")
    assert err["details"] == {"wishlistEntryId": w["id"]}
    r = await client.patch(f"/wishlist/{w['id']}", json={"title": "x"}, headers=alice.headers)
    assert_error(r, 400, "invalid_request")  # catalog wants take the catalog's name

    t = await want(client, alice, title="Millennium Falcon")
    r = await client.post(
        "/wishlist", json={"title": "  millennium-FALCON "}, headers=alice.headers
    )
    assert assert_error(r, 409, "already_wanted")["details"] == {"wishlistEntryId": t["id"]}
    other = await want(client, alice, title="Something else")
    r = await client.patch(
        f"/wishlist/{other['id']}", json={"title": "Millennium falcon"}, headers=alice.headers
    )
    assert_error(r, 409, "already_wanted")


async def test_wishlist_replay_conflict_and_ownership(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    wid = str(uuid.uuid4())
    first = await client.post("/wishlist", json={"id": wid, "title": "A"}, headers=alice.headers)
    assert first.status_code == 201
    again = await client.post("/wishlist", json={"id": wid, "title": "A"}, headers=alice.headers)
    assert again.status_code == 200 and again.json()["id"] == wid
    stolen = await client.post("/wishlist", json={"id": wid, "title": "B"}, headers=bob.headers)
    assert_error(stolen, 409, "id_conflict")
    assert_error(
        await client.patch(f"/wishlist/{wid}", json={"notes": "x"}, headers=bob.headers),
        404,
        "not_found",
    )
    assert_error(await client.delete(f"/wishlist/{wid}", headers=bob.headers), 404, "not_found")
    assert_error(
        await client.patch("/wishlist/zzz", json={}, headers=bob.headers), 404, "not_found"
    )
    # bob can read it though (wishlists are public)
    r = await client.get(f"/users/{alice.id}/wishlist", headers=bob.headers)
    assert [e["id"] for e in r.json()["data"]] == [wid]
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/wishlist", headers=bob.headers), 404, "not_found"
    )


# ---- tradeable items ----


async def test_tradeable_lists(
    client: AsyncClient, session: AsyncSession, alice: Account, bob: Account
) -> None:
    a = await tradeable(client, alice, "Open one")
    b = await tradeable(client, alice, "Locked one")
    await session.execute(
        update(Item).where(Item.id == uuid.UUID(b["id"])).values(active_trade_id=uuid.uuid4())
    )
    closed = await make_collection(client, alice, name="Closed")
    await make_item(client, alice, closed["id"], title="Not offered")
    private = await make_collection(client, alice, name="Priv", visibility="private")
    await make_item(client, alice, private["id"], title="Private", isOpenToTrade=False)

    for url, who in (("/me/tradeable-items", alice), (f"/users/{alice.id}/tradeable-items", bob)):
        r = await client.get(url, headers=who.headers)
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert [(i["id"], i["isAvailable"]) for i in data] == [(b["id"], False), (a["id"], True)]
        assert set(data[0]) == {
            "id",
            "title",
            "conditionGrade",
            "estimatedValue",
            "photoUrl",
            "isAvailable",
            "isChanged",
        }
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/tradeable-items", headers=bob.headers),
        404,
        "not_found",
    )


# ---- matching ----


async def test_match_count_and_user_wishlist(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await tradeable(client, bob, "LEGO Millennium Falcon UCS 75192")
    mine = await want(client, alice, title="Millennium Falcon")
    nothing = await want(client, alice, title="Pokemon Charizard")
    r = await client.get("/wishlist", headers=alice.headers)
    counts = {e["id"]: e["matchCount"] for e in r.json()["data"]}
    assert counts == {mine["id"]: 1, nothing["id"]: 0}
    # on bob's view of alice's list, matchCount counts bob's items matching alice's wants
    r = await client.get(f"/users/{alice.id}/wishlist", headers=bob.headers)
    assert {e["id"]: e["matchCount"] for e in r.json()["data"]} == {mine["id"]: 1, nothing["id"]: 0}
    # your own items never count on your own list
    await tradeable(client, alice, "Millennium Falcon")
    r = await client.get("/wishlist", headers=alice.headers)
    assert {e["id"]: e["matchCount"] for e in r.json()["data"]}[mine["id"]] == 1


async def test_suggested_matches_mutual_and_one_sided(
    client: AsyncClient, session: AsyncSession, alice: Account, bob: Account
) -> None:
    carol = await signup(client)
    # alice wants a Falcon (bob has one) and bob wants a Charizard (alice has one) → mutual
    falcon = await tradeable(client, bob, "LEGO Millennium Falcon UCS 75192")
    zard = await tradeable(client, alice, "Charizard holo card")
    w_falcon = await want(client, alice, title="Millennium Falcon")
    w_zard = await want(client, bob, title="Charizard")
    # carol has something alice wants, wants nothing alice has → one-sided
    await want(client, alice, title="Game Boy Color")
    gbc = await tradeable(client, carol, "Game Boy Color purple")
    # and nobody matches this one
    await tradeable(client, carol, "Unrelated doorstop")

    r = await client.get("/matches/suggested", headers=alice.headers)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert [m["user"]["id"] for m in data] == [bob.id, carol.id]  # mutual first
    mutual, one_sided = data
    assert mutual["isMutual"] is True and one_sided["isMutual"] is False
    assert set(mutual["user"]) == {
        "id",
        "displayName",
        "avatarUrl",
        "ratingAverage",
        "ratingCount",
        "completedTradeCount",
    }
    (they,) = mutual["theyHave"]
    assert they["item"]["id"] == falcon["id"] and they["wishlistEntryId"] == w_falcon["id"]
    assert they["wantTitle"] == "Millennium Falcon" and they["matchKind"] == "title"
    assert 0.5 <= they["similarity"] <= 1
    (you,) = mutual["youHave"]
    assert you["item"]["id"] == zard["id"] and you["wishlistEntryId"] == w_zard["id"]
    assert one_sided["youHave"] == [] and one_sided["theyHave"][0]["item"]["id"] == gbc["id"]

    # bob sees the mirror image
    r = await client.get("/matches/suggested", headers=bob.headers)
    (m,) = r.json()["data"]
    assert m["user"]["id"] == alice.id and m["isMutual"] is True

    # locked items are not available → no longer match
    await session.execute(
        update(Item).where(Item.id == uuid.UUID(falcon["id"])).values(active_trade_id=uuid.uuid4())
    )
    r = await client.get("/matches/suggested", headers=alice.headers)
    bob_entry = next(m for m in r.json()["data"] if m["user"]["id"] == bob.id)
    assert bob_entry["theyHave"] == [] and bob_entry["isMutual"] is False


async def test_catalog_matching_rules(
    client: AsyncClient, session: AsyncSession, alice: Account, bob: Account
) -> None:
    totk = await catalog_entry(session, "Zelda: Tears of the Kingdom")
    botw = await catalog_entry(session, "Zelda: Breath of the Wild")
    # bob's item names a *different* catalog entry, with a near-identical title → no match
    await tradeable(client, bob, "Zelda: Tears of the Kingdom", catalogItemId=str(botw.id))
    await want(client, alice, catalogItemId=str(totk.id))
    assert (await client.get("/matches/suggested", headers=alice.headers)).json()["data"] == []
    # same catalog entry (whatever the title) → catalog match, similarity 1
    same = await tradeable(client, bob, "TotK sealed", catalogItemId=str(totk.id))
    (m,) = (await client.get("/matches/suggested", headers=alice.headers)).json()["data"]
    assert [(x["item"]["id"], x["matchKind"], x["similarity"]) for x in m["theyHave"]] == [
        (same["id"], "catalog", 1.0)
    ]
    # a catalog want still matches an item without a catalog entry by title
    loose = await tradeable(client, bob, "Zelda Tears of the Kingdom boxed")
    (m,) = (await client.get("/matches/suggested", headers=alice.headers)).json()["data"]
    assert {x["item"]["id"]: x["matchKind"] for x in m["theyHave"]} == {
        same["id"]: "catalog",
        loose["id"]: "title",
    }
    assert m["theyHave"][0]["item"]["id"] == same["id"]  # best first


async def test_matches_empty_and_auth(client: AsyncClient, alice: Account) -> None:
    r = await client.get("/matches/suggested", headers=alice.headers)
    assert r.status_code == 200 and r.json() == {"data": []}
    assert_error(await client.get("/matches/suggested"), 401, "unauthorized")
