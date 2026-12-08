"""Collections, tags, items and item photos.

Access rules (ARCHITECTURE.md §10, IDOR): reads are allowed on your own resources
and on other users' *public* collections; writes are owner-only. Anything you
can't see is a 404, never a 403, so ids can't be probed.
"""

import uuid
from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.errors import conflict, invalid, item_in_trade, not_found, path_id
from app.core.idempotency import find_replay
from app.core.schemas import ApiModel
from app.core.storage import Storage
from app.modules.catalog.models import CatalogItem
from app.modules.collection import schemas
from app.modules.collection.models import (
    Collection,
    CollectionItemKind,
    CollectionVisibility,
    Item,
    ItemPhoto,
    ItemTag,
    TagCategory,
    TagValue,
)
from app.modules.users.models import ModerationStatus, User

# ---- shared helpers ----


async def approved_cover_keys(
    session: AsyncSession, item_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """Each item's first approved photo (what trade snapshots and lists show)."""
    if not item_ids:
        return {}
    rows = await session.execute(
        select(ItemPhoto.item_id, ItemPhoto.s3_key)
        .where(
            ItemPhoto.item_id.in_(item_ids),
            ItemPhoto.moderation_status == ModerationStatus.approved,
        )
        .order_by(ItemPhoto.item_id, ItemPhoto.created_at, ItemPhoto.id)
        .ext(distinct_on(ItemPhoto.item_id))
    )
    return {item_id: key for item_id, key in rows}


def _reject_nulls(body: ApiModel, fields: Sequence[str]) -> None:
    """Partial updates use None for "absent"; an explicit null on a non-nullable field is a 400."""
    bad = {
        f: "must not be null"
        for f in fields
        if f in body.model_fields_set and getattr(body, f) is None
    }
    if bad:
        raise invalid("Request is invalid", bad)


async def _name_taken(
    session: AsyncSession,
    column: InstrumentedAttribute[str],
    scope: ColumnElement[bool],
    name: str,
    except_id: uuid.UUID | None = None,
) -> bool:
    model = column.class_
    stmt = select(model.id).where(scope, func.lower(column) == name.lower())
    if except_id is not None:
        stmt = stmt.where(model.id != except_id)
    return (await session.execute(stmt.limit(1))).first() is not None


def _money(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


# ---- loading with access checks ----


def _can_see(collection: Collection, viewer: User) -> bool:
    return collection.user_id == viewer.id or collection.visibility == CollectionVisibility.public


async def visible_collection(session: AsyncSession, raw_id: str, viewer: User) -> Collection:
    collection = await session.get(Collection, path_id(raw_id, "Collection"))
    if collection is None or not _can_see(collection, viewer):
        raise not_found("Collection")
    return collection


async def owned_collection(session: AsyncSession, raw_id: str, user: User) -> Collection:
    collection = await session.get(Collection, path_id(raw_id, "Collection"))
    if collection is None or collection.user_id != user.id:
        raise not_found("Collection")
    return collection


async def visible_item(session: AsyncSession, raw_id: str, viewer: User) -> Item:
    item = await session.get(Item, path_id(raw_id, "Item"))
    if item is None or not _can_see(item.collection, viewer):
        raise not_found("Item")
    return item


async def owned_item(session: AsyncSession, raw_id: str, user: User) -> Item:
    item = await session.get(Item, path_id(raw_id, "Item"))
    if item is None or item.collection.user_id != user.id:
        raise not_found("Item")
    return item


async def owned_category(session: AsyncSession, raw_id: str, user: User) -> TagCategory:
    category = await session.get(TagCategory, path_id(raw_id, "Tag category"))
    if category is None or category.collection.user_id != user.id:
        raise not_found("Tag category")
    return category


# ---- serialization ----


async def collections_out(
    session: AsyncSession, collections: Sequence[Collection], viewer: User, storage: Storage
) -> list[schemas.Collection]:
    ids = [c.id for c in collections]
    if not ids:
        return []
    totals_stmt = (
        select(
            Item.collection_id,
            func.count(Item.id),
            func.coalesce(func.sum(Item.estimated_value), 0),
        )
        .where(Item.collection_id.in_(ids))
        .group_by(Item.collection_id)
    )
    totals = {cid: (count, total) for cid, count, total in await session.execute(totals_stmt)}
    # Cover: first photo of the most recently added item that has one. Other users
    # only ever see approved photos.
    covers_stmt = (
        select(Item.collection_id, ItemPhoto.s3_key)
        .join(ItemPhoto, ItemPhoto.item_id == Item.id)
        .join(Collection, Collection.id == Item.collection_id)
        .where(
            Item.collection_id.in_(ids),
            or_(
                Collection.user_id == viewer.id,
                ItemPhoto.moderation_status == ModerationStatus.approved,
            ),
        )
        .order_by(Item.collection_id, Item.created_at.desc(), Item.id.desc(), ItemPhoto.created_at)
        .ext(distinct_on(Item.collection_id))
    )
    covers = {cid: key for cid, key in await session.execute(covers_stmt)}
    out = []
    for c in collections:
        count, total = totals.get(c.id, (0, 0))
        cover = covers.get(c.id)
        out.append(
            schemas.Collection(
                id=c.id,
                user_id=c.user_id,
                name=c.name,
                visibility=c.visibility,
                is_tradeable=c.is_tradeable,
                item_kind=c.item_kind,
                item_count=count,
                total_estimated_value=float(total or 0),
                cover_photo_url=storage.public_url(cover) if cover else None,
                created_at=c.created_at,
            )
        )
    return out


async def collection_out(
    session: AsyncSession, collection: Collection, viewer: User, storage: Storage
) -> schemas.Collection:
    return (await collections_out(session, [collection], viewer, storage))[0]


def category_out(category: TagCategory) -> schemas.TagCategory:
    return schemas.TagCategory(
        id=category.id,
        collection_id=category.collection_id,
        name=category.name,
        values=[
            schemas.TagValue.model_validate(v)
            for v in sorted(category.values, key=lambda v: v.position)
        ],
    )


def item_out(item: Item, viewer: User, storage: Storage) -> schemas.Item:
    is_owner = item.collection.user_id == viewer.id
    return schemas.Item(
        id=item.id,
        collection_id=item.collection_id,
        catalog_item_id=item.catalog_item_id,
        title=item.title,
        notes=item.notes,
        condition_grade=item.condition_grade,
        estimated_value=None if item.estimated_value is None else float(item.estimated_value),
        is_open_to_trade=item.is_open_to_trade,
        # Trade details are the owner's business only.
        active_trade_id=item.active_trade_id if is_owner else None,
        tags=[schemas.ItemTag(category_id=t.category_id, value_id=t.value_id) for t in item.tags],
        photos=[
            schemas.ItemPhoto(
                id=p.id, url=storage.public_url(p.s3_key), moderation_status=p.moderation_status
            )
            for p in item.photos
            if is_owner or p.moderation_status == ModerationStatus.approved
        ],
        created_at=item.created_at,
    )


# ---- collections ----


async def list_my_collections(session: AsyncSession, user: User) -> Sequence[Collection]:
    stmt = (
        select(Collection)
        .where(Collection.user_id == user.id)
        .order_by(Collection.created_at.desc(), Collection.id.desc())
    )
    return (await session.execute(stmt)).scalars().all()


def _check_settings(visibility: CollectionVisibility, is_tradeable: bool) -> None:
    if visibility == CollectionVisibility.private and is_tradeable:
        raise invalid(
            "A private collection can't be open for trading — nobody else can see its items.",
            {"isTradeable": "private"},
        )


async def _check_collection_name(
    session: AsyncSession, user: User, name: str, except_id: uuid.UUID | None = None
) -> None:
    scope = Collection.user_id == user.id
    if await _name_taken(session, Collection.name, scope, name, except_id):
        raise conflict("collection_name_taken", f'You already have a collection called "{name}"')


async def create_collection(
    session: AsyncSession, user: User, body: schemas.CreateCollectionRequest
) -> tuple[Collection, bool]:
    """Returns (collection, created). created=False is a replay of an earlier create."""
    replay = await find_replay(session, Collection, body.id, lambda c: c.user_id == user.id)
    if replay is not None:
        return replay, False
    await _check_collection_name(session, user, body.name)
    visibility = body.visibility or CollectionVisibility.public
    # Omitted means tradeable, unless that's impossible (private).
    is_tradeable = (
        body.is_tradeable
        if body.is_tradeable is not None
        else visibility == CollectionVisibility.public
    )
    _check_settings(visibility, is_tradeable)
    collection = Collection(
        id=body.id or uuid.uuid4(),
        user_id=user.id,
        name=body.name,
        visibility=visibility,
        is_tradeable=is_tradeable,
        item_kind=body.item_kind or CollectionItemKind.physical,
    )
    session.add(collection)
    await session.flush()
    return collection, True


async def _has_locked_items(session: AsyncSession, collection_id: uuid.UUID) -> bool:
    stmt = select(Item.id).where(
        Item.collection_id == collection_id, Item.active_trade_id.is_not(None)
    )
    return (await session.execute(stmt.limit(1))).first() is not None


async def update_collection(
    session: AsyncSession, collection: Collection, user: User, body: schemas.UpdateCollectionRequest
) -> Collection:
    _reject_nulls(body, ["name", "visibility", "is_tradeable", "item_kind"])
    if body.name is not None:
        await _check_collection_name(session, user, body.name, except_id=collection.id)
    visibility = body.visibility or collection.visibility
    is_tradeable = collection.is_tradeable if body.is_tradeable is None else body.is_tradeable
    _check_settings(visibility, is_tradeable)
    hides_items = visibility == CollectionVisibility.private or not is_tradeable
    if hides_items and await _has_locked_items(session, collection.id):
        raise item_in_trade()

    if body.name is not None:
        collection.name = body.name
    collection.visibility = visibility
    collection.is_tradeable = is_tradeable
    if body.item_kind is not None:
        collection.item_kind = body.item_kind
    if not is_tradeable:
        # Nothing in an untradeable collection can stay on offer.
        await session.execute(
            update(Item).where(Item.collection_id == collection.id).values(is_open_to_trade=False)
        )
    await session.flush()
    return collection


async def _photo_keys(session: AsyncSession, where: ColumnElement[bool]) -> list[str]:
    stmt = select(ItemPhoto.s3_key).join(Item, Item.id == ItemPhoto.item_id).where(where)
    return list((await session.execute(stmt)).scalars())


async def delete_collection(session: AsyncSession, collection: Collection) -> list[str]:
    """Deletes the collection with every item, tag and photo in it (DB cascades).
    Returns the storage keys to delete once committed."""
    if await _has_locked_items(session, collection.id):
        raise item_in_trade()
    keys = await _photo_keys(session, Item.collection_id == collection.id)
    await session.execute(delete(Collection).where(Collection.id == collection.id))
    return keys


async def collection_stats(
    session: AsyncSession, collection: Collection
) -> schemas.CollectionStats:
    stmt = select(
        func.count(Item.id),
        func.coalesce(func.sum(Item.estimated_value), 0),
        func.count(Item.id).filter(Item.is_open_to_trade),
    ).where(Item.collection_id == collection.id)
    count, total, open_count = (await session.execute(stmt)).one()
    return schemas.CollectionStats(
        item_count=count,
        total_estimated_value=float(total or 0),
        open_to_trade_count=open_count,
        # Needs set data from the catalog layer (BrickLink/IGDB set completion).
        completion_percent=None,
    )


# ---- tag categories & values ----


async def list_categories(session: AsyncSession, collection: Collection) -> Sequence[TagCategory]:
    stmt = (
        select(TagCategory)
        .where(TagCategory.collection_id == collection.id)
        .order_by(TagCategory.created_at, TagCategory.id)
    )
    return (await session.execute(stmt)).scalars().all()


async def _check_category_name(
    session: AsyncSession, collection_id: uuid.UUID, name: str, except_id: uuid.UUID | None = None
) -> None:
    scope = TagCategory.collection_id == collection_id
    if await _name_taken(session, TagCategory.name, scope, name, except_id):
        raise conflict("name_taken", f'"{name}" already exists')


async def create_category(
    session: AsyncSession, collection: Collection, body: schemas.CreateTagCategoryRequest
) -> tuple[TagCategory, bool]:
    replay = await find_replay(
        session, TagCategory, body.id, lambda c: c.collection_id == collection.id
    )
    if replay is not None:
        return replay, False
    await _check_category_name(session, collection.id, body.name)
    category = TagCategory(
        id=body.id or uuid.uuid4(), collection_id=collection.id, name=body.name, values=[]
    )
    session.add(category)
    await session.flush()
    return category, True


async def rename_category(session: AsyncSession, category: TagCategory, name: str) -> TagCategory:
    await _check_category_name(session, category.collection_id, name, except_id=category.id)
    category.name = name
    await session.flush()
    return category


def _check_label(category: TagCategory, label: str, except_value: TagValue | None = None) -> None:
    if any(v.label.lower() == label.lower() for v in category.values if v is not except_value):
        raise conflict("name_taken", f'"{label}" already exists')


def _renumber(category: TagCategory) -> None:
    for position, value in enumerate(sorted(category.values, key=lambda v: v.position)):
        value.position = position


async def create_value(
    session: AsyncSession, category: TagCategory, body: schemas.CreateTagValueRequest
) -> tuple[TagValue, bool]:
    replay = await find_replay(session, TagValue, body.id, lambda v: v.category_id == category.id)
    if replay is not None:
        return replay, False
    _check_label(category, body.label)
    value = TagValue(id=body.id or uuid.uuid4(), label=body.label, position=len(category.values))
    category.values.append(value)
    await session.flush()
    return value, True


def _find_value(category: TagCategory, raw_id: str) -> TagValue:
    value_id = path_id(raw_id, "Tag value")
    value = next((v for v in category.values if v.id == value_id), None)
    if value is None:
        raise not_found("Tag value")
    return value


async def reorder_values(
    session: AsyncSession, category: TagCategory, value_ids: list[uuid.UUID]
) -> TagCategory:
    by_id = {v.id: v for v in category.values}
    if len(value_ids) != len(by_id) or set(value_ids) != set(by_id):
        raise invalid("valueIds must list every value of the category exactly once")
    for position, value_id in enumerate(value_ids):
        by_id[value_id].position = position
    await session.flush()
    return category


async def rename_value(
    session: AsyncSession, category: TagCategory, raw_value_id: str, label: str
) -> TagValue:
    value = _find_value(category, raw_value_id)
    _check_label(category, label, except_value=value)
    value.label = label
    await session.flush()
    return value


async def delete_value(session: AsyncSession, category: TagCategory, raw_value_id: str) -> None:
    """Deletes the value (item_tags cascade in the DB) and renumbers the rest."""
    value = _find_value(category, raw_value_id)
    category.values.remove(value)
    _renumber(category)
    await session.flush()


# ---- items ----


async def list_items(session: AsyncSession, collection: Collection) -> Sequence[Item]:
    stmt = (
        select(Item)
        .where(Item.collection_id == collection.id)
        .order_by(Item.created_at.desc(), Item.id.desc())
    )
    return (await session.execute(stmt)).scalars().all()


async def _check_tags(
    session: AsyncSession, collection_id: uuid.UUID, tags: list[schemas.ItemTag]
) -> None:
    """Tags must use categories of this collection, values of those categories, and at
    most one value per category."""
    stmt = select(TagCategory).where(TagCategory.collection_id == collection_id)
    categories = {c.id: c for c in (await session.execute(stmt)).scalars()}
    seen: set[uuid.UUID] = set()
    for tag in tags:
        category = categories.get(tag.category_id)
        if category is None:
            raise invalid("Unknown tag category for this collection", {"tags": "invalid"})
        if not any(v.id == tag.value_id for v in category.values):
            raise invalid(f'Unknown value for "{category.name}"', {"tags": "invalid"})
        if category.id in seen:
            raise invalid(f'Only one "{category.name}" per item', {"tags": "invalid"})
        seen.add(category.id)


async def _check_catalog_item(session: AsyncSession, catalog_item_id: uuid.UUID | None) -> None:
    if catalog_item_id is not None and await session.get(CatalogItem, catalog_item_id) is None:
        raise invalid("Unknown catalog item", {"catalogItemId": "unknown"})


def _set_tags(item: Item, desired: dict[uuid.UUID, uuid.UUID]) -> None:
    """Diffs in place: replacing rows wholesale would INSERT before DELETE and collide
    on the (item_id, category_id) primary key."""
    for tag in list(item.tags):
        if tag.category_id in desired:
            tag.value_id = desired.pop(tag.category_id)
        else:
            item.tags.remove(tag)
    item.tags.extend(ItemTag(category_id=c, value_id=v) for c, v in desired.items())


async def create_item(
    session: AsyncSession, user: User, collection: Collection, body: schemas.CreateItemRequest
) -> tuple[Item, bool]:
    replay = await find_replay(session, Item, body.id, lambda i: i.collection.user_id == user.id)
    if replay is not None:
        return replay, False
    errors = {}
    if body.condition_grade is None and collection.item_kind == CollectionItemKind.physical:
        errors["conditionGrade"] = "required for physical items"
    if body.is_open_to_trade and not collection.is_tradeable:
        errors["isOpenToTrade"] = "this collection is not open for trading"
    if errors:
        raise invalid("Item is invalid", errors)
    await _check_tags(session, collection.id, body.tags)
    await _check_catalog_item(session, body.catalog_item_id)

    item = Item(
        id=body.id or uuid.uuid4(),
        collection=collection,
        catalog_item_id=body.catalog_item_id,
        title=body.title,
        notes=body.notes,
        condition_grade=body.condition_grade,
        estimated_value=_money(body.estimated_value),
        is_open_to_trade=body.is_open_to_trade,
        tags=[ItemTag(category_id=t.category_id, value_id=t.value_id) for t in body.tags],
        photos=[],
    )
    session.add(item)
    await session.flush()
    # TODO(Phase C): notify users whose wants match a newly offerable item (match_found).
    return item, True


async def update_item(
    session: AsyncSession, user: User, item: Item, body: schemas.UpdateItemRequest
) -> Item:
    _reject_nulls(body, ["collection_id", "tags", "title", "is_open_to_trade"])
    fields = body.model_fields_set
    moves = body.collection_id is not None and body.collection_id != item.collection_id
    if item.active_trade_id is not None and (moves or body.is_open_to_trade is False):
        raise item_in_trade()

    target = item.collection
    if moves:
        assert body.collection_id is not None
        found = await session.get(Collection, body.collection_id)
        if found is None or found.user_id != user.id:
            raise invalid("Target collection not found", {"collectionId": "unknown"})
        target = found

    errors = {}
    physical = target.item_kind == CollectionItemKind.physical
    if "condition_grade" in fields:
        if body.condition_grade is None and physical:
            errors["conditionGrade"] = "required for physical items"
    elif physical and item.condition_grade is None:
        # Moving a condition-less (digital) item into a physical collection.
        errors["conditionGrade"] = "required for physical items"
    if body.is_open_to_trade and not target.is_tradeable:
        errors["isOpenToTrade"] = "this collection is not open for trading"
    if errors:
        raise invalid("Item is invalid", errors)
    if body.tags is not None:
        await _check_tags(session, target.id, body.tags)
    if "catalog_item_id" in fields:
        await _check_catalog_item(session, body.catalog_item_id)

    # Everything validated — now mutate.
    if moves:
        item.collection = target
        _set_tags(item, {})  # tag categories are per collection
    if body.tags is not None:
        _set_tags(item, {t.category_id: t.value_id for t in body.tags})
    if body.title is not None:
        item.title = body.title
    if "notes" in fields:
        item.notes = body.notes
    if "condition_grade" in fields:
        item.condition_grade = body.condition_grade
    if "estimated_value" in fields:
        item.estimated_value = _money(body.estimated_value)
    if "catalog_item_id" in fields:
        item.catalog_item_id = body.catalog_item_id
    if body.is_open_to_trade is not None:
        item.is_open_to_trade = body.is_open_to_trade
    if not target.is_tradeable:
        item.is_open_to_trade = False
    await session.flush()
    return item


async def delete_item(session: AsyncSession, item: Item) -> list[str]:
    if item.active_trade_id is not None:
        raise item_in_trade()
    keys = [p.s3_key for p in item.photos]
    await session.delete(item)
    await session.flush()
    return keys


# ---- photos ----
# 1) ask for a pre-signed URL, 2) PUT the bytes straight to storage,
# 3) attach the key; moderation then runs in a worker.


async def create_upload_ticket(item: Item, storage: Storage) -> schemas.PhotoUploadTicket:
    key = f"items/{item.id}/{uuid.uuid4().hex}.jpg"
    url, expires_at = await storage.presign_put(key, "image/jpeg")
    return schemas.PhotoUploadTicket(upload_url=url, photo_key=key, expires_at=expires_at)


async def attach_photo(
    session: AsyncSession, item: Item, photo_key: str, storage: Storage
) -> ItemPhoto:
    prefix = f"items/{item.id}/"
    name = photo_key.removeprefix(prefix)
    well_formed = photo_key.startswith(prefix) and name.endswith(".jpg") and "/" not in name
    already = (
        well_formed
        and (
            await session.execute(select(ItemPhoto.id).where(ItemPhoto.s3_key == photo_key))
        ).first()
    )
    if not well_formed or already or not await storage.exists(photo_key):
        raise invalid("Nothing has been uploaded under this photoKey", {"photoKey": "invalid"})
    photo = ItemPhoto(s3_key=photo_key, moderation_status=ModerationStatus.pending)
    item.photos.append(photo)
    await session.flush()
    return photo


async def delete_photo(session: AsyncSession, item: Item, raw_photo_id: str) -> str:
    photo_id = path_id(raw_photo_id, "Photo")
    photo = next((p for p in item.photos if p.id == photo_id), None)
    if photo is None:
        raise not_found("Photo")
    item.photos.remove(photo)
    await session.flush()
    return photo.s3_key
