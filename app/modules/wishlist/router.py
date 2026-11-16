"""Wants (Phase C). Not built yet — see app/core/stubs.py."""

from fastapi import APIRouter

from app.core.stubs import add_stubs

router = APIRouter(tags=["wishlist"])

add_stubs(
    router,
    [
        ("GET", "/wishlist", "listWishlist"),
        ("POST", "/wishlist", "createWishlistEntry"),
        ("PATCH", "/wishlist/{entryId}", "updateWishlistEntry"),
        ("DELETE", "/wishlist/{entryId}", "deleteWishlistEntry"),
        ("GET", "/users/{userId}/wishlist", "listUserWishlist"),
    ],
)
