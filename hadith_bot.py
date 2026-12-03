#!/usr/bin/env python3
"""
Hadith Poster Bot
-----------------
Every run:
  1. Picks an unposted hadith from Sahih al-Bukhari or Sahih Muslim
     (text is taken verbatim from a published dataset; nothing is AI-generated).
  2. Renders it on a decorative background (1080x1350, Islamic geometric pattern).
  3. Posts the image + caption (full text, reference, sunnah.com link) to a Facebook Page.
  4. Records the hadith in posted.json so it is never repeated.

Environment variables:
  FB_PAGE_ID            Facebook Page ID
  FB_PAGE_TOKEN         Long-lived Page access token (pages_manage_posts)
  DRY_RUN=1             Render image only, do not post (default when token missing)
"""
import json, math, os, random, re, sys, datetime
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
FONTS = ROOT / "fonts"
OUT = ROOT / "out"
POSTED = ROOT / "posted.json"

DATA_URL = "https://raw.githubusercontent.com/fawazahmed0/hadith-api/1/editions/{ed}.min.json"
GRAPH = "https://graph.facebook.com/v27.0"

# Only the two collections that scholars regard as wholly authentic (sahih).
# "books" = chapters with general, uplifting content (faith, manners, remembrance,
# softening of the heart, virtue, knowledge). Edit these lists to change the mix.
COLLECTIONS = {
    "eng-bukhari": {"name": "Sahih al-Bukhari", "slug": "bukhari",
                    "books": [2, 3, 66, 78, 80, 81, 96]},
    "eng-muslim":  {"name": "Sahih Muslim",     "slug": "muslim",
                    "books": [1, 45, 47, 48, 49, 55]},
}

# Words that usually signal fiqh detail better read in full context than on a poster.
BLOCK = (r"discharge|menses|menstru|wet dream|urin|sexual|intercourse|semen|impur|"
         r"kill|slave|captive|stone|lash|apostat|Jews|Christians|infidel|pagan")

W, H = 1080, 1350
PALETTES = [  # (top, bottom, accent, text)
    ((12, 44, 52),  (4, 18, 24),   (212, 175, 55),  (245, 240, 225)),   # deep teal + gold
    ((28, 22, 58),  (10, 8, 26),   (201, 168, 92),  (240, 236, 228)),   # midnight indigo
    ((58, 24, 30),  (22, 8, 12),   (222, 184, 120), (246, 238, 226)),   # burgundy
    ((18, 48, 34),  (6, 20, 14),   (206, 178, 98),  (240, 242, 230)),   # emerald
    ((242, 234, 216), (222, 206, 176), (128, 84, 30), (44, 34, 24)),    # parchment (light)
]

# ------------------------------------------------------------------ data
def load_posted():
    return set(json.loads(POSTED.read_text())) if POSTED.exists() else set()

def save_posted(ids):
    POSTED.write_text(json.dumps(sorted(ids), indent=0))

def clean(text):
    text = re.sub(r"\s+", " ", text).strip()
    # normalise the honorific (the Muslim English edition has OCR variants)
    text = re.sub(r"\((?:\w+ )?peace be upon him\)", "(ﷺ)", text, flags=re.I)
    text = re.sub(r"^([^:]{3,100}):(?=\S)", r"\1: ", text)   # space after "Narrated X:"
    return text

def candidates(edition):
    r = requests.get(DATA_URL.format(ed=edition), timeout=60)
    r.raise_for_status()
    out = []
    for h in r.json()["hadiths"]:
        t = clean(h.get("text", ""))
        ref = h.get("reference", {})
        if not t or ref.get("book") not in COLLECTIONS[edition]["books"]:
            continue
        if not (100 <= len(t) <= 560):                 # must fit nicely on one image
            continue
        if not re.search(r"(Prophet|Messenger)", t):   # prophetic statements only
            continue
        if '"' not in t and not re.search(r"(said|remarked|observed|saying):", t):
            continue                                    # must contain an actual saying
        if t.count('"') % 2:                            # dataset drops the final ." -> restore
            t += '."'
        elif not t.endswith((".", "!", "?", '"', ")")):
            t += "."
        if re.search(BLOCK, t, re.I):                   # topics unsuited to a general feed
            continue
        if re.search(r"rest of the hadith|same as|similar|chain of transmitters|this hadith",
                     t, re.I):                          # partial / isnad-only variants
            continue
        if re.search(r'\.\"? [a-z]', t):                # stray chapter-heading fragments
            continue
        out.append({
            "id": f"{edition}:{h['hadithnumber']}",
            "edition": edition,
            "number": h["hadithnumber"],
            "book": ref.get("book"),
            "in_book": ref.get("hadith"),
            "text": t,
        })
    return out

QUEUE = ROOT / "queue.json"

