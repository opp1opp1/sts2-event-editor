"""Image pipeline: user uploads -> game-sized assets.

Sizes used (from public modding docs):
  relic small icon / outline 85x85, relic big icon 256x256
  card art: "a multiple of 500x380" -> we emit 1000x760
  event portrait: size not documented; we keep aspect and cap at 1200 px.
"""
from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

CARD_SIZE = (1000, 760)
RELIC_BIG = 256
RELIC_SMALL = 85
EVENT_MAX = 1200


def save_upload(data: bytes, assets: Path, suffix_hint: str = "") -> str:
    """Store an uploaded image as PNG, return its asset file name."""
    img = Image.open(io.BytesIO(data))
    img.load()
    h = hashlib.sha1(data).hexdigest()[:12]
    name = f"upload_{h}.png"
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.save(assets / name, "PNG")
    return name


def data_url(path: Path, max_side: int = 1024) -> str:
    """Downscaled JPEG data URL for sending to a vision model."""
    img = Image.open(path)
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def crop_norm(img: Image.Image, box: list[float] | None) -> Image.Image:
    """Crop by a normalized box [x0, y0, x1, y1] in 0..1."""
    if not box or len(box) != 4:
        return img
    w, h = img.size
    x0, y0, x1, y1 = (max(0.0, min(1.0, float(v))) for v in box)
    if x1 - x0 < 0.05 or y1 - y0 < 0.05:
        return img
    return img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))


def make_card_art(src: Path, dst: Path, box: list[float] | None = None) -> None:
    img = crop_norm(Image.open(src).convert("RGBA"), box)
    ImageOps.fit(img, CARD_SIZE, Image.LANCZOS).save(dst, "PNG")


def make_event_portrait(src: Path, dst: Path) -> None:
    img = Image.open(src).convert("RGBA")
    img.thumbnail((EVENT_MAX, EVENT_MAX), Image.LANCZOS)
    img.save(dst, "PNG")


def _has_alpha(img: Image.Image) -> bool:
    if img.mode != "RGBA":
        return False
    lo, _hi = img.getchannel("A").getextrema()
    return lo < 250


def make_relic_icons(src: Path, big: Path, small: Path, outline: Path,
                     box: list[float] | None = None) -> None:
    img = crop_norm(Image.open(src).convert("RGBA"), box)
    img = ImageOps.fit(img, (RELIC_BIG, RELIC_BIG), Image.LANCZOS)
    if not _has_alpha(img):
        # photo-like source: cut a soft circle so it reads as an icon
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).ellipse((8, 8, RELIC_BIG - 8, RELIC_BIG - 8), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(1.5))
        img.putalpha(mask)
    img.save(big, "PNG")
    s = img.resize((RELIC_SMALL, RELIC_SMALL), Image.LANCZOS)
    s.save(small, "PNG")
    # outline: white silhouette slightly larger than the icon
    a = s.getchannel("A").point(lambda v: 255 if v > 40 else 0).filter(ImageFilter.MaxFilter(5))
    o = Image.new("RGBA", s.size, (255, 255, 255, 0))
    o.putalpha(a)
    o.save(outline, "PNG")


def placeholder(dst: Path, text: str, size: tuple[int, int], hue_seed: str) -> None:
    h = int(hashlib.md5(hue_seed.encode()).hexdigest()[:6], 16)
    c1 = ((h >> 16) & 0xFF, (h >> 8) & 0xFF, h & 0xFF)
    c2 = tuple(max(0, v - 90) for v in c1)
    img = Image.new("RGBA", size)
    d = ImageDraw.Draw(img)
    for y in range(size[1]):
        t = y / max(1, size[1] - 1)
        d.line([(0, y), (size[0], y)], fill=tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3)) + (255,))
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", max(12, size[1] // 4))
    except OSError:
        font = ImageFont.load_default()
    label = (text or "?")[:2].upper()
    bb = d.textbbox((0, 0), label, font=font)
    d.text(((size[0] - (bb[2] - bb[0])) / 2, (size[1] - (bb[3] - bb[1])) / 2), label,
           fill=(255, 255, 255, 230), font=font)
    img.save(dst, "PNG")


def decode_data_url(s: str) -> bytes:
    if s.startswith("data:"):
        s = s.split(",", 1)[1]
    return base64.b64decode(s)
