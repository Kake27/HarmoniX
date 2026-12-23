# Audio library and persisted analysis

The authenticated backend is the source of truth for audio metadata and analysis
results. The library endpoint returns only audio owned by the authenticated
Supabase user, in newest-first order:

- `GET /api/v1/audio?limit=50&offset=0`
- `GET /api/v1/audio/{audio_id}`
- `GET /api/v1/audio/{audio_id}/access-url?disposition=inline`
- `GET /api/v1/audio/{audio_id}/access-url?disposition=attachment`
- `POST /api/v1/audio/{audio_id}/transpose`
- `DELETE /api/v1/audio/{audio_id}`

The detail endpoint returns the latest saved analysis and does not trigger
processing. It includes metadata for child stem files owned by the same user.
An audio file without an analysis row is reported as `PENDING`.
The access URL endpoint verifies ownership and creates a 15-minute signed URL
for inline access or attachment download from the active storage backend. Signed URLs
are temporary and are not persisted in the database or browser storage.

The transpose endpoint accepts `{"semitones": -6}` through
`{"semitones": 6}`, reads an owned original from storage, and streams a
temporary WAV preview. It preserves the source sample rate and channels,
rejects files larger than 50 MiB or longer than 10 minutes, and does not save
the transformed audio to object storage or the database.
Analysis requests for a stored audio file enqueue background analysis and
return a `QUEUED` response. The frontend refreshes the detail record while the
analysis status is `QUEUED` or `PROCESSING`; the worker persists the analyzer
results and a terminal `COMPLETED`, `PARTIAL`, or `FAILED` status. Successful
stem separation creates child `audio_files` records linked by
`parent_audio_id`. When the detail page requests stem generation specifically,
the worker runs only the stem separator, preserves existing analyzer results,
and skips separation if successful stem results and child records already
exist. The general analysis and retry actions continue to run the full pipeline.
The Demucs service writes each stem as 24-bit
PCM FLAC for compatibility with common audio decoders. New results record the
actual separator model; existing saved results are not relabeled or regenerated
automatically.

Deleting an audio file requires an authenticated owner. The endpoint removes
the selected file and its recursively derived tracks owned by the same user,
including their stored objects, audio metadata, and analysis records. If object
storage cleanup fails, database records are retained and the request returns
an error so deletion can be retried. The detail page asks for confirmation
before sending the request.

## Database update

After deploying the code, apply the additive Alembic revision from the backend
directory:

```powershell
alembic upgrade head
```

The revision adds nullable `status`, `results` (JSONB), and `error_message`
columns to `audio_analysis`. Existing audio and analysis rows are preserved;
legacy analysis rows without a status are surfaced as completed when they have
saved BPM/key values, otherwise as pending. Downgrading removes the new analysis
detail fields, including persisted analyzer JSON, so do not downgrade after
relying on those results without first exporting them.

## Frontend

The protected home page fetches the user's library on mount and supports
pagination. Selecting an item opens `/audio/{audio_id}`. The detail page fetches
the record independently, so direct navigation and refresh work without
navigation state or browser-persisted metadata.

The detail page downloads each available stem from its short-lived signed
URL, decodes the files with Web Audio, and starts them in sync through separate
gain controls. Stem levels default to 100%; the Stem mixer panel only adjusts
each stem's volume and mute state. The original-track inline transport controls
play, pause, seek, loop, and master volume for the synchronized stem mix; it
does not play the original audio directly. Original download remains available.

The Stem mixer also offers **Download mix (WAV)**. It exports a stereo 16-bit
PCM WAV using the currently selected per-stem volumes and mute states at the
time of export, from start to end of the common stem duration. The export uses
the decoded buffers already loaded in the browser; it does not upload, store,
or request an additional audio file from the backend. Playback position, loop,
master listening volume, playback speed, and the separate pitch-shift preview
do not affect this export. To export an individual stem, mute all other stems.
Samples exceeding the WAV amplitude range are clipped rather than automatically
normalized. The original files and saved stems remain untouched.
The pitch-shift endpoint processes the original stored track and its preview
plays independently of the stems. Playback speed is applied equally to every
stem source so they remain synchronized, and changes the mix's pitch.

When using R2, the bucket CORS policy must allow the frontend origin to issue
`GET` requests for signed stem URLs.