def pick_hadith():
    posted = load_posted()
    # Optional human-reviewed queue: if queue.json has entries, post those in order.
    if QUEUE.exists():
        q = [x for x in json.loads(QUEUE.read_text()) if x["id"] not in posted]
        if q:
            return q[0], posted
    pool = []
    for ed in COLLECTIONS:
        pool += [c for c in candidates(ed) if c["id"] not in posted]
    if not pool:                       # everything posted -> start a new cycle
        posted = set()
        for ed in COLLECTIONS:
            pool += candidates(ed)
    strong = [c for c in pool if headline(c["text"])]
    h = random.choice(strong if len(strong) >= 20 and random.random() < 0.8 else pool)
    return h, posted

def split_narrator(text):
    m = re.match(r"^((?:Narrated [^:]{2,80})|(?:[^:]{2,80} reported)):\s*(.*)$", text)
    return (m.group(1), m.group(2)) if m else ("", text)

def reference(h):
    c = COLLECTIONS[h["edition"]]
    num = h["number"]
    num = int(num) if float(num).is_integer() else num
    short = f"{c['name']} {num}"
    detail = f"Book {h['book']}, Hadith {h['in_book']}"
    link = f"https://sunnah.com/{c['slug']}/{h['book']}/{h['in_book']}"
    return short, detail, link

# ------------------------------------------------------------------ image (v2: mihrab arch design)
THEMES = [  # name, bg_center, bg_edge, gold_light, gold_dark, ink, panel
    ("midnight", (24, 34, 64),  (5, 8, 20),   (244, 214, 140), (176, 128, 58), (246, 240, 226), (10, 16, 36)),
    ("emerald",  (16, 70, 56),  (3, 20, 16),  (238, 208, 132), (168, 124, 52), (242, 242, 228), (6, 32, 26)),
    ("maroon",   (86, 22, 34),  (22, 4, 8),   (246, 210, 148), (180, 126, 66), (248, 238, 228), (40, 8, 14)),
    ("obsidian", (40, 38, 36),  (6, 6, 6),    (236, 200, 120), (160, 118, 50), (244, 238, 224), (14, 13, 12)),
    ("teal",     (14, 66, 78),  (2, 18, 24),  (240, 214, 150), (170, 130, 64), (240, 246, 244), (4, 28, 34)),
    ("ivory",    (252, 247, 234), (226, 212, 182), (150, 104, 36), (104, 66, 18), (40, 30, 20), (255, 252, 243)),
]

def font(name, size, wght=None):
    f = ImageFont.truetype(str(FONTS / name), size)
    if wght:
        try: f.set_variation_by_axes([wght])
        except Exception: pass
    return f

def radial_bg(c_in, c_out):
    import numpy as np
    y, x = np.mgrid[0:H, 0:W].astype("float32")
    d = np.sqrt(((x - W / 2) / (W * 0.75)) ** 2 + ((y - H * 0.42) / (H * 0.70)) ** 2)
    t = np.clip(d, 0, 1)[..., None] ** 1.3
    a, b = np.array(c_in, "float32"), np.array(c_out, "float32")
    arr = a + (b - a) * t
    arr += np.random.default_rng().normal(0, 3.0, arr.shape)          # fine film grain
    return Image.fromarray(np.clip(arr, 0, 255).astype("uint8"), "RGB")

def star(cx, cy, r, n=8, inner=0.414, rot=0.0):
    pts = []
    for i in range(2 * n):
        rr = r if i % 2 == 0 else r * inner
        a = math.pi * i / n - math.pi / 2 + rot
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return pts

