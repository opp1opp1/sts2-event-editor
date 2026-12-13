"""AI settings page: .env writing keeps comments, settings apply at once, keys
stay write-only, writes are refused from other sites, and the model list from
an OpenRouter-style /models is parsed and filtered. No network."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["STS2_DATA_DIR"] = tempfile.mkdtemp(prefix="sts2set_")
for k in list(os.environ):
    if k.startswith("STS2_") and k != "STS2_DATA_DIR":
        del os.environ[k]

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import envfile, settings_api  # noqa: E402
from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="sts2env_"))
envfile.ENV = TMP / ".env"
envfile.BACKUP = TMP / ".env.bak"
envfile.EXAMPLE = ROOT / ".env.example"

LOCAL = TestClient(app, base_url="http://127.0.0.1:8765")


def test_envfile():
    p = TMP / "x.env"
    p.write_bytes("﻿# 說明\r\nSTS2_AI_MODEL=old\r\n# STS2_IMAGE_BASE_URL=   預設同上\r\nOTHER=1\r\n".encode())
    envfile.update({"STS2_AI_MODEL": "a/b", "STS2_IMAGE_BASE_URL": "https://x.y/v1", "STS2_NEW": "has space"}, p)
    t = p.read_bytes().decode("utf-8")
    assert t.startswith("# 說明\r\n") and "﻿" not in t, t
    assert "STS2_AI_MODEL=a/b\r\n" in t and "old" not in t
    assert "# STS2_IMAGE_BASE_URL=   預設同上\r\nSTS2_IMAGE_BASE_URL=https://x.y/v1\r\n" in t
    assert "OTHER=1" in t and 'STS2_NEW="has space"' in t and "# --- 網頁 AI 設定寫入 ---" in t
    assert os.environ["STS2_NEW"] == "has space"
    try:
        envfile.update({"STS2_X": "a\nb"}, p)
        raise AssertionError("newline accepted")
    except ValueError:
        pass
    print("ok test_envfile")


def test_put_get():
    assert not envfile.ENV.exists()
    r = LOCAL.put("/api/settings/ai", json={"model": "vendor/vision", "reasoning": "low", "api_key": "sk-secret-1",
                                             "repair_model": "deepseek/deepseek-chat", "repair_reasoning": ""})
    assert r.status_code == 200, r.text
    d = r.json()
    assert "sk-secret" not in r.text and d["api_key_set"] is True
    assert set(d["saved"]) >= {"model", "reasoning", "api_key", "repair_model"}, d["saved"]
    # applied immediately, no restart
    assert settings.ai_model == "vendor/vision" and settings.ai_reasoning == "low" and settings.ai_api_key == "sk-secret-1"
    assert settings.repair_model == "deepseek/deepseek-chat" and settings.repair_reasoning == "low"
    t = envfile.ENV.read_text(encoding="utf-8")
    assert "STS2_AI_MODEL=vendor/vision" in t and "STS2_AI_API_KEY=sk-secret-1" in t
    assert "# 複製成 .env 再填" in t  # started from .env.example, comments kept
    assert LOCAL.get("/api/config").json()["ai_model"] == "vendor/vision"
    g = LOCAL.get("/api/settings/ai").json()
    assert "sk-secret" not in str(g) and g["effective"]["repair_reasoning"] == "low"

    # empty key keeps it; clear erases it; image key falls back to the main key
    LOCAL.put("/api/settings/ai", json={"api_key": "", "model": "vendor/vision2"})
    assert settings.ai_api_key == "sk-secret-1" and settings.ai_model == "vendor/vision2"
    LOCAL.put("/api/settings/ai", json={"image_api": "openrouter_chat", "image_model": "g/img", "image_base_url": ""})
    assert settings.image_api_key == "sk-secret-1" and settings.image_base_url == settings.ai_base_url
    LOCAL.put("/api/settings/ai", json={"clear": ["api_key"]})
    assert settings.ai_api_key == "" and LOCAL.get("/api/settings/ai").json()["api_key_set"] is False
    assert envfile.BACKUP.exists()
    print("ok test_put_get")


def test_guard_and_validation():
    other = TestClient(app, base_url="http://evil.example")
    assert other.put("/api/settings/ai", json={"model": "x"}).status_code == 403
    r = LOCAL.put("/api/settings/ai", json={"model": "x"}, headers={"origin": "http://evil.example"})
    assert r.status_code == 403, r.text
    r = LOCAL.put("/api/settings/ai", content='{"model": "x"}', headers={"content-type": "text/plain"})
    assert r.status_code in (415, 422), r.status_code
    assert settings.ai_model != "x"
    assert LOCAL.put("/api/settings/ai", json={"reasoning": "max"}).status_code == 422
    assert LOCAL.put("/api/settings/ai", json={"base_url": "ftp://x"}).status_code == 422
    assert LOCAL.put("/api/settings/ai", json={"model": "a b"}).status_code == 422
    assert LOCAL.put("/api/settings/ai", json={"clear": ["model"]}).status_code == 422
    ok = LOCAL.put("/api/settings/ai", json={"model": "fine/model"}, headers={"origin": "http://127.0.0.1:8765"})
    assert ok.status_code == 200
    print("ok test_guard_and_validation")


OPENROUTER = {"data": [
    {"id": "openai/gpt-4.1-mini", "name": "OpenAI: GPT-4.1 Mini", "context_length": 1047576,
     "architecture": {"input_modalities": ["text", "image", "file"], "output_modalities": ["text"]},
     "supported_parameters": ["tools", "response_format", "max_tokens"], "pricing": {"prompt": "0.0000004", "completion": "0.0000016"}},
    {"id": "deepseek/deepseek-r1", "name": "DeepSeek: R1", "context_length": 163840,
     "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
     "supported_parameters": ["reasoning", "include_reasoning", "max_tokens"], "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "anthropic/claude-haiku-5.5:batch", "name": "Anthropic: Claude Haiku 5.5 (batch)", "context_length": 200000,
     "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
     "supported_parameters": ["max_tokens"], "pricing": {"prompt": "0.0000005", "completion": "0.0000025"}},
    {"id": "openai/text-embedding-3-small", "name": "Embedding", "context_length": 8192,
     "architecture": {"input_modalities": ["text"], "output_modalities": ["embeddings"]},
     "supported_parameters": [], "pricing": {"prompt": "0.00000002", "completion": "0"}},
    {"id": "google/gemini-2.5-flash-image", "name": "Google: Nano Banana", "context_length": 32768,
     "architecture": {"input_modalities": ["image", "text"], "output_modalities": ["image", "text"]},
     "supported_parameters": ["max_tokens"], "pricing": {"prompt": "0.0000003", "completion": "0.0000025"}},
]}


def test_models():
    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json=OPENROUTER)

    real = httpx.AsyncClient
    settings_api.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    try:
        LOCAL.put("/api/settings/ai", json={"base_url": "https://openrouter.ai/api/v1"})
        d = LOCAL.get("/api/settings/models").json()
        assert d["total"] == 3 and d["hidden"] == 2 and calls == ["https://openrouter.ai/api/v1/models"], (d, calls)
        assert "anthropic/claude-haiku-5.5:batch" not in str(d["models"])
        allm = LOCAL.get("/api/settings/models?include_unusable=true").json()["models"]
        b = next(x for x in allm if x["id"].endswith(":batch"))
        assert b["batch"] and "anthropic/claude-haiku-5.5" in b["not_for_text"], b
        img = LOCAL.get("/api/settings/models?target=image").json()
        assert [x["id"] for x in img["models"]] == ["google/gemini-2.5-flash-image"] and img["hidden"] == 4, img
        # refused before saving, with the model to use instead
        r = LOCAL.put("/api/settings/ai", json={"repair_model": "anthropic/claude-haiku-5.5:batch"})
        assert r.status_code == 422 and "anthropic/claude-haiku-5.5" in r.json()["detail"] and "批次" in r.json()["detail"], r.text
        r = LOCAL.put("/api/settings/ai", json={"model": "openai/text-embedding-3-small"})
        assert r.status_code == 422 and "不會輸出文字" in r.json()["detail"], r.text
        r = LOCAL.put("/api/settings/ai", json={"image_api": "openrouter_chat", "image_model": "openai/gpt-4.1-mini"})
        assert r.status_code == 422 and "不會輸出圖片" in r.json()["detail"], r.text
        assert LOCAL.put("/api/settings/ai", json={"image_api": "openrouter_chat", "image_model": "google/gemini-2.5-flash-image"}).status_code == 200
        assert settings.repair_model != "anthropic/claude-haiku-5.5:batch"
        m = {x["id"]: x for x in d["models"]}
        assert m["openai/gpt-4.1-mini"]["image_in"] and not m["openai/gpt-4.1-mini"]["reasoning"]
        assert m["openai/gpt-4.1-mini"]["price_in"] == 0.4 and m["openai/gpt-4.1-mini"]["price_out"] == 1.6
        assert m["deepseek/deepseek-r1"]["reasoning"] and m["google/gemini-2.5-flash-image"]["image_out"]
        assert [x["id"] for x in LOCAL.get("/api/settings/models?kind=image").json()["models"]] == ["google/gemini-2.5-flash-image"]
        assert [x["id"] for x in LOCAL.get("/api/settings/models?kind=no_reasoning&q=gpt").json()["models"]] == ["openai/gpt-4.1-mini"]
        assert len(calls) == 1  # cached across saves
        LOCAL.get("/api/settings/models?refresh=true")
        assert len(calls) == 2
        # endpoint that only lists ids: flags unknown, still selectable
        assert settings_api.parse_models({"data": [{"id": "llama3"}]})[0]["image_in"] is None
    finally:
        settings_api.httpx.AsyncClient = real
    print("ok test_models")


def test_error_text():
    import asyncio
    from app.ai import client as aic
    t = aic.explain_http(404, '{"error":{"message":"anthropic/claude-haiku-5.5:batch cannot be used with the chat/completions endpoint (adapter AnthropicBatchAdapter).","code":404}}',
                         "anthropic/claude-haiku-5.5:batch")
    assert t.startswith("anthropic/claude-haiku-5.5:batch 是批次專用") and "改選 anthropic/claude-haiku-5.5" in t and "HTTP 404" in t, t
    assert "金鑰" in aic.explain_http(401, "no auth", "m") and "額度" in aic.explain_http(402, "", "m")
    assert "不支援圖片輸入" in aic.explain_http(404, "No endpoints found that support image input", "x/y")
    try:
        asyncio.run(aic.chat_json([{"role": "user", "content": "x"}], {"type": "object"}, model="a/b:batch"))
        raise AssertionError("batch model was sent")
    except aic.AIError as e:
        assert "改選 a/b" in str(e) and "HTTP" not in str(e), e
    print("ok test_error_text")


def test_page_cache():
    """After an update the browser must not mix a new pick.js with a stale repair.js."""
    import hashlib
    r = LOCAL.get("/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    v = hashlib.sha1((ROOT / "app" / "static" / "repair.js").read_bytes()).hexdigest()[:10]
    assert f'/static/repair.js?v={v}"' in r.text and "/static/pick.js?v=" in r.text and "/static/style.css?v=" in r.text, r.text[:400]
    s = LOCAL.get(f"/static/repair.js?v={v}")
    assert s.status_code == 200 and s.headers["cache-control"] == "no-cache"
    # the page's scripts share one global scope: a second function with the same name silently replaces the first
    import re as _re
    seen = {}
    for f in sorted((ROOT / "app" / "static").glob("*.js")):
        for name in _re.findall(r"^(?:async +)?(?:function|const|let|var|class) +([A-Za-z_$][\w$]*)", f.read_text(encoding="utf-8"), _re.M):
            assert name not in seen, f"{name} is defined in both {seen[name]} and {f.name}"
            seen[name] = f.name
    print("ok test_page_cache")


if __name__ == "__main__":
    test_page_cache()
    test_envfile()
    test_put_get()
    test_guard_and_validation()
    test_models()
    test_error_text()
    print("ALL OK")
