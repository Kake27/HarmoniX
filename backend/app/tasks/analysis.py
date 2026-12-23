from concurrent.futures import ThreadPoolExecutor
import logging
import mimetypes
from pathlib import Path
import tempfile
from typing import Any
from uuid import UUID, uuid4
import zipfile

import httpx

from app.core.audio_metadata import extract_audio_metadata
from app.core.celery_app import celery_app
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.quota import lock_capacity
from app.core.storage import StorageError, object_storage
from app.models.audio_analysis import AudioAnalysis
from app.models.audio_data import AudioFileData
from app.processing.analysis.runner import run_analysis

logger = logging.getLogger(__name__)

STEM_ORDER = {"vocals": 0, "drums": 1, "bass": 2, "other": 3}
ALLOWED_STEM_EXTENSIONS = {".flac", ".wav", ".mp3", ".ogg", ".m4a", ".aac"}


def _analysis_value(results: dict, analyzer_name: str, field: str):
    analyzer = results.get(analyzer_name)
    if not isinstance(analyzer, dict) or analyzer.get("status") != "success":
        return None
    data = analyzer.get("data")
    return data.get(field) if isinstance(data, dict) else None


def _cleanup_storage_objects(storage_urls: list[str]) -> None:
    for storage_url in storage_urls:
        try:
            object_storage.delete_object(storage_url)
        except (StorageError, ValueError):
            logger.warning("Could not remove temporary stem object %s", storage_url)


def _fetch_chords_from_service(temp_path: Path) -> dict[str, Any]:
    chord_url = f"{settings.detect_chords_url.rstrip('/')}/predict_chords"
    try:
        audio_bytes = temp_path.read_bytes()

        with httpx.Client(timeout=180.0) as client:
            response = client.post(
                chord_url,
                content=audio_bytes,
                headers={"Content-Type": "audio/wav"},
            )

        if response.status_code == 200:
            payload = response.json()
            return {
                "status": "success",
                "data": payload.get("data"),
                "error": None,
            }

        logger.warning(
            "Chord service returned non-200 status %d: %s",
            response.status_code,
            response.text,
        )
        return {
            "status": "failed",
            "data": None,
            "error": f"Chord service error (HTTP {response.status_code}).",
        }
    except httpx.TimeoutException:
        logger.warning("Chord service timed out for %s", temp_path.name)
        return {
            "status": "failed",
            "data": None,
            "error": "Chord detection service timed out.",
        }
    except Exception as exc:
        logger.warning("Chord service request failed: %s", exc)
        return {
            "status": "failed",
            "data": None,
            "error": "Chord detection service was unavailable.",
        }


