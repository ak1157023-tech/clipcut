"""AI Talking Head Builder routes for ClipCut."""
import json, os, re, shutil, subprocess, tempfile, threading, uuid
from pathlib import Path
import requests
from flask import Blueprint, current_app, jsonify, request, send_file, send_from_directory

talking_head_bp = Blueprint("talking_head", __name__)
_FILES, _LOCK = {}, threading.Lock()
_ALLOWED = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}

def _duration(path):
    probe = shutil.which("ffprobe")
    if not probe: return 0.0
    p = subprocess.run([probe,"-v","error","-show_entries","format=duration","-of","csv=p=0",path],capture_output=True,text=True,timeout=30)
    try: return max(0.0,float(p.stdout.strip()))
    except (ValueError,TypeError): return 0.0

def _stamp(value):
    ms=max(0,int(float(value or 0)*1000)); h,ms=divmod(ms,3600000); m,ms=divmod(ms,60000); s,ms=divmod(ms,1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

def _srt(data):
    words=data.get("words") or []; segments=data.get("segments") or []; chunks=[]
    if words:
        group=[]; start=end=None
        for w in words:
            token=str(w.get("text") or "")
            if not token.strip(): continue
            if start is None: start=float(w.get("start") or 0)
            end=float(w.get("end") or start+0.3); group.append(token)
            line="".join(group).strip()
            if len(group)>=8 or re.search(r"[.!?।]$",line) or end-start>=4.5:
                chunks.append((start,max(end,start+.2),line)); group=[]; start=end=None
        if group: chunks.append((start or 0,max(end or 0,(start or 0)+.2),"".join(group).strip()))
    else:
        for seg in segments:
            line=str(seg.get("text") or "").strip()
            if line:
                a=float(seg.get("start") or 0); chunks.append((a,max(float(seg.get("end") or a+1),a+.2),line))
    return "\n\n".join(f"{i}\n{_stamp(a)} --> {_stamp(b)}\n{t}" for i,(a,b,t) in enumerate(chunks,1))

@talking_head_bp.get("/talking-head")
@talking_head_bp.get("/motion-graphics-video")
def page():
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)),"talking_head.html")

@talking_head_bp.get("/api/talking-head/skill")
def skill():
    return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)),"talking_head_skill.md"),as_attachment=True,download_name="ClipCut-Motion-Graphics-Video-Skill.md",mimetype="text/markdown")

@talking_head_bp.post("/api/talking-head/upload")
def upload():
    f=request.files.get("file")
    if not f or not f.filename: return jsonify(error="Choose a video file first."),400
    ext=Path(f.filename).suffix.lower()
    if ext not in _ALLOWED: return jsonify(error="Supported formats: MP4, MOV, MKV, WEBM, M4V and AVI."),400
    folder=tempfile.mkdtemp(prefix="clipcut_talking_head_"); path=os.path.join(folder,"source"+ext)
    try:
        f.save(path); size=os.path.getsize(path)
        if not size: raise ValueError("The uploaded video is empty.")
        if size>int(os.environ.get("MAX_MB","2048"))*1024*1024: raise ValueError("Video exceeds the server upload limit.")
        duration=_duration(path)
        if duration<=0: raise ValueError("Could not read video duration. Try an MP4 file.")
        if duration>7200: raise ValueError("Talking Head Builder supports videos up to 2 hours.")
        vid=uuid.uuid4().hex
        with _LOCK: _FILES[vid]={"path":path,"folder":folder,"name":os.path.basename(f.filename),"duration":duration}
        return jsonify(video_id=vid,filename=os.path.basename(f.filename),duration=round(duration,2),size=size)
    except ValueError as e:
        shutil.rmtree(folder,ignore_errors=True); return jsonify(error=str(e)),400
    except Exception:
        shutil.rmtree(folder,ignore_errors=True); current_app.logger.exception("Talking Head upload failed")
        return jsonify(error="Video upload failed."),500

