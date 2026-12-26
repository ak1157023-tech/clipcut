"""Motion Graphics Video (AI Talking Head) builder for ClipCut — v3.

Flow: upload video -> subtitles (ElevenLabs / your own .srt) -> AI scene plan
(Gemini, Claude or the built-in planner) -> edit + exact preview -> FFmpeg render.
Everything works with zero API keys if you provide an SRT (built-in planner).
"""
import io, json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path

import requests
from flask import Blueprint, current_app, jsonify, request, send_file, send_from_directory

import th_render as R

talking_head_bp = Blueprint("talking_head", __name__)
HERE = os.path.dirname(os.path.abspath(__file__))
_FILES, _JOBS, _LOCK = {}, {}, threading.Lock()
_ALLOWED = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
_BUILD_SLOTS = threading.Semaphore(int(os.environ.get("TH_MAX_BUILDS", "1")))
FPS = 30
_HEX = re.compile(r"#[0-9a-fA-F]{6}$")


def mem_limit_mb():
    """Container memory limit in MB (Render: 512 on the small plan). TH_MEM_MB overrides; None if unknown."""
    v = os.environ.get("TH_MEM_MB", "").strip()
    if v.isdigit(): return int(v)
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = open(path).read().strip()
            if raw.isdigit() and int(raw) < 1 << 50: return int(raw) // (1024 * 1024)
        except OSError: pass
    return None


def low_memory():
    m = mem_limit_mb(); return bool(m and m < 1024)


def max_res(): return 720 if (low_memory() and os.environ.get("TH_FORCE_1080") != "1") else 1080


_HEAVY = threading.Lock()  # on small servers only ONE heavy ffmpeg job (preview / audio / render) runs at a time


class PlanError(Exception):
    def __init__(self, message, status=502): super().__init__(message); self.status = status


# ------------------------------------------------------------------ housekeeping
def _purge():
    now = time.time()
    with _LOCK:
        for k, v in list(_FILES.items()):
            if now - v["t"] > 4 * 3600: shutil.rmtree(v["folder"], ignore_errors=True); _FILES.pop(k, None)
        for k, v in list(_JOBS.items()):
            if now - v["t"] > 2 * 3600 and v["status"] in ("done", "error", "cancelled"):
                shutil.rmtree(v["folder"], ignore_errors=True); _JOBS.pop(k, None)


def _item(vid):
    with _LOCK: it = _FILES.get(str(vid or ""))
    return it if it and os.path.isfile(it["path"]) else None


def _txt(v, limit=180): return re.sub(r"\s+", " ", str(v or "").replace("\x00", "")).strip()[:limit]


# ------------------------------------------------------------------ SRT helpers
def _stamp(value):
    ms = max(0, int(float(value or 0) * 1000)); h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _srt(data):
    words = data.get("words") or []; segments = data.get("segments") or []; chunks = []
    if words:
        group = []; start = end = None
        for w in words:
            token = str(w.get("text") or "")
            if not token.strip(): continue
            if start is None: start = float(w.get("start") or 0)
            end = float(w.get("end") or start + 0.3); group.append(token)
            line = "".join(group).strip()
            if len(group) >= 8 or re.search(r"[.!?।]$", line) or end - start >= 4.5:
                chunks.append((start, max(end, start + .2), line)); group = []; start = end = None
        if group: chunks.append((start or 0, max(end or 0, (start or 0) + .2), "".join(group).strip()))
    else:
        for seg in segments:
            line = str(seg.get("text") or "").strip()
            if line:
                a = float(seg.get("start") or 0); chunks.append((a, max(float(seg.get("end") or a + 1), a + .2), line))
    return "\n\n".join(f"{i}\n{_stamp(a)} --> {_stamp(b)}\n{t}" for i, (a, b, t) in enumerate(chunks, 1))


_TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")


def parse_srt(text):
    cues = []
    for block in re.split(r"\n\s*\n", str(text or "").replace("\r", "").strip()):
        lines = [l for l in block.split("\n") if l.strip()]
        for i, l in enumerate(lines):
            m = _TIME.search(l)
            if m:
                g = [int(x) for x in m.groups()]
                a = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / (10 ** len(m.group(4)))
                b = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / (10 ** len(m.group(8)))
                body = " ".join(lines[i + 1:]).strip()
                if body and b > a: cues.append((a, b, body))
                break
    return cues


# ------------------------------------------------------------------ scene normalisation (new + legacy schema)
def _num_list(v, n=4):
    out = []
    for x in (v if isinstance(v, list) else [])[:n]:
        try: out.append(max(1.0, min(100.0, float(x))))
        except (TypeError, ValueError): pass
    return out


