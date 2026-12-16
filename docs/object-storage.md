# Audio object storage

The authenticated API writes the audio object first, then saves an `audio_files`
row with a stable `storage_url`. R2 uses `s3://bucket/key`. Local storage uses
`local:///key`. Expiring media URLs are generated on request.

## Local development

1. Copy the root `.env.example` to `.env` and set your Supabase Auth URL and
   publishable key. Leave `DATABASE_URL` blank for the bundled Postgres database.
2. Leave `STORAGE_BACKEND=auto` and all four `R2_*` settings blank. Use a
   development database for the local records.
3. For a fresh bundled database, run `docker compose up -d --wait db`. Apply the
   schema with `docker compose run --rm --no-deps --build backend alembic upgrade head`.
4. Run `docker compose up --build` from the repository root. FastAPI and
   Celery share the `audio_data` volume for originals and generated stems.
5. Open <http://localhost:5173>. Upload and analyze a track, then verify its
   original download and stem playback on the detail page.

`docker compose down` preserves the local files and local database.
`docker compose down -v` deletes both Docker volumes. Metadata in an external
database stays there.

Outside Compose, set the same `LOCAL_STORAGE_DIR` for FastAPI and Celery. It
defaults to `audio-data` relative to the process working directory. Set
`LOCAL_MEDIA_BASE_URL` to the browser-facing FastAPI origin when running the
frontend on a separate origin without a proxy. Leave it blank for the standard
Compose proxy.

The authenticated `GET /api/v1/audio/{audio_id}/access-url` checks ownership and
returns a signed URL valid for 15 minutes. For local storage, the URL points to
FastAPI, which verifies the signature and serves the file with byte-range support.
The default signing key is generated per API process, so restarting the API
invalidates outstanding local URLs. Set a strong backend-only
`LOCAL_MEDIA_SIGNING_SECRET` if URLs must work across API processes or restarts.

## Cloudflare R2

Create a private bucket and set all four backend environment variables:

```env
R2_ACCOUNT_ID=your-cloudflare-account-id
R2_ACCESS_KEY_ID=your-r2-access-key-id
R2_SECRET_ACCESS_KEY=your-r2-secret-access-key
R2_BUCKET_NAME=your-private-bucket
```

All four values select R2 in `auto` mode. Partial configuration fails at startup
and names the missing variables. Set `STORAGE_BACKEND=r2` to require all four
even when every value is absent. R2 connection and authentication errors are
reported as storage errors. Each deployment selects one provider. To read
existing records, use the provider that stored their files.

The authenticated `GET /api/v1/audio/{audio_id}/access-url` endpoint returns a
15-minute R2 presigned GET URL for `inline` playback or `attachment` download.
Configure bucket CORS to allow `GET` from the browser origin.

The upload endpoint returns success only after both object upload and database
metadata creation succeed. It streams request chunks through a bounded temporary
file and enforces the same 50 MB limit as direct analysis. After storing the
object, the API reads duration, sample rate, and channel count from the original
audio and includes any values it can determine in the `audio_files` row. It uses
SoundFile first and audioread as a fallback; fields unavailable from both remain
`NULL`. The existing
`POST /api/v1/analyse` endpoint still accepts a multipart `file`; it also accepts
an `audio_id` form field to analyze a previously stored, user-owned object.
