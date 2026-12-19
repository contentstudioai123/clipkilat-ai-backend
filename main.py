import os, re, json, time, uuid, shutil, zipfile, tempfile, subprocess, threading
from pathlib import Path
from typing import List
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

APP_DIR = Path(os.getenv('JOB_DIR', '/tmp/clipkilat-jobs'))
APP_DIR.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD = int(os.getenv('MAX_UPLOAD_MB', '120')) * 1024 * 1024
MAX_CLIPS = int(os.getenv('MAX_CLIPS', '10'))
MAX_TOTAL_SECONDS = int(os.getenv('MAX_TOTAL_SECONDS', '300'))
MAX_SOURCE_SECONDS = int(os.getenv('MAX_SOURCE_SECONDS', '900'))
JOB_TTL = int(os.getenv('JOB_TTL_SECONDS', '1800'))

app = FastAPI(title='ClipKilat AI Video Engine', version='0.4.0')
allowed = os.getenv('CORS_ORIGINS', '*').split(',')
app.add_middleware(CORSMiddleware, allow_origins=allowed, allow_credentials=False, allow_methods=['GET','POST','OPTIONS'], allow_headers=['*'])

jobs = {}
lock = threading.Lock()
active_jobs = 0
ip_history = {}

class Clip(BaseModel):
    start: float
    end: float

class JobRequest(BaseModel):
    clips: List[Clip]
    ratio: str = 'vertical'


def run_cmd(args, timeout=900):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    if p.returncode != 0:
        tail = (p.stderr or 'FFmpeg gagal').strip()[-1400:]
        raise RuntimeError(tail)
    return p.stdout.strip()


def probe_media(path: Path):
    out = run_cmd(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height:format=duration','-of','json',str(path)], timeout=60)
    try:
        data = json.loads(out)
        stream = data['streams'][0]
        duration = float(data['format']['duration'])
        width, height = int(stream['width']), int(stream['height'])
        return duration, width, height
    except Exception:
        raise RuntimeError('Metadata video tidak dapat dibaca.')


def video_filter(ratio: str) -> str:
    if ratio == 'vertical':
        return 'scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1'
    if ratio == 'square':
        return 'scale=720:720:force_original_aspect_ratio=increase,crop=720:720,setsar=1'
    if ratio == 'original':
        return "scale='min(1280,iw)':-2,setsar=1"
    raise ValueError('Format video tidak dikenal.')


def process_job(job_id: str, source: Path, clips: list, ratio: str, work: Path):
    global active_jobs
    try:
        with lock: jobs[job_id]['status'] = 'processing'; jobs[job_id]['message'] = 'Menyiapkan FFmpeg…'
        duration, width, height = probe_media(source)
        if duration > MAX_SOURCE_SECONDS:
            raise RuntimeError(f'Video sumber terlalu panjang. Batas versi hemat: {MAX_SOURCE_SECONDS // 60} menit.')
        if width * height > 2560 * 1440 or max(width, height) > 2560:
            raise RuntimeError(f'Resolusi sumber {width}x{height} terlalu tinggi untuk server gratis. Ekspor ulang maksimal 1080p lalu coba lagi.')
        outputs = []
        vf = video_filter(ratio)
        for i, clip in enumerate(clips, start=1):
            start, end = float(clip['start']), float(clip['end'])
            if start < 0 or end <= start or end > duration + 0.25:
                raise RuntimeError(f'Rentang klip {i} tidak valid.')
            out = work / f'clipkilat-{i:02d}.mp4'
            args = ['ffmpeg','-hide_banner','-loglevel','error','-y','-ss',f'{start:.3f}','-i',str(source),'-t',f'{(end-start):.3f}','-map','0:v:0','-map','0:a?','-vf',vf,'-c:v','libx264','-preset','veryfast','-threads','1','-crf','23','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k','-movflags','+faststart','-avoid_negative_ts','make_zero',str(out)]
            run_cmd(args, timeout=max(180, int((end-start)*20)))
            if not out.exists() or out.stat().st_size < 2048:
                raise RuntimeError(f'Klip {i} gagal dibuat atau kosong.')
            outputs.append(out)
            with lock:
                jobs[job_id]['progress'] = int(i / len(clips) * 90)
                jobs[job_id]['message'] = f'Memproses klip {i} dari {len(clips)}…'
        archive = work / 'clipkilat-hasil.zip'
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_STORED) as z:
            for p in outputs: z.write(p, p.name)
        with lock:
            jobs[job_id].update(status='done', progress=100, message='Selesai! MP4 siap diunduh.', archive=str(archive), finished=time.time())
    except Exception as e:
        with lock: jobs[job_id].update(status='error', message=str(e)[:1800], finished=time.time())
    finally:
        with lock: active_jobs = max(0, active_jobs - 1)


