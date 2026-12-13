"""Settings come from environment variables or a local .env file. The .env
file is only written when the user saves the AI settings page
(app/settings_api.py); keys are never logged, uploaded or returned."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# variables set by the system before .env is read win over .env on restart
FROM_SYSTEM = {k for k in os.environ if k.startswith("STS2_")}


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


REASONING_LEVELS = ("default", "off", "low", "medium", "high")


def _level(v: str) -> str:
    v = (v or "default").strip().lower()
    v = {"none": "off", "disable": "off", "disabled": "off", "0": "off", "false": "off", "": "default"}.get(v, v)
    return v if v in REASONING_LEVELS else "default"


class Settings:
    @property
    def data_dir(self) -> Path:
        p = Path(os.environ.get("STS2_DATA_DIR", ROOT / "data"))
        p.mkdir(parents=True, exist_ok=True)
        return p

    # text / vision model (OpenAI-compatible chat completions)
    @property
    def ai_base_url(self) -> str:
        return (os.environ.get("STS2_AI_BASE_URL", "") or "https://openrouter.ai/api/v1").rstrip("/")

    @property
    def ai_api_key(self) -> str:
        return os.environ.get("STS2_AI_API_KEY", "")

    @property
    def ai_model(self) -> str:
        return os.environ.get("STS2_AI_MODEL", "")

    @property
    def ai_reasoning(self) -> str:
        """How hard reasoning models think: default | off | low | medium | high."""
        return _level(os.environ.get("STS2_AI_REASONING", "default"))

    # mod repair can use its own model / reasoning (empty = same as above)
    @property
    def repair_model(self) -> str:
        return os.environ.get("STS2_REPAIR_MODEL", "") or self.ai_model

    @property
    def repair_reasoning(self) -> str:
        """Repair answers are long JSON; a reasoning model on default effort can
        spend the whole output budget thinking, so repair defaults to low."""
        return _level(os.environ.get("STS2_REPAIR_REASONING", "") or "low")

    @property
    def ai_mock(self) -> bool:
        return self.ai_base_url == "mock" or os.environ.get("STS2_AI_MOCK", "") == "1"

    # optional image generation for new card art / relic icons
    @property
    def image_api(self) -> str:
        """none | openai_images | openrouter_chat"""
        return os.environ.get("STS2_IMAGE_API", "") or "none"

    @property
    def image_base_url(self) -> str:
        return (os.environ.get("STS2_IMAGE_BASE_URL", "") or self.ai_base_url).rstrip("/")

    @property
    def image_api_key(self) -> str:
        return os.environ.get("STS2_IMAGE_API_KEY", "") or self.ai_api_key

    @property
    def image_model(self) -> str:
        return os.environ.get("STS2_IMAGE_MODEL", "")

    @property
    def api_token(self) -> str:
        """Optional bearer token protecting this editor's own API."""
        return os.environ.get("STS2_EDITOR_TOKEN", "")

    def public(self) -> dict:
        return {
            "ai_base_url": self.ai_base_url,
            "ai_model": self.ai_model,
            "ai_reasoning": self.ai_reasoning,
            "repair_model": self.repair_model,
            "repair_reasoning": self.repair_reasoning,
            "ai_key_set": bool(self.ai_api_key),
            "ai_mock": self.ai_mock,
            "image_api": self.image_api,
            "image_model": self.image_model,
            "image_ready": self.image_api != "none" and bool(self.image_model),
            "data_dir": str(self.data_dir),
            "update_check": os.environ.get("STS2_UPDATE_CHECK", "1") != "0",
        }


settings = Settings()
