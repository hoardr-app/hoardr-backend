import uuid
from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schemas import ApiModel
from app.core.storage import Storage
from app.modules.users import models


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
