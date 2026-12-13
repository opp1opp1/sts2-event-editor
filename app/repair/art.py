"""Pictures inside someone else's mod pck: list, preview, replace, repack.

Godot exports a picture as `foo.png.import` (a small text remap) plus
`res://.godot/imported/foo.png-<hash>.ctex` (one file per GPU variant, e.g.
`.s3tc.ctex`). The .ctex layout follows Godot 4.5's
editor/import/resource_importer_texture.cpp (_save_ctex / save_to_ctex_format)
and scene/resources/compressed_texture.cpp (load_image_from_file):

    "GST2", u32 version(1), u32 width, u32 height, u32 flags, u32 mipmap limit,
    3 x u32 reserved,
    u32 data format (0 image, 1 PNG, 2 WebP, 3 Basis), u16 w, u16 h,
    u32 mipmap count, u32 Image::Format,
    PNG/WebP: per level u32 size + data (PNG data starts with Godot's "PNG ").
    image:    raw bytes of every level.

A replacement is always written lossless (PNG, RGBA8) at the picture's
original size, to every variant path. Godot's loader accepts that for any
import mode. Nothing here touches the mod's own files: the workspace keeps a
backup of the mod, and the new pck goes into the workspace until it is
installed as a local copy.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import re
import struct
import time
from pathlib import Path
from typing import Optional

from PIL import Image

from ..importers import pck as pckmod
from . import workspace

DATA_IMAGE, DATA_PNG, DATA_WEBP, DATA_BASIS = 0, 1, 2, 3
FMT_RGBA8 = 5
BIT_HAS_MIPMAPS = 1 << 23
RAW_EXT = (".png", ".jpg", ".jpeg", ".webp")
# Image::Format -> (PIL raw mode, bytes per pixel) for uncompressed previews
RAW_FORMATS = {0: ("L", 1), 1: ("LA", 2), 2: ("L", 1), 4: ("RGB", 3), 5: ("RGBA", 4)}
# Image::Format -> Pillow "bcn" decoder number (S3TC / RGTC / BPTC)
BCN_FORMATS = {17: 1, 18: 2, 19: 3, 20: 4, 21: 5, 22: 7}
FORMAT_NAMES = {0: "L8", 1: "LA8", 2: "R8", 3: "RG8", 4: "RGB8", 5: "RGBA8", 17: "DXT1", 18: "DXT3", 19: "DXT5",
                20: "RGTC_R", 21: "RGTC_RG", 22: "BPTC_RGBA", 23: "BPTC_RGBF", 24: "BPTC_RGBFU", 25: "ETC",
                26: "ETC2_R11", 30: "ETC2_RGB8", 31: "ETC2_RGBA8", 33: "ETC2_RA_AS_RG", 34: "DXT5_RA_AS_RG",
                35: "ASTC_4x4", 37: "ASTC_8x8"}
DATA_NAMES = {DATA_IMAGE: "GPU 格式", DATA_PNG: "無損 PNG", DATA_WEBP: "WebP", DATA_BASIS: "Basis Universal"}
FITS = ("cover", "contain", "stretch")
IMPORT_PATH_RE = re.compile(r'^path(?:\.(\w+))?\s*=\s*"([^"]+)"', re.M)
IMPORTER_RE = re.compile(r'^importer\s*=\s*"([^"]+)"', re.M)
CTEX_HASH_RE = re.compile(r"-[0-9a-f]{32}(?:\.\w+)?\.ctex$")


class ArtError(RuntimeError):
    pass


# ---------------------------------------------------------------- ctex

def ctex_info(b: bytes) -> dict:
    if len(b) < 52 or b[:4] != b"GST2":
        raise ArtError("不是 Godot 的 CompressedTexture2D（.ctex）")
    ver, w, h, flags, mip_limit = struct.unpack_from("<IIIIi", b, 4)
    data_format, dw, dh, mips, fmt = struct.unpack_from("<IHHII", b, 36)
    return {"version": ver, "width": w, "height": h, "flags": flags, "mipmap_limit": mip_limit,
            "data_format": data_format, "data_width": dw, "data_height": dh, "mipmaps": mips, "format": fmt,
            "format_name": FORMAT_NAMES.get(fmt, str(fmt)), "data_name": DATA_NAMES.get(data_format, str(data_format))}


def ctex_decode(b: bytes) -> Optional[Image.Image]:
    """The first (largest) level as a PIL image, or None if we can't decode it."""
    info = ctex_info(b)
    o = 52
    df, dw, dh, fmt = info["data_format"], info["data_width"], info["data_height"], info["format"]
    try:
        if df in (DATA_PNG, DATA_WEBP):
            size = struct.unpack_from("<I", b, o)[0]
            data = b[o + 4:o + 4 + size]
            if df == DATA_PNG and data[:4] == b"PNG ":
                data = data[4:]
            img = Image.open(io.BytesIO(data))
            img.load()
            return img
        if df == DATA_IMAGE:
            data = b[o:]
            if fmt in RAW_FORMATS:
                mode, bpp = RAW_FORMATS[fmt]
                return Image.frombytes(mode, (dw, dh), data[:dw * dh * bpp])
            if fmt in BCN_FORMATS:
                n = BCN_FORMATS[fmt]
                bw, bh = (dw + 3) // 4 * 4, (dh + 3) // 4 * 4
                block = 8 if n in (1, 4) else 16
                need = (bw // 4) * (bh // 4) * block
                mode = "L" if n == 4 else ("RGB" if n == 5 else "RGBA")
                img = Image.frombytes(mode, (bw, bh), data[:need], "bcn", n)
                return img.crop((0, 0, dw, dh))
    except Exception:  # noqa: BLE001 - a preview is optional
        return None
    return None


def _mip_chain(img: Image.Image) -> list[Image.Image]:
    """Godot's mip sizes: halve (floor) until 1x1."""
    out = [img]
    w, h = img.size
    while w > 1 or h > 1:
        w, h = max(w >> 1, 1), max(h >> 1, 1)
        out.append(img.resize((w, h), Image.LANCZOS))
    return out


def godot_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return b"PNG " + buf.getvalue()


def ctex_encode(img: Image.Image, like: Optional[dict] = None) -> bytes:
    """A lossless (PNG) .ctex. `like` = ctex_info of the file it replaces:
    keeps its size, flags and mipmap limit; adds mipmaps if it had them."""
    img = img.convert("RGBA")
    w, h = (like["width"], like["height"]) if like else img.size
    if img.size != (w, h):
        img = img.resize((w, h), Image.LANCZOS)
    flags = like["flags"] if like else 0
    mip_limit = like["mipmap_limit"] if like else -1
    levels = _mip_chain(img) if flags & BIT_HAS_MIPMAPS else [img]
    out = [b"GST2", struct.pack("<IIIIi", 1, w, h, flags, mip_limit), b"\0" * 12,
           struct.pack("<IHHII", DATA_PNG, w, h, len(levels) - 1, FMT_RGBA8)]
    for lv in levels:
        data = godot_png(lv)
        out.append(struct.pack("<I", len(data)) + data)
    return b"".join(out)


# ------------------------------------------------------------ in a pck

def _source_name(ctex: str) -> str:
    base = ctex.rsplit("/", 1)[-1]
    return CTEX_HASH_RE.sub("", base) or base


# Listing a pck decodes one variant of every texture (to know which can be
# previewed), so it is cached per pck file (path + mtime + size): in memory,
# and on disk in the workspace's cache/ when a cache folder is given.
_LIST_CACHE: dict[tuple, list[dict]] = {}
_LOCK = threading.Lock()
LIST_CACHE_VER = 1


def pck_stamp(pck_path: Path) -> str:
    """Changes whenever the pck file does."""
    s = pck_path.stat()
    return f"{s.st_mtime_ns:x}{s.st_size:x}"


def list_images(pck_path: Path, cache_dir: Optional[Path] = None) -> list[dict]:
    """Every picture in the pck (cached; see _list_images). Returns fresh dicts."""
    stamp = pck_stamp(pck_path)
    key = (str(pck_path.resolve()), stamp)
    with _LOCK:
        hit = _LIST_CACHE.get(key)
    disk = cache_dir / f"images-{LIST_CACHE_VER}-{stamp}.json" if cache_dir else None
    if hit is None and disk and disk.is_file():
        try:
            hit = json.loads(disk.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            hit = None
    if hit is None:
        hit = _list_images(pck_path)
        if disk:
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                for old in cache_dir.glob("images-*.json"):
                    old.unlink(missing_ok=True)
                _atomic_write(disk, json.dumps(hit, ensure_ascii=False).encode("utf-8"))
            except OSError:
                pass
    with _LOCK:
        if len(_LIST_CACHE) > 32:
            _LIST_CACHE.clear()
        _LIST_CACHE[key] = hit
    return [dict(x, targets=list(x["targets"])) for x in hit]


def _atomic_write(p: Path, data: bytes) -> None:
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, p)


def _list_images(pck_path: Path) -> list[dict]:
    """Every picture in the pck: imported textures (via their .import remap),
    stray .ctex files, and raw image files kept as they are."""
    pack = pckmod.read_pack(pck_path)
    files = pack.by_name()
    out, used = [], set()
    for name, e in files.items():
        if not name.endswith(".import"):
            continue
        text = pckmod.read_file(pck_path, e).decode("utf-8", "replace")
        imp = IMPORTER_RE.search(text)
        if imp and imp.group(1) not in ("texture", "2d_array_texture") and "ctex" not in text:
            continue
        paths = [p for _v, p in IMPORT_PATH_RE.findall(text) if p.endswith(".ctex")]
        paths = [p if p.startswith("res://") else "res://" + p for p in paths]
        present = [p for p in paths if p in files]
        if not present:
            continue
        used.update(present)
        out.append({"id": name[:-len(".import")], "kind": "texture", "targets": present})
    for name in files:
        if name.endswith(".ctex") and name not in used and "/.godot/imported/" in name:
            out.append({"id": name, "kind": "texture", "targets": [name], "label": _source_name(name)})
    for name in files:
        if name.lower().endswith(RAW_EXT) and name + ".import" not in files:
            out.append({"id": name, "kind": "raw", "targets": [name]})
    for it in out:
        it.setdefault("label", it["id"].rsplit("/", 1)[-1])
        it["folder"] = it["id"].rsplit("/", 1)[0].replace("res://", "") if "/" in it["id"] else ""
        _describe(pck_path, files, it)
    out.sort(key=lambda x: (x["folder"], x["label"].lower()))
    return out


def _describe(pck_path: Path, files: dict, it: dict) -> None:
    first = pckmod.read_file(pck_path, files[it["targets"][0]])
    it["width"] = it["height"] = 0
    it["previewable"] = False
    if it["kind"] == "raw":
        try:
            with Image.open(io.BytesIO(first)) as im:
                it["width"], it["height"] = im.size
                it["previewable"] = True
                it["format"] = (im.format or "").upper()
        except Exception:  # noqa: BLE001
            it["format"] = "?"
        return
    try:
        info = ctex_info(first)
    except ArtError as e:
        it["format"] = str(e)
        return
    it["width"], it["height"] = info["width"], info["height"]
    it["format"] = info["data_name"] + ("" if info["data_format"] != DATA_IMAGE else f"（{info['format_name']}）")
    best = None
    for t in it["targets"]:   # some variant may be decodable even if the first isn't
        data = first if t == it["targets"][0] else pckmod.read_file(pck_path, files[t])
        try:
            if ctex_decode(data) is not None:
                best = t
                break
        except ArtError:
            continue
    it["previewable"] = best is not None
    it["preview_from"] = best or ""


def decode_item(pck_path: Path, item: dict) -> Optional[Image.Image]:
    files = pckmod.read_pack(pck_path).by_name()
    if item["kind"] == "raw":
        im = Image.open(io.BytesIO(pckmod.read_file(pck_path, files[item["targets"][0]])))
        im.load()
        return im
    src = item.get("preview_from") or item["targets"][0]
    return ctex_decode(pckmod.read_file(pck_path, files[src]))


def fit_image(img: Image.Image, size: tuple[int, int], fit: str = "cover") -> Image.Image:
    img = img.convert("RGBA")
    w, h = size
    if fit == "stretch" or img.size == (w, h):
        return img.resize((w, h), Image.LANCZOS)
    sx, sy = w / img.width, h / img.height
    if fit == "contain":
        s = min(sx, sy)
        nw, nh = max(1, round(img.width * s)), max(1, round(img.height * s))
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        canvas.paste(img.resize((nw, nh), Image.LANCZOS), ((w - nw) // 2, (h - nh) // 2))
        return canvas
    s = max(sx, sy)   # cover: fill, crop the middle
    nw, nh = max(w, round(img.width * s)), max(h, round(img.height * s))
    big = img.resize((nw, nh), Image.LANCZOS)
    x, y = (nw - w) // 2, (nh - h) // 2
    return big.crop((x, y, x + w, y + h))


def encode_for(pck_path: Path, item: dict, img: Image.Image) -> dict[str, bytes]:
    """New bytes for every pck file behind one picture."""
    files = pckmod.read_pack(pck_path).by_name()
    out: dict[str, bytes] = {}
    for t in item["targets"]:
        old = pckmod.read_file(pck_path, files[t])
        if item["kind"] == "raw":
            buf = io.BytesIO()
            fmt = {"JPG": "JPEG"}.get(item.get("format", "PNG"), item.get("format") or "PNG")
            pic = img.convert("RGB") if fmt == "JPEG" else img
            pic.save(buf, fmt if fmt in ("PNG", "JPEG", "WEBP") else "PNG")
            out[t] = buf.getvalue()
        else:
            out[t] = ctex_encode(img, ctex_info(old))
    return out


# ----------------------------------------------------------- workspace

def ws_pck(d: Path, st: dict) -> Optional[Path]:
    pck = (st.get("mod") or {}).get("pck")
    if not pck:
        return None
    p = d / "original" / Path(pck).name
    return p if p.is_file() else None


def art_dir(d: Path) -> Path:
    return d / "art"


def cache_dir(d: Path) -> Path:
    return d / "cache"


def thumb_version(d: Path, st: dict, item_id: str) -> str:
    """Goes into preview URLs so the browser can keep a thumbnail until the
    picture (the mod's pck or the replacement) changes."""
    pck = ws_pck(d, st)
    c = (st.get("art") or {}).get(item_id)
    rep = f"r{int(c.get('updated', 0) * 1000):x}" if c and (d / c["file"]).is_file() else ""
    return (pck_stamp(pck) if pck else "nopck") + rep


def _key(item_id: str) -> str:
    return hashlib.sha1(item_id.encode("utf-8")).hexdigest()[:16]


def ws_images(d: Path, st: dict) -> dict:
    pck = ws_pck(d, st)
    if not pck:
        return {"pck": "", "images": [], "message": "這個模組沒有 pck，沒有圖片可以換。"}
    try:
        items = list_images(pck, cache_dir(d))
    except pckmod.PckError as e:
        return {"pck": pck.name, "images": [], "message": f"讀不了這個 pck：{e}"}
    changed = st.get("art") or {}
    for it in items:
        it["key"] = _key(it["id"])
        c = changed.get(it["id"])
        it["replaced"] = bool(c and (d / c["file"]).is_file())
        if it["replaced"]:
            it["replaced_at"] = c.get("updated", 0)
        it["v"] = thumb_version(d, st, it["id"])
    return {"pck": pck.name, "images": items, "message": ""}


def find_item(d: Path, st: dict, item_id: str) -> tuple[Path, dict]:
    pck = ws_pck(d, st)
    if not pck:
        raise ArtError("這個模組沒有 pck")
    for it in list_images(pck, cache_dir(d)):
        if it["id"] == item_id:
            return pck, it
    raise ArtError(f"pck 裡沒有 {item_id}")


def preview(d: Path, st: dict, item_id: str, which: str = "current", max_side: int = 0) -> Optional[tuple[bytes, str]]:
    """(bytes, media type) of one picture. Thumbnails (max_side > 0) are WebP
    and kept in the workspace's cache/thumbs until the picture changes; the
    full-size view stays PNG."""
    which = "original" if which == "original" else "current"
    max_side = max(16, min(int(max_side), 1024)) if max_side and max_side > 0 else 0
    if not max_side:
        png = preview_png(d, st, item_id, which, 0)
        return (png, "image/png") if png is not None else None
    tdir = cache_dir(d) / "thumbs"
    v = thumb_version(d, st, item_id) if which == "current" else (pck_stamp(ws_pck(d, st)) if ws_pck(d, st) else "nopck")
    stem = f"{_key(item_id)}-{which}-{max_side}"
    f = tdir / f"{stem}-{v}.webp"
    if f.is_file():
        return f.read_bytes(), "image/webp"
    img = _preview_image(d, st, item_id, which, max_side)
    if img is None:
        return None
    buf = io.BytesIO()
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.save(buf, "WEBP", quality=88, method=4)
    data = buf.getvalue()
    try:
        tdir.mkdir(parents=True, exist_ok=True)
        for old in tdir.glob(stem + "-*.webp"):
            old.unlink(missing_ok=True)
        _atomic_write(f, data)
    except OSError:
        pass
    return data, "image/webp"


def preview_png(d: Path, st: dict, item_id: str, which: str = "current", max_side: int = 0) -> Optional[bytes]:
    img = _preview_image(d, st, item_id, which, max_side)
    if img is None:
        return None
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _preview_image(d: Path, st: dict, item_id: str, which: str, max_side: int) -> Optional[Image.Image]:
    pck, it = find_item(d, st, item_id)
    img = None
    c = (st.get("art") or {}).get(item_id)
    if which != "original" and c and (d / c["file"]).is_file():
        img = Image.open(d / c["file"])
        img.load()
    if img is None:
        img = decode_item(pck, it)
    if img is None:
        return None
    if max_side and max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side))
    return img


def replace_image(d: Path, st: dict, item_id: str, data: bytes, fit: str = "cover") -> dict:
    if fit not in FITS:
        raise ArtError(f"fit 要是 {', '.join(FITS)}")
    pck, it = find_item(d, st, item_id)
    try:
        src = Image.open(io.BytesIO(data))
        src.load()
    except Exception as e:  # noqa: BLE001
        raise ArtError(f"看不懂這張圖：{e}") from None
    w, h = it["width"], it["height"]
    if not (w and h):
        raise ArtError("不知道原圖的尺寸，沒辦法替換")
    img = fit_image(src, (w, h), fit)
    encode_for(pck, it, img)   # fail now, not at install time
    art_dir(d).mkdir(parents=True, exist_ok=True)
    rel = f"art/{_key(item_id)}.png"
    img.save(d / rel, "PNG")
    st.setdefault("art", {})[item_id] = {"file": rel, "updated": time.time(), "fit": fit,
                                         "size": [w, h], "upload_size": list(src.size)}
    st["updated"] = time.time()
    workspace.save_state(d, st)
    return {"id": item_id, "width": w, "height": h, "fit": fit}


def reset_image(d: Path, st: dict, item_id: str) -> dict:
    c = (st.get("art") or {}).pop(item_id, None)
    if c:
        (d / c["file"]).unlink(missing_ok=True)
        workspace.save_state(d, st)
    return {"id": item_id, "reset": bool(c)}


def build_pck(d: Path, st: dict) -> Optional[Path]:
    """The mod's pck with the replaced pictures and edited text, in the workspace;
    None if nothing in the pck changed."""
    from . import contents   # late import: contents imports workspace and this module
    changed = {k: v for k, v in (st.get("art") or {}).items() if (d / v["file"]).is_file()}
    texts = {p: kv for p, kv in (st.get("text") or {}).items() if kv}
    if not changed and not texts:
        return None
    pck = ws_pck(d, st)
    if not pck:
        raise ArtError("改過圖或文字，但找不到原本的 pck 備份")
    repl: dict[str, bytes] = {}
    if changed:
        items = {it["id"]: it for it in list_images(pck, cache_dir(d))}
        missing = []
        for item_id, c in changed.items():
            it = items.get(item_id)
            if not it:
                missing.append(item_id)
                continue
            img = Image.open(d / c["file"])
            img.load()
            repl.update(encode_for(pck, it, img))
        if missing:
            raise ArtError("pck 裡已經沒有這些圖（模組可能更新過）：" + "、".join(missing))
    try:
        repl.update(contents.text_replacements(d, st, pck))
    except (contents.ContentError, ValueError) as e:
        raise ArtError(str(e)) from e
    out = d / "out_art" / pck.name
    pckmod.write_pack(pck, out, repl)
    return out


def summary(st: dict) -> str:
    n = len(st.get("art") or {})
    t = sum(len(v) for v in (st.get("text") or {}).values())
    return "、".join(x for x in (f"換了 {n} 張圖" if n else "", f"改了 {t} 段文字" if t else "") if x)