def girih_layer(color, alpha):
    """Interlaced 8-point star / cross tessellation, faded in the centre."""
    import numpy as np
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    s = 108
    col = color + (alpha,)
    for gy in range(-1, H // s + 2):
        for gx in range(-1, W // s + 2):
            cx, cy = gx * s, gy * s
            d.polygon(star(cx, cy, s * 0.50, 8, 0.70), outline=col, width=1)
            d.polygon(star(cx, cy, s * 0.30, 8, 0.55, math.pi / 8), outline=col, width=1)
            d.regular_polygon((cx + s / 2, cy + s / 2, s * 0.16), 4, rotation=45, outline=col, width=1)
    y, x = np.mgrid[0:H, 0:W].astype("float32")
    dist = np.sqrt(((x - W / 2) / (W * 0.5)) ** 2 + ((y - H / 2) / (H * 0.5)) ** 2)
    mask = Image.fromarray((np.clip((dist - 0.45) / 0.55, 0, 1) * 255).astype("uint8"))
    a = layer.getchannel("A")
    layer.putalpha(Image.fromarray((np.array(a, "float32") * np.array(mask, "float32") / 255).astype("uint8")))
    return layer

def arch_path(x0, apex_y, x1, y1, k=0.56):
    """Pointed (mihrab) arch: two circular arcs meeting at apex_y, then straight sides down to y1."""
    w = x1 - x0
    r = k * w
    h = math.sqrt(r * r - (r - w / 2) ** 2)       # apex height above the springing line
    ys = apex_y + h
    th_end = math.acos((w / 2 - r) / r)
    left = []
    for i in range(61):
        th = math.pi - (math.pi - th_end) * i / 60
        left.append((x0 + r + r * math.cos(th), ys - r * math.sin(th)))
    right = [(x0 + x1 - x, y) for x, y in reversed(left)]
    return [(x0, y1)] + left + right[1:] + [(x1, y1)], ys

def gold_text(img, xy, text, f, gl, gd, anchor="mm", **kw):
    """Text filled with a vertical gold gradient plus a soft glow."""
    import numpy as np
    m = Image.new("L", img.size, 0)
    ImageDraw.Draw(m).text(xy, text, font=f, fill=255, anchor=anchor, **kw)
    bbox = m.getbbox()
    if not bbox: return
    glow = Image.new("RGBA", img.size, gl + (0,))
    glow.putalpha(m.filter(ImageFilter.GaussianBlur(10)).point(lambda v: int(v * 0.35)))
    img.alpha_composite(glow)
    y0, y1 = bbox[1], bbox[3]
    grad = np.zeros((img.size[1], img.size[0], 3), "float32")
    ys = np.clip((np.arange(img.size[1]) - y0) / max(1, y1 - y0), 0, 1)
    k = (1 - np.abs(ys - 0.35) * 1.4).clip(0, 1)[:, None, None]       # highlight band
    grad[:] = np.array(gd, "float32") + (np.array(gl, "float32") - np.array(gd, "float32")) * k
    fill = Image.fromarray(grad.astype("uint8"), "RGB").convert("RGBA")
    fill.putalpha(m)
    img.alpha_composite(fill)

def ornament_divider(d, cx, cy, half, col):
    d.line((cx - half, cy, cx - 22, cy), fill=col, width=2)
    d.line((cx + 22, cy, cx + half, cy), fill=col, width=2)
    d.polygon(star(cx, cy, 14, 8, 0.45), fill=col)
    for s in (-1, 1):
        d.regular_polygon((cx + s * (half + 8), cy, 5), 4, rotation=45, fill=col)
        d.regular_polygon((cx + s * 40, cy, 4), 4, rotation=45, fill=col)

def lantern(img, cx, top, gl, gd):
    d = ImageDraw.Draw(img)
    d.line((cx, 0, cx, top), fill=gd + (255,), width=2)
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((cx - 70, top - 10, cx + 70, top + 130), fill=gl + (70,))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(28)))
    d.polygon([(cx - 16, top), (cx + 16, top), (cx + 28, top + 22), (cx - 28, top + 22)], fill=gd + (255,))
    d.polygon([(cx - 28, top + 22), (cx + 28, top + 22), (cx + 36, top + 70), (cx, top + 100), (cx - 36, top + 70)],
              outline=gl + (255,), fill=gl + (60,), width=3)
    d.line((cx, top + 22, cx, top + 100), fill=gl + (160,), width=1)
    d.polygon(star(cx, top + 58, 12, 8, 0.45), fill=gl + (255,))
    d.polygon([(cx - 8, top + 100), (cx + 8, top + 100), (cx, top + 118)], fill=gd + (255,))

def headline(text):
    """If the hadith ends with one quoted saying of the Prophet, return (lead, quote) for the poster."""
    m = re.search(r"(?:The Prophet|Allah's Messenger|Allah's Apostle|The Messenger of Allah|the Prophet|Allah's Messenger) \(ﷺ\) (?:said|says|used to say)[,:]? \"([^\"]{25,330})\"\.?$", text)
    if m:
        return "The Prophet ﷺ said", m.group(1).strip()
    m = re.search(r"reported (?:that )?(?:Allah's Messenger|the Messenger of Allah|Allah's Apostle|the Prophet) \(ﷺ\) (?:as saying|said)[:,]\s*([^\"]{25,330})$", text)
    if m and not re.search(r"\b(said|asked|replied)\b", m.group(1)):
        q = m.group(1).strip()
        return "The Messenger of Allah ﷺ said", q[0].upper() + q[1:]
    return None

def tok_w(draw, t, f, fa):
    return draw.textlength(t, font=fa if "ﷺ" in t else f)

def wrap_tokens(draw, words, f, fa, maxw):
    space, lines, cur, cw = draw.textlength(" ", font=f), [], [], 0
    for w in words:
        ww = tok_w(draw, w, f, fa)
        if cur and cw + space + ww > maxw:
            lines.append(cur); cur, cw = [], 0
        cw = ww if not cur else cw + space + ww
        cur.append(w)
    if cur: lines.append(cur)
    return lines

