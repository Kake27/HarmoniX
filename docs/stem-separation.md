# Stem separation

Demucs 4.1.0 (`htdemucs`) is the four-stem separator. It exposes
`POST /separate`, `GET /stem_separation_health` and `GET /demucs_health` on port 8002 and returns a ZIP with
`vocals.flac`, `drums.flac`, `bass.flac`, and `other.flac` (24-bit PCM FLAC).
The worker records `X-Harmonix-Stem-Model` from the response, defaulting to
`demucs:htdemucs` if a response omits the header.

## Local CPU or NVIDIA GPU

Default (no GPU required):

```sh
docker compose up -d --build
```

For NVIDIA GPU inference on a compatible Docker host, use the GPU override:

```sh
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

This installs the CUDA 13.2 PyTorch wheel rather than the CPU wheel, exposes
the GPU to the container, and requires `DEMUCS_DEVICE=cuda`. On Windows,
Docker Desktop needs the WSL 2 backend and a compatible NVIDIA driver. Verify:

```sh
docker compose exec stream_separation_service python -c "import torch; print(torch.version.cuda); print(torch.cuda.is_available()); print(torch.cuda.get_device_name(0))"
```

An explicit CUDA request fails startup if CUDA is unavailable; it does not
silently run on CPU. LV-Chordia remains CPU-only.

## Memory tuning

Set these in the root `.env` for Compose, or the process environment for direct
Uvicorn execution:

| Variable | Default | Meaning |
| --- | --- | --- |
| `DEMUCS_SEGMENT_SECONDS` | blank (model default) | Maximum inference window; try `6`, then `4` or `3` if OOM. HTDemucs supports at most 7.8 seconds. Smaller windows may affect quality. |
| `DEMUCS_JOBS` | `0` | Sequential segment processing. Positive values create concurrent CPU segment workers and can increase RAM consumption. |

Demucs splits automatically with 25% overlap and one shift. Segment count is
determined by track length, window length and overlap, rather than a fixed
number of segments. Reducing the window does not eliminate full-track buffers
or guarantee a fixed memory ceiling. Keep jobs at zero when memory is tight.

Recreate the service after changing settings (include the GPU override if used):

```sh
docker compose up -d stream_separation_service
```

## Existing tracks

Previously separated tracks retain their existing stems and model metadata.
Use full analysis to regenerate a track with Demucs.

## Modal GPU deployment

From the repository root using an authenticated Modal CLI:

```sh
modal deploy inference/demucs/modal_deploy.py
```

The deployment builds the same Dockerfile with the CUDA PyTorch wheel, caches
weights at image build, requests a T4 GPU, requires proxy authentication, and
sets `DEMUCS_DEVICE=cuda`. It scales from zero to one container. Set a zero
out-of-pocket spend limit before testing. Use the generated URL as the stem
upstream in your OCI proxy and leave the existing `SEPARATE_STEMS_URL` pointed
at that proxy. Proxy tokens remain server-side. If deploying both services with
an external combined deployment script, keep using that script rather than
creating a second Demucs deployment. Remove only any obsolete separation
endpoint; retain the shared app if it also serves LV-Chordia.

The existing worker has a 300-second HTTP timeout; Modal web functions return a
result redirect after 150 seconds. Benchmark cold and warm requests, since the
worker does not currently follow those redirects. CPU/GPU builds and live cloud
execution should be verified before public rollout.