def normalize(scenes, duration):
    if not isinstance(scenes, list) or not scenes: raise ValueError("Scenes must be a non-empty JSON array.")
    if len(scenes) > 200: raise ValueError("Too many scenes (max 200).")
    out = []
    for i, sc in enumerate(scenes):
        if not isinstance(sc, dict): raise ValueError(f"Scene {i + 1} must be a JSON object.")
        try:
            s = float(sc.get("s", sc.get("start", sc.get("start_time", 0)))); e = float(sc.get("e", sc.get("end", sc.get("end_time", 0))))
        except (TypeError, ValueError): raise ValueError(f"Scene {i + 1} has invalid timestamps.")
        typ = str(sc.get("type") or "").lower(); raw = str(sc.get("layout") or "").strip().lower()
        if raw in R.LAYOUTS: layout = raw
        elif typ == "lower": layout = "lower"
        elif typ in ("title", "chapter") or raw == "full": layout = "full"
        else: layout = "split"
        title = _txt(sc.get("title") or sc.get("text"), 110); sub = _txt(sc.get("subtitle"), 120); label = _txt(sc.get("label") or sc.get("eyebrow"), 28)
        bullets = [_txt(x, 60) for x in (sc.get("bullets") if isinstance(sc.get("bullets"), list) else [])[:5] if _txt(x, 60)]
        vt = str(sc.get("visual_type") or "").strip().lower()
        if vt not in ("bars", "stat", "steps", "timeline", "quote", "none"): vt = "stat" if typ == "stat" else "none"
        items = [_txt(x, 48) for x in (sc.get("visual_items") if isinstance(sc.get("visual_items"), list) else [])[:4] if _txt(x, 48)]
        values = _num_list(sc.get("visual_values")); stat = _txt(sc.get("stat_value"), 16)
        if vt == "stat" and not stat:
            m = re.search(r"[০-৯0-9][০-৯0-9,\.]*\+?%?", title + " " + (items[0] if items else ""))
            stat = m.group(0) if m else ""
            if not stat: vt = "none"
        if vt in ("bars", "steps", "timeline") and not (items or bullets): vt = "none"
        if not title and not sub and not stat: continue
        if not title: title, sub = (sub or stat), ""
        if typ == "quote" and title[:1] not in "“\"‘'": title = "“" + title + "”"
        icon = str(sc.get("icon") or "").strip().lower()
        if icon not in R.ICONS: icon = "quote" if typ == "quote" else guess_icon(title + " " + sub)
        hl = _txt(sc.get("highlight"), 60)
        if hl == "-": hl = ""
        elif not hl and len(title.split()) >= 2 and vt != "stat": hl = title.split()[-1]
        if layout == "lower" and (vt in ("bars", "steps", "timeline", "stat") or len(bullets) > 0): layout = "split"
        color = str(sc.get("color") or ""); color = color if _HEX.match(color) else ""
        s = max(0.0, s); e = min(float(duration), e)
        s, e = round(round(s * FPS) / FPS, 3), round(round(e * FPS) / FPS, 3)
        out.append(dict(s=s, e=e, layout=layout, title=title, subtitle=sub, label=label, icon=icon, highlight=hl, color=color,
                        bullets=bullets, visual_type=vt if vt != "quote" else "none", visual_items=items, visual_values=values, stat_value=stat))
    out.sort(key=lambda x: x["s"]); res = []
    for sc in out:
        if res and sc["s"] < res[-1]["e"]: sc["s"] = res[-1]["e"]
        if sc["e"] - sc["s"] >= 0.8 and sc["s"] < duration: res.append(sc)
    if not res: raise ValueError("No usable scenes: check titles and timestamps (they must be inside the video).")
    return res


_PUNCT = re.compile(r"[\s\.,;:!?।\"'“”‘’()\[\]\-–—…]+")


def _toks(t): return [w for w in _PUNCT.split(str(t or "").lower()) if w]


def _same(a, b): return a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)))


def words_from_result(data):
    """ElevenLabs word timestamps -> [(token, start, end)]."""
    out = []
    for w in data.get("words") or []:
        if w.get("type") not in (None, "word"): continue
        for tok in _toks(w.get("text")):
            try: out.append((tok, float(w.get("start") or 0), float(w.get("end") or 0)))
            except (TypeError, ValueError): pass
    return out


def words_from_cues(cues):
    """No word timestamps (own SRT): spread each cue's words over its time by character length."""
    out = []
    for a, b, text in cues:
        toks = _toks(text)
        if not toks: continue
        weights = [len(t) + 1 for t in toks]; total = float(sum(weights)); acc = 0.0
        for t, wgt in zip(toks, weights):
            out.append((t, a + (b - a) * acc / total, a + (b - a) * (acc + wgt) / total)); acc += wgt
    return out


def _align_words(title_toks, words, near):
    """Find where the headline words are spoken. Returns (first_start, last_end) or None."""
    n = len(title_toks); best = None
    if not n: return None
    for i in range(len(words)):
        if abs(words[i][1] - near) > 10: continue
        span = words[i:i + n + 5]; hit = []
        for tt in title_toks:
            j = next((k for k, w in enumerate(span) if k not in [h[0] for h in hit] and _same(tt, w[0])), None)
            if j is not None: hit.append((j, span[j]))
        score = len(hit) / n
        if score >= 0.5 and hit and hit[0][0] == min(h[0] for h in hit):
            first = min(h[1][1] for h in hit); last = max(h[1][2] for h in hit)
            key = (round(score, 2), -abs(first - near))
            if best is None or key > best[0]: best = (key, first, last)
    return (best[1], best[2]) if best else None


