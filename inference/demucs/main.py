from contextlib import asynccontextmanager
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import AsyncIterator

import requests
import soundfile
import torch

from demucs.api import Separator
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

MODEL_NAME = "htdemucs"
MODEL_DESCRIPTOR = f"demucs:{MODEL_NAME}"
MAX_SEGMENT_SECONDS = 7.8

STEM_NAMES = (
    "vocals",
    "drums",
    "bass",
    "other",
)

MAX_SEPARATION_DURATION_SECONDS = 1800

DEVICE = os.getenv(
    "DEMUCS_DEVICE",
    "cuda" if torch.cuda.is_available() else "cpu",
)

_separator: Separator | None = None
_separator_lock = threading.Lock()

def _get_separator() -> Separator:
    global _separator

    if _separator is None:
        raw_segment = os.getenv("DEMUCS_SEGMENT_SECONDS", "").strip()
        segment = float(raw_segment) if raw_segment else None
        if segment is not None and not 0 < segment <= MAX_SEGMENT_SECONDS:
            raise ValueError("DEMUCS_SEGMENT_SECONDS must be between 0 and 7.8 (exclusive of 0).")

        jobs = int(os.getenv("DEMUCS_JOBS", "0"))
        if jobs < 0:
            raise ValueError("DEMUCS_JOBS must be non-negative.")

        if DEVICE not in {"cpu", "cuda"}:
            raise ValueError("DEMUCS_DEVICE must be cpu or cuda.")
        if DEVICE == "cuda":
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA requested but unavailable; check the PyTorch build and GPU access.")
            # Fail during startup if the CUDA wheel/driver cannot execute a kernel.
            torch.zeros(1, device="cuda")

        logger.info(
            "Loading Demucs model %s on %s (segment=%s, jobs=%s)",
            MODEL_NAME,
            DEVICE,
            segment if segment is not None else "model default",
            jobs,
        )

        _separator = Separator(
            model=MODEL_NAME,
            device=DEVICE,
            shifts=1,
            overlap=0.25,
            split=True,
            segment=segment,
            jobs=jobs,
        )

    return _separator

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Download and load the model during startup.
    await run_in_threadpool(_get_separator)

    logger.info("Demucs inference service ready")

    yield

app = FastAPI(
    title="Harmonix Stem Separation Service",
    lifespan=lifespan
)

def _cleanup_dir(directory: Path) -> None:
    shutil.rmtree(directory, ignore_errors=True)

def _run_separation(
    input_path: Path,
    output_dir: Path,
    zip_path: Path,
) -> None:

    with _separator_lock, torch.inference_mode():
        separator = _get_separator()

        # Decode supported input formats and preserve the previous
        # service's maximum processing duration.
        decoded_path = input_path.parent / "decoded.wav"

        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel", "error",
                "-y",
                "-i", str(input_path),
                "-t", str(MAX_SEPARATION_DURATION_SECONDS),
                "-ac", str(separator.audio_channels),
                "-ar", str(separator.samplerate),
                "-c:a", "pcm_f32le",
                str(decoded_path),
            ],
            check=True,
        )

        _, stems = separator.separate_audio_file(decoded_path)

        if set(stems) != set(STEM_NAMES):
            raise RuntimeError("Demucs returned unexpected stems")

        # Apply a shared gain only if necessary to prevent clipping.
        # Preserve relative volumes between the individual stems.
        peak = max(
            stem.abs().max().item()
            for stem in stems.values()
        )

        gain = 1.0 / max(1.0, peak)

        for stem_name in STEM_NAMES:
            audio = (
                stems[stem_name]
                .detach()
                .cpu()
                .numpy()
                .T
            )

            soundfile.write(
                output_dir / f"{stem_name}.flac",
                audio * gain,
                separator.samplerate,
                format="FLAC",
                subtype="PCM_24",
            )

    with zipfile.ZipFile(
        zip_path,
        "w",
        compression=zipfile.ZIP_STORED,
    ) as archive:

        for stem_name in STEM_NAMES:
            stem_file = output_dir / f"{stem_name}.flac"

            archive.write(
                stem_file,
                arcname=stem_file.name,
            )

@app.get("/demucs_health")
@app.get("/stem_separation_health")
def service_health():
    return {"status": "service online"}


@app.post("/separate")
async def separate_stems(request: Request):

    content_type = request.headers.get("content-type", "")

    work_dir = Path(
        tempfile.mkdtemp(prefix="demucs_")
    )

    input_path = work_dir / "input_audio"
    output_dir = work_dir / "stems"
    zip_path = work_dir / "stems.zip"

    output_dir.mkdir(parents=True, exist_ok=True)

    handed_off = False

    try:
        if "application/json" in content_type:

            payload = await request.json()
            audio_url = payload.get("audio_url")

            if not audio_url:
                raise HTTPException(
                    status_code=400,
                    detail="Missing audio_url",
                )

            with requests.get(
                audio_url,
                stream=True,
                timeout=60,
            ) as response:

                if response.status_code != 200:
                    raise HTTPException(
                        status_code=400,
                        detail="Could not fetch audio from URL",
                    )

                with input_path.open("wb") as f:
                    for chunk in response.iter_content(
                        chunk_size=1024 * 1024
                    ):
                        f.write(chunk)

        else:
            body = await request.body()

            if not body:
                raise HTTPException(
                    status_code=400,
                    detail="Empty audio content",
                )

            input_path.write_bytes(body)

        await run_in_threadpool(
            _run_separation,
            input_path,
            output_dir,
            zip_path,
        )

        response = FileResponse(
            path=zip_path,
            media_type="application/zip",
            filename="stems.zip",
            headers={"X-Harmonix-Stem-Model": MODEL_DESCRIPTOR},
            background=BackgroundTask(
                _cleanup_dir,
                work_dir,
            ),
        )

        handed_off = True

        return response

    except HTTPException:
        raise

    except Exception as exc:
        logger.exception("Demucs stem separation failed")

        raise HTTPException(
            status_code=500,
            detail="Stem separation failed.",
        ) from exc

    finally:
        if not handed_off:
            _cleanup_dir(work_dir)

