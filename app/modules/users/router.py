from fastapi import APIRouter

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.stubs import add_stubs
from app.modules.users.schemas import UpdateMeRequest, User

router = APIRouter(tags=["users"])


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


add_stubs(
    router,
    [
        ("POST", "/me/avatar/upload-url", "createAvatarUploadTicket"),
        ("PUT", "/me/avatar", "setAvatar"),
        ("DELETE", "/me/avatar", "removeAvatar"),
        ("GET", "/users", "searchUsers"),
        ("GET", "/users/{userId}", "getUserProfile"),
        ("GET", "/users/{userId}/collections", "listUserCollections"),
        ("PUT", "/users/{userId}/follow", "followUser"),
        ("DELETE", "/users/{userId}/follow", "unfollowUser"),
        ("GET", "/users/{userId}/followers", "listFollowers"),
        ("GET", "/users/{userId}/following", "listFollowing"),
    ],
)
