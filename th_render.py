"""Motion-card renderer for ClipCut AI Talking Head Builder.

Draws Bengali-ready motion cards with Pillow (RAQM shaping) and composes them over the
speaker video with FFmpeg: rounded speaker window, icon badges, highlighted headlines,
info cards, lower-thirds, fades/slides and synthesized whoosh sound effects.
"""
import json, math, os, re, shutil, subprocess, sys, wave
from functools import lru_cache

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"): os.environ.setdefault(_v, "1")

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIRS = [os.path.join(HERE, "fonts"), "/usr/share/fonts/truetype/noto", "/usr/share/fonts/truetype/dejavu"]
FONT_FILES = {
    "bold": ["HindSiliguri-Bold.ttf", "NotoSansBengali-Bold.ttf", "DejaVuSans-Bold.ttf"],
    "semi": ["HindSiliguri-SemiBold.ttf", "HindSiliguri-Bold.ttf", "DejaVuSans-Bold.ttf"],
    "medium": ["HindSiliguri-Medium.ttf", "HindSiliguri-Regular.ttf", "DejaVuSans.ttf"],
    "regular": ["HindSiliguri-Regular.ttf", "NotoSansBengali-Regular.ttf", "DejaVuSans.ttf"],
}

STYLES = {
    "modern": dict(label="Modern", bg=("#f7f3ff", "#ffeedd"), blobs=[(0.05, 0.05, 0.42, "#c4b5fd", 150), (0.98, 0.95, 0.46, "#fdba74", 140)],
                   ink="#1a2142", sub="#4b5575", a1="#f97316", a2="#3b82f6", chip_bg="#e8ecff", chip_ink="#3b3fc4",
                   card=(255, 255, 255, 235), card_ink="#1a2142", dark=False, badge_bg="#ffffff"),
    "clean": dict(label="Clean White", bg=("#ffffff", "#eef2f7"), blobs=[(0.95, 0.05, 0.3, "#bfdbfe", 120)],
                  ink="#0f172a", sub="#475569", a1="#2563eb", a2="#06b6d4", chip_bg="#e0ecff", chip_ink="#1d4ed8",
                  card=(255, 255, 255, 245), card_ink="#0f172a", dark=False, badge_bg="#ffffff"),
    "dark": dict(label="Dark Premium", bg=("#080c1f", "#1d1445"), blobs=[(0.1, 0.1, 0.4, "#5b3fd6", 120), (0.95, 0.95, 0.45, "#1d4ed8", 110)],
                 ink="#ffffff", sub="#b9c2de", a1="#f5c451", a2="#8b5cf6", chip_bg="#2a2358", chip_ink="#f5c451",
                 card=(255, 255, 255, 30), card_ink="#ffffff", dark=True, badge_bg="#141a3a"),
    "documentary": dict(label="Documentary", bg=("#f4ecda", "#e0d0b0"), blobs=[(0.5, 1.0, 0.6, "#c9a66b", 90)],
                        ink="#2a1d12", sub="#6b5640", a1="#b45309", a2="#7f1d1d", chip_bg="#ead9b8", chip_ink="#7f1d1d",
                        card=(255, 250, 238, 240), card_ink="#2a1d12", dark=False, badge_bg="#fffaf0"),
}
ALIASES = {"modern": "modern", "clean white": "clean", "clean": "clean", "dark premium": "dark", "dark": "dark", "documentary": "documentary"}
LAYOUTS = ("lower", "split", "split_right", "full")
ICONS = ("calendar", "pin", "people", "star", "check", "heart", "bolt", "book", "flag", "clock", "mic", "trophy", "quote", "tent")


def style_of(name):
    return STYLES[ALIASES.get(str(name or "modern").strip().lower(), "modern")]