def draw_block(img, body, top, bot, maxw, ink, accent, sizes, face="CormorantGaramond.ttf", wght=600, lead=1.32):
    d = ImageDraw.Draw(img)
    for size in sizes:
        f = font(face, size, wght=wght)
        fa = font("Amiri-Regular.ttf", int(size * 0.95))
        lh = int(size * lead)
        lines = wrap_tokens(d, body.split(), f, fa, maxw)
        if lh * len(lines) <= bot - top:
            break
    y = top + ((bot - top) - lh * len(lines)) / 2
    space = d.textlength(" ", font=f)
    for ln in lines:
        widths = [tok_w(d, t, f, fa) for t in ln]
        x = (W - (sum(widths) + space * (len(ln) - 1))) / 2
        for t, w in zip(ln, widths):
            d.text((x, y + lh / 2), t, font=fa if "ﷺ" in t else f,
                   fill=(accent if "ﷺ" in t else ink) + (255,), anchor="lm")
            x += w + space
        y += lh
    return size

def prep(body):
    body = re.sub(r"\s*\((?:See|Fath|Ref|i\.e\. see)[^)]*\)", "", body)
    body = re.sub(r"\s*\(ﷺ\)\s*[;]?\s*", " ﷺ ", body).replace(" .", ".").replace(" ,", ",")
    body = re.sub(r"(?<=[a-z]):(?=[A-Za-z])", ": ", body)
    body = re.sub(r'(^|[\s(])"\s*', "\\1\u201C", body).replace('"', "\u201D")
    body = re.sub(r"(^|[\s(])'", "\\1\u2018", body).replace("'", "\u2019")
    return re.sub(r"\s+", " ", body).strip()

def render(h, path):
    name, c_in, c_out, gl, gd, ink, panel_c = random.choice(THEMES)
    light = name == "ivory"
    img = radial_bg(c_in, c_out).convert("RGBA")
    img.alpha_composite(girih_layer(gd if light else gl, 40 if light else 30))

    # arch panel with glow + shadow
    x0, x1, y1, apex = 110, W - 110, H - 150, 200
    pts, _ = arch_path(x0, apex, x1, y1)
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).polygon([(x + 0, y + 14) for x, y in pts], fill=(0, 0, 0, 120 if not light else 50))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(22)))
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(panel).polygon(pts, fill=panel_c + (205 if not light else 235,))
    img.alpha_composite(panel)
    d = ImageDraw.Draw(img)
    d.line(pts + [pts[0]], fill=gl + (255,), width=3, joint="curve")
    inner, _ = arch_path(x0 + 16, apex + 24, x1 - 16, y1 - 16)
    d.line(inner + [inner[0]], fill=gd + (200,), width=1, joint="curve")

    # outer frame + corner rosettes
    d.rectangle((34, 34, W - 34, H - 34), outline=gd + (220,), width=2)
    d.rectangle((44, 44, W - 44, H - 44), outline=gl + (120,), width=1)
    for cx, cy in [(34, 34), (W - 34, 34), (34, H - 34), (W - 34, H - 34)]:
        d.polygon(star(cx, cy, 20, 8, 0.45), fill=gl + (255,))
        d.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=c_out + (255,))

    lantern(img, W / 2, 34, gl, gd)
    d = ImageDraw.Draw(img)

    # Arabic header in Ruqaa calligraphy, gold
    gold_text(img, (W / 2, apex + 150), "حديث شريف", font("ArefRuqaa-Bold.ttf", 78), gl, gd,
              direction="rtl", language="ar")
    d = ImageDraw.Draw(img)
    ornament_divider(d, W / 2, apex + 215, 150, gl + (230,))

    # body
    narrator, body = split_narrator(h["text"])
    hl = headline(h["text"])
    top, bot, maxw = apex + 250, y1 - 190, (x1 - x0) - 130
    if hl:
        lead, quote = hl
        draw_block(img, lead + ":", top, top + 50, maxw, ink, gl, [40], face="CormorantGaramond-Italic.ttf", wght=500)
        gold_text(img, (W / 2, top + 118), "\u201C", font("CormorantGaramond.ttf", 150, wght=700), gl, gd)
        draw_block(img, prep(quote), top + 150, bot, maxw, ink, gl, range(66, 29, -2), wght=600, lead=1.28)
    else:
        draw_block(img, prep(body), top, bot, maxw, ink, gl, range(50, 25, -2), wght=500, lead=1.36)

    # footer: narrator + reference
    d = ImageDraw.Draw(img)
    short, detail, _ = reference(h)
    if narrator:
        d.text((W / 2, y1 - 150), "\u2014  " + narrator.replace("Narrated ", "Narrated by ") + "  \u2014",
               font=font("CormorantGaramond-Italic.ttf", 32, wght=500), fill=ink + (200,), anchor="mm")
    ornament_divider(d, W / 2, y1 - 108, 90, gd + (230,))
    gold_text(img, (W / 2, y1 - 68), short.upper(), font("Cinzel.ttf", 34, wght=700), gl, gd)
    d = ImageDraw.Draw(img)
    d.text((W / 2, y1 - 30), detail, font=font("CormorantGaramond.ttf", 26, wght=500), fill=ink + (170,), anchor="mm")

    # vignette
    import numpy as np
    yy, xx = np.mgrid[0:H, 0:W].astype("float32")
    v = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
    vig = Image.fromarray((np.clip((v - 0.85) / 0.6, 0, 1) * (90 if not light else 45)).astype("uint8"))
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0)); shade.putalpha(vig)
    img.alpha_composite(shade)

    OUT.mkdir(exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=93, subsampling=0)
    return path

