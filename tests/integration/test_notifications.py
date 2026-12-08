import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications.models import Device
from tests.conftest import Account, Dispatched, assert_error, signup


async def make_post(client: AsyncClient, who: Account, text: str = "my post") -> dict[str, Any]:
    r = await client.post("/posts", json={"text": text}, headers=who.headers)
    assert r.status_code == 201, r.text
    return dict(r.json())


async def inbox(client: AsyncClient, who: Account, query: str = "") -> dict[str, Any]:
    r = await client.get(f"/notifications{query}", headers=who.headers)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def unread(client: AsyncClient, who: Account) -> int:
    r = await client.get("/notifications/unread-count", headers=who.headers)
    assert r.status_code == 200, r.text
    return int(r.json()["count"])


# ---- producing ----


async def test_follow_notifies_once_and_unfollow_withdraws(
    client: AsyncClient, dispatched: Dispatched, alice: Account, bob: Account
) -> None:
    await client.put(f"/users/{alice.id}/follow", headers=bob.headers)
    await client.put(f"/users/{alice.id}/follow", headers=bob.headers)  # no-op: no second one
    (n,) = (await inbox(client, alice))["data"]
    assert n["type"] == "new_follower" and n["actor"]["id"] == bob.id
    assert n["link"] == f"hoardr://users/{bob.id}" and n["readAt"] is None
    assert n["postId"] is None and n["tradeId"] is None and n["preview"] is None
    assert dispatched.pushed == [uuid.UUID(n["id"])]
    await client.delete(f"/users/{alice.id}/follow", headers=bob.headers)
    assert (await inbox(client, alice))["data"] == []


async def test_reaction_notifications(
    client: AsyncClient, dispatched: Dispatched, alice: Account, bob: Account
) -> None:
    post = await make_post(client, alice, "A very nice haul")
    url = f"/posts/{post['id']}/reaction"
    await client.put(url, json={"type": "like"}, headers=bob.headers)
    await client.put(url, json={"type": "fire"}, headers=bob.headers)  # updates, no second one
    (n,) = (await inbox(client, alice))["data"]
    assert n["type"] == "post_reaction" and n["reaction"] == "fire"
    assert n["postId"] == post["id"] and n["preview"] == "A very nice haul"
    assert n["link"] == f"hoardr://posts/{post['id']}"
    assert len(dispatched.pushed) == 1
    await client.delete(url, headers=bob.headers)
    assert (await inbox(client, alice))["data"] == []
    # reacting to your own post never notifies
    await client.put(f"/posts/{post['id']}/reaction", json={"type": "wow"}, headers=alice.headers)
    assert (await inbox(client, alice))["data"] == []


async def test_comment_notifications_and_cleanup(
    client: AsyncClient, dispatched: Dispatched, alice: Account, bob: Account
) -> None:
    post = await make_post(client, alice)
    long = "x" * 150
    c = await client.post(f"/posts/{post['id']}/comments", json={"text": long}, headers=bob.headers)
    (n,) = (await inbox(client, alice))["data"]
    assert n["type"] == "post_comment" and n["preview"] == "x" * 99 + "…"
    assert dispatched.pushed == [uuid.UUID(n["id"])]
    # replaying the create doesn't notify again
    cid = c.json()["id"]
    await client.post(
        f"/posts/{post['id']}/comments", json={"id": cid, "text": long}, headers=bob.headers
    )
    assert len((await inbox(client, alice))["data"]) == 1
    # own comments don't notify; deleting the comment / post withdraws
    await client.post(f"/posts/{post['id']}/comments", json={"text": "me"}, headers=alice.headers)
    assert len((await inbox(client, alice))["data"]) == 1
    await client.delete(f"/comments/{cid}", headers=bob.headers)
    assert (await inbox(client, alice))["data"] == []
    await client.put(f"/posts/{post['id']}/reaction", json={"type": "like"}, headers=bob.headers)
    assert len((await inbox(client, alice))["data"]) == 1
    await client.delete(f"/posts/{post['id']}", headers=alice.headers)
    assert (await inbox(client, alice))["data"] == []


