"""IGDB (video games), via Twitch OAuth client credentials. Disabled unless
IGDB_CLIENT_ID / IGDB_CLIENT_SECRET are set.

Skeleton: the roadmap puts IGDB in Phase 2 alongside UPC lookup, but nothing calls
it yet — IGDB has no barcode lookup, so it matters for search/enrichment, which
reads catalog_items populated by a (future) Celery job.
"""

from app.modules.catalog.providers.base import ProviderResult


class IGDBProvider:
    name = "igdb"

    def __init__(self, client_id: str, client_secret: str) -> None:
        self._client_id = client_id
        self._client_secret = client_secret

    async def search(self, query: str) -> list[ProviderResult]:
        raise NotImplementedError("IGDB search: POST https://api.igdb.com/v4/games")

    async def lookup(self, external_id: str) -> ProviderResult | None:
        raise NotImplementedError("IGDB lookup")

    async def by_barcode(self, gtin13: str) -> ProviderResult | None:
        return None  # IGDB has no barcode index
