import os, re, json, time, uuid, shutil, zipfile, tempfile, subprocess, threading, html, httpx, asyncio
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

app = FastAPI(title='ClipKilat AI Video Engine', version='1.0.1')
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



HOOK_WORDS = ['ternyata','rahasia','jangan','kenapa','bagaimana','cara','tips','penting','bahaya','gratis','salah','berhasil','gagal','ingat','wajib','mudah','terbaik','masalah','solusi','fakta','percaya','kaget','viral','uang','untung','rugi','pertama','akhirnya']
def rank_highlights(segments, clip_seconds, source_duration):
    candidates=[]
    step=max(5.0, min(10.0, clip_seconds/3))
    start=0.0
    while start < source_duration:
        end=min(source_duration,start+clip_seconds)
        if end-start < min(8.0,clip_seconds*0.5): break
        text=' '.join(str(x.get('text','')) for x in segments if float(x.get('end',0))>start and float(x.get('start',0))<end).lower()
        words=re.findall(r"[\w'-]+",text,flags=re.UNICODE)
        if words:
            density=min(1.0,len(words)/max(1,(end-start))*2.0)
            hooks=sum(1 for w in HOOK_WORDS if re.search(r'\b'+re.escape(w)+r'\b',text))
            punctuation=min(1.0,(text.count('?')+text.count('!'))/3)
            # Explainable transcript-based score, not a viral prediction.
            score=min(100,round(35*density+min(35,hooks*9)+20*punctuation+10*(1 if len(words)>35 else 0)))
            reason=[]
            if hooks: reason.append('kata pemancing perhatian')
            if punctuation: reason.append('kalimat tanya/seruan')
            if density>.45: reason.append('percakapan padat')
            candidates.append({'start':round(start,2),'end':round(end,2),'score':score,'reason':', '.join(reason) or 'aktivitas ucapan terdeteksi'})
        start += step
    candidates.sort(key=lambda x:x['score'],reverse=True)
    chosen=[]
    for c in candidates:
        if all(c['end']<=x['start'] or c['start']>=x['end'] for x in chosen): chosen.append(c)
        if len(chosen)>=5: break
    return sorted(chosen,key=lambda x:x['score'],reverse=True)

def srt_timestamp(seconds):
    ms=max(0,int(round(float(seconds)*1000))); h=ms//3600000; ms%=3600000; m=ms//60000; ms%=60000; s=ms//1000; ms%=1000
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'
def make_srt(segments, offset, end):
    rows=[]
    for seg in segments:
        a=float(seg.get('start',0)); b=float(seg.get('end',0))
        if b<=offset or a>=end: continue
        a=max(0,a-offset); b=max(a+0.2,min(b,end)-offset)
        text=str(seg.get('text','')).strip().replace('-->','→')
        if text: rows.append((a,b,text))
    return '\n\n'.join(f'{i}\n{srt_timestamp(a)} --> {srt_timestamp(b)}\n{t}' for i,(a,b,t) in enumerate(rows,1))+'\n'