def snap_to_speech(scenes, srt, duration, words=None, lead=0.25):
    """Lock every card to when its words are actually spoken (word-level if available, else cue-level)."""
    cues = parse_srt(srt)
    if not scenes or not (cues or words): return scenes, "none"
    wl = words if words else words_from_cues(cues); level = "word" if words else "cue"
    starts = [c[0] for c in cues]; ends = [c[1] for c in cues]; out = []; matched = 0
    for sc in scenes:
        d0 = max(2.4, min(5.5, sc["e"] - sc["s"])); hit = _align_words(_toks(sc["title"]), wl, sc["s"])
        if hit:
            matched += 1; st_ = hit[0]; en = max(st_ + d0, hit[1] + 0.9)
        else:  # headline is a summary: fall back to the nearest cue boundaries
            if starts:
                near = min(starts, key=lambda x: abs(x - sc["s"])); st_ = near if abs(near - sc["s"]) <= 1.5 else sc["s"]
            else: st_ = sc["s"]
            want = st_ + d0; cand = [x for x in ends if x >= st_ + 1.6]
            if cand:
                near = min(cand, key=lambda x: abs(x - want)); en = near if abs(near - want) <= 1.5 else want
            else: en = want
        out.append(dict(sc, s=round(max(0.0, st_ - lead), 2), e=round(min(float(duration), min(en, st_ + 6.0)), 2)))
    out.sort(key=lambda x: x["s"])
    for prev, cur in zip(out, out[1:]):
        if cur["s"] < prev["e"] + 0.2:
            prev["e"] = max(prev["s"] + 1.0, min(prev["e"], cur["s"] - 0.2))
            if cur["s"] < prev["e"]: cur["s"] = prev["e"]
    return [x for x in out if x["e"] - x["s"] >= 0.8], f"{level}-level ({matched}/{len(scenes)} matched to speech)"


def _vary(scenes):
    """AI plans often repeat 'split'; alternate left/right so the edit feels alive."""
    for a, b in zip(scenes, scenes[1:]):
        if a["layout"] == "split" and b["layout"] == "split": b["layout"] = "split_right"
    return scenes


