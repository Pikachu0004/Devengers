"""
Dynamic Open Graph (WhatsApp / Telegram / LinkedIn / X) Preview Service.

Generates crisp 1200x630 PNG preview cards on demand (with in-memory TTL cache)
for DevCircle Polls and Posts, plus minimal OG-meta HTML redirect pages for:
  - /poll/<id>  -> branded poll card preview -> /devcircle?tab=polls&poll=<id>
  - /post/<id>  -> branded post card preview -> /devcircle?post=<id>
  - /u/<id>     -> user's real profile photo -> /profile?u=<id>
"""

import html as _html
import io
import json
import re
import textwrap
import time

SITE_ORIGIN = "https://www.devengers.org"
DEFAULT_OG_IMAGE = f"{SITE_ORIGIN}/og-image.jpg"

_OG_CACHE = {}
_OG_CACHE_TTL = 1800  # 30 minutes


def _cache_get(key):
    item = _OG_CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if (time.time() - ts) > _OG_CACHE_TTL:
        _OG_CACHE.pop(key, None)
        return None
    return val


def _cache_set(key, val):
    if len(_OG_CACHE) > 120:
        _OG_CACHE.clear()
    _OG_CACHE[key] = (time.time(), val)


def _abs_image_url(raw_url: str, fallback: str = DEFAULT_OG_IMAGE) -> str:
    u = str(raw_url or "").strip()
    if not u or u.startswith("data:"):
        return fallback
    if u.startswith("https://") or u.startswith("http://"):
        return u
    return f"{SITE_ORIGIN}/{u.lstrip('/')}"


def _clean_text(s: str, max_len: int = 200) -> str:
    t = re.sub(r"<[^>]+>", " ", str(s or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return (t[: max_len - 1] + "…") if len(t) > max_len else t


def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def render_poll_og_png(poll: dict) -> bytes:
    """Renders a 1200x630 PNG preview card for a DevCircle Poll."""
    pid = str(poll.get("id") or "")
    cached = _cache_get(f"poll_png:{pid}:{poll.get('total_votes', 0)}")
    if cached:
        return cached

    from PIL import Image, ImageDraw
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), "#0B0B10")
    draw = ImageDraw.Draw(img)

    # Subtle grid background
    for x in range(0, W, 48):
        draw.line([(x, 0), (x, H)], fill="#16161F", width=1)
    for y in range(0, H, 48):
        draw.line([(0, y), (W, y)], fill="#16161F", width=1)

    # Brutal offset card
    draw.rounded_rectangle([58, 52, W - 46, H - 40], radius=34, fill="#000000")
    draw.rounded_rectangle([46, 40, W - 58, H - 52], radius=34, fill="#FFFFFF", outline="#000000", width=5)

    # Top accent strip
    draw.rounded_rectangle([84, 76, 338, 122], radius=22, fill="#CDFF29", outline="#000000", width=3)
    f_badge = _load_font(20, bold=True)
    f_brand = _load_font(28, bold=True)
    f_title = _load_font(42, bold=True)
    f_opt = _load_font(24, bold=True)
    f_meta = _load_font(22, bold=False)

    draw.text((108, 87), "DEVCIRCLE POLL", fill="#000000", font=f_badge)
    draw.text((W - 265, 82), "DEVENGERS", fill="#7B42F6", font=f_brand)

    # Question (wrapped up to 3 lines)
    q_text = _clean_text(poll.get("question") or "Vote on this DevCircle poll!", 140)
    lines = textwrap.wrap(q_text, width=38)[:3]
    y = 148
    for line in lines:
        draw.text((86, y), line, fill="#0F172A", font=f_title)
        y += 52

    # Options preview (up to 4)
    opts = poll.get("options") or []
    if isinstance(opts, str):
        try:
            opts = json.loads(opts)
        except Exception:
            opts = []
    total = max(0, int(poll.get("total_votes") or 0))
    opt_y = max(y + 18, 290)
    pastels = ["#BDE6FF", "#DCD0FF", "#C4F1BE", "#FFE58F"]
    for idx, opt in enumerate(opts[:4]):
        label = _clean_text((opt.get("label") if isinstance(opt, dict) else str(opt)) or "", 44)
        votes = int(opt.get("votes") or 0) if isinstance(opt, dict) else 0
        pct = int(round((votes / total) * 100)) if total > 0 else 0
        bar_w = int(((W - 172) * max(pct, 6)) / 100) if total > 0 else 0

        draw.rounded_rectangle([86, opt_y, W - 98, opt_y + 46], radius=14, fill="#F8FAFC", outline="#000000", width=3)
        if bar_w > 18:
            draw.rounded_rectangle([88, opt_y + 2, 88 + min(bar_w, W - 188), opt_y + 44], radius=12, fill=pastels[idx % len(pastels)])
        draw.text((106, opt_y + 10), label, fill="#0F172A", font=f_opt)
        draw.text((W - 170, opt_y + 10), f"{pct}%", fill="#0F172A", font=f_opt)
        opt_y += 58

    # Footer
    author = _clean_text(poll.get("author_name") or "Devengers Member", 36)
    draw.text((86, H - 104), f"By {author}  •  {total} vote{'s' if total != 1 else ''}", fill="#475569", font=f_meta)
    draw.rounded_rectangle([W - 320, H - 114, W - 96, H - 70], radius=18, fill="#7B42F6", outline="#000000", width=3)
    draw.text((W - 292, H - 103), "VOTE NOW →", fill="#FFFFFF", font=f_badge)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    out = buf.getvalue()
    _cache_set(f"poll_png:{pid}:{poll.get('total_votes', 0)}", out)
    return out


