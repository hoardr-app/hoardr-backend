"""In-app notifications and push-device registration (Phase B). Push fan-out runs in a
Celery task (app/workers/tasks/push.py)."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Response, status

from app.core.deps import CurrentUser, DbSession, StorageDep
from app.core.pagination import PageParams, page_params
from app.modules.notifications import schemas
from app.modules.notifications import service as svc

router = APIRouter(tags=["notifications"])

Page = Annotated[PageParams, Depends(page_params)]
_ALL = schemas.MarkNotificationsReadRequest()  # the body is optional: none means all


@router.get(
    "/notifications", operation_id="listNotifications", response_model=schemas.NotificationPage
)
async def list_notifications(
    params: Page, user: CurrentUser, session: DbSession, storage: StorageDep
) -> schemas.NotificationPage:
    return await svc.list_notifications(session, user, storage, params)


@router.get(
    "/notifications/unread-count",
    operation_id="getUnreadNotificationCount",
    response_model=schemas.UnreadCount,
)
async def get_unread_count(user: CurrentUser, session: DbSession) -> schemas.UnreadCount:
    return await svc.unread_count(session, user)


@router.post(
    "/notifications/read",
    operation_id="markNotificationsRead",
    response_model=schemas.UnreadCount,
)
async def mark_notifications_read(
    user: CurrentUser,
    session: DbSession,
    body: Annotated[schemas.MarkNotificationsReadRequest, Body()] = _ALL,
) -> schemas.UnreadCount:
    out = await svc.mark_read(session, user, body.ids)
    await session.commit()
    return out


@router.post(
    "/devices",
    operation_id="registerDevice",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def register_device(
    body: schemas.RegisterDeviceRequest, user: CurrentUser, session: DbSession
) -> None:
    await svc.register_device(session, user, body.token, body.platform)
    await session.commit()


@router.delete(
    "/devices/{token}",
    operation_id="unregisterDevice",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def unregister_device(token: str, user: CurrentUser, session: DbSession) -> None:
    await svc.unregister_device(session, user, token)
    await session.commit()