# ------------------------------------------------------------------ facebook
def caption(h):
    short, detail, link = reference(h)
    return (f"{h['text']}\n\n"
            f"📖 {short} ({detail})\n"
            f"🔗 {link}\n\n"
            "#Hadith #Sunnah #Islam #ProphetMuhammad")

def post_to_facebook(img_path, message):
    page, token = os.environ["FB_PAGE_ID"], os.environ["FB_PAGE_TOKEN"]
    with open(img_path, "rb") as fh:
        r = requests.post(f"{GRAPH}/{page}/photos",
                          data={"message": message, "published": "true", "access_token": token},
                          files={"source": ("hadith.jpg", fh, "image/jpeg")}, timeout=120)
    if r.status_code != 200:
        sys.exit(f"Facebook API error {r.status_code}: {r.text}")
    return r.json()

# ------------------------------------------------------------------ main
def make_queue(n):
    """Write n random candidates to queue.json + preview images for you to review."""
    posted, pool = load_posted(), []
    for ed in COLLECTIONS:
        pool += [c for c in candidates(ed) if c["id"] not in posted]
    picks = random.sample(pool, min(n, len(pool)))
    QUEUE.write_text(json.dumps(picks, indent=2, ensure_ascii=False))
    for i, h in enumerate(picks, 1):
        render(h, OUT / f"preview-{i:03d}.jpg")
    print(f"Wrote {len(picks)} hadith to queue.json and previews to out/. "
          "Delete any entry you don't want, then commit queue.json.")

SLOT_SECONDS = 6 * 3600   # one post per 6-hour slot (00/06/12/18 UTC)

