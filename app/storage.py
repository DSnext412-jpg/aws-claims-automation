"""Document storage abstraction: Amazon S3 in the cloud, a local folder offline.

Keeping the S3 calls behind this interface means the processor, web app and
evaluation harness are identical in both modes - no mocked glue in the pipeline.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import Settings

log = logging.getLogger(__name__)


class StoreError(RuntimeError):
    """Raised for storage failures with a human readable message."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class DocumentStore:
    """Minimal object-store contract used by the application."""

    backend = "abstract"

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        metadata: dict[str, str] | None = None,
    ) -> str:
        raise NotImplementedError

    def get_bytes(self, key: str) -> bytes:
        raise NotImplementedError

    def exists(self, key: str) -> bool:
        raise NotImplementedError

    def list(self, prefix: str = "", limit: int = 500) -> list[dict]:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    def presigned_url(self, key: str, expires_in: int = 3600) -> str | None:
        return None


class LocalDocumentStore(DocumentStore):
    """Same key space as S3, stored under ``<local_root>/store``."""

    backend = "local"

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        key = key.lstrip("/").replace("\\", "/")
        if ".." in key.split("/"):
            raise StoreError(f"Illegal object key: {key}")
        return self.root / key

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        metadata: dict[str, str] | None = None,
    ) -> str:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def put_file(self, key: str, local_path: str | Path) -> str:
        return self.put_bytes(key, Path(local_path).read_bytes())

    def get_bytes(self, key: str) -> bytes:
        path = self._path(key)
        if not path.is_file():
            raise StoreError(f"Object not found: s3://local/{key}")
        return path.read_bytes()

    def get_text(self, key: str) -> str:
        return self.get_bytes(key).decode("utf-8", errors="replace")

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list(self, prefix: str = "", limit: int = 500) -> list[dict]:
        base = self._path(prefix)
        root = base if base.is_dir() else base.parent
        if base.is_file():
            candidates = [base]
        elif base.is_dir():
            candidates = sorted(p for p in base.rglob("*") if p.is_file())
        else:
            candidates = []
        items = []
        for p in candidates[:limit]:
            rel = p.relative_to(self.root).as_posix()
            stat = p.stat()
            items.append(
                {
                    "key": rel,
                    "size": stat.st_size,
                    "last_modified": datetime.fromtimestamp(
                        stat.st_mtime, tz=timezone.utc
                    ).isoformat(),
                }
            )
        return items

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.is_file():
            path.unlink()

    def presigned_url(self, key: str, expires_in: int = 3600) -> str | None:
        return None


