"""Posts, comments, reactions and the feed (Phase B)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.pagination import PageParams, page_params
from app.modules.collection.schemas import PhotoUploadTicket, PhotoUploadTicketRequest
from app.modules.social import schemas
from app.modules.social import service as svc
from app.modules.users import service as users_svc
from app.workers.dispatch import delete_objects_later, moderate_post_photo_later, push_later

router = APIRouter(tags=["social"])

Page = Annotated[PageParams, Depends(page_params)]


def _created(response: Response, created: bool) -> None:
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK


@router.get("/feed", operation_id="getFeed", response_model=schemas.PostPage)
async def get_feed(
    params: Page,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
    scope: Annotated[Literal["following", "everyone"], Query()] = "following",
) -> schemas.PostPage:
    return await svc.feed(session, user, storage, scope, params)


@router.get("/users/{userId}/posts", operation_id="listUserPosts", response_model=schemas.PostPage)
async def list_user_posts(
    userId: str, params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.PostPage:
    target = await users_svc.get_user(session, userId, user)
    return await svc.list_user_posts(session, target, user, storage, params)


@router.post(
    "/posts/photos/upload-url",
    operation_id="createPostPhotoUploadTicket",
    status_code=status.HTTP_201_CREATED,
    response_model=PhotoUploadTicket,
)
async def create_post_photo_upload_ticket(
    body: PhotoUploadTicketRequest, user: CurrentUser, storage: StorageDep
) -> PhotoUploadTicket:
    return await svc.create_photo_ticket(user, storage)


@router.post(
    "/posts",
    operation_id="createPost",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Post,
    responses={
        200: {
            "model": schemas.Post,
            "description": "Replay of an earlier create; returns the existing post",
        }
    },
)
async def create_post(
    body: schemas.CreatePostRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Post:
    post, created = await svc.create_post(session, user, body, storage)
    await session.commit()
    if created and post.photo_key:
        moderate_post_photo_later(post.id)
    _created(response, created)
    return (await svc.posts_out(session, [post], user, storage))[0]


@router.get("/posts/{postId}", operation_id="getPost", response_model=schemas.Post)
async def get_post(
    postId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.Post:
    post = await svc.get_post(session, postId)
    return (await svc.posts_out(session, [post], user, storage))[0]


@router.delete("/posts/{postId}", operation_id="deletePost", status_code=status.HTTP_204_NO_CONTENT)
async def delete_post(postId: str, user: CurrentUser, session: DbSession) -> None:
    post = await svc.get_post(session, postId)
    key = await svc.delete_post(session, post, user)
    await session.commit()
    if key:
        delete_objects_later([key])


@router.put(
    "/posts/{postId}/reaction", operation_id="setReaction", response_model=schemas.PostReactions
)
async def set_reaction(
    postId: str, body: schemas.SetReactionRequest, user: CurrentUser, session: DbSession
) -> schemas.PostReactions:
    post = await svc.get_post(session, postId)
    out, notification = await svc.set_reaction(session, post, user, body.type)
    await session.commit()
    if notification:
        push_later(notification.id)
    return out


@router.delete(
    "/posts/{postId}/reaction", operation_id="removeReaction", response_model=schemas.PostReactions
)
async def remove_reaction(
    postId: str, user: CurrentUser, session: DbSession
) -> schemas.PostReactions:
    post = await svc.get_post(session, postId)
    out = await svc.remove_reaction(session, post, user)
    await session.commit()
    return out


@router.get(
    "/posts/{postId}/comments", operation_id="listComments", response_model=schemas.CommentPage
)
async def list_comments(
    postId: str, params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.CommentPage:
    post = await svc.get_post(session, postId)
    return await svc.list_comments(session, post, user, storage, params)


@router.post(
    "/posts/{postId}/comments",
    operation_id="createComment",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Comment,
    responses={
        200: {
            "model": schemas.Comment,
            "description": "Replay of an earlier create; returns the existing comment",
        }
    },
)
async def create_comment(
    postId: str,
    body: schemas.CreateCommentRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Comment:
    post = await svc.get_post(session, postId)
    comment, created, notification = await svc.create_comment(session, post, user, body, storage)
    await session.commit()
    if notification:
        push_later(notification.id)
    _created(response, created)
    return comment


@router.delete(
    "/comments/{commentId}", operation_id="deleteComment", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_comment(commentId: str, user: CurrentUser, session: DbSession) -> None:
    await svc.delete_comment(session, commentId, user)
    await session.commit()
