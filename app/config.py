"""Settings come from environment variables (or a local .env file that the
user creates themselves). API keys are never written by this program."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


class Settings:
    @property
    def data_dir(self) -> Path:
        p = Path(os.environ.get("STS2_DATA_DIR", ROOT / "data"))
        p.mkdir(parents=True, exist_ok=True)
        return p

    # text / vision model (OpenAI-compatible chat completions)
    @property
    def ai_base_url(self) -> str:
        return os.environ.get("STS2_AI_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")

    @property
    def ai_api_key(self) -> str:
        return os.environ.get("STS2_AI_API_KEY", "")

    @property
    def ai_model(self) -> str:
        return os.environ.get("STS2_AI_MODEL", "")

    @property
    def ai_mock(self) -> bool:
        return self.ai_base_url == "mock" or os.environ.get("STS2_AI_MOCK", "") == "1"

    # optional image generation for new card art / relic icons
    @property
    def image_api(self) -> str:
        """none | openai_images | openrouter_chat"""
        return os.environ.get("STS2_IMAGE_API", "none")

    @property
    def image_base_url(self) -> str:
        return os.environ.get("STS2_IMAGE_BASE_URL", self.ai_base_url).rstrip("/")

    @property
    def image_api_key(self) -> str:
        return os.environ.get("STS2_IMAGE_API_KEY", self.ai_api_key)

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
            "ai_key_set": bool(self.ai_api_key),
            "ai_mock": self.ai_mock,
            "image_api": self.image_api,
            "image_model": self.image_model,
            "image_ready": self.image_api != "none" and bool(self.image_model),
            "data_dir": str(self.data_dir),
            "update_check": os.environ.get("STS2_UPDATE_CHECK", "1") != "0",
        }


settings = Settings()