def rgb(h, a=255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


@lru_cache(maxsize=96)
def get_font(weight, size):
    for fname in FONT_FILES[weight]:
        for d in FONT_DIRS:
            p = os.path.join(d, fname)
            if os.path.isfile(p):
                return ImageFont.truetype(p, int(size))
    return ImageFont.load_default()


# ----------------------------------------------------------------------------- geometry
def geometry(layout, W, H):
    if H > W:  # portrait 9:16: speaker window and text are stacked vertically
        k = W / 1080.0; sc = lambda *v: tuple(int(round(x * k)) for x in v)
        if layout == "split": win = sc(60, 100, 960, 860); vr = (1000, 1840)
        elif layout == "split_right": win = sc(60, 980, 960, 840); vr = (80, 960)
        elif layout == "full": win = sc(220, 1250, 640, 640); vr = (100, 1220)
        else: win = None; vr = (0, 1920)
        col = (int(70 * k), int(1010 * k)); vr = (int(vr[0] * k), int(vr[1] * k))
        if win: win = tuple(int(v) // 2 * 2 for v in win)
        return dict(win=win, col=col, vr=vr, radius=int(44 * k), border=max(3, int(7 * k)), k=k * 1.15, portrait=True)  # k scales text; windows already sized
    k = H / 1080.0
    s_ = lambda *v: tuple(int(round(x * k)) for x in v)
    kx = W / 1920.0
    if layout == "split":
        win = s_(110, 90, 640, 900); col = (int(840 * kx), int(1810 * kx))
    elif layout == "split_right":
        win = s_(1170, 90, 640, 900); col = (int(110 * kx), int(1100 * kx))
    elif layout == "full":
        win = s_(1400, 760, 440, 248); col = (int(160 * kx), int(1760 * kx))
    else:  # lower
        win = None; col = (int(110 * kx), int(1500 * kx))
    if win: win = tuple(int(v) // 2 * 2 for v in win)  # yuva420p needs even sizes
    return dict(win=win, col=col, vr=(0, H), radius=int(44 * k), border=max(3, int(7 * k)), k=k, portrait=False)


def is_portrait(info): return info["h"] > info["w"] * 1.05


# ----------------------------------------------------------------------------- backgrounds
def gradient(W, H, c1, c2):
    a, b = np.array(rgb(c1)[:3], np.float32), np.array(rgb(c2)[:3], np.float32)
    t = (np.arange(W, dtype=np.float32) / W * 0.45)[None, :] + (np.arange(H, dtype=np.float32) / H * 0.55)[:, None]
    np.clip(t, 0, 1, out=t); out = np.empty((H, W, 3), np.uint8)
    for c in range(3): out[..., c] = (a[c] * (1 - t) + b[c] * t).astype(np.uint8)
    return Image.fromarray(out, "RGB")


_BG_CACHE = {}


def background(st, W, H):
    key = (st["label"], W, H)
    if key in _BG_CACHE: return _BG_CACHE[key].copy()
    m = min(W, H); img = gradient(W, H, *st["bg"]).convert("RGBA")
    for fx, fy, fr, col, alpha in st["blobs"]:
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0)); r = int(fr * m)
        ImageDraw.Draw(layer).ellipse((fx * W - r, fy * H - r, fx * W + r, fy * H + r), fill=rgb(col, alpha))
        img = Image.alpha_composite(img, layer.filter(ImageFilter.GaussianBlur(r * 0.45))); del layer
    dots = Image.new("RGBA", (W, H), (0, 0, 0, 0)); dd = ImageDraw.Draw(dots)
    step = max(36, m // 18); ink = (255, 255, 255, 26) if st["dark"] else (20, 30, 70, 14)
    for y in range(step // 2, H, step):
        for x in range(step // 2, W, step):
            dd.ellipse((x - 2, y - 2, x + 2, y + 2), fill=ink)
    img = Image.alpha_composite(img, dots); del dots
    if len(_BG_CACHE) >= 2: _BG_CACHE.clear()
    _BG_CACHE[key] = img
    return img.copy()


def rounded_mask(w, h, r, scale=3):
    m = Image.new("L", (w * scale, h * scale), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), r * scale, fill=255)
    return m.resize((w, h), Image.LANCZOS)


def window_frame(win, geo, st):
    """RGBA frame (shadow + gradient border) for the speaker window, full canvas coords."""
    x, y, w, h = win; r, b = geo["radius"], geo["border"]
    pad = int(60 * geo["k"]); fw, fh = w + 2 * pad, h + 2 * pad
    sh = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((pad, pad + int(18 * geo["k"]), pad + w, pad + h + int(18 * geo["k"])), r, fill=(10, 15, 40, 120 if not st["dark"] else 190))
    sh = sh.filter(ImageFilter.GaussianBlur(int(26 * geo["k"])))
    grad = gradient(w + 2 * b, h + 2 * b, st["a1"], st["a2"]).convert("RGBA")
    grad.putalpha(rounded_mask(w + 2 * b, h + 2 * b, r + b))
    sh.alpha_composite(grad, (pad - b, pad - b))
    return sh, (x - pad, y - pad)


# ----------------------------------------------------------------------------- icons
def _glyph(name, S, col):
    """Icon glyph on a transparent S×S canvas (drawn at 1:1, caller supersamples)."""
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(im); c = col; u = S / 100.0
    P = lambda *pts: [(p * u) for p in pts]
    if name == "calendar":
        d.rounded_rectangle(P(14, 22, 86, 86), 9 * u, outline=c, width=int(7 * u))
        d.rounded_rectangle(P(14, 22, 86, 40), 9 * u, fill=c)
        for x in (32, 68): d.rounded_rectangle(P(x - 3.5, 10, x + 3.5, 30), 3 * u, fill=c)
        for i in range(3):
            for j in range(2): d.rounded_rectangle(P(26 + i * 20, 52 + j * 17, 38 + i * 20, 62 + j * 17), 2 * u, fill=c)
    elif name == "pin":
        d.ellipse(P(25, 10, 75, 60), fill=c); d.polygon(P(28, 50, 72, 50, 50, 92), fill=c)
        d.ellipse(P(39, 24, 61, 46), fill=(0, 0, 0, 0))
        im2 = Image.new("RGBA", (S, S), (0, 0, 0, 0)); ImageDraw.Draw(im2).ellipse(P(25, 10, 75, 60), fill=c)
        ImageDraw.Draw(im2).polygon(P(28, 50, 72, 50, 50, 92), fill=c)
        hole = Image.new("L", (S, S), 255); ImageDraw.Draw(hole).ellipse(P(39, 24, 61, 46), fill=0)
        a = Image.composite(im2.split()[3], Image.new("L", (S, S), 0), hole); im2.putalpha(a); return im2
    elif name == "people":
        d.ellipse(P(36, 12, 64, 40), fill=c); d.pieslice(P(22, 46, 78, 104), 180, 360, fill=c)
        d.ellipse(P(10, 26, 31, 47), fill=c); d.pieslice(P(0, 52, 38, 96), 180, 360, fill=c)
        d.ellipse(P(69, 26, 90, 47), fill=c); d.pieslice(P(62, 52, 100, 96), 180, 360, fill=c)
    elif name == "star":
        pts = []
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5; r = 44 if i % 2 == 0 else 19
            pts += [(50 + r * math.cos(ang)) * u, (54 + r * math.sin(ang)) * u]
        d.polygon(pts, fill=c)
    elif name == "check":
        d.line(P(20, 54, 42, 74, 80, 28), fill=c, width=int(13 * u), joint="curve")
        for p in ((20, 54), (42, 74), (80, 28)): d.ellipse(P(p[0] - 6.5, p[1] - 6.5, p[0] + 6.5, p[1] + 6.5), fill=c)
    elif name == "heart":
        d.ellipse(P(10, 16, 52, 58), fill=c); d.ellipse(P(48, 16, 90, 58), fill=c); d.polygon(P(12, 46, 88, 46, 50, 90), fill=c)
    elif name == "bolt":
        d.polygon(P(56, 6, 22, 56, 46, 56, 38, 94, 78, 40, 54, 40), fill=c)
    elif name == "book":
        d.polygon(P(8, 20, 48, 26, 48, 88, 8, 80), fill=c); d.polygon(P(92, 20, 52, 26, 52, 88, 92, 80), fill=c)
    elif name == "flag":
        d.rounded_rectangle(P(18, 8, 25, 94), 3 * u, fill=c); d.polygon(P(25, 12, 84, 12, 70, 34, 84, 56, 25, 56), fill=c)
    elif name == "clock":
        d.ellipse(P(10, 10, 90, 90), outline=c, width=int(8 * u)); d.line(P(50, 26, 50, 52, 68, 62), fill=c, width=int(8 * u), joint="curve")
    elif name == "mic":
        d.rounded_rectangle(P(36, 8, 64, 58), 14 * u, fill=c); d.arc(P(24, 30, 76, 76), 0, 180, fill=c, width=int(7 * u))
        d.line(P(50, 76, 50, 92), fill=c, width=int(7 * u)); d.line(P(34, 92, 66, 92), fill=c, width=int(7 * u))
    elif name == "trophy":
        d.polygon(P(26, 12, 74, 12, 70, 52, 50, 64, 30, 52), fill=c)
        d.arc(P(6, 14, 34, 42), 90, 270, fill=c, width=int(6 * u)); d.arc(P(66, 14, 94, 42), 270, 90, fill=c, width=int(6 * u))
        d.rectangle(P(45, 62, 55, 78), fill=c); d.rounded_rectangle(P(30, 78, 70, 90), 4 * u, fill=c)
    elif name == "quote":
        for ox in (6, 52):
            d.ellipse(P(ox, 24, ox + 38, 62), fill=c); d.polygon(P(ox, 44, ox + 20, 44, ox + 2, 84, ox - 4, 84), fill=c)
    elif name == "tent":
        d.polygon(P(50, 8, 94, 84, 6, 84), fill=c)
        hole = Image.new("L", (S, S), 255); ImageDraw.Draw(hole).polygon(P(50, 46, 66, 84, 34, 84), fill=0)
        a = Image.composite(im.split()[3], Image.new("L", (S, S), 0), hole); im.putalpha(a)
    else:
        return _glyph("star", S, col)
    return im


def icon_badge(name, size, st, big=False):
    """Round badge: gradient ring + soft inner disc + accent glyph."""
    S = size * 3; im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ring = gradient(S, S, st["a1"], st["a2"]).convert("RGBA")
    m = Image.new("L", (S, S), 0); ImageDraw.Draw(m).ellipse((0, 0, S - 1, S - 1), fill=255); ring.putalpha(m)
    if big:  # glow
        glow = Image.new("RGBA", (S, S), (0, 0, 0, 0)); ImageDraw.Draw(glow).ellipse((S * 0.04, S * 0.04, S * 0.96, S * 0.96), fill=rgb(st["a2"], 90))
        im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(S * 0.05)))
    im.alpha_composite(ring)
    b = int(S * (0.045 if big else 0.07))
    d = ImageDraw.Draw(im); d.ellipse((b, b, S - b, S - b), fill=rgb(st["badge_bg"]))
    g = int(S * 0.52); gl = _glyph(name if name in ICONS else "star", g, rgb(st["a1"] if not st["dark"] else st["a1"]))
    # gradient-tint the glyph from a1→a2
    tint = gradient(g, g, st["a1"], st["a2"]).convert("RGBA"); tint.putalpha(gl.split()[3])
    im.alpha_composite(tint, ((S - g) // 2, (S - g) // 2))
    return im.resize((size, size), Image.LANCZOS)


# ----------------------------------------------------------------------------- text helpers
def wrap(text, font, max_w):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if font.getlength(t) <= max_w or not cur: cur = t
        else: lines.append(cur); cur = w
    if cur: lines.append(cur)
    return lines


def fit_headline(text, max_w, k, top=98, bottom=52, max_lines=3, weight="bold"):
    for size in range(int(top * k), int(bottom * k) - 1, -max(2, int(4 * k))):
        f = get_font(weight, size); lines = wrap(text, f, max_w)
        if len(lines) <= max_lines and all(f.getlength(l) <= max_w * 1.01 for l in lines): return f, lines
    f = get_font(weight, int(bottom * k)); return f, wrap(text, f, max_w)[:max_lines]


def draw_line(d, x, y, line, font, fill, hl_words, hl_fill, align="left", anchor_w=0):
    words = line.split(); space = font.getlength(" ")
    total = sum(font.getlength(w) for w in words) + space * max(0, len(words) - 1)
    if align == "center": x = x + (anchor_w - total) / 2
    cx = x
    for w in words:
        d.text((cx, y), w, font=font, fill=hl_fill if w.strip("।,.!?:;-–—") in hl_words else fill)
        cx += font.getlength(w) + space


def hl_set(hl):
    return {w.strip("।,.!?:;-–—") for w in str(hl or "").split() if w.strip()}


def chip(d, im, x, y, text, st, k, align="left", cx=None):
    f = get_font("semi", int(30 * k)); tw = f.getlength(text); pw, ph = int(tw + 44 * k), int(54 * k)
    if align == "center": x = int(cx - pw / 2)
    d.rounded_rectangle((x, y, x + pw, y + ph), ph // 2, fill=(st["chip_bg"] if isinstance(st["chip_bg"], tuple) else rgb(st["chip_bg"])))
    d.ellipse((x + 18 * k, y + ph / 2 - 6 * k, x + 30 * k, y + ph / 2 + 6 * k), fill=rgb(st["a1"]))
    d.text((x + 40 * k, y + ph / 2 - 1 * k), text, font=f, fill=(st["chip_ink"] if isinstance(st["chip_ink"], tuple) else rgb(st["chip_ink"])), anchor="lm")
    return ph


# ----------------------------------------------------------------------------- scene layers
_HEX = re.compile(r"#[0-9a-fA-F]{6}$")


def rows_of(sc):
    """Return (kind, items, values) for the list-like visual of a scene, or None."""
    vt = str(sc.get("visual_type") or "none"); items = [str(x) for x in (sc.get("visual_items") or []) if str(x).strip()]
    bullets = [str(x) for x in (sc.get("bullets") or []) if str(x).strip()]
    if vt in ("bars", "steps", "timeline") and (items or bullets): return vt, (items or bullets)[:4], list(sc.get("visual_values") or [])[:4]
    if vt in ("none", "quote", "") and (bullets or items): return "bullets", (bullets or items)[:5], []
    return None


def draw_rows(txt, d, kind, items, values, x, y, st, k, centered=False, cx=0, maxw=900):
    rh = int((62 if kind == "bullets" else 70) * k); f = get_font("medium", int(42 * k)); small = get_font("bold", int(27 * k)); ink = rgb(st["ink"])
    lab_w = int(min(maxw * 0.38, max(f.getlength(i) for i in items) + 10)) if kind == "bars" else 0
    bw = int(min(maxw, (lab_w + int(520 * k)) if kind == "bars" else max(f.getlength(i) for i in items) + 80 * k))
    if centered: x = cx - bw // 2
    prev = None
    for j, it in enumerate(items):
        yy = y + j * rh; cy = yy + rh / 2
        if kind == "bullets":
            r = 8 * k; d.ellipse((x + 4 * k, cy - r, x + 4 * k + 2 * r, cy + r), fill=rgb(st["a1"])); d.text((x + 36 * k, cy), it, font=f, fill=ink, anchor="lm")
        elif kind in ("steps", "timeline"):
            rr = int(25 * k) if kind == "steps" else int(12 * k); ccx = x + 24 * k
            if kind == "timeline" and prev is not None: d.line((ccx, prev + rr, ccx, cy - rr), fill=rgb(st["a1"], 150), width=max(2, int(4 * k)))
            d.ellipse((ccx - rr, cy - rr, ccx + rr, cy + rr), fill=rgb(st["a1"]))
            if kind == "steps": d.text((ccx, cy - 1 * k), str(j + 1), font=small, fill=(255, 255, 255, 255), anchor="mm")
            else: d.ellipse((ccx - rr * 0.45, cy - rr * 0.45, ccx + rr * 0.45, cy + rr * 0.45), fill=rgb(st["badge_bg"]))
            d.text((x + 64 * k, cy), it, font=f, fill=ink, anchor="lm"); prev = cy
        else:  # bars
            try: v = max(1.0, min(100.0, float(values[j]))) if j < len(values) else 50.0
            except (TypeError, ValueError): v = 50.0
            d.text((x, cy), it, font=get_font("medium", int(37 * k)), fill=ink, anchor="lm")
            tx0 = x + lab_w + 20 * k; tw = int(bw - lab_w - 90 * k); th = int(22 * k)
            d.rounded_rectangle((tx0, cy - th / 2, tx0 + tw, cy + th / 2), th // 2, fill=(rgb(st["ink"], 36)))
            fw = max(th, int(tw * v / 100.0)); g = gradient(fw, th, st["a1"], st["a2"]).convert("RGBA"); g.putalpha(rounded_mask(fw, th, th // 2))
            txt.alpha_composite(g, (int(tx0), int(cy - th / 2)))
            d.text((tx0 + tw + 14 * k, cy), f"{v:g}", font=small, fill=ink, anchor="lm")
    return rh * len(items)


def build_layers(sc, style, W, H):
    """Return dict(bg=RGBA full canvas, text=RGBA full canvas, win=(x,y,w,h) or None, geo=...)."""
    st = dict(style_of(style)); layout = sc.get("layout") if sc.get("layout") in LAYOUTS else "split"
    if _HEX.match(str(sc.get("color") or "")): st["a1"] = sc["color"]; st["chip_ink"] = sc["color"] if not st["dark"] else st["chip_ink"]
    geo = geometry(layout, W, H); k = geo["k"]
    title, sub, label = sc.get("title", ""), sc.get("subtitle", ""), sc.get("label", "")
    icon = sc.get("icon") or "star"; hl = hl_set(sc.get("highlight")); ink, hlc = rgb(st["ink"]), rgb(st["a1"])
    txt = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(txt)
    x0, x1 = geo["col"]; cw = x1 - x0

    if layout == "lower":
        ramp = np.clip((np.arange(H) - H * 0.42) / (H * 0.58), 0, 1) ** 1.4
        a = np.repeat((ramp * 205)[:, None].astype(np.uint8), W, axis=1)
        bg = Image.merge("RGBA", (Image.new("L", (W, H), 6), Image.new("L", (W, H), 10), Image.new("L", (W, H), 28), Image.fromarray(a)))
        f, lines = fit_headline(title, cw, k, top=92, bottom=52, max_lines=2)
        lh = int(f.size * 1.34); sf = get_font("medium", int(38 * k)); sl = wrap(sub, sf, cw)[:2] if sub else []
        block = (60 * k if label else 0) + len(lines) * lh + (16 * k) + (len(sl) * int(52 * k) + 8 * k if sl else 0)
        y = H - int(86 * k) - block
        if label: y += chip(d, txt, x0, int(y), label, dict(st, chip_bg=(255, 255, 255, 60), chip_ink=(255, 255, 255, 255)), k) + 14 * k
        bar_h = len(lines) * lh
        d.rounded_rectangle((x0 - 28 * k, y + 8 * k, x0 - 18 * k, y + bar_h - 8 * k), 5, fill=rgb(st["a1"]))
        for ln in lines:
            draw_line(d, x0 + 2, y + 3, ln, f, (0, 0, 0, 110), set(), (0, 0, 0, 110)); draw_line(d, x0, y, ln, f, (255, 255, 255, 255), hl, rgb(st["a1"] if not st["dark"] else "#f5c451")); y += lh
        y += 10 * k
        for ln in sl: d.text((x0, y), ln, font=sf, fill=(255, 255, 255, 215)); y += int(52 * k)
        return dict(bg=bg, text=txt, win=None, geo=geo, layout=layout)

    bg = background(st, W, H); win = geo["win"]
    if win:
        fr, pos = window_frame(win, geo, st); bg.alpha_composite(fr, pos)
    cx = (x0 + x1) // 2; centered = layout in ("split_right", "full")
    stat = str(sc.get("stat_value") or "") if sc.get("visual_type") == "stat" else ""
    rows = rows_of(sc); compact = bool(rows or stat)
    big_icon = centered and not stat; head_w = cw if (not centered or geo["portrait"]) else min(cw, int(1300 * W / 1920))
    f, lines = fit_headline(title, head_w, k, top=(64 if stat else (84 if compact else (100 if layout != "full" else 108))), bottom=48 if compact else 54, max_lines=2 if compact else 3)
    lh = int(f.size * 1.34); sf = get_font("medium", int(40 * k))
    sub_lines = wrap(sub, sf, cw - (int(150 * k) if (icon and not big_icon) else int(70 * k)))[: (1 if compact else 2)] if sub else []
    isz = int((((170 if layout == "split_right" else 200) if compact else (210 if layout == "split_right" else 260)) if geo["portrait"] else ((200 if layout == "split_right" else 220) if compact else (250 if layout == "split_right" else 300))) * k) if big_icon else 0
    sfont = None
    if stat:
        for size in range(int(170 * k), int(70 * k), -int(6 * k)):
            sfont = get_font("bold", size)
            if sfont.getlength(stat) <= head_w: break
    parts = []
    if big_icon and icon: parts.append(("icon", isz + 24 * k))
    if label: parts.append(("chip", 70 * k))
    if stat: parts.append(("stat", int(sfont.size * 1.3)))
    parts.append(("head", len(lines) * lh + 10 * k)); parts.append(("bar", 30 * k))
    if sub_lines: parts.append(("sub", (len(sub_lines) * int(54 * k) + 44 * k) if not big_icon else len(sub_lines) * int(54 * k) + 8 * k))
    rh = int((62 if (rows and rows[0] == "bullets") else 70) * k) if rows else 0
    if rows: parts.append(("rows", rh * len(rows[1]) + 14 * k))
    total = sum(h for _, h in parts)
    v0, v1 = geo["vr"]; y = max(v0 + int(40 * k), v0 + ((v1 - v0) - total) / 2 - (24 * k if (layout == "full" and not geo["portrait"]) else 0))
    for kind, h in parts:
        if kind == "icon":
            txt.alpha_composite(icon_badge(icon, isz, st, big=True), (cx - isz // 2, int(y)))
        elif kind == "chip":
            chip(d, txt, x0, int(y), label, st, k, align="center" if centered else "left", cx=cx)
        elif kind == "stat":
            tw = sfont.getlength(stat); sx = (cx - tw / 2) if centered else x0
            g = gradient(int(tw) + 8, int(sfont.size * 1.4), st["a1"], st["a2"]).convert("RGBA")
            m = Image.new("L", g.size, 0); ImageDraw.Draw(m).text((4, 0), stat, font=sfont, fill=255); g.putalpha(m); txt.alpha_composite(g, (int(sx - 4), int(y)))
        elif kind == "head":
            yy = y
            for ln in lines:
                draw_line(d, x0, yy, ln, f, ink, hl, hlc, align="center" if centered else "left", anchor_w=cw); yy += lh
        elif kind == "bar":
            bw = int(130 * k); bx = cx - bw // 2 if centered else x0
            g = gradient(bw, int(9 * k), st["a1"], st["a2"]).convert("RGBA"); g.putalpha(rounded_mask(bw, int(9 * k), int(4 * k))); txt.alpha_composite(g, (bx, int(y + 8 * k)))
        elif kind == "sub":
            if big_icon or centered:
                yy = y
                for ln in sub_lines: draw_line(d, x0, yy, ln, sf, rgb(st["sub"]), set(), rgb(st["sub"]), align="center", anchor_w=cw); yy += int(54 * k)
            else:
                cardw = int(max(sf.getlength(l) for l in sub_lines) + (int(170 * k) if icon else int(90 * k))); cardh = int(len(sub_lines) * 54 * k + 36 * k)
                sh = Image.new("RGBA", (cardw + 80, cardh + 80), (0, 0, 0, 0)); ImageDraw.Draw(sh).rounded_rectangle((40, 52, 40 + cardw, 52 + cardh), int(26 * k), fill=(20, 30, 70, 50 if not st["dark"] else 120))
                txt.alpha_composite(sh.filter(ImageFilter.GaussianBlur(14)), (x0 - 40, int(y) - 40 + 6))
                d.rounded_rectangle((x0, int(y), x0 + cardw, int(y) + cardh), int(26 * k), fill=st["card"]); tx = x0 + int(40 * k)
                if icon:
                    bs = int(88 * k); txt.alpha_composite(icon_badge(icon, bs, st), (x0 + int(26 * k), int(y + (cardh - bs) / 2))); tx = x0 + int(26 * k) + bs + int(26 * k)
                yy = y + 18 * k
                for ln in sub_lines: d.text((tx, yy), ln, font=sf, fill=rgb(st["card_ink"])); yy += int(54 * k)
        elif kind == "rows":
            draw_rows(txt, d, rows[0], rows[1], rows[2], x0 if not centered else 0, int(y + 8 * k), st, k, centered=centered, cx=cx, maxw=(cw if geo["portrait"] else int(min(cw, 900 * W / 1920))))
        y += h
    return dict(bg=bg, text=txt, win=win, geo=geo, layout=layout)


def crop_window(frame, ww, wh, zoom=1.0, fx=0.5, fy=0.4):
    sw, sh = frame.size; f = max(ww / sw, wh / sh) * max(1.0, zoom)
    nw, nh = int(sw * f) + 1, int(sh * f) + 1
    im = frame.resize((nw, nh), Image.LANCZOS)
    x = int((nw - ww) * min(1, max(0, fx))); y = int((nh - wh) * min(1, max(0, fy)))
    return im.crop((x, y, x + ww, y + wh))


def compose_still(frame, layers, opts, W, H):
    """Still preview (what the video will look like mid-scene)."""
    base = frame.convert("RGBA").resize((W, H), Image.LANCZOS)
    if layers["layout"] != "lower": base = Image.alpha_composite(base, Image.new("RGBA", (W, H), (0, 0, 0, 0)))
    out = Image.alpha_composite(base, layers["bg"])
    if layers["win"]:
        x, y, w, h = layers["win"]; r = layers["geo"]["radius"]
        win = crop_window(frame.convert("RGB"), w, h, opts.get("zoom", 1.0), opts.get("fx", 0.5), opts.get("fy", 0.4)).convert("RGBA")
        win.putalpha(rounded_mask(w, h, r)); out.alpha_composite(win, (x, y))
    return Image.alpha_composite(out, layers["text"]).convert("RGB")


# ----------------------------------------------------------------------------- sound effects
def make_sfx(path, duration, times, gain=0.5, sr=22050):
    """Whoosh track written in 10-second chunks so memory stays tiny even for long videos."""
    rng = np.random.default_rng(11); L = int(0.62 * sr); t = np.arange(L) / sr
    noise = rng.standard_normal(L).astype(np.float32); out = np.zeros(L, np.float32); y = 0.0
    for i in range(L):  # swept one-pole low-pass -> whoosh
        a = 0.03 + 0.7 * (i / L) ** 2
        y += a * (noise[i] - y); out[i] = y
    env = np.sin(np.pi * np.clip(t / 0.62, 0, 1)) ** 2.2
    whoosh = out * env; whoosh /= (np.abs(whoosh).max() + 1e-9)
    snd = (whoosh * 0.8 + np.sin(2 * np.pi * 180 * t) * np.exp(-t * 18) * 0.35).astype(np.float32) * gain
    starts = sorted(int(max(0, tm - 0.12) * sr) for tm in times); total = int((duration + 1) * sr); chunk = sr * 10
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        for c0 in range(0, total, chunk):
            c1 = min(total, c0 + chunk); buf = np.zeros(c1 - c0, np.float32)
            for st_ in starts:
                if st_ + L <= c0 or st_ >= c1: continue
                a0, a1 = max(st_, c0), min(st_ + L, c1); buf[a0 - c0:a1 - c0] += snd[a0 - st_:a1 - st_]
            w.writeframes((np.clip(buf, -1, 1) * 32000).astype(np.int16).tobytes())


# ----------------------------------------------------------------------------- video info + render
def probe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path], capture_output=True, text=True, timeout=60)
    j = json.loads(p.stdout or "{}"); v = next((s for s in j.get("streams", []) if s["codec_type"] == "video"), {})
    a = any(s["codec_type"] == "audio" for s in j.get("streams", []))
    return dict(w=int(v.get("width", 1920)), h=int(v.get("height", 1080)), audio=a, dur=float(j.get("format", {}).get("duration", 0) or 0))


def frame_at(src, t, W, H, out):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-threads", "1", "-filter_threads", "1", "-filter_complex_threads", "1", "-ss", f"{max(0, t):.3f}", "-i", src, "-frames:v", "1", "-vf",
                    f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}", out], check=True, timeout=60)
    return Image.open(out).convert("RGB")


def _even(v): return max(2, int(v) // 2 * 2)


def cover_filter(sw, sh, W, H):
    """Crop the source to the output aspect (centre) first, then scale: avoids huge intermediate frames."""
    if sw == W and sh == H: return ""
    if sw * H > sh * W: cw, ch = _even(sh * W / H), sh
    else: cw, ch = sw, _even(sw * H / W)
    cx, cy = _even((sw - cw) / 2) if sw > cw else 0, _even((sh - ch) / 2) if sh > ch else 0
    return f",crop={cw}:{ch}:{cx}:{cy},scale={W}:{H}:flags=bicubic"


def render_video(src, scenes, opts, out_path, workdir, progress=lambda f, m="": None, cancel=lambda: False):
    workdir = os.path.abspath(workdir); out_path = os.path.abspath(out_path); src = os.path.abspath(src)
    info = probe(src); res = int(opts.get("res", 1080)); portrait = is_portrait(info)
    if portrait: W, H = (720, 1280) if res == 720 else (1080, 1920)
    else: W, H = (1280, 720) if res == 720 else (1920, 1080)
    fps = 30; dur = info["dur"]; total_frames = int(math.floor(dur * fps)); threads = max(1, int(opts.get("threads", 1)))
    preset = {"fast": "ultrafast", "balanced": "veryfast", "quality": "medium"}.get(opts.get("quality", "balanced"), "veryfast")
    crf = {"fast": 25, "balanced": 21, "quality": 18}.get(opts.get("quality", "balanced"), 21)
    if opts.get("lowmem") and opts.get("quality", "balanced") != "quality": preset, crf = "ultrafast", min(crf, 23)
    enc = ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(fps), "-g", str(fps * 2),
           "-keyint_min", str(fps * 2), "-sc_threshold", "0", "-threads", str(threads), "-an"]
    zoom, fx, fy = float(opts.get("zoom", 1.25)), float(opts.get("fx", 0.5)), float(opts.get("fy", 0.4))
    style = opts.get("style", "modern"); sw, sh = info["w"], info["h"]
    base_flt = f"[0:v]fps={fps}{cover_filter(sw, sh, W, H)},setsar=1"
    # ---- timeline in frames
    cards = []
    for sc in scenes:
        a = int(round(sc["s"] * fps)); b = min(total_frames, int(round(sc["e"] * fps)))
        if b - a >= int(0.8 * fps) and a < total_frames: cards.append((a, b, sc))
    timeline, cur = [], 0
    for a, b, sc in cards:
        a = max(a, cur)
        if b - a < int(0.8 * fps): continue
        if a > cur: timeline.append((cur, a, None))
        timeline.append((a, b, sc)); cur = b
    if cur < total_frames: timeline.append((cur, total_frames, None))
    segs = []; n = len(timeline)
    for i, (a, b, sc) in enumerate(timeline):
        if cancel(): raise RuntimeError("Cancelled")
        progress(0.04 + 0.86 * i / n, f"Rendering part {i + 1}/{n}")
        seg = os.path.join(workdir, f"seg_{i:03d}.mp4"); segs.append(seg); frames = b - a; d = frames / fps
        cmd = ["ffmpeg", "-v", "error", "-y", "-filter_threads", "1", "-filter_complex_threads", "1", "-threads", str(threads), "-ss", f"{a / fps:.4f}", "-i", src]
        if sc is None:
            cmd += ["-filter_complex", base_flt + "[v]", "-map", "[v]"]
        else:
            L = build_layers(sc, style, W, H); flt = [base_flt + "[base]"]
            bgp = os.path.join(workdir, f"bg_{i:03d}.png"); L["bg"].save(bgp); txp = os.path.join(workdir, f"tx_{i:03d}.png"); L["text"].save(txp)
            win, geo_r, lay = L["win"], L["geo"]["radius"], L["layout"]; del L
            loop = ["-threads", "1", "-loop", "1", "-framerate", str(fps), "-t", f"{d:.4f}"]
            cmd += loop + ["-i", bgp] + loop + ["-i", txp]
            fo = max(0.1, min(0.3, d / 4)); ti = 0.15 if d > 1.6 else 0.08
            flt.append(f"[1:v]format=yuva420p,fade=t=in:st=0:d=0.25:alpha=1,fade=t=out:st={d - 0.3:.3f}:d=0.3:alpha=1[bgf]")
            flt.append(f"[2:v]format=yuva420p,fade=t=in:st={ti}:d=0.3:alpha=1,fade=t=out:st={d - fo:.3f}:d={fo:.3f}:alpha=1[txf]")
            last = "[base]"; flt.append(f"{last}[bgf]overlay=0:0:format=auto[o1]"); last = "[o1]"
            if win:
                x, y, w, h = win; mp = os.path.join(workdir, f"mk_{i:03d}.png"); rounded_mask(w, h, geo_r).save(mp)
                cmd += loop + ["-i", mp]
                f_ = max(w / sw, h / sh) * max(1.0, zoom); cwid, chei = min(sw, _even(w / f_)), min(sh, _even(h / f_))
                cx_, cy_ = int((sw - cwid) * min(1, max(0, fx))), int((sh - chei) * min(1, max(0, fy)))
                flt.append(f"[0:v]fps={fps},crop={cwid}:{chei}:{cx_}:{cy_},scale={w}:{h}:flags=bicubic,format=yuva420p[sv]")
                flt.append("[3:v]format=gray[mk]"); flt.append("[sv][mk]alphamerge[svm]")
                flt.append(f"[svm]fade=t=in:st=0.03:d=0.3:alpha=1,fade=t=out:st={d - 0.3:.3f}:d=0.3:alpha=1[win]")
                slide_amt = 70 if not portrait else 90
                if lay == "full" or portrait:
                    sgn = "+"
                    xx = str(x); slide = f"y='{y}{sgn}{slide_amt}*pow(max(0,1-(t-0.03)/0.45),3)'"
                else:
                    sgn = "-" if lay != "split_right" else "+"; xx = f"'{x}{sgn}{slide_amt}*pow(max(0,1-(t-0.03)/0.45),3)'"; slide = f"y={y}"
                flt.append(f"{last}[win]overlay=x={xx}:{slide}:format=auto[o2]"); last = "[o2]"
            flt.append(f"{last}[txf]overlay=x=0:y='46*pow(max(0,1-(t-{ti})/0.45),3)':format=auto[v]")
            cmd += ["-filter_complex", ";".join(flt), "-map", "[v]"]
        cmd += enc + ["-frames:v", str(frames), seg]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=max(300, int(d * 60)))
        for tmp in (f"bg_{i:03d}.png", f"tx_{i:03d}.png", f"mk_{i:03d}.png"):
            try: os.remove(os.path.join(workdir, tmp))
            except OSError: pass
        if r.returncode or not os.path.isfile(seg): raise RuntimeError(("Out of memory" if r.returncode in (-9, 137) else "FFmpeg failed: " + (r.stderr or "")[-500:]))
    # ---- audio: original + whoosh sfx
    progress(0.92, "Mixing audio")
    lst = os.path.join(workdir, "list.txt"); open(lst, "w").write("".join(f"file '{s_}'\n" for s_ in segs))
    sfx = os.path.join(workdir, "sfx.wav"); use_sfx = bool(opts.get("sfx", True)) and cards
    if use_sfx: make_sfx(sfx, dur, [a / fps for a, b, sc in timeline if sc], gain=float(opts.get("sfx_gain", 0.55)))
    cmd = ["ffmpeg", "-v", "error", "-y", "-threads", "1", "-f", "concat", "-safe", "0", "-i", lst, "-threads", "1", "-i", src]
    if use_sfx: cmd += ["-threads", "1", "-i", sfx]
    if info["audio"] and use_sfx: cmd += ["-filter_complex", "[1:a][2:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]", "-map", "0:v", "-map", "[a]"]
    elif info["audio"]: cmd += ["-map", "0:v", "-map", "1:a:0"]
    elif use_sfx: cmd += ["-map", "0:v", "-map", "2:a"]
    else: cmd += ["-map", "0:v"]
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
    if r.returncode or not os.path.isfile(out_path): raise RuntimeError("Final mux failed: " + (r.stderr or "")[-400:])
    for sg in segs:
        try: os.remove(sg)
        except OSError: pass
    progress(1.0, "Done"); return out_path


def _cli(path):
    """Run one render job in its own process (so a crash can never take the website down)."""
    job = json.load(open(path, encoding="utf-8"))
    def prog(f, m=""): print(f"P {f:.3f} {m}", flush=True)
    try:
        render_video(job["src"], job["scenes"], job["opts"], job["out"], job["workdir"], progress=prog); print("OK", flush=True); return 0
    except Exception as e:
        print("E " + str(e)[-400:].replace("\n", " "), flush=True); return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1]))
