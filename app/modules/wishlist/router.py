"""Wants (Phase C). Wishlists are public."""

from fastapi import APIRouter, Response, status

from app.core.deps import CurrentUser, DbSession
from app.modules.users import service as users_svc
from app.modules.wishlist import schemas
from app.modules.wishlist import service as svc

router = APIRouter(tags=["wishlist"])


@router.get("/wishlist", operation_id="listWishlist", response_model=schemas.WishlistEntryList)
async def list_wishlist(user: CurrentUser, session: DbSession) -> schemas.WishlistEntryList:
    return schemas.WishlistEntryList(data=await svc.list_wishlist(session, user, user))


@router.post(
    "/wishlist",
    operation_id="createWishlistEntry",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.WishlistEntry,
    responses={
        200: {
            "model": schemas.WishlistEntry,
            "description": "Replay of an earlier create; returns the existing entry",
        }
    },
)
async def create_wishlist_entry(
    body: schemas.CreateWishlistEntryRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
) -> schemas.WishlistEntry:
    entry, created = await svc.create_entry(session, user, body)
    await session.commit()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return (await svc.entries_out(session, [entry], user))[0]


@router.patch(
    "/wishlist/{entryId}", operation_id="updateWishlistEntry", response_model=schemas.WishlistEntry
)
async def update_wishlist_entry(
    entryId: str, body: schemas.UpdateWishlistEntryRequest, user: CurrentUser, session: DbSession
) -> schemas.WishlistEntry:
    entry = await svc.owned_entry(session, entryId, user)
    await svc.update_entry(session, user, entry, body)
    await session.commit()
    return (await svc.entries_out(session, [entry], user))[0]


@router.delete(
    "/wishlist/{entryId}",
    operation_id="deleteWishlistEntry",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_wishlist_entry(entryId: str, user: CurrentUser, session: DbSession) -> None:
    entry = await svc.owned_entry(session, entryId, user)
    await svc.delete_entry(session, entry)
    await session.commit()


@router.get(
    "/users/{userId}/wishlist",
    operation_id="listUserWishlist",
    response_model=schemas.WishlistEntryList,
)
async def list_user_wishlist(
    userId: str, user: CurrentUser, session: DbSession
) -> schemas.WishlistEntryList:
    target = await users_svc.get_user(session, userId, user)
    return schemas.WishlistEntryList(data=await svc.list_wishlist(session, target, user))
