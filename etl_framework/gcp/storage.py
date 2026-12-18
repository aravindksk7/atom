from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Any, BinaryIO, Iterator

from etl_framework.exceptions import GcsObjectNotFoundError

_UPLOAD_READ_CHUNK_SIZE = 1024 * 1024


class GcsClient:
    """Thread-safe Cloud Storage wrapper using one storage.Client per thread."""

    def __init__(self, credentials: Any, project: str = "", endpoint_url: str = "") -> None:
        self._credentials = credentials
        self._project = project
        self._endpoint_url = endpoint_url
        self._local = threading.local()

    def _client(self) -> Any:
        client = getattr(self._local, "client", None)
        if client is None:
            from google.cloud import storage

            project = self._project or getattr(self._credentials, "project_id", None) or None
            kwargs: dict[str, Any] = {
                "project": project,
                "credentials": self._credentials,
            }
            if self._endpoint_url:
                kwargs["client_options"] = {"api_endpoint": self._endpoint_url}
            client = storage.Client(**kwargs)
            self._local.client = client
        return client

    def list_objects(self, bucket: str, prefix: str) -> Iterator[dict]:
        for blob in self._client().list_blobs(bucket, prefix=prefix):
            yield {
                "Key": blob.name,
                "Size": int(blob.size or 0),
                "LastModified": blob.updated or getattr(blob, "time_created", None) or datetime.now(timezone.utc),
                "ETag": blob.etag or "",
            }

    def head_object(self, bucket: str, key: str) -> dict:
        from google.api_core.exceptions import NotFound

        blob = self._client().bucket(bucket).blob(key)
        try:
            blob.reload()
        except NotFound as exc:
            raise GcsObjectNotFoundError(bucket, key) from exc
        return {
            "ContentLength": int(blob.size or 0),
            "LastModified": blob.updated or getattr(blob, "time_created", None) or datetime.now(timezone.utc),
            "ETag": blob.etag or "",
            "StorageClass": blob.storage_class or "STANDARD",
            "ContentType": blob.content_type or "",
        }

    def get_object(self, bucket: str, key: str) -> bytes:
        from google.api_core.exceptions import NotFound

        blob = self._client().bucket(bucket).blob(key)
        try:
            return blob.download_as_bytes()
        except NotFound as exc:
            raise GcsObjectNotFoundError(bucket, key) from exc

    def read_prefix(self, bucket: str, key: str, limit: int) -> bytes:
        if limit <= 0:
            return b""
        from google.api_core.exceptions import NotFound, RequestRangeNotSatisfiable

        blob = self._client().bucket(bucket).blob(key)
        try:
            data = blob.download_as_bytes(start=0, end=limit - 1, checksum=None)
        except NotFound as exc:
            raise GcsObjectNotFoundError(bucket, key) from exc
        except RequestRangeNotSatisfiable:
            return b""
        return data[:limit]

    def open_read(self, bucket: str, key: str, *, raw: bool = False) -> BinaryIO:
        from google.api_core.exceptions import NotFound

        blob = self._client().bucket(bucket).blob(key)
        try:
            blob.reload()
        except NotFound as exc:
            raise GcsObjectNotFoundError(bucket, key) from exc
        return blob.open("rb", raw_download=raw)

    def upload(self, bucket: str, key: str, stream: BinaryIO) -> None:
        blob = self._client().bucket(bucket).blob(key)
        writer = blob.open("wb")
        try:
            while True:
                chunk = stream.read(_UPLOAD_READ_CHUNK_SIZE)
                if not chunk:
                    break
                writer.write(chunk)
            writer.close()
        except BaseException:
            writer.terminate()
            raise

    def delete(self, bucket: str, key: str) -> None:
        from google.api_core.exceptions import NotFound

        blob = self._client().bucket(bucket).blob(key)
        try:
            blob.delete()
        except NotFound as exc:
            raise GcsObjectNotFoundError(bucket, key) from exc

    def check_access(self) -> str:
        from google.api_core.exceptions import Forbidden
        from google.auth.credentials import AnonymousCredentials
        from google.auth.transport.requests import Request

        if not isinstance(self._credentials, AnonymousCredentials):
            self._credentials.refresh(Request())
        client = self._client()
        if not client.project:
            return "No GCP project configured; bucket listing skipped"
        try:
            next(iter(client.list_buckets(max_results=1)), None)
        except Forbidden:
            return "Signed in. This account cannot list buckets, which is normal for object-only access."
        return ""
