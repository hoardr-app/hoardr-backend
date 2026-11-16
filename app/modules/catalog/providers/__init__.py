from app.core.config import Settings
from app.modules.catalog.providers.base import CatalogProvider, ProviderResult
from app.modules.catalog.providers.igdb import IGDBProvider
from app.modules.catalog.providers.upcitemdb import UPCItemDBProvider


def build_providers(settings: Settings) -> list[CatalogProvider]:
    """The configured providers (CATALOG_PROVIDERS), in lookup order."""
    providers: list[CatalogProvider] = []
    for name in settings.catalog_providers:
        if name == "upcitemdb":
            providers.append(UPCItemDBProvider(settings.upcitemdb_base_url))
        elif name == "igdb" and settings.igdb_client_id and settings.igdb_client_secret:
            providers.append(IGDBProvider(settings.igdb_client_id, settings.igdb_client_secret))
    return providers


__all__ = ["CatalogProvider", "ProviderResult", "build_providers"]
