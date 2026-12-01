"""S3-compatible object storage (Backblaze B2) for music streaming."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable
from urllib.parse import quote

from platform_api.services.streaming_config_service import StreamingStorageConfig

logger = logging.getLogger(__name__)


class StorageServiceError(RuntimeError):
    pass


class StorageService:
    """Upload objects and mint signed playback URLs against B2."""

    def __init__(self, config: StreamingStorageConfig) -> None:
        if not config.configured:
            raise StorageServiceError("Streaming storage is not configured.")
        self._config = config
        self._client_instance: Any | None = None

    @staticmethod
    def from_config(config: StreamingStorageConfig) -> StorageService:
        return StorageService(config)

    def _client(self) -> Any:
        # boto3 clients are expensive to build; reuse one per service instance.
        if self._client_instance is not None:
            return self._client_instance
        import boto3
        from botocore.config import Config

        self._client_instance = boto3.client(
            "s3",
            endpoint_url=self._config.endpoint,
            aws_access_key_id=self._config.key_id,
            aws_secret_access_key=self._config.application_key,
            region_name=self._config.region,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )
        return self._client_instance

    async def upload_bytes(
        self,
        *,
        key: str,
        data: bytes,
        content_type: str,
    ) -> str:
        normalized_key = key.lstrip("/")

        def _put() -> None:
            client = self._client()
            client.put_object(
                Bucket=self._config.bucket,
                Key=normalized_key,
                Body=data,
                ContentType=content_type,
            )

        await asyncio.to_thread(_put)
        return normalized_key

    async def create_multipart(self, *, key: str, content_type: str) -> str:
        """Open an S3 multipart upload and return its upload id."""

        def _create() -> str:
            client = self._client()
            result = client.create_multipart_upload(
                Bucket=self._config.bucket,
                Key=key.lstrip("/"),
                ContentType=content_type or "video/mp4",
            )
            return str(result.get("UploadId") or "")

        upload_id = await asyncio.to_thread(_create)
        if not upload_id:
            raise StorageServiceError("Storage did not return a multipart upload id.")
        return upload_id

    async def sign_parts(
        self,
        *,
        key: str,
        upload_id: str,
        part_numbers: list[int],
        expires_seconds: int = 6 * 60 * 60,
    ) -> list[dict[str, object]]:
        """Presigned PUT URLs for individual parts (client uploads directly)."""

        def _sign() -> list[dict[str, object]]:
            client = self._client()
            signed: list[dict[str, object]] = []
            for number in part_numbers:
                url = client.generate_presigned_url(
                    "upload_part",
                    Params={
                        "Bucket": self._config.bucket,
                        "Key": key.lstrip("/"),
                        "UploadId": upload_id,
                        "PartNumber": int(number),
                    },
                    ExpiresIn=int(expires_seconds),
                )
                signed.append({"part_number": int(number), "url": url})
            return signed

        return await asyncio.to_thread(_sign)

    async def complete_multipart(
        self,
        *,
        key: str,
        upload_id: str,
        parts: list[dict[str, object]],
    ) -> None:
        payload = [
            {"ETag": str(part["etag"]), "PartNumber": int(part["part_number"])}
            for part in parts
        ]
        payload.sort(key=lambda item: item["PartNumber"])

        def _complete() -> None:
            client = self._client()
            client.complete_multipart_upload(
                Bucket=self._config.bucket,
                Key=key.lstrip("/"),
                UploadId=upload_id,
                MultipartUpload={"Parts": payload},
            )

        await asyncio.to_thread(_complete)

    async def abort_multipart(self, *, key: str, upload_id: str) -> None:
        def _abort() -> None:
            client = self._client()
            client.abort_multipart_upload(
                Bucket=self._config.bucket,
                Key=key.lstrip("/"),
                UploadId=upload_id,
            )

        await asyncio.to_thread(_abort)

    async def delete_object(self, key: str) -> None:
        def _delete() -> None:
            client = self._client()
            client.delete_object(Bucket=self._config.bucket, Key=key.lstrip("/"))

        await asyncio.to_thread(_delete)

    async def object_exists(self, key: str) -> bool:
        """Whether ``key`` currently has an object (HEAD, never guesses).

        Only a 404 counts as "missing"; any other storage error is raised so the
        caller does not silently re-upload over a transient outage.
        """

        def _head() -> bool:
            from botocore.exceptions import ClientError

            try:
                self._client().head_object(Bucket=self._config.bucket, Key=key.lstrip("/"))
                return True
            except ClientError as exc:
                code = str((exc.response.get("Error") or {}).get("Code") or "")
                if code in {"404", "NoSuchKey", "NotFound"}:
                    return False
                raise

        return await asyncio.to_thread(_head)

    async def delete_versions_under(
        self,
        prefix: str,
        *,
        match: Callable[[str], bool] | None = None,
    ) -> dict[str, int]:
        """Permanently delete every version (and delete marker) under ``prefix``.

        ``delete_object`` only adds a delete marker in a versioned bucket, so the
        bytes survive until the non-current-version lifecycle rule expires them.
        "Delete forever" must remove the versions themselves; this lists them and
        deletes each by version id in batches of 1000.
        """

        def _purge() -> dict[str, int]:
            client = self._client()
            versions = 0
            markers = 0
            pending: list[dict[str, str]] = []

            def flush() -> None:
                while pending:
                    chunk, pending[:] = pending[:1000], pending[1000:]
                    if chunk:
                        client.delete_objects(
                            Bucket=self._config.bucket,
                            Delete={"Objects": chunk, "Quiet": True},
                        )

            paginator = client.get_paginator("list_object_versions")
            for page in paginator.paginate(Bucket=self._config.bucket, Prefix=prefix):
                for version in page.get("Versions") or []:
                    key = str(version.get("Key") or "")
                    if match is not None and not match(key):
                        continue
                    pending.append({"Key": key, "VersionId": version["VersionId"]})
                    versions += 1
                    if len(pending) >= 1000:
                        flush()
                for marker in page.get("DeleteMarkers") or []:
                    key = str(marker.get("Key") or "")
                    if match is not None and not match(key):
                        continue
                    pending.append({"Key": key, "VersionId": marker["VersionId"]})
                    markers += 1
                    if len(pending) >= 1000:
                        flush()
            flush()
            return {"versions": versions, "markers": markers}

        return await asyncio.to_thread(_purge)

    async def list_objects(self, prefix: str) -> list[dict[str, Any]]:
        """Every object under ``prefix`` with its size and last-modified time."""

        def _list() -> list[dict[str, Any]]:
            client = self._client()
            paginator = client.get_paginator("list_objects_v2")
            found: list[dict[str, Any]] = []
            for page in paginator.paginate(Bucket=self._config.bucket, Prefix=prefix):
                for item in page.get("Contents") or []:
                    found.append(
                        {
                            "key": str(item.get("Key") or ""),
                            "size": int(item.get("Size") or 0),
                            "last_modified": item.get("LastModified"),
                        }
                    )
            return found

        return await asyncio.to_thread(_list)

    async def probe(self) -> None:
        """Verify the stored credential can actually reach the bucket.

        Readiness used to treat "bucket and keys present" as healthy, so a
        truncated or wrong-scoped key still reported ``storage: true`` while
        every upload failed. This performs a real authenticated call with short
        timeouts, and raises on failure so the caller can mark readiness down.
        """

        def _head() -> None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=self._config.endpoint,
                aws_access_key_id=self._config.key_id,
                aws_secret_access_key=self._config.application_key,
                region_name=self._config.region,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    connect_timeout=5,
                    read_timeout=5,
                    retries={"max_attempts": 1},
                ),
            )
            client.head_bucket(Bucket=self._config.bucket)

        await asyncio.to_thread(_head)

    async def get_signed_get_url(
        self,
        key: str,
        *,
        cache_bust: bool = False,
        expires_seconds: int | None = None,
    ) -> str:
        normalized_key = key.lstrip("/")
        if self._config.cdn_base_url:
            base = self._config.cdn_base_url.rstrip("/")
            url = f"{base}/{quote(normalized_key, safe='/')}"
            if cache_bust:
                # The CDN caches by URL for a long TTL, so an overwritten object
                # keeps serving the old bytes until purge. Appending the current
                # object version (ETag) makes the CDN fetch fresh content.
                version = await self._object_version(normalized_key)
                if version:
                    url = f"{url}?v={quote(version, safe='')}"
            return url

        def _sign() -> str:
            client = self._client()
            return client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self._config.bucket, "Key": normalized_key},
                ExpiresIn=expires_seconds or self._config.stream_url_ttl_seconds,
            )

        return await asyncio.to_thread(_sign)

    async def _object_version(self, key: str) -> str:
        """Current object ETag (content hash) for CDN cache-busting; '' on failure."""

        def _head() -> str:
            client = self._client()
            response = client.head_object(Bucket=self._config.bucket, Key=key)
            etag = str(response.get("ETag") or "").strip().strip('"')
            if etag:
                return etag
            last_modified = response.get("LastModified")
            return last_modified.isoformat() if last_modified else ""

        try:
            return await asyncio.to_thread(_head)
        except Exception:
            logger.warning("CDN cache-bust HEAD failed for %s", key, exc_info=True)
            return ""

    async def download_bytes(self, key: str) -> bytes:
        """Fetch an object's raw bytes directly (server-side read-back).

        Used for server-side fallback reads (e.g. image job output serving) where
        the API itself needs the bytes, as opposed to `get_signed_get_url()` which
        hands the client a URL to fetch from directly.
        """
        normalized_key = key.lstrip("/")

        def _get() -> bytes:
            client = self._client()
            response = client.get_object(Bucket=self._config.bucket, Key=normalized_key)
            return response["Body"].read()

        return await asyncio.to_thread(_get)
