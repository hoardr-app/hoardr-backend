"""Tradeable items and wishlist ↔ item matching (direct, 2-party).

An item is *tradeable* when it is open to trade in a public, tradeable collection, and
*available* when it also isn't locked in an accepted trade. A want matches an item when
they name the same catalog entry (similarity 1), or — unless both name *different*
catalog entries — when their titles are similar enough.

Title similarity is pg_trgm, computed in the database: the average of `similarity`
(Jaccard over trigrams, punishes extra words) and `word_similarity` (how much of the
want appears in the title, so "Millennium Falcon" still matches "LEGO Millennium Falcon
UCS 75192"), after `unaccent`, rounded to 2 decimals. Threshold 0.5.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, Numeric, Select, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import Storage
from app.modules.collection.models import Collection, CollectionVisibility, Item, ItemPhoto
from app.modules.matching import schemas
from app.modules.trades import schemas as trade_schemas
from app.modules.trades.reputation import reputation_for
from app.modules.users import schemas as user_schemas
from app.modules.users.models import ModerationStatus, User
from app.modules.wishlist.models import WishlistEntry

MATCH_THRESHOLD = 0.5
MAX_MATCHES = 50  # users, per request

# ---- tradeable items ----


def tradeable_items_stmt(*, available_only: bool) -> Select[Any]:
    stmt = (
        select(Item)
        .join(Collection, Collection.id == Item.collection_id)
        .where(
            Item.is_open_to_trade,
            Collection.visibility == CollectionVisibility.public,
            Collection.is_tradeable,
        )
    )
    return stmt.where(Item.active_trade_id.is_(None)) if available_only else stmt


async def trade_items_out(
    session: AsyncSession, items: Sequence[Item], storage: Storage
) -> list[trade_schemas.TradeItem]:
    if not items:
        return []
    covers = {
        item_id: key
        for item_id, key in await session.execute(
            select(ItemPhoto.item_id, ItemPhoto.s3_key)
            .where(
                ItemPhoto.item_id.in_([i.id for i in items]),
                ItemPhoto.moderation_status == ModerationStatus.approved,
            )
            .order_by(ItemPhoto.item_id, ItemPhoto.created_at, ItemPhoto.id)
            .ext(distinct_on(ItemPhoto.item_id))
        )
    }
    return [
        trade_schemas.TradeItem(
            id=i.id,
            title=i.title,
            condition_grade=i.condition_grade,
            estimated_value=None if i.estimated_value is None else float(i.estimated_value),
            photo_url=storage.public_url(covers[i.id]) if i.id in covers else None,
            is_available=i.active_trade_id is None,
            is_changed=False,  # only meaningful inside a trade's snapshot terms
        )
        for i in items
    ]


async def list_tradeable(
    session: AsyncSession, owner: User, storage: Storage
) -> trade_schemas.TradeItemList:
    """Newest first; locked items are included with isAvailable = false."""
    stmt = (
        tradeable_items_stmt(available_only=False)
        .where(Collection.user_id == owner.id)
        .order_by(Item.created_at.desc(), Item.id.desc())
    )
    items = (await session.scalars(stmt)).all()
    return trade_schemas.TradeItemList(data=await trade_items_out(session, items, storage))


# ---- matching ----


def _score(want_title: Any, item_title: Any) -> ColumnElement[Any]:
    w, t = func.unaccent(want_title), func.unaccent(item_title)
    return func.round(((func.similarity(w, t) + func.word_similarity(w, t)) / 2).cast(Numeric), 2)


def match_columns(
    want_catalog: Any,
    want_title: Any,
    item_catalog: Any,
    item_title: Any,
) -> tuple[ColumnElement[bool], ColumnElement[str], ColumnElement[Any]]:
    """(matches?, matchKind, similarity) as SQL, for any want/item column pair."""
    both = and_(want_catalog.is_not(None), item_catalog.is_not(None))
    same = and_(both, want_catalog == item_catalog)
    score = _score(want_title, item_title)
    matches = or_(same, and_(~both, score >= MATCH_THRESHOLD))
    kind = case((same, "catalog"), else_="title")
    similarity = case((same, 1.0), else_=score.cast(Numeric))
    return matches, kind, similarity


def want_matches_item() -> tuple[ColumnElement[bool], ColumnElement[str], ColumnElement[Any]]:
    return match_columns(
        WishlistEntry.catalog_item_id, WishlistEntry.title, Item.catalog_item_id, Item.title
    )


async def count_matches_for_wants(
    session: AsyncSession, wants: Sequence[WishlistEntry], *, owner_ids: ColumnElement[bool]
) -> dict[uuid.UUID, int]:
    """For each want, how many available items (owned per `owner_ids`) match it."""
    if not wants:
        return {}
    matches, _, _ = want_matches_item()
    stmt = (
        tradeable_items_stmt(available_only=True)
        .with_only_columns(WishlistEntry.id, func.count(Item.id))
        .join(WishlistEntry, matches)
        .where(WishlistEntry.id.in_([w.id for w in wants]), owner_ids)
        .group_by(WishlistEntry.id)
    )
    return {wid: n for wid, n in await session.execute(stmt)}


async def suggested_matches(session: AsyncSession, viewer: User, storage: Storage) -> list[Any]:
    matches, kind, similarity = want_matches_item()

    # What they have that I want: my wants vs others' available items.
    they_stmt = (
        tradeable_items_stmt(available_only=True)
        .with_only_columns(
            Item, Collection.user_id, WishlistEntry.id, WishlistEntry.title, kind, similarity
        )
        .join(WishlistEntry, matches)
        .where(WishlistEntry.user_id == viewer.id, Collection.user_id != viewer.id)
    )
    # What I have that they want: my available items vs others' wants.
    you_stmt = (
        tradeable_items_stmt(available_only=True)
        .with_only_columns(
            Item, WishlistEntry.user_id, WishlistEntry.id, WishlistEntry.title, kind, similarity
        )
        .join(WishlistEntry, matches)
        .where(Collection.user_id == viewer.id, WishlistEntry.user_id != viewer.id)
    )
    they_rows = (await session.execute(they_stmt)).all()
    you_rows = (await session.execute(you_stmt)).all()

    def _group(rows: Sequence[Any]) -> dict[uuid.UUID, list[Any]]:
        grouped: dict[uuid.UUID, list[Any]] = defaultdict(list)
        for row in rows:
            grouped[row[1]].append(row)
        for rs in grouped.values():  # best match first, then newest item
            rs.sort(key=lambda r: (-float(r[5]), -r[0].created_at.timestamp(), str(r[0].id)))
        return grouped

    they, you = _group(they_rows), _group(you_rows)
    user_ids = set(they) | set(you)
    if not user_ids:
        return []
    users = {u.id: u for u in await session.scalars(select(User).where(User.id.in_(user_ids)))}
    all_items = [r[0] for rs in (*they.values(), *you.values()) for r in rs]
    items_out = {
        i.id: o
        for i, o in zip(all_items, await trade_items_out(session, all_items, storage), strict=True)
    }

    def matched(rows: list[Any]) -> list[schemas.MatchedItem]:
        return [
            schemas.MatchedItem(
                item=items_out[r[0].id],
                wishlist_entry_id=r[2],
                want_title=r[3],
                match_kind=r[4],
                similarity=float(r[5]),
            )
            for r in rows
        ]

    rep = await reputation_for(session, user_ids)
    out = []
    for uid in user_ids:
        u = users[uid]
        out.append(
            schemas.Match(
                user=trade_schemas.TradePartner(
                    id=u.id,
                    display_name=u.display_name,
                    avatar_url=user_schemas.avatar_url_for(u, viewer.id, storage),
                    rating_average=rep[uid].rating_average,
                    rating_count=rep[uid].rating_count,
                    completed_trade_count=rep[uid].completed_trade_count,
                ),
                they_have=matched(they.get(uid, [])),
                you_have=matched(you.get(uid, [])),
                is_mutual=bool(they.get(uid)) and bool(you.get(uid)),
            )
        )
    out.sort(
        key=lambda m: (
            not m.is_mutual,
            -sum(x.similarity for x in (*m.they_have, *m.you_have)),
            str(m.user.id),
        )
    )
    return out[:MAX_MATCHES]
