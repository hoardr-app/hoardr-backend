"""What you'd want to know about someone before trading with them: their average
rating and how many trades they've completed. Read by profiles, matches and trades, so it
lives apart from the trade lifecycle (which depends on those modules)."""

import uuid
from collections import Counter
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import Storage
from app.modules.trades.models import Trade, TradeRating, TradeStatus
from app.modules.trades.schemas import TradePartner
from app.modules.users import schemas as user_schemas
from app.modules.users.models import User


def average(total: int, count: int) -> float | None:
    """1-5 to one decimal (halves round up), null until rated."""
    if not count:
        return None
    return float((Decimal(total) / count).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


async def reputation_of(
    session: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[float | None, int, int]]:
    """user id -> (ratingAverage, ratingCount, completedTradeCount)."""
    if not user_ids:
        return {}
    ratings = {
        ratee: (int(total), count)
        for ratee, total, count in await session.execute(
            select(TradeRating.ratee_id, func.sum(TradeRating.score), func.count())
            .where(TradeRating.ratee_id.in_(user_ids))
            .group_by(TradeRating.ratee_id)
        )
    }
    completed: Counter[uuid.UUID] = Counter()
    for side in (Trade.proposer_id, Trade.recipient_id):
        rows = await session.execute(
            select(side, func.count())
            .where(Trade.status == TradeStatus.completed, side.in_(user_ids))
            .group_by(side)
        )
        completed.update({user_id: count for user_id, count in rows})
    return {
        uid: (
            average(*ratings[uid]) if uid in ratings else None,
            ratings.get(uid, (0, 0))[1],
            completed[uid],
        )
        for uid in user_ids
    }


async def partners_out(
    session: AsyncSession, users: Sequence[User], viewer: User, storage: Storage
) -> dict[uuid.UUID, TradePartner]:
    reputations = await reputation_of(session, [u.id for u in users])
    return {
        u.id: TradePartner(
            id=u.id,
            display_name=u.display_name,
            avatar_url=user_schemas.avatar_url_for(u, viewer.id, storage),
            rating_average=reputations[u.id][0],
            rating_count=reputations[u.id][1],
            completed_trade_count=reputations[u.id][2],
        )
        for u in users
    }