@app.post('/api/analyze')
async def analyze_video(video: UploadFile = File(...), language: str = Form('id'), clip_seconds: int = Form(30)):
    api_key=os.getenv('GROQ_API_KEY','').strip()
    if not api_key: raise HTTPException(503,'AI belum diaktifkan. Tambahkan GROQ_API_KEY di Railway Variables lalu redeploy.')
    if language not in ('id','en','auto'): raise HTTPException(400,'Bahasa tidak valid.')
    if clip_seconds not in (15,30,45,60): raise HTTPException(400,'Durasi klip tidak valid.')
    temp=Path(tempfile.mkdtemp(prefix='clipkilat-ai-'))
    source=temp/'source'; audio=temp/'audio.mp3'
    try:
        size=0
        with source.open('wb') as f:
            while True:
                chunk=await video.read(1024*1024)
                if not chunk: break
                size+=len(chunk)
                if size>MAX_UPLOAD: raise HTTPException(413,f'Ukuran video maksimal {MAX_UPLOAD//(1024*1024)} MB.')
                f.write(chunk)
        if not size: raise HTTPException(400,'Video kosong.')
        duration,_,_=probe_media(source)
        if duration>MAX_SOURCE_SECONDS: raise HTTPException(400,f'Durasi sumber maksimal {MAX_SOURCE_SECONDS//60} menit.')
        run_cmd(['ffmpeg','-hide_banner','-loglevel','error','-y','-i',str(source),'-vn','-ac','1','-ar','16000','-b:a','48k',str(audio)],timeout=180)
        if not audio.exists() or audio.stat().st_size==0: raise HTTPException(400,'Audio tidak ditemukan pada video ini.')
        if audio.stat().st_size>25*1024*1024: raise HTTPException(413,'Audio hasil ekstraksi melebihi batas 25 MB API transkripsi. Gunakan video lebih pendek.')
        data = {
            'model': 'whisper-large-v3-turbo',
            'response_format': 'verbose_json',
            'temperature': '0',
            'timestamp_granularities[]': ['segment', 'word']
        }
        if language != 'auto':
            data['language'] = language
        # HTTPX AsyncClient expects an async request-body stream. Its multipart
        # encoder for a normal file handle is synchronous, which can raise:
        # 'Attempted to send an sync request with an AsyncClient instance.'
        # Run the ordinary multipart upload with a sync Client in a worker thread
        # so the FastAPI event loop remains responsive.
        def send_groq_request():
            with httpx.Client(timeout=180) as client:
                with audio.open('rb') as af:
                    return client.post(
                        'https://api.groq.com/openai/v1/audio/transcriptions',
                        headers={'Authorization': f'Bearer {api_key}'},
                        data=data,
                        files={'file': ('clipkilat-audio.mp3', af, 'audio/mpeg')}
                    )
        response = await asyncio.to_thread(send_groq_request)
        if response.status_code==401: raise HTTPException(502,'API key Groq tidak valid. Periksa GROQ_API_KEY di Railway Variables.')
        if response.status_code==429: raise HTTPException(429,'Kuota atau rate limit Groq tercapai. Coba lagi nanti.')
        if response.status_code>=400: raise HTTPException(502,'Layanan transkripsi menolak permintaan: '+response.text[:500])
        payload=response.json(); segments=payload.get('segments') or []; raw_words=payload.get('words') or []
        clean=[]
        for seg in segments:
            try: clean.append({'start':float(seg.get('start',0)),'end':float(seg.get('end',0)),'text':str(seg.get('text','')).strip()})
            except Exception: pass
        words=[]
        for word in raw_words:
            try:
                a=float(word.get('start',0)); b=float(word.get('end',0)); w=str(word.get('word','')).strip()
                if w and b>a: words.append({'start':a,'end':b,'word':w})
            except Exception: pass
        suggestions=rank_highlights(clean,clip_seconds,duration)
        return {'ok':True,'version':'1.0.1','text':payload.get('text',''),'language':payload.get('language',language),'duration':duration,'segments':clean,'words':words,'suggestions':suggestions,'note':'Skor adalah pemeringkatan berbantuan transkrip, bukan prediksi viral.'}
    except HTTPException: raise
    except httpx.TimeoutException: raise HTTPException(504,'Transkripsi melewati batas waktu. Coba video lebih pendek.')
    except Exception as e: raise HTTPException(500,'Analisis gagal: '+str(e)[:500])
    finally: shutil.rmtree(temp,ignore_errors=True)

def ass_time(seconds: float) -> str:
    cs=max(0, int(round(float(seconds)*100)))
    h=cs//360000; cs%=360000; m=cs//6000; cs%=6000; sec=cs//100
    return f'{h}:{m:02d}:{sec:02d}.{cs%100:02d}'


