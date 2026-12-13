"""Images + text -> event (+ new cards / relics), via an OpenAI-compatible model."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from PIL import Image
from pydantic import BaseModel, Field, ValidationError

from .. import images as img
from ..config import settings
from ..models import (Card, CardUpgrade, Effect, Event, EventPage, ModProject,
                      PowerApply, Relic, RelicAction)
from ..validate import normalize_event
from . import prompts
from .client import AIError, chat_json, generate_image
from .mock import mock_result


# ---------------------------------------------------- AI-facing schema

class ArtSource(BaseModel):
    image_index: Optional[int] = None
    crop: Optional[list[float]] = None


class AIEvent(BaseModel):
    id: str
    title: dict[str, str]
    pages: list[EventPage]
    art_source: ArtSource = Field(default_factory=ArtSource)
    art_prompt: str = ""


class AICard(BaseModel):
    id: str
    title: dict[str, str]
    description: dict[str, str]
    cost: int = 1
    type: str = "Skill"
    rarity: str = "Uncommon"
    target: str = "Self"
    damage: int = 0
    block: int = 0
    draw: int = 0
    energy: int = 0
    powers: list[PowerApply] = Field(default_factory=list)
    exhaust: bool = False
    upgrade: CardUpgrade = Field(default_factory=CardUpgrade)
    art_source: ArtSource = Field(default_factory=ArtSource)
    art_prompt: str = ""


class AIRelic(BaseModel):
    id: str
    title: dict[str, str]
    description: dict[str, str]
    flavor: dict[str, str] = Field(default_factory=dict)
    rarity: str = "Event"
    trigger: str = "turn_start"
    first_turn_only: bool = False
    actions: list[RelicAction] = Field(default_factory=list)
    art_source: ArtSource = Field(default_factory=ArtSource)
    art_prompt: str = ""


class AIResult(BaseModel):
    event: AIEvent
    new_cards: list[AICard] = Field(default_factory=list)
    new_relics: list[AIRelic] = Field(default_factory=list)
    design_notes: str = ""


def result_schema() -> dict:
    return AIResult.model_json_schema()


# ------------------------------------------------------------ pipeline

def _image_parts(paths: list[Path]) -> list[dict]:
    parts: list[dict] = []
    for i, pth in enumerate(paths):
        parts.append({"type": "text", "text": f"Image #{i}:"})
        parts.append({"type": "image_url", "image_url": {"url": img.data_url(pth)}})
    return parts


async def _ask(p: ModProject, task_text: str, image_paths: list[Path]) -> AIResult:
    if settings.ai_mock:
        return AIResult.model_validate(mock_result(p, task_text, len(image_paths)))
    messages = [
        {"role": "system", "content": prompts.system_prompt(p)},
        {"role": "user", "content": [{"type": "text", "text": task_text}, *_image_parts(image_paths)]},
    ]
    raw = await chat_json(messages, result_schema(), "sts2_event")
    try:
        return AIResult.model_validate(raw)
    except ValidationError as e:
        # one repair round
        messages += [{"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)},
                     {"role": "user", "content": f"That JSON does not match the schema:\n{e}\nReturn the corrected full JSON only."}]
        raw = await chat_json(messages, result_schema(), "sts2_event", temperature=0.2)
        try:
            return AIResult.model_validate(raw)
        except ValidationError as e2:
            raise AIError(f"模型回傳的 JSON 不符合格式：{e2}") from e2


async def _make_art(kind: str, ent_id: str, src: ArtSource, prompt: str,
                    image_paths: list[Path], assets: Path, warnings: list[str]) -> tuple[str, dict | None]:
    """Create an asset for a card/relic/event. Returns (file name, art_source),
    art_source being {"image", "crop"} when it was cropped from an upload."""
    name = f"{kind}_{ent_id}.png"
    dst = assets / name
    # 1) explicit image generation if configured
    if kind in ("card", "relic") and prompt and image_api_ready():
        try:
            data = await generate_image(prompt)
            if data:
                stored = img.save_upload(data, assets)
                (assets / stored).replace(dst)
                return name, None
        except AIError as e:
            warnings.append(f"{ent_id} 的圖片生成失敗，改用使用者圖片：{e}")
    # 2) crop from the user's images
    idx = src.image_index
    if idx is None and image_paths:
        idx = 0
    if idx is not None and 0 <= idx < len(image_paths):
        im = Image.open(image_paths[idx]).convert("RGBA")
        img.crop_norm(im, src.crop).save(dst, "PNG")
        return name, {"image": image_paths[idx].name, "crop": src.crop}
    # 3) placeholder
    size = {"card": img.CARD_SIZE, "relic": (256, 256)}.get(kind, (800, 600))
    img.placeholder(dst, ent_id, size, ent_id)
    warnings.append(f"{ent_id} 沒有合適的圖，先用佔位圖")
    return name, None


def image_api_ready() -> bool:
    return settings.image_api != "none" and bool(settings.image_model)


def _unique(ent_id: str, taken: set[str]) -> str:
    if ent_id not in taken:
        return ent_id
    for suf in "BCDEFGHJKLMNPQRSTUVWXYZ":
        if f"{ent_id}{suf}" not in taken:
            return f"{ent_id}{suf}"
    raise AIError("id collision")


async def generate(p: ModProject, assets: Path, text: str, image_names: list[str],
                   modify_event_id: str | None = None) -> dict:
    """Run the model and merge its output into project `p` (in memory).
    Returns {event, cards, relics, notes, warnings}. Caller saves."""
    image_paths = [assets / n for n in image_names if (assets / n).exists()]
    mod = f"{p.manifest.name} ({p.manifest.id}), languages {p.languages}"
    existing = prompts.existing_summary(p)
    if modify_event_id:
        cur = p.find("event", modify_event_id)
        if cur is None:
            raise KeyError(modify_event_id)
        ref_ids = {e.ref for pg in cur.pages for o in pg.options for e in o.effects if e.ref}
        related = [c.model_dump(include={"id", "title", "description", "cost", "type", "damage", "block"})
                   for c in p.cards if c.id in ref_ids] + \
                  [r.model_dump(include={"id", "title", "description", "trigger", "actions"})
                   for r in p.relics if r.id in ref_ids]
        task = prompts.MODIFY_TASK.format(
            eid=cur.id, mod=mod, existing=existing,
            event_json=cur.model_dump_json(include={"id", "title", "pages"}, indent=1),
            related=json.dumps(related, ensure_ascii=False), text=text or "(no text; use the images)")
    else:
        task = prompts.CREATE_TASK.format(mod=mod, existing=existing, text=text or "(no text; use the images)")

    res = await _ask(p, task, image_paths)
    warnings: list[str] = []

    taken = {x.id for x in [*p.events, *p.cards, *p.relics]}
    renames: dict[str, str] = {}

    def own(kind_list, ent_id):  # existing managed entity of this mod with same id
        return next((x for x in kind_list if x.id == ent_id), None)

    # cards / relics first so the event can reference final ids
    out_cards: list[Card] = []
    for c in res.new_cards:
        card = Card.model_validate(c.model_dump(exclude={"art_source"}))
        existing_c = own(p.cards, card.id)
        if existing_c is not None and existing_c.managed and modify_event_id:
            card.art, card.art_source = existing_c.art, existing_c.art_source  # keep art; regenerate it separately
            p.cards[p.cards.index(existing_c)] = card
        else:
            new_id = _unique(card.id, taken)
            renames[card.id] = new_id
            card.id = new_id
            taken.add(new_id)
            p.cards.append(card)
        if not card.art:
            card.art, card.art_source = await _make_art("card", card.id, c.art_source, c.art_prompt, image_paths, assets, warnings)
        out_cards.append(card)

    out_relics: list[Relic] = []
    for r in res.new_relics:
        relic = Relic.model_validate(r.model_dump(exclude={"art_source"}))
        existing_r = own(p.relics, relic.id)
        if existing_r is not None and existing_r.managed and modify_event_id:
            relic.icon, relic.art_source = existing_r.icon, existing_r.art_source
            p.relics[p.relics.index(existing_r)] = relic
        else:
            new_id = _unique(relic.id, taken)
            renames[relic.id] = new_id
            relic.id = new_id
            taken.add(new_id)
            p.relics.append(relic)
        if not relic.icon:
            relic.icon, relic.art_source = await _make_art("relic", relic.id, r.art_source, r.art_prompt, image_paths, assets, warnings)
        out_relics.append(relic)

    ev = Event(id=res.event.id, title=res.event.title, pages=res.event.pages,
               art_prompt=res.event.art_prompt)
    for pg in ev.pages:
        for o in pg.options:
            for e in o.effects:
                if e.ref in renames:
                    e.ref = renames[e.ref]
                if e.type == "custom_code":  # never accept code from the model
                    e.type, e.code = "gain_gold", None
                    e.amount = e.amount or 0
                    warnings.append(f"已移除選項 {o.id} 裡模型寫的程式碼")
    ev = normalize_event(ev)

    if modify_event_id:
        cur = p.find("event", modify_event_id)
        ev.id = cur.id
        ev.portrait = cur.portrait
        ev.art_source = cur.art_source
        ev.art_prompt = ev.art_prompt or cur.art_prompt
        ev.acts = cur.acts
        ev.managed = True
        ev.loc_key = cur.loc_key
        if not cur.managed:
            warnings.append("這個事件原本是匯入的程式碼；用 AI 修改後會改成由編輯器產生程式碼（原檔不再使用）")
            if cur.source_file:
                from ..models import DeletedForeign
                p.deleted_foreign.append(DeletedForeign(kind="event", entry_id="__none__", source_file=cur.source_file))
            ev.source_file = None
        if image_paths:
            ev.portrait, ev.art_source = await _make_art("event", ev.id, res.event.art_source, "", image_paths, assets, warnings)
        p.events[p.events.index(cur)] = ev
    else:
        ev.id = _unique(ev.id, taken)
        if image_paths:
            ev.portrait, ev.art_source = await _make_art("event", ev.id, res.event.art_source, "", image_paths, assets, warnings)
        p.events.append(ev)

    return {"event": ev.model_dump(), "cards": [c.model_dump() for c in out_cards],
            "relics": [r.model_dump() for r in out_relics], "notes": res.design_notes,
            "warnings": warnings}