@talking_head_bp.post("/api/talking-head/transcribe")
def transcribe():
    body=request.get_json(silent=True) or {}; vid=str(body.get("video_id") or "")
    with _LOCK: item=_FILES.get(vid)
    if not item or not os.path.isfile(item["path"]): return jsonify(error="Video expired. Please upload it again."),404
    key=os.environ.get("ELEVENLABS_API_KEY","").strip()
    if not key: return jsonify(error="ElevenLabs is not configured. Add ELEVENLABS_API_KEY in Render Environment Variables."),503
    language=str(body.get("language") or "auto").lower()
    if language not in ("auto","ben","eng"): language="auto"
    data={"model_id":"scribe_v2"}
    if language!="auto": data["language_code"]=language
    try:
        ffmpeg=shutil.which("ffmpeg")
        if not ffmpeg:
            return jsonify(error="FFmpeg is required to extract audio before transcription."),503
        audio_path=os.path.join(item["folder"],"talking-head-audio.mp3")
        extract=subprocess.run([ffmpeg,"-y","-i",item["path"],"-vn","-ac","1","-ar","16000","-b:a","96k",audio_path],
                               capture_output=True,text=True,timeout=600)
        if extract.returncode or not os.path.isfile(audio_path) or not os.path.getsize(audio_path):
            return jsonify(error="Could not extract audio from this video."),400
        with open(audio_path,"rb") as fh:
            response=requests.post("https://api.elevenlabs.io/v1/speech-to-text",headers={"xi-api-key":key},data=data,files={"file":("talking-head-audio.mp3",fh,"audio/mpeg")},timeout=(30,600))
        if response.status_code>=400:
            current_app.logger.warning("ElevenLabs transcription returned %s: %s",response.status_code,(response.text or "")[:1200])
            return jsonify(error="ElevenLabs transcription failed. Check your API key, account credits and video audio."),502
        result=response.json(); srt=_srt(result)
        if not srt: return jsonify(error="No speech was detected in this video."),422
        return jsonify(srt=srt,language_code=result.get("language_code"),language_probability=result.get("language_probability"))
    except requests.Timeout: return jsonify(error="Transcription timed out. Try a shorter video."),504
    except requests.RequestException:
        current_app.logger.exception("ElevenLabs request failed"); return jsonify(error="Could not connect to ElevenLabs. Please try again."),502

def _txt(v,limit=180):
    return str(v or "").replace("\\x00","").strip()[:limit]


