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
    """The first JSON object in the reply: fenced ```json blocks first, then any {...}."""
    text = (text or "").strip()
    if not text:
        raise AIError("模型沒有回傳 JSON（回覆是空的）")
    candidates = [m.group(1) for m in re.finditer(r"```(?:json|JSON)?\s*(.*?)```", text, re.S)] + [text]
    dec = json.JSONDecoder()
    last_err = None
    for c in candidates:
        for m in re.finditer(r"\{", c):
            try:
                obj, _ = dec.raw_decode(c[m.start():])
            except json.JSONDecodeError as e:
                last_err = e
                continue
            if isinstance(obj, dict):
                return obj
    if "{" not in text:
        raise AIError("模型沒有回傳 JSON")
    raise AIError(f"模型回傳的 JSON 不完整或有語法錯誤（{last_err}）")


def _preview(s: str, n: int = 400) -> str:
    s = (s or "").strip().replace("\r", "")
    return s if len(s) <= n else s[:n] + f"…（共 {len(s)} 字）"


def _content(data: dict) -> tuple[str, str]:
    """(content, finish_reason) of an OpenAI-style response, or AIError."""
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        raise AIError("AI 端點回報錯誤：" + _preview(err.get("message", str(err)) if isinstance(err, dict) else str(err)))
    try:
        ch = data["choices"][0]
        msg = ch.get("message") or {}
    except (KeyError, IndexError, TypeError, AttributeError) as e:
        raise AIError(f"AI 回應格式不明：{_preview(str(data), 300)}") from e
    content = msg.get("content")
    if isinstance(content, list):  # some providers return parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or "", str(ch.get("finish_reason") or "")


def base_model(model: str) -> str:
    """OpenRouter variant suffixes: ':batch' is for the asynchronous batch API only."""
    return re.sub(r":batch$", "", model or "")


def explain_http(status: int, text: str, model: str) -> str:
    """Turn an endpoint error into what to do about it, followed by the raw reply."""
    t = (text or "").lower()
    if (model or "").endswith(":batch") or "cannot be used with the chat/completions endpoint" in t:
        why = (f"{model} 是批次專用的版本（要排隊、非同步回傳），不能用在即時對話；"
               f"請在 AI 設定改選 {base_model(model) or '不帶 :batch 的同名模型'}")
    elif "no endpoints found" in t and "image" in t:
        why = f"{model} 不支援圖片輸入；生成時有附圖就要選標著「看圖」的模型"
    elif "no endpoints found" in t and ("data policy" in t or "privacy" in t):
        why = "OpenRouter 帳號的隱私設定擋掉了這個模型的所有供應商，要到 OpenRouter 的隱私設定開放，或換模型"
    elif "no endpoints found" in t or "not a valid model" in t or "model not found" in t or status == 404:
        why = f"端點找不到 {model}，可能名稱打錯、模型已下架，或它不支援這種請求；請在 AI 設定從清單重新選"
    elif status == 401:
        why = "金鑰不對或已失效，請在 AI 設定重新填 API 金鑰"
    elif status == 402:
        why = "帳號額度不足，要先儲值，或換免費模型"
    elif status == 429:
        why = "請求太頻繁或模型暫時滿載，等一下再試，或換模型"
    elif status >= 500:
        why = "AI 服務那邊出錯，通常等一下再試就好"
    else:
        why = ""
    raw = f"AI 端點回應 HTTP {status}：{_preview(text, 500)}"
    return f"{why}。（{raw}）" if why else raw


def reasoning_fields(level: str, base_url: str) -> dict:
    """Request fields that set how hard a reasoning model thinks. "default" sends
    nothing. OpenRouter takes {"reasoning": {...}}, OpenAI takes reasoning_effort;
    other endpoints get the OpenRouter form, and if they reject it the request is
    sent again without it."""
    if level in ("", "default"):
        return {}
    host = httpx.URL(base_url).host if base_url.startswith("http") else ""
    if host.endswith("api.openai.com"):
        return {"reasoning_effort": "minimal" if level == "off" else level}
    if level == "off":
        return {"reasoning": {"enabled": False}}
    return {"reasoning": {"effort": level}}


_LOWER = {"default": "low", "high": "low", "medium": "low", "low": "off"}