def make_karaoke_ass(segments: list, words: list, offset: float, limit: float, size: str, position: str, color: str, frame_width: int = 720, frame_height: int = 1280) -> str:
    base_size={'small':24,'medium':32,'large':46}.get(size,32)
    font_size=max(12, round(base_size * frame_width / 720))
    alignment={'bottom':2,'middle':5,'top':8}.get(position,2)
    margin_v={'bottom':round(frame_height*.10),'middle':0,'top':round(frame_height*.10)}.get(position,round(frame_height*.10))
    colors={'white':'&H00FFFFFF','yellow':'&H0000FFFF','cyan':'&H00FFFF00','pink':'&H00FF66FF'}
    highlight=colors.get(color,'&H00FFFFFF')
    lines=['[Script Info]','ScriptType: v4.00+','PlayResX: '+str(frame_width),'PlayResY: '+str(frame_height),'ScaledBorderAndShadow: yes','',
           '[V4+ Styles]',
           'Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding',
           f'Style: Default,DejaVu Sans,{font_size},&H00FFFFFF,{highlight},&H00000000,&H64000000,-1,0,1,{max(2,round(frame_width/240))},{max(1,round(frame_width/720))},{alignment},{round(frame_width*.05)},{round(frame_width*.05)},{margin_v},1','',
           '[Events]','Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text']
    for seg in segments:
        a=float(seg.get('start',0)); b=float(seg.get('end',0))
        if b<=offset or a>=limit: continue
        selected=[]
        for w in words:
            wa=float(w.get('start',0)); wb=float(w.get('end',0)); mid=(wa+wb)/2
            if mid>=a-.02 and mid<=b+.02 and wb>offset and wa<limit:
                word=str(w.get('word',w.get('text',''))).strip()
                if word: selected.append((max(0,wa-offset),max(0,wb-offset),word))
        if not selected:
            line_text=str(seg.get('text','')).strip()
            if line_text:
                safe=line_text.replace(chr(92),'／').replace('{','(').replace('}',')')
                e=max(max(0,a-offset)+.25,min(b,limit)-offset)
                lines.append(f'Dialogue: 0,{ass_time(max(0,a-offset))},{ass_time(e)},Default,,0,0,0,,{safe}')
            continue
        start=max(0,a-offset); end=max(start+.2,min(b,limit)-offset)
        parts=[]; last=start
        for wa,wb,word in selected:
            word_start=max(start,wa); word_end=max(word_start+.01,min(end,wb))
            centis=max(1,int(round((word_end-last)*100)))
            safe=word.replace(chr(92),'／').replace('{','(').replace('}',')')
            parts.append(f'{{\\k{centis}}}{safe} ')
            last=word_end
        lines.append(f'Dialogue: 0,{ass_time(start)},{ass_time(end)},Default,,0,0,0,,{"".join(parts).strip()}')
    return '\n'.join(lines)+'\n'


def subtitle_force_style(style: str, size: str, position: str, color: str, frame_width: int = 720, frame_height: int = 1280) -> str:
    presets = {
        'karaoke': {'FontName':'DejaVu Sans','Bold':'1','Outline':'3','Shadow':'1','BorderStyle':'1'},
        'tiktok': {'FontName':'DejaVu Sans','Bold':'1','Outline':'3','Shadow':'1','BorderStyle':'1'},
        'minimal': {'FontName':'DejaVu Sans','Bold':'0','Outline':'2','Shadow':'1','BorderStyle':'1'},
        'cinematic': {'FontName':'DejaVu Serif','Bold':'0','Outline':'2','Shadow':'1','BorderStyle':'1'},
        'box': {'FontName':'DejaVu Sans','Bold':'1','Outline':'0','Shadow':'0','BorderStyle':'3','BackColour':'&H8008101F'},
        'neon': {'FontName':'DejaVu Sans','Bold':'1','Outline':'3','Shadow':'2','BorderStyle':'1','OutlineColour':'&H00804000'},
        'classic': {'FontName':'DejaVu Sans','Bold':'0','Outline':'2','Shadow':'0','BorderStyle':'1'},
        'compact': {'FontName':'DejaVu Sans','Bold':'1','Outline':'2','Shadow':'1','BorderStyle':'1'}
    }
    base_sizes = {'small':24, 'medium':32, 'large':46}
    alignments = {'bottom':(2, round(frame_height*.10)), 'middle':(5,0), 'top':(8,round(frame_height*.10))}
    colors = {'white':'&H00FFFFFF', 'yellow':'&H0000FFFF', 'cyan':'&H00FFFF00', 'pink':'&H00FF66FF'}
    if style not in presets: style='minimal'
    if size not in base_sizes: size='medium'
    if position not in alignments: position='bottom'
    if color not in colors: color='white'
    values = dict(presets[style])
    values.update({'FontSize':str(max(12,round(base_sizes[size]*frame_width/720))), 'PrimaryColour':colors[color], 'OutlineColour':values.get('OutlineColour','&H00000000'), 'Alignment':str(alignments[position][0]), 'MarginV':str(alignments[position][1])})
    return ','.join(f'{k}={v}' for k,v in values.items())


def output_dimensions(width: int, height: int, ratio: str):
    if ratio == 'vertical': return 720, 1280
    if ratio == 'square': return 720, 720
    out_width=min(1280, width)
    out_height=max(2, int(round(height*out_width/width)))
    if out_height % 2: out_height -= 1
    return out_width, out_height