# ------------------------------------------------------------------ built-in planner (no API key needed)
_MONTHS = ["জানুয়ারি", "ফেব্রুয়ারি", "মার্চ", "এপ্রিল", "মে", "জুন", "জুলাই", "আগস্ট", "সেপ্টেম্বর", "অক্টোবর", "নভেম্বর", "ডিসেম্বর",
           "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
_DATE = re.compile(r"([০-৯0-9]{1,2})\s*(" + "|".join(_MONTHS) + r")(?:\s*([০-৯0-9]{4}))?", re.I)
_RANGE = re.compile(r"([০-৯0-9]{1,2})\s*(?:[-–—]|থেকে|to)\s*([০-৯0-9]{1,2})\s*(" + "|".join(_MONTHS) + r")", re.I)
_NUM = re.compile(r"([০-৯0-9][০-৯0-9,\.]*)\s*(সাল|বছর|জন|হাজার|লক্ষ|লাখ|কোটি|শতাংশ|%|জেলা|দিন|ঘণ্টা|ঘন্টা|মিনিট|টাকা|years?|people|days?|percent|million|billion|hours?)", re.I)
_ICON_WORDS = [
    ("calendar", ["তারিখ", "ডিসেম্বর", "জানুয়ারি", "ফেব্রুয়ারি", "মার্চ", "এপ্রিল", "জুন", "জুলাই", "আগস্ট", "অক্টোবর", "নভেম্বর", "সেপ্টেম্বর", "সাল", "দিন", "date", "january", "december", "year"]),
    ("pin", ["স্থান", "ভেন্যু", "ঠিকানা", "ঢাকা", "মাঠ", "location", "venue", "address"]),
    ("tent", ["স্কাউট", "রোভার", "ক্যাম্প", "তাঁবু", "scout", "camp"]),
    ("people", ["সবাই", "মানুষ", "দল", "অংশ", "সদস্য", "জন", "team", "people", "everyone", "join"]),
    ("trophy", ["বিজয়", "পুরস্কার", "জয়", "সেরা", "win", "award", "best"]),
    ("flag", ["দেশ", "জাতীয়", "স্বাধীনতা", "পতাকা", "nation", "country"]),
    ("heart", ["ভালোবাসা", "ধন্যবাদ", "সেবা", "বন্ধু", "love", "thank"]),
    ("book", ["শিক্ষা", "বই", "শিখ", "জ্ঞান", "learn", "book", "education"]),
    ("bolt", ["শক্তি", "দ্রুত", "নতুন", "power", "fast", "new"]),
    ("mic", ["বার্তা", "ভাষণ", "বলব", "আলোচনা", "message", "speech", "talk"]),
    ("clock", ["সময়", "ঘণ্টা", "মিনিট", "time", "hour", "minute"]),
    ("check", ["সফল", "সম্পন্ন", "নিশ্চিত", "done", "success"]),
]
_FILL_START = {"আজ", "আমরা", "আমি", "এই", "এটি", "কথা", "বলব", "বলবো", "এখন", "তাহলে", "আর", "এবং", "তো", "so", "today", "we", "i", "this", "and", "now", "let's", "lets"}
_FILL_END = {"নিয়ে", "সম্পর্কে", "জন্য", "বিষয়ে", "হবে", "করব", "করবো", "about", "for", "is", "are", "will"}


def guess_icon(text):
    toks = [t.strip("।,.!?:;-–—\"'()") for t in str(text or "").lower().split()]
    for icon, words in _ICON_WORDS:
        if any(t.startswith(w) for t in toks for w in words): return icon
    return "star"


def _is_bn(text): return sum(1 for c in str(text) if "\u0980" <= c <= "\u09ff") > len(str(text)) * 0.25


def _trim_fillers(words):
    w = list(words)
    while len(w) > 2 and w[0].lower() in _FILL_START: w.pop(0)
    while len(w) > 2 and w[-1].lower() in _FILL_END: w.pop()
    return w


def _clause(text, max_words=6):
    parts = [p.strip(" ,;:–—।!?.\"'“”‘’") for p in re.split(r"[,;:–—।!?]|\s-\s", text) if p.strip(" ,;:–—।!?.\"'“”‘’")]
    parts = [" ".join(_trim_fillers(p.split())) for p in parts]
    best = next((p for p in parts if 2 <= len(p.split()) <= max_words), None)
    if best is None:
        first = parts[0].split() if parts else text.split(); best = " ".join(first[:max_words])
    return best, parts


def plan_builtin(srt_text, duration, density="normal"):
    cues = parse_srt(srt_text)
    if not cues: raise ValueError("Could not read this SRT. It needs timestamps like 00:00:01,000 --> 00:00:04,000.")
    mn, mx, cap = {"few": (5.0, 8.5, 4.2), "normal": (3.2, 6.5, 4.8), "many": (2.6, 5.0, 4.2)}.get(density, (3.2, 6.5, 4.8))
    groups, cur = [], []
    for c in cues:
        cur.append(c); a, b = cur[0][0], cur[-1][1]
        if b - a >= mx or (b - a >= mn and re.search(r"[।.!?]$", c[2].strip())): groups.append(cur); cur = []
    if cur: groups.append(cur)
    order = ["split", "full", "split_right", "lower"]; scenes = []; last = None; ci = 0
    for gi, g in enumerate(groups):
        a, b = g[0][0], g[-1][1]; text = " ".join(c[2] for c in g); bn = _is_bn(text)
        if b - a < 1.6: continue
        title = sub = label = stat = ""; layout = None; icon = None; hl = ""; vt = "none"
        rng = _RANGE.search(text); dates = _DATE.findall(text)
        if rng: title = f"{rng.group(1)} – {rng.group(2)} {rng.group(3)}"; hl = rng.group(3); label = "তারিখ" if bn else "Date"; icon = "calendar"
        elif len(dates) >= 2: title = f"{dates[0][0]} {dates[0][1]} – {dates[1][0]} {dates[1][1]}"; hl = dates[1][1]; label = "তারিখ" if bn else "Date"; icon = "calendar"
        elif len(dates) == 1: title = " ".join(x for x in dates[0] if x); hl = dates[0][1]; label = "তারিখ" if bn else "Date"; icon = "calendar"
        if title:
            rest = _DATE.sub(" ", _RANGE.sub(" ", text)); rest = " ".join(w for w in rest.split() if w.strip("।,.!?") not in ("থেকে", "পর্যন্ত", "to", "until", "from"))
            ctx, _ = _clause(re.sub(r"\s+", " ", rest).strip(), 5) if len(rest.split()) >= 2 else ("", [])
            sub = ctx if len(ctx.split()) >= 2 else ""; layout = "split" if last != "split" else "split_right"
        else:
            m = _NUM.search(text)
            if m and m.group(2) not in ("সাল", "year", "years"):
                stat = m.group(1); vt = "stat"; title, _ = _clause(text, 6); hl = ""; icon = guess_icon(text)
                layout = "split_right" if last != "split_right" else "split"
            else:
                title, parts = _clause(text, 6); hl = title.split()[-1] if len(title.split()) >= 2 else ""
                rest = [p for p in parts if p not in title and title not in p]
                sub = " ".join(rest[0].split()[:8]) if rest else ""; icon = guess_icon(text)
                if gi == 0: layout = "lower"
                else:
                    ci += 1; layout = order[ci % len(order)]
                    if layout == last: ci += 1; layout = order[ci % len(order)]
        dur = min(b - a, cap if layout != "lower" else cap + 0.6)
        s = round(max(0.0, a - 0.15), 2); e = round(min(b, s + dur), 2)
        scenes.append(dict(s=s, e=e, layout=layout, title=title, subtitle=sub, label=label, icon=icon, highlight=hl, visual_type=vt, stat_value=stat)); last = layout
    return normalize(scenes, duration)


# ------------------------------------------------------------------ AI planners (Gemini / Claude)
def _skill_text(): return Path(HERE, "talking_head_skill.md").read_text(encoding="utf-8")


def make_prompt(srt, style, duration, creative=""):
    return (f"Create a complete motion-graphics scene plan for a {style} style talking-head video. Video duration: {duration:.2f} seconds. "
            "Return ONLY a valid JSON array that follows the Skill schema. TIMING RULE: every scene must start at the exact start time of an SRT cue and end at the exact end time of an SRT cue (copy the numbers from the SRT; never round or invent times), and the card must appear when its words are spoken. Keep every timestamp inside the video duration. Keep the speaker visible and in focus."
            + (f" Creative direction: {creative}" if creative else "") + "\n\nSRT TRANSCRIPT:\n" + srt)


def extract_json(text):
    t = str(text or "").strip(); t = re.sub(r"^```(?:json)?|```$", "", t.strip(), flags=re.M).strip()
    try: v = json.loads(t)
    except ValueError:
        m = re.search(r"\[.*\]", t, re.S)
        if not m: raise ValueError("No JSON array found in the reply.")
        v = json.loads(m.group(0))
    return v.get("scenes") if isinstance(v, dict) and "scenes" in v else v


def plan_gemini(srt, style, duration, creative=""):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key: raise PlanError("Gemini is not configured. Add GEMINI_API_KEY in Render Environment Variables.", 503)
    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"systemInstruction": {"parts": [{"text": _skill_text()}]}, "contents": [{"parts": [{"text": make_prompt(srt, style, duration, creative)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.35, "maxOutputTokens": 8192}}
    resp = None
    try:
        for attempt in range(4):  # Gemini sometimes returns 503/429 under load: retry with backoff
            resp = requests.post(endpoint, params={"key": key}, json=body, timeout=(20, 180))
            if resp.status_code not in (429, 500, 502, 503, 504) or attempt == 3: break
            try: wait = min(20, max(2, float(resp.headers.get("Retry-After", ""))))
            except (TypeError, ValueError): wait = 2 ** (attempt + 1)
            time.sleep(wait)
    except requests.Timeout: raise PlanError("Gemini timed out.", 504)
    except requests.RequestException: raise PlanError("Could not reach Gemini.", 502)
    if resp.status_code >= 400:
        try: pm = resp.json().get("error", {}).get("message", "")
        except (ValueError, AttributeError): pm = ""
        if resp.status_code == 503: raise PlanError("Gemini is temporarily busy (503).", 503)
        if resp.status_code == 429: raise PlanError("Gemini quota or rate limit reached (429).", 429)
        raise PlanError(f"Gemini scene planning failed (HTTP {resp.status_code}). {pm[:200]}", 502)
    payload = resp.json()
    text = "".join(p.get("text", "") for c in payload.get("candidates", []) for p in c.get("content", {}).get("parts", []))
    try: return normalize(extract_json(text), duration)
    except (ValueError, TypeError): raise PlanError("Gemini returned an unreadable plan.", 502)


def plan_claude(srt, style, duration, creative=""):
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key: raise PlanError("Claude API is not configured. Add ANTHROPIC_API_KEY in Render Environment Variables.", 503)
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=(20, 180), headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                          json={"model": os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6"), "max_tokens": 8000, "system": _skill_text(),
                                "messages": [{"role": "user", "content": make_prompt(srt, style, duration, creative)}]})
    except requests.RequestException: raise PlanError("Could not reach the Claude API.", 502)
    if r.status_code >= 400: raise PlanError("Claude API request failed. Check ANTHROPIC_API_KEY, credits and CLAUDE_MODEL.", 502)
    text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    try: return normalize(extract_json(text), duration)
    except (ValueError, TypeError): raise PlanError("Claude returned an unreadable plan.", 502)


def providers():
    return dict(gemini=bool(os.environ.get("GEMINI_API_KEY", "").strip()), claude=bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()))


def make_plan(mode, srt, duration, style, density, creative, raw_json=None, words=None):
    """Returns (scenes, planner_name, notice, sync_info)."""
    creative = (creative + " " if creative else "") + f"Card density: {density}."
    def snap(sc):
        if not srt and not words: return sc, ""
        sn, info = snap_to_speech(sc, srt, duration, words)
        return normalize(sn, duration), info
    if mode == "json": sc, info = snap(normalize(extract_json(raw_json), duration)); return _vary(sc), "json", "", info
    if mode == "builtin": sc, info = snap(plan_builtin(srt, duration, density)); return sc, "built-in", "", info
    if mode == "gemini": sc, info = snap(plan_gemini(srt, style, duration, creative)); return _vary(sc), "gemini", "", info
    if mode == "claude": sc, info = snap(plan_claude(srt, style, duration, creative)); return _vary(sc), "claude", "", info
    pv = providers(); order = os.environ.get("PLAN_PROVIDER", "").strip().lower()
    chain = [p for p in ((order,) if order in ("gemini", "claude") else ("gemini", "claude")) if pv.get(p)]
    notice = ""
    for p in chain:
        try:
            sc, info = snap((plan_gemini if p == "gemini" else plan_claude)(srt, style, duration, creative)); return _vary(sc), p, "", info
        except PlanError as e: notice = f"{e} The built-in planner was used instead."
    sc, info = snap(plan_builtin(srt, duration, density)); return sc, "built-in", notice, info


# ------------------------------------------------------------------ routes
@talking_head_bp.get("/talking-head")
@talking_head_bp.get("/motion-graphics-video")
def page(): return send_from_directory(HERE, "talking_head.html")


@talking_head_bp.get("/api/talking-head/skill")
def skill():
    return send_file(os.path.join(HERE, "talking_head_skill.md"), as_attachment=True, download_name="ClipCut-Motion-Graphics-Video-Skill.md", mimetype="text/markdown")


@talking_head_bp.get("/api/talking-head/config")
def config():
    pv = providers()
    return jsonify(elevenlabs=bool(os.environ.get("ELEVENLABS_API_KEY", "").strip()), gemini=pv["gemini"], claude=pv["claude"],
                   styles=[{"id": k, "label": v["label"]} for k, v in R.STYLES.items()], layouts=list(R.LAYOUTS), icons=list(R.ICONS), max_res=max_res(), mem_mb=mem_limit_mb())


@talking_head_bp.post("/api/talking-head/upload")
def upload():
    _purge(); f = request.files.get("file")
    if not f or not f.filename: return jsonify(error="Choose a video file first."), 400
    ext = Path(f.filename).suffix.lower()
    if ext not in _ALLOWED: return jsonify(error="Supported formats: MP4, MOV, MKV, WEBM, M4V and AVI."), 400
    folder = tempfile.mkdtemp(prefix="clipcut_talking_head_"); path = os.path.join(folder, "source" + ext)
    try:
        f.save(path); size = os.path.getsize(path)
        if not size: raise ValueError("The uploaded video is empty.")
        if size > int(os.environ.get("MAX_MB", "2048")) * 1024 * 1024: raise ValueError("Video exceeds the server upload limit.")
        info = R.probe(path); duration = info["dur"]
        if duration <= 0: raise ValueError("Could not read video duration. Try an MP4 file.")
        if duration > 7200: raise ValueError("Motion Graphics Video supports videos up to 2 hours.")
        vid = uuid.uuid4().hex
        with _LOCK: _FILES[vid] = dict(path=path, folder=folder, name=os.path.basename(f.filename), duration=duration, info=info, t=time.time())
        return jsonify(video_id=vid, filename=os.path.basename(f.filename), duration=round(duration, 2), size=size, width=info["w"], height=info["h"], audio=info["audio"], portrait=R.is_portrait(info))
    except ValueError as e:
        shutil.rmtree(folder, ignore_errors=True); return jsonify(error=str(e)), 400
    except Exception:
        shutil.rmtree(folder, ignore_errors=True); current_app.logger.exception("Motion Graphics upload failed"); return jsonify(error="Video upload failed."), 500


@talking_head_bp.post("/api/talking-head/transcribe")
def transcribe():
    body = request.get_json(silent=True) or {}; item = _item(body.get("video_id"))
    if not item: return jsonify(error="Video expired. Please upload it again."), 404
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key: return jsonify(error="ElevenLabs is not configured. Add ELEVENLABS_API_KEY in Render Environment Variables, or paste/upload an SRT in 'Use my own SRT'."), 503
    language = str(body.get("language") or "auto").lower()
    if language not in ("auto", "ben", "eng"): language = "auto"
    data = {"model_id": "scribe_v2"}
    if language != "auto": data["language_code"] = language
    try:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg: return jsonify(error="FFmpeg is required to extract audio before transcription."), 503
        audio_path = os.path.join(item["folder"], "talking-head-audio.mp3")
        ex = subprocess.run([ffmpeg, "-y", "-threads", "1", "-i", item["path"], "-vn", "-ac", "1", "-ar", "16000", "-b:a", "96k", audio_path], capture_output=True, text=True, timeout=600)
        if ex.returncode or not os.path.isfile(audio_path) or not os.path.getsize(audio_path): return jsonify(error="Could not extract audio from this video."), 400
        with open(audio_path, "rb") as fh:
            resp = requests.post("https://api.elevenlabs.io/v1/speech-to-text", headers={"xi-api-key": key}, data=data, files={"file": ("talking-head-audio.mp3", fh, "audio/mpeg")}, timeout=(30, 600))
        if resp.status_code >= 400:
            current_app.logger.warning("ElevenLabs %s: %s", resp.status_code, (resp.text or "")[:1200]); return jsonify(error="ElevenLabs transcription failed. Check your API key, account credits and video audio."), 502
        result = resp.json(); srt = _srt(result)
        if not srt: return jsonify(error="No speech was detected in this video."), 422
        item["words"] = words_from_result(result); item["words_srt"] = srt
        return jsonify(srt=srt, language_code=result.get("language_code"), language_probability=result.get("language_probability"))
    except requests.Timeout: return jsonify(error="Transcription timed out. Try a shorter video."), 504
    except requests.RequestException:
        current_app.logger.exception("ElevenLabs request failed"); return jsonify(error="Could not connect to ElevenLabs. Please try again."), 502


@talking_head_bp.post("/api/talking-head/prompt")
def prompt():
    b = request.get_json(silent=True) or {}; item = _item(b.get("video_id")); dur = item["duration"] if item else float(b.get("duration") or 0)
    return jsonify(prompt="Use the attached ClipCut Motion Graphics Video Skill. " + make_prompt(str(b.get("srt") or ""), str(b.get("style") or "Modern"), dur, _txt(b.get("creative"), 300)))


def _plan_response(b, item):
    srt = str(b.get("srt") or "").strip(); mode = str(b.get("mode") or "auto")
    if mode != "json" and not srt: return jsonify(error="Add subtitles first (auto transcription, an .srt file, or paste)."), 400
    try:
        words = item.get("words") if item.get("words_srt", "").strip() == srt.strip() else None  # word timestamps only if the SRT is the untouched ElevenLabs one
        scenes, planner, notice, sync = make_plan(mode, srt, item["duration"], str(b.get("style") or "modern"), str(b.get("density") or "normal"), _txt(b.get("creative"), 300), b.get("json"), words)
        return jsonify(scenes=scenes, count=len(scenes), planner=planner, notice=notice, sync=sync)
    except PlanError as e: return jsonify(error=str(e)), e.status
    except (ValueError, TypeError, KeyError) as e: return jsonify(error=str(e)[:300] or "Could not build a plan."), 400


@talking_head_bp.post("/api/talking-head/plan")
def plan():
    b = request.get_json(silent=True) or {}; item = _item(b.get("video_id"))
    if not item: return jsonify(error="Video expired. Please upload it again."), 404
    return _plan_response(b, item)


@talking_head_bp.post("/api/talking-head/auto-plan")  # kept for compatibility with the previous version
def auto_plan():
    b = request.get_json(silent=True) or {}; item = _item(b.get("video_id"))
    if not item: return jsonify(error="Video expired. Please upload it again."), 404
    return _plan_response(dict(b, mode="auto"), item)


def _opts(b):
    f = lambda k, d, lo, hi: max(lo, min(hi, float(b.get(k, d) if b.get(k) not in (None, "") else d)))
    res = 720 if str(b.get("res") or "") == "720" else 1080
    if res > max_res(): res = max_res()
    threads = int(os.environ.get("TH_THREADS", "1" if low_memory() else "2"))
    return dict(style=str(b.get("style") or "modern"), res=res, quality=b.get("speed") if b.get("speed") in ("fast", "balanced", "quality") else "balanced",
                sfx=bool(b.get("sfx", True)), zoom=f("zoom", 1.25, 1.0, 2.2), fx=f("fx", 0.5, 0, 1), fy=f("fy", 0.4, 0, 1), threads=threads, lowmem=low_memory())


@talking_head_bp.post("/api/talking-head/preview")
def preview():
    b = request.get_json(silent=True) or {}; item = _item(b.get("video_id"))
    if not item: return jsonify(error="Video expired. Please upload it again."), 404
    locked = False
    if low_memory():
        if not _HEAVY.acquire(timeout=6):
            return jsonify(error="The server is busy (rendering). Previews are paused to save memory and come back when it finishes."), 409
        locked = True
    try:
        raw = dict(b.get("scene") or {}); raw.setdefault("s", 0)
        if not raw.get("e"): raw["e"] = float(raw.get("s") or 0) + 3
        sc = normalize([raw], item["duration"] + 5)[0]
        o = _opts(b); W, H = (720, 1280) if R.is_portrait(item["info"]) else (1280, 720); t = b.get("t"); t = float(t) if t not in (None, "") else sc["s"] + (sc["e"] - sc["s"]) * 0.6
        t = min(max(0, t), max(0, item["duration"] - 0.1)); out = os.path.join(item["folder"], f"pv_{uuid.uuid4().hex[:6]}.jpg")
        frame = R.frame_at(item["path"], t, W, H, out); layers = R.build_layers(sc, o["style"], W, H)
        img = R.compose_still(frame, layers, o, W, H); buf = io.BytesIO(); img.save(buf, "JPEG", quality=88); buf.seek(0)
        try: os.remove(out)
        except OSError: pass
        return send_file(buf, mimetype="image/jpeg")
    except (ValueError, TypeError) as e: return jsonify(error=str(e)[:240]), 400
    except Exception:
        current_app.logger.exception("Preview failed"); return jsonify(error="Preview failed."), 500
    finally:
        if locked: _HEAVY.release()


def _run_job(jid, item, scenes, opts):
    """Render in a separate process: if it ever runs out of memory only that process dies, never the website."""
    job = _JOBS[jid]
    try:
        job.update(status="queued", msg="Waiting for a free render slot…")
        with _BUILD_SLOTS:
            if job.get("cancel"): job.update(status="cancelled", msg="Cancelled"); return
            if low_memory(): _HEAVY.acquire()
            try: _launch(job, jid, item, scenes, opts)
            finally:
                if low_memory(): _HEAVY.release()
    except Exception as e:
        current_app.logger.error("Motion Graphics job crashed: %s", e)
        job.update(status="error", msg="Video rendering failed. Please try again with 720p / Fast.")


def _launch(job, jid, item, scenes, opts):
    job.update(status="running", msg="Starting…")
    out = os.path.join(job["folder"], "ClipCut-Motion-Graphics-Video.mp4"); spec = os.path.join(job["folder"], "job.json")
    json.dump(dict(src=item["path"], scenes=scenes, opts=opts, out=out, workdir=job["folder"]), open(spec, "w", encoding="utf-8"))
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "th_render.py"), spec], cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            start_new_session=True, env=dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1"))
    job["proc"] = proc; err = ""
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("P "):
            parts = line.split(" ", 2)
            try: job.update(progress=round(float(parts[1]), 3), msg=parts[2] if len(parts) > 2 else "")
            except (ValueError, IndexError): pass
        elif line.startswith("E "): err = line[2:]
    rc = proc.wait(); job.pop("proc", None)
    if job.get("cancel"): job.update(status="cancelled", msg="Cancelled")
    elif rc == 0 and os.path.isfile(out): job.update(status="done", progress=1.0, msg="Your motion graphics video is ready.", path=out)
    elif rc in (-9, 137) or "Out of memory" in err:
        job.update(status="error", msg="The server ran out of memory while rendering. Choose 720p + Fast, or upgrade your Render plan (1 GB+ RAM) for Full HD.")
    else:
        current_app.logger.error("Motion Graphics render error (rc=%s): %s", rc, err)
        job.update(status="error", msg="Video rendering failed. Check scene timing and try 720p / Fast.")


