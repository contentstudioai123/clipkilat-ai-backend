# ClipKilat AI v0.5.2 — Subtitle Studio

## Perbaikan v0.5.2
- Memperbaiki unggahan multipart ke Groq: memakai HTTPX Client sinkron di worker thread agar tidak memicu error AsyncClient.

## Fitur v0.5.2
- Timestamp subtitle tingkat kata dan kalimat (`word` + `segment`) untuk editor dan mode karaoke.
- FFmpeg burn-in dengan delapan preset style, ukuran, posisi, dan warna subtitle.
- Preset Karaoke dibakar sebagai ASS dengan penyorotan progres kata; preset lainnya menggunakan styling subtitle FFmpeg.

## Fitur
- FFmpeg server export MP4 H.264/AAC.
- Whisper transcription melalui Groq API (`whisper-large-v3-turbo`) untuk Bahasa Indonesia dan bahasa lain.
- Timestamped transcript dan rekomendasi highlight berbasis kepadatan ucapan/kata pemancing perhatian. Ini heuristic assist, bukan jaminan viral.
- Unduh subtitle SRT dari browser; ZIP ekspor menyertakan SRT per klip.
- Opsi burn-in subtitle saat ekspor (membutuhkan libass di FFmpeg image).

## Penting: API key Groq
1. Buat API key di https://console.groq.com/keys.
2. Railway → service `clipkilat-ai-backend` → Variables → New Variable.
3. Name: `GROQ_API_KEY`; Value: API key Groq. Simpan sebagai variable Railway, jangan masukkan ke HTML/GitHub atau kirim ke chat.
4. Redeploy service. `/health` harus menunjukkan version `0.5.2`.

Groq Speech-to-Text docs: https://console.groq.com/docs/speech-to-text. Batas unggah audio untuk endpoint transkripsi yang didokumentasikan: 25 MB pada free tier; audio diekstrak dan dikompresi ke MP3 mono 16 kHz. Kuota/rate limit akun dapat berubah.

## Deploy Railway
Upload isi folder ini ke repository backend `clipkilat-ai-backend` (root), lalu commit. Railway akan otomatis build Dockerfile. Pastikan Root Directory kosong jika file Dockerfile ada di root repository.

Environment opsional: `MAX_UPLOAD_MB=120`, `MAX_CLIPS=10`, `MAX_TOTAL_SECONDS=300`, `MAX_SOURCE_SECONDS=900`, `CORS_ORIGINS=*`.

## Frontend
Ganti `index.html` pada repository GitHub Pages `clipkilat-ai` dengan `frontend/index.html` dari paket. Domain backend sudah diisi otomatis.

## Privasi & biaya
Video diproses sementara di Railway. Audio yang diekstrak dikirim ke Groq untuk transkripsi. Jangan gunakan materi sensitif tanpa membaca ketentuan privasi penyedia. Groq menyediakan rate-limited free tier dan harga API dapat berubah; cek akun dan docs sebelum penggunaan rutin. Jangan publikasikan backend tanpa autentikasi/kuota.