def fill_slots(n):
    """Pre-render the next n slots into feed/ as slot-<k>.json + slot-<k>.jpg.
    k = floor(unix_time / 21600). Make.com fetches the file for the current slot, so
    every slot has a different hadith and a missed GitHub run never causes a repeat."""
    import time
    feed = ROOT / "feed"
    feed.mkdir(exist_ok=True)
    now = int(time.time()) // SLOT_SECONDS
    for f in feed.glob("slot-*"):                       # drop past slots
        k = int(re.match(r"slot-(\d+)", f.name).group(1))
        if k < now - 1:
            f.unlink()
    posted = load_posted()
    for f in feed.glob("slot-*.json"):                  # hadith already queued count as used
        posted.add(json.loads(f.read_text())["id"])
    pool = []
    for ed in COLLECTIONS:
        pool += candidates(ed)
    strong = [c for c in pool if headline(c["text"])]
    repo = os.environ.get("GITHUB_REPOSITORY", "OWNER/REPO")
    made = 0
    for k in range(now, now + n):
        if (feed / f"slot-{k}.json").exists():
            continue
        avail = [c for c in pool if c["id"] not in posted]
        if not avail:
            posted, avail = set(), pool[:]
        s_av = [c for c in strong if c["id"] not in posted]
        h = random.choice(s_av if len(s_av) >= 5 and random.random() < 0.8 else avail)
        render(h, feed / f"slot-{k}.jpg")
        meta = {"caption": caption(h), "image_url": f"https://raw.githubusercontent.com/{repo}/feed/slot-{k}.jpg",
                "id": h["id"], "slot": k}
        (feed / f"slot-{k}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
        posted.add(h["id"])
        made += 1
    save_posted(posted)
    print(f"Slots {now}..{now + n - 1} ready ({made} new).")

def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--make-queue":
        return make_queue(int(sys.argv[2]))
    if os.environ.get("SLOTS"):
        return fill_slots(int(os.environ["SLOTS"]))
    dry = os.environ.get("DRY_RUN") == "1" or not os.environ.get("FB_PAGE_TOKEN")
    h, posted = pick_hadith()
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    img = render(h, OUT / f"hadith-{stamp}.jpg")
    msg = caption(h)
    print(msg, "\n\nImage:", img)
    if os.environ.get("FEED") == "1":
        # Publish the post for an external poster (Make.com) to pick up:
        # feed/post.json + feed/<image>.jpg, pushed to the "feed" branch by the workflow.
        feed = ROOT / "feed"
        feed.mkdir(exist_ok=True)
        for old in feed.glob("*"): old.unlink()
        name = img.name
        (feed / name).write_bytes(img.read_bytes())
        repo = os.environ.get("GITHUB_REPOSITORY", "OWNER/REPO")
        meta = {"caption": msg, "image_url": f"https://raw.githubusercontent.com/{repo}/feed/{name}",
                "id": h["id"], "created_utc": stamp}
        (feed / "post.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
        posted.add(h["id"])
        save_posted(posted)
        print("Feed updated:", meta["image_url"])
        return
    if dry:
        print("\n[DRY RUN] Not posted.")
        return
    res = post_to_facebook(img, msg)
    print("Posted:", res)
    posted.add(h["id"])
    save_posted(posted)


# ------------------------------------------------------------------ alternative styles
def _layout_text(img, h, top, bot, maxw, ink, accent, big=(64, 30), small=(46, 24), face="CormorantGaramond.ttf", lead_face="CormorantGaramond-Italic.ttf", qmark=True, gl=None, gd=None):
    hl = headline(h["text"])
    narrator, body = split_narrator(h["text"])
    if hl:
        lead, quote = hl
        draw_block(img, lead + ":", top, top + 50, maxw, ink, accent, [38], face=lead_face, wght=500)
        off = 60
        if qmark:
            gold_text(img, (W / 2, top + 125), "“", font("CormorantGaramond.ttf", 140, wght=700), gl, gd)
            off = 150
        draw_block(img, prep(quote), top + off, bot, maxw, ink, accent, range(big[0], big[1], -2), face=face, wght=600, lead=1.28)
    else:
        draw_block(img, prep(body), top, bot, maxw, ink, accent, range(small[0], small[1], -2), face=face, wght=500, lead=1.36)
    return narrator

def _footer(img, h, narrator, y, ink, gl, gd, divider=True):
    d = ImageDraw.Draw(img)
    short, detail, _ = reference(h)
    if narrator:
        d.text((W / 2, y), narrator.replace("Narrated ", "Narrated by "), font=font("CormorantGaramond-Italic.ttf", 32, wght=500), fill=ink + (200,), anchor="mm")
    if divider: ornament_divider(d, W / 2, y + 42, 90, gd + (230,))
    gold_text(img, (W / 2, y + 84), short.upper(), font("Cinzel.ttf", 34, wght=700), gl, gd)
    d = ImageDraw.Draw(img)
    d.text((W / 2, y + 122), detail, font=font("CormorantGaramond.ttf", 26, wght=500), fill=ink + (170,), anchor="mm")

def style_minimal(h, path):
    """Minimal luxe: flat deep colour, generous space, hairline gold rules."""
    bg, gl, gd, ink = random.choice([((14, 22, 38), (232, 204, 140), (170, 130, 66), (240, 236, 226)),
                                    ((20, 40, 34), (226, 202, 138), (160, 128, 62), (238, 240, 230)),
                                    ((30, 26, 24), (230, 196, 128), (160, 120, 56), (242, 236, 224))])
    img = radial_bg(tuple(min(255, c + 10) for c in bg), bg).convert("RGBA")
    d = ImageDraw.Draw(img)
    d.rectangle((60, 60, W - 60, H - 60), outline=gd + (160,), width=1)
    gold_text(img, (W / 2, 170), "حديث شريف", font("ArefRuqaa-Bold.ttf", 64), gl, gd, direction="rtl", language="ar")
    d = ImageDraw.Draw(img)
    d.line((W / 2 - 40, 230, W / 2 + 40, 230), fill=gl + (220,), width=2)
    narrator = _layout_text(img, h, 290, H - 330, W - 260, ink, gl, qmark=False, gl=gl, gd=gd)
    d = ImageDraw.Draw(img)
    d.line((W / 2 - 40, H - 300, W / 2 + 40, H - 300), fill=gl + (220,), width=2)
    _footer(img, h, narrator, H - 250, ink, gl, gd, divider=False)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=86, optimize=True, progressive=True); return path

def tile_band(img, x0, y0, x1, y1, gl, gd, bg):
    """Dense gold geometric band (mosaic border)."""
    d = ImageDraw.Draw(img)
    s = 60
    for gy in range(int(y0) - s, int(y1) + s, s):
        for gx in range(int(x0) - s, int(x1) + s, s):
            d.polygon(star(gx, gy, s * 0.52, 8, 0.62), outline=gl + (210,), width=2)
            d.regular_polygon((gx, gy, s * 0.17), 8, rotation=22.5, fill=gd + (230,))
            d.regular_polygon((gx + s / 2, gy + s / 2, s * 0.12), 4, rotation=45, fill=gl + (180,))

def style_mosaic(h, path):
    """Mosaic border: rich tiled frame around a calm centre panel."""
    bg, gl, gd, ink, panel = random.choice([((10, 46, 52), (238, 206, 130), (178, 132, 58), (246, 242, 230), (6, 30, 34)),
                                           ((44, 14, 26), (240, 208, 140), (180, 128, 64), (248, 240, 230), (28, 8, 16)),
                                           ((14, 20, 54), (236, 206, 136), (170, 128, 60), (244, 240, 230), (8, 12, 34))])
    img = Image.new("RGBA", (W, H), bg + (255,))
    tile_band(img, 0, 0, W, H, gl, gd, bg)
    m = 110
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((m, m + 12, W - m, H - m + 12), 26, fill=(0, 0, 0, 150))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(18)))
    pn = radial_bg(tuple(min(255, c + 22) for c in panel), panel).convert("RGBA")
    mask = Image.new("L", (W, H), 0); ImageDraw.Draw(mask).rounded_rectangle((m, m, W - m, H - m), 26, fill=255)
    img.paste(pn, (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((m, m, W - m, H - m), 26, outline=gl + (255,), width=4)
    d.rounded_rectangle((m + 14, m + 14, W - m - 14, H - m - 14), 18, outline=gd + (200,), width=1)
    gold_text(img, (W / 2, m + 95), "حديث شريف", font("ArefRuqaa-Bold.ttf", 72), gl, gd, direction="rtl", language="ar")
    d = ImageDraw.Draw(img); ornament_divider(d, W / 2, m + 158, 140, gl + (230,))
    narrator = _layout_text(img, h, m + 195, H - m - 200, W - 2 * m - 110, ink, gl, gl=gl, gd=gd)
    _footer(img, h, narrator, H - m - 170, ink, gl, gd)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=86, optimize=True, progressive=True); return path

def style_night(h, path):
    """Night sky: deep gradient, crescent moon, scattered stars, soft glow."""
    import numpy as np
    top, bottom = random.choice([((8, 14, 40), (30, 22, 66)), ((4, 22, 36), (12, 58, 70)), ((10, 10, 24), (44, 22, 56))])
    y = np.linspace(0, 1, H)[:, None, None]
    arr = np.array(top, "float32") + (np.array(bottom, "float32") - np.array(top, "float32")) * y
    arr = np.repeat(arr, W, axis=1) + np.random.default_rng().normal(0, 2.5, (H, W, 3))
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).convert("RGBA")
    gl, gd, ink = (246, 222, 160), (190, 146, 76), (244, 242, 236)
    stars = Image.new("RGBA", (W, H), (0, 0, 0, 0)); sd = ImageDraw.Draw(stars)
    rng = random.Random()
    for _ in range(170):
        x, yy, r = rng.uniform(0, W), rng.uniform(0, H * 0.62), rng.choice([1, 1, 1, 1.5, 2])
        if 120 < x < W - 120 and 140 < yy: continue          # keep the text area clean
        sd.ellipse((x - r, yy - r, x + r, yy + r), fill=(255, 255, 255, rng.randint(90, 230)))
    for _ in range(6):
        x, yy = rng.choice([rng.uniform(50, 110), rng.uniform(W - 110, W - 50)]), rng.uniform(60, H * 0.5)
        sd.polygon(star(x, yy, 9, 4, 0.25), fill=(255, 246, 220, 230))
    img.alpha_composite(stars)
    # crescent moon with glow
    cx, cy, R = W - 210, 200, 78
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((cx - R * 2.2, cy - R * 2.2, cx + R * 2.2, cy + R * 2.2), fill=gl + (60,))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(50)))
    moon = Image.new("L", (W, H), 0); md = ImageDraw.Draw(moon)
    md.ellipse((cx - R, cy - R, cx + R, cy + R), fill=255)
    md.ellipse((cx - R + 34, cy - R - 16, cx + R + 34, cy + R - 16), fill=0)
    mo = Image.new("RGBA", (W, H), gl + (255,)); mo.putalpha(moon); img.alpha_composite(mo)
    # mosque skyline silhouette at bottom
    sil = Image.new("RGBA", (W, H), (0, 0, 0, 0)); s = ImageDraw.Draw(sil)
    base = H - 90; col = (4, 6, 14, 235)
    s.rectangle((0, base, W, H), fill=col)
    s.ellipse((W / 2 - 150, base - 170, W / 2 + 150, base + 130), fill=col)
    s.polygon([(W / 2 - 6, base - 200), (W / 2 + 6, base - 200), (W / 2, base - 240)], fill=col)
    for mx in (W / 2 - 260, W / 2 + 260):
        s.rectangle((mx - 16, base - 300, mx + 16, base), fill=col)
        s.polygon([(mx - 22, base - 300), (mx + 22, base - 300), (mx, base - 360)], fill=col)
        s.rectangle((mx - 24, base - 220, mx + 24, base - 210), fill=col)
    for dx in (-420, -340, 340, 420):
        s.ellipse((W / 2 + dx - 50, base - 80, W / 2 + dx + 50, base + 20), fill=col)
    img.alpha_composite(sil)
    gold_text(img, (W / 2, 200), "حديث شريف", font("ArefRuqaa-Bold.ttf", 76), gl, gd, direction="rtl", language="ar")
    d = ImageDraw.Draw(img); ornament_divider(d, W / 2, 268, 140, gl + (220,))
    narrator = _layout_text(img, h, 310, H - 520, W - 220, ink, gl, gl=gl, gd=gd)
    _footer(img, h, narrator, H - 480, ink, gl, gd)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=86, optimize=True, progressive=True); return path

