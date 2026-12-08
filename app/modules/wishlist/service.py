"""Wants. Wishlists are public; writes are owner-only (others' entries are 404)."""

import re
import unicodedata
import uuid
from collections.abc import Sequence

from sqlalchemy import case, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import conflict, invalid, not_found, path_id
from app.core.idempotency import find_replay
from app.modules.catalog.models import CatalogItem
from app.modules.catalog.service import catalog_item_out
from app.modules.collection.models import Collection
from app.modules.matching.service import count_matches_for_wants
from app.modules.users.models import User
from app.modules.wishlist import schemas
from app.modules.wishlist.models import WishlistEntry, WishlistPriority

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def title_key(text: str) -> str:
    """Case-, accent- and punctuation-insensitive form used to spot duplicate wants."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return _NON_ALNUM.sub(" ", plain.lower()).strip()


async def entries_out(
    session: AsyncSession, entries: Sequence[WishlistEntry], viewer: User
) -> list[schemas.WishlistEntry]:
    """matchCount: on your own list, others' available items matching the want; on
    someone else's, your available items matching it."""
    catalog = {
        c.id: c
        for c in await session.scalars(
            select(CatalogItem).where(
                CatalogItem.id.in_([e.catalog_item_id for e in entries if e.catalog_item_id])
            )
        )
    }
    own = [e for e in entries if e.user_id == viewer.id]
    others = [e for e in entries if e.user_id != viewer.id]
    counts = await count_matches_for_wants(session, own, owner_ids=Collection.user_id != viewer.id)
    counts |= await count_matches_for_wants(
        session, others, owner_ids=Collection.user_id == viewer.id
    )
    return [
        schemas.WishlistEntry(
            id=e.id,
            catalog_item_id=e.catalog_item_id,
            catalog_item=catalog_item_out(catalog[e.catalog_item_id])
            if e.catalog_item_id
            else None,
            title=e.title,
            priority=e.priority,
            notes=e.notes,
            match_count=counts.get(e.id, 0),
            created_at=e.created_at,
        )
        for e in entries
    ]


async def list_wishlist(
    session: AsyncSession, owner: User, viewer: User
) -> list[schemas.WishlistEntry]:
    """High priority first, then newest."""
    rank = case(
        (WishlistEntry.priority == WishlistPriority.high, 0),
        (WishlistEntry.priority == WishlistPriority.normal, 1),
        else_=2,
    )
    rows = (
        await session.scalars(
            select(WishlistEntry)
            .where(WishlistEntry.user_id == owner.id)
            .order_by(rank, WishlistEntry.created_at.desc(), WishlistEntry.id.desc())
        )
    ).all()
    return await entries_out(session, rows, viewer)


async def _find_duplicate(
    session: AsyncSession,
    user: User,
    *,
    catalog_item_id: uuid.UUID | None,
    key: str,
    except_id: uuid.UUID | None = None,
) -> WishlistEntry | None:
    stmt = select(WishlistEntry).where(WishlistEntry.user_id == user.id)
    if catalog_item_id:
        stmt = stmt.where(WishlistEntry.catalog_item_id == catalog_item_id)
    else:
        stmt = stmt.where(WishlistEntry.catalog_item_id.is_(None), WishlistEntry.title_key == key)
    if except_id:
        stmt = stmt.where(WishlistEntry.id != except_id)
    return (await session.scalars(stmt.limit(1))).first()


def already_wanted(entry: WishlistEntry):  # type: ignore[no-untyped-def]
    return conflict(
        "already_wanted",
        f'"{entry.title}" is already on your wishlist',
        {"wishlistEntryId": str(entry.id)},
    )


async def create_entry(
    session: AsyncSession, user: User, body: schemas.CreateWishlistEntryRequest
) -> tuple[WishlistEntry, bool]:
    replay = await find_replay(session, WishlistEntry, body.id, lambda e: e.user_id == user.id)
    if replay:
        return replay, False
    if (body.catalog_item_id is None) == (body.title is None):
        raise invalid("Send either catalogItemId or title", {"catalogItemId": "xor title"})
    catalog_item_id = body.catalog_item_id
    if catalog_item_id:
        catalog = await session.get(CatalogItem, catalog_item_id)
        if catalog is None:
            raise invalid("Unknown catalog item", {"catalogItemId": "unknown"})
        title = catalog.name
    else:
        title = body.title or ""
    key = title_key(title)
    if not key:
        raise invalid("title needs letters or digits", {"title": "invalid"})
    duplicate = await _find_duplicate(session, user, catalog_item_id=catalog_item_id, key=key)
    if duplicate:
        raise already_wanted(duplicate)
    entry = WishlistEntry(
        user_id=user.id,
        catalog_item_id=catalog_item_id,
        title=title,
        title_key=key,
        priority=body.priority,
        notes=(body.notes or "").strip() or None,
    )
    if body.id:
        entry.id = body.id
    session.add(entry)
    await _flush_or_conflict(session, user, entry)
    return entry, True


async def _flush_or_conflict(session: AsyncSession, user: User, entry: WishlistEntry) -> None:
    """A concurrent duplicate loses to the unique indexes; report it like the pre-check."""
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:
        session.expunge(entry)
        duplicate = await _find_duplicate(
            session,
            user,
            catalog_item_id=entry.catalog_item_id,
            key=entry.title_key,
            except_id=entry.id,
        )
        if duplicate:
            raise already_wanted(duplicate) from None
        raise


async def owned_entry(session: AsyncSession, raw_id: str, user: User) -> WishlistEntry:
    entry = await session.get(WishlistEntry, path_id(raw_id, "Wishlist entry"))
    if entry is None or entry.user_id != user.id:
        raise not_found("Wishlist entry")
    return entry


async def update_entry(
    session: AsyncSession,
    user: User,
    entry: WishlistEntry,
    body: schemas.UpdateWishlistEntryRequest,
) -> WishlistEntry:
    sent = body.model_fields_set
    for field in ("title", "priority"):
        if field in sent and getattr(body, field) is None:
            raise invalid(f"{field} can't be null", {field: "invalid"})
    if "title" in sent and body.title is not None:
        if entry.catalog_item_id:
            raise invalid("A catalog want takes its title from the catalog", {"title": "catalog"})
        key = title_key(body.title)
        if not key:
            raise invalid("title needs letters or digits", {"title": "invalid"})
        duplicate = await _find_duplicate(
            session, user, catalog_item_id=None, key=key, except_id=entry.id
        )
        if duplicate:
            raise already_wanted(duplicate)
        entry.title, entry.title_key = body.title, key
    if "priority" in sent and body.priority is not None:
        entry.priority = body.priority
    if "notes" in sent:
        entry.notes = (body.notes or "").strip() or None
    await session.flush()
    return entry


async def delete_entry(session: AsyncSession, entry: WishlistEntry) -> None:
    await session.delete(entry)
    await session.flush()
