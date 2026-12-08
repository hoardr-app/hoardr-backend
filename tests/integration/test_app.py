from httpx import ASGITransport, AsyncClient

from app.main import app
from tests.conftest import Account, assert_error


async def test_health() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/health")).json() == {"ok": True}


async def test_stub_is_501_with_error_envelope(client: AsyncClient, alice: Account) -> None:
    assert_error(await client.get("/notifications", headers=alice.headers), 501, "not_implemented")
    assert_error(await client.get("/notifications"), 401, "unauthorized")


async def test_unknown_route_uses_error_envelope(client: AsyncClient) -> None:
    assert_error(await client.get("/nope"), 404, "not_found")


async def test_openapi_has_no_422s() -> None:
    spec = app.openapi()
    for item in spec["paths"].values():
        for op in item.values():
            assert "422" not in op["responses"]
    assert "Error" in spec["components"]["schemas"]
    assert {"NotFound", "BadRequest", "Conflict"} <= set(spec["components"]["responses"])
