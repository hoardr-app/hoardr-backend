"""Push delivery. The API only creates the notification row; this task turns it into a
push for each of the recipient's registered devices."""

import uuid
from typing import Protocol

import structlog
from sqlalchemy import select

from app.modules.notifications.models import Device, Notification, NotificationType
from app.workers.celery_app import celery_app
from app.workers.db import SyncSession

# Every model must be registered before the ORM is used in the worker.
from app.db import models  # noqa: F401  # isort: skip
from app.modules.users.models import User  # isort: skip

log = structlog.get_logger(__name__)

REACTION_EMOJI = {"like": "👍", "love": "❤️", "fire": "🔥", "wow": "😮"}


class PushProvider(Protocol):
    def send(self, tokens: list[str], title: str, body: str, data: dict[str, str]) -> None: ...


class LogPush:
    """Dev stand-in: logs instead of sending. Production plugs in FCM (HTTP v1 API),
    removing tokens FCM reports as unregistered."""

    def send(self, tokens: list[str], title: str, body: str, data: dict[str, str]) -> None:
        log.info("push", tokens=len(tokens), title=title, body=body, data=data)


def get_push_provider() -> PushProvider:
    return LogPush()


def push_text(n: Notification, actor_name: str) -> tuple[str, str]:
    """English only for now; the real thing should localize for the recipient. The in-app
    list doesn't use it, since the app builds that text itself."""
    preview = n.preview or ""
    match n.type:
        case NotificationType.post_reaction:
            emoji = REACTION_EMOJI.get(n.reaction.value if n.reaction else "", "")
            return actor_name, f"reacted {emoji} to your post"
        case NotificationType.post_comment:
            return f"{actor_name} commented on your post", preview
        case NotificationType.new_follower:
            return actor_name, "started following you"
        case NotificationType.trade_offer_received:
            return f"{actor_name} sent you a trade offer", preview or "Tap to review it"
        case NotificationType.trade_countered:
            return f"{actor_name} countered your trade offer", preview or "Tap to see what changed"
        case NotificationType.trade_accepted:
            return f"{actor_name} accepted your trade offer", "Confirm when you receive their items"
        case NotificationType.trade_declined:
            return actor_name, "declined your trade offer"
        case NotificationType.trade_withdrawn:
            return actor_name, "withdrew their trade offer"
        case NotificationType.trade_expired:
            return f"Your trade offer with {actor_name} expired", "Tap to see why"
        case NotificationType.trade_confirmed:
            return f"{actor_name} received your items", "Confirm when you receive theirs"
        case NotificationType.trade_completed:
            return f"Your trade with {actor_name} is complete", "Tap to rate the trade"
        case NotificationType.trade_cancelled:
            return f"{actor_name} cancelled your trade", preview
        case NotificationType.trade_rated:
            return f"{actor_name} rated your trade {'★' * (n.rating or 0)}", preview
        case NotificationType.match_found:
            return f"{actor_name} has something you want", preview


@celery_app.task(
    name="push.send_notification", autoretry_for=(Exception,), retry_backoff=True, max_retries=5
)
def send_notification_push(notification_id: str) -> int:
    """Returns how many devices were pushed to."""
    with SyncSession() as session:
        n = session.get(Notification, uuid.UUID(notification_id))
        if n is None:  # withdrawn (undone) before we got to it
            return 0
        tokens = list(session.scalars(select(Device.token).where(Device.user_id == n.user_id)))
        if not tokens:
            return 0
        actor = session.get(User, n.actor_id)
        title, body = push_text(n, actor.display_name if actor else "Someone")
        get_push_provider().send(tokens, title, body, {"link": n.link, "notificationId": str(n.id)})
        return len(tokens)
