import uuid
from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schemas import ApiModel
from app.modules.notifications.models import DevicePlatform, NotificationType
from app.modules.social.models import ReactionType
from app.modules.users.schemas import UserSummary


class Notification(ApiModel):
    id: uuid.UUID
    type: NotificationType
    actor: UserSummary
    post_id: uuid.UUID | None
    trade_id: uuid.UUID | None
    reaction: ReactionType | None = None
    rating: int | None = Field(default=None, ge=1, le=5)
    preview: str | None
    link: str
    read_at: datetime | None
    created_at: datetime


class NotificationPage(ApiModel):
    data: list[Notification]
    next_cursor: str | None


class UnreadCount(ApiModel):
    count: int


class MarkNotificationsReadRequest(ApiModel):
    ids: list[str] | None = Field(
        default=None, description="Notifications to mark read. Omit to mark all of them read."
    )


class RegisterDeviceRequest(ApiModel):
    token: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]
    platform: DevicePlatform
