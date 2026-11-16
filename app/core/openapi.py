"""Shapes the generated OpenAPI to match the contract the app's TS client is built from
(hoardr/mock-server/openapi.yaml): validation errors are 400 with the `Error` envelope
(never FastAPI's 422), and the shared `components.responses` / `components.parameters`
the app's code refers to by name exist."""

from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.schemas import Error

_ERROR_REF = {"$ref": "#/components/schemas/Error"}


def _error_response(description: str) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": _ERROR_REF}}}


def _id_param(name: str) -> dict[str, Any]:
    return {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}


SHARED_RESPONSES: dict[str, Any] = {
    "NotFound": _error_response("Not found (or not visible to you)"),
    "BadRequest": _error_response("Invalid request"),
    "Conflict": _error_response(
        "The request conflicts with the current state; error.code says how: item_in_trade, "
        "item_unavailable, offer_changed, not_your_turn, trade_closed, already_confirmed, "
        "already_rated, already_wanted, blocked, id_conflict."
    ),
    "TradeResponse": {
        "description": "The trade, as it is now",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Trade"}}},
    },
}

SHARED_PARAMETERS: dict[str, Any] = {
    "Cursor": {
        "name": "cursor",
        "in": "query",
        "required": False,
        "schema": {"type": "string"},
        "description": "Opaque; the nextCursor of the previous page. Omit for the first page.",
    },
    "Limit": {
        "name": "limit",
        "in": "query",
        "required": False,
        "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
    },
    "UserId": _id_param("userId"),
    "PostId": _id_param("postId"),
    "TradeId": _id_param("tradeId"),
}


def install_openapi(app: FastAPI) -> None:
    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
            servers=[{"url": "/api/v1"}],
        )
        # Paths are documented relative to the /api/v1 server, like the contract.
        schema["paths"] = {
            path.removeprefix("/api/v1"): item
            for path, item in schema.get("paths", {}).items()
            if path.startswith("/api/v1/")
        }
        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})
        schemas["Error"] = Error.model_json_schema(
            by_alias=True, ref_template="#/components/schemas/{model}"
        )
        schemas.update(schemas["Error"].pop("$defs", {}))
        for name in ("HTTPValidationError", "ValidationError"):
            schemas.pop(name, None)
        components.setdefault("responses", {}).update(
            {
                k: v
                for k, v in SHARED_RESPONSES.items()
                if k != "TradeResponse" or "Trade" in schemas
            }
        )
        components.setdefault("parameters", {}).update(SHARED_PARAMETERS)
        components["securitySchemes"] = {
            "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
        }

        for path_item in schema["paths"].values():
            for op in path_item.values():
                responses = op.get("responses", {})
                if responses.pop("422", None) is not None and "400" not in responses:
                    responses["400"] = {"$ref": "#/components/responses/BadRequest"}
                # FastAPI names its scheme after the class; the contract calls it bearerAuth.
                if "security" in op:
                    op["security"] = [{"bearerAuth": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