async def chat_json(messages: list[dict], schema: dict, schema_name: str = "result",
                    temperature: float = 0.8, timeout: float = 180, max_tokens: int | None = None,
                    model: str | None = None, reasoning: str | None = None, hint: str = "") -> dict:
    """Ask for a JSON object. Tries json_schema, then json_object, then plain text.
    If the reply is cut off (finish_reason=length) it asks again with more room;
    if it is not valid JSON it asks once more with the parse error. Errors say
    what the model actually sent back."""
    model = model or settings.ai_model
    if not model:
        raise AIError("尚未設定 STS2_AI_MODEL（例如在 .env 設定 OpenRouter 上支援看圖的模型）")
    if model.endswith(":batch"):
        raise AIError(explain_http(404, "", model).split("。（")[0])
    url = f"{settings.ai_base_url}/chat/completions"
    level = reasoning if reasoning is not None else settings.ai_reasoning
    use_reasoning = True       # turned off if the endpoint rejects the field
    tried_levels = [level]
    formats = [
        {"response_format": {"type": "json_schema",
                             "json_schema": {"name": schema_name, "schema": schema, "strict": False}}},
        {"response_format": {"type": "json_object"}},
        {},
    ]
    msgs = list(messages)
    tokens = max_tokens
    last = ""
    grew = fixed = False
    async with httpx.AsyncClient(timeout=timeout) as cx:
        fi = 0
        while fi < len(formats):
            extra = dict(formats[fi])
            rfields = reasoning_fields(level, settings.ai_base_url) if use_reasoning else {}
            body = {"model": model, "messages": msgs, "temperature": temperature, **extra, **rfields}
            if tokens:
                body["max_tokens"] = tokens
            try:
                resp = await cx.post(url, headers=_headers(settings.ai_api_key), json=body)
            except httpx.TimeoutException:
                raise AIError(f"AI 端點超過 {int(timeout)} 秒沒有回應（模型 {model}）") from None
            except httpx.HTTPError as e:
                raise AIError(f"連不到 AI 端點 {settings.ai_base_url}：{e}") from None
            if resp.status_code in (400, 422) and rfields:
                if level == "off":     # this model can't stop reasoning: ask for little instead
                    level = "low"
                    tried_levels.append("low（無法關閉）")
                else:
                    use_reasoning = False  # endpoint/model doesn't take the reasoning field
                continue
            if resp.status_code in (400, 422) and tokens and "max_tokens" in resp.text.lower():
                tokens = None          # endpoint rejects this max_tokens: let it choose
                continue
            if resp.status_code in (400, 422) and extra:
                last = resp.text[:500]
                fi += 1
                continue  # endpoint doesn't support this response_format
            if resp.status_code >= 400:
                raise AIError(explain_http(resp.status_code, resp.text, model))
            try:
                data = resp.json()
            except ValueError:
                raise AIError(f"AI 端點回了不是 JSON 的內容（HTTP {resp.status_code}）：{_preview(resp.text)}") from None
            content, finish = _content(data)
            try:
                return extract_json(content)
            except (AIError, ValueError) as e:
                err = e
            if finish == "length" and not content.strip() and use_reasoning and level in _LOWER:
                level = _LOWER[level]  # all output went to thinking: think less and ask again
                tried_levels.append(level)
                continue
            if finish == "length" and not grew:
                grew = True            # cut off: same request with more room
                tokens = max(tokens or 4096, 8192) * 2
                continue
            if not fixed and content.strip():
                fixed = True           # one retry that shows the model its own broken reply
                msgs = list(messages) + [
                    {"role": "assistant", "content": content[:20000]},
                    {"role": "user", "content": f"That reply could not be parsed as JSON ({err}). "
                     "Reply again with ONLY the complete JSON object, no markdown, no explanation. "
                     "Keep it short: fewer or smaller edits are fine."}]
                continue
            if not content.strip() and fi + 1 < len(formats):
                fi += 1                # empty reply: some models only answer without response_format
                continue
            usage = data.get("usage") or {}
            raise AIError(f"{err}。模型 {model}，finish_reason={finish or '無'}"
                          + (f"，輸出 {usage.get('completion_tokens')} tokens" if usage.get("completion_tokens") else "")
                          + (f"。回覆開頭：{_preview(content)}" if content.strip() else
                             "（回覆是空的，可能是推理模型把額度用完了"
                             + (f"；試過的推理強度：{' → '.join(tried_levels)}" if len(tried_levels) > 1 else "")
                             + (f"；{hint}" if hint else "") + "）"))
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
                raise AIError("圖片生成失敗：" + explain_http(r.status_code, r.text, settings.image_model))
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
                raise AIError("圖片生成失敗：" + explain_http(r.status_code, r.text, settings.image_model))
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