@app.get('/')
def root(): return {'name':'ClipKilat AI Video Engine','version':'0.4.0','status':'ok'}

@app.get('/health')
def health():
    return {'ok': True, 'version':'0.4.0', 'ffmpeg': shutil.which('ffmpeg') is not None, 'ffprobe': shutil.which('ffprobe') is not None,
            'limits': {'upload_mb': MAX_UPLOAD//(1024*1024), 'clips': MAX_CLIPS, 'total_clip_seconds': MAX_TOTAL_SECONDS, 'source_seconds': MAX_SOURCE_SECONDS}}

@app.post('/api/jobs')
async def create_job(request: Request, background: BackgroundTasks, video: UploadFile = File(...), clips: str = Form(...), ratio: str = Form('vertical')):
    global active_jobs
    client_ip = request.client.host if request.client else 'unknown'
    now = time.time()
    with lock:
        recent = [t for t in ip_history.get(client_ip, []) if now - t < 3600]
        if len(recent) >= 4: raise HTTPException(429, 'Batas 4 proses per jam untuk uji coba gratis tercapai.')
        if active_jobs >= 1: raise HTTPException(429, 'Server sedang memproses video lain. Coba lagi setelah proses selesai.')
    if ratio not in ('vertical','square','original'): raise HTTPException(400, 'Rasio tidak valid.')
    try: clip_list = json.loads(clips)
    except Exception: raise HTTPException(400, 'Data klip tidak valid.')
    if not isinstance(clip_list, list) or not clip_list or len(clip_list) > MAX_CLIPS:
        raise HTTPException(400, f'Pilih 1 sampai {MAX_CLIPS} klip.')
    total = 0
    clean = []
    for c in clip_list:
        try: s, e = float(c['start']), float(c['end'])
        except Exception: raise HTTPException(400, 'Rentang klip tidak valid.')
        if s < 0 or e <= s or e-s < 1: raise HTTPException(400, 'Setiap klip harus berdurasi minimal 1 detik.')
        total += e-s; clean.append({'start':s,'end':e})
    if total > MAX_TOTAL_SECONDS: raise HTTPException(400, f'Total durasi semua klip maksimal {MAX_TOTAL_SECONDS//60} menit untuk uji coba.')
    job_id = uuid.uuid4().hex[:16]
    work = APP_DIR / job_id; work.mkdir(parents=True, exist_ok=False)
    source = work / 'source-upload'
    size = 0
    try:
        with source.open('wb') as f:
            while True:
                chunk = await video.read(1024*1024)
                if not chunk: break
                size += len(chunk)
                if size > MAX_UPLOAD: raise HTTPException(413, f'Ukuran video maksimal {MAX_UPLOAD//(1024*1024)} MB.')
                f.write(chunk)
    except Exception:
        shutil.rmtree(work, ignore_errors=True); raise
    if size == 0:
        shutil.rmtree(work, ignore_errors=True); raise HTTPException(400, 'File video kosong.')
    with lock:
        jobs[job_id] = {'status':'queued','progress':0,'message':'Video diterima. Menunggu mesin FFmpeg…','created':now,'work':str(work)}
        ip_history[client_ip] = recent + [now]
        active_jobs += 1
    background.add_task(process_job, job_id, source, clean, ratio, work)
    return {'job_id':job_id, 'status':'queued'}

@app.get('/api/jobs/{job_id}')
def job_status(job_id: str):
    with lock: item = jobs.get(job_id)
    if not item: raise HTTPException(404, 'Job tidak ditemukan atau sudah kedaluwarsa.')
    return {k:item.get(k) for k in ('status','progress','message')}

@app.get('/api/jobs/{job_id}/download')
def download(job_id: str):
    with lock: item = jobs.get(job_id)
    if not item: raise HTTPException(404, 'Job tidak ditemukan atau sudah kedaluwarsa.')
    if item.get('status') != 'done' or not item.get('archive'): raise HTTPException(409, 'Hasil belum siap.')
    p = Path(item['archive'])
    if not p.exists(): raise HTTPException(410, 'File hasil sudah dihapus. Jalankan proses kembali.')
    return FileResponse(p, media_type='application/zip', filename='clipkilat-hasil-mp4.zip')

@app.on_event('startup')
def cleanup_old_jobs():
    cutoff = time.time() - JOB_TTL
    for p in APP_DIR.iterdir():
        try:
            if p.is_dir() and p.stat().st_mtime < cutoff: shutil.rmtree(p, ignore_errors=True)
        except Exception: pass
