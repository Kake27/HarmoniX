import hmac
import logging
import mimetypes
import secrets
import shutil
import stat
import tempfile
import time
import uuid
from pathlib import Path
from typing import Annotated, AsyncIterator, Literal
from urllib.parse import urlencode

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import func
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, StreamingResponse

from app.api.deps import get_db
from app.core.audio_metadata import extract_audio_metadata
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.quota import acquire_capacity, try_lock_capacity, reserve_capacity, estimate_stem_bytes
from app.core.storage import LocalStorage, StorageError, object_storage
from app.models.audio_analysis import AudioAnalysis
from app.models.audio_data import AudioFileData
from app.models.user import User
from app.schemas.audio_library import (
    AnalysisStatus,
    AudioAccessUrlResponse,
    AudioDetailResponse,
    AudioLibraryItem,
    AudioLibraryResponse,
    AudioStemItem,
    AudioTransposeRequest,
    PersistedAnalysis,
)
from app.schemas.audio_upload import AudioUploadResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/audio", tags=["Audio"])
MAX_LIBRARY_LIMIT = 100
PRESIGNED_URL_TTL_SECONDS = 900
LOCAL_MEDIA_SECRET = (
    settings.local_media_signing_secret.get_secret_value().encode()
    if settings.local_media_signing_secret
    else secrets.token_bytes(32)
)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_TRANSPOSE_DURATION_SECONDS = 10 * 60
TRANSPOSE_RESPONSE_CHUNK_BYTES = 1024 * 1024
ALLOWED_EXTENSIONS = {
    ".wav",
    ".mp3",
    ".flac",
    ".ogg",
    ".m4a",
    ".aac",
}


class InvalidTranspositionAudio(ValueError):
    pass


def _samples_are_finite(samples, numpy_module) -> bool:
    flattened = samples.reshape(-1)
    chunk_size = 1_000_000
    return all(
        numpy_module.isfinite(flattened[start : start + chunk_size]).all()
        for start in range(0, flattened.size, chunk_size)
    )


def _transpose_audio_file(
    source_path: Path,
    output_path: Path,
    semitones: int,
) -> None:
    import librosa
    import numpy as np
    import soundfile

    try:
        waveform, sample_rate = librosa.load(
            str(source_path),
            sr=None,
            mono=False,
            dtype=np.float32,
        )
    except MemoryError:
        raise
    except Exception as exc:
        raise InvalidTranspositionAudio(
            "Could not decode this audio file."
        ) from exc

    if waveform.size == 0 or sample_rate <= 0:
        raise InvalidTranspositionAudio("The audio file contains no audio.")

    duration_seconds = waveform.shape[-1] / sample_rate
    if duration_seconds > MAX_TRANSPOSE_DURATION_SECONDS:
        raise InvalidTranspositionAudio(
            "Audio duration exceeds the 10-minute transpose limit."
        )
    if not _samples_are_finite(waveform, np):
        raise InvalidTranspositionAudio(
            "The audio file contains invalid samples."
        )

    try:
        shifted = librosa.effects.pitch_shift(
            y=waveform,
            sr=sample_rate,
            n_steps=semitones,
        )
        if not _samples_are_finite(shifted, np):
            raise InvalidTranspositionAudio(
                "Pitch shifting produced invalid audio samples."
            )

        output_waveform = shifted.T if shifted.ndim > 1 else shifted
        soundfile.write(
            output_path,
            output_waveform,
            sample_rate,
            format="WAV",
            subtype="PCM_16",
        )
    except MemoryError:
        raise
    except InvalidTranspositionAudio:
        raise
    except Exception as exc:
        raise RuntimeError("Could not transpose this audio file.") from exc


def _cleanup_transpose_directory(directory: Path) -> None:
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception("Could not remove temporary transpose directory")


async def _stream_transposed_file(
    path: Path,
    cleanup_directory: Path,
) -> AsyncIterator[bytes]:
    try:
        with path.open("rb") as audio_file:
            while chunk := await run_in_threadpool(
                audio_file.read,
                TRANSPOSE_RESPONSE_CHUNK_BYTES,
            ):
                yield chunk
    finally:
        _cleanup_transpose_directory(cleanup_directory)


