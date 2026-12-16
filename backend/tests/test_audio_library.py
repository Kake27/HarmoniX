import io
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException, Response
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.api.audio import (
    _normalize_analysis_status,
    get_audio,
    get_audio_access_url,
    list_audio,
)
from app.core.auth import get_current_user
from app.core.storage import LocalStorage, ObjectStorage, StorageError
from app.main import app
from app.models.audio_analysis import AudioAnalysis
from app.models.audio_data import AudioFileData
from app.models.user import User


def make_audio(user_id: uuid.UUID) -> AudioFileData:
    return AudioFileData(
        id=uuid.uuid4(),
        user_id=user_id,
        original_filename="track.wav",
        storage_url="s3://audio/user/track.wav",
        file_format="wav",
        file_size_bytes=2048,
        duration=20.0,
        sample_rate=44100,
        channels=2,
        status="UPLOADED",
        created_at=datetime.now(timezone.utc),
    )


class FakeQuery:
    def __init__(self, *, first=None, all=None, scalar=None, subquery=None) -> None:
        self.first_value = first
        self.all_value = all or []
        self.scalar_value = scalar
        self.subquery_value = subquery
        self.filters = []

    def filter(self, *criteria):
        self.filters.extend(criteria)
        return self

    def order_by(self, *criteria):
        return self

    def offset(self, value):
        return self

    def limit(self, value):
        return self

    def first(self):
        return self.first_value

    def all(self):
        return self.all_value

    def scalar(self):
        return self.scalar_value

    def subquery(self):
        return self.subquery_value


class RankedColumns:
    analysis_rank = object()


class RankedSubquery:
    c = RankedColumns()


class LibraryDatabase:
    def __init__(self, audio: AudioFileData, analysis=None) -> None:
        self.audio = audio
        self.analysis = analysis
        self.queries = []

    def query(self, *entities):
        index = len(self.queries)
        if index == 0:
            query = FakeQuery(scalar=1)
        elif index == 1:
            query = FakeQuery(all=[self.audio])
        elif index == 2:
            query = FakeQuery(subquery=RankedSubquery())
        else:
            query = FakeQuery(
                all=(
                    [
                        SimpleNamespace(
                            audio_id=self.audio.id,
                            analysis_status=self.analysis.status,
                            bpm=self.analysis.bpm,
                            musical_key=self.analysis.musical_key,
                            mode=self.analysis.mode,
                        )
                    ]
                    if self.analysis is not None
                    else []
                )
            )
        self.queries.append(query)
        return query


class DetailDatabase:
    def __init__(self, audio: AudioFileData | None, analysis=None, stems=None) -> None:
        self.audio = audio
        self.analysis = analysis
        self.stems = list(stems or [])
        self.queries = []

    def query(self, model):
        if model is AudioFileData:
            audio_queries = [q for q in self.queries if q.model is AudioFileData]
            if not audio_queries:
                query = FakeQuery(first=self.audio)
            else:
                query = FakeQuery(all=self.stems)
        else:
            query = FakeQuery(first=self.analysis)
        query.model = model
        self.queries.append(query)
        return query


class AnalysisDatabase:
    def __init__(self, audio: AudioFileData) -> None:
        self.audio = audio
        self.analyses = []

    def query(self, model):
        if model is AudioFileData:
            return FakeQuery(first=self.audio)
        return FakeQuery(first=None)

    def add(self, analysis) -> None:
        self.analyses.append(analysis)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass


class EmptyLibraryDatabase:
    def __init__(self) -> None:
        self.queries = []

    def query(self, *_entities):
        query = FakeQuery(
            scalar=0 if not self.queries else None,
            all=[],
        )
        self.queries.append(query)
        return query


class LocalMediaApiTests(unittest.TestCase):
    def test_signed_url_serves_ranges_and_attachment_with_no_bearer_token(self) -> None:
        user = User(id=uuid.uuid4(), email="listener@example.com")
        audio = make_audio(user.id)
        with tempfile.TemporaryDirectory() as directory, TestClient(app) as client:
            storage = LocalStorage(Path(directory))
            audio.storage_url = storage.upload_fileobj(
                io.BytesIO(b"audio"), f"{user.id}/audio/{audio.id}.wav", "audio/wav"
            )
            api_path = f"/api/v1/audio/{audio.id}"
            app.dependency_overrides[get_db] = lambda: DetailDatabase(audio)
            app.dependency_overrides[get_current_user] = lambda: user
            self.addCleanup(app.dependency_overrides.pop, get_db, None)
            self.addCleanup(app.dependency_overrides.pop, get_current_user, None)

            with patch("app.api.audio.object_storage", storage):
                inline_response = client.get(f"{api_path}/access-url")
                self.assertEqual(inline_response.status_code, 200)
                self.assertEqual(inline_response.json()["expires_in"], 900)
                inline = inline_response.json()["url"]
                attachment = client.get(
                    f"{api_path}/access-url", params={"disposition": "attachment"}
                ).json()["url"]
                app.dependency_overrides.pop(get_current_user)

                response = client.get(inline, headers={"Range": "bytes=1-2"})
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response.content, b"ud")
                self.assertTrue(response.headers["content-disposition"].startswith("inline"))
                self.assertEqual(response.headers["cache-control"], "private, no-store")

                response = client.get(attachment)
                self.assertEqual(response.content, b"audio")
                self.assertEqual(
                    response.headers["content-disposition"],
                    'attachment; filename="track.wav"',
                )
                tampered_disposition = inline.replace("disposition=inline", "disposition=attachment")
                tampered_id = inline.replace(str(audio.id), str(uuid.uuid4()))
                self.assertEqual(client.get(tampered_disposition).status_code, 403)
                self.assertEqual(client.get(tampered_id).status_code, 403)

                with patch("app.api.audio.time", SimpleNamespace(time=lambda: 10**12)):
                    self.assertEqual(client.get(inline).status_code, 403)

                storage.delete_object(audio.storage_url)
                self.assertEqual(client.get(inline).status_code, 404)


class AudioLibraryApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.user = User(id=uuid.uuid4(), email="listener@example.com")

    def test_library_returns_latest_summary_without_storage_reference(self) -> None:
        audio = make_audio(self.user.id)
        analysis = SimpleNamespace(
            status="PARTIAL",
            bpm=120.5,
            musical_key="C",
            mode="major",
        )
        db = LibraryDatabase(audio, analysis)

        response = list_audio(self.user, db, limit=20, offset=0)

        self.assertEqual(response.total, 1)
        self.assertEqual(response.items[0].analysis_status, "PARTIAL")
        self.assertEqual(response.items[0].bpm, 120.5)
        self.assertEqual(response.items[0].musical_key, "C")
        self.assertNotIn("storage_url", response.items[0].model_dump())
        self.assertEqual(len(db.queries), 4)
        self.assertTrue(
            any(
                getattr(criterion.left, "name", None) == "parent_audio_id"
                for criterion in db.queries[1].filters
            )
        )

    def test_detail_returns_ordered_stems_without_storage_url(self) -> None:
        audio = make_audio(self.user.id)
        bass = AudioFileData(
            id=uuid.uuid4(),
            user_id=self.user.id,
            parent_audio_id=audio.id,
            original_filename="bass.flac",
            storage_url="s3://audio/user/bass.flac",
            file_format="flac",
            file_size_bytes=1024,
            duration=20.0,
            sample_rate=44100,
            channels=2,
            status="STEM",
        )
        vocals = AudioFileData(
            id=uuid.uuid4(),
            user_id=self.user.id,
            parent_audio_id=audio.id,
            original_filename="vocals.flac",
            storage_url="s3://audio/user/vocals.flac",
            file_format="flac",
            file_size_bytes=1024,
            duration=20.0,
            sample_rate=44100,
            channels=2,
            status="STEM",
        )

        response = get_audio(audio.id, self.user, DetailDatabase(audio, stems=[bass, vocals]))

        self.assertEqual([stem.name for stem in response.stems], ["vocals", "bass"])
        self.assertNotIn("storage_url", response.stems[0].model_dump())

    def test_detail_returns_analysis_results_for_owned_audio(self) -> None:
        audio = make_audio(self.user.id)
        analysis = AudioAnalysis(
            audio_id=audio.id,
            status="PARTIAL",
            analysis_version="1",
            bpm=120.5,
            musical_key="C",
            mode="major",
            error_message=None,
            results={
                "bpm": {"status": "success", "data": {"bpm": 120.5}, "error": None},
                "musical_key": {
                    "status": "failed",
                    "data": None,
                    "error": "Insufficient tonal information.",
                },
            },
            created_at=datetime.now(timezone.utc),
        )

        response = get_audio(audio.id, self.user, DetailDatabase(audio, analysis))

        self.assertEqual(response.analysis_status, "PARTIAL")
        self.assertEqual(
            response.analysis.results["musical_key"].status,
            "failed",
        )
        self.assertEqual(response.analysis.results["bpm"].data["bpm"], 120.5)
        self.assertNotIn("storage_url", response.model_dump())

    def test_detail_hides_audio_owned_by_another_user(self) -> None:
        other_user_audio = make_audio(uuid.uuid4())
        db = DetailDatabase(None)

        with self.assertRaises(HTTPException) as raised:
            get_audio(other_user_audio.id, self.user, db)

        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(len(db.queries), 1)
        self.assertEqual(len(db.queries[0].filters), 2)
        self.assertTrue(
            any(
                criterion.left.name == "user_id"
                and criterion.left.table.name == "audio_files"
                and criterion.right.value == self.user.id
                for criterion in db.queries[0].filters
            )
        )

    def test_unanalysed_audio_is_reported_as_pending(self) -> None:
        audio = make_audio(self.user.id)

        response = get_audio(audio.id, self.user, DetailDatabase(audio))

        self.assertEqual(response.analysis_status, "PENDING")
        self.assertIsNone(response.analysis)

    @patch("app.api.audio.object_storage", spec=ObjectStorage)
    def test_access_url_is_created_only_for_owned_audio(self, storage) -> None:
        audio = make_audio(self.user.id)
        create_presigned_url = storage.create_presigned_get_url
        create_presigned_url.return_value = "https://signed.example/audio"
        response_headers = Response()

        response = get_audio_access_url(
            audio.id,
            self.user,
            DetailDatabase(audio),
            response_headers,
            disposition="inline",
        )

        self.assertEqual(response.url, "https://signed.example/audio")
        self.assertEqual(response.expires_in, 900)
        self.assertEqual(response_headers.headers["Cache-Control"], "no-store")
        create_presigned_url.assert_called_once_with(
            audio.storage_url,
            audio.original_filename,
            "inline",
            900,
        )

    @patch("app.api.audio.object_storage", spec=ObjectStorage)
    def test_access_url_hides_audio_owned_by_another_user(self, storage) -> None:
        db = DetailDatabase(None)

        with self.assertRaises(HTTPException) as raised:
            get_audio_access_url(
                uuid.uuid4(),
                self.user,
                db,
                Response(),
                disposition="attachment",
            )

        self.assertEqual(raised.exception.status_code, 404)
        storage.create_presigned_get_url.assert_not_called()

    def test_library_validates_pagination(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            list_audio(self.user, LibraryDatabase(make_audio(self.user.id)), 101, 0)

        self.assertEqual(raised.exception.status_code, 422)

    def test_library_rejects_zero_limit_and_negative_offset(self) -> None:
        for limit, offset in ((0, 0), (1, -1)):
            with self.subTest(limit=limit, offset=offset):
                with self.assertRaises(HTTPException) as raised:
                    list_audio(
                        self.user,
                        LibraryDatabase(make_audio(self.user.id)),
                        limit,
                        offset,
                    )
                self.assertEqual(raised.exception.status_code, 422)

    def test_empty_library_returns_empty_items_without_analysis_query(self) -> None:
        db = EmptyLibraryDatabase()

        response = list_audio(self.user, db, limit=50, offset=0)

        self.assertEqual(response.items, [])
        self.assertEqual(response.total, 0)
        self.assertEqual(len(db.queries), 2)

    def test_normalizes_missing_and_known_analysis_statuses(self) -> None:
        cases = (
            (None, None, None, "PENDING"),
            ("PROCESSING", None, None, "PROCESSING"),
            ("COMPLETED", None, None, "COMPLETED"),
            ("PARTIAL", None, None, "PARTIAL"),
            ("FAILED", None, None, "FAILED"),
            (None, 120.0, None, "COMPLETED"),
            (None, None, "C", "COMPLETED"),
            ("unknown", None, None, "PENDING"),
        )
        for status_value, bpm, musical_key, expected in cases:
            with self.subTest(status=status_value):
                self.assertEqual(
                    _normalize_analysis_status(status_value, bpm, musical_key),
                    expected,
                )

    @patch("app.api.audio.object_storage", spec=ObjectStorage)
    def test_access_url_storage_failure_is_sanitized(self, storage) -> None:
        audio = make_audio(self.user.id)
        create_presigned_url = storage.create_presigned_get_url
        create_presigned_url.side_effect = StorageError("private storage details")

        with self.assertRaises(HTTPException) as raised:
            get_audio_access_url(
                audio.id,
                self.user,
                DetailDatabase(audio),
                Response(),
                disposition="inline",
            )

        self.assertEqual(raised.exception.status_code, 502)
        self.assertNotIn("private storage details", raised.exception.detail)
        create_presigned_url.assert_called_once()

    @patch("app.api.analysis.analyse_audio_task.delay")
    def test_stored_analysis_is_queued(
        self, enqueue_analysis
    ) -> None:
        audio = make_audio(self.user.id)
        db = AnalysisDatabase(audio)

        def override_db():
            yield db

        enqueue_analysis.return_value = SimpleNamespace(id="task-123")

        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                response = client.post(
                    "/api/v1/analyse",
                    data={"audio_id": str(audio.id)},
                )
        finally:
            app.dependency_overrides.clear()

        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(
            response.json(),
            {
                "status": "QUEUED",
                "audio_id": str(audio.id),
                "task_id": "task-123",
                "message": "Audio analysis has been queued.",
            },
        )
        self.assertEqual(len(db.analyses), 1)
        persisted = db.analyses[0]
        self.assertEqual(persisted.status, "QUEUED")
        self.assertEqual(persisted.analysis_version, "1")
        enqueue_analysis.assert_called_once_with(str(audio.id), str(self.user.id))


if __name__ == "__main__":
    unittest.main()
