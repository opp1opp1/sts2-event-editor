"""OpenAI-compatible chat client (OpenRouter, OpenAI, vLLM, LM Studio,
Ollama's /v1, etc.). Uses structured JSON output when the endpoint supports
it and falls back gracefully when it doesn't."""
from __future__ import annotations

import base64
import json
import re

import httpx

from ..config import settings


class AIError(RuntimeError):
    pass


def _headers(key: str) -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    # OpenRouter attribution headers (optional, harmless elsewhere)
    h["X-Title"] = "StS2 Event Editor"
    return h


def extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise AIError("模型沒有回傳 JSON")
    return json.loads(text[start:end + 1])


async def chat_json(messages: list[dict], schema: dict, schema_name: str = "result",
                    temperature: float = 0.8, timeout: float = 180) -> dict:
    if not settings.ai_model:
        raise AIError("尚未設定 STS2_AI_MODEL（例如在 .env 設定 OpenRouter 上支援看圖的模型）")
    url = f"{settings.ai_base_url}/chat/completions"
    body = {"model": settings.ai_model, "messages": messages, "temperature": temperature}
    attempts = [
        {"response_format": {"type": "json_schema",
                             "json_schema": {"name": schema_name, "schema": schema, "strict": False}}},
        {"response_format": {"type": "json_object"}},
        {},
    ]
    last = ""
    async with httpx.AsyncClient(timeout=timeout) as cx:
        for extra in attempts:
            resp = await cx.post(url, headers=_headers(settings.ai_api_key), json={**body, **extra})
            if resp.status_code == 400 and extra:
                last = resp.text[:500]
                continue  # endpoint doesn't support this response_format
            if resp.status_code >= 400:
                raise AIError(f"AI 端點回應 {resp.status_code}：{resp.text[:500]}")
            data = resp.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as e:
                raise AIError(f"AI 回應格式不明：{str(data)[:300]}") from e
            if isinstance(content, list):  # some providers return parts
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            return extract_json(content or "")
    raise AIError(f"AI 端點拒絕了所有請求格式：{last}")


async def generate_image(prompt: str, size: str = "1024x1024") -> bytes | None:
    """Optional art generation. Returns PNG/JPEG bytes or None if disabled."""
    mode = settings.image_api
    if mode == "none" or not settings.image_model:
        return None
    async with httpx.AsyncClient(timeout=240) as cx:
        if mode == "openai_images":
            r = await cx.post(f"{settings.image_base_url}/images/generations",
                              headers=_headers(settings.image_api_key),
                              json={"model": settings.image_model, "prompt": prompt, "size": size,
                                    "n": 1, "response_format": "b64_json"})
            if r.status_code >= 400:
                raise AIError(f"圖片生成失敗 {r.status_code}：{r.text[:300]}")
            d = r.json()["data"][0]
            if d.get("b64_json"):
                return base64.b64decode(d["b64_json"])
            if d.get("url"):
                return (await cx.get(d["url"])).content
            return None
        if mode == "openrouter_chat":
            # Image-only models (e.g. Seedream, Flux) reject ["image","text"]; retry with ["image"].
            r = None
            for mods in (["image", "text"], ["image"]):
                r = await cx.post(f"{settings.image_base_url}/chat/completions",
                                  headers=_headers(settings.image_api_key),
                                  json={"model": settings.image_model, "modalities": mods,
                                        "messages": [{"role": "user", "content": prompt}]})
                if r.status_code < 400:
                    break
            if r.status_code >= 400:
                raise AIError(f"圖片生成失敗 {r.status_code}：{r.text[:300]}")
            msg = r.json()["choices"][0]["message"]
            urls = [(im.get("image_url") or {}).get("url", "") for im in msg.get("images") or []]
            if isinstance(msg.get("content"), list):
                urls += [(p.get("image_url") or {}).get("url", "") for p in msg["content"]
                         if isinstance(p, dict) and p.get("type") == "image_url"]
            for u in urls:
                if u.startswith("data:"):
                    return base64.b64decode(u.split(",", 1)[1])
                if u.startswith("http"):
                    return (await cx.get(u)).content
            raise AIError("模型回應裡沒有圖片，請確認這個模型支援輸出圖片")
    raise AIError(f"未知的 STS2_IMAGE_API：{mode}（只能填 none、openai_images 或 openrouter_chat）")
