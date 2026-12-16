# Harmonix

For an implementation-focused project map, API/data-flow details, test
commands, and known gaps, see [AGENTS.md](./AGENTS.md).

## Run with Docker Compose

Docker Compose builds and runs the React frontend, FastAPI backend, Celery
worker, PostgreSQL, Redis, chord service, and Spleeter service. Local audio and
database files use separate Docker volumes. Supabase Auth remains external, and
Cloudflare R2 is optional.

1. Copy `.env.example` to `.env`.
2. Set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` to your Supabase Auth
   project values. Leave `DATABASE_URL` blank to use the bundled Postgres
   database, or set it to an existing external database URL with a URL-encoded
   password.
3. Leave all four `R2_*` settings blank for local storage, or set all four to use
   a private R2 bucket and configure its CORS for the browser origin.
4. Start the stack:

   ```sh
   docker compose up --build
   ```

Compose runs `alembic upgrade head` for the bundled database before starting
FastAPI and Celery. For a Supabase or other external `DATABASE_URL`, set
`DATABASE_MIGRATIONS=auto` to apply migrations on startup. Leave it blank or set
it to `manual` to manage that database yourself:

```sh
docker compose run --rm --no-deps --build backend alembic upgrade head
```

Use a PostgreSQL connection URL with schema migration permissions. If the app
tables were created outside Alembic, compare the schema with the revisions
before enabling automatic migrations. Check startup errors with
`docker compose logs migrate`.

The Spleeter service downloads its 4-stem model on first startup into the
persistent `spleeter_models` volume. Later starts reuse the cached weights.
`docker compose down` preserves the volume; `docker compose down -v` removes it.

Open <http://localhost:5173>. The API is also available at
<http://localhost:8000> and its health endpoint is
<http://localhost:8000/api/v1/health>.

The Supabase URL and publishable key are public frontend configuration, not
secrets. Keep database passwords and R2 secret keys private; do not commit `.env`.
`docker compose down` preserves the `audio_data` and `postgres_data` volumes.
The `-v` option deletes those volumes and their data. See [audio object storage](./docs/object-storage.md)
for setup and storage mode details.

To inspect local Postgres in a browser, run `docker compose --profile tools up -d adminer`
and open <http://localhost:8080>. Use `db` as the server and `harmonix` as the user
and database. The default local password is `harmonix-local`.

GitHub Actions validates the Compose configuration and builds the Compose images
on pushes and pull requests. The validation uses `.env.example` placeholders and
does not publish images or require production credentials.

## Run backend tests

Install the backend dependencies, then run the test suite from the `backend`
directory:

```sh
python -m unittest discover -s tests -v
```

The standard suite uses mocked Supabase and R2 boundaries and does not require
production credentials or a live database.

## Run frontend checks

Install the frontend dependencies, then run its unit tests and production
type-check/build from the `frontend` directory:

```sh
npm ci
npm test
npm run build
```

Frontend tests mock Supabase, API requests, and browser media playback, so they
do not require live services or audio assets.
