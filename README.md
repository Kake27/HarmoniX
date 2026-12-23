# HarmoniX - A Music Analysis and Stem Separation App

<div align="center">

![HarmoniX wordmark with a mint waveform icon](logo.png)

[![Python 3.10 and 3.11](https://img.shields.io/badge/Python-3.10%20%7C%203.11-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![React 19.x](https://img.shields.io/badge/React-19.x-087EA4.svg?logo=react&logoColor=white)](https://react.dev/)
[![TypeScript 6.x](https://img.shields.io/badge/TypeScript-6.x-3178C6.svg?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![PostgreSQL 18](https://img.shields.io/badge/PostgreSQL-18-4169E1.svg?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED.svg?logo=docker&logoColor=white)](https://docs.docker.com/compose/)
</div>

HarmoniX is a web app for analyzing music tracks.
Upload a track to estimate its BPM, musical key, and chord timeline. Separate it
into vocals, drums, bass, and other instruments, then mix the stems in sync and
adjust their playback speed in the browser. Export a custom stem mix as WAV, or generate a pitch-shift
preview of the original track.

## Tech Stack

<div align="center">

[![Node.js 22](https://img.shields.io/badge/Node.js-22-367E35.svg?logo=nodedotjs&logoColor=white)](https://nodejs.org/)
[![Vite](https://img.shields.io/badge/Vite-646CFF.svg?logo=vite&logoColor=white)](https://vite.dev/)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-087EA4.svg?logo=tailwindcss&logoColor=white)](https://tailwindcss.com/)
[![FastAPI](https://img.shields.io/badge/FastAPI-007B70.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Pydantic](https://img.shields.io/badge/Pydantic-B42A5D.svg?logo=pydantic&logoColor=white)](https://docs.pydantic.dev/)
[![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-B6291F.svg?logo=sqlalchemy&logoColor=white)](https://www.sqlalchemy.org/)
[![Celery](https://img.shields.io/badge/Celery-387522.svg?logo=celery&logoColor=white)](https://docs.celeryq.dev/)
[![Redis 7](https://img.shields.io/badge/Redis-7-DC382D.svg?logo=redis&logoColor=white)](https://redis.io/)
[![Nginx](https://img.shields.io/badge/Nginx-008249.svg?logo=nginx&logoColor=white)](https://nginx.org/)

</div>

| Layer | Technology |
| --- | --- |
| Browser | React, TypeScript, Vite, Tailwind CSS and the Web Audio API |
| API and audio utilities | Python 3.11, FastAPI, Uvicorn, librosa, SoundFile, and FFmpeg |
| Data | PostgreSQL, SQLAlchemy, and Alembic |
| Background processing | Celery with Redis as its broker and result backend |
| Inference | Separate FastAPI services for chord detection with LV-Chordia and stem separation with Demucs `htdemucs` (Python 3.11) |
| Local runtime | Docker Compose and Nginx, which serves the frontend and proxies `/api/` to FastAPI |

### Optional External Services (for deployment)

<div align="center">

[![Supabase (optional)](https://img.shields.io/badge/Supabase-Optional-16794E.svg?logo=supabase&logoColor=white)](https://supabase.com/)
[![Cloudflare R2 (optional)](https://img.shields.io/badge/Cloudflare_R2-Optional-B95000.svg?logo=cloudflare&logoColor=white)](https://developers.cloudflare.com/r2/)

</div>

| Service | Purpose | Default local setup |
| --- | --- | --- |
| Supabase Auth | Email/password sign-up and sign-in. FastAPI validates the signed-in identity before serving the user's library. | A single built-in user opens the app directly. |
| Supabase Database (Postgres) | Optional hosted database for storing user data, audio metadata, and audio analysis results. | The bundled Postgres service persists data in `postgres_data`. |
| Cloudflare R2 | Private object storage for original uploads and generated stems, with presigned links for browser access. | The API and worker share the `audio_data` Docker volume and FastAPI serves signed local media links. |

Auth, database, and file storage have separate settings. For example, you can
use Supabase sign-in with the bundled Postgres database and local audio storage.

## Running locally with Docker

### 1. Install the prerequisites

Install [Git](https://git-scm.com/install/) and
[Docker Desktop](https://docs.docker.com/get-docker/) on Windows or macOS. On
Linux, Docker Engine with the [Compose v2 plugin](https://docs.docker.com/compose/install/)
also works. Start Docker and check that Git, the Docker daemon, and Compose are
available from your terminal:

```sh
git --version
docker version
docker compose version
```

The Docker quickstart uses bundled runtimes for Python, Node.js, PostgreSQL,
Redis, and FFmpeg. The first build needs an internet connection to download
images and dependencies. LV-Chordia's pretrained weights ship with the
[pinned Python dependency](inference/lvchordia/requirements.txt), so the build
installs them into the image. Demucs downloads its four-stem weights at startup
when the cache is empty and stores them in the `demucs_models` volume.

**Disk space.** The previous Spleeter-based full stack used approximately 8.15 GB
of images. The Demucs stack has not yet been measured; the optional CUDA image
will require additional space. Allow for Docker's build cache, model weights,
and local audio and database volumes.

**Memory.** On a host with enough RAM, start with about **12 GiB for Docker**.
If longer tracks hit memory limits and the host has room, try **16 GiB**.
These are starting points for the full stack. Peak memory varies with track
length and concurrent jobs. See the [Docker Desktop resource settings](https://docs.docker.com/desktop/settings-and-maintenance/settings/)
or [WSL 2 memory settings](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)
if Docker Desktop uses WSL 2.

**GPU.** The default stack runs both models on CPU. A separate NVIDIA GPU
override builds a CUDA-enabled PyTorch image for Demucs and grants GPU access.
See [stem separation configuration](docs/stem-separation.md) for setup, memory
tuning and Modal deployment.

### 2. Clone and start the app

```sh
git clone https://github.com/Kake27/HarmoniX.git
cd HarmoniX
docker compose up -d --build
```

A fresh clone uses one local user, bundled Postgres, and local file storage
without an `.env` file or cloud credentials. Compose waits for Postgres, runs
`alembic upgrade head` through the one-shot `migrate` service, then starts the
API and worker. The Celery worker also waits for Redis and both inference
services to become healthy.

In Compose, `chord_service` runs LV-Chordia and `stream_separation_service`
runs Demucs by default.

Check startup from the repository root:

```sh
docker compose ps -a
docker compose logs --tail 100 migrate backend celery_worker chord_service stream_separation_service
```

An exit code of `0` for `migrate` is expected after it finishes. On the first
run, wait for the worker and inference services before submitting a job.

### 3. Open the app and analyze a track

1. Open [HarmoniX](http://localhost:5173). In local mode the library opens
   directly as the built-in user.
2. Select a short audio file, click **Upload track**, then click **Analyse track**.
   The app accepts WAV, MP3, FLAC, OGG, M4A, and AAC files up to 50 MiB.
3. Open the track in the library to follow its analysis. Once the stems are
   ready, use the mixer to play, mute, or adjust each stem. The detail page also
   includes the chord display, playback speed, pitch-shift preview, and original
   download. Use **Download mix (WAV)** in the Stem mixer to export the full
   track with the selected stem volumes and mutes.

Long tracks need more memory for stem separation. If Demucs runs out of memory,
the track can show `PARTIAL` when other analyzers succeed. Try a shorter clip
for your first run.

| Local URL | Purpose |
| --- | --- |
| [localhost:5173](http://localhost:5173) | Nginx serving Vite's production build. Compose maps host port `5173` to Nginx port `80`. |
| [localhost:8000/docs](http://localhost:8000/docs) | Interactive API documentation |
| [localhost:8000/api/v1/health](http://localhost:8000/api/v1/health) | API health endpoint |
| [localhost:8081](http://localhost:8081) | Redis Commander for inspecting the local Redis instance |

To inspect the bundled database, run `docker compose --profile tools up -d adminer`
and open [Adminer](http://localhost:8080). Use `db` for the server and `harmonix`
for both the username and database. The default password is `harmonix-local`
unless you configured `POSTGRES_PASSWORD`.

### 4. Stop, restart, or change settings

```sh
docker compose down
docker compose up -d --build
```

`docker compose down` stops the stack and preserves the named volumes. Adding
`-v` deletes the local database, audio files, and other volume data, including
the cached Demucs weights.

To customize the setup, copy [`.env.example`](.env.example) to `.env` or edit
your existing root `.env`. For the default Nginx proxy, set
`VITE_API_BASE_URL=/api/v1` or leave it unset. Rebuild after changing settings
so the frontend and backend pick them up together.

| Setting | How to use it |
| --- | --- |
| `AUTH_MODE` | Set as `local` to use the built-in user on localhost, even if Supabase credentials are present. Use `supabase` and set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` to use Supabase Auth for sign-in. The default `auto` selects Supabase when both credentials are configured and local auth when both are blank. |
| `DATABASE_URL` | Leave blank to use the local Postgres database. Set it as the PostgreSQL connection string to use Supabase Postgres or another external database. |
| `DATABASE_MIGRATIONS` | Leave blank to migrate bundled Postgres automatically. An explicit database URL defaults to manual migrations. Set `auto` to run migrations on that database at startup with a connection that can create and alter tables. |
| `STORAGE_BACKEND` | With `auto`, leave `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, and `R2_BUCKET_NAME` blank to use the local `audio_data` volume. Set all four to use R2, or set the backend to `r2` to require it. When using R2, configure the bucket's CORS policy to allow browser `GET` requests from your frontend origin. |

To apply migrations manually, run:

```sh
docker compose run --rm --no-deps --build backend alembic upgrade head
```

An existing library depends on the **same database records, user identity, and
storage backend**. To reopen a Supabase and R2 library, point the app at the
original database and bucket and sign in with the original account. The
[storage guide](docs/object-storage.md) explains how media references and signed
links work.

## Developement

### Project Architecture

![Sequence diagram showing track upload, queued analysis, storage of stems and results, and synchronized playback](harmonix-design.png)

The diagram shows playback from R2. In local mode, the API serves the audio from
the shared Docker volume using signed links.

| Path | Responsibility |
| --- | --- |
| [`frontend/src/`](frontend/src/) | Upload and library views, auth, analysis status polling, and a Web Audio stem mixer. |
| [`backend/app/api/`](backend/app/api/) | FastAPI routes for profiles, upload, library, analysis, signed media access, and pitch-shift previews. |
| [`backend/app/core/`](backend/app/core/) | User identity, database connections, Redis/Celery configuration, and the local/R2 storage adapter. |
| [`backend/app/processing/analysis/`](backend/app/processing/analysis/) and [`backend/app/tasks/`](backend/app/tasks/) | BPM and key analyzers, plus the Celery task that runs the analysis pipeline and stores its outputs. |
| [`inference/`](inference/) | LV-Chordia and Demucs model services, each with its own dependencies and Docker image. |
| [`backend/alembic/`](backend/alembic/) | Versioned schema migrations for both local and hosted PostgreSQL. |

1. The browser sends the upload to `POST /api/v1/audio`. FastAPI validates it,
   stores the audio bytes, and saves metadata and the storage reference in
   PostgreSQL under the current user's ID.
2. **Analyse** submits the saved audio ID to `POST /api/v1/analyse`. FastAPI
   checks ownership, marks the analysis `QUEUED`, and sends a Celery task through
   Redis. The browser polls for progress while the task runs.
3. The worker downloads the original, runs librosa-based BPM and key analysis,
   and calls LV-Chordia and Demucs. Demucs returns a ZIP of 24-bit FLAC
   stems. The worker stores the stems as child audio records, saves the results,
   and records `COMPLETED`, `PARTIAL`, or `FAILED`.
4. The detail page reads the saved results and requests short-lived links for
   the stems. The browser decodes them with Web Audio and plays them together
   with independent volume controls and a shared playback speed set in the
   browser. For a pitch-shift preview, `POST /api/v1/audio/{audio_id}/transpose`
   reads the original and streams a temporary WAV.

See the [audio library documentation](docs/audio-library.md) for the API
routes.

| Analysis status | Meaning |
| --- | --- |
| `PENDING` | The track is saved and has no analysis result or queued job. |
| `QUEUED` | The job is waiting for a worker. |
| `PROCESSING` | A worker is analyzing the track. |
| `COMPLETED` | All requested analyzers succeeded. |
| `PARTIAL` | Some analyzers succeeded and others failed. |
| `FAILED` | The job failed or produced no usable analysis results. |

### Develop outside the app containers

#### Run Vite on the host

Use Node.js 22 for the frontend. To keep the API and worker in Docker, set
`LOCAL_MEDIA_BASE_URL=http://localhost:8000` in the root `.env` so the browser
can follow signed local media links. If the Nginx frontend is running, stop it
to free port 5173. From the repository root, run the following:

```sh
docker compose stop frontend
docker compose up -d --build backend celery_worker
```

For the default local user, set these values in `frontend/.env.local`:

```dotenv
VITE_AUTH_MODE=local
VITE_API_BASE_URL=http://localhost:8000/api/v1
```

From a terminal at the repository root, start Vite:

```sh
cd frontend
npm ci
npm run dev -- --host localhost --port 5173 --strictPort
```

Open [localhost:5173](http://localhost:5173), the default allowed frontend
origin. For Supabase sign-in, use `VITE_AUTH_MODE=supabase` and set
`VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY` to match the backend.

#### Run the API and worker on the host

Use Python 3.11 and have FFmpeg available on your PATH. The commands below use a
Linux or macOS shell. On Windows, the Vite-only setup above keeps the worker
in Docker. See [Celery's platform support](https://docs.celeryq.dev/en/stable/faq.html#does-celery-support-windows).

You can keep Postgres, Redis, and both models in Docker. Create
`compose.dev.yaml` in the repository root with this loopback-only Postgres
port mapping:

```yaml
services:
  db:
    ports:
      - "127.0.0.1:5432:5432"
```

From the repository root, stop any containerized app processes and start the
dependencies:

```sh
docker compose stop frontend backend celery_worker
docker compose -f docker-compose.yml -f compose.dev.yaml up -d --build --wait db redis chord_service stream_separation_service
```

Use [`backend/.env.example`](backend/.env.example) as a reference for
`backend/.env`. For a local stack, use the values below and leave the R2
settings blank. If you customized `POSTGRES_PASSWORD` when initializing your
database volume, use that password in the connection string.

```dotenv
AUTH_MODE=local
DATABASE_URL=postgresql+psycopg://harmonix:harmonix-local@127.0.0.1:5432/harmonix
FRONTEND_URL=http://localhost:5173
STORAGE_BACKEND=auto
LOCAL_STORAGE_DIR=audio_data
LOCAL_MEDIA_BASE_URL=http://localhost:8000
REDIS_URL=redis://127.0.0.1:6379/0
DETECT_CHORDS_URL=http://127.0.0.1:8001
SEPARATE_STEMS_URL=http://127.0.0.1:8002
```

Set up the virtual environment, apply migrations, and start the API:

```sh
cd backend
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m uvicorn app.main:app --reload --port 8000
```

In a second terminal, start Celery from the same `backend/` directory so the API
and worker use the same `.env` and local audio directory:

```sh
cd backend
source .venv/bin/activate
python -m celery -A app.core.celery_app.app worker --loglevel=info
```

Start Vite with the frontend settings above. The host-run API stores new files
in `backend/audio_data/`. The Compose quickstart stores its files in the Docker
volume.

### Test Suites

<div align="center">

[![Python unittest](https://img.shields.io/badge/Python-unittest-3776AB.svg?logo=python&logoColor=white)](https://docs.python.org/3/library/unittest.html)
[![Vitest](https://img.shields.io/badge/Vitest-426E38.svg?logo=vitest&logoColor=white)](https://vitest.dev/)
[![Testing Library](https://img.shields.io/badge/Testing_Library-C53439.svg?logo=testinglibrary&logoColor=white)](https://testing-library.com/)

</div>

| Suite | Coverage |
| --- | --- |
| [Backend](backend/tests/) | Python `unittest` and FastAPI TestClient cover local and Supabase auth, CORS, upload, library filtering and ownership, deletion, storage and signed media access, analysis and Celery task behavior, audio metadata, and pitch-shift previews. |
| [Frontend](frontend/src/) | Vitest, Testing Library, and jsdom cover auth and route guards, API calls, uploads, the library and detail views, media controls, and the synchronized stem mixer. |
| [Demucs](inference/demucs/tests/) | Python `unittest` covers model initialization, segment settings, CUDA availability, and ZIP output containing four decodable, aligned 24-bit FLAC stems. Inference is mocked. |

Start each test suite in a fresh terminal at the repository root. For the
backend, use Python 3.11. The test process needs configuration values at import
time. Use the placeholders in [`backend/.env.example`](backend/.env.example) as your
`backend/.env` for tests. The suite mocks external services and database access
so the placeholder credentials are sufficient.

```sh
cd backend
python -m venv .venv
# macOS/Linux activation
source .venv/bin/activate
# PowerShell activation instead: .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

For the frontend, use Node.js 22. Set `VITE_API_BASE_URL=/api/v1` for the test
process or in `frontend/.env`, then run:

```sh
cd frontend
npm ci
npm test
npm run build
npm run lint
```

For Demucs, use the default separation service and mount the test directory:

```sh
docker compose run --rm --no-deps --build -v "${PWD}/inference/demucs/tests:/app/tests:ro" stream_separation_service python -m unittest discover -s tests -v
```

### GitHub Actions

The [Docker build workflow](.github/workflows/docker-build.yml) runs on pushes,
pull requests, and manual dispatch. It validates Compose and builds the
configured application images using the example settings:

```sh
docker compose --env-file .env.example config --quiet
docker compose --env-file .env.example build --pull --progress plain
```

The workflow is a configuration and image-build check. Run the test suites above
locally to verify behavior changes.

## License and Credits

HarmoniX's project-wide license is currently unspecified.

- Hybrid Transformer Demucs (`htdemucs`) powers four-stem separation. [Demucs](https://github.com/adefossez/demucs)
- Earlier versions used Deezer Research's [Spleeter](https://github.com/deezer/spleeter) for stem separation.
- OpenMIRLab's pretrained models power timestamped chord recognition. [LV-Chordia](https://github.com/openmirlab/lv-chordia)
