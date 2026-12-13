"""Write settings into .env without losing the user's comments or other lines.

Only the keys that change are touched: an existing `KEY=...` line is replaced in
place, a commented example such as `# KEY=...` gets the real line right under it,
and anything else is appended. If .env does not exist yet it starts as a copy of
.env.example, so the explanations stay with the values."""
from __future__ import annotations

import os
import re
from pathlib import Path

from .config import ROOT

ENV = ROOT / ".env"
EXAMPLE = ROOT / ".env.example"
BACKUP = ROOT / ".env.bak"


def _quote(v: str) -> str:
    if v == "" or re.fullmatch(r"[A-Za-z0-9_./:@+\-,=~]+", v):
        return v
    return '"' + v.replace('"', "") + '"'


def update(values: dict[str, str], path: Path | None = None) -> list[str]:
    """Set each KEY to its value in .env and in os.environ. Returns the keys written."""
    path = path or ENV
    for k, v in values.items():
        if not re.fullmatch(r"STS2_[A-Z0-9_]+", k):
            raise ValueError(f"不能寫入的設定名稱：{k}")
        if "\n" in v or "\r" in v:
            raise ValueError(f"{k} 的值不能有換行")
    if path.exists():
        raw = path.read_bytes().decode("utf-8-sig")
    elif path == ENV and EXAMPLE.exists():
        raw = EXAMPLE.read_bytes().decode("utf-8-sig")
    else:
        raw = ""
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()

    for k, v in values.items():
        line = f"{k}={_quote(v)}"
        live = [i for i, l in enumerate(lines) if re.match(rf"\s*{k}\s*=", l)]
        if live:
            lines[live[-1]] = line
            for i in reversed(live[:-1]):   # duplicates would be ambiguous
                lines[i] = "# " + lines[i] + "   （重複，已停用）"
            continue
        example = [i for i, l in enumerate(lines) if re.match(rf"\s*#\s*{k}\s*=", l)]
        if example:
            lines.insert(example[0] + 1, line)
            continue
        if "# --- 網頁 AI 設定寫入 ---" not in lines:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("# --- 網頁 AI 設定寫入 ---")
        lines.append(line)

    text = nl.join(lines) + nl
    if path.exists() and path == ENV:
        BACKUP.write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, path)
    for k, v in values.items():
        os.environ[k] = v
    return list(values)
