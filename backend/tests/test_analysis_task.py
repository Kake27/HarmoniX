import io
import unittest
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from app.core.audio_metadata import AudioMetadata
from app.core.storage import StorageError
from app.models.audio_analysis import AudioAnalysis
from app.models.audio_data import AudioFileData
from app.tasks.analysis import analyse_audio, _separate_streams_via_service


def make_stems_zip(stems: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in stems.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class FakeTaskQuery:
    def __init__(self, db, model) -> None:
        self.db = db
        self.model = model
        self.filters = []

    def filter(self, *criteria):
        self.filters.extend(criteria)
        return self

    def order_by(self, *criteria):
        return self

    def first(self):
        if self.model is AudioFileData:
            return self.db.audio
        if self.model is AudioAnalysis:
            return self.db.analysis
        return None

    def all(self):
        if self.model is AudioFileData:
            return list(self.db.existing_stems)
        return []

    def delete(self, synchronize_session=False):
        if self.model is AudioFileData:
            self.db.deleted_stem_rows.extend(self.db.existing_stems)
            self.db.existing_stems = []
        elif self.model is AudioAnalysis:
            self.db.deleted_stem_analyses = True
        return 0


class FakeTaskSession:
    def __init__(
        self,
        audio: AudioFileData | None,
        analysis: AudioAnalysis | None = None,
        existing_stems: list[AudioFileData] | None = None,
    ) -> None:
        self.audio = audio
        self.analysis = analysis
        self.existing_stems = list(existing_stems or [])
        self.added = []
        self.deleted_stem_rows = []
        self.deleted_stem_analyses = False
        self.commit_calls = 0
        self.fail_on_final_commit = False
        self.rolled_back = False
        self.closed = False

    def query(self, model):
        return FakeTaskQuery(self, model)

    def add(self, obj) -> None:
        if isinstance(obj, AudioAnalysis) and self.analysis is None:
            self.analysis = obj
        self.added.append(obj)

    def commit(self) -> None:
        self.commit_calls += 1
        if self.fail_on_final_commit and self.commit_calls >= 2:
            raise RuntimeError("database commit error")

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


class FakeResponse:
    def __init__(self, status_code: int, *, json_data=None, content=b"", text="", headers=None) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.text = text
        self.headers = httpx.Headers(headers or {})

    def json(self):
        return self._json_data


class AnalysisTaskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user_id = uuid.uuid4()
        self.audio = AudioFileData(
            id=uuid.uuid4(),
            user_id=self.user_id,
            original_filename="song.mp3",
            storage_url=f"s3://audio/{self.user_id}/audio/song.mp3",
            file_format="mp3",
            file_size_bytes=4096,
            duration=180.0,
            sample_rate=44100,
            channels=2,
            status="UPLOADED",
            created_at=datetime.now(timezone.utc),
        )
        self.analysis = AudioAnalysis(
            audio_id=self.audio.id,
            status="QUEUED",
            analysis_version="1",
        )

    def _local_analysis_result(self):
        return {
            "duration_seconds": 180.0,
            "sample_rate": 22050,
            "results": {
                "bpm": {"status": "success", "data": {"bpm": 124.0}, "error": None},
                "musical_key": {
                    "status": "success",
                    "data": {"key": "A", "mode": "minor"},
                    "error": None,
                },
            },
        }

    def test_oversize_stems_refused_before_any_object_write(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp3"
            source.write_bytes(b"source")
            archive = make_stems_zip({"vocals.flac": b"1234", "drums.flac": b"5678"})
            with (
                patch("app.tasks.analysis.httpx.Client") as client,
                patch("app.tasks.analysis.object_storage.upload_fileobj") as upload,
            ):
                client.return_value.__enter__.return_value.post.return_value = FakeResponse(200, content=archive)
                result, stems = _separate_streams_via_service(source, self.user_id, 7)
                self.assertEqual(result["error"], "Storage full")
                self.assertEqual(stems, [])
                upload.assert_not_called()

    def test_storage_download_failure_marks_analysis_failed(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=StorageError("private bucket details"),
            ),
            patch("app.tasks.analysis.logger.exception"),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "FAILED")
        self.assertEqual(self.analysis.status, "FAILED")
        self.assertEqual(
            self.analysis.error_message,
            "Could not retrieve the stored audio.",
        )
        self.assertTrue(db.closed)

    def test_analysis_value_error_is_persisted_as_failure(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                side_effect=ValueError("Audio must be at least 1 second long."),
            ),
            patch(
                "app.tasks.analysis._fetch_chords_from_service",
                return_value={"status": "failed", "data": None, "error": "Unavailable."},
            ),
            patch(
                "app.tasks.analysis._separate_streams_via_service",
                return_value=(
                    {"status": "failed", "data": None, "error": "Unavailable."},
                    [],
                ),
            ),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "FAILED")
        self.assertEqual(
            self.analysis.error_message,
            "Audio must be at least 1 second long.",
        )
        self.assertTrue(db.closed)

    def test_unexpected_analysis_error_is_sanitized_and_persisted(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                side_effect=RuntimeError("secret filesystem path"),
            ),
            patch(
                "app.tasks.analysis._fetch_chords_from_service",
                return_value={"status": "failed", "data": None, "error": "Unavailable."},
            ),
            patch(
                "app.tasks.analysis._separate_streams_via_service",
                return_value=(
                    {"status": "failed", "data": None, "error": "Unavailable."},
                    [],
                ),
            ),
            patch("app.tasks.analysis.logger.exception"),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "FAILED")
        self.assertEqual(
            self.analysis.error_message,
            "Could not decode or analyse this audio file.",
        )
        self.assertNotIn("secret filesystem path", self.analysis.error_message)
        self.assertTrue(db.closed)

    def test_no_successful_analyzers_persists_failed_results(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)
        failed_results = {
            "bpm": {"status": "failed", "data": None, "error": "no rhythm"},
            "musical_key": {
                "status": "failed",
                "data": None,
                "error": "no tonal signal",
            },
        }
        local_result = {
            **self._local_analysis_result(),
            "results": failed_results,
        }

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch("app.tasks.analysis.run_analysis", return_value=local_result),
            patch(
                "app.tasks.analysis._fetch_chords_from_service",
                return_value={"status": "failed", "data": None, "error": "Unavailable."},
            ),
            patch(
                "app.tasks.analysis._separate_streams_via_service",
                return_value=(
                    {"status": "failed", "data": None, "error": "Unavailable."},
                    [],
                ),
            ),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "FAILED")
        self.assertEqual(self.analysis.status, "FAILED")
        self.assertEqual(
            self.analysis.error_message,
            "No analyzer could produce a valid result.",
        )
        self.assertEqual(self.analysis.results["bpm"], failed_results["bpm"])
        self.assertEqual(self.analysis.results["musical_key"], failed_results["musical_key"])
        self.assertTrue(db.closed)

    def test_analyse_audio_runs_local_chords_and_stems_and_persists_children(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)
        stems_zip = make_stems_zip(
            {
                "vocals.flac": b"vocals-bytes",
                "drums.flac": b"drums-bytes",
                "bass.flac": b"bass-bytes",
                "other.flac": b"other-bytes",
            }
        )
        uploaded_keys: list[str] = []

        def fake_upload(fileobj, key: str, content_type: str) -> str:
            uploaded_keys.append(key)
            self.assertEqual(content_type, "audio/flac")
            self.assertGreater(len(fileobj.read()), 0)
            return f"s3://audio/{key}"

        def fake_post(client, url: str, **kwargs):
            if url.endswith("/predict_chords"):
                return FakeResponse(200, json_data={"status": "success", "data": {"chords": [{"chord": "Am"}]}})
            if url.endswith("/separate"):
                return FakeResponse(200, content=stems_zip)
            raise AssertionError(f"Unexpected URL: {url}")

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                return_value=self._local_analysis_result(),
            ),
            patch("app.tasks.analysis.object_storage.upload_fileobj", side_effect=fake_upload),
            patch(
                "app.tasks.analysis.extract_audio_metadata",
                return_value=AudioMetadata(duration=180.0, sample_rate=44100, channels=2),
            ),
            patch.object(httpx.Client, "post", fake_post),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "COMPLETED")
        self.assertEqual(self.analysis.status, "COMPLETED")
        self.assertEqual(self.analysis.bpm, 124.0)
        self.assertEqual(self.analysis.musical_key, "A")
        self.assertEqual(self.analysis.mode, "minor")
        self.assertEqual(self.analysis.results["chords"]["status"], "success")
        self.assertEqual(self.analysis.results["stems"]["status"], "success")
        self.assertEqual(self.analysis.results["stems"]["data"]["model"], "demucs:htdemucs")
        self.assertEqual(len(uploaded_keys), 4)

        stem_rows = [obj for obj in db.added if isinstance(obj, AudioFileData)]
        self.assertEqual(
            [row.original_filename for row in stem_rows],
            ["vocals.flac", "drums.flac", "bass.flac", "other.flac"],
        )
        for row in stem_rows:
            self.assertEqual(row.parent_audio_id, self.audio.id)
            self.assertEqual(row.user_id, self.user_id)
            self.assertEqual(row.file_format, "flac")
            self.assertEqual(row.status, "STEM")
        self.assertTrue(db.closed)

    def test_stem_request_only_runs_missing_stem_analyzer(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)
        self.analysis.results = {
            "bpm": {"status": "success", "data": {"bpm": 124.0}, "error": None},
            "musical_key": {
                "status": "success",
                "data": {"key": "A", "mode": "minor"},
                "error": None,
            },
            "chords": {"status": "success", "data": {"chords": []}, "error": None},
        }
        uploaded_stems = [
            {
                "id": uuid.uuid4(),
                "name": "vocals",
                "original_filename": "vocals.flac",
                "storage_url": f"s3://audio/{self.user_id}/vocals.flac",
                "file_format": "flac",
                "file_size_bytes": 100,
                "duration": 180.0,
                "sample_rate": 44100,
                "channels": 2,
            }
        ]
        stem_result = {
            "status": "success",
            "data": {"model": "demucs:htdemucs", "stems": []},
            "error": None,
        }

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis._separate_streams_via_service",
                return_value=(stem_result, uploaded_stems),
            ) as separate,
            patch("app.tasks.analysis.run_analysis") as run_analysis,
            patch("app.tasks.analysis._fetch_chords_from_service") as fetch_chords,
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id), "stems")

        self.assertEqual(outcome["status"], "COMPLETED")
        self.assertEqual(self.analysis.results["bpm"]["data"]["bpm"], 124.0)
        self.assertEqual(self.analysis.results["musical_key"]["data"]["key"], "A")
        self.assertEqual(self.analysis.results["chords"]["status"], "success")
        self.assertEqual(self.analysis.results["stems"], stem_result)
        separate.assert_called_once()
        run_analysis.assert_not_called()
        fetch_chords.assert_not_called()
        self.assertTrue(db.closed)

    def test_stem_request_skips_successful_existing_stems(self) -> None:
        existing_stem = AudioFileData(
            id=uuid.uuid4(),
            user_id=self.user_id,
            parent_audio_id=self.audio.id,
            original_filename="vocals.flac",
            storage_url=f"s3://audio/{self.user_id}/vocals.flac",
            file_format="flac",
            file_size_bytes=100,
            status="STEM",
        )
        db = FakeTaskSession(
            self.audio,
            self.analysis,
            existing_stems=[existing_stem],
        )
        self.analysis.results = {
            "bpm": {"status": "success", "data": {"bpm": 124.0}, "error": None},
            "stems": {"status": "success", "data": {"stems": []}, "error": None},
        }

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch("app.tasks.analysis.object_storage.download_to_path") as download,
            patch("app.tasks.analysis._separate_streams_via_service") as separate,
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id), "stems")

        self.assertEqual(outcome["skipped"], "stems")
        self.assertEqual(outcome["status"], "COMPLETED")
        download.assert_not_called()
        separate.assert_not_called()
        self.assertEqual(self.analysis.status, "COMPLETED")
        self.assertTrue(db.closed)

    def test_stem_separation_failure_marks_partial_without_losing_other_results(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)

        def fake_post(client, url: str, **kwargs):
            if url.endswith("/predict_chords"):
                return FakeResponse(200, json_data={"status": "success", "data": {"chords": []}})
            if url.endswith("/separate"):
                return FakeResponse(500, text="stem separator crashed")
            raise AssertionError(f"Unexpected URL: {url}")

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                return_value=self._local_analysis_result(),
            ),
            patch("app.tasks.analysis.object_storage.upload_fileobj") as upload,
            patch.object(httpx.Client, "post", fake_post),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "PARTIAL")
        self.assertEqual(self.analysis.status, "PARTIAL")
        self.assertEqual(self.analysis.bpm, 124.0)
        self.assertEqual(self.analysis.results["chords"]["status"], "success")
        self.assertEqual(self.analysis.results["stems"]["status"], "failed")
        self.assertIn("HTTP 500", self.analysis.results["stems"]["error"])
        upload.assert_not_called()
        self.assertEqual([obj for obj in db.added if isinstance(obj, AudioFileData)], [])

    def test_reanalysis_replaces_old_stems_and_deletes_old_storage_objects(self) -> None:
        old_stem = AudioFileData(
            id=uuid.uuid4(),
            user_id=self.user_id,
            parent_audio_id=self.audio.id,
            original_filename="vocals.flac",
            storage_url=f"s3://audio/{self.user_id}/audio/old-vocals.flac",
            file_format="flac",
            file_size_bytes=512,
            status="STEM",
        )
        db = FakeTaskSession(self.audio, self.analysis, existing_stems=[old_stem])
        stems_zip = make_stems_zip({"vocals.flac": b"new-vocals"})

        def fake_post(client, url: str, **kwargs):
            if url.endswith("/predict_chords"):
                return FakeResponse(200, json_data={"status": "success", "data": {"chords": []}})
            return FakeResponse(200, content=stems_zip, headers={"X-Harmonix-Stem-Model": "demucs:htdemucs"})

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                return_value=self._local_analysis_result(),
            ),
            patch(
                "app.tasks.analysis.object_storage.upload_fileobj",
                side_effect=lambda _f, key, _ct: f"s3://audio/{key}",
            ),
            patch(
                "app.tasks.analysis.object_storage.delete_object",
            ) as delete_object,
            patch(
                "app.tasks.analysis.extract_audio_metadata",
                return_value=AudioMetadata(duration=180.0, sample_rate=44100, channels=2),
            ),
            patch.object(httpx.Client, "post", fake_post),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "COMPLETED")
        self.assertEqual(self.analysis.results["stems"]["data"]["model"], "demucs:htdemucs")
        self.assertEqual(len(db.deleted_stem_rows), 1)
        self.assertTrue(db.deleted_stem_analyses)
        delete_object.assert_called_once_with(old_stem.storage_url)

    def test_upload_cleanup_on_partial_r2_failure(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)
        stems_zip = make_stems_zip(
            {"vocals.flac": b"vocals", "drums.flac": b"drums"}
        )
        upload_calls = 0

        def fake_upload(_f, key: str, _ct: str) -> str:
            nonlocal upload_calls
            upload_calls += 1
            if upload_calls == 2:
                raise StorageError("R2 write failed")
            return f"s3://audio/{key}"

        def fake_post(client, url: str, **kwargs):
            if url.endswith("/predict_chords"):
                return FakeResponse(200, json_data={"status": "success", "data": {"chords": []}})
            return FakeResponse(200, content=stems_zip)

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                return_value=self._local_analysis_result(),
            ),
            patch("app.tasks.analysis.object_storage.upload_fileobj", side_effect=fake_upload),
            patch("app.tasks.analysis.object_storage.delete_object") as delete_object,
            patch(
                "app.tasks.analysis.extract_audio_metadata",
                return_value=AudioMetadata(duration=180.0, sample_rate=44100, channels=2),
            ),
            patch.object(httpx.Client, "post", fake_post),
        ):
            outcome = analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertEqual(outcome["status"], "PARTIAL")
        self.assertEqual(self.analysis.results["stems"]["status"], "failed")
        delete_object.assert_called_once()

    def test_db_commit_failure_cleans_up_newly_uploaded_stems(self) -> None:
        db = FakeTaskSession(self.audio, self.analysis)
        db.fail_on_final_commit = True
        stems_zip = make_stems_zip({"vocals.flac": b"vocals"})

        def fake_post(client, url: str, **kwargs):
            if url.endswith("/predict_chords"):
                return FakeResponse(200, json_data={"status": "success", "data": {"chords": []}})
            return FakeResponse(200, content=stems_zip)

        with (
            patch("app.tasks.analysis.SessionLocal", return_value=db),
            patch(
                "app.tasks.analysis.object_storage.download_to_path",
                side_effect=lambda _url, path: path.write_bytes(b"original-audio"),
            ),
            patch(
                "app.tasks.analysis.run_analysis",
                return_value=self._local_analysis_result(),
            ),
            patch(
                "app.tasks.analysis.object_storage.upload_fileobj",
                side_effect=lambda _f, key, _ct: f"s3://audio/{key}",
            ),
            patch("app.tasks.analysis.object_storage.delete_object") as delete_object,
            patch(
                "app.tasks.analysis.extract_audio_metadata",
                return_value=AudioMetadata(duration=180.0, sample_rate=44100, channels=2),
            ),
            patch.object(httpx.Client, "post", fake_post),
        ):
            with self.assertRaises(RuntimeError):
                analyse_audio(str(self.audio.id), str(self.user_id))

        self.assertTrue(db.rolled_back)
        delete_object.assert_called_once()


if __name__ == "__main__":
    unittest.main()
