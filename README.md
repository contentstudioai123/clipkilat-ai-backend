# ClipKilat AI Studio Backend v1.0.0

This is a versioned release of the working v0.5.2 server engine. It preserves the existing FastAPI + FFmpeg + Groq Whisper endpoints and processing behavior, while reporting version 1.0.0. The Studio v1.0 frontend is compatible with these endpoints.

## Deploy
Upload these five files to the root of `clipkilat-ai-backend`: `main.py`, `Dockerfile`, `requirements.txt`, `railway.json`, `README.md`. Commit and wait for Railway deployment.

## Required Railway variable
`GROQ_API_KEY` — set this in Railway Variables only. Never put it in frontend code or GitHub. Keep existing `MAX_UPLOAD_MB`, `MAX_CLIPS`, `MAX_TOTAL_SECONDS`, `MAX_SOURCE_SECONDS`, and `CORS_ORIGINS` unless intentionally changing tested limits.

## Health check
`/health` should return version `1.0.0`, `ffmpeg: true`, and `ffprobe: true`.

## Current operating limits (defaults)
120 MB upload, 10 clips, 300 seconds total exported clip duration, 900 seconds source duration, one active export at a time, four export jobs per IP per hour. These are conservative shared/free-hosting limits, not guaranteed service levels.

## Important scope
This release does not add a semantic video-understanding model. Highlight suggestions remain transcript-assisted ranking; they are not guaranteed viral predictions. The backend is in-memory job tracking with temporary files and is intended for a small private beta. Before public paid launch, add authentication, per-user quotas, persistent job storage, abuse controls, monitoring, and a privacy/retention policy.
