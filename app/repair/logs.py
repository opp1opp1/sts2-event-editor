"""Find the game's log files and pull out errors: .NET exceptions with their
stack traces, Harmony patching failures and Godot ERROR lines. Each error is
attributed to the installed mod(s) whose assembly name, namespaces or id it
mentions, so the user can see which mod broke and where."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

LOG_FOLDER_NAMES = ("SlayTheSpire2", "Slay the Spire 2")
MAX_READ = 8 * 1024 * 1024          # tail of very large logs

EXC_RE = re.compile(r"(?P<type>\b(?:[A-Za-z_][\w`]*\.)*[A-Za-z_]\w*(?:Exception|Error))\b(?::\s*(?P<msg>.*))?")
FRAME_RE = re.compile(r"^\s*at\s+(?P<where>[^\s(][^(]*?)\s*(?:\((?P<args>[^)]*)\))?"
                      r"(?:\s+\[0x[0-9a-f]+\])?(?:\s+in\s+(?P<file>.+?):(?:line\s*)?(?P<line>\d+))?\s*$")
GODOT_RE = re.compile(r"^\s*(?:ERROR|SCRIPT ERROR|USER ERROR|WARNING|USER WARNING):\s*(?P<msg>.+)$")
WARN_RE = re.compile(r"^\[WARN\].*(?:(?:could not|couldn't|cannot|can't|unable to|failed to) (?:bind|find|resolve|locate|patch|load|repair|hook)|"
                     r"\bnot found\b|找不到|綁定失敗|绑定失败)", re.I)
ACTION_RE = re.compile(r"GameAction\s+(?P<act>\w+)\b[^\n(]*?\((?P<id>\d+)\)")
CONSEQ_RE = re.compile(r"is in invalid state \w+|invalid state (?:Finished|Canceled|Cancelled)", re.I)
ROOT_RE = re.compile(r"completed with exception|threw an exception|failed with exception", re.I)
TRIGGER_RE = re.compile(r"Exception\b|HarmonyException|Patching exception|Undefined target method|"
                        r"Failed to load|could not load|Could not load|failed to load|"
                        r"^\s*(?:ERROR|SCRIPT ERROR|USER ERROR):", re.M)

MISSING_METHOD_RE = re.compile(r"Method not found:\s*'(?P<sig>[^']+)'")
MISSING_FIELD_RE = re.compile(r"Field not found:\s*'(?P<sig>[^']+)'")
TYPE_LOAD_RE = re.compile(r"Could not load type '(?P<type>[^']+)' from assembly '(?P<asm>[^',]+)")
UNDEF_TARGET_RE = re.compile(r"Undefined target method for patch method (?P<patch>.+?)(?:\s*$|\s+--->)")
# mods that log their own lookups: "could not bind Hook.ModifyHpLost", "Hook.BeforeTurnEnd not found!",
# "cannot repair missing method Int32 MelodyCmd.MelodiesThisTurn(Player)"
SOFT_MISSING_RE = re.compile(
    r"(?:could not|couldn't|cannot|can't|unable to|failed to) (?:bind|find|resolve|locate|get|hook)\s+(?:method\s+|field\s+)?"
    r"(?P<o1>[A-Z][\w`]*(?:\.[A-Z][\w`]*)*)\.(?P<n1>[A-Za-z_]\w*)"
    r"|missing (?:method|field) (?:[\w.`<>\[\]]+\s+)?(?P<o2>[A-Z][\w`]*(?:\.[A-Z][\w`]*)*)\.(?P<n2>[A-Za-z_]\w*)"
    r"|(?<![\w.])(?P<o3>[A-Z][\w`]*)\.(?P<n3>[A-Za-z_]\w*) not found")
PATCHING_RE = re.compile(r"Patching exception in method (?P<target>.+?)(?:\s*$|\s+--->)")


def log_dirs(environ: Optional[dict] = None, home: Optional[Path] = None,
             platform: str = sys.platform) -> list[Path]:
    env = environ if environ is not None else os.environ
    home = home or Path.home()
    out: list[Path] = []
    if env.get("STS2_LOG_DIR"):
        out.append(Path(env["STS2_LOG_DIR"]))
    bases: list[Path] = []
    if platform == "win32":
        for k in ("APPDATA", "LOCALAPPDATA"):
            if env.get(k):
                bases.append(Path(env[k]))
        bases += [home / "AppData" / "Roaming", home / "AppData" / "Local"]
    elif platform == "darwin":
        bases.append(home / "Library" / "Application Support")
    else:
        bases += [Path(env["XDG_DATA_HOME"])] if env.get("XDG_DATA_HOME") else []
        bases.append(home / ".local" / "share")
    for b in bases:
        for n in LOG_FOLDER_NAMES:
            out.append(b / n / "logs")
        out.append(b / "Godot" / "app_userdata" / "Slay the Spire 2" / "logs")
    seen, res = set(), []
    for p in out:
        k = str(p).lower()
        if k not in seen:
            seen.add(k)
            res.append(p)
    return res


def find_logs(dirs: Iterable[Path]) -> list[dict]:
    """Log files, newest first."""
    files = []
    for d in dirs:
        if not d.is_dir():
            continue
        for f in d.glob("*.log"):
            try:
                st = f.stat()
            except OSError:
                continue
            files.append({"path": str(f), "name": f.name, "size": st.st_size, "mtime": st.st_mtime})
    files.sort(key=lambda x: -x["mtime"])
    return files


def read_log(path: str) -> str:
    p = Path(path)
    size = p.stat().st_size
    with open(p, "rb") as f:
        if size > MAX_READ:
            f.seek(size - MAX_READ)
        data = f.read()
    for enc in ("utf-8", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# ----------------------------------------------------------------- parse

def _frames(lines: list[str]) -> list[dict]:
    out = []
    for l in lines:
        m = FRAME_RE.match(l.replace("at: ", "at ", 1)) if l.strip().startswith("at") else None
        if m:
            out.append({"where": m["where"].strip(), "args": (m["args"] or "").strip(),
                        "file": m["file"] or "", "line": int(m["line"]) if m["line"] else None})
    return out


def _missing(text: str) -> list[dict]:
    """Members the mod used that no longer exist (from the exception text)."""
    out = []
    for m in MISSING_METHOD_RE.finditer(text):
        sig = m["sig"]
        mm = re.match(r"(?:\S+\s+)?(?P<owner>[\w.`+/<>]+)\.(?P<name>[\w`<>.]+?)\s*\(", sig)
        out.append({"kind": "method", "signature": sig,
                    "type": mm["owner"] if mm else "", "member": mm["name"] if mm else ""})
    for m in MISSING_FIELD_RE.finditer(text):
        sig = m["sig"]
        owner, _, name = sig.rpartition(".")
        out.append({"kind": "field", "signature": sig, "type": owner, "member": name})
    for m in TYPE_LOAD_RE.finditer(text):
        out.append({"kind": "type", "signature": m["type"], "type": m["type"], "member": "", "assembly": m["asm"]})
    seen = {(o["type"].split(".")[-1], o["member"]) for o in out}
    for m in SOFT_MISSING_RE.finditer(text):
        owner = m["o1"] or m["o2"] or m["o3"]
        name = m["n1"] or m["n2"] or m["n3"]
        if (owner.split(".")[-1], name) in seen:
            continue
        seen.add((owner.split(".")[-1], name))
        out.append({"kind": "method", "signature": f"{owner}.{name}", "type": owner, "member": name})
    for m in UNDEF_TARGET_RE.finditer(text):
        out.append({"kind": "harmony_target", "signature": m["patch"].strip(), "type": "", "member": ""})
    return out


def _continues(line: str) -> bool:
    if not line.strip():
        return False
    return line[:1] in (" ", "\t") or line.lstrip().startswith(("at ", "--->", "--- End of", "Rethrow as"))


def parse(text: str) -> list[dict]:
    """Split a log into error blocks. Identical blocks are merged with a count."""
    lines = text.splitlines()
    blocks: list[dict] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        warn = False
        if not TRIGGER_RE.search(line):
            if not WARN_RE.search(line):
                i += 1
                continue
            warn = True
        start = i
        j = i + 1
        while j < n and _continues(lines[j]) and j - start < 200:
            j += 1
        body = lines[start:j]
        text_b = "\n".join(body)
        g = GODOT_RE.match(line)
        em = EXC_RE.search(text_b)
        kind = "harmony" if ("Harmony" in text_b or "Patching exception" in text_b or "patch method" in text_b
                             or re.search(r"failed to patch|could not patch|patch(?:ing)? failed", text_b, re.I)) \
            else "exception" if em else "godot" if g else "warning" if warn else "error"
        act = ACTION_RE.search("\n".join(body[:2]))
        head = re.sub(r"^\s*\[(?:ERROR|WARN|INFO)\]\s*", "", line).strip()
        blocks.append({
            "headline": head[:400],
            "action": f"{act['act']}#{act['id']}" if act else "",
            "consequence": bool(act and CONSEQ_RE.search(body[0] if body else "")),
            "line": start + 1, "kind": kind, "text": text_b,
            "exception": em["type"] if em else "", "message": ((em["msg"] or "") if em else (g["msg"] if g else line)).strip()[:500],
            "frames": _frames(body), "missing": _missing(text_b),
        })
        i = j
    merged: dict[str, dict] = {}
    for b in blocks:
        key = re.sub(r"\d{2}:\d{2}:\d{2}[.,]?\d*", "", b["text"])
        if key in merged:
            merged[key]["count"] += 1
            merged[key]["lines"].append(b["line"])
        else:
            b["count"] = 1
            b["lines"] = [b["line"]]
            merged[key] = b
    return list(merged.values())


def mod_markers(mod: dict) -> list[str]:
    """Strings that identify a mod in a log: id, assembly name, root namespaces."""
    out = {mod.get("id", ""), mod.get("assembly", "")}
    out |= set(mod.get("namespaces", []))
    return sorted((m for m in out if m and len(m) >= 3), key=len, reverse=True)


GENERIC_NS = {"System", "Microsoft", "Godot", "HarmonyLib", "MegaCrit", "BaseLib", "MonoMod", "Mono"}


def attribute(blocks: list[dict], mods: list[dict]) -> None:
    """Fill block["mods"] with ids of mods whose markers appear in the block.
    Frames are checked first (the code that threw), then the whole text."""
    marks = [(m["id"], [re.compile(r"(?<![\w.])" + re.escape(k) + r"(?![\w])") for k in mod_markers(m)
                        if k not in GENERIC_NS]) for m in mods]
    for b in blocks:
        frames = b["frames"]
        primary, mod_frame = None, None
        for f in frames:                       # innermost frame that belongs to a mod = culprit
            for mid, pats in marks:
                if any(p.search(f["where"]) for p in pats):
                    primary, mod_frame = mid, f
                    break
            if primary:
                break
        others = [mid for mid, pats in marks if mid != primary and any(p.search(b["text"]) for p in pats)]
        b["mods"] = ([primary] if primary else others[:1])
        b["also"] = [m for m in others if m not in b["mods"]]
        b["mod_frame"] = mod_frame


def link_consequences(blocks: list[dict]) -> None:
    """A game action that crashed leaves the action queue stuck, and the game
    then logs "... is in invalid state Finished!" for the same action (same
    number in brackets), often several times. Those later errors only name the
    game's own code. Point each one at the error that started it and give it
    that error's mods, so the mod that really broke the action is blamed."""
    roots: dict[str, dict] = {}
    for b in sorted(blocks, key=lambda x: x["line"]):
        a = b.get("action")
        if not a or b.get("consequence"):
            continue
        cur = roots.get(a)
        # prefer "completed with exception" (the crash itself) over other mentions
        if cur is None or (ROOT_RE.search(b.get("headline", "")) and not ROOT_RE.search(cur.get("headline", ""))):
            roots[a] = b
    for b in blocks:
        b.setdefault("root_of", [])
    for b in blocks:
        r = roots.get(b.get("action", "")) if b.get("consequence") else None
        if not r or r is b:
            continue
        b["consequence_of"] = r["line"]
        if b["line"] not in r["root_of"]:
            r["root_of"].append(b["line"])
        if r.get("mods"):
            b["root_mods"] = list(r["mods"])
            if b.get("mods") != r["mods"]:
                b["also"] = [m for m in (b.get("mods") or []) + (b.get("also") or []) if m not in r["mods"]]
            b["mods"] = list(r["mods"])
            b.pop("via_patch", None)


def summarize(blocks: list[dict], mods: list[dict]) -> list[dict]:
    """One row per mod that has errors, most errors first."""
    by: dict[str, dict] = {}
    names = {m["id"]: m.get("name", m["id"]) for m in mods}
    for b in blocks:
        for mid in b.get("mods", []):
            r = by.setdefault(mid, {"id": mid, "name": names.get(mid, mid), "errors": 0, "kinds": set(), "first": b["message"]})
            r["errors"] += b["count"]
            r["kinds"].add(b["kind"])
    out = []
    for r in sorted(by.values(), key=lambda r: -r["errors"]):
        r["kinds"] = sorted(r["kinds"])
        out.append(r)
    return out
