import uuid
from datetime import datetime
from typing import Annotated

from pydantic import StringConstraints

from app.core.schemas import ApiModel
from app.modules.collection.models import ConditionGrade
from app.modules.social.models import ReactionType
from app.modules.users.models import ModerationStatus
from app.modules.users.schemas import UserSummary


class ReactionCounts(ApiModel):
    like: int = 0
    love: int = 0
    fire: int = 0
    wow: int = 0


class PostReactions(ApiModel):
    reaction_counts: ReactionCounts
    my_reaction: ReactionType | None


class SetReactionRequest(ApiModel):
    type: ReactionType


class PostPhoto(ApiModel):
    url: str
    moderation_status: ModerationStatus


class LinkedItem(ApiModel):
    id: uuid.UUID
    collection_id: uuid.UUID
    title: str
    condition_grade: ConditionGrade | None
    photo_url: str | None


class Post(ApiModel):
    id: uuid.UUID
    author: UserSummary
    text: str
    photo: PostPhoto | None
    item: LinkedItem | None
    reaction_counts: ReactionCounts
    my_reaction: ReactionType | None
    comment_count: int
    created_at: datetime


class PostPage(ApiModel):
    data: list[Post]
    next_cursor: str | None


class CreatePostRequest(ApiModel):
    id: uuid.UUID | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    photo_key: str | None = None
    item_id: str | None = None


class Comment(ApiModel):
    id: uuid.UUID
    post_id: uuid.UUID
    author: UserSummary
    text: str
    created_at: datetime


class CommentPage(ApiModel):
    data: list[Comment]
    next_cursor: str | None


class CreateCommentRequest(ApiModel):
    id: uuid.UUID | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