# ---- reading ----


async def test_list_pagination_unread_and_privacy(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    fans = [await signup(client) for _ in range(3)]
    for f in fans:
        await client.put(f"/users/{alice.id}/follow", headers=f.headers)
    assert await unread(client, alice) == 3 and await unread(client, bob) == 0

    first = await inbox(client, alice, "?limit=2")
    assert [n["actor"]["id"] for n in first["data"]] == [fans[2].id, fans[1].id]  # newest first
    assert first["nextCursor"]
    second = await inbox(client, alice, f"?limit=2&cursor={first['nextCursor']}")
    assert [n["actor"]["id"] for n in second["data"]] == [fans[0].id]
    assert second["nextCursor"] is None
    assert (await inbox(client, bob))["data"] == []
    assert_error(
        await client.get("/notifications?limit=0", headers=alice.headers), 400, "invalid_request"
    )
    assert_error(await client.get("/notifications"), 401, "unauthorized")


async def test_mark_read(client: AsyncClient, alice: Account, bob: Account) -> None:
    fans = [await signup(client) for _ in range(3)]
    for f in fans:
        await client.put(f"/users/{alice.id}/follow", headers=f.headers)
    await client.put(f"/users/{bob.id}/follow", headers=fans[0].headers)
    ids = [n["id"] for n in (await inbox(client, alice))["data"]]
    bobs = [n["id"] for n in (await inbox(client, bob))["data"]]

    r = await client.post(
        "/notifications/read",
        json={"ids": [ids[0], "junk", str(uuid.uuid4()), *bobs]},
        headers=alice.headers,
    )
    assert r.status_code == 200 and r.json() == {"count": 2}  # bob's id was ignored
    assert await unread(client, bob) == 1
    read_flags = {n["id"]: n["readAt"] is not None for n in (await inbox(client, alice))["data"]}
    assert read_flags == {ids[0]: True, ids[1]: False, ids[2]: False}

    r = await client.post("/notifications/read", json={"ids": []}, headers=alice.headers)
    assert r.json() == {"count": 2}  # empty list marks nothing
    r = await client.post("/notifications/read", headers=alice.headers)  # no body: all
    assert r.status_code == 200 and r.json() == {"count": 0}
    r = await client.post("/notifications/read", json={}, headers=alice.headers)
    assert r.json() == {"count": 0}
    assert_error(
        await client.post("/notifications/read", json={"ids": "x"}, headers=alice.headers),
        400,
        "invalid_request",
    )


# ---- devices ----


async def test_device_registration(
    client: AsyncClient, session: AsyncSession, alice: Account, bob: Account
) -> None:
    async def owner(token: str) -> str | None:
        row = await session.scalar(select(Device.user_id).where(Device.token == token))
        return str(row) if row else None

    body = {"token": "fcm-token-1", "platform": "android"}
    for _ in range(2):  # idempotent
        assert (await client.post("/devices", json=body, headers=alice.headers)).status_code == 204
    assert await owner("fcm-token-1") == alice.id
    # a token used by another account moves to it
    assert (await client.post("/devices", json=body, headers=bob.headers)).status_code == 204
    assert await owner("fcm-token-1") == bob.id
    # alice can no longer remove it (still 204, nothing happens); bob can, repeatedly
    assert (await client.delete("/devices/fcm-token-1", headers=alice.headers)).status_code == 204
    assert await owner("fcm-token-1") == bob.id
    for _ in range(2):
        assert (await client.delete("/devices/fcm-token-1", headers=bob.headers)).status_code == 204
    assert await owner("fcm-token-1") is None


async def test_device_validation(client: AsyncClient, alice: Account) -> None:
    for body in (
        {},
        {"token": "t"},
        {"platform": "android"},
        {"token": "", "platform": "android"},
        {"token": "t", "platform": "windows"},
    ):
        assert_error(
            await client.post("/devices", json=body, headers=alice.headers), 400, "invalid_request"
        )
    assert_error(
        await client.post("/devices", json={"token": "t", "platform": "ios"}), 401, "unauthorized"
    )
