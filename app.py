"""Clipcut - backend. Run: python app.py  (or gunicorn app:app)"""
import asyncio, base64, hashlib, hmac, ipaddress, os, re, shutil, socket, struct, subprocess, tempfile, threading, time, uuid, zipfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from datetime import timedelta
from urllib.parse import urljoin, urlparse, unquote, quote

import requests
from PIL import Image, UnidentifiedImageError
from flask import Flask, Response, jsonify, redirect, request, send_file, send_from_directory, session, stream_with_context
from werkzeug.middleware.proxy_fix import ProxyFix

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

MAX_MB = int(os.environ.get("MAX_MB", "2048"))
MAX_BYTES = MAX_MB * 1024 * 1024
LIMIT_TXT = f"{MAX_MB / 1024:g} GB"
MAX_SOURCES = int(os.environ.get("MAX_SOURCES", "8"))
MAX_JOBS = int(os.environ.get("MAX_JOBS", "3"))
FFMPEG = shutil.which("ffmpeg")
FONT = next((p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                         "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf") if os.path.exists(p)), None)
POS = {"tl": "x=24:y=24", "tr": "x=w-tw-24:y=24", "bl": "x=24:y=h-th-24", "br": "x=w-tw-24:y=h-th-24"}
TIERS = {"480": 480, "720": 720, "1080": 1080, "2k": 1440, "4k": 2160}
LABELS = {"480": "480p", "720": "720p", "1080": "1080p", "2k": "2K", "4k": "4K"}
EXT = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".avi", ".mp3", ".m4a", ".ogg", ".wav", ".flac"}
UA = {"User-Agent": "Mozilla/5.0 V-Downloader-Pro"}
JOBS, HITS = {}, {}

app = Flask(__name__, static_folder="static")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)  # real visitor IP behind Render's proxy

