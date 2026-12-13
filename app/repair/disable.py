"""Turn a mod off for a while to find which one breaks the game, and back on.

A mod in the game's mods folder is moved, folder and all, to a sibling folder
the game doesn't read (`mods_disabled_by_sts2edit`), and moved back when turned
on again. Nothing is deleted. Workshop mods are never moved: those are turned
off with the game's own switch (Settings > Mod Settings) or Steam's Workshop
list, and the API says so."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from .workspace import root

PARKING = "mods_disabled_by_sts2edit"


class DisableError(RuntimeError):
    pass


def _db(data_dir: Path) -> Path:
    return root(data_dir) / "disabled.json"


def load(data_dir: Path) -> list[dict]:
    try:
        rows = json.loads(_db(data_dir).read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(data_dir: Path, rows: list[dict]) -> None:
    p = _db(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


def listing(data_dir: Path) -> list[dict]:
    """Mods turned off here, with whether their folder is still where we parked it."""
    out = []
    for r in load(data_dir):
        out.append({**r, "parked_exists": Path(r["to"]).exists(), "back_taken": Path(r["from"]).exists()})
    return out


WORKSHOP_HOWTO = ("創意工坊的模組不會被移動或改到。要暫時關掉它，請用遊戲裡的「設定 → 模組設定」取消勾選後重開遊戲，"
                  "或在 Steam 遊戲內容 → 屬性 → 工作坊取消勾選。")


def disable(mod: dict, env: dict, data_dir: Path) -> dict:
    if mod.get("source") != "local":
        raise DisableError(WORKSHOP_HOWTO)
    mods_dir = Path(env.get("mods_dir") or "")
    folder = Path(mod["path"])
    try:
        rel = folder.resolve().relative_to(mods_dir.resolve())
    except (ValueError, OSError):
        raise DisableError(f"{folder} 不在遊戲的 mods 資料夾裡，不會動它") from None
    if not rel.parts:
        raise DisableError("不能停用整個 mods 資料夾")
    top = mods_dir / rel.parts[0]          # move the whole top folder the game sees
    dst = mods_dir.parent / PARKING / rel.parts[0]
    if dst.exists():
        dst = dst.with_name(f"{dst.name}.{time.strftime('%Y%m%d-%H%M%S')}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(top), str(dst))
    except OSError as e:
        raise DisableError(f"移動失敗（遊戲開著的話會鎖住檔案，請先關掉遊戲）：{e}") from None
    rows = [r for r in load(data_dir) if r.get("id") != mod["id"]]
    row = {"id": mod["id"], "name": mod.get("name", mod["id"]), "from": str(top), "to": str(dst),
           "at": time.strftime("%Y-%m-%d %H:%M:%S"), "was_repair": bool(mod.get("repaired"))}
    rows.append(row)
    _save(data_dir, rows)
    note = ""
    if mod.get("repaired"):
        note = "這是你的修正版；停用後，遊戲會改用創意工坊上的原版（如果有訂閱）。"
    return {**row, "note": note}


def enable(mod_id: str, data_dir: Path) -> dict:
    rows = load(data_dir)
    row = next((r for r in rows if r.get("id") == mod_id), None)
    if not row:
        raise DisableError(f"{mod_id} 不是在這裡停用的")
    src, back = Path(row["to"]), Path(row["from"])
    if not src.exists():
        _save(data_dir, [r for r in rows if r is not row])
        raise DisableError(f"找不到停用時放的資料夾 {src}，已從清單移除")
    if back.exists():
        raise DisableError(f"{back} 已經有東西了（可能重新安裝過），不會覆蓋；停用的那份還在 {src}")
    try:
        shutil.move(str(src), str(back))
    except OSError as e:
        raise DisableError(f"移動失敗（遊戲開著的話請先關掉）：{e}") from None
    _save(data_dir, [r for r in rows if r is not row])
    return {**row, "enabled": True}
