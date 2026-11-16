import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.core.schemas import ApiModel
from app.modules.collection.models import CollectionItemKind, CollectionVisibility, ConditionGrade
from app.modules.users.models import ModerationStatus

CollectionName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
]
CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
ValueLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
ItemTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Money = Annotated[float, Field(ge=0)]

ClientId = Annotated[
    uuid.UUID | None,
    Field(
        description=(
            "Optional client-generated id (UUID). Lets the app create things offline and "
            "reference them before the server has seen them, and makes the request "
            "idempotent: repeating a create with the same id returns the existing resource "
            "(200) instead of a duplicate."
        )
    ),
]

# ---- collections ----


class Collection(ApiModel):
    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    visibility: CollectionVisibility
    is_tradeable: bool
    item_kind: CollectionItemKind
    item_count: int
    total_estimated_value: float
    cover_photo_url: str | None
    created_at: datetime


class CreateCollectionRequest(ApiModel):
    """Omitted settings default to public, tradeable, physical."""

    id: ClientId = None
    name: CollectionName
    visibility: CollectionVisibility | None = None
    is_tradeable: bool | None = None
    item_kind: CollectionItemKind | None = None


class UpdateCollectionRequest(ApiModel):
    """Partial update. Making a collection private or non-tradeable also takes all of its
    items off trade (isOpenToTrade = false)."""

    name: CollectionName | None = None
    visibility: CollectionVisibility | None = None
    is_tradeable: bool | None = None
    item_kind: CollectionItemKind | None = None


class CollectionStats(ApiModel):
    item_count: int
    total_estimated_value: float
    open_to_trade_count: int
    completion_percent: float | None


# ---- tags ----


class TagValue(ApiModel):
    id: uuid.UUID
    label: str
    position: int


class TagCategory(ApiModel):
    id: uuid.UUID
    collection_id: uuid.UUID
    name: str
    values: list[TagValue]


class TagCategoryNameRequest(ApiModel):
    name: CategoryName


class CreateTagCategoryRequest(ApiModel):
    id: ClientId = None
    name: CategoryName


class TagValueLabelRequest(ApiModel):
    label: ValueLabel


class CreateTagValueRequest(ApiModel):
    id: ClientId = None
    label: ValueLabel


class TagValueOrderRequest(ApiModel):
    value_ids: list[uuid.UUID] = Field(
        description="Every value id of the category, in the new order."
    )


class ItemTag(ApiModel):
    category_id: uuid.UUID
    value_id: uuid.UUID


# ---- items ----


class ItemPhoto(ApiModel):
    id: uuid.UUID
    url: str
    moderation_status: ModerationStatus


class Item(ApiModel):
    id: uuid.UUID
    collection_id: uuid.UUID
    catalog_item_id: uuid.UUID | None
    title: str
    notes: str | None
    condition_grade: ConditionGrade | None
    estimated_value: float | None
    is_open_to_trade: bool
    active_trade_id: uuid.UUID | None
    tags: list[ItemTag]
    photos: list[ItemPhoto]
    created_at: datetime


class CreateItemRequest(ApiModel):
    id: ClientId = None
    catalog_item_id: uuid.UUID | None = None
    title: ItemTitle
    notes: str | None = None
    condition_grade: ConditionGrade | None = None
    estimated_value: Money | None = None
    is_open_to_trade: bool = False
    tags: list[ItemTag] = Field(default_factory=list)


class UpdateItemRequest(ApiModel):
    """Partial update. Only the fields present are changed."""

    collection_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Moves the item to another of the user's collections. Tag categories are per "
            "collection, so the item's tags are cleared on move (any `tags` in the same "
            "request apply to the new collection)."
        ),
    )
    tags: list[ItemTag] | None = Field(
        default=None, description="Replaces the item's tags entirely."
    )
    catalog_item_id: uuid.UUID | None = None
    title: ItemTitle | None = None
    notes: str | None = None
    condition_grade: ConditionGrade | None = None
    estimated_value: Money | None = None
    is_open_to_trade: bool | None = None


# ---- photos ----


class PhotoUploadTicketRequest(ApiModel):
    content_type: Literal["image/jpeg"]


class PhotoUploadTicket(ApiModel):
    upload_url: str
    photo_key: str
    expires_at: datetime


class AttachPhotoRequest(ApiModel):
    photo_key: str
