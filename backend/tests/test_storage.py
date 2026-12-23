import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from unittest.mock import patch

from botocore.exceptions import ClientError

from app.core.config import Settings
from app.core.storage import LocalStorage, ObjectStorage, StorageError, create_storage


def make_settings(**overrides) -> Settings:
    values = {
        "database_url": "postgresql+psycopg://user:password@localhost/database",
        "supabase_url": "https://example.supabase.co",
        "supabase_publishable_key": "test-key",
        "r2_account_id": "account",
        "r2_access_key_id": "access",
        "r2_secret_access_key": "secret",
        "r2_bucket_name": "harmonix-audio",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class LocalStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "audio_data"
        self.storage = LocalStorage(self.root)

    def test_upload_can_be_read_and_deleted_by_another_instance(self) -> None:
        key = "user/audio/track.wav"
        storage_url = self.storage.upload_fileobj(io.BytesIO(b"audio"), key, "audio/wav")
        self.assertEqual(storage_url, f"local:///{key}")
        worker_storage = LocalStorage(self.root)
        self.assertEqual(worker_storage.get_object_size(storage_url), 5)
        download = Path(self.directory.name) / "track.wav"
        worker_storage.download_to_path(storage_url, download)
        self.assertEqual(download.read_bytes(), b"audio")
        worker_storage.delete_object(storage_url)
        self.storage.delete_object(storage_url)
        with self.assertRaises(StorageError):
            self.storage.get_object_size(storage_url)

    def test_invalid_references_are_rejected(self) -> None:
        for storage_url in (
            "s3://bucket/track.wav",
            "local://localhost/track.wav",
            "local:////track.wav",
            "local:///user/../track.wav",
            "local:///user/%2e%2e/track.wav",
            "local:///C:/track.wav",
            "local:///user\\track.wav",
        ):
            with self.subTest(storage_url=storage_url), self.assertRaises(StorageError):
                self.storage.path_for(storage_url)

    def test_failed_upload_cleans_up_and_preserves_existing_file(self) -> None:
        key = "user/audio/track.wav"
        original = self.storage.upload_fileobj(io.BytesIO(b"old"), key, "audio/wav")

        def interrupt_copy(_source, destination, _chunk_size):
            destination.write(b"partial")
            raise OSError("write interrupted")

        with patch("app.core.storage.shutil.copyfileobj", side_effect=interrupt_copy):
            with self.assertLogs("app.core.storage", level="ERROR"):
                with self.assertRaises(StorageError):
                    self.storage.upload_fileobj(io.BytesIO(b"new"), key, "audio/wav")

        self.assertEqual(self.storage.path_for(original).read_bytes(), b"old")
        self.assertEqual(
            [path for path in self.root.rglob("*") if path.is_file()],
            [self.root / key],
        )


class ObjectStorageTests(unittest.TestCase):
    @patch("app.core.storage.boto3.client")
    def test_usage_counts_all_pages_and_orphans(self, client_factory):
        storage = ObjectStorage(make_settings())
        paginator = client_factory.return_value.get_paginator.return_value
        paginator.paginate.return_value = [
            {"Contents": [{"Key": "user/audio/song.flac", "Size": 10}]},
            {"Contents": [{"Key": "user/audio/orphan.flac", "Size": 20},
                          {"Key": "other/audio/stem.flac", "Size": 30}]},
            {},
        ]
        self.assertEqual(storage.usage_bytes("user"), (60, 30))


    @patch("app.core.storage.boto3.client")
    def test_no_r2_credentials_selects_local_storage(self, client_factory) -> None:
        with patch.dict(os.environ, {}, clear=True):
            config = Settings(
                _env_file=None,
                database_url="postgresql+psycopg://user:password@localhost/database",
                supabase_url="https://example.supabase.co",
                supabase_publishable_key="test-key",
            )
            self.assertIsInstance(create_storage(config), LocalStorage)
            client_factory.assert_not_called()

            with self.assertRaisesRegex(ValueError, "R2_ACCOUNT_ID"):
                create_storage(config.model_copy(update={"storage_backend": "r2"}))

    @patch("app.core.storage.boto3.client")
    def test_uses_r2_when_all_r2_settings_are_present(self, client_factory) -> None:
        storage = create_storage(
            make_settings(
                r2_account_id="account",
                r2_access_key_id="access",
                r2_secret_access_key="secret",
                r2_bucket_name="audio",
            )
        )

        self.assertEqual(storage.provider, "r2")
        self.assertEqual(storage.bucket, "audio")
        self.assertEqual(
            client_factory.call_args.kwargs["endpoint_url"],
            "https://account.r2.cloudflarestorage.com",
        )

    def test_requires_all_r2_settings(self) -> None:
        with self.assertRaisesRegex(ValueError, "All Cloudflare R2 settings"):
            create_storage(
                make_settings(
                    r2_account_id="",
                )
            )

    @patch("app.core.storage.boto3.client")
    def test_storage_url_is_a_stable_bucket_and_key_reference(
        self, client_factory
    ) -> None:
        storage = ObjectStorage(make_settings())
        client_factory.assert_called_once()

        self.assertEqual(
            storage.make_storage_url("users/user-id/audio/audio-id.wav"),
            "s3://harmonix-audio/users/user-id/audio/audio-id.wav",
        )
        self.assertEqual(
            storage._parse_storage_url(
                "s3://harmonix-audio/users/user-id/audio/audio-id.wav"
            ),
            ("harmonix-audio", "users/user-id/audio/audio-id.wav"),
        )

    @patch("app.core.storage.boto3.client")
    def test_rejects_storage_references_for_other_buckets(
        self, client_factory
    ) -> None:
        storage = ObjectStorage(make_settings())
        client_factory.assert_called_once()

        with self.assertRaises(ValueError):
            storage._parse_storage_url("s3://other-bucket/audio.wav")

    @patch("app.core.storage.boto3.client")
    def test_rejects_empty_and_path_traversing_storage_references(
        self, client_factory
    ) -> None:
        storage = ObjectStorage(make_settings())
        client_factory.assert_called_once()
        for storage_url in (
            "s3://harmonix-audio/",
            "s3://harmonix-audio/../private.wav",
            "https://harmonix-audio/track.wav",
        ):
            with self.subTest(storage_url=storage_url):
                with self.assertRaises(ValueError):
                    storage._parse_storage_url(storage_url)

    @patch("app.core.storage.boto3.client")
    def test_upload_passes_content_type_and_returns_object_reference(
        self, client_factory
    ) -> None:
        client = Mock()
        client_factory.return_value = client
        storage = ObjectStorage(make_settings())

        result = storage.upload_fileobj(
            io.BytesIO(b"audio"),
            "users/user/track.wav",
            "audio/wav",
        )

        self.assertEqual(
            result,
            "s3://harmonix-audio/users/user/track.wav",
        )
        client.upload_fileobj.assert_called_once_with(
            unittest.mock.ANY,
            "harmonix-audio",
            "users/user/track.wav",
            ExtraArgs={"ContentType": "audio/wav"},
        )

    @patch("app.core.storage.boto3.client")
    def test_upload_failure_is_mapped_to_storage_error(self, client_factory) -> None:
        client = Mock()
        client.upload_fileobj.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}},
            "PutObject",
        )
        client_factory.return_value = client
        storage = ObjectStorage(make_settings())

        with self.assertRaisesRegex(StorageError, "Could not store"):
            storage.upload_fileobj(io.BytesIO(b"audio"), "track.wav", "audio/wav")

    @patch("app.core.storage.boto3.client")
    def test_download_writes_to_file_and_maps_storage_failure(
        self, client_factory
    ) -> None:
        client = Mock()
        client.download_fileobj.side_effect = (
            lambda *args: args[-1].write(b"audio")
        )
        client_factory.return_value = client
        storage = ObjectStorage(make_settings())

        destination = io.BytesIO()
        storage.download_fileobj(
            "s3://harmonix-audio/users/user/track.wav",
            destination,
        )
        self.assertEqual(destination.getvalue(), b"audio")

        client.download_fileobj.side_effect = ClientError(
            {"Error": {"Code": "NoSuchKey", "Message": "missing"}},
            "GetObject",
        )
        with self.assertRaisesRegex(StorageError, "Could not retrieve"):
            storage.download_fileobj(
                "s3://harmonix-audio/users/user/track.wav",
                io.BytesIO(),
            )

    @patch("app.core.storage.boto3.client")
    def test_object_size_malformed_metadata_and_delete_errors_are_mapped(
        self, client_factory
    ) -> None:
        client = Mock()
        client.head_object.return_value = {}
        client_factory.return_value = client
        storage = ObjectStorage(make_settings())

        with self.assertRaisesRegex(StorageError, "Could not retrieve"):
            storage.get_object_size(
                "s3://harmonix-audio/users/user/track.wav"
            )

        client.delete_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}},
            "DeleteObject",
        )
        with self.assertRaisesRegex(StorageError, "Could not remove"):
            storage.delete_object(
                "s3://harmonix-audio/users/user/track.wav"
            )

    @patch("app.core.storage.boto3.client")
    def test_reads_object_size_from_storage_metadata(self, client_factory) -> None:
        s3_client = Mock()
        s3_client.head_object.return_value = {"ContentLength": 1234}
        client_factory.return_value = s3_client
        storage = ObjectStorage(make_settings())

        size = storage.get_object_size("s3://harmonix-audio/users/user/track.wav")

        self.assertEqual(size, 1234)
        s3_client.head_object.assert_called_once_with(
            Bucket="harmonix-audio",
            Key="users/user/track.wav",
        )

    @patch("app.core.storage.boto3.client")
    def test_generates_short_lived_url_with_requested_disposition(
        self, client_factory
    ) -> None:
        s3_client = Mock()
        s3_client.generate_presigned_url.return_value = "https://signed.example/audio"
        client_factory.return_value = s3_client
        storage = ObjectStorage(
            make_settings(
                r2_account_id="account",
                r2_access_key_id="access",
                r2_secret_access_key="secret",
                r2_bucket_name="harmonix-audio",
            )
        )

        url = storage.create_presigned_get_url(
            "s3://harmonix-audio/users/user/audio/track.wav",
            "track name.wav",
            "attachment",
            900,
        )

        self.assertEqual(url, "https://signed.example/audio")
        args, kwargs = s3_client.generate_presigned_url.call_args
        self.assertEqual(args[0], "get_object")
        self.assertEqual(kwargs["Params"]["Bucket"], "harmonix-audio")
        self.assertEqual(kwargs["Params"]["Key"], "users/user/audio/track.wav")
        disposition = kwargs["Params"]["ResponseContentDisposition"]
        self.assertIn("attachment", disposition)
        self.assertIn("filename*=UTF-8''track%20name.wav", disposition)
        self.assertEqual(kwargs["ExpiresIn"], 900)

    def test_rejects_invalid_presigned_url_disposition(self) -> None:
        storage = ObjectStorage(
            make_settings(
                r2_account_id="account",
                r2_access_key_id="access",
                r2_secret_access_key="secret",
                r2_bucket_name="harmonix-audio",
            )
        )

        with self.assertRaisesRegex(ValueError, "content disposition"):
            storage.create_presigned_get_url(
                "s3://harmonix-audio/users/user/audio/track.wav",
                "track.wav",
                "form-data",
                900,
            )

    @patch("app.core.storage.boto3.client")
    def test_presign_failure_is_mapped_to_storage_error(self, client_factory) -> None:
        client = Mock()
        client.generate_presigned_url.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "denied"}},
            "GetObject",
        )
        client_factory.return_value = client
        storage = ObjectStorage(make_settings())

        with self.assertRaisesRegex(StorageError, "Could not prepare access"):
            storage.create_presigned_get_url(
                "s3://harmonix-audio/users/user/track.wav",
                "track.wav",
                "inline",
                900,
            )


if __name__ == "__main__":
    unittest.main()
