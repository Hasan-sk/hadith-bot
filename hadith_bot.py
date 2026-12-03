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
    h = random.choice(pool)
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

# ------------------------------------------------------------------ image
def font(name, size, wght=None):
    f = ImageFont.truetype(str(FONTS / name), size)
    if wght:
        try: f.set_variation_by_axes([wght])
        except Exception: pass
    return f

def gradient(top, bottom):
    img = Image.new("RGB", (W, H), top)
    px = ImageDraw.Draw(img)
    for y in range(H):
        t = y / (H - 1)
        px.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    return img

def star(cx, cy, r, n=8, inner=0.414):
    pts = []
    for i in range(2 * n):
        rr = r if i % 2 == 0 else r * inner
        a = math.pi * i / n - math.pi / 2
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return pts

def pattern_layer(accent, alpha):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    s = 120
    col = accent + (alpha,)
    for gy in range(-1, H // s + 2):
        for gx in range(-1, W // s + 2):
            cx, cy = gx * s + (s // 2 if gy % 2 else 0), gy * s
            d.polygon(star(cx, cy, s * 0.42), outline=col, width=2)
            d.regular_polygon((cx, cy, s * 0.17), 8, rotation=22.5, outline=col, width=1)
    return layer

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

def wrap(draw, words, f, maxw):
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=f) <= maxw:
            cur = trial
        else:
            if cur: lines.append(cur)
            cur = w
    if cur: lines.append(cur)
    return lines

def render(h, path):
    top, bottom, accent, ink = random.choice(PALETTES)
    light = sum(top) > 450
    img = gradient(top, bottom).convert("RGBA")
    img = Image.alpha_composite(img, pattern_layer(accent, 22 if not light else 30))

    # soft vignette panel behind the text
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle((90, 230, W - 90, H - 200), radius=36,
                         fill=(bottom + (170,)) if not light else (255, 252, 244, 200))
    img = Image.alpha_composite(img, panel.filter(ImageFilter.GaussianBlur(2)))

    d = ImageDraw.Draw(img)
    # double ornamental frame
    d.rectangle((40, 40, W - 40, H - 40), outline=accent + (255,), width=3)
    d.rectangle((54, 54, W - 54, H - 54), outline=accent + (140,), width=1)
    for cx, cy in [(40, 40), (W - 40, 40), (40, H - 40), (W - 40, H - 40)]:
        d.polygon(star(cx, cy, 22), fill=accent + (255,))

    # header: Arabic label + rule
    ar = font("Amiri-Regular.ttf", 64)
    d.text((W / 2, 140), "حديث شريف", font=ar, fill=accent + (255,), anchor="mm",
           direction="rtl", language="ar")
    d.line((W / 2 - 180, 200, W / 2 - 30, 200), fill=accent + (200,), width=2)
    d.line((W / 2 + 30, 200, W / 2 + 180, 200), fill=accent + (200,), width=2)
    d.polygon(star(W / 2, 200, 12), fill=accent + (255,))

    narrator, body = split_narrator(h["text"])
    body = re.sub(r"\s*\((?:See|Fath|Ref|i\.e\. see)[^)]*\)", "", body)   # translator notes
    body = re.sub(r"\s*\(ﷺ\)\s*", " ﷺ ", body).replace(" .", ".")
    body = re.sub(r'(^|[\s(])"\s*', "\\1\u201C", body).replace('"', "\u201D")  # curly quotes
    body = re.sub(r"\s+", " ", body).strip()

    # auto-fit body text; the honorific ﷺ is drawn in the Arabic font
    box_w, box_top, box_bot = W - 260, 300, H - 330
    for size in range(54, 25, -2):
        f = font("Lora.ttf", size, wght=500)
        fa = font("Amiri-Regular.ttf", int(size * 1.05))
        lh = int(size * 1.5)
        lines = wrap_tokens(d, body.split(), f, fa, box_w)
        if lh * len(lines) <= box_bot - box_top:
            break
    y = box_top + ((box_bot - box_top) - lh * len(lines)) / 2
    space = d.textlength(" ", font=f)
    for ln in lines:
        widths = [tok_w(d, t, f, fa) for t in ln]
        x = (W - (sum(widths) + space * (len(ln) - 1))) / 2
        for t, w in zip(ln, widths):
            d.text((x, y + lh / 2), t, font=fa if "ﷺ" in t else f,
                   fill=(accent if "ﷺ" in t else ink) + (255,), anchor="lm")
            x += w + space
        y += lh

    # narrator + reference
    short, detail, _ = reference(h)
    if narrator:
        d.text((W / 2, H - 290), narrator, font=font("Lora.ttf", 28, wght=400),
               fill=ink + (200,), anchor="mm")
    d.line((W / 2 - 60, H - 252, W / 2 + 60, H - 252), fill=accent + (220,), width=2)
    d.text((W / 2, H - 222), short.upper(), font=font("Cinzel.ttf", 34, wght=700),
           fill=accent + (255,), anchor="mm")
    d.text((W / 2, H - 182), detail, font=font("Lora.ttf", 24), fill=ink + (190,), anchor="mm")

    OUT.mkdir(exist_ok=True)
    img.convert("RGB").save(path, "JPEG", quality=92)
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

def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--make-queue":
        return make_queue(int(sys.argv[2]))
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

if __name__ == "__main__":
    main()