class S3DocumentStore(DocumentStore):
    backend = "aws"

    def __init__(self, bucket: str, region: str, client=None):
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise StoreError("boto3 is not installed; run `pip install boto3`") from exc
        self.bucket = bucket
        self.region = region
        self._s3 = client or boto3.client(
            "s3",
            region_name=region,
            config=Config(retries={"max_attempts": 4, "mode": "standard"}),
        )

    def ensure_bucket(self) -> None:
        from botocore.exceptions import ClientError

        try:
            self._s3.head_bucket(Bucket=self.bucket)
            return
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in {"404", "NoSuchBucket", "NotFound"}:
                raise StoreError(
                    f"Cannot access bucket {self.bucket}: {exc}"
                ) from exc

        kwargs = {"Bucket": self.bucket}
        if self.region != "us-east-1":
            kwargs["CreateBucketConfiguration"] = {
                "LocationConstraint": self.region
            }
        try:
            self._s3.create_bucket(**kwargs)
            self._s3.put_public_access_block(
                Bucket=self.bucket,
                PublicAccessBlockConfiguration={
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
            )
            self._s3.put_bucket_encryption(
                Bucket=self.bucket,
                ServerSideEncryptionConfiguration={
                    "Rules": [
                        {
                            "ApplyServerSideEncryptionByDefault": {
                                "SSEAlgorithm": "AES256"
                            }
                        }
                    ]
                },
            )
            log.info("Created bucket %s in %s", self.bucket, self.region)
        except ClientError as exc:
            raise StoreError(f"Could not create bucket {self.bucket}: {exc}") from exc

    def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        metadata: dict[str, str] | None = None,
    ) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        extra = {"ContentType": content_type}
        if metadata:
            extra["Metadata"] = {
                k: str(v)[:1024] for k, v in metadata.items()
            }
        try:
            self._s3.put_object(Bucket=self.bucket, Key=key, Body=data, **extra)
            return key
        except (BotoCoreError, ClientError) as exc:
            raise StoreError(f"Upload failed for {key}: {exc}") from exc

    def put_file(self, key: str, local_path: str | Path) -> str:
        return self.put_bytes(key, Path(local_path).read_bytes())

    def get_bytes(self, key: str) -> bytes:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._s3.get_object(Bucket=self.bucket, Key=key)
            return response["Body"].read()
        except (BotoCoreError, ClientError) as exc:
            raise StoreError(f"Could not read s3://{self.bucket}/{key}: {exc}") from exc

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._s3.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError:
            return False

    def list(self, prefix: str = "", limit: int = 500) -> list[dict]:
        from botocore.exceptions import BotoCoreError, ClientError

        items: list[dict] = []
        try:
            paginator = self._s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    items.append(
                        {
                            "key": obj["Key"],
                            "size": obj["Size"],
                            "last_modified": obj["LastModified"].isoformat(),
                        }
                    )
                    if len(items) >= limit:
                        return items
        except (BotoCoreError, ClientError) as exc:
            raise StoreError(f"Could not list s3://{self.bucket}/{prefix}: {exc}") from exc
        return items

    def delete(self, key: str) -> None:
        self._s3.delete_object(Bucket=self.bucket, Key=key)

    def presigned_url(self, key: str, expires_in: int = 3600) -> str | None:
        try:
            return self._s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=expires_in,
            )
        except Exception:
            return None


def aws_credentials_available(region: str) -> bool:
    try:
        import boto3

        session = boto3.session.Session(region_name=region)
        return session.get_credentials() is not None
    except Exception:
        return False


def make_store(settings: Settings) -> tuple[DocumentStore, str]:
    """Resolve the configured backend and return ``(store, mode)``.

    ``mode`` is ``"aws"`` or ``"local"`` and is carried through the pipeline
    into every result so reports can never mix the two by accident.
    """

    backend = settings.backend
    if backend not in {"auto", "aws", "local"}:
        raise StoreError(f"Unknown backend '{backend}' (expected auto|aws|local)")

    if backend == "local":
        return LocalDocumentStore(settings.store_dir), "local"

    if backend == "aws" or aws_credentials_available(settings.region):
        store = S3DocumentStore(settings.bucket, settings.region)
        if backend == "aws":
            store.ensure_bucket()
        return store, "aws"

    if backend == "aws":
        raise StoreError(
            "AWS backend requested but no credentials were found. "
            "Configure ~/.aws/credentials or set CLAIM_BACKEND=local."
        )
    log.warning("No AWS credentials found - falling back to local storage.")
    return LocalDocumentStore(settings.store_dir), "local"


def seed_store(store: DocumentStore, settings: Settings) -> list[str]:
    """Upload the bundled sample claims and policy documents."""

    uploaded: list[str] = []
    for folder, prefix in (
        (settings.samples_dir / "claims", settings.claims_prefix),
        (settings.policies_dir, settings.policies_prefix),
    ):
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if not path.is_file():
                continue
            key = f"{prefix}{path.name}"
            content_type = (
                "text/markdown"
                if path.suffix.lower() == ".md"
                else "text/plain"
            )
            store.put_bytes(
                key,
                path.read_bytes(),
                content_type=content_type,
                metadata={"source": "poc-seed", "uploaded_at": _now_stamp()},
            )
            uploaded.append(key)
    return uploaded


def iter_keys(store: DocumentStore, prefix: str) -> Iterable[str]:
    return [item["key"] for item in store.list(prefix)]