@talking_head_bp.post("/api/talking-head/auto-plan")
def auto_plan():
    body = request.get_json(silent=True) or {}
    transcript = str(body.get("srt") or "").strip()
    try:
        duration = float(body.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    if not transcript or len(transcript) > 120000:
        return jsonify(error="Transcript is missing or too large. Please transcribe the video again."), 400
    if duration <= 0 or duration > 7200:
        return jsonify(error="Invalid video duration. Upload the video again."), 400
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return jsonify(error="Automatic editing needs a Gemini API key. Add GEMINI_API_KEY in Render Environment Variables."), 503
    prompt = (
        "You are an expert documentary motion-graphics editor. Create a complete timed edit plan for the supplied talking-head transcript. "
        "Return ONLY a JSON array, no markdown. Each object must have s and e in seconds, type from title/lower/split/bullets/stat/quote/callout/chapter, "
        "layout from full/split/lower, title, subtitle, eyebrow, bullets array, color hex, animation fade/zoom/none, "
        "visual_type from bars/stat/steps/timeline/quote/none, visual_title, visual_items array (max 4 short labels), visual_values array (max 4 numbers 1-100), visual_icon (one simple emoji or short symbol), stat_value. "
        "IMPORTANT: this is a documentary motion graphics edit, NOT a subtitle generator. Do not repeat spoken sentences as captions. Every scene should communicate one visual idea using an infographic: animated bar chart, big statistic, 3-step process, timeline, quote treatment, or symbolic icon. "
        "Use concise editorial headlines and visual labels; subtitles are optional and should be short. For bars use only explicitly spoken numeric comparisons; if none exist, choose steps/timeline/icon/quote instead of inventing data. "
        "Use the transcript language. Keep the speaker's face visible: prefer split cards on the right and lower thirds; use full title cards sparingly. "
        "Group speech into meaningful visual beats; use 3-8 second scenes; cover the whole spoken content without excessive overlays. "
        "Never invent facts, numbers, dates, or statistics. Keep every time within video duration. Video duration: " + str(round(duration, 2)) + " seconds. Transcript:\\n" + transcript
    )
    try:
        endpoint = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
        request_body = {"contents":[{"parts":[{"text":prompt}]}],
                        "generationConfig":{"responseMimeType":"application/json","temperature":0.35,"maxOutputTokens":8192}}
        response = None
        # Gemini can temporarily return 503 UNAVAILABLE during capacity spikes.
        # Retry transient provider errors with bounded exponential backoff.
        for attempt in range(4):
            response = requests.post(endpoint, params={"key": key}, json=request_body, timeout=(20, 180))
            if response.status_code not in (429, 500, 502, 503, 504) or attempt == 3:
                break
            retry_after = response.headers.get("Retry-After", "")
            try:
                wait_seconds = min(20, max(2, float(retry_after)))
            except (TypeError, ValueError):
                wait_seconds = 2 ** (attempt + 1)
            current_app.logger.warning("Gemini auto-plan transient HTTP %s; retry %s/3 in %ss",
                                       response.status_code, attempt + 1, wait_seconds)
            import time
            time.sleep(wait_seconds)
        if response.status_code >= 400:
            detail = (response.text or "")[:1000]
            current_app.logger.warning("Gemini auto-plan failed after retries: HTTP %s: %s", response.status_code, detail)
            try:
                provider_message = response.json().get("error", {}).get("message", "")
            except (ValueError, AttributeError):
                provider_message = ""
            if response.status_code == 503:
                return jsonify(error="Gemini is temporarily busy (503). Your API key is configured. Please wait 30–60 seconds and tap Auto Create Video again."), 503
            if response.status_code == 429:
                return jsonify(error="Gemini API quota or rate limit reached (429). Check your Google AI Studio usage limits."), 429
            return jsonify(error="Gemini scene planning failed (HTTP %s). %s" % (response.status_code, provider_message[:240])), 502
        payload = response.json()
        text_out = "".join(part.get("text", "") for candidate in payload.get("candidates", [])
                           for part in candidate.get("content", {}).get("parts", [])).strip()
        text_out = re.sub(r"^```(?:json)?\s*|\s*```$", "", text_out, flags=re.I).strip()
        if text_out.startswith("{") and "[" in text_out:
            text_out = text_out[text_out.find("["):text_out.rfind("]") + 1]
        scenes = json.loads(text_out)
        if not isinstance(scenes, list) or not scenes:
            raise ValueError("AI did not return a valid scene plan.")
        cleaned = []
        for scene in scenes[:150]:
            if not isinstance(scene, dict):
                continue
            try:
                start = max(0.0, float(scene.get("s", 0)))
                end = min(duration, float(scene.get("e", 0)))
            except (TypeError, ValueError):
                continue
            if end <= start or start >= duration:
                continue
            scene["s"], scene["e"] = round(start, 2), round(end, 2)
            if scene.get("layout") not in ("full", "split", "lower"):
                scene["layout"] = "split"
            if scene.get("type") not in ("title", "lower", "split", "bullets", "stat", "quote", "callout", "chapter"):
                scene["type"] = "callout"
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(scene.get("color") or "")):
                scene["color"] = "#55e0bd"
            visual_type = str(scene.get("visual_type") or "steps").lower()
            if visual_type not in ("bars", "stat", "steps", "timeline", "quote", "none"):
                visual_type = "steps"
            scene["visual_type"] = visual_type
            scene["visual_title"] = _txt(scene.get("visual_title") or scene.get("title"), 70)
            items = scene.get("visual_items") or scene.get("bullets") or []
            if not isinstance(items, list): items = []
            scene["visual_items"] = [_txt(x, 32) for x in items[:4] if _txt(x, 32)]
            values = scene.get("visual_values") or []
            if not isinstance(values, list): values = []
            safe_values = []
            for value in values[:4]:
                try: safe_values.append(max(1, min(100, float(value))))
                except (TypeError, ValueError): pass
            scene["visual_values"] = safe_values
            scene["stat_value"] = _txt(scene.get("stat_value"), 24)
            scene["visual_icon"] = _txt(scene.get("visual_icon") or "✦", 4)
            cleaned.append(scene)
        if not cleaned:
            raise ValueError("AI could not create valid timed graphic scenes.")
        return jsonify(scenes=cleaned, count=len(cleaned))
    except requests.Timeout:
        return jsonify(error="AI planning timed out. Try again."), 504
    except (requests.RequestException, ValueError, TypeError, json.JSONDecodeError):
        current_app.logger.exception("Motion Graphics automatic scene planning failed")
        return jsonify(error="Could not create an automatic edit plan. Please retry."), 502

