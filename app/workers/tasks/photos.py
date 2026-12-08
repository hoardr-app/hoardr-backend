import uuid
from typing import Protocol

import boto3
import structlog

from app.core.config import get_settings
from app.modules.users.models import ModerationStatus, User
from app.workers.celery_app import celery_app
from app.workers.db import SyncSession

# Every model must be registered before the ORM is used in the worker.
from app.db import models  # noqa: F401  # isort: skip
from app.modules.collection.models import ItemPhoto  # isort: skip
from app.modules.social.models import Post  # isort: skip
from app.modules.trades.models import TradeConfirmation  # isort: skip

log = structlog.get_logger(__name__)


class ModerationProvider(Protocol):
    def check(self, key: str) -> ModerationStatus: ...


class AutoApprove:
    """Dev stand-in. Production plugs in a real image-moderation API (e.g. AWS
    Rekognition DetectModerationLabels) and sends flagged photos to the human
    moderation queue (ARCHITECTURE.md §6.4)."""

    def check(self, key: str) -> ModerationStatus:
        return ModerationStatus.approved


def get_moderation_provider() -> ModerationProvider:
    return AutoApprove()


@celery_app.task(
    name="photos.moderate", autoretry_for=(Exception,), retry_backoff=True, max_retries=5
)
def moderate_photo(photo_id: str) -> str | None:
    with SyncSession() as session:
        photo = session.get(ItemPhoto, uuid.UUID(photo_id))
        if photo is None or photo.moderation_status != ModerationStatus.pending:
            return None  # deleted or already decided
        photo.moderation_status = get_moderation_provider().check(photo.s3_key)
        session.commit()
        log.info("photo_moderated", photo_id=photo_id, status=photo.moderation_status)
        return photo.moderation_status.value


@celery_app.task(
    name="photos.moderate_avatar", autoretry_for=(Exception,), retry_backoff=True, max_retries=5
)
def moderate_avatar(user_id: str, key: str) -> str | None:
    with SyncSession() as session:
        user = session.get(User, uuid.UUID(user_id))
        # Replaced or removed since this was queued, or already decided.
        if (
            user is None
            or user.avatar_key != key
            or user.avatar_moderation_status != ModerationStatus.pending
        ):
            return None
        user.avatar_moderation_status = get_moderation_provider().check(key)
        session.commit()
        log.info("avatar_moderated", user_id=user_id, status=user.avatar_moderation_status)
        return user.avatar_moderation_status.value


@celery_app.task(
    name="photos.moderate_post_photo",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=5,
)
def moderate_post_photo(post_id: str) -> str | None:
    with SyncSession() as session:
        post = session.get(Post, uuid.UUID(post_id))
        if (
            post is None
            or post.photo_key is None
            or post.photo_moderation_status != ModerationStatus.pending
        ):
            return None
        post.photo_moderation_status = get_moderation_provider().check(post.photo_key)
        session.commit()
        log.info("post_photo_moderated", post_id=post_id, status=post.photo_moderation_status)
        return post.photo_moderation_status.value


@celery_app.task(
    name="photos.moderate_trade_proof",
    autoretry_for=(Exception,),
    retry_backoff=True,
    max_retries=5,
)
def moderate_trade_proof(trade_id: str, user_id: str) -> str | None:
    """The partner only sees a proof photo once this approves it."""
    with SyncSession() as session:
        confirmation = session.get(TradeConfirmation, (uuid.UUID(trade_id), uuid.UUID(user_id)))
        if confirmation is None or confirmation.moderation_status != ModerationStatus.pending:
            return None
        confirmation.moderation_status = get_moderation_provider().check(confirmation.photo_key)
        session.commit()
        log.info("trade_proof_moderated", trade_id=trade_id, status=confirmation.moderation_status)
        return confirmation.moderation_status.value


@celery_app.task(name="storage.delete_objects", autoretry_for=(Exception,), retry_backoff=True)
def delete_objects(keys: list[str]) -> None:
    s = get_settings()
    client = boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint_url,
        region_name=s.s3_region,
        aws_access_key_id=s.s3_access_key_id,
        aws_secret_access_key=s.s3_secret_access_key,
    )
    for start in range(0, len(keys), 1000):  # S3's per-request limit
        batch = keys[start : start + 1000]
        client.delete_objects(
            Bucket=s.s3_bucket, Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True}
        )
