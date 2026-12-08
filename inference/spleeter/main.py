from contextlib import asynccontextmanager
import logging
import shutil
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import AsyncIterator, Union

import numpy as np
import requests
import soundfile
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from spleeter.audio import Codec
from spleeter.audio.ffmpeg import FFMPEGProcessAudioAdapter
from spleeter.model.provider import ModelProvider
from spleeter.separator import Separator
from spleeter.utils.configuration import load_configuration
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

MODEL_DESCRIPTOR = "spleeter:4stems"
STEM_NAMES = ("vocals", "drums", "bass", "other")
MAX_SEPARATION_DURATION_SECONDS = 1800.0

_separator: Separator | None = None
_separator_lock = threading.Lock()


class _Flac24AudioAdapter(FFMPEGProcessAudioAdapter):
    def save(
        self,
        path: Union[Path, str],
        data: np.ndarray,
        sample_rate: float,
        codec: Codec = None,
        bitrate: str = None,
    ) -> None:
        if codec == Codec.FLAC:
            soundfile.write(
                path,
                data,
                int(sample_rate),
                format="FLAC",
                subtype="PCM_24",
            )
            return

        super().save(path, data, sample_rate, codec, bitrate)


def _ensure_model_weights() -> Path:
    model_name = load_configuration(MODEL_DESCRIPTOR)["model_dir"]
    model_directory = Path(ModelProvider.DEFAULT_MODEL_PATH) / model_name
    probe_path = model_directory / ModelProvider.MODEL_PROBE_PATH

    if model_directory.exists() and not probe_path.is_file():
        logger.warning(
            "Removing incomplete Spleeter model cache at %s",
            model_directory,
        )
        shutil.rmtree(model_directory)

    was_cached = probe_path.is_file()
    model_path = Path(ModelProvider.default().get(model_name))
    if not (model_path / ModelProvider.MODEL_PROBE_PATH).is_file():
        raise RuntimeError(f"Spleeter model cache is incomplete: {model_path}")

    if was_cached:
        logger.info("Using cached Spleeter model at %s", model_path)
    else:
        logger.info("Spleeter model is ready at %s", model_path)
    return model_path


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await run_in_threadpool(_ensure_model_weights)
    yield


app = FastAPI(title="Harmonix Stem Separation API", lifespan=lifespan)


def _get_separator() -> Separator:
    global _separator
    if _separator is None:
        _separator = Separator("spleeter:4stems", multiprocess=False)
    return _separator


def _cleanup_dir(directory: Path) -> None:
    shutil.rmtree(directory, ignore_errors=True)


def _run_separation(input_path: Path, output_dir: Path, zip_path: Path) -> None:
    with _separator_lock:
        separator = _get_separator()
        separator.separate_to_file(
            audio_descriptor=str(input_path),
            destination=str(output_dir),
            audio_adapter=_Flac24AudioAdapter(),
            duration=MAX_SEPARATION_DURATION_SECONDS,
            codec="flac",
            filename_format="{instrument}.{codec}",
            synchronous=True,
        )

    stem_files = sorted(output_dir.glob("*.flac"))
    if not stem_files:
        raise RuntimeError("Spleeter produced no stem files.")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as archive:
        for stem_file in stem_files:
            archive.write(stem_file, arcname=stem_file.name)


@app.get("/spleeter_health")
def spleeter_health():
    return {"status": "service online"}


@app.post("/separate")
async def separate_stems(request: Request):
    content_type = request.headers.get("content-type", "")
    work_dir = Path(tempfile.mkdtemp(prefix="spleeter_"))
    input_path = work_dir / "input_audio"
    output_dir = work_dir / "stems"
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = work_dir / "stems.zip"
    handed_off = False

    try:
        if "application/json" in content_type:
            payload = await request.json()
            audio_url = payload.get("audio_url")
            if not audio_url:
                raise HTTPException(status_code=400, detail="Missing audio_url")
            response = requests.get(audio_url, stream=True, timeout=60)
            if response.status_code != 200:
                raise HTTPException(status_code=400, detail="Could not fetch audio from URL")
            with input_path.open("wb") as f:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    f.write(chunk)
        else:
            body = await request.body()
            if not body:
                raise HTTPException(status_code=400, detail="Empty audio content")
            input_path.write_bytes(body)

        await run_in_threadpool(_run_separation, input_path, output_dir, zip_path)

        handed_off = True
        return FileResponse(
            path=zip_path,
            media_type="application/zip",
            filename="stems.zip",
            background=BackgroundTask(_cleanup_dir, work_dir),
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Stem separation failed")
        raise HTTPException(status_code=500, detail="Stem separation failed.") from exc
    finally:
        if not handed_off:
            _cleanup_dir(work_dir)
