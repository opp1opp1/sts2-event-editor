"""Regenerate the image of a card, relic or event.

mode "generate": call the image API (STS2_IMAGE_API) with a prompt.
mode "crop":     crop one of the uploaded images with a normalized box.
mode "asset":    point back to an existing asset (used for undo).
mode "auto":     "generate" when an image API is set up, else an error that
                 tells the caller to pick an upload and a crop.
Every result is saved under a new file name, so the previous image stays on
disk and can be restored with mode "asset".
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Optional

from PIL import Image

from .. import images as img
from ..models import Card, Event, ModProject, Relic
from .client import AIError, generate_image
from .generator import image_api_ready

FIELD = {"event": "portrait", "card": "art", "relic": "icon"}
STYLE = {
    "card": "Slay the Spire style card illustration, painterly, dramatic lighting, no text, no frame, 4:3 landscape. ",
    "relic": "Slay the Spire style relic icon, single object centered, painterly, plain transparent or dark background, no text. ",
    "event": "Slay the Spire style event illustration, painterly, moody, no text, landscape. ",
}
# card art is shown at 1000x760 (BaseLib portrait size multiples of 500x380)
ASPECT = {"card": 1000 / 760, "relic": 1.0, "event": None}


def default_prompt(kind: str, ent) -> str:
    title = next((v for k, v in (ent.title or {}).items() if k == "eng" and v), "") or \
        next(iter((ent.title or {}).values()), "") or ent.id
    desc = ""
    if kind == "event" and ent.pages:
        d = ent.pages[0].description or {}
        desc = d.get("eng") or next(iter(d.values()), "")
    elif kind != "event":
        d = ent.description or {}
        desc = d.get("eng") or next(iter(d.values()), "")
    return f"{title}. {desc}".strip()


def list_uploads(assets: Path) -> list[str]:
    return sorted(p.name for p in assets.glob("upload_*.png"))


async def regenerate(p: ModProject, kind: str, ent_id: str, assets: Path, mode: str = "auto",
                     prompt: Optional[str] = None, image: Optional[str] = None,
                     crop: Optional[list[float]] = None) -> dict:
    ent = p.find(kind, ent_id)
    if ent is None:
        raise KeyError(f"{kind} {ent_id} not found")
    field = FIELD[kind]
    previous = getattr(ent, field)
    if prompt is not None:
        ent.art_prompt = prompt.strip()
    if mode == "auto":
        mode = "generate" if image_api_ready() else "crop"
        if mode == "crop" and not image:
            raise ValueError("沒有設定生圖 API（STS2_IMAGE_API / STS2_IMAGE_MODEL）。請選一張上傳的圖片和裁切範圍。")
    new_name = f"{kind}_{ent.id}_{uuid.uuid4().hex[:6]}.png"
    dst = assets / new_name

    if mode == "generate":
        if not image_api_ready():
            raise ValueError("沒有設定生圖 API（STS2_IMAGE_API / STS2_IMAGE_MODEL），只能改用上傳圖片裁切。")
        text = ent.art_prompt or default_prompt(kind, ent)
        full = text if text.lower().startswith("slay the spire") else STYLE[kind] + text
        size = "1536x1024" if kind in ("card", "event") else "1024x1024"
        try:
            data = await generate_image(full, size=size)
        except AIError:
            if size != "1024x1024":   # some models only take square sizes
                data = await generate_image(full)
            else:
                raise
        if not data:
            raise AIError("生圖 API 沒有回傳圖片")
        stored = img.save_upload(data, assets)
        (assets / stored).replace(dst)
        if not ent.art_prompt:
            ent.art_prompt = text
        source = None
    elif mode == "crop":
        if not image or "/" in image or "\\" in image or not (assets / image).exists():
            raise ValueError("找不到要裁切的圖片。")
        box = None
        if crop:
            if len(crop) != 4:
                raise ValueError("crop 要是 [x0, y0, x1, y1]，數值 0 到 1。")
            x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in crop)
            if x1 - x0 < 0.02 or y1 - y0 < 0.02:
                raise ValueError("裁切範圍太小。")
            box = [x0, y0, x1, y1]
        im = Image.open(assets / image).convert("RGBA")
        img.crop_norm(im, box).save(dst, "PNG")
        source = {"image": image, "crop": box}
    elif mode == "asset":
        if not image or "/" in image or "\\" in image or not (assets / image).exists():
            raise ValueError("找不到這張圖。")
        new_name, source = image, ent.art_source
    else:
        raise ValueError(f"unknown mode {mode!r}")

    setattr(ent, field, new_name)
    ent.art_source = source
    return {"kind": kind, "id": ent.id, "field": field, "asset": new_name,
            "previous": previous, "mode": mode, "art_prompt": ent.art_prompt}
