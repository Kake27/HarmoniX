"""Deployment-only quota admission; reservations cover generated stem files."""
import asyncio
import math
import time
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.storage import StorageError, object_storage
from app.models.audio_data import AudioFileData


def estimate_stem_bytes(duration: float | None) -> int:
    if duration is None or not math.isfinite(duration) or duration <= 0:
        raise HTTPException(status_code=422, detail="Could not determine audio duration.")
    # Demucs htdemucs: four 44.1 kHz stereo PCM_24 FLAC files.
    # Allow 5% encoding overhead, one extra second and 1 MiB for headers.
    seconds = min(math.ceil(duration) + 1, 1800)
    return math.ceil(seconds * 4 * 44100 * 2 * 3 * 1.05) + 1024 * 1024


def lock_capacity(db: Session) -> None:
    # Transaction-scoped; all API instances share this lock, including pooler connections.
    db.execute(text("SELECT pg_advisory_xact_lock(824390126)"))


def try_lock_capacity(db: Session) -> bool:
    acquired = db.scalar(text("SELECT pg_try_advisory_xact_lock(824390126)"))
    if not acquired:
        # Release the pool connection whilst waiting to retry.
        db.rollback()
    return bool(acquired)


async def acquire_capacity(db: Session) -> None:
    deadline = time.monotonic() + 30
    while not await run_in_threadpool(try_lock_capacity, db):
        if time.monotonic() >= deadline:
            raise HTTPException(status_code=503, detail="Storage is busy. Please retry.")
        await asyncio.sleep(0.1)


def reserve_capacity(db: Session, user_id: UUID, additional: int) -> None:
    # Read reservations before listing R2: a worker may finish while listing,
    # but its previously reserved bytes will still cover its output.
    total_reserved = db.scalar(select(func.coalesce(func.sum(AudioFileData.reserved_stem_bytes), 0)))
    user_reserved = db.scalar(
        select(func.coalesce(func.sum(AudioFileData.reserved_stem_bytes), 0))
        .where(AudioFileData.user_id == user_id)
    )
    user_recorded = db.scalar(
        select(func.coalesce(func.sum(AudioFileData.file_size_bytes), 0))
        .where(AudioFileData.user_id == user_id)
    )
    try:
        total_used, user_used = object_storage.usage_bytes(str(user_id))
    except StorageError as exc:
        raise HTTPException(status_code=503, detail="Could not verify storage capacity.") from exc

    if total_used + total_reserved + additional > settings.total_storage_limit_bytes:
        raise HTTPException(status_code=507, detail="Storage full")
    if max(user_used, user_recorded) + user_reserved + additional > settings.user_storage_limit_bytes:
        raise HTTPException(status_code=507, detail="Storage full")
