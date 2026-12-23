from __future__ import annotations

import logging
import re
import shutil
import tempfile
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from boto3.exceptions import S3UploadFailedError

from app.core.config import Settings, settings

logger = logging.getLogger(__name__)
R2_SETTINGS = (
    "r2_account_id",
    "r2_access_key_id",
    "r2_secret_access_key",
    "r2_bucket_name",
)
COPY_CHUNK_SIZE = 1024 * 1024


class StorageError(RuntimeError):
    pass


class ObjectStorage:
    def __init__(self, config: Settings = settings) -> None:
        missing = [
            name.upper() for name in R2_SETTINGS if not getattr(config, name).strip()
        ]
        if missing:
            raise ValueError(
                f"All Cloudflare R2 settings are required. Missing: {', '.join(missing)}."
            )

        self.provider = "r2"
        self.bucket = config.r2_bucket_name
        self.client = boto3.client(
            "s3",
            endpoint_url=(
                f"https://{config.r2_account_id}.r2.cloudflarestorage.com"
            ),
            aws_access_key_id=config.r2_access_key_id,
            aws_secret_access_key=config.r2_secret_access_key,
            region_name="auto",
            config=Config(s3={"addressing_style": "path"}),
        )

    def usage_bytes(self, user_id: str) -> tuple[int, int]:
        """Count all live bucket objects, including untracked/orphan objects."""
        total = owned = 0
        prefix = f"{user_id}/"
        try:
            for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
                for obj in page.get("Contents", []):
                    size = int(obj["Size"])
                    total += size
                    if obj["Key"].startswith(prefix):
                        owned += size
        except (BotoCoreError, ClientError, KeyError, ValueError) as exc:
            raise StorageError("Could not verify storage capacity.") from exc
        return total, owned

    def make_storage_url(self, key: str) -> str:
        return f"s3://{self.bucket}/{key}"

    def upload_fileobj(
        self,
        fileobj: BinaryIO,
        key: str,
        content_type: str,
    ) -> str:
        try:
            self.client.upload_fileobj(
                fileobj,
                self.bucket,
                key,
                ExtraArgs={"ContentType": content_type},
            )
        except (BotoCoreError, ClientError, S3UploadFailedError) as exc:
            logger.exception("Object-store upload failed")
            raise StorageError("Could not store the uploaded audio.") from exc

        return self.make_storage_url(key)

    def download_fileobj(self, storage_url: str, fileobj: BinaryIO) -> None:
        bucket, key = self._parse_storage_url(storage_url)
        try:
            self.client.download_fileobj(bucket, key, fileobj)
        except (BotoCoreError, ClientError, S3UploadFailedError) as exc:
            logger.exception("Object-store download failed")
            raise StorageError("Could not retrieve the stored audio.") from exc

    def get_object_size(self, storage_url: str) -> int:
        bucket, key = self._parse_storage_url(storage_url)
        try:
            return int(
                self.client.head_object(Bucket=bucket, Key=key)["ContentLength"]
            )
        except (BotoCoreError, ClientError, KeyError, TypeError, ValueError) as exc:
            logger.exception("Could not read object metadata")
            raise StorageError("Could not retrieve the stored audio.") from exc

    def delete_object(self, storage_url: str) -> None:
        bucket, key = self._parse_storage_url(storage_url)
        try:
            self.client.delete_object(Bucket=bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            logger.exception("Object-store cleanup failed")
            raise StorageError("Could not remove the stored audio.") from exc

    def create_presigned_get_url(
        self,
        storage_url: str,
        filename: str,
        disposition: str,
        expires_in: int,
    ) -> str:
        bucket, key = self._parse_storage_url(storage_url)
        if disposition not in {"inline", "attachment"}:
            raise ValueError("Invalid content disposition.")
        safe_filename = Path(filename.replace("\\", "/")).name
        encoded_filename = quote(safe_filename, safe="")
        fallback_filename = re.sub(r"[^A-Za-z0-9._-]", "_", safe_filename)
        content_disposition = (
            f"{disposition}; filename=\"{fallback_filename}\"; "
            f"filename*=UTF-8''{encoded_filename}"
        )

        try:
            return self.client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": bucket,
                    "Key": key,
                    "ResponseContentDisposition": content_disposition,
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            logger.exception("Could not create audio access URL")
            raise StorageError("Could not prepare access to this audio.") from exc

    def download_to_path(self, storage_url: str, path: Path) -> None:
        with path.open("wb") as destination:
            self.download_fileobj(storage_url, destination)

    def _parse_storage_url(self, storage_url: str) -> tuple[str, str]:
        parsed = urlsplit(storage_url)
        key = parsed.path.lstrip("/")

        if (
            parsed.scheme != "s3"
            or parsed.netloc != self.bucket
            or not key
            or ".." in key.split("/")
        ):
            raise ValueError("Invalid object-store reference.")

        return parsed.netloc, key


class LocalStorage:
    provider = "local"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def path_for(self, storage_url: str) -> Path:
        prefix = "local:///"
        if not storage_url.startswith(prefix):
            raise StorageError("The audio reference is not available in local storage.")

        parts = storage_url[len(prefix):].split("/")
        if any(
            part in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9_.-]+", part)
            for part in parts
        ):
            raise StorageError("Invalid local storage reference.")

        try:
            path = self.root.joinpath(*parts).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise StorageError("Could not resolve the stored audio.") from exc
        if not path.is_relative_to(self.root) or path == self.root:
            raise StorageError("Invalid local storage reference.")
        return path

    def upload_fileobj(self, fileobj: BinaryIO, key: str, content_type: str) -> str:
        storage_url = f"local:///{key}"
        path = self.path_for(storage_url)
        temp_path: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as destination:
                temp_path = Path(destination.name)
                shutil.copyfileobj(fileobj, destination, COPY_CHUNK_SIZE)
            temp_path.replace(path)
            temp_path = None
        except OSError as exc:
            logger.exception("Local audio upload failed")
            raise StorageError("Could not store the uploaded audio.") from exc
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.exception("Could not remove temporary audio upload")
        return storage_url

    def download_fileobj(self, storage_url: str, fileobj: BinaryIO) -> None:
        path = self.path_for(storage_url)
        try:
            with path.open("rb") as source:
                shutil.copyfileobj(source, fileobj, COPY_CHUNK_SIZE)
        except OSError as exc:
            logger.exception("Local audio download failed")
            raise StorageError("Could not retrieve the stored audio.") from exc

    def download_to_path(self, storage_url: str, path: Path) -> None:
        try:
            with path.open("wb") as destination:
                self.download_fileobj(storage_url, destination)
        except OSError as exc:
            raise StorageError("Could not retrieve the stored audio.") from exc

    def get_object_size(self, storage_url: str) -> int:
        path = self.path_for(storage_url)
        try:
            return path.stat().st_size
        except OSError as exc:
            raise StorageError("Could not retrieve the stored audio.") from exc

    def delete_object(self, storage_url: str) -> None:
        path = self.path_for(storage_url)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError("Could not remove the stored audio.") from exc


def create_storage(config: Settings) -> ObjectStorage | LocalStorage:
    if config.storage_backend == "r2" or any(
        getattr(config, name).strip() for name in R2_SETTINGS
    ):
        return ObjectStorage(config)
    return LocalStorage(config.local_storage_dir)


object_storage = create_storage(settings)
