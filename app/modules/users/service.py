"""Profiles, follows, user search and avatars.

Profiles are readable by any signed-in user. Fields owned by modules that aren't
built yet are neutral until those land: `is_blocked` (trust_safety). Blocking also adds the 404
rule from the contract (a user who blocked you is invisible to you) in `get_user`.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, invalid, not_found, path_id
from app.core.pagination import PageParams, apply_keyset, split_page
from app.core.storage import Storage
from app.modules.collection import schemas as collection_schemas
from app.modules.collection import service as collection_svc
from app.modules.collection.models import Collection, CollectionVisibility
from app.modules.notifications import service as notifications
from app.modules.notifications.models import Notification, NotificationType
from app.modules.social.models import Post
from app.modules.trades import reputation
from app.modules.users import schemas
from app.modules.users.models import Follow, ModerationStatus, User

# ---- loading ----


async def get_user(session: AsyncSession, raw_id: str, viewer: User) -> User:
    """404 for unknown ids. (Blocked-by-them also becomes a 404 here once blocking exists.)"""
    user = await session.get(User, path_id(raw_id, "User"))
    if user is None:
        raise not_found("User")
    return user


# ---- profile ----


async def profile_out(
    session: AsyncSession, target: User, viewer: User, storage: Storage
) -> schemas.UserProfile:
    followers = (
        select(func.count())
        .select_from(Follow)
        .where(Follow.followee_id == target.id)
        .scalar_subquery()
    )
    following = (
        select(func.count())
        .select_from(Follow)
        .where(Follow.follower_id == target.id)
        .scalar_subquery()
    )
    posts = (
        select(func.count()).select_from(Post).where(Post.author_id == target.id).scalar_subquery()
    )
    viewer_follows = (
        select(Follow.id)
        .where(Follow.follower_id == viewer.id, Follow.followee_id == target.id)
        .exists()
    )
    follower_count, following_count, post_count, is_following = (
        await session.execute(select(followers, following, posts, viewer_follows))
    ).one()
    rating_average, rating_count, completed_trade_count = (
        await reputation.reputation_of(session, [target.id])
    )[target.id]
    return schemas.UserProfile(
        id=target.id,
        display_name=target.display_name,
        avatar_url=schemas.avatar_url_for(target, viewer.id, storage),
        bio=target.bio,
        follower_count=follower_count,
        following_count=following_count,
        post_count=post_count,
        is_following=bool(is_following) and target.id != viewer.id,
        is_me=target.id == viewer.id,
        is_blocked=False,  # trust_safety module
        rating_average=rating_average,
        rating_count=rating_count,
        completed_trade_count=completed_trade_count,
        created_at=target.created_at,
    )


async def list_public_collections(
    session: AsyncSession, target: User, viewer: User, storage: Storage
) -> list[collection_schemas.Collection]:
    """Only public collections, also for yourself: this is what others see."""
    rows = (
        await session.scalars(
            select(Collection)
            .where(
                Collection.user_id == target.id,
                Collection.visibility == CollectionVisibility.public,
            )
            .order_by(Collection.created_at.desc(), Collection.id.desc())
        )
    ).all()
    return await collection_svc.collections_out(session, rows, viewer, storage)


# ---- follows ----


async def follow(session: AsyncSession, viewer: User, target: User) -> Notification | None:
    """Idempotent. Returns the new-follower notification the first time only."""
    if target.id == viewer.id:
        raise invalid("You can't follow yourself", {"userId": "self"})
    created = await session.scalar(
        pg_insert(Follow)
        .values(follower_id=viewer.id, followee_id=target.id)
        .on_conflict_do_nothing(index_elements=["follower_id", "followee_id"])
        .returning(Follow.id)
    )
    if created is None:
        return None
    return await notifications.notify(
        session,
        target.id,
        viewer.id,
        NotificationType.new_follower,
        link=f"hoardr://users/{viewer.id}",
    )


async def unfollow(session: AsyncSession, viewer: User, target: User) -> None:
    await session.execute(
        delete(Follow).where(Follow.follower_id == viewer.id, Follow.followee_id == target.id)
    )
    await notifications.withdraw(
        session,
        Notification.type == NotificationType.new_follower,
        Notification.actor_id == viewer.id,
        Notification.user_id == target.id,
    )


# ---- user lists ----


async def _entries(
    session: AsyncSession, users: Sequence[User], viewer: User, storage: Storage
) -> list[schemas.UserListEntry]:
    followed: set[uuid.UUID] = set()
    if users:
        followed = set(
            await session.scalars(
                select(Follow.followee_id).where(
                    Follow.follower_id == viewer.id,
                    Follow.followee_id.in_([u.id for u in users]),
                )
            )
        )
    return [
        schemas.UserListEntry(
            id=u.id,
            display_name=u.display_name,
            avatar_url=schemas.avatar_url_for(u, viewer.id, storage),
            is_following=u.id in followed,
        )
        for u in users
    ]


async def _follow_page(
    session: AsyncSession,
    target: User,
    viewer: User,
    storage: Storage,
    params: PageParams,
    *,
    followers: bool,
) -> schemas.UserListPage:
    # followers: rows where target is followed, listing the follower; following: the reverse.
    own = Follow.followee_id if followers else Follow.follower_id
    stmt = apply_keyset(
        select(Follow).where(own == target.id), params, Follow.created_at, Follow.id
    )
    follows, cursor = split_page((await session.scalars(stmt)).all(), params)
    ids = [f.follower_id if followers else f.followee_id for f in follows]
    users_by_id = {u.id: u for u in await session.scalars(select(User).where(User.id.in_(ids)))}
    entries = await _entries(session, [users_by_id[i] for i in ids], viewer, storage)
    return schemas.UserListPage(data=entries, next_cursor=cursor)


async def list_followers(
    session: AsyncSession, target: User, viewer: User, storage: Storage, params: PageParams
) -> schemas.UserListPage:
    return await _follow_page(session, target, viewer, storage, params, followers=True)


async def list_following(
    session: AsyncSession, target: User, viewer: User, storage: Storage, params: PageParams
) -> schemas.UserListPage:
    return await _follow_page(session, target, viewer, storage, params, followers=False)


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_users(
    session: AsyncSession, viewer: User, storage: Storage, q: str, params: PageParams
) -> schemas.UserListPage:
    """Display name contains q (case-insensitive), excluding yourself, newest accounts first."""
    needle = q.strip()
    if not needle:
        raise invalid("q must not be blank", {"q": "blank"})
    stmt = apply_keyset(
        select(User).where(
            User.display_name.ilike(f"%{_like_escape(needle)}%", escape="\\"), User.id != viewer.id
        ),
        params,
        User.created_at,
        User.id,
    )
    users, cursor = split_page((await session.scalars(stmt)).all(), params)
    return schemas.UserListPage(
        data=await _entries(session, users, viewer, storage), next_cursor=cursor
    )


# ---- avatar ----
# Same flow as item photos: 1) pre-signed URL, 2) PUT the bytes, 3) set the key;
# moderation then runs in a worker. Others see the avatar only once approved.


async def create_avatar_ticket(
    user: User, storage: Storage
) -> collection_schemas.PhotoUploadTicket:
    key = f"avatars/{user.id}/{uuid.uuid4().hex}.jpg"
    url, expires_at = await storage.presign_put(key, "image/jpeg")
    return collection_schemas.PhotoUploadTicket(
        upload_url=url, photo_key=key, expires_at=expires_at
    )


async def set_avatar(
    session: AsyncSession, user: User, photo_key: str, storage: Storage
) -> tuple[bool, str | None]:
    """Returns (changed, replaced_key). Re-sending the current key is a no-op (retries)."""
    prefix = f"avatars/{user.id}/"
    name = photo_key.removeprefix(prefix)
    if not (photo_key.startswith(prefix) and name.endswith(".jpg") and "/" not in name):
        raise _nothing_uploaded()
    if photo_key == user.avatar_key:
        return False, None
    if not await storage.exists(photo_key):
        raise _nothing_uploaded()
    replaced = user.avatar_key
    user.avatar_key = photo_key
    user.avatar_moderation_status = ModerationStatus.pending
    await session.flush()
    return True, replaced


def _nothing_uploaded() -> AppError:
    return invalid("Nothing has been uploaded under this photoKey", {"photoKey": "invalid"})


async def remove_avatar(session: AsyncSession, user: User) -> str | None:
    replaced = user.avatar_key
    user.avatar_key = None
    user.avatar_moderation_status = None
    await session.flush()
    return replaced
