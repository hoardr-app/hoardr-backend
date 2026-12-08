import uuid
from datetime import UTC, datetime

import pytest

from app.core.errors import AppError
from app.core.pagination import decode_cursor, encode_cursor
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.modules.catalog.models import CatalogSource
from app.modules.catalog.providers.upcitemdb import UPCItemDBProvider
from app.modules.catalog.service import normalize_barcode


def test_password_hashing() -> None:
    hashed = hash_password("hunter2hunter2")
    assert hashed.startswith("$argon2")
    assert verify_password("hunter2hunter2", hashed)
    assert not verify_password("nope", hashed)


def test_access_token_roundtrip() -> None:
    uid = uuid.uuid4()
    assert decode_access_token(create_access_token(uid)) == uid
    assert decode_access_token("garbage") is None


def test_token_hash_is_stable() -> None:
    assert hash_token("abc") == hash_token("abc") != hash_token("abd")


def test_cursor_roundtrip_and_rejects_garbage() -> None:
    ts, uid = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC), uuid.uuid4()
    cursor = decode_cursor(encode_cursor(ts, uid))
    assert (cursor.created_at, cursor.id) == (ts, uid)
    with pytest.raises(AppError) as exc:
        decode_cursor("not-a-cursor")
    assert exc.value.code == "invalid_request"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("045496590741", "0045496590741"),  # UPC-A → GTIN-13
        (" 5702017415498 ", "5702017415498"),
        ("12345", None),
        ("abc", None),
    ],
)
def test_normalize_barcode(raw: str, expected: str | None) -> None:
    assert normalize_barcode(raw) == expected


def test_upcitemdb_normalization() -> None:
    result = UPCItemDBProvider._normalize(
        {
            "ean": "0889698",
            "title": "Funko Pop! Grogu",
            "brand": "Funko",
            "images": ["https://i/1.jpg"],
            "lowest_recorded_price": 9.99,
        },
        "0889698",
    )
    assert result.source is CatalogSource.upc
    assert result.name == "Funko Pop! Grogu" and result.image_url == "https://i/1.jpg"
    assert str(result.estimated_value) == "9.99" and result.metadata == {"brand": "Funko"}
    assert result.barcodes == ("0889698",)


def test_push_text_and_excerpt() -> None:
    from app.modules.notifications.models import Notification, NotificationType
    from app.modules.notifications.service import excerpt
    from app.modules.social.models import ReactionType
    from app.workers.tasks.push import push_text

    assert excerpt("short") == "short" and excerpt("y" * 101) == "y" * 99 + "…"
    n = Notification(type=NotificationType.post_reaction, reaction=ReactionType.fire)
    assert push_text(n, "Bob") == ("Bob", "reacted 🔥 to your post")
    n = Notification(type=NotificationType.trade_rated, rating=4, preview="great")
    assert push_text(n, "Bob") == ("Bob rated your trade ★★★★", "great")