def process_job(job_id: str, source: Path, clips: list, ratio: str, work: Path, subtitles: list = None, burn_subtitles: bool = False, subtitle_style: str = 'minimal', subtitle_size: str = 'medium', subtitle_position: str = 'bottom', subtitle_color: str = 'white', subtitle_words: list = None):
    global active_jobs
    try:
        with lock: jobs[job_id]['status'] = 'processing'; jobs[job_id]['message'] = 'Menyiapkan FFmpeg…'
        duration, width, height = probe_media(source)
        frame_width, frame_height = output_dimensions(width, height, ratio)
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
            subtitle_path = work / f'clipkilat-{i:02d}.srt'
            has_subs = bool(subtitles)
            if has_subs:
                subtitle_path.write_text(make_srt(subtitles, start, end), encoding='utf-8')
            vf = video_filter(ratio)
            if has_subs and burn_subtitles:
                render_subtitle_path = subtitle_path
                if subtitle_style == 'karaoke' and subtitle_words:
                    render_subtitle_path = work / f'clipkilat-{i:02d}.ass'
                    render_subtitle_path.write_text(make_karaoke_ass(subtitles, subtitle_words, start, end, subtitle_size, subtitle_position, subtitle_color, frame_width, frame_height), encoding='utf-8')
                    vf += f",subtitles={render_subtitle_path}"
                else:
                    vf += f",subtitles={render_subtitle_path}:force_style='{subtitle_force_style(subtitle_style, subtitle_size, subtitle_position, subtitle_color, frame_width, frame_height)}'"
            args = ['ffmpeg','-hide_banner','-loglevel','error','-y','-ss',f'{start:.3f}','-i',str(source),'-t',f'{(end-start):.3f}','-map','0:v:0','-map','0:a?','-vf',vf,'-c:v','libx264','-preset','veryfast','-threads','1','-crf','23','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k','-movflags','+faststart','-avoid_negative_ts','make_zero',str(out)]
            run_cmd(args, timeout=max(180, int((end-start)*20)))
            if not out.exists() or out.stat().st_size < 2048:
                raise RuntimeError(f'Klip {i} gagal dibuat atau kosong.')
            outputs.append(out)
            if has_subs and not burn_subtitles and subtitle_path.exists(): outputs.append(subtitle_path)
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
def root(): return {'name':'ClipKilat AI Video Engine','version':'1.0.1','status':'ok'}

@app.get('/health')
def health():
    return {'ok': True, 'version':'1.0.1', 'ffmpeg': shutil.which('ffmpeg') is not None, 'ffprobe': shutil.which('ffprobe') is not None,
            'limits': {'upload_mb': MAX_UPLOAD//(1024*1024), 'clips': MAX_CLIPS, 'total_clip_seconds': MAX_TOTAL_SECONDS, 'source_seconds': MAX_SOURCE_SECONDS}}

@app.post('/api/jobs')
async def create_job(request: Request, background: BackgroundTasks, video: UploadFile = File(...), clips: str = Form(...), ratio: str = Form('vertical'), subtitles: str = Form(''), burn_subtitles: str = Form('false'), subtitle_style: str = Form('minimal'), subtitle_size: str = Form('medium'), subtitle_position: str = Form('bottom'), subtitle_color: str = Form('white'), subtitle_words: str = Form('')):
    global active_jobs
    client_ip = request.client.host if request.client else 'unknown'
    now = time.time()
    with lock:
        recent = [t for t in ip_history.get(client_ip, []) if now - t < 3600]
        if len(recent) >= 4: raise HTTPException(429, 'Batas 4 proses per jam untuk uji coba gratis tercapai.')
        if active_jobs >= 1: raise HTTPException(429, 'Server sedang memproses video lain. Coba lagi setelah proses selesai.')
    if ratio not in ('vertical','square','original'): raise HTTPException(400, 'Rasio tidak valid.')
    if subtitle_style not in ('karaoke','tiktok','minimal','cinematic','box','neon','classic','compact'): raise HTTPException(400, 'Style subtitle tidak valid.')
    if subtitle_size not in ('small','medium','large') or subtitle_position not in ('bottom','middle','top') or subtitle_color not in ('white','yellow','cyan','pink'): raise HTTPException(400, 'Pengaturan subtitle tidak valid.')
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
    subtitle_list=[]
    if subtitles:
        try: subtitle_list=json.loads(subtitles)
        except Exception: raise HTTPException(400,'Data subtitle tidak valid.')
        if not isinstance(subtitle_list,list) or len(subtitle_list)>20000: raise HTTPException(400,'Data subtitle terlalu besar.')
    word_list=[]
    if subtitle_words:
        try: word_list=json.loads(subtitle_words)
        except Exception: raise HTTPException(400,'Data timestamp kata tidak valid.')
        if not isinstance(word_list,list) or len(word_list)>50000: raise HTTPException(400,'Data timestamp kata terlalu besar.')
    burn=burn_subtitles.lower() in ('true','1','yes')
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
    background.add_task(process_job, job_id, source, clean, ratio, work, subtitle_list, burn, subtitle_style, subtitle_size, subtitle_position, subtitle_color, word_list)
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
