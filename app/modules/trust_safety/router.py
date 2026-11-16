"""Reports and blocks (Phase C), feeding the moderation queue (ARCHITECTURE.md §6.4).
Not built yet — see app/core/stubs.py."""

from fastapi import APIRouter

from app.core.stubs import add_stubs

router = APIRouter(tags=["trust_safety"])

add_stubs(
    router,
    [
        ("POST", "/reports", "createReport"),
        ("PUT", "/users/{userId}/block", "blockUser"),
        ("DELETE", "/users/{userId}/block", "unblockUser"),
        ("GET", "/me/blocks", "listBlockedUsers"),
    ],
)
