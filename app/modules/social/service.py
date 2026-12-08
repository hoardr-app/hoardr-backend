"""Posts, reactions, comments and the feed.

Visibility: every signed-in user can read every post (the "everyone" feed is public
within the app). A post's photo is shown to others only once approved. The linked item
is shown as it is *now*, and only while its collection is public. Writes are
author-only (comments may also be deleted by the post's author).
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import invalid, not_found, path_id
from app.core.idempotency import find_replay
from app.core.pagination import PageParams, apply_keyset, split_page
from app.core.storage import Storage
from app.modules.collection import schemas as collection_schemas
from app.modules.collection.models import Collection, CollectionVisibility, Item, ItemPhoto
from app.modules.notifications import service as notifications
from app.modules.notifications.models import Notification, NotificationType
from app.modules.social import schemas
from app.modules.social.models import Comment, Post, PostReaction, ReactionType
from app.modules.users import schemas as user_schemas
from app.modules.users.models import Follow, ModerationStatus, User

# ---- loading ----


async def get_post(session: AsyncSession, raw_id: str) -> Post:
    post = await session.get(Post, path_id(raw_id, "Post"))
    if post is None:
        raise not_found("Post")
    return post


# ---- serialization ----


def _counts(rows: Sequence[tuple[ReactionType, int]]) -> schemas.ReactionCounts:
    return schemas.ReactionCounts(**{t.value: n for t, n in rows})


async def posts_out(
    session: AsyncSession, posts: Sequence[Post], viewer: User, storage: Storage
) -> list[schemas.Post]:
    if not posts:
        return []
    ids = [p.id for p in posts]
    authors = {
        u.id: u
        for u in await session.scalars(
            select(User).where(User.id.in_({p.author_id for p in posts}))
        )
    }
    reaction_rows: dict[uuid.UUID, list[tuple[ReactionType, int]]] = defaultdict(list)
    for post_id, rtype, n in await session.execute(
        select(PostReaction.post_id, PostReaction.type, func.count())
        .where(PostReaction.post_id.in_(ids))
        .group_by(PostReaction.post_id, PostReaction.type)
    ):
        reaction_rows[post_id].append((rtype, n))
    mine = dict(
        (
            await session.execute(
                select(PostReaction.post_id, PostReaction.type).where(
                    PostReaction.post_id.in_(ids), PostReaction.user_id == viewer.id
                )
            )
        ).all()
    )
    comment_counts = dict(
        (
            await session.execute(
                select(Comment.post_id, func.count())
                .where(Comment.post_id.in_(ids))
                .group_by(Comment.post_id)
            )
        ).all()
    )
    linked = await _linked_items(session, [p.item_id for p in posts if p.item_id], storage)

    out = []
    for p in posts:
        show_photo = p.photo_key is not None and (
            p.author_id == viewer.id or p.photo_moderation_status == ModerationStatus.approved
        )
        author = authors[p.author_id]
        out.append(
            schemas.Post(
                id=p.id,
                author=user_schemas.UserSummary(
                    id=author.id,
                    display_name=author.display_name,
                    avatar_url=user_schemas.avatar_url_for(author, viewer.id, storage),
                ),
                text=p.text,
                photo=schemas.PostPhoto(
                    url=storage.public_url(p.photo_key),
                    moderation_status=p.photo_moderation_status or ModerationStatus.pending,
                )
                if show_photo and p.photo_key
                else None,
                item=linked.get(p.item_id) if p.item_id else None,
                reaction_counts=_counts(reaction_rows.get(p.id, [])),
                my_reaction=mine.get(p.id),
                comment_count=comment_counts.get(p.id, 0),
                created_at=p.created_at,
            )
        )
    return out


async def _linked_items(
    session: AsyncSession, item_ids: list[uuid.UUID], storage: Storage
) -> dict[uuid.UUID, schemas.LinkedItem]:
    if not item_ids:
        return {}
    rows = await session.execute(
        select(Item)
        .join(Collection, Collection.id == Item.collection_id)
        .where(Item.id.in_(item_ids), Collection.visibility == CollectionVisibility.public)
    )
    items = rows.scalars().all()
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
    return {
        i.id: schemas.LinkedItem(
            id=i.id,
            collection_id=i.collection_id,
            title=i.title,
            condition_grade=i.condition_grade,
            photo_url=storage.public_url(covers[i.id]) if i.id in covers else None,
        )
        for i in items
    }


async def _post_page(
    session: AsyncSession,
    stmt_where: list[ColumnElement[bool]],
    viewer: User,
    storage: Storage,
    params: PageParams,
) -> schemas.PostPage:
    stmt = apply_keyset(select(Post).where(*stmt_where), params, Post.created_at, Post.id)
    posts, cursor = split_page((await session.scalars(stmt)).all(), params)
    return schemas.PostPage(
        data=await posts_out(session, posts, viewer, storage), next_cursor=cursor
    )


# ---- feed ----


async def feed(
    session: AsyncSession, viewer: User, storage: Storage, scope: str, params: PageParams
) -> schemas.PostPage:
    where = []
    if scope == "following":
        followed = select(Follow.followee_id).where(Follow.follower_id == viewer.id)
        where.append(or_(Post.author_id.in_(followed), Post.author_id == viewer.id))
    return await _post_page(session, where, viewer, storage, params)


async def list_user_posts(
    session: AsyncSession, target: User, viewer: User, storage: Storage, params: PageParams
) -> schemas.PostPage:
    return await _post_page(session, [Post.author_id == target.id], viewer, storage, params)


# ---- posts ----


async def create_photo_ticket(user: User, storage: Storage) -> collection_schemas.PhotoUploadTicket:
    key = f"posts/{user.id}/{uuid.uuid4().hex}.jpg"
    url, expires_at = await storage.presign_put(key, "image/jpeg")
    return collection_schemas.PhotoUploadTicket(
        upload_url=url, photo_key=key, expires_at=expires_at
    )


async def _check_photo_key(session: AsyncSession, user: User, key: str, storage: Storage) -> None:
    prefix = f"posts/{user.id}/"
    name = key.removeprefix(prefix)
    ok = key.startswith(prefix) and name.endswith(".jpg") and "/" not in name
    if ok:
        used = (await session.execute(select(Post.id).where(Post.photo_key == key))).first()
        ok = used is None and await storage.exists(key)
    if not ok:
        raise invalid("Nothing has been uploaded under this photoKey", {"photoKey": "invalid"})


async def _check_item(session: AsyncSession, user: User, raw_id: str) -> uuid.UUID:
    problem = invalid(
        "itemId must be one of your items in a public collection", {"itemId": "invalid"}
    )
    try:
        item_id = uuid.UUID(raw_id)
    except ValueError:
        raise problem from None
    found = (
        await session.execute(
            select(Item.id)
            .join(Collection, Collection.id == Item.collection_id)
            .where(
                Item.id == item_id,
                Collection.user_id == user.id,
                Collection.visibility == CollectionVisibility.public,
            )
        )
    ).first()
    if found is None:
        raise problem
    return item_id


async def create_post(
    session: AsyncSession, user: User, body: schemas.CreatePostRequest, storage: Storage
) -> tuple[Post, bool]:
    replay = await find_replay(session, Post, body.id, lambda p: p.author_id == user.id)
    if replay:
        return replay, False
    if not body.text and not body.photo_key:
        raise invalid("A post needs text or a photo", {"text": "required"})
    if body.photo_key:
        await _check_photo_key(session, user, body.photo_key, storage)
    item_id = await _check_item(session, user, body.item_id) if body.item_id else None
    post = Post(
        author_id=user.id,
        text=body.text,
        photo_key=body.photo_key,
        photo_moderation_status=ModerationStatus.pending if body.photo_key else None,
        item_id=item_id,
    )
    if body.id:
        post.id = body.id
    session.add(post)
    await session.flush()
    return post, True


async def delete_post(session: AsyncSession, post: Post, user: User) -> str | None:
    if post.author_id != user.id:
        raise not_found("Post")
    key = post.photo_key
    await session.delete(post)  # comments and reactions cascade in the database
    await session.flush()
    return key


# ---- reactions ----


async def _reactions_out(session: AsyncSession, post: Post, viewer: User) -> schemas.PostReactions:
    rows = (
        await session.execute(
            select(PostReaction.type, func.count())
            .where(PostReaction.post_id == post.id)
            .group_by(PostReaction.type)
        )
    ).all()
    mine = await session.scalar(
        select(PostReaction.type).where(
            PostReaction.post_id == post.id, PostReaction.user_id == viewer.id
        )
    )
    return schemas.PostReactions(reaction_counts=_counts(rows), my_reaction=mine)


async def set_reaction(
    session: AsyncSession, post: Post, viewer: User, rtype: ReactionType
) -> tuple[schemas.PostReactions, Notification | None]:
    """Replaces any earlier reaction. The author is notified once per reactor: changing
    your reaction updates that notification instead of sending another."""
    had = await session.scalar(
        select(PostReaction.user_id).where(
            PostReaction.post_id == post.id, PostReaction.user_id == viewer.id
        )
    )
    stmt = pg_insert(PostReaction).values(post_id=post.id, user_id=viewer.id, type=rtype)
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["post_id", "user_id"], set_={"type": rtype})
    )
    notification = None
    if had:
        await session.execute(
            update(Notification).where(*_reaction_notification(post, viewer)).values(reaction=rtype)
        )
    else:
        notification = await notifications.notify(
            session,
            post.author_id,
            viewer.id,
            NotificationType.post_reaction,
            post_id=post.id,
            reaction=rtype,
            preview=notifications.excerpt(post.text) if post.text else None,
            link=f"hoardr://posts/{post.id}",
        )
    return await _reactions_out(session, post, viewer), notification


def _reaction_notification(post: Post, viewer: User) -> list[ColumnElement[bool]]:
    return [
        Notification.type == NotificationType.post_reaction,
        Notification.post_id == post.id,
        Notification.actor_id == viewer.id,
    ]


async def remove_reaction(session: AsyncSession, post: Post, viewer: User) -> schemas.PostReactions:
    await session.execute(
        delete(PostReaction).where(
            PostReaction.post_id == post.id, PostReaction.user_id == viewer.id
        )
    )
    await notifications.withdraw(session, *_reaction_notification(post, viewer))
    return await _reactions_out(session, post, viewer)


# ---- comments ----


async def _comments_out(
    session: AsyncSession, comments: Sequence[Comment], viewer: User, storage: Storage
) -> list[schemas.Comment]:
    authors = {
        u.id: u
        for u in await session.scalars(
            select(User).where(User.id.in_({c.author_id for c in comments}))
        )
    }
    return [
        schemas.Comment(
            id=c.id,
            post_id=c.post_id,
            author=user_schemas.UserSummary(
                id=c.author_id,
                display_name=authors[c.author_id].display_name,
                avatar_url=user_schemas.avatar_url_for(authors[c.author_id], viewer.id, storage),
            ),
            text=c.text,
            created_at=c.created_at,
        )
        for c in comments
    ]


async def list_comments(
    session: AsyncSession, post: Post, viewer: User, storage: Storage, params: PageParams
) -> schemas.CommentPage:
    stmt = apply_keyset(
        select(Comment).where(Comment.post_id == post.id),
        params,
        Comment.created_at,
        Comment.id,
        oldest_first=True,
    )
    comments, cursor = split_page((await session.scalars(stmt)).all(), params)
    return schemas.CommentPage(
        data=await _comments_out(session, comments, viewer, storage), next_cursor=cursor
    )


async def create_comment(
    session: AsyncSession,
    post: Post,
    viewer: User,
    body: schemas.CreateCommentRequest,
    storage: Storage,
) -> tuple[schemas.Comment, bool, Notification | None]:
    replay = await find_replay(session, Comment, body.id, lambda c: c.author_id == viewer.id)
    if replay:
        return (await _comments_out(session, [replay], viewer, storage))[0], False, None
    comment = Comment(post_id=post.id, author_id=viewer.id, text=body.text)
    if body.id:
        comment.id = body.id
    session.add(comment)
    await session.flush()
    notification = await notifications.notify(
        session,
        post.author_id,
        viewer.id,
        NotificationType.post_comment,
        post_id=post.id,
        comment_id=comment.id,
        preview=notifications.excerpt(body.text),
        link=f"hoardr://posts/{post.id}",
    )
    return (await _comments_out(session, [comment], viewer, storage))[0], True, notification


async def delete_comment(session: AsyncSession, raw_id: str, viewer: User) -> None:
    comment = await session.get(Comment, path_id(raw_id, "Comment"))
    if comment is None:
        raise not_found("Comment")
    post = await session.get(Post, comment.post_id)
    if viewer.id not in (comment.author_id, post.author_id if post else None):
        raise not_found("Comment")
    await session.delete(comment)
    await session.flush()
