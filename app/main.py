from fastapi import APIRouter, FastAPI
from sqlalchemy import text

from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.logging import RequestIdMiddleware, configure_logging
from app.core.openapi import install_openapi
from app.db.session import SessionLocal
from app.modules.auth.router import router as auth_router
from app.modules.badges.router import router as badges_router
from app.modules.catalog.router import router as catalog_router
from app.modules.collection.router import router as collection_router
from app.modules.matching.router import router as matching_router
from app.modules.notifications.router import router as notifications_router
from app.modules.social.router import router as social_router
from app.modules.trades.router import router as trades_router
from app.modules.trust_safety.router import router as trust_safety_router
from app.modules.users.router import router as users_router
from app.modules.wishlist.router import router as wishlist_router

API_PREFIX = "/api/v1"


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.environment != "dev")
    if settings.sentry_dsn:
        import sentry_sdk

        sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.environment)

    app = FastAPI(
        title="Hoardr API",
        version="0.1.0",
        description="Hoardr backend. Contract: hoardr/mock-server/openapi.yaml.",
    )
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)

    api = APIRouter(prefix=API_PREFIX)
    for router in (
        auth_router,
        users_router,
        collection_router,
        catalog_router,
        social_router,
        notifications_router,
        wishlist_router,
        matching_router,
        trades_router,
        trust_safety_router,
        badges_router,
    ):
        api.include_router(router)
    app.include_router(api)

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/health/ready", include_in_schema=False)
    async def ready() -> dict[str, bool]:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return {"ok": True}

    install_openapi(app)
    return app


app = create_app()