def _library_item(
    audio: AudioFileData,
    analysis_status: str | None,
    bpm: float | None,
    musical_key: str | None,
    mode: str | None,
) -> AudioLibraryItem:
    analysis_status = _normalize_analysis_status(
        analysis_status,
        bpm,
        musical_key,
    )
    return AudioLibraryItem(
        id=audio.id,
        original_filename=audio.original_filename,
        file_format=audio.file_format,
        file_size_bytes=audio.file_size_bytes,
        duration=audio.duration,
        sample_rate=audio.sample_rate,
        channels=audio.channels,
        status=audio.status,
        created_at=audio.created_at,
        analysis_status=analysis_status,
        bpm=bpm,
        musical_key=musical_key,
        mode=mode,
    )


def _normalize_analysis_status(
    status_value: str | None,
    bpm: float | None,
    musical_key: str | None,
) -> AnalysisStatus:
    if status_value == "QUEUED":
        return "QUEUED"
    if status_value == "PROCESSING":
        return "PROCESSING"
    if status_value == "COMPLETED":
        return "COMPLETED"
    if status_value == "PARTIAL":
        return "PARTIAL"
    if status_value == "FAILED":
        return "FAILED"
    if bpm is not None or musical_key is not None:
        return "COMPLETED"
    return "PENDING"


@router.get("", response_model=AudioLibraryResponse, summary="List your audio files")
def list_audio(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    limit: int = 50,
    offset: int = 0,
) -> AudioLibraryResponse:
    if limit < 1 or limit > MAX_LIBRARY_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"limit must be between 1 and {MAX_LIBRARY_LIMIT}.",
        )
    if offset < 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="offset must be zero or greater.",
        )

    total = (
        db.query(func.count(AudioFileData.id))
        .filter(
            AudioFileData.user_id == current_user.id,
            AudioFileData.parent_audio_id.is_(None),
        )
        .scalar()
    )
    audio_files = (
        db.query(AudioFileData)
        .filter(
            AudioFileData.user_id == current_user.id,
            AudioFileData.parent_audio_id.is_(None),
        )
        .order_by(AudioFileData.created_at.desc(), AudioFileData.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    latest_analyses: dict[uuid.UUID, object] = {}
    if audio_files:
        audio_ids = [audio.id for audio in audio_files]
        ranked_analyses = (
            db.query(
                AudioAnalysis.audio_id.label("audio_id"),
                AudioAnalysis.status.label("analysis_status"),
                AudioAnalysis.bpm.label("bpm"),
                AudioAnalysis.musical_key.label("musical_key"),
                AudioAnalysis.mode.label("mode"),
                func.row_number()
                .over(
                    partition_by=AudioAnalysis.audio_id,
                    order_by=(
                        AudioAnalysis.created_at.desc(),
                        AudioAnalysis.id.desc(),
                    ),
                )
                .label("analysis_rank"),
            )
            .filter(AudioAnalysis.audio_id.in_(audio_ids))
            .subquery()
        )
        latest_analyses = {
            row.audio_id: row
            for row in db.query(ranked_analyses)
            .filter(ranked_analyses.c.analysis_rank == 1)
            .all()
        }

    return AudioLibraryResponse(
        items=[
            _library_item(
                audio,
                getattr(latest_analyses.get(audio.id), "analysis_status", None),
                getattr(latest_analyses.get(audio.id), "bpm", None),
                getattr(latest_analyses.get(audio.id), "musical_key", None),
                getattr(latest_analyses.get(audio.id), "mode", None),
            )
            for audio in audio_files
        ],
        total=total or 0,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{audio_id}/transpose",
    summary="Temporarily transpose an owned audio file",
)
async def transpose_audio(
    audio_id: uuid.UUID,
    payload: AudioTransposeRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> StreamingResponse:
    audio = (
        db.query(AudioFileData)
        .filter(
            AudioFileData.id == audio_id,
            AudioFileData.user_id == current_user.id,
        )
        .first()
    )
    if audio is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio file not found.",
        )

    audio_suffix = Path(audio.original_filename).suffix.lower()
    if audio_suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="This audio format is not supported for transposition.",
        )
    if audio.file_size_bytes > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Audio file exceeds the 50 MB transposition limit.",
        )
    if (
        audio.duration is not None
        and audio.duration > MAX_TRANSPOSE_DURATION_SECONDS
    ):
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Audio duration exceeds the 10-minute transpose limit.",
        )

    try:
        object_size = await run_in_threadpool(
            object_storage.get_object_size,
            audio.storage_url,
        )
    except (StorageError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not retrieve the stored audio.",
        ) from exc
    if object_size > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Audio file exceeds the 50 MB transposition limit.",
        )

    try:
        temporary_directory = Path(
            tempfile.mkdtemp(prefix="harmonix-transpose-")
        )
    except OSError as exc:
        logger.exception("Could not create temporary transpose directory")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not prepare this audio for transposition.",
        ) from exc

    source_path = temporary_directory / f"source{audio_suffix}"
    output_path = temporary_directory / "transposed.wav"
    response_handed_off = False

    try:
        try:
            await run_in_threadpool(
                object_storage.download_to_path,
                audio.storage_url,
                source_path,
            )
        except (StorageError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not retrieve the stored audio.",
            ) from exc

        if source_path.stat().st_size > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Audio file exceeds the 50 MB transposition limit.",
            )

        metadata = await run_in_threadpool(
            extract_audio_metadata,
            source_path,
        )
        if (
            metadata.duration is not None
            and metadata.duration > MAX_TRANSPOSE_DURATION_SECONDS
        ):
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Audio duration exceeds the 10-minute transpose limit.",
            )

        try:
            await run_in_threadpool(
                _transpose_audio_file,
                source_path,
                output_path,
                payload.semitones,
            )
        except InvalidTranspositionAudio as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        except MemoryError as exc:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Audio requires more memory than is available for transposition.",
            ) from exc
        except Exception as exc:
            logger.exception("Audio transposition failed for %s", audio_id)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Could not transpose this audio file.",
            ) from exc

        response = StreamingResponse(
            _stream_transposed_file(output_path, temporary_directory),
            media_type="audio/wav",
            headers={
                "Content-Disposition": 'inline; filename="transposed.wav"',
                "Cache-Control": "no-store",
            },
            background=BackgroundTask(
                _cleanup_transpose_directory,
                temporary_directory,
            ),
        )
        response_handed_off = True
        return response
    except HTTPException:
        raise
    except OSError as exc:
        logger.exception("Could not access temporary audio for transpose")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not prepare this audio for transposition.",
        ) from exc
    finally:
        if not response_handed_off:
            _cleanup_transpose_directory(temporary_directory)


