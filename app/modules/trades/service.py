"""The trade lifecycle: offer → counteroffers → accepted → both confirm receipt with a
proof photo → completed → ratings (contract: openapi.yaml "trading (Phase C)").

Only the two participants can see or touch a trade (anyone else gets a 404). Every
transition is idempotent where the contract says so, because the app retries after a
lost response.

Concurrency: every transition takes the trade's row lock. Accepting also locks the items
in the terms — *before* the trade row, in id order, so two overlapping accepts can't
deadlock — because accepting is what claims items (`Item.active_trade_id`), and what
expires every other open offer containing them.

Not built yet (arrive with their modules): blocking (`blocked` closes offers silently and
forbids new ones) and the scheduled sweep for stale offers — until then offers also
expire lazily, whenever either participant next touches /trades.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import (
    ColumnElement,
    and_,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from app.core.errors import conflict, invalid, not_found, path_id
from app.core.idempotency import find_replay
from app.core.pagination import PageParams, apply_keyset, split_page
from app.core.storage import Storage
from app.db.base import utcnow
from app.modules.collection import schemas as collection_schemas
from app.modules.collection import service as collection_svc
from app.modules.collection.models import Collection, CollectionVisibility, ConditionGrade, Item
from app.modules.notifications import service as notifications
from app.modules.notifications.models import Notification, NotificationType
from app.modules.trades import reputation, schemas
from app.modules.trades.models import (
    ClosedReason,
    Trade,
    TradeConfirmation,
    TradeRating,
    TradeStatus,
    TradeVersion,
    TradeVersionItem,
)
from app.modules.users import schemas as user_schemas
from app.modules.users.models import ModerationStatus, User

OFFER_TTL = timedelta(days=14)
OPEN = (TradeStatus.proposed, TradeStatus.accepted)

type Box = Literal["action", "waiting", "closed"]


@dataclass
class Outcome:
    """A finished transition: the trade, the notifications to push once the transaction
    has committed, and whether anything was actually done (False for an idempotent replay)."""

    trade: Trade
    notifications: list[Notification] = field(default_factory=list)
    changed: bool = True


def _link(trade: Trade) -> str:
    return f"hoardr://trades/{trade.id}"


async def _notify(
    session: AsyncSession,
    trade: Trade,
    to: uuid.UUID,
    actor: uuid.UUID,
    type_: NotificationType,
    *,
    preview: str | None = None,
    rating: int | None = None,
) -> Notification | None:
    return await notifications.notify(
        session,
        to,
        actor,
        type_,
        link=_link(trade),
        trade_id=trade.id,
        preview=preview,
        rating=rating,
    )


def _preview(text: str | None) -> str | None:
    return notifications.excerpt(text) if text else None


def _kept(items: Sequence[Notification | None]) -> list[Notification]:
    return [n for n in items if n is not None]


# ---- state, from one participant's side ----


def turn_of(trade: Trade, user_id: uuid.UUID) -> Literal["you", "partner"] | None:
    """Who has to respond while proposed: whoever didn't write the current version."""
    if trade.status != TradeStatus.proposed:
        return None
    return "partner" if trade.current.author_id == user_id else "you"


def _confirmation(trade: Trade, user_id: uuid.UUID) -> TradeConfirmation | None:
    return next((c for c in trade.confirmations if c.user_id == user_id), None)


def _rating(trade: Trade, rater_id: uuid.UUID) -> TradeRating | None:
    return next((r for r in trade.ratings if r.rater_id == rater_id), None)


def needs_you(trade: Trade, user_id: uuid.UUID) -> bool:
    return (trade.status == TradeStatus.proposed and turn_of(trade, user_id) == "you") or (
        trade.status == TradeStatus.accepted and _confirmation(trade, user_id) is None
    )


def allowed_actions(trade: Trade, user_id: uuid.UUID) -> list[schemas.TradeAction]:
    match trade.status:
        case TradeStatus.proposed:
            return (
                ["accept", "counter", "decline"]
                if turn_of(trade, user_id) == "you"
                else ["withdraw"]
            )
        case TradeStatus.accepted:
            return [] if _confirmation(trade, user_id) else ["confirm_received", "cancel"]
        case TradeStatus.completed:
            return [] if _rating(trade, user_id) else ["rate"]
        case _:
            return []


