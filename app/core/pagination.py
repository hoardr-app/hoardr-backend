"""Keyset cursors over (created_at, id), newest first.

Offsets shift when new rows arrive mid-scroll (new posts on a feed); keyset
cursors don't. The cursor is opaque to clients: base64url of JSON.
"""

import base64
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Protocol

from fastapi import Query
from sqlalchemy import Select, and_, or_
from sqlalchemy.orm import InstrumentedAttribute

from app.core.errors import invalid

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50


@dataclass(frozen=True)
class Cursor:
    created_at: datetime
    id: uuid.UUID


def encode_cursor(created_at: datetime, id_: uuid.UUID) -> str:
    raw = json.dumps({"t": created_at.isoformat(), "i": str(id_)}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> Cursor:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded))
        return Cursor(datetime.fromisoformat(data["t"]), uuid.UUID(data["i"]))
    except (ValueError, KeyError, TypeError) as exc:
        raise invalid("cursor is invalid", {"cursor": "invalid"}) from exc


@dataclass(frozen=True)
class PageParams:
    cursor: Cursor | None
    limit: int


def page_params(
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> PageParams:
    return PageParams(decode_cursor(cursor) if cursor else None, limit)


class _Keyed(Protocol):
    created_at: datetime
    id: uuid.UUID


def apply_keyset[S: Select[Any]](
    stmt: S,
    params: PageParams,
    created_at_col: InstrumentedAttribute[datetime],
    id_col: InstrumentedAttribute[uuid.UUID],
    *,
    oldest_first: bool = False,
) -> S:
    """Orders (newest first by default) and fetches one extra row to know if there's a next page."""
    if params.cursor:
        c = params.cursor
        before, after = (
            (created_at_col > c.created_at, id_col > c.id)
            if oldest_first
            else (created_at_col < c.created_at, id_col < c.id)
        )
        stmt = stmt.where(or_(before, and_(created_at_col == c.created_at, after)))
    order = (
        (created_at_col.asc(), id_col.asc())
        if oldest_first
        else (created_at_col.desc(), id_col.desc())
    )
    return stmt.order_by(*order).limit(params.limit + 1)


def split_page[R: _Keyed](
    rows: Sequence[R],
    params: PageParams,
    at: Callable[[R], datetime] | None = None,
) -> tuple[list[R], str | None]:
    """`at` reads the timestamp the page was ordered by, when that isn't `created_at`."""
    page = list(rows[: params.limit])
    if len(rows) > params.limit:
        last = page[-1]
        return page, encode_cursor(at(last) if at else last.created_at, last.id)
    return page, None
