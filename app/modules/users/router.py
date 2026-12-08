from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.pagination import PageParams, page_params
from app.core.schemas import DataList
from app.modules.collection.schemas import (
    Collection,
    PhotoUploadTicket,
    PhotoUploadTicketRequest,
)
from app.modules.users import schemas
from app.modules.users import service as svc
from app.modules.users.schemas import UpdateMeRequest, User
from app.workers.dispatch import delete_objects_later, moderate_avatar_later, push_later

router = APIRouter(tags=["users"])

Page = Annotated[PageParams, Depends(page_params)]


@router.get("/me", operation_id="getMe", response_model=User)
async def get_me(user: CurrentUser, storage: StorageDep) -> User:
    return User.build(user, storage)


@router.patch("/me", operation_id="updateMe", response_model=User)
async def update_me(
    body: UpdateMeRequest, user: CurrentUser, session: DbSession, storage: StorageDep
) -> User:
    if "display_name" in body.model_fields_set and body.display_name is not None:
        user.display_name = body.display_name
    if "bio" in body.model_fields_set:
        user.bio = (body.bio or "").strip() or None
    await session.commit()
    return User.build(user, storage)


# ---- avatar ----


@router.post(
    "/me/avatar/upload-url",
    operation_id="createAvatarUploadTicket",
    status_code=status.HTTP_201_CREATED,
    response_model=PhotoUploadTicket,
)
async def create_avatar_upload_ticket(
    body: PhotoUploadTicketRequest, user: CurrentUser, storage: StorageDep
) -> PhotoUploadTicket:
    return await svc.create_avatar_ticket(user, storage)


@router.put("/me/avatar", operation_id="setAvatar", response_model=User)
async def set_avatar(
    body: schemas.SetAvatarRequest, user: CurrentUser, session: DbSession, storage: StorageDep
) -> User:
    changed, replaced = await svc.set_avatar(session, user, body.photo_key, storage)
    await session.commit()
    if changed:
        moderate_avatar_later(user.id, body.photo_key)
        if replaced:
            delete_objects_later([replaced])
    return User.build(user, storage)


@router.delete("/me/avatar", operation_id="removeAvatar", response_model=User)
async def remove_avatar(user: CurrentUser, session: DbSession, storage: StorageDep) -> User:
    replaced = await svc.remove_avatar(session, user)
    await session.commit()
    if replaced:
        delete_objects_later([replaced])
    return User.build(user, storage)


# ---- other users ----


@router.get("/users", operation_id="searchUsers", response_model=schemas.UserListPage)
async def search_users(
    q: Annotated[str, Query(min_length=1)],
    params: Page,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.UserListPage:
    return await svc.search_users(session, user, storage, q, params)


@router.get("/users/{userId}", operation_id="getUserProfile", response_model=schemas.UserProfile)
async def get_user_profile(
    userId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.UserProfile:
    target = await svc.get_user(session, userId, user)
    return await svc.profile_out(session, target, user, storage)


@router.get(
    "/users/{userId}/collections",
    operation_id="listUserCollections",
    response_model=DataList[Collection],
)
async def list_user_collections(
    userId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> DataList[Collection]:
    target = await svc.get_user(session, userId, user)
    return DataList(data=await svc.list_public_collections(session, target, user, storage))


@router.put("/users/{userId}/follow", operation_id="followUser", response_model=schemas.UserProfile)
async def follow_user(
    userId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.UserProfile:
    target = await svc.get_user(session, userId, user)
    notification = await svc.follow(session, user, target)
    await session.commit()
    if notification:
        push_later(notification.id)
    return await svc.profile_out(session, target, user, storage)


@router.delete(
    "/users/{userId}/follow", operation_id="unfollowUser", response_model=schemas.UserProfile
)
async def unfollow_user(
    userId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.UserProfile:
    target = await svc.get_user(session, userId, user)
    await svc.unfollow(session, user, target)
    await session.commit()
    return await svc.profile_out(session, target, user, storage)


@router.get(
    "/users/{userId}/followers", operation_id="listFollowers", response_model=schemas.UserListPage
)
async def list_followers(
    userId: str, params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.UserListPage:
    target = await svc.get_user(session, userId, user)
    return await svc.list_followers(session, target, user, storage, params)


@router.get(
    "/users/{userId}/following", operation_id="listFollowing", response_model=schemas.UserListPage
)
async def list_following(
    userId: str, params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.UserListPage:
    target = await svc.get_user(session, userId, user)
    return await svc.list_following(session, target, user, storage, params)
