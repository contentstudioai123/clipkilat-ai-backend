# ClipKilat AI v0.4 — Server FFmpeg Engine

This package contains:
- `index.html`: static frontend for GitHub Pages.
- `backend/`: FastAPI + FFmpeg service intended for Railway Docker deployment.

## Important budget / deployment notes

The frontend can remain on GitHub Pages (free). The backend is separate. Railway currently documents a Free plan with monthly usage credits and a small service limit (up to 1 vCPU / 0.5 GB RAM / 1 GB ephemeral storage). Video processing is resource-intensive; this package therefore limits uploads to 120 MB, 10 clips, 5 minutes total output duration per job, one active job, and four jobs per IP per hour. Free credits and platform limits can change. Monitor Railway usage and stop the service if billing is enabled or credits are exhausted.

## Deploy backend to Railway

1. Upload the `backend` folder to the same GitHub repository (preserve the folder name `backend`).
2. In Railway, create a project and choose **Deploy from GitHub Repo**; select `contentstudioai123/clipkilat-ai`.
3. In the new service settings, set **Root Directory** to `/backend` (or `backend`, as the UI accepts), and deploy using the included Dockerfile.
4. In Railway service **Settings → Networking**, generate a public domain.
5. Open `https://YOUR-DOMAIN/health`. It should return JSON with `ok: true`, `ffmpeg: true`, and version `0.4.0`.
6. In GitHub Pages, replace the root `index.html` with this package's `index.html` and commit to `main`.
7. Open the GitHub Pages site, paste the Railway domain into **URL backend Railway**, then tap **Tes koneksi**.

## Backend environment variables (optional)

- `MAX_UPLOAD_MB=120`
- `MAX_CLIPS=10`
- `MAX_TOTAL_SECONDS=300`
- `MAX_SOURCE_SECONDS=900`
- `JOB_TTL_SECONDS=1800`
- `CORS_ORIGINS=*` (for initial testing; restrict to your GitHub Pages origin later)

## Notes

- Uploaded files are processed in temporary storage and removed after the job TTL on process startup. Railway's filesystem is ephemeral, which is acceptable for temporary jobs but not long-term storage.
- Do not treat this demo endpoint as a public production service. It has basic rate limits but no user authentication. For public launch, add authentication, stronger quotas, abuse prevention, and durable job storage.
- H.264/AAC encoding requires FFmpeg with `libx264` support. The Docker image installs the distro FFmpeg package.
