from httpx import AsyncClient

from tests.conftest import Account, assert_error, signup


async def test_signup_returns_tokens_and_camel_case_user(client: AsyncClient) -> None:
    r = await client.post(
        "/auth/signup",
        json={"email": "New@Test.dev", "password": "password123", "displayName": "  Neo  "},
    )
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"accessToken", "refreshToken", "user"}
    assert set(body["user"]) == {
        "id",
        "email",
        "displayName",
        "avatarUrl",
        "bio",
        "trustScore",
        "createdAt",
    }
    assert body["user"]["displayName"] == "Neo"


async def test_signup_email_taken_case_insensitive(client: AsyncClient) -> None:
    await signup(client, "dup@test.dev")
    r = await client.post(
        "/auth/signup",
        json={"email": "DUP@test.dev", "password": "password123", "displayName": "X"},
    )
    assert_error(r, 409, "email_taken")


async def test_signup_validation_is_400_not_422(client: AsyncClient) -> None:
    r = await client.post("/auth/signup", json={"email": "bad", "password": "short"})
    err = assert_error(r, 400, "invalid_request")
    assert {"email", "password", "displayName"} <= set(err["details"])


async def test_login(client: AsyncClient) -> None:
    await signup(client, "login@test.dev")
    ok = await client.post(
        "/auth/login", json={"email": "LOGIN@test.dev", "password": "password123"}
    )
    assert ok.status_code == 200
    bad = await client.post(
        "/auth/login", json={"email": "login@test.dev", "password": "nope-nope"}
    )
    assert_error(bad, 401, "invalid_credentials")
    unknown = await client.post("/auth/login", json={"email": "who@test.dev", "password": "x"})
    assert_error(unknown, 401, "invalid_credentials")


async def test_refresh_rotates_and_detects_reuse(client: AsyncClient, alice: Account) -> None:
    r1 = await client.post("/auth/refresh", json={"refreshToken": alice.refresh_token})
    assert r1.status_code == 200
    second = r1.json()["refreshToken"]
    assert second != alice.refresh_token

    # Replaying the rotated token revokes the whole family, including `second`.
    assert_error(
        await client.post("/auth/refresh", json={"refreshToken": alice.refresh_token}),
        401,
        "invalid_refresh_token",
    )
    assert_error(
        await client.post("/auth/refresh", json={"refreshToken": second}),
        401,
        "invalid_refresh_token",
    )


async def test_oauth_creates_then_reuses_account(client: AsyncClient) -> None:
    r1 = await client.post(
        "/auth/oauth/google", json={"idToken": "g-123|g@test.dev|true", "displayName": "Gina"}
    )
    assert r1.status_code == 200
    r2 = await client.post("/auth/oauth/google", json={"idToken": "g-123|g@test.dev|true"})
    assert r2.json()["user"]["id"] == r1.json()["user"]["id"]
    assert r1.json()["user"]["displayName"] == "Gina"


async def test_oauth_links_only_verified_email(client: AsyncClient) -> None:
    existing = await signup(client, "link@test.dev")
    unverified = await client.post("/auth/oauth/apple", json={"idToken": "a-1|link@test.dev|false"})
    assert unverified.json()["user"]["id"] != existing.id
    verified = await client.post("/auth/oauth/google", json={"idToken": "g-9|link@test.dev|true"})
    assert verified.json()["user"]["id"] == existing.id


async def test_oauth_rejected_token(client: AsyncClient) -> None:
    r = await client.post("/auth/oauth/apple", json={"idToken": "garbage"})
    assert_error(r, 401, "invalid_id_token")


async def test_me(client: AsyncClient, alice: Account) -> None:
    assert_error(await client.get("/me"), 401, "unauthorized")
    assert_error(
        await client.get("/me", headers={"Authorization": "Bearer nope"}), 401, "unauthorized"
    )
    r = await client.patch(
        "/me", json={"displayName": "Alice", "bio": "LEGO"}, headers=alice.headers
    )
    assert r.json()["displayName"] == "Alice" and r.json()["bio"] == "LEGO"
    r = await client.patch("/me", json={"bio": ""}, headers=alice.headers)
    assert r.json()["bio"] is None
