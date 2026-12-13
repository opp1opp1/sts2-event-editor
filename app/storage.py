"""Project store: one folder per project under the data dir.

<data>/projects/<key>/
    project.json       the ModProject (source of truth)
    assets/            images (originals and processed)
    source/            untouched copy of an imported mod source tree, if any
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path

from .config import settings
from .models import ModProject


def _root() -> Path:
    p = settings.data_dir / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_key(key: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
        raise KeyError(key)
    return key


def project_dir(key: str) -> Path:
    d = _root() / _safe_key(key)
    if not (d / "project.json").exists():
        raise KeyError(key)
    return d


def assets_dir(key: str) -> Path:
    d = project_dir(key) / "assets"
    d.mkdir(exist_ok=True)
    return d


def list_projects() -> list[dict]:
    out = []
    for d in sorted(_root().iterdir()):
        f = d / "project.json"
        if f.exists():
            try:
                p = ModProject.model_validate_json(f.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            out.append({"key": d.name, "id": p.manifest.id, "name": p.manifest.name,
                        "events": len(p.events), "cards": len(p.cards), "relics": len(p.relics)})
    return out


def new_key(mod_id: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]", "", mod_id)[:40] or "mod"
    key = base
    while (_root() / key).exists():
        key = f"{base}-{uuid.uuid4().hex[:6]}"
    return key


def create(project: ModProject, key: str | None = None) -> str:
    key = key or new_key(project.manifest.id)
    d = _root() / _safe_key(key)
    d.mkdir(parents=True, exist_ok=False)
    (d / "assets").mkdir()
    save(key, project, _dir=d)
    return key


def load(key: str) -> ModProject:
    return ModProject.model_validate_json((project_dir(key) / "project.json").read_text(encoding="utf-8"))


def save(key: str, project: ModProject, _dir: Path | None = None) -> None:
    d = _dir or project_dir(key)
    tmp = d / "project.json.tmp"
    tmp.write_text(project.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(d / "project.json")


def delete(key: str) -> None:
    shutil.rmtree(project_dir(key))


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
