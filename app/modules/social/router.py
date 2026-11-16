"""Posts, comments, reactions, feed (Phase B). Not built yet — see app/core/stubs.py."""

from fastapi import APIRouter

from app.core.stubs import add_stubs

router = APIRouter(tags=["social"])

add_stubs(
    router,
    [
        ("GET", "/users/{userId}/posts", "listUserPosts"),
        ("GET", "/feed", "getFeed"),
        ("POST", "/posts", "createPost"),
        ("POST", "/posts/photos/upload-url", "createPostPhotoUploadTicket"),
        ("GET", "/posts/{postId}", "getPost"),
        ("DELETE", "/posts/{postId}", "deletePost"),
        ("PUT", "/posts/{postId}/reaction", "setReaction"),
        ("DELETE", "/posts/{postId}/reaction", "removeReaction"),
        ("GET", "/posts/{postId}/comments", "listComments"),
        ("POST", "/posts/{postId}/comments", "createComment"),
        ("DELETE", "/comments/{commentId}", "deleteComment"),
    ],
)
