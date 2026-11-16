"""Object storage (S3 / R2 / MinIO in dev). Clients upload straight to pre-signed URLs;
large files never pass through the API servers (ARCHITECTURE.md §5.1)."""

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

import boto3
from anyio import to_thread
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import get_settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


class Storage(Protocol):
    async def presign_put(self, key: str, content_type: str) -> tuple[str, datetime]: ...
    async def exists(self, key: str) -> bool: ...
    async def delete(self, key: str) -> None: ...
    def public_url(self, key: str) -> str: ...


class S3Storage:
    def __init__(self) -> None:
        s = get_settings()
        self._bucket = s.s3_bucket
        self._ttl = s.upload_url_ttl_seconds
        self._public_base = s.s3_public_base_url.rstrip("/")

        def client(endpoint_url: str | None) -> "S3Client":
            return boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                region_name=s.s3_region,
                aws_access_key_id=s.s3_access_key_id,
                aws_secret_access_key=s.s3_secret_access_key,
                config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
            )

        self._client = client(s.s3_endpoint_url)
        # Signatures cover the host, so URLs handed to devices must be signed for the
        # host *they* reach (e.g. 10.0.2.2 from the Android emulator).
        self._presigner = client(s.s3_presign_endpoint_url or s.s3_endpoint_url)

    async def presign_put(self, key: str, content_type: str) -> tuple[str, datetime]:
        url = self._presigner.generate_presigned_url(
            "put_object",
            Params={"Bucket": self._bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=self._ttl,
        )
        return url, datetime.now(UTC) + timedelta(seconds=self._ttl)

    async def exists(self, key: str) -> bool:
        try:
            await to_thread.run_sync(lambda: self._client.head_object(Bucket=self._bucket, Key=key))
        except ClientError:
            return False
        return True

    async def delete(self, key: str) -> None:
        await to_thread.run_sync(lambda: self._client.delete_object(Bucket=self._bucket, Key=key))

    def public_url(self, key: str) -> str:
        return f"{self._public_base}/{key}"


@lru_cache
def get_storage() -> Storage:
    return S3Storage()