@talking_head_bp.post("/api/talking-head/build")
def build():
    body=request.get_json(silent=True) or {}; vid=str(body.get("video_id") or "")
    with _LOCK: item=_FILES.get(vid)
    if not item or not os.path.isfile(item["path"]): return jsonify(error="Video expired. Please upload it again."),404
    scenes=body.get("scenes"); duration=item["duration"]
    if not isinstance(scenes,list) or not scenes or len(scenes)>150: return jsonify(error="Add 1–150 graphic scenes to the timeline."),400
    ffmpeg=shutil.which("ffmpeg")
    if not ffmpeg: return jsonify(error="FFmpeg is not installed on this server."),503
    quality=str(body.get("quality") or "1080")
    if quality not in ("720","1080"): quality="1080"
    maxw,maxh=(1280,720) if quality=="720" else (1920,1080)
    folder=tempfile.mkdtemp(prefix="clipcut_motion_")
    try:
        filters=[f"[0:v]scale=w='min({maxw},iw)':h='min({maxh},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2[vbase]"]
        current="[vbase]"
        font=next((p for p in ("/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf") if os.path.isfile(p)),None)
        for i,scene in enumerate(scenes):
            if not isinstance(scene,dict): raise ValueError("Each timeline layer must be a JSON object.")
            start=float(scene.get("s",scene.get("start_time",0))); end=float(scene.get("e",scene.get("end_time",0)))
            if start<0 or end<=start or start>=duration: raise ValueError(f"Layer {i+1} has invalid timing.")
            end=min(end,duration)
            layout=str(scene.get("layout") or "full")
            if layout not in ("full","split","lower"): layout="full"
            title=_txt(scene.get("title") or scene.get("text"),180)
            subtitle=_txt(scene.get("subtitle"),240)
            eyebrow=_txt(scene.get("eyebrow"),80)
            bullets=scene.get("bullets") or []
            if not isinstance(bullets,list): bullets=[]
            bullets=[_txt(x,110) for x in bullets[:6] if _txt(x,110)]
            if not title and not subtitle and not eyebrow and not bullets: continue
            color=str(scene.get("color") or "#55e0bd")
            if not re.fullmatch(r"#[0-9a-fA-F]{6}",color): color="#55e0bd"
            accent="0x"+color[1:]
            enable=f"between(t\\,{start:.3f}\\,{end:.3f})"
            chain=[]
            if layout=="split":
                bx,by,bw,bh="iw*0.53","ih*0.13","iw*0.43","ih*0.74"
                bw_anim=f"({bw})*min(1\\,max(0\\,(t-{start:.3f})/0.35))"
                tx,ty,suby,ey="w*0.57","h*0.29","h*0.44","h*0.20"
                title_size,sub_size,ey_size="h/23","h/34","h/48"
                chain.append(f"drawbox=x={bx}:y={by}:w={bw_anim}:h={bh}:color=0x101827@0.91:t=fill:enable='{enable}'")
                chain.append(f"drawbox=x={bx}:y={by}:w=iw*0.009:h={bh}:color={accent}@1:t=fill:enable='{enable}'")
            elif layout=="lower":
                bx,by,bw,bh="iw*0.045","ih*0.75","iw*0.91","ih*0.19"
                bw_anim=f"({bw})*min(1\\,max(0\\,(t-{start:.3f})/0.35))"
                tx,ty,suby,ey="w*0.075","h*0.79","h*0.865","h*0.765"
                title_size,sub_size,ey_size="h/27","h/42","h/55"
                chain.append(f"drawbox=x={bx}:y={by}:w={bw_anim}:h={bh}:color=0x101827@0.86:t=fill:enable='{enable}'")
                chain.append(f"drawbox=x={bx}:y={by}:w=iw*0.008:h={bh}:color={accent}@1:t=fill:enable='{enable}'")
            else:
                bx,by,bw,bh="iw*0.08","ih*0.67","iw*0.84","ih*0.25"
                bw_anim=f"({bw})*min(1\\,max(0\\,(t-{start:.3f})/0.35))"
                tx,ty,suby,ey="(w-text_w)/2","h*0.72","h*0.83","h*0.685"
                title_size,sub_size,ey_size="h/19","h/32","h/48"
                chain.append(f"drawbox=x={bx}:y={by}:w={bw_anim}:h={bh}:color=0x101827@0.82:t=fill:enable='{enable}'")
                chain.append(f"drawbox=x={bx}:y=ih*0.91:w={bw_anim}:h=ih*0.009:color={accent}@1:t=fill:enable='{enable}'")
            def add_text(value,x,y,size,suffix,colour="white"):
                if not value: return
                tf=os.path.join(folder,f"layer_{i}_{suffix}.txt")
                with open(tf,"w",encoding="utf-8") as out: out.write(value.replace("\\","\\\\").replace(":","\\:").replace("'","\\'"))
                anim=str(scene.get("animation") or "fade").lower()
                if anim not in ("fade","zoom","none"): anim="fade"
                alpha=f":alpha='if(lt(t\\,{start:.3f}+0.32)\\,max(0\\,(t-{start:.3f})/0.32)\\,1)'" if anim in ("fade","zoom") else ""
                opts=f"textfile='{tf}':fontcolor={colour}:fontsize={size}:x={x}:y={y}:enable='{enable}':shadowcolor=black@0.55:shadowx=2:shadowy=2{alpha}"
                if font: opts+=f":fontfile='{font}'"
                chain.append("drawtext="+opts)
            add_text(ey,tx,ey,ey_size,"eyebrow",accent)
            add_text(title,tx,ty,title_size,"title")
            add_text(subtitle,tx,suby,sub_size,"subtitle")
            # Story-driven infographic layer: animated bars, steps, timeline or a hero statistic.
            visual_type = str(scene.get("visual_type") or ("steps" if bullets else "none"))
            visual_items = scene.get("visual_items") or bullets
            visual_items = [_txt(x, 32) for x in visual_items[:4] if _txt(x, 32)]
            visual_icon = _txt(scene.get("visual_icon") or "✦", 4)
            visual_title = _txt(scene.get("visual_title") or "", 70)
            if visual_type not in ("bars", "stat", "steps", "timeline", "quote", "none"):
                visual_type = "steps"
            if visual_title:
                add_text(visual_title, tx, "h*0.49" if layout == "split" else "h*0.58",
                         "h/34", f"visual_heading_{i}", accent)
            if visual_icon and visual_type not in ("bars", "none"):
                add_text(visual_icon, "w*0.57" if layout == "split" else "w*0.12",
                         "h*0.55" if layout == "split" else "h*0.70",
                         "h/16", f"visual_icon_{i}", accent)
            visual_values = scene.get("visual_values") or []
            # Place visuals within the card area; keep them compact so the speaker remains visible.
            if visual_type == "stat":
                stat = _txt(scene.get("stat_value") or (visual_items[0] if visual_items else ""), 24)
                if stat:
                    add_text(stat, tx, "h*0.54" if layout == "split" else "h*0.53",
                             "h/11", f"hero_stat_{i}", accent)
            elif visual_type in ("steps", "timeline", "quote") and visual_items:
                base_y = "h*0.61" if layout == "split" else ("h*0.91" if layout == "lower" else "h*0.89")
                for j, item in enumerate(visual_items[:4]):
                    x_pos = f"w*{(0.57 + j*0.085):.3f}" if layout == "split" else f"w*{(0.12 + j*0.22):.3f}"
                    add_text(("①②③④"[j] + "  " + item) if visual_type == "steps" else item,
                             x_pos, base_y, "h/42", f"visual_{j}_{i}", "white")
                    if visual_type == "timeline" and j < len(visual_items)-1:
                        chain.append(f"drawbox=x=w*{(0.12+j*0.22):.3f}:y={base_y}:w=w*0.12:h=h*0.004:color={accent}@0.9:t=fill:enable='{enable}'")
            elif visual_type == "bars":
                vals = visual_values[:4] or [35, 55, 75]
                for j, value in enumerate(vals):
                    bxv = f"w*{(0.57+j*0.085):.3f}" if layout == "split" else f"w*{(0.16+j*0.19):.3f}"
                    byv = "h*0.72" if layout == "split" else "h*0.80"
                    barw = f"w*{(0.055):.3f}*min(1\\,max(0\\,(t-{start:.3f})/0.65))"
                    barh = f"h*0.12*{max(0.01,min(1,float(value)/100)):.3f}*min(1\\,max(0\\,(t-{start:.3f})/0.65))"
                    chain.append(f"drawbox=x={bxv}:y={byv}-({barh}):w={barw}:h={barh}:color={accent}@0.95:t=fill:enable='{enable}'")
                    if j < len(visual_items):
                        label_x = f"w*{(0.55+j*0.085):.3f}" if layout == "split" else f"w*{(0.12+j*0.19):.3f}"
                        add_text(visual_items[j], label_x, "h*0.86" if layout != "split" else "h*0.82",
                                 "h/52", f"bar_label_{j}_{i}", "white")
            if bullets:
                by0="h*0.56" if layout=="split" else ("h*0.885" if layout=="lower" else "h*0.87")
                for j,bullet in enumerate(bullets):
                    add_text("• "+bullet,tx,f"({by0})+{j}*h/27","h/38",f"bullet_{j}")
            label=f"[v{i}]"; filters.append(current + ",".join(chain) + label); current=label
        if len(filters)==1: raise ValueError("No visible graphic layers found. Add text or graphic content to the timeline.")
        output=os.path.join(folder,"ClipCut-Motion-Graphics-Video.mp4")
        cmd=[ffmpeg,"-y","-i",item["path"],"-filter_complex",";".join(filters),"-map",current,"-map","0:a:0?","-c:v","libx264","-preset","ultrafast","-crf","23","-threads","2","-pix_fmt","yuv420p","-c:a","aac","-b:a","192k","-movflags","+faststart",output]
        proc=subprocess.run(cmd,capture_output=True,text=True,timeout=max(300,int(duration*18)))
        if proc.returncode or not os.path.isfile(output) or not os.path.getsize(output):
            current_app.logger.error("Motion Graphics FFmpeg error: %s",(proc.stderr or "")[-3000:])
            raise ValueError("Video rendering failed. Check scene text and timing, then try again.")
        return send_file(output,as_attachment=True,download_name="ClipCut-Motion-Graphics-Video.mp4",mimetype="video/mp4")
    except (ValueError,TypeError,subprocess.TimeoutExpired) as e:
        shutil.rmtree(folder,ignore_errors=True); return jsonify(error=str(e)[:240]),400
    except Exception:
        shutil.rmtree(folder,ignore_errors=True); current_app.logger.exception("Motion Graphics render failed")
        return jsonify(error="Could not render the motion graphics video. Check the project and try again."),500
