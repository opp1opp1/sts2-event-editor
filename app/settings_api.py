"""AI settings page: read and change the models, reasoning level, endpoints and
keys from the browser. Saving writes .env (comments kept) and takes effect at
once, because every setting is read from the environment when it is used.

API keys are write-only: the API says whether one is set, never what it is."""
from __future__ import annotations

import os
import re
import time
from typing import Optional
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import envfile
from .ai import client as aic
from .config import FROM_SYSTEM, REASONING_LEVELS, settings

router = APIRouter(prefix="/api/settings", tags=["settings"])

# field name in the API -> environment variable
FIELDS = {
    "base_url": "STS2_AI_BASE_URL",
    "model": "STS2_AI_MODEL",
    "reasoning": "STS2_AI_REASONING",
    "repair_model": "STS2_REPAIR_MODEL",
    "repair_reasoning": "STS2_REPAIR_REASONING",
    "image_api": "STS2_IMAGE_API",
    "image_model": "STS2_IMAGE_MODEL",
    "image_base_url": "STS2_IMAGE_BASE_URL",
}
SECRETS = {"api_key": "STS2_AI_API_KEY", "image_api_key": "STS2_IMAGE_API_KEY"}
IMAGE_APIS = ("none", "openai_images", "openrouter_chat")


def _raw(var: str) -> str:
    return os.environ.get(var, "")


def current() -> dict:
    """What the page shows: raw values as saved (empty = use the default) plus
    the values actually in effect."""
    out = {f: _raw(v) for f, v in FIELDS.items()}
    out.update({
        "api_key_set": bool(settings.ai_api_key),
        "image_api_key_set": bool(_raw("STS2_IMAGE_API_KEY")),
        "effective": {
            "base_url": settings.ai_base_url, "model": settings.ai_model,
            "reasoning": settings.ai_reasoning, "repair_model": settings.repair_model,
            "repair_reasoning": settings.repair_reasoning, "image_api": settings.image_api,
            "image_model": settings.image_model, "image_base_url": settings.image_base_url,
            "image_key_set": bool(settings.image_api_key), "mock": settings.ai_mock,
        },
        "reasoning_levels": list(REASONING_LEVELS),
        "image_apis": list(IMAGE_APIS),
        # set outside .env (system environment): .env changes apply now but
        # the system value comes back after a restart
        "system_overrides": sorted(f for f, v in {**FIELDS, **SECRETS}.items() if v in FROM_SYSTEM),
        "env_file": str(envfile.ENV),
    })
    return out


