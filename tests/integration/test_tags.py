import uuid

from httpx import AsyncClient

from tests.conftest import Account, assert_error, make_collection, make_item


async def _category(
    client: AsyncClient, who: Account, collection_id: str, name: str = "Rarity"
) -> dict:  # type: ignore[type-arg]
    r = await client.post(
        f"/collections/{collection_id}/tag-categories", json={"name": name}, headers=who.headers
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


async def _value(client: AsyncClient, who: Account, category_id: str, label: str) -> dict:  # type: ignore[type-arg]
    r = await client.post(
        f"/tag-categories/{category_id}/values", json={"label": label}, headers=who.headers
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


async def test_category_and_value_lifecycle(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    cat = await _category(client, alice, c["id"])
    assert cat["values"] == []
    common = await _value(client, alice, cat["id"], "Common")
    rare = await _value(client, alice, cat["id"], "Rare")
    assert (common["position"], rare["position"]) == (0, 1)
    assert_error(
        await client.post(
            f"/tag-categories/{cat['id']}/values", json={"label": "rare"}, headers=alice.headers
        ),
        409,
        "name_taken",
    )
    assert_error(
        await client.post(
            f"/collections/{c['id']}/tag-categories", json={"name": "RARITY"}, headers=alice.headers
        ),
        409,
        "name_taken",
    )

    reordered = await client.put(
        f"/tag-categories/{cat['id']}/values/order",
        json={"valueIds": [rare["id"], common["id"]]},
        headers=alice.headers,
    )
    assert [v["label"] for v in reordered.json()["values"]] == ["Rare", "Common"]
    assert_error(
        await client.put(
            f"/tag-categories/{cat['id']}/values/order",
            json={"valueIds": [rare["id"]]},
            headers=alice.headers,
        ),
        400,
        "invalid_request",
    )

    renamed = await client.patch(
        f"/tag-categories/{cat['id']}/values/{common['id']}",
        json={"label": "Uncommon"},
        headers=alice.headers,
    )
    assert renamed.json()["label"] == "Uncommon"

    assert (
        await client.delete(
            f"/tag-categories/{cat['id']}/values/{rare['id']}", headers=alice.headers
        )
    ).status_code == 204
    listed = (
        await client.get(f"/collections/{c['id']}/tag-categories", headers=alice.headers)
    ).json()["data"]
    assert listed[0]["values"] == [{"id": common["id"], "label": "Uncommon", "position": 0}]


async def test_value_replay(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    cat = await _category(client, alice, c["id"])
    vid = str(uuid.uuid4())
    first = await client.post(
        f"/tag-categories/{cat['id']}/values", json={"id": vid, "label": "A"}, headers=alice.headers
    )
    again = await client.post(
        f"/tag-categories/{cat['id']}/values", json={"id": vid, "label": "A"}, headers=alice.headers
    )
    assert (first.status_code, again.status_code) == (201, 200)


async def test_deleting_tags_removes_them_from_items(client: AsyncClient, alice: Account) -> None:
    c = await make_collection(client, alice)
    cat = await _category(client, alice, c["id"])
    val = await _value(client, alice, cat["id"], "Holo")
    item = await make_item(
        client, alice, c["id"], tags=[{"categoryId": cat["id"], "valueId": val["id"]}]
    )
    assert item["tags"] == [{"categoryId": cat["id"], "valueId": val["id"]}]
    assert (
        await client.delete(f"/tag-categories/{cat['id']}", headers=alice.headers)
    ).status_code == 204
    assert (await client.get(f"/items/{item['id']}", headers=alice.headers)).json()["tags"] == []


async def test_tag_writes_are_owner_only(client: AsyncClient, alice: Account, bob: Account) -> None:
    c = await make_collection(client, alice)
    cat = await _category(client, alice, c["id"])
    # Public collection: Bob can read categories but not change them.
    assert (
        await client.get(f"/collections/{c['id']}/tag-categories", headers=bob.headers)
    ).status_code == 200
    assert_error(
        await client.patch(f"/tag-categories/{cat['id']}", json={"name": "x"}, headers=bob.headers),
        404,
        "not_found",
    )
    assert_error(
        await client.post(
            f"/tag-categories/{cat['id']}/values", json={"label": "x"}, headers=bob.headers
        ),
        404,
        "not_found",
    )
    assert_error(
        await client.delete(f"/tag-categories/{cat['id']}", headers=bob.headers), 404, "not_found"
    )
