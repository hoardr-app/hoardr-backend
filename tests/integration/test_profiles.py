import uuid

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import ModerationStatus, User
from tests.conftest import (
    Account,
    Dispatched,
    FakeStorage,
    assert_error,
    make_collection,
    signup,
)


async def rename(client: AsyncClient, who: Account, name: str) -> None:
    r = await client.patch("/me", json={"displayName": name}, headers=who.headers)
    assert r.status_code == 200, r.text


# ---- profile ----


async def test_profile_of_other_and_self(client: AsyncClient, alice: Account, bob: Account) -> None:
    await client.patch("/me", json={"bio": "Hoarding"}, headers=bob.headers)
    r = await client.get(f"/users/{bob.id}", headers=alice.headers)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["id"] == bob.id and p["bio"] == "Hoarding" and p["isMe"] is False
    assert p["followerCount"] == p["followingCount"] == p["postCount"] == 0
    assert p["isFollowing"] is False and p["isBlocked"] is False
    assert p["ratingAverage"] is None and p["ratingCount"] == 0 and p["completedTradeCount"] == 0
    assert "email" not in p
    me = (await client.get(f"/users/{alice.id}", headers=alice.headers)).json()
    assert me["isMe"] is True and me["isFollowing"] is False


async def test_profile_404s(client: AsyncClient, alice: Account) -> None:
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}", headers=alice.headers), 404, "not_found"
    )
    assert_error(await client.get("/users/nope", headers=alice.headers), 404, "not_found")
    assert_error(await client.get(f"/users/{alice.id}"), 401, "unauthorized")


# ---- follows ----