def style_paper(h, path):
    """Light parchment: warm paper, gold-foil corner ornaments, deep green ink."""
    import numpy as np
    base = np.array((246, 239, 224), "float32")
    arr = np.ones((H, W, 3), "float32") * base + np.random.default_rng().normal(0, 4, (H, W, 3))
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).filter(ImageFilter.GaussianBlur(0.6)).convert("RGBA")
    gl, gd, ink, acc = (196, 150, 70), (130, 90, 30), (22, 52, 44), (150, 108, 40)
    d = ImageDraw.Draw(img)
    d.rectangle((50, 50, W - 50, H - 50), outline=gd + (255,), width=2)
    d.rectangle((62, 62, W - 62, H - 62), outline=gl + (200,), width=1)
    for (cx, cy, sx, sy) in [(62, 62, 1, 1), (W - 62, 62, -1, 1), (62, H - 62, 1, -1), (W - 62, H - 62, -1, -1)]:
        for k in range(3):
            r = 70 + k * 26
            d.arc((cx - r, cy - r, cx + r, cy + r), *( (0, 90) if (sx, sy) == (1, 1) else (90, 180) if (sx, sy) == (-1, 1) else (270, 360) if (sx, sy) == (1, -1) else (180, 270)), fill=gl + (200 - k * 50,), width=2)
        d.polygon(star(cx + sx * 40, cy + sy * 40, 22, 8, 0.45), fill=gl + (255,))
    gold_text(img, (W / 2, 190), "حديث شريف", font("ArefRuqaa-Bold.ttf", 74), gl, gd, direction="rtl", language="ar")
    d = ImageDraw.Draw(img); ornament_divider(d, W / 2, 258, 150, gd + (230,))
    narrator = _layout_text(img, h, 300, H - 330, W - 260, ink, acc, gl=gl, gd=gd)
    _footer(img, h, narrator, H - 290, ink, gl, gd)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=86, optimize=True, progressive=True); return path

