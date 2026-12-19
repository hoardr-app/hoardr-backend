"""What the rest of the app shows about a trader: average rating, rating count, completed
trades. Kept free of the trades service so profiles and matches can use it too."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.trades.models import Trade, TradeRating, TradeStatus
from app.modules.users.models import User


@dataclass(frozen=True)
class Reputation:
    rating_average: float | None = None  # 1-5, one decimal; None until rated
    rating_count: int = 0
    completed_trade_count: int = 0


def _one_decimal(avg: Decimal | float) -> float:
    return float(Decimal(avg).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


async def reputation_for(
    session: AsyncSession, user_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, Reputation]:
    """Every id gets an entry, zeroed for users without history."""
    if not user_ids:
        return {}
    ids = list(user_ids)
    ratings = {
        uid: (avg, count)
        for uid, avg, count in await session.execute(
            select(TradeRating.ratee_id, func.avg(TradeRating.score), func.count())
            .where(TradeRating.ratee_id.in_(ids))
            .group_by(TradeRating.ratee_id)
        )
    }
    sides = union_all(
        select(Trade.proposer_id.label("uid")).where(
            Trade.status == TradeStatus.completed, Trade.proposer_id.in_(ids)
        ),
        select(Trade.recipient_id.label("uid")).where(
            Trade.status == TradeStatus.completed, Trade.recipient_id.in_(ids)
        ),
    ).subquery()
    completed = {
        uid: n
        for uid, n in await session.execute(select(sides.c.uid, func.count()).group_by(sides.c.uid))
    }
    return {
        uid: Reputation(
            rating_average=_one_decimal(ratings[uid][0]) if uid in ratings else None,
            rating_count=ratings[uid][1] if uid in ratings else 0,
            completed_trade_count=completed.get(uid, 0),
        )
        for uid in ids
    }


async def refresh_trust_score(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Keeps the materialized `users.trust_score` (ARCHITECTURE.md §6.4) in step."""
    avg = await session.scalar(
        select(func.avg(TradeRating.score)).where(TradeRating.ratee_id == user_id)
    )
    await session.execute(
        update(User)
        .where(User.id == user_id)
        .values(trust_score=None if avg is None else float(avg))
    )
