# ClipKilat AI Studio v1.0.1 — Backend

FastAPI + FFmpeg + Groq Whisper backend. Existing endpoint compatibility is retained.

Fixes in v1.0.1: subtitle render sizing and safe margins are calculated against the final output frame size (vertical, square, or original), so the rendered subtitle more closely matches the browser preview.

## Deploy
Upload `main.py`, `Dockerfile`, `requirements.txt`, `railway.json`, and this README to the root of the existing `clipkilat-ai-backend` GitHub repository. Railway should redeploy from that repository. Keep `GROQ_API_KEY` in Railway Variables; do not put it in frontend files or GitHub.

Health check: `/health` should report version `1.0.1`, `ffmpeg: true`, and `ffprobe: true`.

## Current conservative trial limits
Defaults: 120 MB upload, 10 clips, 300 seconds total exported duration, 900 seconds source duration, one active export, and 4 export requests per IP per hour.
