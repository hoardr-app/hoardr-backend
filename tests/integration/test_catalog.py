from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalog.models import CatalogSource
from app.modules.catalog.providers.base import ProviderResult
from app.modules.catalog.service import upsert_result
from tests.conftest import Account, FakeProvider, assert_error, make_collection


async def _seed(session: AsyncSession) -> None:
    for ext, name, barcode in [
        ("zelda", "The Legend of Zelda: Tears of the Kingdom", "0045496590741"),
        ("pkmn", "Pokémon TCG: Obsidian Flames Elite Trainer Box", None),
        ("metroid", "Super Metroid", None),
    ]:
        await upsert_result(
            session,
            ProviderResult(
                source=CatalogSource.igdb,
                external_id=ext,
                name=name,
                estimated_value=Decimal("45"),
                metadata={"platform": "Switch"},
                barcodes=(barcode,) if barcode else (),
            ),
        )


async def test_scan_local_hit_accepts_upc_a(
    client: AsyncClient, alice: Account, session: AsyncSession, provider: FakeProvider
) -> None:
    await _seed(session)
    r = await client.post(
        "/catalog/scan", json={"barcode": "045496590741"}, headers=alice.headers
    )  # 12-digit UPC-A
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"id", "source", "name", "imageUrl", "estimatedValue", "metadata"}
    assert body["name"].startswith("The Legend of Zelda") and body["estimatedValue"] == 45
    assert provider.calls == []


async def test_scan_falls_back_to_provider_then_caches(
    client: AsyncClient, alice: Account, provider: FakeProvider
) -> None:
    provider.results["0012345678905"] = ProviderResult(
        source=CatalogSource.upc, external_id="0012345678905", name="Funko Pop! Grogu"
    )
    first = await client.post(
        "/catalog/scan", json={"barcode": "0012345678905"}, headers=alice.headers
    )
    assert first.status_code == 200 and first.json()["source"] == "upc"
    second = await client.post(
        "/catalog/scan", json={"barcode": "0012345678905"}, headers=alice.headers
    )
    assert second.json()["id"] == first.json()["id"]
    assert provider.calls == ["0012345678905"]  # second scan is local

    # The stored entry can be referenced by items.
    c = await make_collection(client, alice)
    r = await client.post(
        f"/collections/{c['id']}/items",
        json={"title": "Grogu", "conditionGrade": "sealed", "catalogItemId": first.json()["id"]},
        headers=alice.headers,
    )
    assert r.status_code == 201


async def test_scan_miss_is_remembered(
    client: AsyncClient, alice: Account, provider: FakeProvider
) -> None:
    for _ in range(2):
        assert_error(
            await client.post(
                "/catalog/scan", json={"barcode": "0000000000017"}, headers=alice.headers
            ),
            404,
            "no_catalog_match",
        )
    assert provider.calls == ["0000000000017"]
    assert_error(
        await client.post("/catalog/scan", json={"barcode": "abc"}, headers=alice.headers),
        404,
        "no_catalog_match",
    )


async def test_search(client: AsyncClient, alice: Account, session: AsyncSession) -> None:
    await _seed(session)
    names = lambda r: [x["name"] for x in r.json()["data"]]  # noqa: E731
    assert names(
        await client.get("/catalog/search", params={"q": "zeld"}, headers=alice.headers)
    ) == ["The Legend of Zelda: Tears of the Kingdom"]
    assert "Pokémon TCG: Obsidian Flames Elite Trainer Box" in names(
        await client.get("/catalog/search", params={"q": "pokemon"}, headers=alice.headers)
    )
    assert "Super Metroid" in names(
        await client.get("/catalog/search", params={"q": "super metriod"}, headers=alice.headers)
    )  # typo → trigram
    assert (
        names(await client.get("/catalog/search", params={"q": "100%"}, headers=alice.headers))
        == []
    )
    assert_error(
        await client.get("/catalog/search", params={"q": "z"}, headers=alice.headers),
        400,
        "invalid_request",
    )
