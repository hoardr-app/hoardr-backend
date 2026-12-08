"""The API's only entry point into Celery. Called after the request's transaction
commits, so workers never see rows that don't exist yet. Tests replace these."""

import uuid

from app.core.config import get_settings


def moderate_photo_later(photo_id: uuid.UUID) -> None:
    from app.workers.tasks.photos import moderate_photo

    moderate_photo.apply_async(
        args=(str(photo_id),), countdown=get_settings().moderation_dev_delay_seconds
    )


def moderate_avatar_later(user_id: uuid.UUID, key: str) -> None:
    from app.workers.tasks.photos import moderate_avatar

    moderate_avatar.apply_async(
        args=(str(user_id), key), countdown=get_settings().moderation_dev_delay_seconds
    )


def moderate_post_photo_later(post_id: uuid.UUID) -> None:
    from app.workers.tasks.photos import moderate_post_photo

    moderate_post_photo.apply_async(
        args=(str(post_id),), countdown=get_settings().moderation_dev_delay_seconds
    )


def moderate_trade_proof_later(trade_id: uuid.UUID, user_id: uuid.UUID) -> None:
    from app.workers.tasks.photos import moderate_trade_proof

    moderate_trade_proof.apply_async(
        args=(str(trade_id), str(user_id)), countdown=get_settings().moderation_dev_delay_seconds
    )


def push_later(notification_id: uuid.UUID) -> None:
    from app.workers.tasks.push import send_notification_push

    send_notification_push.delay(str(notification_id))


def delete_objects_later(keys: list[str]) -> None:
    if not keys:
        return
    from app.workers.tasks.photos import delete_objects

    delete_objects.delay(keys)