def _needs_you_clause(user_id: uuid.UUID) -> ColumnElement[bool]:
    """`needs_you` as SQL, for the boxes and the badge count."""
    latest_author = (
        select(TradeVersion.author_id)
        .where(TradeVersion.trade_id == Trade.id)
        .order_by(TradeVersion.number.desc())
        .limit(1)
        .scalar_subquery()
    )
    confirmed = (
        select(TradeConfirmation.user_id)
        .where(TradeConfirmation.trade_id == Trade.id, TradeConfirmation.user_id == user_id)
        .exists()
    )
    return or_(
        and_(Trade.status == TradeStatus.proposed, latest_author != user_id),
        and_(Trade.status == TradeStatus.accepted, ~confirmed),
    )


def _participant(user_id: uuid.UUID) -> ColumnElement[bool]:
    return or_(Trade.proposer_id == user_id, Trade.recipient_id == user_id)


# ---- loading ----


async def get_trade(session: AsyncSession, raw_id: str, user: User, *, lock: bool = False) -> Trade:
    """Participants only: anyone else gets a 404, like an id that doesn't exist."""
    stmt = select(Trade).where(Trade.id == path_id(raw_id, "Trade"), _participant(user.id))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    trade = await session.scalar(stmt)
    if trade is None:
        raise not_found("Trade")
    return trade


def _closed(trade: Trade) -> Exception:
    return conflict("trade_closed", f"This trade is {trade.status} — that's no longer possible")


def _touch(trade: Trade, at: datetime | None = None) -> datetime:
    trade.updated_at = at or utcnow()
    return trade.updated_at


# ---- items ----


@dataclass(frozen=True)
class LiveItem:
    id: uuid.UUID
    owner_id: uuid.UUID
    title: str
    condition_grade: ConditionGrade | None
    estimated_value: Decimal | None
    active_trade_id: uuid.UUID | None
    offerable: bool

    def usable_by(self, owner_id: uuid.UUID, trade_id: uuid.UUID | None) -> bool:
        """Can `owner_id` still put this in (this) trade? Open to trade, in a public,
        tradeable collection, and not locked by *another* accepted trade."""
        return (
            self.owner_id == owner_id
            and self.offerable
            and self.active_trade_id in (None, trade_id)
        )


async def _live_items(
    session: AsyncSession, ids: Sequence[uuid.UUID] | set[uuid.UUID]
) -> dict[uuid.UUID, LiveItem]:
    if not ids:
        return {}
    rows = await session.execute(
        select(
            Item.id,
            Collection.user_id,
            Item.title,
            Item.condition_grade,
            Item.estimated_value,
            Item.active_trade_id,
            Item.is_open_to_trade
            & (Collection.visibility == CollectionVisibility.public)
            & Collection.is_tradeable,
        )
        .join(Collection, Collection.id == Item.collection_id)
        .where(Item.id.in_(ids))
    )
    return {r[0]: LiveItem(*r) for r in rows}


async def _lock_items(session: AsyncSession, ids: Sequence[uuid.UUID]) -> None:
    """Always in id order, so overlapping transactions queue up instead of deadlocking."""
    if ids:
        await session.execute(
            select(Item.id).where(Item.id.in_(ids)).order_by(Item.id).with_for_update()
        )


