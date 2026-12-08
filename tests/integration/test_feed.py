import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.social.models import Post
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


async def post(
    client: AsyncClient, who: Account, text: str = "hello", **body: Any
) -> dict[str, Any]:
    r = await client.post("/posts", json={"text": text, **body}, headers=who.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


# ---- posts ----


async def test_create_and_get_post(client: AsyncClient, alice: Account, bob: Account) -> None:
    p = await post(client, alice, "  My haul  ")
    assert p["text"] == "My haul" and p["photo"] is None and p["item"] is None
    assert p["author"]["id"] == alice.id and set(p["author"]) == {"id", "displayName", "avatarUrl"}
    assert p["reactionCounts"] == {"like": 0, "love": 0, "fire": 0, "wow": 0}
    assert p["myReaction"] is None and p["commentCount"] == 0
    r = await client.get(f"/posts/{p['id']}", headers=bob.headers)
    assert r.status_code == 200 and r.json()["id"] == p["id"]
    assert_error(await client.get(f"/posts/{uuid.uuid4()}", headers=bob.headers), 404, "not_found")
    assert_error(await client.get("/posts/zzz", headers=bob.headers), 404, "not_found")


async def test_post_validation(client: AsyncClient, alice: Account, bob: Account) -> None:
    for body in ({}, {"text": "   "}, {"text": "x" * 2001}, {"text": "hi", "photoKey": "nope"}):
        r = await client.post("/posts", json=body, headers=alice.headers)
        assert_error(r, 400, "invalid_request")


async def test_post_client_id_replay_and_conflict(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    pid = str(uuid.uuid4())
    first = await client.post("/posts", json={"id": pid, "text": "a"}, headers=alice.headers)
    assert first.status_code == 201
    again = await client.post("/posts", json={"id": pid, "text": "a"}, headers=alice.headers)
    assert again.status_code == 200 and again.json()["id"] == pid
    stolen = await client.post("/posts", json={"id": pid, "text": "b"}, headers=bob.headers)
    assert_error(stolen, 409, "id_conflict")


async def test_post_photo_flow_and_visibility(
    client: AsyncClient,
    session: AsyncSession,
    storage: FakeStorage,
    dispatched: Dispatched,
    alice: Account,
    bob: Account,
) -> None:
    t = await client.post(
        "/posts/photos/upload-url", json={"contentType": "image/jpeg"}, headers=alice.headers
    )
    assert t.status_code == 201, t.text
    key = t.json()["photoKey"]
    assert key.startswith(f"posts/{alice.id}/")
    r = await client.post("/posts", json={"photoKey": key}, headers=alice.headers)
    assert_error(r, 400, "invalid_request")  # not uploaded yet
    storage.objects.add(key)
    p = await post(client, alice, "", photoKey=key)
    assert p["photo"] == {"url": f"https://cdn.test/{key}", "moderationStatus": "pending"}
    assert dispatched.post_photos == [uuid.UUID(p["id"])]
    # others don't see it until approved
    assert (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()["photo"] is None
    await session.execute(
        update(Post)
        .where(Post.id == uuid.UUID(p["id"]))
        .values(photo_moderation_status=ModerationStatus.approved)
    )
    seen = (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()
    assert seen["photo"]["moderationStatus"] == "approved"
    # a key can't be reused, nor can someone else's be used
    r = await client.post("/posts", json={"photoKey": key}, headers=alice.headers)
    assert_error(r, 400, "invalid_request")
    storage.objects.add(f"posts/{alice.id}/z.jpg")
    r = await client.post(
        "/posts", json={"photoKey": f"posts/{alice.id}/z.jpg"}, headers=bob.headers
    )
    assert_error(r, 400, "invalid_request")
    # deleting removes the object
    assert (await client.delete(f"/posts/{p['id']}", headers=alice.headers)).status_code == 204
    assert dispatched.deleted == [key]


async def test_linked_item(client: AsyncClient, alice: Account, bob: Account) -> None:
    pub = await make_collection(client, alice, name="Pub")
    item = await make_item(client, alice, pub["id"], title="X-Wing", conditionGrade="mint")
    secret = await make_collection(client, alice, name="Sec", visibility="private")
    hidden = await make_item(client, alice, secret["id"], title="Hidden")
    theirs = await make_collection(client, bob, name="Bobs")
    bobs_item = await make_item(client, bob, theirs["id"])

    p = await post(client, alice, "look", itemId=item["id"])
    assert p["item"] == {
        "id": item["id"],
        "collectionId": pub["id"],
        "title": "X-Wing",
        "conditionGrade": "mint",
        "photoUrl": None,
    }
    for bad in (hidden["id"], bobs_item["id"], str(uuid.uuid4()), "nope"):
        r = await client.post("/posts", json={"text": "t", "itemId": bad}, headers=alice.headers)
        assert_error(r, 400, "invalid_request")

    # shown as it is now; gone when the collection goes private or the item is deleted
    await client.patch(f"/items/{item['id']}", json={"title": "X-Wing 2"}, headers=alice.headers)
    got = (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()
    assert got["item"]["title"] == "X-Wing 2"
    await client.patch(
        f"/collections/{pub['id']}",
        json={"visibility": "private", "isTradeable": False},
        headers=alice.headers,
    )
    assert (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()["item"] is None
    await client.patch(
        f"/collections/{pub['id']}", json={"visibility": "public"}, headers=alice.headers
    )
    assert (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()["item"] is not None
    await client.delete(f"/items/{item['id']}", headers=alice.headers)
    got = await client.get(f"/posts/{p['id']}", headers=bob.headers)
    assert got.status_code == 200 and got.json()["item"] is None


async def test_delete_post_author_only_cascades(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    p = await post(client, alice)
    await client.put(f"/posts/{p['id']}/reaction", json={"type": "like"}, headers=bob.headers)
    c = await client.post(f"/posts/{p['id']}/comments", json={"text": "hi"}, headers=bob.headers)
    assert_error(await client.delete(f"/posts/{p['id']}", headers=bob.headers), 404, "not_found")
    assert (await client.delete(f"/posts/{p['id']}", headers=alice.headers)).status_code == 204
    assert_error(await client.get(f"/posts/{p['id']}", headers=bob.headers), 404, "not_found")
    assert_error(
        await client.delete(f"/comments/{c.json()['id']}", headers=bob.headers), 404, "not_found"
    )


# ---- reactions ----


async def test_reactions(client: AsyncClient, alice: Account, bob: Account) -> None:
    p = await post(client, alice)
    url = f"/posts/{p['id']}/reaction"
    r = await client.put(url, json={"type": "like"}, headers=bob.headers)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "reactionCounts": {"like": 1, "love": 0, "fire": 0, "wow": 0},
        "myReaction": "like",
    }
    r = await client.put(url, json={"type": "fire"}, headers=bob.headers)  # replaces
    assert r.json()["reactionCounts"] == {"like": 0, "love": 0, "fire": 1, "wow": 0}
    r = await client.put(url, json={"type": "wow"}, headers=alice.headers)
    assert r.json()["reactionCounts"]["wow"] == 1 and r.json()["myReaction"] == "wow"
    as_bob = (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()
    assert as_bob["myReaction"] == "fire" and as_bob["reactionCounts"]["wow"] == 1
    for _ in range(2):  # idempotent
        r = await client.delete(url, headers=bob.headers)
        assert r.status_code == 200 and r.json()["myReaction"] is None
        assert r.json()["reactionCounts"] == {"like": 0, "love": 0, "fire": 0, "wow": 1}
    assert_error(
        await client.put(url, json={"type": "meh"}, headers=bob.headers), 400, "invalid_request"
    )
    missing = f"/posts/{uuid.uuid4()}/reaction"
    assert_error(
        await client.put(missing, json={"type": "like"}, headers=bob.headers), 404, "not_found"
    )
    assert_error(await client.delete(missing, headers=bob.headers), 404, "not_found")


# ---- comments ----


async def test_comments(client: AsyncClient, alice: Account, bob: Account) -> None:
    p = await post(client, alice)
    url = f"/posts/{p['id']}/comments"
    ids = []
    for text in ("one", "two", "three"):
        r = await client.post(url, json={"text": text}, headers=bob.headers)
        assert r.status_code == 201, r.text
        assert r.json()["postId"] == p["id"] and r.json()["author"]["id"] == bob.id
        ids.append(r.json()["id"])
    first = (await client.get(f"{url}?limit=2", headers=alice.headers)).json()
    assert [c["text"] for c in first["data"]] == ["one", "two"] and first[
        "nextCursor"
    ]  # oldest first
    second = (
        await client.get(f"{url}?limit=2&cursor={first['nextCursor']}", headers=alice.headers)
    ).json()
    assert [c["text"] for c in second["data"]] == ["three"] and second["nextCursor"] is None
    assert (await client.get(f"/posts/{p['id']}", headers=bob.headers)).json()["commentCount"] == 3
    for body in ({"text": ""}, {"text": "  "}, {"text": "x" * 1001}, {}):
        assert_error(await client.post(url, json=body, headers=bob.headers), 400, "invalid_request")
    missing = f"/posts/{uuid.uuid4()}/comments"
    assert_error(
        await client.post(missing, json={"text": "a"}, headers=bob.headers), 404, "not_found"
    )
    assert_error(await client.get(missing, headers=bob.headers), 404, "not_found")


async def test_comment_replay_and_delete_permissions(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    carol = await signup(client)
    p = await post(client, alice)
    url = f"/posts/{p['id']}/comments"
    cid = str(uuid.uuid4())
    assert (
        await client.post(url, json={"id": cid, "text": "a"}, headers=bob.headers)
    ).status_code == 201
    again = await client.post(url, json={"id": cid, "text": "a"}, headers=bob.headers)
    assert again.status_code == 200 and again.json()["id"] == cid
    assert_error(
        await client.post(url, json={"id": cid, "text": "a"}, headers=carol.headers),
        409,
        "id_conflict",
    )
    # a third party can't delete; the author and the post's author can
    assert_error(await client.delete(f"/comments/{cid}", headers=carol.headers), 404, "not_found")
    assert (await client.delete(f"/comments/{cid}", headers=alice.headers)).status_code == 204
    c2 = (await client.post(url, json={"text": "b"}, headers=bob.headers)).json()["id"]
    assert (await client.delete(f"/comments/{c2}", headers=bob.headers)).status_code == 204
    assert_error(await client.delete(f"/comments/{c2}", headers=bob.headers), 404, "not_found")


# ---- feed ----


async def test_feed_scopes_and_pagination(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    carol = await signup(client)
    mine = await post(client, alice, "mine")
    bobs = await post(client, bob, "bobs")
    carols = await post(client, carol, "carols")
    await client.put(f"/users/{bob.id}/follow", headers=alice.headers)

    r = await client.get("/feed", headers=alice.headers)  # default: following + self
    assert r.status_code == 200, r.text
    assert [p["id"] for p in r.json()["data"]] == [bobs["id"], mine["id"]]
    assert r.json()["nextCursor"] is None
    r = await client.get("/feed?scope=everyone", headers=alice.headers)
    assert [p["id"] for p in r.json()["data"]] == [carols["id"], bobs["id"], mine["id"]]

    first = (await client.get("/feed?scope=everyone&limit=2", headers=alice.headers)).json()
    assert len(first["data"]) == 2 and first["nextCursor"]
    late = await post(client, bob, "arrived mid-scroll")  # keyset: doesn't shift the next page
    second = (
        await client.get(
            f"/feed?scope=everyone&limit=2&cursor={first['nextCursor']}", headers=alice.headers
        )
    ).json()
    assert [p["id"] for p in second["data"]] == [mine["id"]] and second["nextCursor"] is None
    assert late["id"] not in [p["id"] for p in second["data"]]

    assert_error(
        await client.get("/feed?scope=nope", headers=alice.headers), 400, "invalid_request"
    )
    assert_error(await client.get("/feed"), 401, "unauthorized")


async def test_user_posts_and_profile_post_count(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    a1 = await post(client, alice, "one")
    a2 = await post(client, alice, "two")
    await post(client, bob, "other")
    r = await client.get(f"/users/{alice.id}/posts", headers=bob.headers)
    assert r.status_code == 200, r.text
    assert [p["id"] for p in r.json()["data"]] == [a2["id"], a1["id"]]
    assert (await client.get(f"/users/{alice.id}", headers=bob.headers)).json()["postCount"] == 2
    assert_error(
        await client.get(f"/users/{uuid.uuid4()}/posts", headers=bob.headers), 404, "not_found"
    )