def _sign_local_media(audio_id: uuid.UUID, disposition: str, expires: int) -> str:
    message = f"{audio_id}:{disposition}:{expires}".encode()
    return hmac.digest(LOCAL_MEDIA_SECRET, message, "sha256").hex()


@router.get(
    "/{audio_id}/access-url",
    response_model=AudioAccessUrlResponse,
    summary="Create a short-lived playback or download URL for owned audio",
)
def get_audio_access_url(
    audio_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    response: Response,
    disposition: Literal["inline", "attachment"] = "inline",
) -> AudioAccessUrlResponse:
    audio = (
        db.query(AudioFileData)
        .filter(
            AudioFileData.id == audio_id,
            AudioFileData.user_id == current_user.id,
        )
        .first()
    )
    if audio is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio file not found.",
        )

    try:
        if isinstance(object_storage, LocalStorage):
            object_storage.path_for(audio.storage_url)
            expires = int(time.time()) + PRESIGNED_URL_TTL_SECONDS
            query = urlencode({
                "disposition": disposition,
                "expires": expires,
                "signature": _sign_local_media(audio.id, disposition, expires),
            })
            base = str(settings.local_media_base_url or "").rstrip("/")
            url = f"{base}/api/v1/audio/{audio.id}/content?{query}"
        else:
            url = object_storage.create_presigned_get_url(
                audio.storage_url,
                audio.original_filename,
                disposition,
                PRESIGNED_URL_TTL_SECONDS,
            )
    except (StorageError, ValueError) as exc:
        logger.exception("Could not create access URL for audio %s", audio_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not prepare access to this audio file.",
        ) from exc

    response.headers["Cache-Control"] = "no-store"
    return AudioAccessUrlResponse(
        url=url,
        expires_in=PRESIGNED_URL_TTL_SECONDS,
    )


