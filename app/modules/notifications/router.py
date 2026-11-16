"""In-app notifications and FCM device registration (Phase B). Not built yet — see
app/core/stubs.py. Push fan-out belongs in a Celery task (app/workers/tasks)."""

from fastapi import APIRouter

from app.core.stubs import add_stubs

router = APIRouter(tags=["notifications"])

add_stubs(
    router,
    [
        ("GET", "/notifications", "listNotifications"),
        ("GET", "/notifications/unread-count", "getUnreadNotificationCount"),
        ("POST", "/notifications/read", "markNotificationsRead"),
        ("POST", "/devices", "registerDevice"),
        ("DELETE", "/devices/{token}", "unregisterDevice"),
    ],
)
