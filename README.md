# HarmoniX - A Music Stem Separation App
![](logo.png)

HarmoniX is a web based app for analyzing music tracks and songs.
Upload a track to estimate its BPM, musical key, and chord timeline. Separate it
into vocals, drums, bass, and other instruments, then mix the stems in sync or
preview a pitch-shifted version of the original.

## Tech stack

| Layer | Technology |
| --- | --- |
| Browser | React, TypeScript, Vite, Tailwind CSS and the Web Audio API |
| API and audio utilities | Python 3.11, FastAPI, Uvicorn, librosa, SoundFile, and FFmpeg |
| Data | PostgreSQL, SQLAlchemy, and Alembic |
| Background processing | Celery with Redis as its broker and result backend |
| Inference | Separate FastAPI services for LV-Chordia for time-based chord detection and Spleeter for stem separation |
| Local runtime | Docker Compose and Nginx, which serves the frontend and proxies `/api/` to FastAPI |

### Optional external services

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
images and dependencies. Spleeter downloads its model weights at first startup
and caches them in the `spleeter_models` volume.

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
   download.

Long tracks need more memory for stem separation. If Spleeter runs out of memory,
the track can show `PARTIAL` when other analyzers succeed. Try a shorter clip
for your first run.

| Local URL | Purpose |
| --- | --- |
| [localhost:5173](http://localhost:5173) | Web frontend |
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
the cached Spleeter weights.

To customize the setup, copy [`.env.example`](.env.example) to `.env` or edit
your existing root `.env`. For the default Nginx proxy, set
`VITE_API_BASE_URL=/api/v1` or leave it unset. Rebuild after changing settings
so the frontend and backend pick them up together.

| Setting | How to use it |
| --- | --- |
| `AUTH_MODE` | Set as `local` to use the built-in user on localhost, even if Supabase credentials are present. Use `supabase` and set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` tp use Supabase Auth for sign in. The default `auto` selects Supabase when both credentials are configured and local auth when both are blank. |
| `DATABASE_URL` | Leave blank to use the local Postgres database. Set it as the PostgreSQL connection string to use Supabase Postgres or another external database. |
| `DATABASE_MIGRATIONS` | Leave blank to migrate bundled Postgres automatically. An explicit database URL defaults to manual migrations. Set `auto` to run migrations on that database at startup with a connection that can create and alter tables. |
| `STORAGE_BACKEND` | Leave at `auto` with all four `R2_*` settings blank for using the local `audio_data` Docker volume. Set all four R2 settings to use a private bucket. Use `r2` to enforce it and allow browser GET requests from your frontend origin in the bucket's CORS policy. |

To apply migrations manually, run:

```sh
docker compose run --rm --no-deps --build backend alembic upgrade head
```

An existing library depends on the **same database records, user identity, and
storage backend**. To reopen a Supabase and R2 library, point the app at the
original database and bucket and sign in with the original account. The
[storage guide](docs/object-storage.md) explains how media references and signed
links work.

## For Developers

### Project architecture
![](harmonix-design.png)

| Path | Responsibility |
| --- | --- |
| [`frontend/src/`](frontend/src/) | Upload and library views, auth, analysis status polling, and a Web Audio stem mixer. |
| [`backend/app/api/`](backend/app/api/) | FastAPI routes for profiles, upload, library, analysis, signed media access, and transposition. |
| [`backend/app/core/`](backend/app/core/) | User identity, database connections, Redis/Celery configuration, and the local/R2 storage adapter. |
| [`backend/app/processing/analysis/`](backend/app/processing/analysis/) and [`backend/app/tasks/`](backend/app/tasks/) | BPM and key analyzers, plus the Celery task that runs the analysis pipeline and stores its outputs. |
| [`inference/`](inference/) | LV-Chordia and Spleeter model services, each with its own dependencies and Docker image. |
| [`backend/alembic/`](backend/alembic/) | Versioned schema migrations for both local and hosted PostgreSQL. |

1. The browser sends the upload to `POST /api/v1/audio`. FastAPI validates it,
   stores the audio bytes, and saves metadata and the storage reference in
   PostgreSQL under the current user's ID.
2. **Analyse** submits the saved audio ID to `POST /api/v1/analyse`. FastAPI
   checks ownership, marks the analysis `QUEUED`, and sends a Celery task through
   Redis. The browser polls for progress while the task runs.
3. The worker downloads the original, runs librosa-based BPM and key analysis,
   and calls LV-Chordia and Spleeter. Spleeter returns a ZIP of 24-bit FLAC
   stems. The worker stores the stems as child audio records, saves the results,
   and records `COMPLETED`, `PARTIAL`, or `FAILED`.
4. The detail page reads the saved results and requests short-lived links for
   the stems. The browser decodes them with Web Audio and plays them together
   with independent gain controls. The pitch-shift route reads the original
   and streams a temporary WAV preview.

See the [audio library documentation](docs/audio-library.md) for the API
routes and status behavior.

### Test suites

| Suite | Coverage |
| --- | --- |
| [Backend](backend/tests/) | Python `unittest` and FastAPI TestClient cover local and Supabase auth, CORS, upload, library filtering and ownership, deletion, storage and signed media access, analysis and Celery task behavior, audio metadata, and transposition. |
| [Frontend](frontend/src/) | Vitest, Testing Library, and jsdom cover auth and route guards, API calls, uploads, the library and detail views, media controls, and the synchronized stem mixer. |
| [Spleeter](inference/spleeter/tests/) | Python `unittest` covers model-cache initialization and reuse, recovery from an incomplete cache, and ZIP output containing decodable 24-bit FLAC. The separator is mocked for the FLAC test. |

Run each command block from the repository root. For the backend, use Python
3.11. The test process needs configuration values at import time. You can use
the placeholders in [`backend/.env.example`](backend/.env.example) as your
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

For Spleeter, use the Python 3.10 service image. Mount the test directory to
make the suite available inside the container.

```sh
docker compose run --rm --no-deps --build -v "${PWD}/inference/spleeter/tests:/app/tests:ro" stream_separation_service python -m unittest discover -s tests -v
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