# ---------- optional password protection (set APP_PASSWORD on the server) ----------
PASSWORD = os.environ.get("APP_PASSWORD", "")
app.secret_key = os.environ.get("SECRET_KEY") or hashlib.sha256(("vdp-" + PASSWORD).encode()).hexdigest()
app.permanent_session_lifetime = timedelta(days=30)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")))
FAILS = {}
LOGIN_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Clipcut - Login</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#060a16;color:#e8eefc;font-family:"Segoe UI",system-ui,sans-serif}
form{width:min(92vw,380px);background:#0d1426;border:1px solid #1f2b4a;border-radius:22px;padding:28px}
h1{margin:0 0 6px;font-size:1.5rem}p{margin:0 0 18px;color:#8b9bc2}
input{width:100%;box-sizing:border-box;padding:14px;border-radius:12px;border:2px solid #1f2b4a;background:#121b33;color:#e8eefc;font:inherit;font-size:1rem}
input:focus{outline:none;border-color:#3b82f6}
button{width:100%;margin-top:14px;padding:14px;border:0;border-radius:12px;background:linear-gradient(135deg,#1d4ed8,#3b82f6 55%,#38bdf8);color:#fff;font:inherit;font-weight:700;font-size:1rem;cursor:pointer}
.e{color:#f87171;min-height:22px;margin-top:10px}</style></head><body>
<form method="post"><h1>Clipcut</h1><p>Enter the password to continue.</p>
<input type="password" name="password" placeholder="Password" autofocus autocomplete="current-password">
<button type="submit">Log in</button><div class="e">__ERR__</div></form></body></html>"""


@app.before_request
def require_login():
    p = request.path
    if (not PASSWORD or p in ("/login", "/icon.svg") or p.lstrip("/") in PWA_FILES
            or (p.startswith("/google") and p.endswith(".html")) or session.get("ok")):
        return None
    if p.startswith("/api/"):
        return jsonify(error="Please log in first."), 401
    return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not PASSWORD:
        return redirect("/")
    err = ""
    if request.method == "POST":
        ip, now = request.remote_addr, time.time()
        FAILS[ip] = [t for t in FAILS.get(ip, []) if now - t < 900]
        if len(FAILS[ip]) >= 8:
            err = "Too many attempts. Try again in 15 minutes."
        elif hmac.compare_digest(request.form.get("password", "").encode(), PASSWORD.encode()):
            session.permanent = True
            session["ok"] = True
            return redirect("/")
        else:
            FAILS[ip].append(now)
            err = "Wrong password."
    return Response(LOGIN_PAGE.replace("__ERR__", err), mimetype="text/html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


# ---------- installable web app (PWA) + Google Search Console file ----------
PWA_FILES = {  # installable-app files, served from the folder next to app.py
    "manifest.json": "application/manifest+json",
    "sw.js": "application/javascript",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "apple-touch-icon.png": "image/png",
}


def _pwa_view(name):
    def view():
        base = os.path.dirname(os.path.abspath(__file__))
        r = send_from_directory(base, name, mimetype=PWA_FILES[name])
        r.headers["Cache-Control"] = "no-cache"  # so a new manifest/icon/sw is picked up quickly
        return r
    view.__name__ = "pwa_" + re.sub(r"\W", "_", name)
    return view


for _n in PWA_FILES:
    app.add_url_rule("/" + _n, view_func=_pwa_view(_n))


@app.get("/icon.svg")
def icon():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
           '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
           '<stop offset="0" stop-color="#1d4ed8"/><stop offset="1" stop-color="#38bdf8"/></linearGradient></defs>'
           '<rect width="512" height="512" rx="110" fill="url(#g)"/>'
           '<path d="M256 110v190m0 0l-80-80m80 80l80-80M140 380h232" stroke="#fff" stroke-width="40" '
           'stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>')
    return Response(svg, mimetype="image/svg+xml")


@app.get("/<name>.html")
def google_verify(name):
    base = os.path.dirname(os.path.abspath(__file__))
    if name.startswith("google") and os.path.isfile(os.path.join(base, name + ".html")):
        return send_from_directory(base, name + ".html")
    return jsonify(error="Not found."), 404

app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES + (8 << 20)  # file + multipart overhead


class Cancelled(Exception):
    pass


# ---------- safety: only public http(s) hosts, no redirects into private networks ----------
def check_host(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("Enter a valid http(s) link.")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror:
        raise ValueError("Could not find that website.")
    if any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
        raise ValueError("That address is not allowed.")


def open_url(url):
    for _ in range(6):
        check_host(url)
        r = requests.get(url, stream=True, allow_redirects=False, timeout=(8, 20), headers=UA)
        if r.status_code in (301, 302, 303, 307, 308):
            url = urljoin(url, r.headers.get("Location", ""))
            r.close()
            continue
        if r.status_code >= 400:
            r.close()
            raise ValueError(f"The website answered with error {r.status_code}.")
        return r, url
    raise ValueError("Too many redirects.")


def is_media(r, url):
    ct = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    ok = ct.startswith(("video/", "audio/")) or ct == "application/ogg" or (
        ct in ("application/octet-stream", "binary/octet-stream") and ext in EXT)
    return ok, ct


def filename(r, url):
    cd = r.headers.get("Content-Disposition", "")
    if "filename*=" in cd:
        return unquote(cd.split("filename*=")[1].split("''")[-1].strip('"; '))
    if "filename=" in cd:
        return cd.split("filename=")[1].strip('"; ')
    return unquote(os.path.basename(urlparse(url).path)) or "video"


@app.before_request
def rate_limit():
    if request.path.startswith("/api/"):
        now, ip = time.time(), request.remote_addr
        HITS[ip] = [t for t in HITS.get(ip, []) if now - t < 60] + [now]
        if len(HITS[ip]) > 300:
            return jsonify(error="Too many requests. Please wait a minute."), 429


@app.get("/")
def home():
    base = os.path.dirname(os.path.abspath(__file__))  # index.html next to app.py wins; static/ still works
    return send_from_directory(base if os.path.exists(os.path.join(base, "index.html")) else os.path.join(base, "static"), "index.html")


# ---------- info ----------
def short(f):
    w, h = f.get("width"), f.get("height")
    return min(w, h) if w and h else (h or 0)


def tiers_for(info):
    fm = [f for f in info.get("formats", []) if f.get("vcodec") not in (None, "none")
          and (FFMPEG or f.get("acodec") not in (None, "none"))]
    out = {}
    for k, v in TIERS.items():
        c = [f for f in fm if v * 0.9 <= short(f) <= v * 1.15]
        if c:
            out[k] = max(c, key=lambda f: (short(f), f.get("tbr") or 0))
    return out, fm


@app.post("/api/info")
def info():
    url = ((request.json or {}).get("url") or "").strip()
    try:
        r, final = open_url(url)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except requests.RequestException:
        return jsonify(error="Could not reach that link."), 400

    ok, ct = is_media(r, final)
    if ok:
        size = int(r.headers.get("Content-Length") or 0) or None
        name = filename(r, final)
        r.close()
        if size and size > MAX_BYTES:
            return jsonify(error=f"Failed: file is larger than the {LIMIT_TXT} limit."), 400
        return jsonify(kind="direct", title=name, size=size, duration=None, thumbnail=None,
                       format=os.path.splitext(name)[1].lstrip(".") or ct.split("/")[-1],
                       qualities=[{"id": "original", "label": "Original quality", "sub": "Source file as is"}],
                       audio=bool(FFMPEG), watermark=bool(FFMPEG))
    r.close()
    if not yt_dlp:
        return jsonify(error="This is not a direct video file link."), 400
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True, "skip_download": True}) as y:
            d = y.extract_info(url, download=False)
    except Exception:
        return jsonify(error="This link is not a supported video source."), 400

    tiers, fm = tiers_for(d)
    quals = [{"id": k, "label": LABELS[k], "size": f.get("filesize") or f.get("filesize_approx")}
             for k, f in tiers.items()]
    if not quals:
        best = max((short(f) for f in fm), default=0)
        quals = [{"id": "best", "label": "Best available", "sub": f"{best}p" if best else "Audio only"}]
    return jsonify(kind="extracted", title=d.get("title") or "Untitled", thumbnail=d.get("thumbnail"),
                   duration=d.get("duration_string"), format=d.get("ext"),
                   size=quals[-1].get("size"), qualities=quals, audio=bool(FFMPEG), watermark=bool(FFMPEG))


# ---------- direct streaming (original file, no server storage) ----------
@app.get("/api/direct")
def direct():
    try:
        r, final = open_url(request.args.get("url", ""))
    except (ValueError, requests.RequestException) as e:
        return jsonify(error=str(e)), 400
    ok, ct = is_media(r, final)
    size = int(r.headers.get("Content-Length") or 0)
    if not ok or size > MAX_BYTES:
        r.close()
        return jsonify(error="This file cannot be downloaded here."), 400

    def gen():
        got = 0
        try:
            for c in r.iter_content(1 << 16):
                got += len(c)
                if got > MAX_BYTES:
                    break
                yield c
        finally:
            r.close()

    h = {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename(r, final))}
    if size:
        h["Content-Length"] = str(size)
    return Response(stream_with_context(gen()), mimetype=ct, headers=h)


# ---------- jobs: server-side prepare (quality selection / MP3), then download ----------
def convert(j, src, outname):
    out = os.path.join(j["dir"], "out.mp3")
    p = subprocess.run([FFMPEG, "-y", "-i", src, "-vn", "-codec:a", "libmp3lame", "-b:a", "192k", out],
                       capture_output=True)
    if p.returncode:
        raise ValueError("Audio conversion failed.")
    j["path"], j["name"] = out, outname


def clean_wm_text(wm):
    return "".join(c for c in str((wm or {}).get("text") or "") if c.isprintable())[:40].strip()


def apply_wm(j, wm):
    text = clean_wm_text(wm)
    if not text:
        raise ValueError("Enter the watermark name.")
    j["status"], j["pct"] = "processing", 100
    tf, out = os.path.join(j["dir"], "wm.txt"), os.path.join(j["dir"], "wm_out.mp4")
    with open(tf, "w", encoding="utf-8") as f:
        f.write(text)
    flt = "drawtext=textfile=%s:%sfontcolor=white@0.85:fontsize=h/24:box=1:boxcolor=black@0.35:boxborderw=10:%s" % (
        tf, f"fontfile={FONT}:" if FONT else "", POS.get(wm.get("pos"), POS["br"]))
    pr = subprocess.Popen([FFMPEG, "-y", "-i", j["path"], "-vf", flt, "-c:v", "libx264", "-preset", "ultrafast",
                           "-crf", "27", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while pr.poll() is None:
        if j["cancel"].is_set():
            pr.kill()
            raise Cancelled
        time.sleep(0.5)
    if pr.returncode:
        raise ValueError("Adding the watermark failed.")
    j["path"], j["name"] = out, os.path.splitext(j["name"])[0] + "_watermarked.mp4"


def run_direct_audio(j, url, q):
    wm = j.get("wm")
    if q != "mp3" and not wm:
        raise ValueError("Use the direct download for the original file.")
    r, final = open_url(url)
    ok, _ = is_media(r, final)
    if not ok:
        raise ValueError("Not a media file.")
    name = filename(r, final)
    total = int(r.headers.get("Content-Length") or 0)
    src, got = os.path.join(j["dir"], "src"), 0
    j["status"] = "downloading"
    with open(src, "wb") as f:
        for c in r.iter_content(1 << 16):
            if j["cancel"].is_set():
                raise Cancelled
            got += len(c)
            if got > MAX_BYTES:
                raise ValueError(f"Failed: file is larger than the {LIMIT_TXT} limit.")
            f.write(c)
            j["pct"] = got * 100 / total if total else 0
    r.close()
    if q == "mp3":
        j["status"] = "processing"
        convert(j, src, os.path.splitext(name)[0] + ".mp3")
    else:
        j["path"], j["name"] = src, name
        apply_wm(j, wm)


def run_extracted(j, url, q):
    def hook(d):
        if j["cancel"].is_set():
            raise Cancelled
        if d["status"] == "downloading":
            t = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if t > MAX_BYTES:
                raise ValueError(f"Failed: file is larger than the {LIMIT_TXT} limit.")
            if t:
                j["pct"] = d["downloaded_bytes"] * 100 / t
        elif d["status"] == "finished":
            j["status"], j["pct"] = "processing", 100

    o = {"quiet": True, "noplaylist": True, "progress_hooks": [hook],
         "outtmpl": os.path.join(j["dir"], "%(title).80s.%(ext)s")}
    if FFMPEG:
        o["ffmpeg_location"], o["merge_output_format"] = FFMPEG, "mp4"
    with yt_dlp.YoutubeDL({"quiet": True, "noplaylist": True}) as y:
        d = y.extract_info(url, download=False)
    if q == "mp3":
        o["format"] = "bestaudio/best"
        o["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
    elif q in TIERS:
        f = tiers_for(d)[0].get(q)
        if not f:
            raise ValueError("That quality is not available for this video.")
        fid = f["format_id"]
        o["format"] = fid if f.get("acodec") not in (None, "none") else f"{fid}+bestaudio/{fid}"
    else:
        o["format"] = "bestvideo*+bestaudio/best" if FFMPEG else "best"
    j["status"] = "downloading"
    with yt_dlp.YoutubeDL(o) as y:
        y.download([url])
    files = [os.path.join(j["dir"], x) for x in os.listdir(j["dir"])]
    if not files:
        raise ValueError("No file was produced.")
    j["path"] = max(files, key=os.path.getsize)
    j["name"] = os.path.basename(j["path"])
    if j.get("wm") and q != "mp3":
        apply_wm(j, j["wm"])


def worker(j, fn, url, q):
    try:
        fn(j, url, q)
        j["status"] = "ready"
    except Exception as e:
        if j.get("keep"):
            shutil.rmtree(j["dir"], ignore_errors=True)
        if j["cancel"].is_set():
            j["status"] = "cancelled"
        else:
            j["status"] = "error"
            j["error"] = str(e)[:200] if isinstance(e, ValueError) else "This download could not be prepared."


def start_job(fn, arg, q=None, keep=False, wm=None):
    if sum(j["status"] in ("queued", "downloading", "processing") for j in JOBS.values()) >= MAX_JOBS:
        return None
    j = {"id": uuid.uuid4().hex, "status": "queued", "pct": 0, "error": None, "path": None, "name": None,
         "cancel": threading.Event(), "t": time.time(), "dir": tempfile.mkdtemp(prefix="vdp_"),
         "keep": keep, "source": None, "files": [], "wm": wm}
    JOBS[j["id"]] = j
    threading.Thread(target=worker, args=(j, fn, arg, q), daemon=True).start()
    return j


@app.post("/api/jobs")
def create_job():
    b = request.json or {}
    url, q, kind = (b.get("url") or "").strip(), b.get("quality"), b.get("kind")
    try:
        check_host(url)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    wm = b.get("wm") if isinstance(b.get("wm"), dict) and q != "mp3" else None
    if wm and (not FFMPEG or not clean_wm_text(wm)):
        return jsonify(error="Enter a watermark name (watermarks need FFmpeg on the server)."), 400
    if q == "mp3" and not FFMPEG:
        return jsonify(error="MP3 conversion is not available on this server."), 400
    if kind == "extracted" and not yt_dlp:
        return jsonify(error="Not supported."), 400
    j = start_job(run_extracted if kind == "extracted" else run_direct_audio, url, q, wm=wm)
    if not j:
        return jsonify(error="Server is busy. Try again in a minute."), 429
    return jsonify(id=j["id"])


@app.get("/api/jobs/<jid>")
def job_status(jid):
    j = JOBS.get(jid)
    if not j:
        return jsonify(error="Job not found."), 404
    return jsonify(status=j["status"], pct=round(j["pct"], 1), error=j["error"], source=j["source"],
                   files=[{"i": i, "name": f["name"], "size": f["size"]} for i, f in enumerate(j["files"])])


@app.delete("/api/jobs/<jid>")
def job_cancel(jid):
    j = JOBS.get(jid)
    if j:
        j["cancel"].set()
    return jsonify(ok=True)


@app.get("/api/jobs/<jid>/file")
def job_file(jid):
    j = JOBS.get(jid)
    if not j or j["status"] != "ready":
        return jsonify(error="File is not ready."), 404
    return send_file(j["path"], as_attachment=True, download_name=j["name"])


# ---------- Clip: sources (uploaded or from a link) -> clips ----------
SOURCES = {}
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
AUDIO_EXT = {".mp3", ".m4a", ".ogg", ".wav", ".flac"}


def clean_name(n, default="file"):
    n = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", os.path.basename(n or "")).strip(" .")
    return n[:120] or default


def hsize(b):
    for u in ("B", "KB", "MB", "GB"):
        if b < 1024 or u == "GB":
            return f"{b:.1f} {u}" if u != "B" else f"{b} B"
        b /= 1024


def probe(path):
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        return float(out)
    except Exception:
        return None


def drop_source(sid):
    s = SOURCES.pop(sid, None)
    if s:
        shutil.rmtree(s["dir"], ignore_errors=True)


def add_source(path, name, kind, folder):
    while len(SOURCES) >= MAX_SOURCES:  # keep disk use small: forget the oldest
        drop_source(min(SOURCES, key=lambda k: SOURCES[k]["t"]))
    sid = uuid.uuid4().hex
    s = {"id": sid, "path": path, "name": name, "kind": kind, "dir": folder, "t": time.time(),
         "size": os.path.getsize(path), "duration": probe(path) if kind != "image" else None}
    SOURCES[sid] = s
    return {k: s[k] for k in ("id", "name", "kind", "size", "duration")}


@app.errorhandler(413)
def too_large(_e):
    return jsonify(error=f"Failed: file is larger than the {LIMIT_TXT} limit."), 413


@app.get("/api/config")
def config():
    return jsonify(max_bytes=MAX_BYTES, limit=LIMIT_TXT, clip=bool(FFMPEG))


@app.post("/api/upload")
def upload():
    f = request.files.get("file")
    kind = "image" if request.form.get("kind") == "image" else "video"
    if not f or not f.filename:
        return jsonify(error="No file received."), 400
    name = clean_name(f.filename)
    ext = os.path.splitext(name)[1].lower()
    mt = (f.mimetype or "").lower()
    ok = (ext in IMG_EXT or mt.startswith("image/")) if kind == "image" else (
        ext in EXT or mt.startswith(("video/", "audio/")))
    if not ok:
        return jsonify(error="This file type is not supported."), 400
    folder = tempfile.mkdtemp(prefix="vdp_src_")
    path = os.path.join(folder, "src" + (ext or (".jpg" if kind == "image" else ".mp4")))
    try:
        f.save(path)
        size = os.path.getsize(path)
        if size > MAX_BYTES:
            raise ValueError(f"Failed: file is {hsize(size)}, the limit is {LIMIT_TXT}.")
        k = "image" if kind == "image" else ("audio" if os.path.splitext(path)[1] in AUDIO_EXT else "video")
        return jsonify(add_source(path, name, k, folder))
    except ValueError as e:
        shutil.rmtree(folder, ignore_errors=True)
        return jsonify(error=str(e)), 413
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        return jsonify(error="Upload failed."), 500


def run_source(j, url, _q):
    """Download a link (direct file or yt-dlp source) so it can be clipped."""
    r, final = open_url(url)
    ok, _ = is_media(r, final)
    j["status"] = "downloading"
    if ok:
        name = clean_name(filename(r, final), "video")
        ext = os.path.splitext(name)[1].lower() or ".mp4"
        total = int(r.headers.get("Content-Length") or 0)
        if total > MAX_BYTES:
            r.close()
            raise ValueError(f"Failed: file is {hsize(total)}, the limit is {LIMIT_TXT}.")
        path, got = os.path.join(j["dir"], "src" + ext), 0
        with open(path, "wb") as fh:
            for c in r.iter_content(1 << 16):
                if j["cancel"].is_set():
                    raise Cancelled
                got += len(c)
                if got > MAX_BYTES:
                    raise ValueError(f"Failed: file is larger than the {LIMIT_TXT} limit.")
                fh.write(c)
                j["pct"] = got * 100 / total if total else 0
        r.close()
    else:
        r.close()
        if not yt_dlp:
            raise ValueError("This is not a direct video file link.")

        def hook(d):
            if j["cancel"].is_set():
                raise Cancelled
            if d["status"] == "downloading":
                t = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if t > MAX_BYTES:
                    raise ValueError(f"Failed: file is larger than the {LIMIT_TXT} limit.")
                if t:
                    j["pct"] = d["downloaded_bytes"] * 100 / t

        o = {"quiet": True, "noplaylist": True, "progress_hooks": [hook], "max_filesize": MAX_BYTES,
             "outtmpl": os.path.join(j["dir"], "%(title).80s.%(ext)s"),
             "format": "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b" if FFMPEG else "b[height<=1080]/b"}
        if FFMPEG:
            o["ffmpeg_location"], o["merge_output_format"] = FFMPEG, "mp4"
        with yt_dlp.YoutubeDL(o) as y:
            y.download([url])
        files = [os.path.join(j["dir"], x) for x in os.listdir(j["dir"]) if not x.endswith((".part", ".ytdl"))]
        if not files:
            raise ValueError(f"Could not download this link (it may be over the {LIMIT_TXT} limit).")
        path = max(files, key=os.path.getsize)
        name = clean_name(os.path.basename(path))
        if os.path.getsize(path) > MAX_BYTES:
            raise ValueError(f"Failed: file is larger than the {LIMIT_TXT} limit.")
    kind = "audio" if os.path.splitext(path)[1].lower() in AUDIO_EXT else "video"
    j["source"] = add_source(path, name, kind, j["dir"])


@app.post("/api/source/link")
def source_link():
    url = ((request.json or {}).get("url") or "").strip()
    try:
        check_host(url)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    j = start_job(run_source, url, keep=True)
    if not j:
        return jsonify(error="Server is busy. Try again in a minute."), 429
    return jsonify(id=j["id"])


@app.get("/api/source/<sid>/stream")
def source_stream(sid):
    s = SOURCES.get(sid)
    if not s:
        return jsonify(error="File expired. Please add it again."), 404
    s["t"] = time.time()
    return send_file(s["path"], conditional=True)


_ENC = None


def venc():
    """Video encoder arguments: near-lossless and fast. Uses a GPU encoder when the server has one."""
    global _ENC
    if _ENC is None:
        _ENC = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p"]
        for args in (["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "19", "-b:v", "0", "-pix_fmt", "yuv420p"],
                     ["-c:v", "h264_videotoolbox", "-q:v", "65", "-pix_fmt", "yuv420p"]):
            try:
                r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
                                    "-frames:v", "3"] + args + ["-f", "null", "-"], capture_output=True, timeout=15)
                if r.returncode == 0:
                    _ENC = args
                    break
            except Exception:
                pass
    return _ENC


def ffprogress(j, cmd, total):
    """Run ffmpeg, update j['pct'] from its progress output, stop quickly when cancelled."""
    p = subprocess.Popen(cmd[:-1] + ["-progress", "pipe:1", "-nostats", cmd[-1]], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    for line in p.stdout:
        if j["cancel"].is_set():
            p.kill()
            p.wait()
            raise Cancelled
        if line.startswith("out_time_us=") and total:
            try:
                j["pct"] = min(99, int(line.split("=")[1]) / 1e6 / total * 100)
            except ValueError:
                pass
    p.wait()
    return p.returncode == 0


def ffrun(j, cmd):
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while p.poll() is None:
        if j["cancel"].is_set():
            p.kill()
            p.wait()
            raise Cancelled
        time.sleep(0.3)
    return p.returncode == 0


def clip_cmd(s, a, b, mode, out):
    d, src = f"{b - a:.3f}", s["path"]
    mp4 = ["-movflags", "+faststart"] if out.endswith(".mp4") else []
    if s["kind"] == "image":
        return [FFMPEG, "-y", "-loop", "1", "-i", src, "-t", d, "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-r", "30", "-c:v", "libx264",
                "-preset", "veryfast"] + mp4 + [out]
    head = [FFMPEG, "-y", "-ss", f"{a:.3f}", "-i", src, "-t", d]
    if s["kind"] == "audio":
        return head + ["-vn", "-c", "copy", out]
    m = ["-map", "0:v:0?", "-map", "0:a:0?"]
    if mode == "fast":  # no re-encoding: finishes in seconds
        return head + m + ["-c", "copy", "-avoid_negative_ts", "make_zero"] + mp4 + [out]
    return head + m + venc() + ["-c:a", "aac", "-b:a", "192k"] + mp4 + [out]


def run_clip(j, body, _q):
    s = SOURCES.get(body["source"])
    if not s or not os.path.exists(s["path"]):
        raise ValueError("The source file expired. Please add it again.")
    sext = os.path.splitext(s["path"])[1].lower()
    base = os.path.splitext(s["name"])[0][:60] or "clip"
    mode, clips = body["mode"], body["clips"]
    j["status"] = "processing"
    for n, (a, b, pre) in enumerate(clips, 1):
        if pre:  # a clip that was sent to Text and came back: use that finished file as it is
            ps = SOURCES.get(pre)
            if not ps or not os.path.exists(ps["path"]):
                raise ValueError(f"Clip {n} (with text) expired. Please add the text again.")
            out = os.path.join(j["dir"], f"{base}_clip{n}_text{os.path.splitext(ps['path'])[1]}")
            try:
                os.link(ps["path"], out)
            except OSError:
                shutil.copyfile(ps["path"], out)
            j["files"].append({"name": os.path.basename(out), "path": out, "size": os.path.getsize(out)})
            j["pct"] = n * 100 / len(clips)
            continue
        if s["kind"] == "audio":
            ext = sext
        elif s["kind"] == "video" and mode == "fast" and sext in (".mkv", ".webm"):
            ext = sext
        else:
            ext = ".mp4"
        label = "video" if s["kind"] == "image" else f"clip{n}"
        out = os.path.join(j["dir"], f"{base}_{label}{ext}")
        ok = ffrun(j, clip_cmd(s, a, b, mode, out))
        if not ok and mode == "fast" and s["kind"] == "video":  # codec not copyable -> re-encode this one
            out = os.path.splitext(out)[0] + ".mp4"
            ok = ffrun(j, clip_cmd(s, a, b, "precise", out))
        if not ok or not os.path.exists(out) or os.path.getsize(out) == 0:
            raise ValueError(f"Clip {n} could not be created. Check the start and end times.")
        j["files"].append({"name": os.path.basename(out), "path": out, "size": os.path.getsize(out)})
        j["pct"] = n * 100 / len(clips)


@app.post("/api/clip")
def create_clip():
    b = request.json or {}
    if not FFMPEG:
        return jsonify(error="Clip needs FFmpeg, which is not installed on this server."), 400
    s = SOURCES.get(b.get("source"))
    if not s:
        return jsonify(error="The source file expired. Please add it again."), 400
    mode = "precise" if b.get("mode") == "precise" else "fast"
    try:
        if s["kind"] == "image":
            d = float(b.get("seconds") or 5)
            if not 1 <= d <= 600:
                raise ValueError
            clips = [(0.0, d, None)]
        else:
            clips = []
            for c in (b.get("clips") or [])[:20]:
                if c.get("src"):
                    if c["src"] not in SOURCES:
                        return jsonify(error="A clip with text expired. Please add the text again."), 400
                    clips.append((0.0, 0.0, c["src"]))
                    continue
                a, e = float(c["start"]), float(c["end"])
                if a < 0 or e <= a or e - a > 6 * 3600:
                    raise ValueError
                if s.get("duration") and a >= s["duration"]:
                    return jsonify(error="Start time is after the end of the video."), 400
                clips.append((a, e, None))
            if not clips:
                raise ValueError
    except (ValueError, TypeError, KeyError):
        return jsonify(error="Check your start and end times."), 400
    j = start_job(run_clip, {"source": s["id"], "clips": clips, "mode": mode})
    if not j:
        return jsonify(error="Server is busy. Try again in a minute."), 429
    return jsonify(id=j["id"])


@app.get("/api/jobs/<jid>/files/<int:i>")
def job_clip_file(jid, i):
    j = JOBS.get(jid)
    if not j or j["status"] != "ready" or not 0 <= i < len(j["files"]):
        return jsonify(error="File is not ready."), 404
    return send_file(j["files"][i]["path"], as_attachment=True, download_name=j["files"][i]["name"])


@app.get("/api/jobs/<jid>/zip")
def job_zip(jid):
    j = JOBS.get(jid)
    if not j or j["status"] != "ready" or not j["files"]:
        return jsonify(error="File is not ready."), 404
    zp = os.path.join(j["dir"], "clips.zip")
    if not os.path.exists(zp):
        tmp = zp + f".{uuid.uuid4().hex[:6]}.tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as z:  # video is already compressed
            for f in j["files"]:
                z.write(f["path"], f["name"])
        os.replace(tmp, zp)
    return send_file(zp, as_attachment=True, download_name="clips.zip")


# ---------- timeline editor export: keep the chosen parts, join them into one video ----------
def has_audio(path):
    exe = shutil.which("ffprobe")
    if not exe:
        return True
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=20)
        return bool(r.stdout.strip())
    except Exception:
        return True


def run_edit(j, body, _q):
    s = SOURCES.get(body["source"])
    if not s or not os.path.exists(s["path"]):
        raise ValueError("The source file expired. Please add it again.")
    segs = body["segments"]
    total = sum(b - a for a, b in segs)
    aud = has_audio(s["path"])
    cmd, flt = [FFMPEG, "-y"], []
    for i, (a, b) in enumerate(segs):  # one fast-seeking input per part keeps picture and sound in sync
        cmd += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", s["path"]]
        flt.append(f"[{i}:v:0]setpts=PTS-STARTPTS[v{i}]")
        if aud:
            flt.append(f"[{i}:a:0]aresample=48000,asetpts=PTS-STARTPTS[a{i}]")
    ins = "".join(f"[v{i}][a{i}]" if aud else f"[v{i}]" for i in range(len(segs)))
    flt.append(f"{ins}concat=n={len(segs)}:v=1:a={1 if aud else 0}[v]" + ("[a]" if aud else ""))
    base = os.path.splitext(s["name"])[0][:60] or "video"
    out = os.path.join(j["dir"], f"{base}_edited.mp4")
    cmd += ["-filter_complex", ";".join(flt), "-map", "[v]"] + (["-map", "[a]"] if aud else [])
    cmd += venc() + (["-c:a", "aac", "-b:a", "192k"] if aud else []) + ["-movflags", "+faststart", out]
    j["status"] = "processing"
    if not ffprogress(j, cmd, total) or not os.path.exists(out) or os.path.getsize(out) == 0:
        raise ValueError("The edited video could not be created.")
    if body.get("as") == "source":  # hand the finished video to the Clip section
        j["source"] = add_source(out, os.path.basename(out), "video", j["dir"])
    j["files"].append({"name": os.path.basename(out), "path": out, "size": os.path.getsize(out)})
    j["pct"] = 100


@app.post("/api/edit")
def create_edit():
    b = request.json or {}
    if not FFMPEG:
        return jsonify(error="Editing needs FFmpeg, which is not installed on this server."), 400
    s = SOURCES.get(b.get("source"))
    if not s or s["kind"] != "video":
        return jsonify(error="The source file expired. Please add it again."), 400
    try:
        segs = []
        for a, e in (b.get("segments") or [])[:100]:
            a, e = float(a), float(e)
            if a < 0 or e - a < 0.05 or (s.get("duration") and a >= s["duration"]):
                raise ValueError
            segs.append((a, e))
        if not segs:
            raise ValueError
    except (ValueError, TypeError):
        return jsonify(error="Check the edited timeline and try again."), 400
    as_src = b.get("as") == "source"
    j = start_job(run_edit, {"source": s["id"], "segments": segs, "as": "source" if as_src else None}, keep=as_src)
    if not j:
        return jsonify(error="Server is busy. Try again in a minute."), 429
    return jsonify(id=j["id"])


# ---------- Text: put text layers (rendered by the browser as PNG) on a video or photo ----------
ANIMS = ("none", "fade", "slideup", "slideleft")


def png_size(b):
    if b[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("A text image was not valid.")
    return struct.unpack(">II", b[16:24])


def run_text(j, body, _q):
    s = SOURCES.get(body["source"])
    if not s or not os.path.exists(s["path"]):
        raise ValueError("The file expired. Please add it again.")
    photo, rng = s["kind"] == "image", body.get("range")
    secs = body.get("seconds") if photo else None
    pimg = photo and not secs  # a still picture (no timing); a photo with seconds becomes a video
    cmd = [FFMPEG, "-y"]
    if secs:
        cmd += ["-loop", "1", "-framerate", "25", "-t", f"{secs:.3f}", "-i", s["path"]]
        total = float(secs)
    elif rng and not photo:
        cmd += ["-ss", f"{rng[0]:.3f}", "-t", f"{rng[1] - rng[0]:.3f}", "-i", s["path"]]
        total = rng[1] - rng[0]
    else:
        cmd += ["-i", s["path"]]
        total = s.get("duration") or 0
    flt, prev = [], "0:v"
    if secs:
        flt.append("[0:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[b0]")
        prev = "b0"
    for k, L in enumerate(body["layers"]):
        pth = os.path.join(j["dir"], f"t{k}.png")
        with open(pth, "wb") as f:
            f.write(L["png"])
        w, h = png_size(L["png"])
        cmd += ["-i", pth] if pimg else ["-loop", "1", "-framerate", "25", "-i", pth]
        X, Y, st, en, an, ad = L["x"], L["y"], L["start"], L["end"], L["anim"], L["animDur"]
        ch = f"[{k + 1}:v]format=rgba"
        xe, ye = str(X), str(Y)
        if not pimg:
            if an in ("fade", "slideup", "slideleft"):
                ch += f",fade=t=in:st=0:d={ad:.2f}:alpha=1"
            if an == "fade":
                ch += f",fade=t=out:st={max(0.0, en - st - ad):.2f}:d={ad:.2f}:alpha=1"
            prog = f"(1-min(1,max(0,(t-{st:.3f})/{ad:.2f})))"
            if an == "slideup":
                ye = f"'{Y}+{prog}*{int(h * 0.8)}'"
            elif an == "slideleft":
                xe = f"'{X}-{prog}*{int(w * 1.0)}'"
            ch += f",setpts=PTS+{st:.3f}/TB"
        flt.append(ch + f"[t{k}]")
        en_expr = "" if pimg else f":enable='between(t,{st:.3f},{en:.3f})'"
        flt.append(f"[{prev}][t{k}]overlay=x={xe}:y={ye}{en_expr}:shortest=1[o{k}]")
        prev = f"o{k}"
    base = os.path.splitext(s["name"])[0][:60] or "file"
    cmd += ["-filter_complex", ";".join(flt), "-map", f"[{prev}]"]
    j["status"] = "processing"
    if pimg:
        ext = ".png" if s["path"].lower().endswith(".png") else ".jpg"
        out = os.path.join(j["dir"], f"{base}_text{ext}")
        ok = ffrun(j, cmd + ["-frames:v", "1"] + ([] if ext == ".png" else ["-q:v", "2"]) + [out])
    else:
        out = os.path.join(j["dir"], f"{base}_text.mp4")
        tail = venc() + ["-movflags", "+faststart"]
        copyable = os.path.splitext(s["path"])[1].lower() in (".mp4", ".m4v", ".mov")
        audios = ([["-c:a", "copy"]] if copyable else []) + [["-c:a", "aac", "-b:a", "192k"]]
        ok = False
        for audio in audios:  # copy the original sound when possible, else re-encode it
            ok = ffprogress(j, cmd + ["-map", "0:a:0?"] + audio + tail + [out], total)
            if ok:
                break
    if not ok or not os.path.exists(out) or os.path.getsize(out) == 0:
        raise ValueError("The text could not be added to this file.")
    if body.get("as") == "clip":  # result goes back to the Clip section as a ready clip
        j["source"] = add_source(out, os.path.basename(out), "video", j["dir"])
    j["files"].append({"name": os.path.basename(out), "path": out, "size": os.path.getsize(out)})
    j["pct"] = 100


@app.post("/api/text")
def create_text():
    b = request.json or {}
    if not FFMPEG:
        return jsonify(error="Text needs FFmpeg, which is not installed on this server."), 400
    s = SOURCES.get(b.get("source"))
    if not s or s["kind"] not in ("video", "image"):
        return jsonify(error="The file expired. Please add it again."), 400
    try:
        layers = []
        secs = None
        if s["kind"] == "image" and b.get("seconds"):
            secs = float(b["seconds"])
            if not 1 <= secs <= 600:
                raise ValueError
        for L in (b.get("layers") or [])[:30]:
            png = base64.b64decode(str(L["png"]).split(",", 1)[-1])
            if len(png) > 12 * 1024 * 1024:
                raise ValueError
            an = L.get("anim") if L.get("anim") in ANIMS else "none"
            st, en = float(L.get("start") or 0), float(L.get("end") or 0)
            if (s["kind"] == "video" or secs) and (st < 0 or en <= st):
                raise ValueError
            layers.append({"png": png, "x": int(L["x"]), "y": int(L["y"]), "start": st, "end": en, "anim": an,
                           "animDur": min(3.0, max(0.1, float(L.get("animDur") or 0.5)))})
        if not layers:
            return jsonify(error="Add at least one text first."), 400
        rng = None
        if b.get("range") and s["kind"] == "video":
            a, e = float(b["range"][0]), float(b["range"][1])
            if a < 0 or e <= a:
                raise ValueError
            rng = (a, e)
    except (ValueError, TypeError, KeyError, IndexError):
        return jsonify(error="Check your text settings and try again."), 400
    as_clip = b.get("as") == "clip"
    j = start_job(run_text, {"source": s["id"], "layers": layers, "range": rng, "seconds": secs, "as": "clip" if as_clip else None},
                  keep=as_clip)
    if not j:
        return jsonify(error="Server is busy. Try again in a minute."), 429
    return jsonify(id=j["id"])



# ---------- AI Text to Voice (Sonex Labs) ----------
TTS_VOICES = {
    "itno7tbter": "Sonex Labs — Voice 1",
    "968giueiul": "Sonex Labs — Voice 2",
    "4w1m9lj090": "Sonex Labs — Voice 3",
}


@app.post("/api/tts")
def create_tts():
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    voice = body.get("voice") or ""
    if not text:
        return jsonify(error="Please enter some text first."), 400
    if len(text) > 5000:
        return jsonify(error="Text is too long. Maximum 5,000 characters per generation."), 400
    if voice not in TTS_VOICES:
        return jsonify(error="Please choose one of the three Sonex Labs voices."), 400

    api_key = os.environ.get("SONEX_API_KEY", "").strip()
    if not api_key:
        return jsonify(error="Sonex Labs is not connected yet. Add SONEX_API_KEY in Render Environment Variables."), 503

    try:
        speed = float(body.get("speed", 1.0))
    except (TypeError, ValueError):
        speed = 1.0
    speed = min(1.2, max(0.8, speed))

    try:
        result = requests.post(
            "https://api.sonexlabs.com/v1/speech",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"text": text, "voice_id": voice, "language": "auto",
                  "speed": speed, "output_format": "mp3", "sample_rate": 24000},
            timeout=(10, 120),
        )
        if result.status_code == 401:
            return jsonify(error="Sonex Labs API key is invalid. Check SONEX_API_KEY in Render."), 502
        if result.status_code == 402:
            return jsonify(error="Sonex Labs balance/credits are insufficient. Please check your Sonex account."), 402
        if result.status_code == 429:
            return jsonify(error="Sonex Labs is receiving too many requests. Please wait a moment and try again."), 429
        if result.status_code >= 400:
            app.logger.warning("Sonex Labs TTS returned HTTP %s: %s", result.status_code, result.text[:300])
            return jsonify(error="Sonex Labs could not generate this voice. Please try again."), 502
        if result.headers.get("X-Voice-Fallback", "").lower() == "true":
            app.logger.error("Sonex Labs did not recognize requested voice ID %s: %s",
                             voice, result.headers.get("X-Voice-Fallback-Reason", "unknown reason"))
            return jsonify(error="Sonex Labs did not recognize this Voice ID. Check the ID in your Sonex dashboard."), 502
        audio = result.content
        if not audio:
            return jsonify(error="Sonex Labs returned an empty audio file."), 502
        return Response(
            audio,
            mimetype="audio/mpeg",
            headers={"Content-Disposition": 'attachment; filename="clipcut-sonex-voice.mp3"',
                     "Cache-Control": "no-store"}
        )
    except requests.Timeout:
        app.logger.warning("Sonex Labs TTS request timed out")
        return jsonify(error="Sonex Labs took too long to respond. Please try again."), 504
    except requests.RequestException:
        app.logger.exception("Could not connect to Sonex Labs")
        return jsonify(error="Could not connect to Sonex Labs. Please try again."), 502



# ---------- AI Studio Image Generate (Cloudflare Workers AI Free Tier) ----------
CF_IMAGE_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
CF_IMAGE_RATIOS = {
    "1:1": (1024, 1024),
    "16:9": (1344, 768),
    "9:16": (768, 1344),
    "4:5": (896, 1120),
}


def cloudflare_image_error(response):
    try:
        payload = response.json()
        errors = payload.get("errors") or []
        if errors:
            first = errors[0]
            if isinstance(first, dict):
                return str(first.get("message") or first.get("code") or "Cloudflare AI request failed.")[:220]
        return str(payload.get("message") or "Cloudflare AI could not generate this image.")[:220]
    except (ValueError, AttributeError):
        return "Cloudflare AI could not generate this image."


def cloudflare_generate_one(account_id, token, prompt, dimensions, image_data):
    width, height = dimensions
    parts = {
        "prompt": (None, prompt),
        "width": (None, str(width)),
        "height": (None, str(height)),
    }
    if image_data:
        parts["input_image_0"] = ("clipcut-reference.png", image_data, "image/png")
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{CF_IMAGE_MODEL}"
    response = requests.post(
        url, headers={"Authorization": f"Bearer {token}"},
        files=parts, timeout=(20, 180)
    )
    if response.status_code >= 400:
        message = cloudflare_image_error(response)
        if response.status_code in (401, 403):
            raise ValueError("Cloudflare API token ঠিক নেই অথবা Workers AI permission নেই।")
        if response.status_code == 429:
            raise ValueError("Cloudflare-এর Free daily quota বা rate limit শেষ হয়েছে। পরে আবার চেষ্টা করো।")
        raise ValueError(message)
    try:
        payload = response.json()
        encoded = (payload.get("result") or {}).get("image")
    except (ValueError, AttributeError):
        encoded = None
    if not encoded or not isinstance(encoded, str):
        raise ValueError("Cloudflare AI কোনো image result ফেরত দেয়নি।")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Cloudflare AI-এর image result সঠিক নয়।")
    if not raw or len(raw) > 15 * 1024 * 1024:
        raise ValueError("Generated image size is invalid.")
    return base64.b64encode(raw).decode("ascii")


@app.post("/api/image/generate")
def ai_image_generate():
    account_id = os.environ.get("CF_ACCOUNT_ID", "").strip()
    token = os.environ.get("CF_API_TOKEN", "").strip()
    if not account_id or not token:
        return jsonify(error="Image Generate চালু করতে Render Environment Variables-এ CF_ACCOUNT_ID এবং CF_API_TOKEN যোগ করতে হবে।"), 503

    prompt = (request.form.get("prompt") or "").strip()
    if not prompt:
        return jsonify(error="বাংলা বা English-এ একটি prompt লিখো।"), 400
    if len(prompt) > 1500:
        return jsonify(error="Prompt সর্বোচ্চ 1500 characters হতে পারবে।"), 400

    ratio = (request.form.get("ratio") or "1:1").strip()
    dimensions = CF_IMAGE_RATIOS.get(ratio)
    if not dimensions:
        return jsonify(error="Choose a supported image ratio."), 400

    upload = request.files.get("image")
    image_data = None
    if upload and upload.filename:
        name = os.path.basename(upload.filename)
        if os.path.splitext(name)[1].lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            return jsonify(error="শুধু JPG, PNG অথবা WEBP ছবি আপলোড করো।"), 400
        raw = upload.stream.read(10 * 1024 * 1024 + 1)
        if len(raw) > 10 * 1024 * 1024:
            return jsonify(error="ছবির সাইজ ১০ MB-এর কম হতে হবে।"), 413
        if not raw:
            return jsonify(error="Uploaded image is empty."), 400
        try:
            with Image.open(BytesIO(raw)) as source:
                source.verify()
            with Image.open(BytesIO(raw)) as source:
                source.thumbnail((512, 512))
                if source.mode in ("RGBA", "LA") or "transparency" in source.info:
                    rgba = source.convert("RGBA")
                    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    background.alpha_composite(rgba)
                    prepared = background.convert("RGB")
                else:
                    prepared = source.convert("RGB")
                output = BytesIO()
                prepared.save(output, format="PNG", optimize=True)
                image_data = output.getvalue()
        except (UnidentifiedImageError, OSError, ValueError):
            return jsonify(error="এই ফাইলটি পড়া যাচ্ছে না। অন্য একটি JPG, PNG বা WEBP ছবি দাও।"), 400

    # When a reference photo is uploaded, default to strict product/outfit preservation.
    # This steers the model to change only the requested scene/person while retaining the
    # exact garment silhouette, neckline, placket/buttons, sleeves, fabric, colour and details.
    generation_prompt = prompt
    preserve_reference = request.form.get("preserve_reference", "true").strip().lower() not in ("0", "false", "off", "no")
    if image_data and preserve_reference:
        generation_prompt = (
            "STRICT IMAGE-TO-IMAGE PRODUCT AND OUTFIT PRESERVATION. "
            "The uploaded image is the single source of truth and must be faithfully preserved. "
            "If it contains clothing, reproduce that exact garment without redesigning or replacing it: "
            "keep the same garment type (a Panjabi/kurta must remain a Panjabi/kurta, never a shirt), "
            "same overall silhouette, length, collar/neckline, front placket, buttons, sleeves, cuffs, "
            "fabric texture, colour, patterns, embroidery, stitching and every visible design detail. "
            "Do not simplify, invent, remove, recolour or reinterpret any garment feature. "
            "If the request asks to put the garment on a male model, dress the model in this exact garment; "
            "change only the model, pose and/or background requested. Keep the garment visually dominant "
            "and faithful to the reference. Do not add another outfit over it. "
            "If any instruction conflicts with preserving the uploaded garment, preservation wins. "
            "Photorealistic professional fashion photography. "
            f"USER'S REQUEST: {prompt}"
        )

    try:
        # Two independent generations are required for every user request.
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(cloudflare_generate_one, account_id, token, generation_prompt, dimensions, image_data)
                for _ in range(2)
            ]
            images = [future.result() for future in futures]
        return jsonify(images=["data:image/png;base64," + item for item in images],
                       model=CF_IMAGE_MODEL, count=2)
    except ValueError as e:
        return jsonify(error=str(e)), 429 if "quota" in str(e).lower() or "rate limit" in str(e).lower() else 502
    except requests.Timeout:
        return jsonify(error="Image generation took too long. Please try again."), 504
    except requests.RequestException:
        app.logger.exception("Cloudflare Workers AI image generation request failed")
        return jsonify(error="Cloudflare AI service could not be reached. Please try again."), 502




# ---------- AI Video Studio (Agnes AI) ----------
import json

AGNES_VIDEO_MODEL = "agnes-video-2.5-flash"
AGNES_CHAT_MODEL = "agnes-2.5-flash"
VIDEO_JOBS = {}
VIDEO_JOBS_LOCK = threading.Lock()
VIDEO_MAX_UPLOAD = 10 * 1024 * 1024
VIDEO_MAX_OUTPUT = 300 * 1024 * 1024
SCRIPT_VOICES = {"itno7tbter": "Voice 1", "968giueiul": "Voice 2", "4w1m9lj090": "Voice 3"}


def agnes_api_key():
    return os.environ.get("AGNES_API_KEY", "").strip()


def agnes_base():
    return os.environ.get("AGNES_BASE_URL", "https://apihub.agnes-ai.com/v1").strip().rstrip("/")


def agnes_headers():
    key = agnes_api_key()
    if not key:
        raise ValueError("AI Video চালু করতে Render Environment Variables-এ AGNES_API_KEY যোগ করতে হবে।")
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def agnes_error(response):
    try:
        payload = response.json()
        err = payload.get("error") or payload.get("message") or payload.get("detail")
        if isinstance(err, dict):
            err = err.get("message") or err.get("code")
        return str(err or "Agnes AI request failed.")[:220]
    except (ValueError, AttributeError):
        return "Agnes AI request failed."


def fal_api_key():
    return os.environ.get("FAL_KEY", "").strip()


def submit_fal_video(prompt, ratio, seconds, first_frame=None):
    key = fal_api_key()
    if not key:
        raise ValueError("Alternative video provider is not configured. Add FAL_KEY in Render Environment Variables.")
    model = "alibaba/wan-3.0/image-to-video" if first_frame else "alibaba/wan-3.0/text-to-video"
    payload = {
        "prompt": prompt,
        "resolution": "720p",
        "duration": max(5, min(15, int(seconds))),
        "enable_safety_checker": True,
    }
    if first_frame:
        payload["start_image_url"] = first_frame
    else:
        payload["aspect_ratio"] = ratio if ratio in ("16:9", "9:16", "1:1", "4:3") else "16:9"
        payload["audio"] = False
        payload["enable_prompt_expansion"] = False
    response = requests.post(
        f"https://queue.fal.run/{model}",
        headers={"Authorization": f"Key {key}", "Content-Type": "application/json"},
        json=payload, timeout=(20, 90),
    )
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail") or response.json().get("error") or response.text
        except ValueError:
            detail = response.text
        raise ValueError("Alternative video provider: " + str(detail)[:180])
    data = response.json()
    status_url, response_url = data.get("status_url"), data.get("response_url")
    if not data.get("request_id") or not status_url or not response_url:
        raise ValueError("Alternative video provider returned an invalid queue response.")
    if not status_url.startswith("https://queue.fal.run/") or not response_url.startswith("https://queue.fal.run/"):
        raise ValueError("Alternative video provider returned an unsafe queue URL.")
    app.logger.info("Submitted video to fal fallback model %s (request %s)", model, data["request_id"])
    return {"provider": "fal", "model": model, "status_url": status_url, "response_url": response_url}


def create_agnes_video(prompt, ratio, seconds, first_frame=None, job=None):
    if not agnes_api_key():
        if fal_api_key():
            return submit_fal_video(prompt, ratio, seconds, first_frame)
        raise ValueError("AI Video চালু করতে Render-এ AGNES_API_KEY অথবা FAL_KEY সেট করতে হবে।")
    payload = {
        "model": AGNES_VIDEO_MODEL, "prompt": prompt,
        "mode": "keyframe" if first_frame else "text",
        "seconds": str(seconds), "size": "720P", "n": 1,
    }
    if not first_frame:
        payload["aspect_ratio"] = ratio
    if first_frame:
        payload["first_frame"] = first_frame

    delays = (20, 40, 60, 90, 120)
    for attempt in range(len(delays) + 1):
        if job and job["cancel"].is_set():
            raise Cancelled
        response = requests.post(f"{agnes_base()}/videos", headers=agnes_headers(),
                                 json=payload, timeout=(20, 120))
        if response.status_code < 400:
            break
        msg = agnes_error(response)
        lower = msg.lower()
        queue_full = "queue" in lower and any(word in lower for word in ("full", "busy", "capacity", "limit"))
        if queue_full and fal_api_key():
            app.logger.warning("Agnes queue full; immediately switching this job to fal video provider.")
            return submit_fal_video(prompt, ratio, seconds, first_frame)
        if queue_full and attempt < len(delays):
            delay = delays[attempt]
            app.logger.warning("Agnes video queue full; retrying in %s seconds (attempt %s/%s)",
                               delay, attempt + 1, len(delays))
            remaining = delay
            while remaining > 0:
                if job and job["cancel"].is_set():
                    raise Cancelled
                step = min(2, remaining)
                time.sleep(step)
                remaining -= step
            continue
        if queue_full:
            raise ValueError("Agnes AI-এর video queue এখনো পূর্ণ। FAL_KEY যোগ করলে Clipcut বিকল্প Provider-এ সঙ্গে সঙ্গে চেষ্টা করবে।")
        if response.status_code in (401, 403):
            raise ValueError("Agnes AI API key সঠিক নয় অথবা API access চালু নেই।")
        if response.status_code == 429:
            raise ValueError("Agnes AI rate limit/quota শেষ হয়েছে। কিছুক্ষণ পরে আবার চেষ্টা করো।")
        raise ValueError(msg)
    else:
        raise ValueError("Agnes AI video submission could not be completed.")

    try:
        data = response.json()
    except ValueError:
        raise ValueError("Agnes AI একটি সঠিক video job response দেয়নি।")
    video_id = data.get("video_id") or data.get("id")
    if not video_id:
        raise ValueError(str(data.get("error") or data.get("message") or "Agnes AI video ID দেয়নি.")[:220])
    return {"provider": "agnes", "video_id": str(video_id)}

def wait_agnes_video(video_ref, job, start_pct, end_pct, timeout_seconds=1800):
    if isinstance(video_ref, dict) and video_ref.get("provider") == "fal":
        deadline = time.time() + timeout_seconds
        key = fal_api_key()
        while time.time() < deadline:
            if job["cancel"].is_set():
                raise Cancelled
            time.sleep(5)
            try:
                status_response = requests.get(video_ref["status_url"],
                    headers={"Authorization": f"Key {key}"}, timeout=(15, 45))
                if status_response.status_code >= 400:
                    raise ValueError("Alternative video provider status check failed.")
                status = status_response.json()
            except requests.RequestException:
                job["error"] = "Alternative provider status check failed; retrying…"
                continue
            state = str(status.get("status") or "").upper()
            if state == "IN_QUEUE":
                position = status.get("queue_position")
                job["error"] = f"Alternative provider queue position: {position}" if position is not None else "Alternative provider queue…"
                job["pct"] = max(job["pct"], start_pct)
                continue
            if state == "IN_PROGRESS":
                job["error"] = "Alternative provider is generating the video…"
                job["pct"] = min(end_pct - 2, max(job["pct"], start_pct + 2))
                continue
            if state == "COMPLETED":
                if status.get("error"):
                    raise ValueError("Alternative video provider: " + str(status["error"])[:180])
                result = requests.get(video_ref["response_url"],
                    headers={"Authorization": f"Key {key}"}, timeout=(15, 90))
                if result.status_code >= 400:
                    raise ValueError("Alternative video provider could not return the completed video.")
                data = result.json()
                url = (data.get("video") or {}).get("url") or data.get("video_url") or data.get("url")
                if not url:
                    raise ValueError("Alternative provider completed the job but returned no video URL.")
                job["pct"] = end_pct
                return url
        raise ValueError("Alternative video provider took too long. Please try again.")
    video_id = video_ref.get("video_id") if isinstance(video_ref, dict) else str(video_ref)
    root = agnes_base().removesuffix("/v1")
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if job["cancel"].is_set():
            raise Cancelled
        time.sleep(10)
        if job["cancel"].is_set():
            raise Cancelled
        try:
            response = requests.get(
                f"{root}/agnesapi",
                params={"video_id": video_id, "model_name": AGNES_VIDEO_MODEL},
                headers={"Authorization": f"Bearer {agnes_api_key()}"},
                timeout=(15, 45),
            )
        except requests.RequestException:
            job["error"] = "Video status check connection failed; retrying…"
            continue
        if response.status_code == 429:
            time.sleep(15)
            continue
        if response.status_code >= 400:
            raise ValueError("Agnes AI video status check failed: " + agnes_error(response))
        try:
            data = response.json()
        except ValueError:
            continue
        state = str(data.get("status") or data.get("state") or "").lower()
        try:
            progress = float(data.get("progress") or 0)
        except (TypeError, ValueError):
            progress = 0
        job["pct"] = round(start_pct + (end_pct - start_pct) * max(0, min(100, progress)) / 100, 1)
        if state in ("completed", "complete", "succeeded", "success"):
            url = data.get("url") or data.get("video_url")
            if not url:
                raise ValueError("Agnes AI video তৈরি করেছে, কিন্তু download URL দেয়নি।")
            return url
        if state in ("failed", "error", "cancelled", "canceled"):
            raise ValueError(str(data.get("error") or data.get("message") or "AI video generation failed.")[:240])
    raise ValueError("Video তৈরি হতে বেশি সময় লাগছে। আবার চেষ্টা করো।")

def download_generated_video(url, path):
    r, final = open_url(url)
    ct = (r.headers.get("Content-Type") or "").lower()
    total = int(r.headers.get("Content-Length") or 0)
    if total > VIDEO_MAX_OUTPUT or (ct and not (ct.startswith("video/") or "octet-stream" in ct)):
        r.close()
        raise ValueError("Generated video file type or size is not supported.")
    got = 0
    try:
        with open(path, "wb") as out:
            for chunk in r.iter_content(1 << 16):
                if not chunk:
                    continue
                got += len(chunk)
                if got > VIDEO_MAX_OUTPUT:
                    raise ValueError("Generated video is larger than the 300 MB limit.")
                out.write(chunk)
    finally:
        r.close()
    if not got:
        raise ValueError("Agnes AI returned an empty video file.")
    return path


def new_video_job(kind):
    with VIDEO_JOBS_LOCK:
        active = sum(x["status"] in ("queued", "processing") for x in VIDEO_JOBS.values())
        if active >= 1:
            return None
        folder = tempfile.mkdtemp(prefix="clipcut_ai_video_")
        job = {"id": uuid.uuid4().hex, "kind": kind, "status": "queued", "pct": 0,
               "error": None, "path": None, "dir": folder, "t": time.time(),
               "cancel": threading.Event(), "title": "Clipcut AI Video"}
        VIDEO_JOBS[job["id"]] = job
        return job


def video_job_worker(job, prompt, ratio, seconds, first_frame=None):
    try:
        job["status"], job["pct"] = "processing", 2
        video_id = create_agnes_video(prompt, ratio, seconds, first_frame, job)
        job["provider_id"], job["pct"] = video_id, 8
        url = wait_agnes_video(video_id, job, 8, 92)
        path = os.path.join(job["dir"], "clipcut-image-to-video.mp4")
        download_generated_video(url, path)
        job["path"], job["name"] = path, "clipcut-image-to-video.mp4"
        job["pct"], job["status"] = 100, "ready"
    except Exception as exc:
        job["status"] = "cancelled" if job["cancel"].is_set() else "error"
        job["error"] = "Generation cancelled." if job["cancel"].is_set() else str(exc)[:240]


@app.post("/api/video/image")
def ai_image_to_video():
    if not agnes_api_key():
        return jsonify(error="AI Video চালু করতে Render-এ AGNES_API_KEY সেট করতে হবে।"), 503
    upload = request.files.get("image")
    if not upload or not upload.filename:
        return jsonify(error="একটি JPG, PNG অথবা WEBP ছবি আপলোড করো।"), 400
    ext = os.path.splitext(os.path.basename(upload.filename))[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        return jsonify(error="শুধু JPG, PNG অথবা WEBP ছবি দেওয়া যাবে।"), 400
    raw = upload.stream.read(VIDEO_MAX_UPLOAD + 1)
    if not raw or len(raw) > VIDEO_MAX_UPLOAD:
        return jsonify(error="ছবির সাইজ ১০ MB-এর কম হতে হবে।"), 413
    try:
        with Image.open(BytesIO(raw)) as source:
            source.verify()
        with Image.open(BytesIO(raw)) as source:
            source.thumbnail((1536, 1536))
            prepared = source.convert("RGB")
            buf = BytesIO()
            prepared.save(buf, format="JPEG", quality=90, optimize=True)
            first_frame = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except (UnidentifiedImageError, OSError, ValueError):
        return jsonify(error="ছবিটি পড়া যাচ্ছে না। অন্য একটি ছবি দাও।"), 400
    prompt = (request.form.get("prompt") or "Animate the uploaded image naturally with subtle realistic motion. Preserve the subject, clothing, colours and composition.").strip()
    if len(prompt) > 1200:
        return jsonify(error="Motion prompt সর্বোচ্চ 1200 characters হতে পারবে।"), 400
    ratio = (request.form.get("ratio") or "16:9").strip()
    if ratio not in ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9"):
        return jsonify(error="একটি supported video ratio বেছে নাও।"), 400
    try:
        seconds = int(request.form.get("seconds") or 5)
    except (TypeError, ValueError):
        seconds = 5
    if seconds not in (5, 8, 10, 12):
        return jsonify(error="ভিডিওর সময় 5, 8, 10 অথবা 12 সেকেন্ড হতে হবে।"), 400
    job = new_video_job("image")
    if not job:
        return jsonify(error="একটি AI video এখন তৈরি হচ্ছে। সেটি শেষ হলে আবার চেষ্টা করো।"), 429
    job["title"] = "Image to Video"
    threading.Thread(target=video_job_worker, args=(job, prompt, ratio, seconds, first_frame), daemon=True).start()
    return jsonify(id=job["id"], status="queued")


def agnes_make_script(topic, facts, language, style):
    base_prompt = (
        "Create a concise production-ready plan for a short documentary video. "
        "Return exactly one valid JSON object and nothing else: no markdown, no code fences, no commentary. "
        'Required schema: {"title":"short title","narration":"voiceover text","scenes":["scene 1 prompt","scene 2 prompt","scene 3 prompt","scene 4 prompt"]}. '
        "The scenes array MUST contain exactly 4 non-empty strings. "
        "Narration must be 35-48 words, suitable for about 20 seconds of voiceover. "
        "Each scene must be a concise standalone cinematic video prompt (maximum about 35 words), including one clear action and camera movement. "
        "Keep the same subject and visual style across all four scenes. Do not add on-screen text, logos, or subtitles. "
        "Narration language: " + language + ". Style: " + style + ". "
        "FACTUAL ACCURACY: use only facts in the user-provided facts field. Do not invent scores, dates, players, statistics, quotes, events or claims. "
        "If facts are missing, keep narration general and avoid pretending to know current events. "
        "Topic: " + topic + ". User-provided facts: " + (facts or "None supplied") + "."
    )

    last_problem = "The model did not return valid JSON."
    for attempt in range(2):
        prompt = base_prompt
        if attempt:
            prompt += (
                "\n\nRETRY: Your previous response did not match the required schema. "
                "Return a very compact valid JSON object only. Keep each scene under 25 words, narration 35-48 words, and include exactly four scene strings."
            )
        response = requests.post(
            f"{agnes_base()}/chat/completions", headers=agnes_headers(),
            json={"model": AGNES_CHAT_MODEL,
                  "messages": [
                      {"role": "system", "content": "You are a reliable documentary writer. Output one valid JSON object only. Never use markdown fences."},
                      {"role": "user", "content": prompt}],
                  "temperature": 0.2, "max_tokens": 4000, "response_format": {"type": "json_object"}},
            timeout=(20, 120),
        )
        if response.status_code >= 400:
            msg = agnes_error(response)
            if response.status_code in (401, 403):
                raise ValueError("Agnes AI API key সঠিক নয় অথবা API access চালু নেই।")
            if response.status_code == 429:
                raise ValueError("Agnes AI text rate limit শেষ হয়েছে। একটু পরে চেষ্টা করো।")
            raise ValueError(msg)

        try:
            payload = response.json()
            choice = payload["choices"][0]
            finish_reason = choice.get("finish_reason")
            content = choice["message"].get("content")
            if finish_reason == "length":
                raise ValueError("Agnes output was truncated at the token limit.")
            if isinstance(content, list):
                content = "".join(
                    str(item.get("text") or item.get("content") or "")
                    for item in content if isinstance(item, dict)
                )
            content = str(content or "").strip()
            fence = chr(96) * 3
            if content.startswith(fence):
                content = re.sub("^" + fence + r"(?:json)?\s*|\s*" + fence + "$", "", content, flags=re.I).strip()

            # Extract the first balanced JSON object, ignoring braces inside quoted strings.
            first = content.find("{")
            if first < 0:
                raise ValueError("No JSON object was returned.")
            depth, quoted, escaped, last = 0, False, False, -1
            for pos in range(first, len(content)):
                char = content[pos]
                if quoted:
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        quoted = False
                else:
                    if char == '"':
                        quoted = True
                    elif char == "{":
                        depth += 1
                    elif char == "}":
                        depth -= 1
                        if depth == 0:
                            last = pos + 1
                            break
            if last < 0:
                raise ValueError("The JSON object was incomplete.")
            data = json.loads(content[first:last])
            if not isinstance(data, dict):
                raise ValueError("The JSON response was not an object.")

            title = str(data.get("title") or topic).strip()[:120]
            narration = re.sub(r"\s+", " ", str(data.get("narration") or "")).strip()
            scenes = data.get("scenes")
            if not narration or len(narration) > 1200:
                raise ValueError("Narration was missing or too long.")
            if not isinstance(scenes, list) or len(scenes) != 4:
                raise ValueError("The response did not contain exactly four scenes.")
            clean_scenes = [str(scene).strip()[:900] for scene in scenes]
            if any(not scene for scene in clean_scenes):
                raise ValueError("One or more scene prompts were empty.")
            return {"title": title or topic, "narration": narration, "scenes": clean_scenes}
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            last_problem = str(exc)[:180]
            app.logger.warning("Agnes script plan attempt %s failed validation: %s (finish_reason=%s)", attempt + 1, last_problem, locals().get("finish_reason", "unknown"))

    raise ValueError(
        "AI Script ঠিক ফরম্যাটে তৈরি করতে পারেনি। আবার চেষ্টা করো। "
        "সমস্যা: " + last_problem
    )


@app.post("/api/script-video/plan")
def ai_script_video_plan():
    if not agnes_api_key():
        return jsonify(error="Script to Video চালু করতে Render-এ AGNES_API_KEY সেট করতে হবে।"), 503
    body = request.get_json(silent=True) or {}
    topic = re.sub(r"\s+", " ", str(body.get("topic") or "")).strip()
    facts = re.sub(r"\s+", " ", str(body.get("facts") or "")).strip()[:3000]
    language = "Bangla" if body.get("language") == "bn" else "English"
    style = str(body.get("style") or "Cinematic documentary")[:80]
    if not topic:
        return jsonify(error="ভিডিওর বিষয় বা গল্প লিখো।"), 400
    if len(topic) > 400:
        return jsonify(error="বিষয় সর্বোচ্চ 400 characters হতে পারবে।"), 400
    try:
        return jsonify(agnes_make_script(topic, facts, language, style))
    except ValueError as exc:
        return jsonify(error=str(exc)), 502
    except requests.Timeout:
        return jsonify(error="AI Script তৈরি হতে বেশি সময় লাগছে। আবার চেষ্টা করো।"), 504
    except requests.RequestException:
        return jsonify(error="Agnes AI-এর সঙ্গে সংযোগ করা যাচ্ছে না।"), 502


def script_video_worker(job, title, narration, scenes, voice, ratio):
    try:
        job["status"], job["title"], job["pct"] = "processing", title, 2
        sonex_key = os.environ.get("SONEX_API_KEY", "").strip()
        if not sonex_key:
            raise ValueError("Voiceover-এর জন্য Render-এ SONEX_API_KEY সেট করা নেই।")
        speech = requests.post(
            "https://api.sonexlabs.com/v1/speech",
            headers={"Authorization": f"Bearer {sonex_key}", "Content-Type": "application/json"},
            json={"text": narration, "voice_id": voice, "language": "auto",
                  "speed": 1.0, "output_format": "mp3", "sample_rate": 24000},
            timeout=(15, 180),
        )
        if speech.status_code == 402:
            raise ValueError("Sonex Labs voice credits শেষ। Voiceover credits check করো।")
        if speech.status_code == 401:
            raise ValueError("Sonex Labs API key সঠিক নয়।")
        if speech.status_code >= 400 or not speech.content:
            raise ValueError("AI voiceover তৈরি করা যায়নি। Sonex Labs পরে আবার চেষ্টা করো।")
        audio_path = os.path.join(job["dir"], "narration.mp3")
        with open(audio_path, "wb") as audio_file:
            audio_file.write(speech.content)

        clips, last_submit = [], 0
        for index, scene_prompt in enumerate(scenes):
            if job["cancel"].is_set():
                raise Cancelled
            wait_for = 60 - (time.time() - last_submit) if last_submit else 0
            while wait_for > 0:
                if job["cancel"].is_set():
                    raise Cancelled
                time.sleep(min(2, wait_for))
                wait_for = 60 - (time.time() - last_submit)
            pct_start = 8 + index * 19
            job["error"] = f"Scene {index + 1}/4 তৈরি হচ্ছে…"
            video_id = create_agnes_video(scene_prompt, ratio, 5, None, job)
            last_submit = time.time()
            url = wait_agnes_video(video_id, job, pct_start, pct_start + 17, timeout_seconds=1800)
            clip_path = os.path.join(job["dir"], f"scene-{index + 1}.mp4")
            download_generated_video(url, clip_path)
            clips.append(clip_path)
            job["pct"] = min(88, pct_start + 18)

        if not FFMPEG:
            raise ValueError("Final video export-এর জন্য FFmpeg server-এ পাওয়া যাচ্ছে না।")
        width, height = (720, 1280) if ratio == "9:16" else ((1080, 1080) if ratio == "1:1" else (1280, 720))
        cmd = [FFMPEG, "-y"]
        for clip in clips:
            cmd += ["-i", clip]
        cmd += ["-i", audio_path]
        filters = []
        for idx in range(len(clips)):
            filters.append(
                f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v{idx}]"
            )
        filters.append("".join(f"[v{i}]" for i in range(len(clips))) +
                       f"concat=n={len(clips)}:v=1:a=0[vout]")
        output = os.path.join(job["dir"], "clipcut-script-to-video.mp4")
        cmd += ["-filter_complex", ";".join(filters), "-map", "[vout]", "-map", f"{len(clips)}:a:0",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
                "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", output]
        proc = subprocess.run(cmd, capture_output=True, timeout=300)
        if proc.returncode or not os.path.isfile(output) or os.path.getsize(output) == 0:
            app.logger.warning("Script video FFmpeg failed: %s", proc.stderr.decode("utf-8", "ignore")[-1200:])
            raise ValueError("Final video export করা যায়নি। আবার চেষ্টা করো।")
        job["path"], job["name"] = output, "clipcut-script-to-video.mp4"
        job["pct"], job["status"], job["error"] = 100, "ready", None
    except Exception as exc:
        job["status"] = "cancelled" if job["cancel"].is_set() else "error"
        job["error"] = "Generation cancelled." if job["cancel"].is_set() else str(exc)[:240]


@app.post("/api/script-video/start")
def ai_script_video_start():
    if not agnes_api_key():
        return jsonify(error="Script to Video চালু করতে Render-এ AGNES_API_KEY সেট করতে হবে।"), 503
    if not os.environ.get("SONEX_API_KEY", "").strip():
        return jsonify(error="Voiceover-এর জন্য Render-এ SONEX_API_KEY সেট করতে হবে।"), 503
    if not FFMPEG:
        return jsonify(error="Final video export-এর জন্য FFmpeg প্রয়োজন।"), 503
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "Clipcut AI Story")[:120]
    narration = re.sub(r"\s+", " ", str(body.get("narration") or "")).strip()
    scenes = body.get("scenes")
    voice = str(body.get("voice") or "")
    ratio = str(body.get("ratio") or "16:9")
    if not narration or len(narration) > 1200:
        return jsonify(error="Voiceover Script ঠিক করে দাও (সর্বোচ্চ 1200 characters)।"), 400
    if not isinstance(scenes, list) or len(scenes) != 4 or any(not str(x).strip() or len(str(x)) > 900 for x in scenes):
        return jsonify(error="চারটি Scene prompt পূরণ করতে হবে।"), 400
    if voice not in SCRIPT_VOICES:
        return jsonify(error="একটি Voice নির্বাচন করো।"), 400
    if ratio not in ("16:9", "9:16", "1:1"):
        return jsonify(error="একটি supported video ratio বেছে নাও।"), 400
    job = new_video_job("script")
    if not job:
        return jsonify(error="একটি AI video এখন তৈরি হচ্ছে। সেটি শেষ হলে আবার চেষ্টা করো।"), 429
    job["title"] = title
    threading.Thread(target=script_video_worker,
                     args=(job, title, narration, [str(x).strip() for x in scenes], voice, ratio),
                     daemon=True).start()
    return jsonify(id=job["id"], status="queued")


@app.get("/api/video/jobs/<jid>")
def ai_video_job_status(jid):
    job = VIDEO_JOBS.get(jid)
    if not job:
        return jsonify(error="Video job পাওয়া যায়নি। আবার তৈরি করো।"), 404
    return jsonify(status=job["status"], pct=round(job["pct"], 1), error=job.get("error"),
                   title=job.get("title"), download=f"/api/video/jobs/{jid}/file" if job["status"] == "ready" else None)


@app.delete("/api/video/jobs/<jid>")
def ai_video_job_cancel(jid):
    job = VIDEO_JOBS.get(jid)
    if job:
        job["cancel"].set()
    return jsonify(ok=True)


@app.get("/api/video/jobs/<jid>/file")
def ai_video_job_file(jid):
    job = VIDEO_JOBS.get(jid)
    if not job or job["status"] != "ready" or not job.get("path"):
        return jsonify(error="Video এখনো ready হয়নি।"), 404
    return send_file(job["path"], as_attachment=False,
                     download_name=job.get("name") or "clipcut-ai-video.mp4", mimetype="video/mp4")



# ---------- AI Background Remover (Poof) ----------
POOF_API = "https://api.poof.bg/v1"


def poof_error(response):
    try:
        payload = response.json()
        err = payload.get("error") or payload.get("message") or payload.get("detail")
        if isinstance(err, dict):
            err = err.get("message") or err.get("code")
        return str(err or "Background removal service could not process this file.")[:240]
    except (ValueError, AttributeError):
        return "Background removal service could not process this file."


def poof_key():
    return os.environ.get("POOF_API_KEY", "").strip()


@app.post("/api/background/image")
def background_remove_image():
    key = poof_key()
    if not key:
        return jsonify(error="Background Remover is not connected yet. Add POOF_API_KEY in Render Environment Variables."), 503
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return jsonify(error="Choose an image first."), 400
    name = os.path.basename(upload.filename)
    if os.path.splitext(name)[1].lower() not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return jsonify(error="Please upload a JPG, PNG, WEBP or GIF image."), 400
    data = upload.stream.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        return jsonify(error="Image must be 20 MB or smaller."), 413
    if not data:
        return jsonify(error="The selected image is empty."), 400
    bg = (request.form.get("bg_color") or "").strip()
    form = {"format": "png", "size": "full"}
    if bg and bg != "transparent":
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", bg):
            return jsonify(error="Choose a valid background colour."), 400
        form.update({"channels": "rgb", "bg_color": bg})
    try:
        result = requests.post(
            f"{POOF_API}/remove",
            headers={"x-api-key": key},
            files={"file": (name, data, upload.mimetype or "application/octet-stream")},
            data=form, timeout=(15, 120)
        )
        if result.status_code >= 400:
            return jsonify(error=poof_error(result)), result.status_code if result.status_code in (402, 429) else 502
        if not result.content or not result.headers.get("Content-Type", "").startswith("image/"):
            return jsonify(error="The background service returned an invalid image."), 502
        ext = "png"
        return Response(result.content, mimetype="image/png",
                        headers={"Content-Disposition": f'attachment; filename="clipcut-no-background.{ext}"',
                                 "Cache-Control": "no-store"})
    except requests.Timeout:
        return jsonify(error="Image processing took too long. Please try again."), 504
    except requests.RequestException:
        app.logger.exception("Poof image background removal request failed")
        return jsonify(error="Could not connect to the background removal service."), 502


@app.post("/api/background/video")
def background_remove_video():
    key = poof_key()
    if not key:
        return jsonify(error="Background Remover is not connected yet. Add POOF_API_KEY in Render Environment Variables."), 503
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return jsonify(error="Choose a video first."), 400
    name = os.path.basename(upload.filename)
    if os.path.splitext(name)[1].lower() not in (".mp4", ".mov", ".webm", ".m4v", ".mkv", ".gif"):
        return jsonify(error="Please upload an MP4, MOV, WEBM, M4V or MKV video."), 400
    data = upload.stream.read(100 * 1024 * 1024 + 1)
    if len(data) > 100 * 1024 * 1024:
        return jsonify(error="Video must be 100 MB or smaller."), 413
    if not data:
        return jsonify(error="The selected video is empty."), 400
    fmt = request.form.get("format", "webm")
    if fmt not in ("webm", "mov", "mp4", "gif"):
        return jsonify(error="Choose a supported video output format."), 400
    form = {"format": fmt, "size": request.form.get("size", "hd")}
    if form["size"] not in ("preview", "medium", "hd", "full"):
        form["size"] = "hd"
    bg = (request.form.get("bg_color") or "").strip()
    if fmt == "mp4":
        form["bg_color"] = bg if re.fullmatch(r"#[0-9a-fA-F]{6}", bg) else "#00ff00"
    try:
        result = requests.post(
            f"{POOF_API}/remove",
            headers={"x-api-key": key},
            files={"file": (name, data, upload.mimetype or "application/octet-stream")},
            data=form, timeout=(15, 180)
        )
        if result.status_code >= 400:
            return jsonify(error=poof_error(result)), result.status_code if result.status_code in (402, 429) else 502
        try:
            job = result.json()
        except ValueError:
            return jsonify(error="The video service returned an invalid job response."), 502
        jid = str(job.get("id") or "")
        if result.status_code != 202 or not re.fullmatch(r"job_[A-Za-z0-9_-]{6,100}", jid):
            return jsonify(error="The video service did not create a valid processing job."), 502
        return jsonify(id=jid, status=job.get("status", "queued"),
                       duration_seconds=job.get("duration_seconds"),
                       credits=job.get("credits"), format=job.get("format", fmt)), 202
    except requests.Timeout:
        return jsonify(error="Video upload took too long. Please try again."), 504
    except requests.RequestException:
        app.logger.exception("Poof video background removal request failed")
        return jsonify(error="Could not connect to the video background removal service."), 502


@app.get("/api/background/video/<jid>")
def background_video_status(jid):
    if not re.fullmatch(r"job_[A-Za-z0-9_-]{6,100}", jid):
        return jsonify(error="Invalid video job ID."), 400
    key = poof_key()
    if not key:
        return jsonify(error="POOF_API_KEY is not configured on the server."), 503
    try:
        result = requests.get(f"{POOF_API}/jobs/{jid}", headers={"x-api-key": key}, timeout=(10, 30))
        if result.status_code >= 400:
            return jsonify(error=poof_error(result)), 502
        job = result.json()
        err = job.get("error")
        if isinstance(err, dict):
            err = err.get("message") or err.get("code")
        return jsonify(id=jid, status=job.get("status"), progress=job.get("progress", 0),
                       result_ready=bool(job.get("result_url")), error=err,
                       format=job.get("format", "webm"))
    except (requests.RequestException, ValueError):
        return jsonify(error="Could not check video processing status. Please retry."), 502


@app.get("/api/background/video/<jid>/download")
def background_video_download(jid):
    if not re.fullmatch(r"job_[A-Za-z0-9_-]{6,100}", jid):
        return jsonify(error="Invalid video job ID."), 400
    key = poof_key()
    if not key:
        return jsonify(error="POOF_API_KEY is not configured on the server."), 503
    try:
        status = requests.get(f"{POOF_API}/jobs/{jid}", headers={"x-api-key": key}, timeout=(10, 30))
        if status.status_code >= 400:
            return jsonify(error=poof_error(status)), 502
        job = status.json()
        url = job.get("result_url") or ""
        if job.get("status") != "completed" or urlparse(url).hostname != "cdn.poof.bg" or urlparse(url).scheme != "https":
            return jsonify(error="The processed video is not ready to download."), 409
        media = requests.get(url, stream=True, timeout=(15, 120))
        if media.status_code >= 400:
            media.close()
            return jsonify(error="Could not download the processed video."), 502
        content_type = media.headers.get("Content-Type", "video/webm")
        def chunks():
            try:
                for chunk in media.iter_content(1024 * 1024):
                    if chunk:
                        yield chunk
            finally:
                media.close()
        ext = {"video/quicktime": "mov", "video/mp4": "mp4", "image/gif": "gif"}.get(content_type.split(";")[0], "webm")
        return Response(stream_with_context(chunks()), mimetype=content_type,
                        headers={"Content-Disposition": f'attachment; filename="clipcut-no-background.{ext}"',
                                 "Cache-Control": "no-store"})
    except (requests.RequestException, ValueError):
        return jsonify(error="Could not download the processed video."), 502


def janitor():
    while True:
        time.sleep(300)
        for k, j in list(JOBS.items()):
            if time.time() - j["t"] > 1800:
                if not j.get("keep"):
                    shutil.rmtree(j["dir"], ignore_errors=True)
                JOBS.pop(k, None)
        for k, s in list(SOURCES.items()):
            if time.time() - s["t"] > 7200:
                drop_source(k)


threading.Thread(target=janitor, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