def _parse_id(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def _unavailable(raw_ids: list[str]) -> Exception:
    return conflict(
        "item_unavailable",
        "Some of these items can no longer be traded",
        {"itemIds": raw_ids},
    )


async def _snapshot_terms(
    session: AsyncSession,
    user_id: uuid.UUID,
    partner_id: uuid.UUID,
    body: schemas.TradeTermsRequest,
    *,
    trade_id: uuid.UUID | None = None,
) -> list[TradeVersionItem]:
    """Checks the terms and snapshots the items as they are right now."""
    errors = {
        key: "an array of distinct item ids"
        for key, ids in (("youGive", body.you_give), ("youGet", body.you_get))
        if len(set(ids)) != len(ids)
    }
    if errors:
        raise invalid("Trade terms are invalid", errors)

    sides = [(user_id, body.you_give), (partner_id, body.you_get)]
    parsed = {raw: _parse_id(raw) for _, raws in sides for raw in raws}
    live = await _live_items(session, {i for i in parsed.values() if i})
    bad = [
        raw
        for owner_id, raws in sides
        for raw in raws
        if (item_id := parsed[raw]) is None
        or item_id not in live
        or not live[item_id].usable_by(owner_id, trade_id)
    ]
    if bad:
        raise _unavailable(bad)

    covers = await collection_svc.approved_cover_keys(session, [i for i in parsed.values() if i])
    snapshots: list[TradeVersionItem] = []
    for owner_id, raws in sides:
        for raw in raws:
            item = live[parsed[raw]]  # type: ignore[index]  # checked above
            snapshots.append(
                TradeVersionItem(
                    owner_id=owner_id,
                    item_id=item.id,
                    position=len(snapshots),
                    title=item.title,
                    condition_grade=item.condition_grade,
                    estimated_value=item.estimated_value,
                    photo_key=covers.get(item.id),
                )
            )
    return snapshots


def _add_version(
    trade: Trade,
    author_id: uuid.UUID,
    items: list[TradeVersionItem],
    message: str | None,
    version_id: uuid.UUID | None = None,
) -> TradeVersion:
    version = TradeVersion(
        id=version_id or uuid.uuid4(),
        number=len(trade.versions) + 1,
        author_id=author_id,
        message=message or None,
        items=items,
    )
    trade.versions.append(version)
    _touch(trade)
    return version


def _same_terms(
    trade: Trade, user_id: uuid.UUID, partner_id: uuid.UUID, items: list[TradeVersionItem]
) -> bool:
    def ids(owner_id: uuid.UUID, of: Sequence[TradeVersionItem]) -> set[uuid.UUID]:
        return {i.item_id for i in of if i.owner_id == owner_id}

    current = trade.current.items
    return ids(user_id, items) == ids(user_id, current) and ids(partner_id, items) == ids(
        partner_id, current
    )


# ---- proposing and negotiating ----


async def propose(session: AsyncSession, user: User, body: schemas.ProposeTradeRequest) -> Outcome:
    replay = await find_replay(session, Trade, body.id, lambda t: t.proposer_id == user.id)
    if replay:
        return Outcome(replay, changed=False)

    partner_id = _parse_id(body.partner_id)
    partner = await session.get(User, partner_id) if partner_id else None
    if partner is None:
        raise not_found("User")
    if partner.id == user.id:
        raise invalid("You can't trade with yourself", {"partnerId": "self"})

    items = await _snapshot_terms(session, user.id, partner.id, body)
    # Collections are initialised so serializing the new trade never lazy-loads.
    trade = Trade(
        id=body.id or uuid.uuid4(),
        proposer_id=user.id,
        recipient_id=partner.id,
        confirmations=[],
        ratings=[],
    )
    _add_version(trade, user.id, items, body.message)
    session.add(trade)
    await session.flush()
    note = await _notify(
        session,
        trade,
        partner.id,
        user.id,
        NotificationType.trade_offer_received,
        preview=_preview(body.message),
    )
    return Outcome(trade, _kept([note]))


async def counter(
    session: AsyncSession, user: User, trade: Trade, body: schemas.CounterTradeRequest
) -> Outcome:
    replay = await find_replay(
        session,
        TradeVersion,
        body.id,
        lambda v: v.trade_id == trade.id and v.author_id == user.id,
    )
    if replay:
        return Outcome(trade, changed=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if turn_of(trade, user.id) != "you":
        raise conflict("not_your_turn", "It's the other side's turn to respond")

    partner_id = trade.partner_of(user.id)
    items = await _snapshot_terms(session, user.id, partner_id, body, trade_id=trade.id)
    if _same_terms(trade, user.id, partner_id, items):
        raise invalid(
            "A counteroffer has to change the items",
            {"youGive": "unchanged", "youGet": "unchanged"},
        )
    _add_version(trade, user.id, items, body.message, body.id)
    await session.flush()
    note = await _notify(
        session,
        trade,
        partner_id,
        user.id,
        NotificationType.trade_countered,
        preview=_preview(body.message),
    )
    return Outcome(trade, _kept([note]))


async def decline(session: AsyncSession, user: User, trade: Trade) -> Outcome:
    if trade.status == TradeStatus.declined and trade.closed_by_id == user.id:
        return Outcome(trade, changed=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if turn_of(trade, user.id) != "you":
        raise conflict("not_your_turn", "You can withdraw your own offer instead")
    trade.status, trade.closed_by_id = TradeStatus.declined, user.id
    _touch(trade)
    note = await _notify(
        session, trade, trade.partner_of(user.id), user.id, NotificationType.trade_declined
    )
    return Outcome(trade, _kept([note]))


async def withdraw(session: AsyncSession, user: User, trade: Trade) -> Outcome:
    if trade.status == TradeStatus.withdrawn and trade.closed_by_id == user.id:
        return Outcome(trade, changed=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if turn_of(trade, user.id) != "partner":
        raise conflict("not_your_turn", "You can decline their offer instead")
    trade.status, trade.closed_by_id = TradeStatus.withdrawn, user.id
    _touch(trade)
    note = await _notify(
        session, trade, trade.partner_of(user.id), user.id, NotificationType.trade_withdrawn
    )
    return Outcome(trade, _kept([note]))


# ---- accepting ----


async def accept(
    session: AsyncSession, user: User, raw_id: str, body: schemas.AcceptTradeRequest
) -> Outcome:
    # Items first, then the trade (see the module docstring): peek, lock, re-read.
    peek = await get_trade(session, raw_id, user)
    await _lock_items(session, [i.item_id for i in peek.current.items])
    trade = await get_trade(session, raw_id, user, lock=True)
    current = trade.current

    # Retried after a lost response: the same answer again.
    if (
        trade.accepted_at is not None
        and _parse_id(body.version_id) == current.id
        and current.author_id != user.id
    ):
        return Outcome(trade, changed=False)
    if trade.status != TradeStatus.proposed:
        raise _closed(trade)
    if turn_of(trade, user.id) != "you":
        raise conflict("not_your_turn", "It's the other side's turn to respond")
    if _parse_id(body.version_id) != current.id:
        raise conflict(
            "offer_changed",
            "The terms changed since you looked — review them again",
            {"currentVersionId": str(current.id)},
        )

    bad = await _unavailable_items(session, trade)
    if bad:
        raise _unavailable([str(i) for i in bad])

    item_ids = [i.item_id for i in current.items]
    now = utcnow()
    await session.execute(
        update(Item).where(Item.id.in_(item_ids)).values(active_trade_id=trade.id)
    )
    trade.status, trade.accepted_at = TradeStatus.accepted, now
    _touch(trade, now)

    notes = [
        await _notify(
            session, trade, trade.partner_of(user.id), user.id, NotificationType.trade_accepted
        )
    ]
    # Every other open offer containing any of these items can't happen any more.
    for other in await _open_offers_with(session, item_ids, except_id=trade.id):
        notes += await _expire(session, other, ClosedReason.items_unavailable)
    return Outcome(trade, _kept(notes))


async def _unavailable_items(session: AsyncSession, trade: Trade) -> list[uuid.UUID]:
    """Item ids in the current terms that can't be traded any more (deleted, taken off
    trade, collection made private/untradeable, or locked by another trade)."""
    snaps = trade.current.items
    live = await _live_items(session, {i.item_id for i in snaps})
    return [
        i.item_id
        for i in snaps
        if i.item_id not in live or not live[i.item_id].usable_by(i.owner_id, trade.id)
    ]


async def _open_offers_with(
    session: AsyncSession, item_ids: Sequence[uuid.UUID], *, except_id: uuid.UUID
) -> Sequence[Trade]:
    """Proposed trades whose *current* terms include any of `item_ids`, locked in id order."""
    newer = aliased(TradeVersion)  # not TradeVersion itself: it would auto-correlate away
    latest = select(func.max(newer.number)).where(newer.trade_id == Trade.id).scalar_subquery()
    ids = (
        select(Trade.id)
        .join(TradeVersion, TradeVersion.trade_id == Trade.id)
        .join(TradeVersionItem, TradeVersionItem.version_id == TradeVersion.id)
        .where(
            Trade.status == TradeStatus.proposed,
            Trade.id != except_id,
            TradeVersion.number == latest,
            TradeVersionItem.item_id.in_(item_ids),
        )
    )
    return (
        await session.scalars(
            select(Trade)
            .where(Trade.id.in_(ids))
            .order_by(Trade.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()


async def _expire(
    session: AsyncSession, trade: Trade, reason: ClosedReason
) -> list[Notification | None]:
    trade.status, trade.closed_reason = TradeStatus.expired, reason
    _touch(trade)
    if reason == ClosedReason.blocked:  # telling someone they were blocked invites harassment
        return []
    a, b = trade.participant_ids
    return [
        await _notify(session, trade, a, b, NotificationType.trade_expired),
        await _notify(session, trade, b, a, NotificationType.trade_expired),
    ]


async def expire_stale(session: AsyncSession, user: User) -> list[Notification]:
    """Offers nobody answered for 14 days expire (closedReason timed_out). Run before
    every /trades request until a scheduled sweep exists; only touches `user`'s trades."""
    latest = (
        select(func.max(TradeVersion.created_at))
        .where(TradeVersion.trade_id == Trade.id)
        .scalar_subquery()
    )
    stale = (
        await session.scalars(
            select(Trade)
            .where(
                Trade.status == TradeStatus.proposed,
                _participant(user.id),
                latest < utcnow() - OFFER_TTL,
            )
            .order_by(Trade.id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    ).all()
    notes: list[Notification | None] = []
    for trade in stale:
        notes += await _expire(session, trade, ClosedReason.timed_out)
    return _kept(notes)


# ---- after acceptance ----


async def create_proof_ticket(
    user: User, trade: Trade, storage: Storage
) -> collection_schemas.PhotoUploadTicket:
    if trade.status != TradeStatus.accepted or _confirmation(trade, user.id):
        raise _closed(trade)
    key = f"trades/{trade.id}/{user.id}/{uuid.uuid4().hex}.jpg"
    url, expires_at = await storage.presign_put(key, "image/jpeg")
    return collection_schemas.PhotoUploadTicket(
        upload_url=url, photo_key=key, expires_at=expires_at
    )


async def confirm_received(
    session: AsyncSession,
    user: User,
    trade: Trade,
    body: schemas.ConfirmReceivedRequest,
    storage: Storage,
) -> Outcome:
    if _confirmation(trade, user.id):
        return Outcome(trade, changed=False)
    if trade.status != TradeStatus.accepted:
        raise _closed(trade)
    prefix = f"trades/{trade.id}/{user.id}/"
    name = body.photo_key.removeprefix(prefix)
    if not (
        body.photo_key.startswith(prefix)
        and name.endswith(".jpg")
        and "/" not in name
        and await storage.exists(body.photo_key)
    ):
        raise invalid(
            "A proof photo is required — nothing has been uploaded under this photoKey",
            {"photoKey": "invalid"},
        )

    now = utcnow()
    trade.confirmations.append(
        TradeConfirmation(
            user_id=user.id,
            photo_key=body.photo_key,
            moderation_status=ModerationStatus.pending,
            confirmed_at=now,
        )
    )
    _touch(trade, now)
    partner_id = trade.partner_of(user.id)
    complete = _confirmation(trade, partner_id) is not None
    if complete:
        # What each side gave leaves their collection. The photos stay in storage:
        # the trade history still shows them.
        item_ids = [i.item_id for i in trade.current.items]
        await _lock_items(session, item_ids)
        await session.execute(
            delete(Item).where(Item.id.in_(item_ids), Item.active_trade_id == trade.id)
        )
        trade.status, trade.completed_at = TradeStatus.completed, now
    await session.flush()
    note = await _notify(
        session,
        trade,
        partner_id,
        user.id,
        NotificationType.trade_completed if complete else NotificationType.trade_confirmed,
    )
    return Outcome(trade, _kept([note]))


async def cancel(
    session: AsyncSession, user: User, trade: Trade, body: schemas.CancelTradeRequest
) -> Outcome:
    if trade.status == TradeStatus.cancelled and trade.closed_by_id == user.id:
        return Outcome(trade, changed=False)
    if trade.status != TradeStatus.accepted:
        raise _closed(trade)
    if _confirmation(trade, user.id):
        raise conflict(
            "already_confirmed",
            "You've confirmed you received their items — report a problem instead",
        )
    now = utcnow()
    trade.status, trade.closed_by_id = TradeStatus.cancelled, user.id
    trade.cancel_reason, trade.cancelled_at = body.reason, now
    _touch(trade, now)
    item_ids = [i.item_id for i in trade.current.items]
    await _lock_items(session, item_ids)
    await session.execute(
        update(Item)
        .where(Item.id.in_(item_ids), Item.active_trade_id == trade.id)
        .values(active_trade_id=None)
    )
    note = await _notify(
        session,
        trade,
        trade.partner_of(user.id),
        user.id,
        NotificationType.trade_cancelled,
        preview=_preview(body.reason),
    )
    return Outcome(trade, _kept([note]))


async def rate(
    session: AsyncSession, user: User, trade: Trade, body: schemas.RateTradeRequest
) -> Outcome:
    if trade.status != TradeStatus.completed:
        raise _closed(trade)
    if _rating(trade, user.id):
        raise conflict("already_rated", "You've already rated this trade")
    partner_id = trade.partner_of(user.id)
    trade.ratings.append(
        TradeRating(
            rater_id=user.id, ratee_id=partner_id, score=body.score, comment=body.comment or None
        )
    )
    _touch(trade)
    await session.flush()

    # The materialized aggregate that /me exposes as trustScore.
    total, count = (
        await session.execute(
            select(func.sum(TradeRating.score), func.count()).where(
                TradeRating.ratee_id == partner_id
            )
        )
    ).one()
    ratee = await session.get(User, partner_id)
    if ratee is not None:
        ratee.trust_score = reputation.average(int(total), count)
    note = await _notify(
        session,
        trade,
        partner_id,
        user.id,
        NotificationType.trade_rated,
        preview=_preview(body.comment),
        rating=body.score,
    )
    return Outcome(trade, _kept([note]))


# ---- reading ----


def _as(me: uuid.UUID, user_id: uuid.UUID | None) -> Literal["you", "partner"] | None:
    if user_id is None:
        return None
    return "you" if user_id == me else "partner"


def _item_out(
    snap: TradeVersionItem,
    live: dict[uuid.UUID, LiveItem],
    storage: Storage,
    *,
    available: bool,
) -> schemas.TradeItem:
    current = live.get(snap.item_id)
    return schemas.TradeItem(
        id=snap.item_id,
        title=snap.title,
        condition_grade=snap.condition_grade,
        estimated_value=None if snap.estimated_value is None else float(snap.estimated_value),
        photo_url=storage.public_url(snap.photo_key) if snap.photo_key else None,
        is_available=available,
        # Edited since these terms were proposed — worth pointing out before anyone accepts.
        is_changed=current is not None
        and (current.title != snap.title or current.condition_grade != snap.condition_grade),
    )


def _confirmation_out(
    c: TradeConfirmation | None, *, mine: bool, storage: Storage
) -> schemas.TradeConfirmation | None:
    if c is None:
        return None
    visible = mine or c.moderation_status == ModerationStatus.approved
    return schemas.TradeConfirmation(
        confirmed_at=c.confirmed_at, photo_url=storage.public_url(c.photo_key) if visible else None
    )


def _rating_out(r: TradeRating | None) -> schemas.TradeRating | None:
    return None if r is None else schemas.TradeRating.model_validate(r)


async def trades_out(
    session: AsyncSession, trades: Sequence[Trade], viewer: User, storage: Storage
) -> list[schemas.Trade]:
    if not trades:
        return []
    live = await _live_items(
        session, {i.item_id for t in trades for v in t.versions for i in v.items}
    )
    partner_ids = {t.partner_of(viewer.id) for t in trades}
    partner_users = (await session.scalars(select(User).where(User.id.in_(partner_ids)))).all()
    partners = await reputation.partners_out(session, partner_users, viewer, storage)
    return [_trade_out(t, viewer, storage, live, partners[t.partner_of(viewer.id)]) for t in trades]


async def trade_out(
    session: AsyncSession, trade: Trade, viewer: User, storage: Storage
) -> schemas.Trade:
    return (await trades_out(session, [trade], viewer, storage))[0]


def _trade_out(
    trade: Trade,
    viewer: User,
    storage: Storage,
    live: dict[uuid.UUID, LiveItem],
    partner: schemas.TradePartner,
) -> schemas.Trade:
    me, partner_id, current = viewer.id, partner.id, trade.current
    # Availability only matters while the terms can still be accepted.
    unavailable = (
        {
            i.item_id
            for i in current.items
            if i.item_id not in live or not live[i.item_id].usable_by(i.owner_id, trade.id)
        }
        if trade.status == TradeStatus.proposed
        else set()
    )

    def side(version: TradeVersion, owner_id: uuid.UUID) -> list[schemas.TradeItem]:
        return [
            _item_out(
                i,
                live,
                storage,
                available=version is not current or i.item_id not in unavailable,
            )
            for i in version.given_by(owner_id)
        ]

    cancellation = (
        schemas.TradeCancellation(
            by=_as(me, trade.closed_by_id) or "partner",
            reason=trade.cancel_reason or "",
            cancelled_at=trade.cancelled_at,
        )
        if trade.cancelled_at
        else None
    )
    return schemas.Trade(
        id=trade.id,
        partner=partner,
        status=trade.status,
        you_give=side(current, me),
        you_get=side(current, partner_id),
        versions=[
            schemas.TradeVersion(
                id=v.id,
                number=v.number,
                by=_as(me, v.author_id) or "partner",
                you_give=side(v, me),
                you_get=side(v, partner_id),
                message=v.message,
                created_at=v.created_at,
            )
            for v in trade.versions
        ],
        current_version_id=current.id,
        turn=turn_of(trade, me),
        needs_you=needs_you(trade, me),
        allowed_actions=allowed_actions(trade, me),
        closed_by=_as(me, trade.closed_by_id),
        closed_reason=trade.closed_reason,
        confirmations=schemas.TradeConfirmations(
            you=_confirmation_out(_confirmation(trade, me), mine=True, storage=storage),
            partner=_confirmation_out(
                _confirmation(trade, partner_id), mine=False, storage=storage
            ),
        ),
        cancellation=cancellation,
        ratings=schemas.TradeRatings(
            you=_rating_out(_rating(trade, me)), partner=_rating_out(_rating(trade, partner_id))
        ),
        expires_at=current.created_at + OFFER_TTL if trade.status == TradeStatus.proposed else None,
        accepted_at=trade.accepted_at,
        completed_at=trade.completed_at,
        created_at=trade.created_at,
        updated_at=trade.updated_at,
    )


async def list_trades(
    session: AsyncSession, viewer: User, storage: Storage, box: Box, params: PageParams
) -> schemas.TradePage:
    """Every trade is in exactly one box: action (needs you), waiting (open, on your
    partner) or closed."""
    needs = _needs_you_clause(viewer.id)
    is_open = Trade.status.in_(OPEN)
    in_box = {"action": needs, "waiting": and_(is_open, ~needs), "closed": ~is_open}[box]
    stmt = apply_keyset(
        select(Trade).where(_participant(viewer.id), in_box), params, Trade.updated_at, Trade.id
    )
    rows, cursor = split_page((await session.scalars(stmt)).all(), params, lambda t: t.updated_at)
    return schemas.TradePage(
        data=await trades_out(session, rows, viewer, storage), next_cursor=cursor
    )


async def action_count(session: AsyncSession, viewer: User) -> schemas.TradeActionCount:
    count = await session.scalar(
        select(func.count())
        .select_from(Trade)
        .where(_participant(viewer.id), _needs_you_clause(viewer.id))
    )
    return schemas.TradeActionCount(count=count or 0)


async def list_history(
    session: AsyncSession, target: User, viewer: User, storage: Storage, params: PageParams
) -> schemas.TradeHistoryPage:
    """`target`'s completed trades, newest first, from their side. Anyone signed in can
    read it (it's on the profile), but only participants can open the trade itself."""
    completed_at: InstrumentedAttribute[datetime] = Trade.completed_at  # type: ignore[assignment]
    stmt = apply_keyset(
        select(Trade).where(Trade.status == TradeStatus.completed, _participant(target.id)),
        params,
        completed_at,
        Trade.id,
    )
    rows, cursor = split_page(
        (await session.scalars(stmt)).all(), params, lambda t: t.completed_at or t.updated_at
    )
    partners = {
        u.id: u
        for u in await session.scalars(
            select(User).where(User.id.in_({t.partner_of(target.id) for t in rows}))
        )
    }

    def snapshots(trade: Trade, owner_id: uuid.UUID) -> list[schemas.TradeHistoryItem]:
        return [
            schemas.TradeHistoryItem(
                title=i.title, photo_url=storage.public_url(i.photo_key) if i.photo_key else None
            )
            for i in trade.current.given_by(owner_id)
        ]

    data = []
    for t in rows:
        partner = partners[t.partner_of(target.id)]
        data.append(
            schemas.TradeHistoryEntry(
                id=t.id,
                partner=user_schemas.UserSummary(
                    id=partner.id,
                    display_name=partner.display_name,
                    avatar_url=user_schemas.avatar_url_for(partner, viewer.id, storage),
                ),
                gave=snapshots(t, target.id),
                received=snapshots(t, partner.id),
                # What the partner thought of the profile owner.
                rating=_rating_out(_rating(t, partner.id)),
                completed_at=t.completed_at or t.updated_at,
            )
        )
    return schemas.TradeHistoryPage(data=data, next_cursor=cursor)
