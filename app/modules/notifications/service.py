"""In-app notifications and push-device registration.

Producers (follows, reactions, comments, later trades and matches) call `notify` inside
their own transaction and dispatch the push after commit. Notifications are private:
you only ever see and mark your own (anyone else's ids are ignored).
Not yet filtered by blocking, which arrives with trust_safety.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import PageParams, apply_keyset, split_page
from app.core.storage import Storage
from app.db.base import utcnow
from app.modules.notifications import schemas
from app.modules.notifications.models import Device, DevicePlatform, Notification, NotificationType
from app.modules.social.models import ReactionType
from app.modules.users import schemas as user_schemas
from app.modules.users.models import User

PREVIEW_LENGTH = 100


def excerpt(text: str) -> str:
    return text if len(text) <= PREVIEW_LENGTH else f"{text[: PREVIEW_LENGTH - 1]}…"


# ---- producing ----


async def notify(
    session: AsyncSession,
    user_id: uuid.UUID,
    actor_id: uuid.UUID,
    type_: NotificationType,
    *,
    link: str,
    post_id: uuid.UUID | None = None,
    comment_id: uuid.UUID | None = None,
    trade_id: uuid.UUID | None = None,
    reaction: ReactionType | None = None,
    rating: int | None = None,
    preview: str | None = None,
) -> Notification | None:
    """Adds a notification for `user_id`; never for your own actions. Returns it so the
    caller can dispatch the push once the transaction has committed."""
    if user_id == actor_id:
        return None
    notification = Notification(
        user_id=user_id,
        actor_id=actor_id,
        type=type_,
        post_id=post_id,
        comment_id=comment_id,
        trade_id=trade_id,
        reaction=reaction,
        rating=rating,
        preview=preview,
        link=link,
    )
    session.add(notification)
    await session.flush()
    return notification


async def withdraw(session: AsyncSession, *where: ColumnElement[bool]) -> None:
    """Undoing an action (unfollow, unreact) takes its notification back."""
    await session.execute(delete(Notification).where(*where))


# ---- reading ----


async def list_notifications(
    session: AsyncSession, viewer: User, storage: Storage, params: PageParams
) -> schemas.NotificationPage:
    stmt = apply_keyset(
        select(Notification).where(Notification.user_id == viewer.id),
        params,
        Notification.created_at,
        Notification.id,
    )
    rows, cursor = split_page((await session.scalars(stmt)).all(), params)
    actors = {
        u.id: u
        for u in await session.scalars(select(User).where(User.id.in_({n.actor_id for n in rows})))
    }
    data = [
        schemas.Notification(
            id=n.id,
            type=n.type,
            actor=user_schemas.UserSummary(
                id=n.actor_id,
                display_name=actors[n.actor_id].display_name,
                avatar_url=user_schemas.avatar_url_for(actors[n.actor_id], viewer.id, storage),
            ),
            post_id=n.post_id,
            trade_id=n.trade_id,
            reaction=n.reaction,
            rating=n.rating,
            preview=n.preview,
            link=n.link,
            read_at=n.read_at,
            created_at=n.created_at,
        )
        for n in rows
    ]
    return schemas.NotificationPage(data=data, next_cursor=cursor)


async def unread_count(session: AsyncSession, viewer: User) -> schemas.UnreadCount:
    count = await session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == viewer.id, Notification.read_at.is_(None))
    )
    return schemas.UnreadCount(count=count or 0)


async def mark_read(
    session: AsyncSession, viewer: User, ids: Sequence[str] | None
) -> schemas.UnreadCount:
    stmt = (
        update(Notification)
        .where(Notification.user_id == viewer.id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    if ids is not None:
        wanted = []
        for raw in ids:
            try:
                wanted.append(uuid.UUID(raw))
            except ValueError:
                continue  # ids that aren't ours can't match anything
        stmt = stmt.where(Notification.id.in_(wanted))
    await session.execute(stmt)
    return await unread_count(session, viewer)


# ---- devices ----


async def register_device(
    session: AsyncSession, user: User, token: str, platform: DevicePlatform
) -> None:
    """Idempotent; a token already registered to another account moves to this one."""
    stmt = pg_insert(Device).values(token=token, user_id=user.id, platform=platform)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["token"], set_={"user_id": user.id, "platform": platform}
        )
    )


async def unregister_device(session: AsyncSession, user: User, token: str) -> None:
    """Idempotent; you can only drop your own tokens."""
    await session.execute(delete(Device).where(Device.token == token, Device.user_id == user.id))
