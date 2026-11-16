from typing import Any

from fastapi import APIRouter, Response, status

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.schemas import DataList
from app.modules.collection import schemas
from app.modules.collection import service as svc
from app.workers.dispatch import delete_objects_later, moderate_photo_later

router = APIRouter(tags=["collection"])


def _replay_response(model: type[Any], what: str) -> dict[int | str, dict[str, Any]]:
    return {
        200: {
            "model": model,
            "description": (
                f"Replay of an earlier create with the same id; returns the existing {what}"
            ),
        }
    }


def _created(response: Response, created: bool) -> None:
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK


# ---- collections ----


@router.get(
    "/collections", operation_id="listMyCollections", response_model=DataList[schemas.Collection]
)
async def list_my_collections(
    user: CurrentUser, session: DbSession, storage: StorageDep
) -> DataList[schemas.Collection]:
    collections = await svc.list_my_collections(session, user)
    return DataList(data=await svc.collections_out(session, collections, user, storage))


@router.post(
    "/collections",
    operation_id="createCollection",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Collection,
    responses=_replay_response(schemas.Collection, "collection"),
)
async def create_collection(
    body: schemas.CreateCollectionRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Collection:
    collection, created = await svc.create_collection(session, user, body)
    await session.commit()
    _created(response, created)
    return await svc.collection_out(session, collection, user, storage)


@router.get(
    "/collections/{collectionId}", operation_id="getCollection", response_model=schemas.Collection
)
async def get_collection(
    collectionId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.Collection:
    collection = await svc.visible_collection(session, collectionId, user)
    return await svc.collection_out(session, collection, user, storage)


@router.patch(
    "/collections/{collectionId}",
    operation_id="updateCollection",
    response_model=schemas.Collection,
)
async def update_collection(
    collectionId: str,
    body: schemas.UpdateCollectionRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Collection:
    collection = await svc.owned_collection(session, collectionId, user)
    await svc.update_collection(session, collection, user, body)
    await session.commit()
    return await svc.collection_out(session, collection, user, storage)


@router.delete(
    "/collections/{collectionId}",
    operation_id="deleteCollection",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_collection(collectionId: str, user: CurrentUser, session: DbSession) -> None:
    collection = await svc.owned_collection(session, collectionId, user)
    keys = await svc.delete_collection(session, collection)
    await session.commit()
    delete_objects_later(keys)


@router.get(
    "/collections/{collectionId}/stats",
    operation_id="getCollectionStats",
    response_model=schemas.CollectionStats,
)
async def get_collection_stats(
    collectionId: str, user: CurrentUser, session: DbSession
) -> schemas.CollectionStats:
    collection = await svc.visible_collection(session, collectionId, user)
    return await svc.collection_stats(session, collection)


# ---- tag categories & values ----


@router.get(
    "/collections/{collectionId}/tag-categories",
    operation_id="listTagCategories",
    response_model=DataList[schemas.TagCategory],
)
async def list_tag_categories(
    collectionId: str, user: CurrentUser, session: DbSession
) -> DataList[schemas.TagCategory]:
    collection = await svc.visible_collection(session, collectionId, user)
    categories = await svc.list_categories(session, collection)
    return DataList(data=[svc.category_out(c) for c in categories])


@router.post(
    "/collections/{collectionId}/tag-categories",
    operation_id="createTagCategory",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.TagCategory,
    responses=_replay_response(schemas.TagCategory, "category"),
)
async def create_tag_category(
    collectionId: str,
    body: schemas.CreateTagCategoryRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
) -> schemas.TagCategory:
    collection = await svc.owned_collection(session, collectionId, user)
    category, created = await svc.create_category(session, collection, body)
    await session.commit()
    _created(response, created)
    return svc.category_out(category)


@router.patch(
    "/tag-categories/{categoryId}",
    operation_id="renameTagCategory",
    response_model=schemas.TagCategory,
)
async def rename_tag_category(
    categoryId: str, body: schemas.TagCategoryNameRequest, user: CurrentUser, session: DbSession
) -> schemas.TagCategory:
    category = await svc.owned_category(session, categoryId, user)
    await svc.rename_category(session, category, body.name)
    await session.commit()
    return svc.category_out(category)


@router.delete(
    "/tag-categories/{categoryId}",
    operation_id="deleteTagCategory",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_tag_category(categoryId: str, user: CurrentUser, session: DbSession) -> None:
    category = await svc.owned_category(session, categoryId, user)
    await session.delete(category)  # values and item tags cascade
    await session.commit()


@router.post(
    "/tag-categories/{categoryId}/values",
    operation_id="createTagValue",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.TagValue,
    responses=_replay_response(schemas.TagValue, "value"),
)
async def create_tag_value(
    categoryId: str,
    body: schemas.CreateTagValueRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
) -> schemas.TagValue:
    category = await svc.owned_category(session, categoryId, user)
    value, created = await svc.create_value(session, category, body)
    await session.commit()
    _created(response, created)
    return schemas.TagValue.model_validate(value)


@router.put(
    "/tag-categories/{categoryId}/values/order",
    operation_id="reorderTagValues",
    response_model=schemas.TagCategory,
)
async def reorder_tag_values(
    categoryId: str, body: schemas.TagValueOrderRequest, user: CurrentUser, session: DbSession
) -> schemas.TagCategory:
    category = await svc.owned_category(session, categoryId, user)
    await svc.reorder_values(session, category, body.value_ids)
    await session.commit()
    return svc.category_out(category)


@router.patch(
    "/tag-categories/{categoryId}/values/{valueId}",
    operation_id="renameTagValue",
    response_model=schemas.TagValue,
)
async def rename_tag_value(
    categoryId: str,
    valueId: str,
    body: schemas.TagValueLabelRequest,
    user: CurrentUser,
    session: DbSession,
) -> schemas.TagValue:
    category = await svc.owned_category(session, categoryId, user)
    value = await svc.rename_value(session, category, valueId, body.label)
    await session.commit()
    return schemas.TagValue.model_validate(value)


@router.delete(
    "/tag-categories/{categoryId}/values/{valueId}",
    operation_id="deleteTagValue",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_tag_value(
    categoryId: str, valueId: str, user: CurrentUser, session: DbSession
) -> None:
    category = await svc.owned_category(session, categoryId, user)
    await svc.delete_value(session, category, valueId)
    await session.commit()


# ---- items ----


@router.get(
    "/collections/{collectionId}/items",
    operation_id="listItems",
    response_model=DataList[schemas.Item],
)
async def list_items(
    collectionId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> DataList[schemas.Item]:
    collection = await svc.visible_collection(session, collectionId, user)
    items = await svc.list_items(session, collection)
    return DataList(data=[svc.item_out(i, user, storage) for i in items])


@router.post(
    "/collections/{collectionId}/items",
    operation_id="createItem",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.Item,
    responses=_replay_response(schemas.Item, "item"),
)
async def create_item(
    collectionId: str,
    body: schemas.CreateItemRequest,
    response: Response,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Item:
    collection = await svc.owned_collection(session, collectionId, user)
    item, created = await svc.create_item(session, user, collection, body)
    await session.commit()
    _created(response, created)
    return svc.item_out(item, user, storage)


@router.get("/items/{itemId}", operation_id="getItem", response_model=schemas.Item)
async def get_item(
    itemId: str, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.Item:
    item = await svc.visible_item(session, itemId, user)
    return svc.item_out(item, user, storage)


@router.patch("/items/{itemId}", operation_id="updateItem", response_model=schemas.Item)
async def update_item(
    itemId: str,
    body: schemas.UpdateItemRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.Item:
    item = await svc.owned_item(session, itemId, user)
    await svc.update_item(session, user, item, body)
    await session.commit()
    return svc.item_out(item, user, storage)


@router.delete("/items/{itemId}", operation_id="deleteItem", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(itemId: str, user: CurrentUser, session: DbSession) -> None:
    item = await svc.owned_item(session, itemId, user)
    keys = await svc.delete_item(session, item)
    await session.commit()
    delete_objects_later(keys)


# ---- photos ----


@router.post(
    "/items/{itemId}/photos/upload-url",
    operation_id="createPhotoUploadTicket",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.PhotoUploadTicket,
)
async def create_photo_upload_ticket(
    itemId: str,
    body: schemas.PhotoUploadTicketRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.PhotoUploadTicket:
    item = await svc.owned_item(session, itemId, user)
    return await svc.create_upload_ticket(item, storage)


@router.post(
    "/items/{itemId}/photos",
    operation_id="attachPhoto",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.ItemPhoto,
)
async def attach_photo(
    itemId: str,
    body: schemas.AttachPhotoRequest,
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
) -> schemas.ItemPhoto:
    item = await svc.owned_item(session, itemId, user)
    photo = await svc.attach_photo(session, item, body.photo_key, storage)
    await session.commit()
    moderate_photo_later(photo.id)
    return schemas.ItemPhoto(
        id=photo.id, url=storage.public_url(photo.s3_key), moderation_status=photo.moderation_status
    )


@router.delete(
    "/items/{itemId}/photos/{photoId}",
    operation_id="deletePhoto",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_photo(itemId: str, photoId: str, user: CurrentUser, session: DbSession) -> None:
    item = await svc.owned_item(session, itemId, user)
    key = await svc.delete_photo(session, item, photoId)
    await session.commit()
    delete_objects_later([key])
