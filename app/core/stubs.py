"""Placeholders for contract operations that aren't built yet.

Each registers the contract's method, path and operationId (so the contract test
can track coverage) and answers 501 `not_implemented` to authenticated callers.
Request/response schemas get declared when the real endpoint replaces the stub.
"""

from fastapi import APIRouter

from app.core.deps import CurrentUser
from app.core.errors import not_implemented

type StubOp = tuple[str, str, str]  # (method, path, operationId)


def add_stubs(router: APIRouter, ops: list[StubOp]) -> None:
    for method, path, operation_id in ops:

        async def endpoint(_: CurrentUser) -> None:
            raise not_implemented()

        router.add_api_route(
            path,
            endpoint,
            methods=[method],
            operation_id=operation_id,
            summary=f"{operation_id} (not implemented yet)",
            include_in_schema=True,
        )