def _guard(request: Request) -> None:
    """Writes come only from this editor's own page (or a client holding the
    API token): JSON body, local Host, and same-origin if the browser says."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "要用 application/json")
    if settings.api_token:
        return  # the auth middleware already checked the token
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(403, "只接受本機（127.0.0.1 / localhost）來的設定變更；要從別台電腦改，請設 STS2_EDITOR_TOKEN")
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc.lower() != (request.headers.get("host") or "").lower():
        raise HTTPException(403, "不接受其他網站送來的設定變更")


class AISettings(BaseModel):
    base_url: Optional[str] = Field(None, description="OpenAI-compatible endpoint, or 'mock'. Empty = OpenRouter")
    model: Optional[str] = Field(None, description="text + vision model")
    reasoning: Optional[str] = Field(None, description="default | off | low | medium | high")
    repair_model: Optional[str] = Field(None, description="model for mod repair; empty = same as model")
    repair_reasoning: Optional[str] = Field(None, description="reasoning for mod repair; empty = low")
    image_api: Optional[str] = Field(None, description="none | openai_images | openrouter_chat")
    image_model: Optional[str] = None
    image_base_url: Optional[str] = Field(None, description="empty = same as base_url")
    api_key: Optional[str] = Field(None, description="write-only; null or omitted = keep")
    image_api_key: Optional[str] = Field(None, description="write-only; empty = same as api_key")
    clear: list[str] = Field(default_factory=list, description="secret fields to erase: api_key, image_api_key")


def _check(field: str, v: str) -> str:
    v = v.strip()
    if field in ("reasoning", "repair_reasoning"):
        if v and v not in REASONING_LEVELS:
            raise HTTPException(422, f"{field} 只能是 {', '.join(REASONING_LEVELS)}")
    elif field == "image_api":
        if v and v not in IMAGE_APIS:
            raise HTTPException(422, f"image_api 只能是 {', '.join(IMAGE_APIS)}")
    elif field in ("base_url", "image_base_url"):
        if v and v != "mock" and not re.match(r"https?://[^\s]+$", v):
            raise HTTPException(422, f"{field} 要是 http(s):// 開頭的網址" + ("，或 mock" if field == "base_url" else ""))
        v = v.rstrip("/")
    elif field in SECRETS:
        if re.search(r"\s", v):
            raise HTTPException(422, "金鑰不能有空白或換行")
    else:  # model names
        if len(v) > 200 or re.search(r"\s", v):
            raise HTTPException(422, f"{field} 的模型名稱不能有空白")
    return v


def _check_usable(values: dict[str, str]) -> None:
    """Refuse models that can't answer chat/completions before they are saved:
    ':batch' variants always, others when the cached /models list says so."""
    img_api = values.get("STS2_IMAGE_API", settings.image_api)
    img_base = (values.get("STS2_IMAGE_BASE_URL", "") or values.get("STS2_AI_BASE_URL", "")
                or settings.image_base_url).rstrip("/")
    ai_base = (values.get("STS2_AI_BASE_URL", "") or settings.ai_base_url).rstrip("/")
    for var, label, base, what in (("STS2_AI_MODEL", "文字＋看圖模型", ai_base, "text"),
                                   ("STS2_REPAIR_MODEL", "修復用模型", ai_base, "text"),
                                   ("STS2_IMAGE_MODEL", "生圖模型", img_base, "image")):
        mid = values.get(var, "")
        if not mid:
            continue
        if mid.endswith(":batch"):
            raise HTTPException(422, f"{label} {mid} 是批次專用的版本（要排隊、非同步回傳），不能用在即時對話；請改用 {aic.base_model(mid)}")
        if what == "image" and img_api != "openrouter_chat":
            continue  # /images endpoints aren't listed in /models
        hit = _MODELS.get(base)
        m = next((x for x in hit[1] if x["id"] == mid), None) if hit else None
        reason = m and m.get("not_for_image" if what == "image" else "not_for_text")
        if reason:
            raise HTTPException(422, f"{label} {mid}：{reason}")


@router.get("/ai")
def get_ai() -> dict:
    """Current AI settings. Keys come back only as api_key_set / image_api_key_set."""
    return current()


@router.put("/ai")
def put_ai(body: AISettings, request: Request) -> dict:
    """Change AI settings. Only fields that are sent change; they are written to
    .env (comments and other lines kept) and apply immediately, no restart."""
    _guard(request)
    data = body.model_dump(exclude_unset=True)
    values: dict[str, str] = {}
    for f, var in FIELDS.items():
        if data.get(f) is not None:
            values[var] = _check(f, data[f])
    for f, var in SECRETS.items():
        if f in body.clear:
            values[var] = ""
        elif data.get(f):  # empty or null keeps the saved key
            values[var] = _check(f, data[f])
    _check_usable(values)
    bad = [c for c in body.clear if c not in SECRETS]
    if bad:
        raise HTTPException(422, f"clear 只能放 {', '.join(SECRETS)}")
    if values:
        try:
            envfile.update(values)
        except (OSError, ValueError) as e:
            raise HTTPException(500, f"寫入 .env 失敗：{e}") from None
    res = current()
    res["saved"] = sorted(k for k in list(FIELDS) + list(SECRETS) if (FIELDS.get(k) or SECRETS.get(k)) in values)
    return res


# ------------------------------------------------------------- models

_MODELS: dict[str, tuple[float, list[dict]]] = {}
CACHE_SECONDS = 600


def _per_million(x) -> Optional[float]:
    try:
        return round(float(x) * 1_000_000, 4)
    except (TypeError, ValueError):
        return None


def unusable(mid: str, out_flag, what: str) -> Optional[str]:
    if mid.endswith(":batch"):
        return f"批次專用版本，不能即時對話；請改用 {aic.base_model(mid)}"
    if out_flag is False:
        return "這個模型不會輸出文字（例如只做嵌入或只出圖），不能用在這裡" if what == "text" \
            else "這個模型不會輸出圖片，不能用來生圖"
    return None


def parse_models(data) -> list[dict]:
    """OpenRouter's /models has modalities, supported parameters and prices;
    other endpoints usually give only ids (those flags are then None = unknown)."""
    items = data.get("data", data) if isinstance(data, dict) else data
    out = []
    for m in items if isinstance(items, list) else []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        arch = m.get("architecture") or {}
        ins, outs = arch.get("input_modalities"), arch.get("output_modalities")
        params = m.get("supported_parameters")
        price = m.get("pricing") or {}
        mid = str(m["id"])
        text_out = ("text" in outs) if isinstance(outs, list) else None
        image_out = ("image" in outs) if isinstance(outs, list) else None
        batch = mid.endswith(":batch")
        out.append({
            "id": mid,
            "name": str(m.get("name") or m["id"]),
            "context": m.get("context_length"),
            "image_in": ("image" in ins) if isinstance(ins, list) else None,
            "image_out": image_out,
            "text_out": text_out,
            "batch": batch,
            # why it can't be picked for a field (None = usable); chat/completions only
            "not_for_text": unusable(mid, text_out, "text"),
            "not_for_image": unusable(mid, image_out, "image"),
            "reasoning": ("reasoning" in params or "include_reasoning" in params) if isinstance(params, list) else None,
            "price_in": _per_million(price.get("prompt")),
            "price_out": _per_million(price.get("completion")),
        })
    out.sort(key=lambda m: m["id"].lower())
    return out


async def fetch_models(base_url: str, key: str, refresh: bool = False) -> list[dict]:
    if base_url == "mock":
        return [{"id": "mock", "name": "離線示範模式", "context": None, "image_in": True, "image_out": False,
                 "text_out": True, "reasoning": False, "price_in": 0, "price_out": 0}]
    hit = _MODELS.get(base_url)
    if hit and not refresh and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=30) as cx:
            r = await cx.get(f"{base_url}/models", headers=aic._headers(key))
    except httpx.HTTPError as e:
        raise HTTPException(502, f"連不到 {base_url}/models：{e}") from None
    if r.status_code != 200:
        raise HTTPException(502, f"{base_url}/models 回應 {r.status_code}：{aic._preview(r.text, 300)}")
    try:
        models = parse_models(r.json())
    except ValueError:
        raise HTTPException(502, f"{base_url}/models 回傳的不是 JSON") from None
    _MODELS[base_url] = (time.time(), models)
    return models


@router.get("/models")
async def list_models(target: str = "ai", q: str = "", kind: str = "", refresh: bool = False,
                      include_unusable: bool = False) -> dict:
    """Models the endpoint offers. target=ai uses the text endpoint, target=image
    the image endpoint. q filters by id or name; kind = vision | image | reasoning |
    no_reasoning narrows the list (models with unknown flags are kept). Models that
    can't work through chat/completions for that target (':batch' variants,
    embedding-only, no image output for target=image) are left out unless
    include_unusable=true; `hidden` counts them."""
    if target == "image":
        base, key = settings.image_base_url, settings.image_api_key
    else:
        base, key = settings.ai_base_url, settings.ai_api_key
    models = await fetch_models(base, key, refresh)
    why = "not_for_image" if target == "image" else "not_for_text"
    hidden = sum(1 for m in models if m.get(why))
    if not include_unusable:
        models = [m for m in models if not m.get(why)]
    words = q.lower().split()
    flag = {"vision": ("image_in", True), "image": ("image_out", True),
            "reasoning": ("reasoning", True), "no_reasoning": ("reasoning", False)}.get(kind)
    sel = [m for m in models
           if all(w in (m["id"] + " " + m["name"]).lower() for w in words)
           and (not flag or m[flag[0]] in (flag[1], None))]
    return {"base_url": base, "total": len(models), "count": len(sel), "hidden": hidden, "models": sel}


class TestReq(BaseModel):
    target: str = Field("ai", description="ai | repair")


@router.post("/test")
async def test_ai(body: TestReq, request: Request) -> dict:
    """Send one tiny request with the saved settings to see that the endpoint,
    key and model work (costs a few tokens)."""
    _guard(request)
    if settings.ai_mock:
        return {"ok": True, "model": "mock", "message": "離線示範模式，不會連線"}
    repair = body.target == "repair"
    model = settings.repair_model if repair else settings.ai_model
    if not model:
        raise HTTPException(422, "還沒選模型")
    t = time.time()
    try:
        r = await aic.chat_json(
            [{"role": "user", "content": 'Reply with exactly this JSON and nothing else: {"ok": true}'}],
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            "ping", temperature=0, timeout=60, max_tokens=512, model=model,
            reasoning=settings.repair_reasoning if repair else None)
    except aic.AIError as e:
        return {"ok": False, "model": model, "message": str(e)}
    return {"ok": bool(r.get("ok")), "model": model, "seconds": round(time.time() - t, 1),
            "message": "連線成功" if r.get("ok") else f"有回應但內容不對：{aic._preview(str(r), 200)}"}
