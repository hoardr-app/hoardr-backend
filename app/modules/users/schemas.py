import uuid
from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schemas import ApiModel
from app.core.storage import Storage
from app.modules.users import models
from app.modules.users.models import ModerationStatus


def avatar_url_for(user: models.User, viewer_id: uuid.UUID, storage: Storage) -> str | None:
    """Others only see an avatar once moderation approved it; owners always do."""
    if not user.avatar_key:
        return None
    if user.id != viewer_id and user.avatar_moderation_status != ModerationStatus.approved:
        return None
    return storage.public_url(user.avatar_key)


class User(ApiModel):
    """The signed-in user's own account (has private fields like email)."""

    id: uuid.UUID
    email: str
    display_name: str
    avatar_url: str | None
    bio: str | None
    trust_score: float | None
    created_at: datetime

    @classmethod
    def build(cls, user: models.User, storage: Storage) -> "User":
        # Owners see their own avatar right away, before moderation.
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            avatar_url=storage.public_url(user.avatar_key) if user.avatar_key else None,
            bio=user.bio,
            trust_score=user.trust_score,
            created_at=user.created_at,
        )


DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class UpdateMeRequest(ApiModel):
    display_name: DisplayName | None = None
    bio: str | None = Field(
        default=None, max_length=300, description="Empty string or null clears it."
    )


class SetAvatarRequest(ApiModel):
    photo_key: str


class UserSummary(ApiModel):
    """How another user appears in lists. No private fields."""

    id: uuid.UUID
    display_name: str
    avatar_url: str | None


class UserListEntry(UserSummary):
    is_following: bool


class UserListPage(ApiModel):
    data: list[UserListEntry]
    next_cursor: str | None


class UserProfile(ApiModel):
    id: uuid.UUID
    display_name: str
    avatar_url: str | None
    bio: str | None
    follower_count: int
    following_count: int
    post_count: int
    is_following: bool
    is_me: bool
    is_blocked: bool
    rating_average: float | None
    rating_count: int
    completed_trade_count: int
    created_at: datetime