@talking_head_bp.post("/api/talking-head/build")
def build():
    _purge(); b = request.get_json(silent=True) or {}; item = _item(b.get("video_id"))
    if not item: return jsonify(error="Video expired. Please upload it again."), 404
    if not shutil.which("ffmpeg"): return jsonify(error="FFmpeg is not installed on this server."), 503
    try:
        off = max(-3.0, min(3.0, float(b.get("offset") or 0)))
        raw = [dict(x, s=float(x.get("s", 0)) + off, e=float(x.get("e", 0)) + off) if isinstance(x, dict) and off else x for x in (b.get("scenes") or [])]
        raw = [dict(x, s=max(0.0, x["s"])) if isinstance(x, dict) and off else x for x in raw]
        scenes = normalize(raw, item["duration"])
    except (ValueError, TypeError) as e: return jsonify(error=str(e)), 400
    jid = uuid.uuid4().hex; folder = tempfile.mkdtemp(prefix="clipcut_motion_")
    with _LOCK: _JOBS[jid] = dict(status="queued", progress=0.0, msg="Queued", folder=folder, t=time.time(), cancel=False)
    app = current_app._get_current_object()
    def target():
        with app.app_context(): _run_job(jid, item, scenes, _opts(b))
    threading.Thread(target=target, daemon=True).start()
    return jsonify(job_id=jid, scenes=len(scenes))


@talking_head_bp.get("/api/talking-head/jobs/<jid>")
def job_status(jid):
    j = _JOBS.get(jid)
    if not j: return jsonify(error="Job not found (it may have expired)."), 404
    return jsonify(status=j["status"], progress=j["progress"], message=j["msg"])


@talking_head_bp.post("/api/talking-head/jobs/<jid>/cancel")
def job_cancel(jid):
    j = _JOBS.get(jid)
    if j:
        j["cancel"] = True; proc = j.get("proc")
        if proc and proc.poll() is None:
            try: os.killpg(proc.pid, signal.SIGTERM)
            except (OSError, ProcessLookupError): pass
    return jsonify(ok=True)


@talking_head_bp.get("/api/talking-head/jobs/<jid>/file")
def job_file(jid):
    j = _JOBS.get(jid)
    if not j or j["status"] != "done" or not os.path.isfile(j.get("path", "")): return jsonify(error="The video is not ready or has expired."), 404
    inline = request.args.get("inline") == "1"
    return send_file(j["path"], mimetype="video/mp4", as_attachment=not inline, download_name="ClipCut-Motion-Graphics-Video.mp4", conditional=True)