def style_split(h, path):
    """Modern split: bold coloured band with large Arabic, clean light area for text."""
    gl, gd = (236, 204, 132), (168, 124, 52)
    band, ink, acc = random.choice([((12, 58, 50), (28, 36, 34), (150, 108, 40)), ((26, 30, 70), (28, 30, 40), (150, 108, 40)), ((86, 26, 38), (40, 28, 28), (150, 104, 44))])
    import numpy as np
    arr = np.ones((H, W, 3), "float32") * np.array((250, 247, 240), "float32") + np.random.default_rng().normal(0, 2, (H, W, 3))
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).convert("RGBA")
    bh = 330
    top = radial_bg(tuple(min(255, c + 25) for c in band), band).crop((0, 0, W, bh)).convert("RGBA")
    img.paste(top, (0, 0))
    pat = girih_layer(gl, 40).crop((0, 0, W, bh)); img.alpha_composite(pat, (0, 0))
    d = ImageDraw.Draw(img)
    d.line((0, bh, W, bh), fill=gl + (255,), width=6)
    d.line((0, bh + 10, W, bh + 10), fill=gd + (255,), width=1)
    gold_text(img, (W / 2, 150), "حديث شريف", font("ArefRuqaa-Bold.ttf", 96), gl, gd, direction="rtl", language="ar")
    d = ImageDraw.Draw(img)
    d.regular_polygon((W / 2, bh + 3, 26), 4, rotation=45, fill=band + (255,), outline=gl + (255,), width=3)
    d.polygon(star(W / 2, bh + 3, 12, 8, 0.45), fill=gl + (255,))
    narrator = _layout_text(img, h, bh + 70, H - 260, W - 220, ink, acc, qmark=False, gl=gl, gd=gd)
    _footer(img, h, narrator, H - 220, ink, gl, gd)
    d = ImageDraw.Draw(img); d.rectangle((0, H - 18, W, H), fill=band + (255,))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=86, optimize=True, progressive=True); return path

STYLES = {"arch": render, "minimal": style_minimal, "mosaic": style_mosaic, "night": style_night,
          "paper": style_paper, "split": style_split}

# Active design (chosen: Mosaic). Change to any key in STYLES to switch.
render = STYLES[os.environ.get("POST_STYLE", "mosaic")]

if __name__ == "__main__":
    main()