def render_post_og_png(post: dict) -> bytes:
    """Renders a 1200x630 PNG preview card for a DevCircle Post."""
    pid = str(post.get("id") or "")
    cached = _cache_get(f"post_png:{pid}:{post.get('helpful_count', 0)}:{post.get('reply_count', 0)}")
    if cached:
        return cached

    from PIL import Image, ImageDraw
    W, H = 1200, 630
    img = Image.new("RGB", (W, H), "#0B0B10")
    draw = ImageDraw.Draw(img)

    for x in range(0, W, 48):
        draw.line([(x, 0), (x, H)], fill="#16161F", width=1)
    for y in range(0, H, 48):
        draw.line([(0, y), (W, y)], fill="#16161F", width=1)

    draw.rounded_rectangle([58, 52, W - 46, H - 40], radius=34, fill="#000000")
    draw.rounded_rectangle([46, 40, W - 58, H - 52], radius=34, fill="#FFFFFF", outline="#000000", width=5)

    draw.rounded_rectangle([84, 76, 338, 122], radius=22, fill="#DCD0FF", outline="#000000", width=3)
    f_badge = _load_font(20, bold=True)
    f_brand = _load_font(28, bold=True)
    f_author = _load_font(30, bold=True)
    f_body = _load_font(34, bold=False)
    f_meta = _load_font(22, bold=True)

    draw.text((108, 87), "DEVCIRCLE POST", fill="#000000", font=f_badge)
    draw.text((W - 265, 82), "DEVENGERS", fill="#7B42F6", font=f_brand)

    author = _clean_text(post.get("author_name") or "Developer", 40)
    college = _clean_text(post.get("author_college") or post.get("college") or "Devengers Community", 55)
    draw.text((86, 150), author, fill="#0F172A", font=f_author)
    draw.text((86, 190), college, fill="#64748B", font=_load_font(22, bold=False))

    raw_body = str(post.get("body") or post.get("title") or "").replace("**", "")
    body_text = _clean_text(raw_body, 220)
    lines = textwrap.wrap(body_text, width=44)[:5]
    y = 248
    for line in lines:
        draw.text((86, y), line, fill="#1E293B", font=f_body)
        y += 46

    likes = int(post.get("helpful_count") or 0)
    replies = int(post.get("reply_count") or 0)
    views = max(1, int(post.get("views_count") or 1))
    draw.text((86, H - 104), f"{likes} Likes  •  {replies} Comments  •  {views} Views", fill="#475569", font=f_meta)
    draw.rounded_rectangle([W - 320, H - 114, W - 96, H - 70], radius=18, fill="#CDFF29", outline="#000000", width=3)
    draw.text((W - 294, H - 103), "READ POST →", fill="#000000", font=f_badge)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    out = buf.getvalue()
    _cache_set(f"post_png:{pid}:{post.get('helpful_count', 0)}:{post.get('reply_count', 0)}", out)
    return out


def build_og_redirect_html(title: str, description: str, image_url: str, canonical_url: str, redirect_to: str, og_type: str = "website") -> str:
    """Minimal HTML served to WhatsApp/LinkedIn/X bots with full OG tags + instant redirect for humans."""
    et = _html.escape(title, quote=True)
    ed = _html.escape(_clean_text(description, 200), quote=True)
    ei = _html.escape(_abs_image_url(image_url), quote=True)
    ec = _html.escape(canonical_url, quote=True)
    er = _html.escape(redirect_to, quote=True)
    js_redir = json.dumps(redirect_to).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{et}</title>
<meta name="description" content="{ed}">
<link rel="canonical" href="{ec}">
<meta property="og:type" content="{_html.escape(og_type, quote=True)}">
<meta property="og:site_name" content="Devengers">
<meta property="og:title" content="{et}">
<meta property="og:description" content="{ed}">
<meta property="og:image" content="{ei}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:url" content="{ec}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{et}">
<meta name="twitter:description" content="{ed}">
<meta name="twitter:image" content="{ei}">
<meta http-equiv="refresh" content="0;url={er}">
</head>
<body style="font-family:system-ui,sans-serif;background:#0b0b10;color:#fff;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;text-align:center;">
<p>Opening <a href="{er}" style="color:#CDFF29;">{et}</a>…</p>
<script>window.location.replace({js_redir});</script>
</body>
</html>"""