async def test_follow_unfollow_idempotent_with_counts(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    for _ in range(2):  # second call is a no-op
        r = await client.put(f"/users/{bob.id}/follow", headers=alice.headers)
        assert r.status_code == 200, r.text
        assert r.json()["isFollowing"] is True and r.json()["followerCount"] == 1
    mine = (await client.get(f"/users/{alice.id}", headers=bob.headers)).json()
    assert mine["followingCount"] == 1 and mine["followerCount"] == 0
    for _ in range(2):
        r = await client.delete(f"/users/{bob.id}/follow", headers=alice.headers)
        assert r.status_code == 200
        assert r.json()["isFollowing"] is False and r.json()["followerCount"] == 0


async def test_cannot_follow_yourself_or_unknown(client: AsyncClient, alice: Account) -> None:
    assert_error(
        await client.put(f"/users/{alice.id}/follow", headers=alice.headers), 400, "invalid_request"
    )
    assert_error(
        await client.put(f"/users/{uuid.uuid4()}/follow", headers=alice.headers), 404, "not_found"
    )
    assert_error(
        await client.delete(f"/users/{uuid.uuid4()}/follow", headers=alice.headers),
        404,
        "not_found",
    )


async def test_follower_and_following_lists(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    carol = await signup(client)
    await rename(client, bob, "Bob")
    await rename(client, carol, "Carol")
    await client.put(f"/users/{alice.id}/follow", headers=bob.headers)
    await client.put(f"/users/{alice.id}/follow", headers=carol.headers)
    await client.put(f"/users/{carol.id}/follow", headers=alice.headers)  # alice follows carol

    r = await client.get(f"/users/{alice.id}/followers", headers=alice.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [u["id"] for u in body["data"]] == [carol.id, bob.id]  # most recent first
    assert [u["isFollowing"] for u in body["data"]] == [True, False]  # from the viewer's side
    assert body["nextCursor"] is None
    assert set(body["data"][0]) == {"id", "displayName", "avatarUrl", "isFollowing"}

    r = await client.get(f"/users/{alice.id}/following", headers=bob.headers)
    assert [u["id"] for u in r.json()["data"]] == [carol.id]
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/followers", headers=bob.headers), 404, "not_found"
    )


async def test_followers_pagination(client: AsyncClient, alice: Account) -> None:
    fans = [await signup(client) for _ in range(3)]
    for f in fans:
        await client.put(f"/users/{alice.id}/follow", headers=f.headers)
    first = (await client.get(f"/users/{alice.id}/followers?limit=2", headers=alice.headers)).json()
    assert [u["id"] for u in first["data"]] == [fans[2].id, fans[1].id] and first["nextCursor"]
    second = (
        await client.get(
            f"/users/{alice.id}/followers?limit=2&cursor={first['nextCursor']}",
            headers=alice.headers,
        )
    ).json()
    assert [u["id"] for u in second["data"]] == [fans[0].id] and second["nextCursor"] is None
    bad = await client.get(f"/users/{alice.id}/followers?limit=0", headers=alice.headers)
    assert_error(bad, 400, "invalid_request")
    bad = await client.get(f"/users/{alice.id}/followers?cursor=zzz", headers=alice.headers)
    assert_error(bad, 400, "invalid_request")


# ---- search ----


async def test_search_users(client: AsyncClient, alice: Account, bob: Account) -> None:
    await rename(client, alice, "Zelda Fan")
    await rename(client, bob, "Zed 100%")
    carol = await signup(client)
    await rename(client, carol, "Carol")
    r = await client.get("/users?q=ZE", headers=carol.headers)
    assert r.status_code == 200, r.text
    assert {u["id"] for u in r.json()["data"]} == {alice.id, bob.id}
    # excludes yourself
    r = await client.get("/users?q=zel", headers=alice.headers)
    assert r.json()["data"] == []
    # LIKE wildcards are literal
    r = await client.get("/users?q=%25", headers=carol.headers)
    assert [u["id"] for u in r.json()["data"]] == [bob.id]
    r = await client.get("/users?q=_", headers=carol.headers)
    assert r.json()["data"] == []
    await client.put(f"/users/{bob.id}/follow", headers=carol.headers)
    r = await client.get("/users?q=zed", headers=carol.headers)
    assert r.json()["data"][0]["isFollowing"] is True


async def test_search_requires_q(client: AsyncClient, alice: Account) -> None:
    assert_error(await client.get("/users", headers=alice.headers), 400, "invalid_request")
    assert_error(await client.get("/users?q=", headers=alice.headers), 400, "invalid_request")
    assert_error(await client.get("/users?q=%20%20", headers=alice.headers), 400, "invalid_request")


# ---- public collections ----


async def test_list_user_collections_public_only(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    pub1 = await make_collection(client, bob, name="One")
    await make_collection(client, bob, name="Secret", visibility="private")
    pub2 = await make_collection(client, bob, name="Two")
    for viewer in (alice, bob):  # bob too: it's what others see
        r = await client.get(f"/users/{bob.id}/collections", headers=viewer.headers)
        assert r.status_code == 200, r.text
        assert [c["id"] for c in r.json()["data"]] == [pub2["id"], pub1["id"]]
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/collections", headers=alice.headers),
        404,
        "not_found",
    )


# ---- avatar ----


async def test_avatar_flow_and_moderation_visibility(
    client: AsyncClient,
    session: AsyncSession,
    storage: FakeStorage,
    dispatched: Dispatched,
    alice: Account,
    bob: Account,
) -> None:
    t = await client.post(
        "/me/avatar/upload-url", json={"contentType": "image/jpeg"}, headers=alice.headers
    )
    assert t.status_code == 201, t.text
    key = t.json()["photoKey"]
    assert key.startswith(f"avatars/{alice.id}/") and key.endswith(".jpg")

    # nothing uploaded yet
    r = await client.put("/me/avatar", json={"photoKey": key}, headers=alice.headers)
    assert_error(r, 400, "invalid_request")

    storage.objects.add(key)
    r = await client.put("/me/avatar", json={"photoKey": key}, headers=alice.headers)
    assert r.status_code == 200, r.text
    assert r.json()["avatarUrl"] == f"https://cdn.test/{key}"  # owner sees it at once
    assert dispatched.avatars == [(uuid.UUID(alice.id), key)]

    # others don't until it's approved
    assert (await client.get(f"/users/{alice.id}", headers=bob.headers)).json()["avatarUrl"] is None
    await session.execute(
        update(User)
        .where(User.id == uuid.UUID(alice.id))
        .values(avatar_moderation_status=ModerationStatus.approved)
    )
    seen = (await client.get(f"/users/{alice.id}", headers=bob.headers)).json()
    assert seen["avatarUrl"] == f"https://cdn.test/{key}"

    # retrying the same key is a no-op (no second moderation job)
    r = await client.put("/me/avatar", json={"photoKey": key}, headers=alice.headers)
    assert r.status_code == 200 and len(dispatched.avatars) == 1

    # replacing: back to pending, old object cleaned up
    key2 = f"avatars/{alice.id}/{uuid.uuid4().hex}.jpg"
    storage.objects.add(key2)
    r = await client.put("/me/avatar", json={"photoKey": key2}, headers=alice.headers)
    assert r.status_code == 200
    assert dispatched.deleted == [key] and dispatched.avatars[-1] == (uuid.UUID(alice.id), key2)
    assert (await client.get(f"/users/{alice.id}", headers=bob.headers)).json()["avatarUrl"] is None

    r = await client.delete("/me/avatar", headers=alice.headers)
    assert r.status_code == 200 and r.json()["avatarUrl"] is None
    assert dispatched.deleted == [key, key2]
    me = await client.get("/me", headers=alice.headers)
    assert me.json()["avatarUrl"] is None


async def test_avatar_rejects_foreign_and_malformed_keys(
    client: AsyncClient, storage: FakeStorage, alice: Account, bob: Account
) -> None:
    theirs = f"avatars/{bob.id}/{uuid.uuid4().hex}.jpg"
    storage.objects.add(theirs)
    for key in (theirs, f"items/{alice.id}/x.jpg", f"avatars/{alice.id}/a/b.jpg", "x"):
        storage.objects.add(key)
        r = await client.put("/me/avatar", json={"photoKey": key}, headers=alice.headers)
        assert_error(r, 400, "invalid_request")
    r = await client.post(
        "/me/avatar/upload-url", json={"contentType": "image/png"}, headers=alice.headers
    )
    assert_error(r, 400, "invalid_request")
    assert_error(await client.delete("/me/avatar"), 401, "unauthorized")
