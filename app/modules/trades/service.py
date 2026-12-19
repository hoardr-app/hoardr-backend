"""The trade lifecycle: offer → counteroffers → accepted → both confirm receipt with a
proof photo → completed → ratings.

Rules worth knowing (the contract is openapi.yaml; mock-server/src/trading.js was the
executable reference):

- Every mutation first locks the trade row (`SELECT … FOR UPDATE`), so two people acting
  at once are serialized and each sees the other's result.
- Accepting locks the items it names through `Item.active_trade_id` (items are locked in
  id order, so concurrent accepts can't deadlock) and expires every other open offer that
  includes any of them.
- Completing deletes what each side gave from the giver's collection. Terms are
  snapshots, so history still reads correctly afterwards.
- Writes that change state return the caller's whole trade; replays of an idempotent
  action (same client id, same accepted version, already declined, …) return it unchanged.
- Blocking (trust_safety) isn't wired in yet: the 404/409 `blocked` checks on proposing
  and expiring open offers on block belong in `propose` and a hook next to `expire_trade`.

Notifications are created inside the transaction and returned in `Outcome.notifications`;
the router dispatches the push once it has committed.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import AppError, conflict, invalid, not_found, path_id
from app.core.idempotency import find_replay
from app.core.pagination import PageParams, apply_keyset, encode_cursor
from app.core.storage import Storage
from app.db.base import utcnow
from app.modules.collection import schemas as collection_schemas
from app.modules.collection.models import Collection, CollectionVisibility, Item
from app.modules.notifications import service as notifications
from app.modules.notifications.models import Notification, NotificationType
from app.modules.trades import schemas
from app.modules.trades.models import (
    OPEN_STATUSES,
    Trade,
    TradeClosedReason,
    TradeConfirmation,
    TradeRating,
    TradeStatus,
    TradeVersion,
    TradeVersionItem,
)
from app.modules.trades.reputation import Reputation, refresh_trust_score, reputation_for
from app.modules.trades.schemas import Side
from app.modules.users import schemas as user_schemas
from app.modules.users.models import ModerationStatus, User

OFFER_TTL = timedelta(days=14)  # an unanswered offer expires this long after its latest version


@dataclass
class Outcome:
    """A mutation's result: the trade, whether it was newly created (201 vs 200 on the
    idempotent creates), and the notifications to push after commit."""

    trade: Trade
    created: bool = True
    notifications: list[Notification] = field(default_factory=list)
    confirmed_now: bool = False  # a proof photo was just stored and needs moderating


def trade_link(trade: Trade) -> str:
    return f"hoardr://trades/{trade.id}"


# ---- loading ----


async def get_trade(
    session: AsyncSession, viewer: User, raw_id: str, *, lock: bool = False
) -> Trade:
    """Participants only; anyone else gets the same 404 as for an unknown id."""
    stmt = select(Trade).where(
        Trade.id == path_id(raw_id, "Trade"),
        or_(Trade.proposer_id == viewer.id, Trade.recipient_id == viewer.id),
    )
    if lock:
        stmt = stmt.with_for_update()
    trade = await session.scalar(stmt)
    if trade is None:
        raise not_found("Trade")
    return trade


async def _versions(
    session: AsyncSession, trade_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[TradeVersion, list[TradeVersionItem]]]]:
    """trade id → versions, oldest first, each with its items (each owner's in order)."""
    if not trade_ids:
        return {}
    versions = (
        await session.scalars(
            select(TradeVersion)
            .where(TradeVersion.trade_id.in_(trade_ids))
            .order_by(TradeVersion.trade_id, TradeVersion.number)
        )
    ).all()
    items: dict[uuid.UUID, list[TradeVersionItem]] = defaultdict(list)
    for vi in await session.scalars(
        select(TradeVersionItem)
        .where(TradeVersionItem.version_id.in_([v.id for v in versions]))
        .order_by(TradeVersionItem.version_id, TradeVersionItem.position)
    ):
        items[vi.version_id].append(vi)
    out: dict[uuid.UUID, list[tuple[TradeVersion, list[TradeVersionItem]]]] = defaultdict(list)
    for v in versions:
        out[v.trade_id].append((v, items[v.id]))
    return out


async def _current(
    session: AsyncSession, trade: Trade
) -> tuple[TradeVersion, list[TradeVersionItem]]:
    return (await _versions(session, [trade.id]))[trade.id][-1]


def _ids_by_owner(items: Sequence[TradeVersionItem]) -> dict[uuid.UUID, set[uuid.UUID]]:
    out: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for vi in items:
        out[vi.owner_id].add(vi.item_id)
    return out


# ---- notifications ----


async def _notify(
    session: AsyncSession,
    notes: list[Notification],
    trade: Trade,
    *,
    to: uuid.UUID,
    actor: uuid.UUID,
    type_: NotificationType,
    preview: str | None = None,
    rating: int | None = None,
) -> None:
    n = await notifications.notify(
        session,
        to,
        actor,
        type_,
        link=trade_link(trade),
        trade_id=trade.id,
        preview=None if preview is None else notifications.excerpt(preview),
        rating=rating,
    )
    if n:
        notes.append(n)


# ---- terms ----


def _parse_ids(raw: Sequence[str]) -> tuple[list[uuid.UUID], list[str]]:
    """(usable ids in order, strings that aren't ids at all — which can't be items)."""
    ids: list[uuid.UUID] = []
    junk: list[str] = []
    for r in raw:
        try:
            ids.append(uuid.UUID(r))
        except ValueError:
            junk.append(r)
    return ids, junk


def _offerable(item: Item, owner_id: uuid.UUID) -> bool:
    """Could `owner_id` put this item in an offer at all? (Being locked is checked apart.)"""
    c = item.collection
    return (
        c.user_id == owner_id
        and c.visibility == CollectionVisibility.public
        and c.is_tradeable
        and item.is_open_to_trade
    )


def _free(item: Item, trade_id: uuid.UUID | None) -> bool:
    return item.active_trade_id is None or item.active_trade_id == trade_id


async def _terms(
    session: AsyncSession,
    me: uuid.UUID,
    partner: uuid.UUID,
    body: schemas.TradeTermsRequest,
    *,
    trade_id: uuid.UUID | None = None,
) -> tuple[list[Item], list[Item]]:
    """Your items to give and theirs to get, in the order asked; 409 `item_unavailable`
    (details.itemIds) if any can't be traded here."""
    give_ids, give_junk = _parse_ids(body.you_give)
    get_ids, get_junk = _parse_ids(body.you_get)
    found = {
        i.id: i
        for i in await session.scalars(select(Item).where(Item.id.in_([*give_ids, *get_ids])))
    }

    def usable(item_id: uuid.UUID, owner: uuid.UUID) -> bool:
        item = found.get(item_id)
        return item is not None and _offerable(item, owner) and _free(item, trade_id)

    bad = [
        *give_junk,
        *get_junk,
        *(str(i) for i in give_ids if not usable(i, me)),
        *(str(i) for i in get_ids if not usable(i, partner)),
    ]
    if bad:
        raise conflict(
            "item_unavailable", "Some of these items can no longer be traded", {"itemIds": bad}
        )
    return [found[i] for i in give_ids], [found[i] for i in get_ids]


async def _add_version(
    session: AsyncSession,
    trade: Trade,
    author: User,
    give: Sequence[Item],
    get: Sequence[Item],
    message: str | None,
    number: int,
    *,
    version_id: uuid.UUID | None = None,
    now: datetime,
) -> TradeVersion:
    version = TradeVersion(
        id=version_id or uuid.uuid4(),
        trade_id=trade.id,
        number=number,
        author_id=author.id,
        message=message,
        created_at=now,
    )
    session.add(version)
    await session.flush()
    for owner, items in ((author.id, give), (trade.other(author.id), get)):
        for position, item in enumerate(items):
            session.add(
                TradeVersionItem(
                    version_id=version.id,
                    owner_id=owner,
                    item_id=item.id,
                    position=position,
                    title=item.title,
                    condition_grade=item.condition_grade,
                    estimated_value=item.estimated_value,
                    photo_key=next(
                        (
                            p.s3_key
                            for p in item.photos
                            if p.moderation_status == ModerationStatus.approved
                        ),
                        None,
                    ),
                )
            )
    # Whoever didn't write the terms has to answer; the clock restarts.
    trade.awaiting_user_id = trade.other(author.id)
    trade.expires_at = now + OFFER_TTL
    trade.updated_at = now
    await session.flush()
    return version


# ---- the actions ----


def _closed(trade: Trade) -> AppError:
    return conflict("trade_closed", f"This trade is {trade.status} — that's no longer possible")


def _not_your_turn(message: str = "It's the other side's turn to respond") -> AppError:
    return conflict("not_your_turn", message)


async def propose(
    session: AsyncSession, viewer: User, body: schemas.ProposeTradeRequest
) -> Outcome:
    replay = await find_replay(session, Trade, body.id, lambda t: t.proposer_id == viewer.id)
    if replay:
        return Outcome(replay, created=False)
    partner = await session.get(User, path_id(body.partner_id, "User"))
    if partner is None:
        raise not_found("User")
    if partner.id == viewer.id:
        raise invalid("You can't trade with yourself", {"partnerId": "self"})
    give, get = await _terms(session, viewer.id, partner.id, body)
    now = utcnow()
    trade = Trade(
        id=body.id or uuid.uuid4(),
        proposer_id=viewer.id,
        recipient_id=partner.id,
        status=TradeStatus.proposed,
        created_at=now,
        updated_at=now,
    )
    session.add(trade)
    await session.flush()
    await _add_version(session, trade, viewer, give, get, body.message, 1, now=now)
    out = Outcome(trade)
    await _notify(
        session,
        out.notifications,
        trade,
        to=partner.id,
        actor=viewer.id,
        type_=NotificationType.trade_offer_received,
        preview=body.message,
    )
    return out


async def counter(
    session: AsyncSession, viewer: User, raw_id: str, body: schemas.CounterTradeRequest
) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    if body.id and (existing := await session.get(TradeVersion, body.id)):
        if existing.trade_id == trade.id and existing.author_id == viewer.id:
            return Outcome(trade, created=False)
        raise conflict("id_conflict", "This id is already in use")
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if trade.awaiting_user_id != viewer.id:
        raise _not_your_turn()
    partner_id = trade.other(viewer.id)
    give, get = await _terms(session, viewer.id, partner_id, body, trade_id=trade.id)
    version, items = await _current(session, trade)
    if _ids_by_owner(items) == {
        viewer.id: {i.id for i in give},
        partner_id: {i.id for i in get},
    }:
        raise invalid(
            "A counteroffer has to change the items",
            {"youGive": "unchanged", "youGet": "unchanged"},
        )
    await _add_version(
        session, trade, viewer, give, get, body.message, version.number + 1,
        version_id=body.id, now=utcnow(),
    )  # fmt: skip
    out = Outcome(trade)
    await _notify(
        session,
        out.notifications,
        trade,
        to=partner_id,
        actor=viewer.id,
        type_=NotificationType.trade_countered,
        preview=body.message,
    )
    return out


async def accept(
    session: AsyncSession, viewer: User, raw_id: str, body: schemas.AcceptTradeRequest
) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    version, items = await _current(session, trade)
    # Retried after a lost response: same answer again.
    if (
        trade.status == TradeStatus.accepted
        and body.version_id == str(version.id)
        and version.author_id != viewer.id
    ):
        return Outcome(trade, created=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if trade.awaiting_user_id != viewer.id:
        raise _not_your_turn()
    if body.version_id != str(version.id):
        raise conflict(
            "offer_changed",
            "The terms changed since you looked — review them again",
            {"currentVersionId": str(version.id)},
        )
    # Lock the items (in id order) before judging them, so two accepts racing for the same
    # item can't both win.
    item_ids = sorted(vi.item_id for vi in items)
    locked = {
        i.id: i
        for i in await session.scalars(
            select(Item)
            .where(Item.id.in_(item_ids))
            .order_by(Item.id)
            .with_for_update(of=Item)
            .execution_options(populate_existing=True)
        )
    }
    unavailable = [
        str(vi.item_id)
        for vi in items
        if (item := locked.get(vi.item_id)) is None
        or not _offerable(item, vi.owner_id)
        or not _free(item, trade.id)
    ]
    if unavailable:
        raise conflict(
            "item_unavailable",
            "Some of these items can no longer be traded",
            {"itemIds": unavailable},
        )
    now = utcnow()
    trade.status = TradeStatus.accepted
    trade.accepted_at = now
    trade.updated_at = now
    trade.awaiting_user_id = None
    trade.expires_at = None
    for item in locked.values():
        item.active_trade_id = trade.id
    out = Outcome(trade, created=False)
    # Every other open offer that includes any of these items can't happen any more.
    # SKIP LOCKED: a trade someone is acting on right now finds its items taken (409
    # item_unavailable) rather than making two accepts wait on each other.
    for other in await _open_offers_with_items(session, item_ids, except_trade=trade.id):
        await expire_trade(session, other, TradeClosedReason.items_unavailable, out.notifications)
    await _notify(
        session,
        out.notifications,
        trade,
        to=trade.other(viewer.id),
        actor=viewer.id,
        type_=NotificationType.trade_accepted,
    )
    return out


async def _open_offers_with_items(
    session: AsyncSession, item_ids: Sequence[uuid.UUID], *, except_trade: uuid.UUID
) -> Sequence[Trade]:
    # The newest version's number, per trade (aliased so it can't correlate with the
    # TradeVersion in the EXISTS below).
    newest = aliased(TradeVersion)
    latest = (
        select(func.max(newest.number))
        .where(newest.trade_id == Trade.id)
        .correlate(Trade)
        .scalar_subquery()
    )
    includes = exists().where(
        TradeVersion.trade_id == Trade.id,
        TradeVersion.number == latest,
        TradeVersionItem.version_id == TradeVersion.id,
        TradeVersionItem.item_id.in_(item_ids),
    )
    return (
        await session.scalars(
            select(Trade)
            .where(Trade.status == TradeStatus.proposed, Trade.id != except_trade, includes)
            .order_by(Trade.id)
            .with_for_update(skip_locked=True)
        )
    ).all()


async def expire_trade(
    session: AsyncSession,
    trade: Trade,
    reason: TradeClosedReason,
    notes: list[Notification],
    *,
    now: datetime | None = None,
) -> None:
    """Both sides are told, except for a block (telling someone they were blocked invites
    harassment elsewhere)."""
    trade.status = TradeStatus.expired
    trade.closed_reason = reason
    trade.awaiting_user_id = None
    trade.expires_at = None
    trade.updated_at = now or utcnow()
    if reason == TradeClosedReason.blocked:
        return
    for user_id in (trade.proposer_id, trade.recipient_id):
        await _notify(
            session,
            notes,
            trade,
            to=user_id,
            actor=trade.other(user_id),
            type_=NotificationType.trade_expired,
        )


async def expire_stale(
    session: AsyncSession, user_id: uuid.UUID | None = None, *, now: datetime | None = None
) -> list[Notification]:
    """Offers nobody answered within 14 days expire. The worker sweeps all of them; the API
    also does the caller's own before every trade request, so the boxes are right even
    between sweeps."""
    now = now or utcnow()
    stmt = select(Trade).where(Trade.status == TradeStatus.proposed, Trade.expires_at <= now)
    if user_id:
        stmt = stmt.where(or_(Trade.proposer_id == user_id, Trade.recipient_id == user_id))
    notes: list[Notification] = []
    for trade in (await session.scalars(stmt.with_for_update(skip_locked=True))).all():
        await expire_trade(session, trade, TradeClosedReason.timed_out, notes, now=now)
    return notes


async def decline(session: AsyncSession, viewer: User, raw_id: str) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    if trade.status == TradeStatus.declined and trade.closed_by_id == viewer.id:
        return Outcome(trade, created=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if trade.awaiting_user_id != viewer.id:
        raise _not_your_turn("You can withdraw your own offer instead")
    return await _close(
        session, trade, viewer, TradeStatus.declined, NotificationType.trade_declined
    )


async def withdraw(session: AsyncSession, viewer: User, raw_id: str) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    if trade.status == TradeStatus.withdrawn and trade.closed_by_id == viewer.id:
        return Outcome(trade, created=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if trade.awaiting_user_id == viewer.id:
        raise _not_your_turn("You can decline their offer instead")
    return await _close(
        session, trade, viewer, TradeStatus.withdrawn, NotificationType.trade_withdrawn
    )


async def _close(
    session: AsyncSession,
    trade: Trade,
    viewer: User,
    status: TradeStatus,
    note: NotificationType,
) -> Outcome:
    trade.status = status
    trade.closed_by_id = viewer.id
    trade.awaiting_user_id = None
    trade.expires_at = None
    trade.updated_at = utcnow()
    out = Outcome(trade, created=False)
    await _notify(
        session, out.notifications, trade, to=trade.other(viewer.id), actor=viewer.id, type_=note
    )
    return out


async def _confirmation(
    session: AsyncSession, trade_id: uuid.UUID, user_id: uuid.UUID
) -> TradeConfirmation | None:
    return await session.get(TradeConfirmation, (trade_id, user_id))


def _proof_prefix(trade_id: uuid.UUID, user_id: uuid.UUID) -> str:
    return f"trades/{trade_id}/{user_id}/"


async def create_proof_ticket(
    session: AsyncSession, viewer: User, raw_id: str, storage: Storage
) -> collection_schemas.PhotoUploadTicket:
    trade = await get_trade(session, viewer, raw_id)
    if trade.status != TradeStatus.accepted or await _confirmation(session, trade.id, viewer.id):
        raise _closed(trade)
    key = f"{_proof_prefix(trade.id, viewer.id)}{uuid.uuid4().hex}.jpg"
    url, expires_at = await storage.presign_put(key, "image/jpeg")
    return collection_schemas.PhotoUploadTicket(
        upload_url=url, photo_key=key, expires_at=expires_at
    )


async def confirm_received(
    session: AsyncSession,
    viewer: User,
    raw_id: str,
    body: schemas.ConfirmReceivedRequest,
    storage: Storage,
) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    if await _confirmation(session, trade.id, viewer.id):
        return Outcome(trade, created=False)
    if trade.status != TradeStatus.accepted:
        raise _closed(trade)
    prefix = _proof_prefix(trade.id, viewer.id)
    name = body.photo_key.removeprefix(prefix)
    well_formed = body.photo_key.startswith(prefix) and name.endswith(".jpg") and "/" not in name
    if not well_formed or not await storage.exists(body.photo_key):
        raise invalid(
            "A proof photo is required — nothing has been uploaded under this photoKey",
            {"photoKey": "invalid"},
        )
    now = utcnow()
    session.add(
        TradeConfirmation(
            trade_id=trade.id,
            user_id=viewer.id,
            photo_key=body.photo_key,
            moderation_status=ModerationStatus.pending,
            confirmed_at=now,
        )
    )
    trade.updated_at = now
    await session.flush()
    partner_id = trade.other(viewer.id)
    complete = await _confirmation(session, trade.id, partner_id) is not None
    out = Outcome(trade, created=False, confirmed_now=True)
    if complete:
        await _complete(session, trade, now)
    await _notify(
        session,
        out.notifications,
        trade,
        to=partner_id,
        actor=viewer.id,
        type_=NotificationType.trade_completed if complete else NotificationType.trade_confirmed,
    )
    return out


async def _complete(session: AsyncSession, trade: Trade, now: datetime) -> None:
    """Both sides have what they were promised: what each gave leaves their collection.
    (Photos stay in storage — the snapshots in the trade history still show them.)"""
    _, items = await _current(session, trade)
    trade.status = TradeStatus.completed
    trade.completed_at = now
    trade.updated_at = now
    await session.execute(delete(Item).where(Item.id.in_([vi.item_id for vi in items])))


async def cancel(
    session: AsyncSession, viewer: User, raw_id: str, body: schemas.CancelTradeRequest
) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    if trade.status == TradeStatus.cancelled and trade.closed_by_id == viewer.id:
        return Outcome(trade, created=False)
    if trade.status != TradeStatus.accepted:
        raise _closed(trade)
    if await _confirmation(session, trade.id, viewer.id):
        raise conflict(
            "already_confirmed",
            "You've confirmed you received their items — report a problem instead",
        )
    now = utcnow()
    trade.status = TradeStatus.cancelled
    trade.closed_by_id = viewer.id
    trade.cancel_reason = body.reason
    trade.cancelled_at = now
    trade.updated_at = now
    _, items = await _current(session, trade)
    for item in await session.scalars(
        select(Item)
        .where(Item.id.in_([vi.item_id for vi in items]), Item.active_trade_id == trade.id)
        .order_by(Item.id)
        .with_for_update(of=Item)
        .execution_options(populate_existing=True)
    ):
        item.active_trade_id = None
    out = Outcome(trade, created=False)
    await _notify(
        session,
        out.notifications,
        trade,
        to=trade.other(viewer.id),
        actor=viewer.id,
        type_=NotificationType.trade_cancelled,
        preview=body.reason,
    )
    return out


async def rate(
    session: AsyncSession, viewer: User, raw_id: str, body: schemas.RateTradeRequest
) -> Outcome:
    trade = await get_trade(session, viewer, raw_id, lock=True)
    if trade.status != TradeStatus.completed:
        raise _closed(trade)
    if await session.get(TradeRating, (trade.id, viewer.id)):
        raise conflict("already_rated", "You've already rated this trade")
    partner_id = trade.other(viewer.id)
    session.add(
        TradeRating(
            trade_id=trade.id,
            rater_id=viewer.id,
            ratee_id=partner_id,
            score=body.score,
            comment=body.comment,
            created_at=(now := utcnow()),
        )
    )
    trade.updated_at = now
    await session.flush()
    await refresh_trust_score(session, partner_id)
    out = Outcome(trade)
    await _notify(
        session,
        out.notifications,
        trade,
        to=partner_id,
        actor=viewer.id,
        type_=NotificationType.trade_rated,
        preview=body.comment,
        rating=body.score,
    )
    return out


# ---- reading ----


def _box_filter(viewer_id: uuid.UUID, box: schemas.TradeBox) -> Any:
    """Every trade is in exactly one box."""
    confirmed = exists().where(
        TradeConfirmation.trade_id == Trade.id, TradeConfirmation.user_id == viewer_id
    )
    needs_you = or_(
        and_(Trade.status == TradeStatus.proposed, Trade.awaiting_user_id == viewer_id),
        and_(Trade.status == TradeStatus.accepted, ~confirmed),
    )
    if box == schemas.TradeBox.action:
        return needs_you
    if box == schemas.TradeBox.waiting:
        return and_(Trade.status.in_(OPEN_STATUSES), ~needs_you)
    return Trade.status.not_in(OPEN_STATUSES)


def _mine(viewer_id: uuid.UUID) -> Any:
    return or_(Trade.proposer_id == viewer_id, Trade.recipient_id == viewer_id)


async def list_trades(
    session: AsyncSession,
    viewer: User,
    box: schemas.TradeBox,
    params: PageParams,
    storage: Storage,
) -> schemas.TradePage:
    stmt = apply_keyset(
        select(Trade).where(_mine(viewer.id), _box_filter(viewer.id, box)),
        params,
        Trade.updated_at,
        Trade.id,
    )
    rows = (await session.scalars(stmt)).all()
    page = list(rows[: params.limit])
    # Most recently *updated* first, so the cursor keys on updated_at, not created_at.
    cursor = encode_cursor(page[-1].updated_at, page[-1].id) if len(rows) > params.limit else None
    return schemas.TradePage(
        data=await trades_out(session, viewer, page, storage), next_cursor=cursor
    )


async def action_count(session: AsyncSession, viewer: User) -> schemas.TradeActionCount:
    count = await session.scalar(
        select(func.count())
        .select_from(Trade)
        .where(_mine(viewer.id), _box_filter(viewer.id, schemas.TradeBox.action))
    )
    return schemas.TradeActionCount(count=count or 0)


class _Live(NamedTuple):
    id: uuid.UUID
    title: str
    condition_grade: Any
    active_trade_id: uuid.UUID | None
    is_open_to_trade: bool
    owner_id: uuid.UUID
    visibility: CollectionVisibility
    is_tradeable: bool


async def trade_out(
    session: AsyncSession, viewer: User, trade: Trade, storage: Storage
) -> schemas.Trade:
    return (await trades_out(session, viewer, [trade], storage))[0]


async def trades_out(
    session: AsyncSession, viewer: User, trades: Sequence[Trade], storage: Storage
) -> list[schemas.Trade]:
    if not trades:
        return []
    ids = [t.id for t in trades]
    versions = await _versions(session, ids)
    live = {
        row.id: _Live(*row)
        for row in await session.execute(
            select(
                Item.id,
                Item.title,
                Item.condition_grade,
                Item.active_trade_id,
                Item.is_open_to_trade,
                Collection.user_id,
                Collection.visibility,
                Collection.is_tradeable,
            )
            .join(Collection, Collection.id == Item.collection_id)
            .where(
                Item.id.in_(
                    {vi.item_id for vs in versions.values() for _, items in vs for vi in items}
                )
            )
        )
    }
    partner_ids = {t.other(viewer.id) for t in trades}
    partners = {
        u.id: u for u in await session.scalars(select(User).where(User.id.in_(partner_ids)))
    }
    reputation = await reputation_for(session, partner_ids)
    confirmations: dict[tuple[uuid.UUID, uuid.UUID], TradeConfirmation] = {
        (c.trade_id, c.user_id): c
        for c in await session.scalars(
            select(TradeConfirmation).where(TradeConfirmation.trade_id.in_(ids))
        )
    }
    ratings: dict[tuple[uuid.UUID, uuid.UUID], TradeRating] = {
        (r.trade_id, r.rater_id): r
        for r in await session.scalars(select(TradeRating).where(TradeRating.trade_id.in_(ids)))
    }

    def item_out(vi: TradeVersionItem, trade: Trade, *, check_available: bool) -> schemas.TradeItem:
        item = live.get(vi.item_id)
        available = True
        if check_available:
            available = (
                item is not None
                and item.owner_id == vi.owner_id
                and item.visibility == CollectionVisibility.public
                and item.is_tradeable
                and item.is_open_to_trade
                and _free_live(item, trade.id)
            )
        return schemas.TradeItem(
            id=vi.item_id,
            title=vi.title,
            condition_grade=vi.condition_grade,
            estimated_value=None if vi.estimated_value is None else float(vi.estimated_value),
            photo_url=storage.public_url(vi.photo_key) if vi.photo_key else None,
            is_available=available,
            is_changed=item is not None
            and (item.title != vi.title or item.condition_grade != vi.condition_grade),
        )

    def confirmation_out(
        c: TradeConfirmation | None, mine: bool
    ) -> schemas.TradeConfirmation | None:
        if c is None:
            return None
        show = mine or c.moderation_status == ModerationStatus.approved
        return schemas.TradeConfirmation(
            confirmed_at=c.confirmed_at, photo_url=storage.public_url(c.photo_key) if show else None
        )

    def rating_out(r: TradeRating | None) -> schemas.TradeRating | None:
        if r is None:
            return None
        return schemas.TradeRating(score=r.score, comment=r.comment, created_at=r.created_at)

    def sides(
        items: Sequence[TradeVersionItem], trade: Trade, me: uuid.UUID, *, current: bool
    ) -> tuple[list[schemas.TradeItem], list[schemas.TradeItem]]:
        # Availability only matters while the current terms can still be accepted.
        check = current and trade.status == TradeStatus.proposed
        return (
            [item_out(x, trade, check_available=check) for x in items if x.owner_id == me],
            [item_out(x, trade, check_available=check) for x in items if x.owner_id != me],
        )

    out: list[schemas.Trade] = []
    for trade in trades:
        me, partner_id = viewer.id, trade.other(viewer.id)
        partner = partners[partner_id]
        rep: Reputation = reputation[partner_id]
        proposed = trade.status == TradeStatus.proposed
        mine_done = (trade.id, me) in confirmations

        vs = versions[trade.id]
        current_version, current_items = vs[-1]
        you_give, you_get = sides(current_items, trade, me, current=True)
        needs_you = (proposed and trade.awaiting_user_id == me) or (
            trade.status == TradeStatus.accepted and not mine_done
        )
        if proposed:
            actions = (
                [
                    schemas.TradeAction.accept,
                    schemas.TradeAction.counter,
                    schemas.TradeAction.decline,
                ]
                if trade.awaiting_user_id == me
                else [schemas.TradeAction.withdraw]
            )
        elif trade.status == TradeStatus.accepted:
            actions = (
                []
                if mine_done
                else [schemas.TradeAction.confirm_received, schemas.TradeAction.cancel]
            )
        elif trade.status == TradeStatus.completed:
            actions = [] if (trade.id, me) in ratings else [schemas.TradeAction.rate]
        else:
            actions = []
        versions_out = []
        for v, v_items in vs:
            give, get = sides(v_items, trade, me, current=v is current_version)
            versions_out.append(
                schemas.TradeVersion(
                    id=v.id,
                    number=v.number,
                    by=_side(v.author_id, me),
                    you_give=give,
                    you_get=get,
                    message=v.message,
                    created_at=v.created_at,
                )
            )
        out.append(
            schemas.Trade(
                id=trade.id,
                partner=schemas.TradePartner(
                    id=partner.id,
                    display_name=partner.display_name,
                    avatar_url=user_schemas.avatar_url_for(partner, me, storage),
                    rating_average=rep.rating_average,
                    rating_count=rep.rating_count,
                    completed_trade_count=rep.completed_trade_count,
                ),
                status=trade.status,
                you_give=you_give,
                you_get=you_get,
                versions=versions_out,
                current_version_id=current_version.id,
                turn=("you" if trade.awaiting_user_id == me else "partner") if proposed else None,
                needs_you=needs_you,
                allowed_actions=actions,
                closed_by=_side(trade.closed_by_id, me) if trade.closed_by_id else None,
                closed_reason=trade.closed_reason,
                confirmations=schemas.TradeConfirmations(
                    you=confirmation_out(confirmations.get((trade.id, me)), True),
                    partner=confirmation_out(confirmations.get((trade.id, partner_id)), False),
                ),
                cancellation=(
                    schemas.TradeCancellation(
                        by=_side(trade.closed_by_id, me),
                        reason=trade.cancel_reason or "",
                        cancelled_at=trade.cancelled_at,
                    )
                    if trade.status == TradeStatus.cancelled
                    and trade.closed_by_id
                    and trade.cancelled_at
                    else None
                ),
                ratings=schemas.TradeRatings(
                    you=rating_out(ratings.get((trade.id, me))),
                    partner=rating_out(ratings.get((trade.id, partner_id))),
                ),
                expires_at=trade.expires_at if proposed else None,
                accepted_at=trade.accepted_at,
                completed_at=trade.completed_at,
                created_at=trade.created_at,
                updated_at=trade.updated_at,
            )
        )
    return out


def _side(user_id: uuid.UUID, me: uuid.UUID) -> Side:
    return "you" if user_id == me else "partner"


def _free_live(item: _Live, trade_id: uuid.UUID) -> bool:
    return item.active_trade_id is None or item.active_trade_id == trade_id


# ---- history (public, on profiles) ----


async def list_history(
    session: AsyncSession, target: User, viewer: User, params: PageParams, storage: Storage
) -> schemas.TradeHistoryPage:
    stmt = apply_keyset(
        select(Trade).where(
            Trade.status == TradeStatus.completed,
            or_(Trade.proposer_id == target.id, Trade.recipient_id == target.id),
        ),
        params,
        Trade.completed_at,  # type: ignore[arg-type]
        Trade.id,
    )
    rows = (await session.scalars(stmt)).all()
    trades = list(rows[: params.limit])
    cursor = (
        encode_cursor(trades[-1].completed_at, trades[-1].id)  # type: ignore[arg-type]
        if len(rows) > params.limit
        else None
    )
    versions = await _versions(session, [t.id for t in trades])
    partner_ids = {t.other(target.id) for t in trades}
    partners = {
        u.id: u for u in await session.scalars(select(User).where(User.id.in_(partner_ids)))
    }
    # The rating the partner gave the profile owner.
    received = {
        r.trade_id: r
        for r in await session.scalars(
            select(TradeRating).where(
                TradeRating.trade_id.in_([t.id for t in trades]), TradeRating.ratee_id == target.id
            )
        )
    }

    def items_out(items: Sequence[TradeVersionItem]) -> list[schemas.TradeHistoryItem]:
        return [
            schemas.TradeHistoryItem(
                title=i.title, photo_url=storage.public_url(i.photo_key) if i.photo_key else None
            )
            for i in items
        ]

    data = []
    for t in trades:
        partner = partners[t.other(target.id)]
        _, items = versions[t.id][-1]
        r = received.get(t.id)
        data.append(
            schemas.TradeHistoryEntry(
                id=t.id,
                partner=user_schemas.UserSummary(
                    id=partner.id,
                    display_name=partner.display_name,
                    avatar_url=user_schemas.avatar_url_for(partner, viewer.id, storage),
                ),
                gave=items_out([i for i in items if i.owner_id == target.id]),
                received=items_out([i for i in items if i.owner_id != target.id]),
                rating=None
                if r is None
                else schemas.TradeRating(score=r.score, comment=r.comment, created_at=r.created_at),
                completed_at=t.completed_at,
            )
        )
    return schemas.TradeHistoryPage(data=data, next_cursor=cursor)