def _separate_streams_via_service(
    temp_path: Path,
    user_id: UUID,
    reserved_bytes: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    separation_url = f"{settings.separate_stems_url.rstrip('/')}/separate"
    try:
        audio_bytes = temp_path.read_bytes()

        with httpx.Client(timeout=300.0) as client:
            response = client.post(
                separation_url,
                content=audio_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )
    except httpx.TimeoutException:
        logger.warning("Stream separation service timed out for %s", temp_path.name)
        return (
            {
                "status": "failed",
                "data": None,
                "error": "Stream separation service timed out.",
            },
            [],
        )
    except Exception as exc:
        logger.warning("Stream separation service request failed: %s", exc)
        return (
            {
                "status": "failed",
                "data": None,
                "error": "Stream separation service was unavailable.",
            },
            [],
        )

    if response.status_code != 200:
        logger.warning(
            "Stream separation service returned non-200 status %d: %s",
            response.status_code,
            response.text,
        )
        return (
            {
                "status": "failed",
                "data": None,
                "error": f"Stream separation service error (HTTP {response.status_code}).",
            },
            [],
        )

    uploaded_stems: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryDirectory(prefix="harmonix_stems_") as temp_dir:
            work_dir = Path(temp_dir)
            zip_path = work_dir / "stems.zip"
            zip_path.write_bytes(response.content)

            with zipfile.ZipFile(zip_path, "r") as archive:
                if reserved_bytes is not None:
                    stem_bytes = sum(
                        info.file_size for info in archive.infolist()
                        if not info.is_dir() and Path(info.filename).suffix.lower() in ALLOWED_STEM_EXTENSIONS
                    )
                    if stem_bytes > reserved_bytes:
                        return ({"status": "failed", "data": None, "error": "Storage full"}, [])
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    member_name = Path(info.filename).name
                    suffix = Path(member_name).suffix.lower()
                    if not member_name or suffix not in ALLOWED_STEM_EXTENSIONS:
                        continue

                    stem_path = work_dir / member_name
                    with archive.open(info, "r") as src, stem_path.open("wb") as dst:
                        dst.write(src.read())

                    file_size = stem_path.stat().st_size
                    if file_size <= 0:
                        continue

                    stem_name = stem_path.stem.lower()
                    stem_id = uuid4()
                    key = f"{user_id}/audio/{stem_id}{suffix}"
                    content_type = (
                        "audio/flac"
                        if suffix == ".flac"
                        else (
                            mimetypes.guess_type(member_name)[0]
                            or "audio/flac"
                        )
                    )
                    metadata = extract_audio_metadata(stem_path)

                    with stem_path.open("rb") as stem_file:
                        storage_url = object_storage.upload_fileobj(
                            stem_file,
                            key,
                            content_type,
                        )

                    uploaded_stems.append(
                        {
                            "id": stem_id,
                            "name": stem_name,
                            "original_filename": member_name[:255],
                            "storage_url": storage_url,
                            "file_format": suffix.lstrip("."),
                            "file_size_bytes": file_size,
                            "duration": metadata.duration,
                            "sample_rate": metadata.sample_rate,
                            "channels": metadata.channels,
                        }
                    )

        if not uploaded_stems:
            return (
                {
                    "status": "failed",
                    "data": None,
                    "error": "Stream separation produced no valid stem files.",
                },
                [],
            )

        uploaded_stems.sort(
            key=lambda item: (STEM_ORDER.get(item["name"], 99), item["name"])
        )
        return (
            {
                "status": "success",
                "data": {
                    "model": response.headers.get("X-Harmonix-Stem-Model") or "demucs:htdemucs",
                    "stems": [
                        {"name": item["name"], "audio_id": str(item["id"])}
                        for item in uploaded_stems
                    ],
                },
                "error": None,
            },
            uploaded_stems,
        )
    except zipfile.BadZipFile:
        logger.warning("Stream separation service returned an invalid zip archive")
        _cleanup_storage_objects([item["storage_url"] for item in uploaded_stems])
        return (
            {
                "status": "failed",
                "data": None,
                "error": "Stream separation returned an invalid response archive.",
            },
            [],
        )
    except StorageError:
        logger.exception("Could not upload separated stems to object storage")
        _cleanup_storage_objects([item["storage_url"] for item in uploaded_stems])
        return (
            {
                "status": "failed",
                "data": None,
                "error": "Could not store separated stem files.",
            },
            [],
        )
    except Exception:
        logger.exception("Failed processing separated stem files")
        _cleanup_storage_objects([item["storage_url"] for item in uploaded_stems])
        return (
            {
                "status": "failed",
                "data": None,
                "error": "Could not process separated stem files.",
            },
            [],
        )


@celery_app.task(bind=True, name="tasks.analyse_audio")
def analyse_audio(
    self,
    audio_id: str,
    user_id: str,
    analyzer: str | None = None,
) -> dict:
    db = SessionLocal()
    temp_path: Path | None = None
    uploaded_stems: list[dict[str, Any]] = []
    persisted_stems = False
    try:
        if settings.storage_quotas_enabled:
            lock_capacity(db)
        audio = (
            db.query(AudioFileData)
            .filter(
                AudioFileData.id == UUID(audio_id),
                AudioFileData.user_id == UUID(user_id),
            )
            .first()
        )

        if not audio:
            logger.error("Audio %s not found for user %s", audio_id, user_id)
            return {"status": "error", "message": "Audio not found"}

        analysis = (
            db.query(AudioAnalysis)
            .filter(AudioAnalysis.audio_id == audio.id)
            .order_by(AudioAnalysis.created_at.desc(), AudioAnalysis.id.desc())
            .first()
        )

        if settings.storage_quotas_enabled:
            if not analysis or analysis.status != "QUEUED":
                return {"status": "skipped", "audio_id": audio_id}
            if not audio.reserved_stem_bytes:
                analysis.status = "FAILED"
                analysis.error_message = "Storage reservation missing. Retry analysis."
                db.commit()
                return {"status": "FAILED", "audio_id": audio_id}
        reservation_args = (audio.reserved_stem_bytes,) if settings.storage_quotas_enabled else ()

        if not analysis:
            analysis = AudioAnalysis(audio_id=audio.id, analysis_version="1")
            db.add(analysis)

        if analyzer == "stems":
            existing_stems = (
                db.query(AudioFileData)
                .filter(
                    AudioFileData.parent_audio_id == audio.id,
                    AudioFileData.user_id == audio.user_id,
                )
                .all()
            )
            previous_stems = (analysis.results or {}).get("stems")
            if (
                existing_stems
                and isinstance(previous_stems, dict)
                and previous_stems.get("status") == "success"
            ):
                existing_results = analysis.results or {}
                successful_results = [
                    item
                    for item in existing_results.values()
                    if isinstance(item, dict) and item.get("status") == "success"
                ]
                analysis.status = (
                    "COMPLETED"
                    if successful_results
                    and len(successful_results) == len(existing_results)
                    else "PARTIAL"
                    if successful_results
                    else "FAILED"
                )
                analysis.error_message = None
                if settings.storage_quotas_enabled:
                    audio.reserved_stem_bytes = 0
                db.commit()
                return {
                    "status": analysis.status,
                    "audio_id": audio_id,
                    "skipped": "stems",
                }

        analysis.status = "PROCESSING"
        analysis.error_message = None
        db.commit()

        suffix = Path(audio.original_filename).suffix.lower()
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp_file:
            temp_path = Path(temp_file.name)

        try:
            object_storage.download_to_path(audio.storage_url, temp_path)
        except (StorageError, ValueError):
            logger.exception("Could not retrieve stored audio for %s", audio_id)
            analysis.status = "FAILED"
            analysis.error_message = "Could not retrieve the stored audio."
            if settings.storage_quotas_enabled:
                audio.reserved_stem_bytes = 0
            db.commit()
            return {"status": "FAILED", "audio_id": audio_id, "error": analysis.error_message}

        if analyzer == "stems":
            results = {"results": dict(analysis.results or {})}
            try:
                stem_result, uploaded_stems = _separate_streams_via_service(
                    temp_path,
                    audio.user_id,
                    *reservation_args,
                )
            except Exception:
                logger.exception("Unexpected error in stem separation for %s", audio_id)
                stem_result = {
                    "status": "failed",
                    "data": None,
                    "error": "Stream separation service failed unexpectedly.",
                }
                uploaded_stems = []
            results["results"]["stems"] = stem_result
        else:
            # Run local librosa analyzers, chord detection, and stem separation in parallel.
            with ThreadPoolExecutor(max_workers=3) as executor:
                local_future = executor.submit(run_analysis, temp_path)
                chord_future = executor.submit(_fetch_chords_from_service, temp_path)
                stem_separation_future = executor.submit(
                    _separate_streams_via_service,
                    temp_path,
                    audio.user_id,
                    *reservation_args,
                )

                local_error: str | None = None
                results: dict[str, Any] | None = None
                try:
                    results = local_future.result()
                except ValueError as exc:
                    logger.warning("Analysis validation failed for %s: %s", audio_id, exc)
                    local_error = str(exc)
                except Exception:
                    logger.exception("Analysis pipeline failed for %s", audio_id)
                    local_error = "Could not decode or analyse this audio file."

                try:
                    chord_result = chord_future.result()
                except Exception as exc:
                    logger.warning("Unexpected error in chord future: %s", exc)
                    chord_result = {
                        "status": "failed",
                        "data": None,
                        "error": "Chord detection service failed unexpectedly.",
                    }

                try:
                    stem_result, uploaded_stems = stem_separation_future.result()
                except Exception as exc:
                    logger.warning("Unexpected error in stem separation future: %s", exc)
                    stem_result = {
                        "status": "failed",
                        "data": None,
                        "error": "Stream separation service failed unexpectedly.",
                    }
                    uploaded_stems = []

            if local_error is not None or results is None:
                _cleanup_storage_objects([item["storage_url"] for item in uploaded_stems])
                uploaded_stems = []
                analysis.status = "FAILED"
                analysis.error_message = local_error or "Analysis could not be completed."
                if settings.storage_quotas_enabled:
                    audio.reserved_stem_bytes = 0
                db.commit()
                return {
                    "status": "FAILED",
                    "audio_id": audio_id,
                    "error": analysis.error_message,
                }

            results["results"]["chords"] = chord_result
            results["results"]["stems"] = stem_result

        old_stem_storage_urls: list[str] = []
        if uploaded_stems:
            existing_stems = (
                db.query(AudioFileData)
                .filter(
                    AudioFileData.parent_audio_id == audio.id,
                    AudioFileData.user_id == audio.user_id,
                )
                .all()
            )
            old_stem_ids = [stem.id for stem in existing_stems]
            old_stem_storage_urls = [stem.storage_url for stem in existing_stems]

            if old_stem_ids:
                db.query(AudioAnalysis).filter(
                    AudioAnalysis.audio_id.in_(old_stem_ids)
                ).delete(synchronize_session=False)
                db.query(AudioFileData).filter(
                    AudioFileData.id.in_(old_stem_ids),
                    AudioFileData.user_id == audio.user_id,
                ).delete(synchronize_session=False)

            for stem in uploaded_stems:
                db.add(
                    AudioFileData(
                        id=stem["id"],
                        user_id=audio.user_id,
                        parent_audio_id=audio.id,
                        original_filename=stem["original_filename"],
                        storage_url=stem["storage_url"],
                        file_format=stem["file_format"],
                        file_size_bytes=stem["file_size_bytes"],
                        duration=stem["duration"],
                        sample_rate=stem["sample_rate"],
                        channels=stem["channels"],
                        status="STEM",
                    )
                )

        successful_results = [
            item for item in results["results"].values() if item.get("status") == "success"
        ]

        analysis.results = results["results"]
        analysis.bpm = _analysis_value(results["results"], "bpm", "bpm")
        analysis.musical_key = _analysis_value(results["results"], "musical_key", "key")
        analysis.mode = _analysis_value(results["results"], "musical_key", "mode")

        if not successful_results:
            analysis.status = "FAILED"
            analysis.error_message = "No analyzer could produce a valid result."
        elif len(successful_results) < len(results["results"]):
            analysis.status = "PARTIAL"
            analysis.error_message = None
        else:
            analysis.status = "COMPLETED"
            analysis.error_message = None

        if settings.storage_quotas_enabled:
            audio.reserved_stem_bytes = 0
        db.commit()
        persisted_stems = True
        if old_stem_storage_urls:
            _cleanup_storage_objects(old_stem_storage_urls)
        return {"status": analysis.status, "audio_id": audio_id}

    except Exception:
        logger.exception("Analysis task failed for audio %s", audio_id)
        if not persisted_stems and uploaded_stems:
            _cleanup_storage_objects([item["storage_url"] for item in uploaded_stems])
        if "analysis" in locals() and analysis:
            try:
                db.rollback()
            except Exception:
                pass
            if settings.storage_quotas_enabled and audio:
                audio.reserved_stem_bytes = 0
            analysis.status = "FAILED"
            analysis.error_message = "Analysis could not be completed."
            try:
                db.commit()
            except Exception:
                db.rollback()
        raise
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not remove temporary analysis audio")
        db.close()