@router.get("/{audio_id}/content", include_in_schema=False)
def get_local_audio_content(
    audio_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db, scope="function")],
    disposition: Literal["inline", "attachment"],
    expires: int,
    signature: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
) -> FileResponse:
    if not isinstance(object_storage, LocalStorage):
        raise HTTPException(status_code=404, detail="Audio file not found.")
    if expires <= int(time.time()) or not hmac.compare_digest(
        signature, _sign_local_media(audio_id, disposition, expires)
    ):
        raise HTTPException(
            status_code=403, detail="Invalid or expired audio access URL."
        )

    audio = db.query(AudioFileData).filter(AudioFileData.id == audio_id).first()
    if audio is None:
        raise HTTPException(status_code=404, detail="Audio file not found.")

    try:
        path = object_storage.path_for(audio.storage_url)
        file_stat = path.stat()
    except (StorageError, FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(status_code=404, detail="Audio file not found.") from exc
    except OSError as exc:
        logger.exception("Could not read local audio %s", audio_id)
        raise HTTPException(
            status_code=502, detail="Could not retrieve the stored audio."
        ) from exc
    if not stat.S_ISREG(file_stat.st_mode):
        raise HTTPException(status_code=404, detail="Audio file not found.")

    media_type = mimetypes.guess_type(audio.original_filename)[0]
    return FileResponse(
        path,
        stat_result=file_stat,
        media_type=media_type or "application/octet-stream",
        filename=audio.original_filename,
        content_disposition_type=disposition,
        headers={
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/{audio_id}",
    response_model=AudioDetailResponse,
    summary="Get an owned audio file and its latest analysis",
)
def get_audio(
    audio_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> AudioDetailResponse:
    audio = (
        db.query(AudioFileData)
        .filter(
            AudioFileData.id == audio_id,
            AudioFileData.user_id == current_user.id,
        )
        .first()
    )
    if audio is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio file not found.",
        )

    analysis = (
        db.query(AudioAnalysis)
        .filter(AudioAnalysis.audio_id == audio.id)
        .order_by(AudioAnalysis.created_at.desc(), AudioAnalysis.id.desc())
        .first()
    )
    item = _library_item(
        audio,
        analysis.status if analysis is not None else None,
        analysis.bpm if analysis is not None else None,
        analysis.musical_key if analysis is not None else None,
        analysis.mode if analysis is not None else None,
    )
    persisted_analysis = None
    if analysis is not None:
        persisted_analysis = PersistedAnalysis(
            status=item.analysis_status,
            analysis_version=analysis.analysis_version,
            created_at=analysis.created_at,
            bpm=analysis.bpm,
            musical_key=analysis.musical_key,
            mode=analysis.mode,
            error_message=analysis.error_message,
            results=analysis.results,
        )

    stem_order = {"vocals": 0, "drums": 1, "bass": 2, "other": 3}
    stem_rows = (
        db.query(AudioFileData)
        .filter(
            AudioFileData.parent_audio_id == audio.id,
            AudioFileData.user_id == current_user.id,
        )
        .order_by(AudioFileData.original_filename.asc(), AudioFileData.id.asc())
        .all()
    )
    stems = sorted(
        (
            AudioStemItem(
                id=stem.id,
                name=Path(stem.original_filename).stem.lower(),
                original_filename=stem.original_filename,
                file_format=stem.file_format,
                file_size_bytes=stem.file_size_bytes,
                duration=stem.duration,
                sample_rate=stem.sample_rate,
                channels=stem.channels,
            )
            for stem in stem_rows
        ),
        key=lambda stem: (stem_order.get(stem.name, 99), stem.name),
    )

    return AudioDetailResponse(
        **item.model_dump(),
        user_id=audio.user_id,
        parent_audio_id=audio.parent_audio_id,
        analysis=persisted_analysis,
        stems=stems,
    )


@router.delete(
    "/{audio_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an owned audio file and its derived tracks",
)
def delete_audio(
    audio_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    if settings.storage_quotas_enabled and not try_lock_capacity(db):
        raise HTTPException(status_code=503, detail="Storage is busy. Please retry.")
    audio = (
        db.query(AudioFileData)
        .filter(
            AudioFileData.id == audio_id,
            AudioFileData.user_id == current_user.id,
        )
        .first()
    )
    if audio is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Audio file not found.",
        )

    audio_files = [audio]
    audio_ids = {audio.id}
    parent_ids = [audio.id]
    while parent_ids:
        children = (
            db.query(AudioFileData)
            .filter(
                AudioFileData.parent_audio_id.in_(parent_ids),
                AudioFileData.user_id == current_user.id,
            )
            .all()
        )
        parent_ids = []
        for child in children:
            if child.id not in audio_ids:
                audio_ids.add(child.id)
                audio_files.append(child)
                parent_ids.append(child.id)

    if settings.storage_quotas_enabled and db.query(AudioAnalysis).filter(
        AudioAnalysis.audio_id.in_(audio_ids),
        AudioAnalysis.status.in_(("QUEUED", "PROCESSING")),
    ).first():
        raise HTTPException(status_code=409, detail="Wait for analysis to finish before deleting.")

    for item in audio_files:
        try:
            object_storage.delete_object(item.storage_url)
        except (StorageError, ValueError) as exc:
            logger.exception(
                "Could not delete stored audio while removing audio family %s",
                audio_id,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not remove all stored audio files. Please retry.",
            ) from exc

    try:
        db.query(AudioAnalysis).filter(
            AudioAnalysis.audio_id.in_(audio_ids)
        ).delete(synchronize_session=False)
        db.query(AudioFileData).filter(
            AudioFileData.id.in_(audio_ids),
            AudioFileData.user_id == current_user.id,
        ).delete(synchronize_session=False)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception(
            "Could not remove audio metadata for audio family %s",
            audio_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not delete this audio file.",
        ) from exc


@router.post(
    "",
    response_model=AudioUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Store an authenticated user's audio file",
)
async def upload_audio(
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> AudioUploadResponse:
    filename = Path((file.filename or "audio").replace("\\", "/")).name
    suffix = Path(filename).suffix.lower()

    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported format. Use WAV, MP3, FLAC, OGG, M4A or AAC.",
        )

    if len(filename) > 255:
        filename = f"{Path(filename).stem[: 255 - len(suffix)]}{suffix}"

    audio_id = uuid.uuid4()
    key = f"{current_user.id}/audio/{audio_id}{suffix}"
    total_bytes = 0
    storage_url: str | None = None
    temp_path: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
            suffix=suffix,
            delete=False,
        ) as content:
            temp_path = Path(content.name)
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break

                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="Audio file exceeds the 50 MB limit.",
                    )

                content.write(chunk)

        if total_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file is empty.",
            )

        reservation = 0
        if settings.storage_quotas_enabled:
            metadata = await run_in_threadpool(extract_audio_metadata, temp_path)
            reservation = estimate_stem_bytes(metadata.duration)
            await acquire_capacity(db)
            await run_in_threadpool(
                reserve_capacity, db, current_user.id, total_bytes + reservation,
            )

        content_type = (
            mimetypes.guess_type(filename)[0] or "application/octet-stream"
        )
        with temp_path.open("rb") as content:
            storage_url = await run_in_threadpool(
                object_storage.upload_fileobj,
                content,
                key,
                content_type,
            )

        if not settings.storage_quotas_enabled:
            metadata = await run_in_threadpool(extract_audio_metadata, temp_path)

        audio = AudioFileData(
            id=audio_id,
            user_id=current_user.id,
            original_filename=filename[:255],
            storage_url=storage_url,
            file_format=suffix.lstrip("."),
            file_size_bytes=total_bytes,
            duration=metadata.duration,
            sample_rate=metadata.sample_rate,
            channels=metadata.channels,
            status="UPLOADED",
            reserved_stem_bytes=reservation,
        )
        db.add(audio)
        db.commit()

        return AudioUploadResponse.model_validate(audio)
    except HTTPException:
        db.rollback()
        raise
    except StorageError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Audio storage is temporarily unavailable.",
        ) from exc
    except Exception as exc:
        db.rollback()
        if storage_url is not None:
            try:
                await run_in_threadpool(object_storage.delete_object, storage_url)
            except StorageError:
                logger.exception(
                    "Could not clean up audio object after database failure"
                )

        logger.exception("Could not save uploaded audio metadata")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not save the uploaded audio.",
        ) from exc
    finally:
        await file.close()
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not remove temporary audio upload")
