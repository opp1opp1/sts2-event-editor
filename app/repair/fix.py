"""AI-proposed fixes for a decompiled mod. The model returns small find/replace
edits; nothing is written until the user picks which edits to apply."""
from __future__ import annotations

import asyncio
import difflib
import json
import re
import time
import uuid
from pathlib import Path

from ..ai.client import AIError, chat_json
from ..config import settings
from . import analyze, workspace

MAX_FILE_CHARS = 40000
MAX_REQUEST_CHARS = 60000
MAX_REQUESTS = 12        # one request per problem file (small files share one)
PARALLEL = 3
MAX_TOKENS = 8192
HINT = ("可以在 .env 用 STS2_REPAIR_MODEL 讓修復這步改用不推理的模型，"
        "或設 STS2_REPAIR_REASONING=off，存檔後重新啟動編輯器")

SYSTEM = """You repair a Slay the Spire 2 mod (C#, Godot 4 .NET, usually Harmony and BaseLib) that broke after a game update.
The source was decompiled from the mod's DLL with ILSpy, so names of locals may be odd; do not tidy or reformat.
You get: compiler errors against the CURRENT game assemblies, runtime errors from the game log, static checks of
Harmony patch targets and reflection by name, and the current shape of the game types involved (from sts2.dll metadata).

Rules:
- Make the smallest change that makes the mod work with the current game and keeps its intended behaviour.
- Use only members that the provided type descriptions show exist. If a member was renamed or changed signature,
  adapt the call (e.g. pass a new required argument with the value that keeps old behaviour).
- For Harmony patches: target method/field names given as strings must exist; patch method parameter names must
  match the target's parameter names; ___field parameters must name existing fields.
- A patch class's TargetMethod() returning null means its lookup by name / parameter types found nothing in the
  current game, and Harmony's PatchAll then stops, so every later patch of the mod is skipped too. Fix the lookup
  with the method's current name and parameter list from the type descriptions. If the method is truly gone and
  the patch is optional, let Prepare() return false (or skip it) when the lookup fails instead of throwing.
- Log lines the mod printed itself ("could not bind X.Y") point at the lookup that failed.
- If a field the mod read via reflection or ___field was replaced by something different, adapt the logic if the
  intent is clear; otherwise put it in "unresolved" instead of guessing.
- Some compile errors are decompiler artifacts, not game changes. Rewrite them into equivalent valid C#, e.g.
  `(KeyValuePair<A, B>)(ref item)` -> `item`, `((T)(ref x)).Member` -> `x.Member`, compiler-generated names like
  `<>c__DisplayClass` or `<Foo>k__BackingField` -> a normal local/lambda/auto-property, `__arglist`/pointer
  leftovers -> the obvious safe form. Say in "reason" that it was a decompiler artifact.
- Never change the mod id, assembly name, namespaces of the mod's own public types, or localization keys.
- Each edit: "file" (path exactly as given), "find" (text copied EXACTLY from the file, long enough to occur once),
  "replace" (new text), "reason" (one sentence in Traditional Chinese).
- "summary" and "unresolved" items are in Traditional Chinese.
Return JSON only."""

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "edits": {"type": "array", "items": {
            "type": "object",
            "properties": {"file": {"type": "string"}, "find": {"type": "string"},
                           "replace": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["file", "find", "replace", "reason"]}},
        "unresolved": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "edits"],
}


def _norm(s: str) -> str:
    return s.replace("\r\n", "\n")


def locate_edit(text: str, find: str) -> tuple[int, int] | str:
    """(start, end) of the single match, or an error message."""
    find = _norm(find)
    if not find.strip():
        return "find 是空的"
    n = text.count(find)
    if n == 1:
        i = text.index(find)
        return i, i + len(find)
    if n > 1:
        return f"原文出現 {n} 次，不知道要改哪一個"
    toks = find.split()
    if not toks:
        return "find 是空的"
    rx = re.compile(r"\s+".join(re.escape(t) for t in toks))
    hits = list(rx.finditer(text))
    if len(hits) == 1:
        return hits[0].start(), hits[0].end()
    if len(hits) > 1:
        return f"原文出現 {len(hits)} 次，不知道要改哪一個"
    return "在檔案裡找不到要替換的原文"


def apply_edits(text: str, edits: list[dict]) -> tuple[str, list[str]]:
    errors = []
    for e in edits:
        r = locate_edit(text, e["find"])
        if isinstance(r, str):
            errors.append(r)
            continue
        text = text[:r[0]] + _norm(e["replace"]) + text[r[1]:]
    return text, errors


def number(text: str, start: int = 1, end: int | None = None) -> str:
    lines = text.split("\n")
    end = end or len(lines)
    return "\n".join(f"{i:5}| {lines[i - 1]}" for i in range(max(1, start), min(end, len(lines)) + 1))


def file_block(rel: str, text: str, lines_of_interest: list[int]) -> str:
    """Whole file if small, else windows around the lines that matter."""
    if len(text) <= MAX_FILE_CHARS or not lines_of_interest:
        body = text if len(text) <= MAX_FILE_CHARS else text[:MAX_FILE_CHARS] + "\n// ... (truncated)"
        return f"=== FILE {rel} ===\n{body}\n=== END {rel} ==="
    parts = []
    spans = sorted({(max(1, l - 50), l + 50) for l in lines_of_interest})
    merged: list[list[int]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    lines = text.split("\n")
    for a, b in merged:
        parts.append(f"--- lines {a}-{min(b, len(lines))} ---\n" + "\n".join(lines[a - 1:b]))
    return f"=== FILE {rel} (excerpts; copy find text exactly from these) ===\n" + "\n".join(parts) + f"\n=== END {rel} ==="


NAMED_METHOD_RE = re.compile(r"(?<![\w.])((?:[A-Za-z_][\w`]*\.)+[A-Za-z_][\w`]*)::([A-Za-z_.][\w.]*)\(")


def log_locations(idx: "analyze.SourceIndex", b: dict, limit: int = 4) -> list[dict]:
    """Source files a log error points at, most telling first:
    - the mod's own methods named in the text, e.g. Harmony's
      "Patching exception in method ...Mod.Patches.SomePatch::TargetMethod()"
      (the patch that broke, while the stack only shows Entry.Init);
    - every frame of the stack that is the mod's code;
    - for a mod's own warning line, the file whose string literal it printed."""
    out: list[dict] = []

    def add(loc):
        if loc and not any(o["file"] == loc["file"] for o in out):
            out.append(loc)

    for m in NAMED_METHOD_RE.finditer(b.get("text", "")):
        add(idx.locate(f"{m.group(1)}.{m.group(2)}"))
    for f in b.get("frames", []):
        add(idx.locate(f["where"]))
    if b.get("kind") == "warning" or not out:
        msg = re.sub(r"^(?:\s*\[[^\]]*\])+\s*", "", b.get("headline") or b.get("message", ""))
        # the printed text minus what was filled in at run time: try runs of
        # plain words, longest first ("Hypnosis could not bind" from
        # "Hypnosis could not bind Hook.ModifyHpLost for overkill suppression.")
        cands = []
        for run in re.findall(r"[A-Za-z][A-Za-z ,'-]*[A-Za-z]", msg):
            words = run.split()
            for n in range(len(words), 2, -1):
                for i in range(len(words) - n + 1):
                    c = " ".join(words[i:i + n])
                    if len(c) >= 12:
                        cands.append(c)
        for piece in sorted(set(cands), key=len, reverse=True)[:40]:
            for rel, text in idx.files.items():
                k = text.find(piece)
                if k >= 0:
                    add({"file": rel, "line": text.count("\n", 0, k) + 1, "method": ""})
                    break
            if out:
                break
    return out[:limit]


def gather(d: Path, st: dict, runtime: list[dict], extra_files: list[str]) -> dict:
    """Everything the AI needs, grouped by file."""
    src = workspace.src_dir(d)
    workspace.clean_decompiled(src)
    idx = analyze.SourceIndex(src)
    game = analyze.Game(st.get("references", []))
    issues = analyze.static_checks(idx, game)
    errors, _stale = analyze.live_errors((st.get("last_build") or {}).get("errors", []), idx)
    per_file: dict[str, list[int]] = {}
    for e in errors:
        if e.get("file") in idx.files:
            per_file.setdefault(e["file"], []).append(e.get("line") or 1)
    rt = []
    for b in runtime:
        locs = log_locations(idx, b)
        b = dict(b, location=locs[0] if locs else None, locations=locs)
        rt.append(b)
        for loc in locs:
            per_file.setdefault(loc["file"], []).append(loc.get("line") or 1)
    for i in issues:
        per_file.setdefault(i["file"], []).append(i["line"] or 1)
    for f in extra_files:
        if f in idx.files:
            per_file.setdefault(f, [])
    ctx = analyze.api_context(game, errors, rt, issues, idx.files)
    return {"idx": idx, "errors": errors, "runtime": rt, "issues": issues, "per_file": per_file, "context": ctx,
            "game": game, "game_ready": game.ready}


def build_prompt(st: dict, g: dict, files: list[str], instructions: str, first: bool = True) -> str:
    mod = st["mod"]
    out = [f"Mod: {mod.get('name')} (id {mod.get('id')}, version {mod.get('version')}, assembly {mod.get('assembly')})"]
    if instructions.strip():
        out.append("User's notes (what they saw in game / what they want):\n" + instructions.strip())
    fs = set(files)
    errs = [e for e in g["errors"] if e.get("file") in fs or not e.get("file")]
    if errs:
        out.append("Compiler errors against the current game:")
        for e in errs[:80]:
            out.append(f"- {e.get('file')}:{e.get('line')} {e.get('code')}: {e.get('message')}"
                       + (f"\n    > {e['source']}" if e.get("source") else ""))
    rts = [b for b in g["runtime"] if any(x["file"] in fs for x in b.get("locations") or [])
           or (not b.get("locations") and first)]
    if rts:
        out.append("Runtime errors from the game log (count = how many times):")
        for b in rts[:20]:
            loc = b.get("location")
            mine = [x for x in b.get("locations") or [] if x["file"] in fs] or ([loc] if loc else [])
            out.append(f"- [{b['count']}x] {b.get('exception') or b['kind']}: {(b.get('headline') if b.get('kind') == 'warning' else b.get('message', '')) or ''}"[:500]
                       + "".join(f"\n    points at {x['file']}:{x.get('line')}" for x in mine))
            raw = (b.get("text") or "").strip()
            if raw:   # the whole block: Harmony puts the real cause in inner exceptions
                out.append("    log text:\n" + "\n".join("      " + ln for ln in raw[:1800].splitlines()))
            else:
                for f in (b.get("frames") or [])[:6]:
                    out.append(f"      at {f['where']}")
    iss = [i for i in g["issues"] if i["file"] in fs]
    if iss:
        out.append("Static checks (string names that no longer match the game):")
        for i in iss:
            out.append(f"- {i['file']}:{i['line']} {i['message']}")
    ctx = analyze.api_context(g["game"], errs, rts, iss, g["idx"].files) if g.get("game") else g["context"]
    if ctx["hints"]:
        out.append("Hints from the current game assemblies:\n" + "\n".join("- " + h for h in ctx["hints"]))
    if ctx["types"]:
        out.append("Current game types involved (from sts2.dll and other references):\n" + "\n\n".join(ctx["types"]))
    out.append("Files:")
    for f in files:
        out.append(file_block(f, _norm(g["idx"].files[f]), g["per_file"].get(f, [])))
    return "\n\n".join(out)


def batches(files: list[str], sizes: dict[str, int]) -> list[list[str]]:
    """One request per file so each answer stays short; small files share one."""
    out: list[list[str]] = []
    cur: list[str] = []
    total = 0
    for f in files:
        sz = min(sizes.get(f, 0), MAX_FILE_CHARS + 4000)
        if cur and (total + sz > 12000 or total + sz > MAX_REQUEST_CHARS):
            out.append(cur)
            cur, total = [], 0
        cur.append(f)
        total += sz
    if cur:
        out.append(cur)
    return out[:MAX_REQUESTS]


async def _ask(st: dict, g: dict, group: list[str], instructions: str, first: bool,
               system: str = SYSTEM, prompt: str | None = None) -> dict:
    prompt = prompt if prompt is not None else build_prompt(st, g, group, instructions, first)
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    res = await chat_json(msgs, SCHEMA, "mod_fix", temperature=0.2, timeout=300, max_tokens=MAX_TOKENS,
                          model=settings.repair_model, reasoning=settings.repair_reasoning, hint=HINT)
    edits = check_edits(g["idx"].files, res.get("edits") or [], group)
    bad = [e for e in edits if e["error"]]
    if bad:   # one retry for edits whose find text did not match
        fb = "\n".join(f"- edit {i}: file {e['file']}: {e['error']}. find was:\n{e['find'][:600]}"
                       for i, e in enumerate(bad))
        msgs += [{"role": "assistant", "content": json.dumps(res, ensure_ascii=False)},
                 {"role": "user", "content": "These edits could not be applied:\n" + fb +
                  "\nReturn the full corrected JSON (all edits again), copying find text exactly."}]
        try:
            res2 = await chat_json(msgs, SCHEMA, "mod_fix", temperature=0.1, timeout=300, max_tokens=MAX_TOKENS,
                          model=settings.repair_model, reasoning=settings.repair_reasoning, hint=HINT)
            edits2 = check_edits(g["idx"].files, res2.get("edits") or [], group)
            if sum(1 for e in edits2 if not e["error"]) >= sum(1 for e in edits if not e["error"]):
                res, edits = res2, edits2
        except AIError:
            pass
    return {"res": res, "edits": edits}


async def propose(d: Path, runtime: list[dict], instructions: str = "", extra_files: list[str] | None = None) -> dict:
    st = workspace.load_state(d)
    g = gather(d, st, runtime, extra_files or [])
    files = sorted(g["per_file"], key=lambda f: -len(g["per_file"][f]))
    if not files:
        return {"id": "", "summary": "沒有編譯錯誤、log 裡沒有這個模組的錯誤、靜態檢查也沒發現問題。"
                "如果遊戲裡還是不對，請在「補充說明」寫你看到的狀況，或指定要看的檔案再試。",
                "edits": [], "unresolved": [], "issues": g["issues"]}
    if settings.ai_mock:
        return {"id": "", "summary": "目前是離線示範模式（STS2_AI_BASE_URL=mock），AI 不會修程式。請在 .env 設定真的 AI 端點，或直接在下面手動修改。",
                "edits": [], "unresolved": [], "issues": g["issues"]}
    sizes = {f: len(g["idx"].files[f]) for f in files}
    groups = batches(files, sizes)
    skipped = files[sum(len(x) for x in groups):]
    sem = asyncio.Semaphore(PARALLEL)

    async def one(i: int, group: list[str]):
        async with sem:
            try:
                return await _ask(st, g, group, instructions, i == 0)
            except AIError as e:
                return {"error": str(e)}

    results = await asyncio.gather(*(one(i, grp) for i, grp in enumerate(groups)))
    all_edits: list[dict] = []
    summaries, unresolved, failures = [], [], []
    for group, r in zip(groups, results):
        if "error" in r:
            failures.append({"files": group, "error": r["error"]})
            continue
        res = r["res"]
        all_edits += r["edits"]
        if res.get("summary"):
            summaries.append(str(res["summary"]))
        unresolved += [str(u) for u in res.get("unresolved") or []]
    if failures and len(failures) == len(groups):
        raise AIError(failures[0]["error"] + (f"（{len(groups)} 次請求都失敗）" if len(groups) > 1 else ""))
    for i, e in enumerate(all_edits):
        e["index"] = i
    if skipped:
        unresolved.append(f"一次最多看 {MAX_REQUESTS} 組檔案，這些這次沒看：{'、'.join(skipped)}。套用後再按一次可以繼續。")
    prop = {"id": uuid.uuid4().hex[:10], "created": time.time(), "summary": "\n".join(summaries),
            "edits": all_edits, "unresolved": unresolved, "failures": failures, "issues": g["issues"],
            "instructions": instructions, "requests": len(groups)}
    st = workspace.load_state(d)
    st["proposal"] = prop
    workspace.save_state(d, st)
    return prop


# ------------------------------------------------- change on request (modify)

CHANGE_SYSTEM = """You change a Slay the Spire 2 mod (C#, Godot 4 .NET, usually BaseLib and Harmony) the way the player
asks, e.g. make a card weaker, change a relic's numbers, remove or alter an effect. The source was decompiled from the
mod's DLL with ILSpy, so names of locals may be odd; do not tidy or reformat.

Rules:
- Change only what the request needs and keep everything else exactly as it is. Do not fix unrelated things.
- Numbers are usually set in a constructor, in dynamic variable definitions (e.g. `new DamageVar(10m)`,
  `new BlockVar(...)`, CanonicalVars) or fields; the upgrade amount is usually in an OnUpgrade/Upgrade method.
  Change the base value, and the upgrade too when the request implies it.
- The text shown in game lives in the mod's localization inside its pck, which you cannot edit. If the matched text
  below writes a number literally instead of using a variable such as {Damage}, say in "unresolved" that the shown text
  will still say the old number (give the key).
- Keep the code compiling: use only members already used in these files.
- Never change the mod id, class names, namespaces or localization keys.
- If the request is unclear or the place to change is not in the given files, explain in "unresolved" instead of guessing.
- Each edit: "file" (path exactly as given), "find" (text copied EXACTLY from the file, long enough to occur once),
  "replace" (new text), "reason" (one sentence in Traditional Chinese).
- "summary" and "unresolved" items are in Traditional Chinese.
Return JSON only."""

PICK_SYSTEM = """You pick which source files of a decompiled Slay the Spire 2 mod must be read and changed to do what the
player asks. You get the request, in-game names that matched the mod's localization, and an outline of every file.
Return JSON: {"files": [paths, most relevant first, at most 6, only from the list], "reason": "one sentence in Traditional Chinese"}."""

PICK_SCHEMA = {"type": "object", "properties": {"files": {"type": "array", "items": {"type": "string"}},
                                                "reason": {"type": "string"}}, "required": ["files"]}
MAX_CHANGE_FILES = 6
_MEMBER_RE = re.compile(r"^\s*(?:(?:public|private|protected|internal|override|static|virtual|async|sealed|abstract|new)\s+)+"
                        r"[\w<>\[\],.?\s]*?\b(?P<name>[A-Za-z_]\w*)\s*[({=;]", re.M)
_DECL_RE = re.compile(r"\b(?:class|struct|record|enum)\s+(?P<name>[A-Za-z_]\w*)(?:\s*:\s*(?P<base>[^{\n]+))?")
_TAG_RE = re.compile(r"\[/?\w+[^\]]*\]|\{[^}]*\}")


def _canon(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def outline(idx: "analyze.SourceIndex", limit: int = 400) -> list[str]:
    out = []
    for rel, text in list(idx.files.items())[:limit]:
        decls = [f"{m['name']}" + (f" : {m['base'].strip()[:60]}" if m["base"] else "") for m in _DECL_RE.finditer(text)][:3]
        members = list(dict.fromkeys(m["name"] for m in _MEMBER_RE.finditer(text)))[:12]
        out.append(f"- {rel}: {'; '.join(decls) or '(no types)'}" + (f" | {', '.join(members)}" if members else ""))
    return out


def loc_hits(pck: Path | None, text: str, limit: int = 12) -> list[dict]:
    """Localization entries whose shown text the player's request mentions
    (e.g. a card's Chinese name), so we know which class they mean."""
    if not pck:
        return []
    from ..importers import pck as pckmod
    try:
        files = pckmod.read_pack(pck).by_name()
    except (pckmod.PckError, OSError):
        return []
    low = text.lower()
    hits: list[dict] = []
    seen: set[str] = set()
    for name, e in files.items():
        if "/localization/" not in name or not name.endswith(".json"):
            continue
        try:
            data = json.loads(pckmod.read_file(pck, e).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        for key, val in data.items():
            if not isinstance(val, str) or key in seen:
                continue
            core = _TAG_RE.sub("", val).strip()
            if len(core) < 2 or len(core) > 40:
                continue
            ascii_only = core.isascii()
            if (ascii_only and len(core) >= 4 and core.lower() in low) or (not ascii_only and core in text):
                seen.add(key)
                hits.append({"key": key, "text": val, "file": name})
    hits.sort(key=lambda h: -len(_TAG_RE.sub("", h["text"])))
    hits = hits[:limit]
    # the other strings of the same thing (description shows whether numbers are variables)
    for h in hits:
        ent = h["key"].split(".")[0]
        try:
            data = json.loads(pckmod.read_file(pck, files[h["file"]]).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError, KeyError):
            data = {}
        h["related"] = {k: v for k, v in data.items() if isinstance(v, str) and k.split(".")[0] == ent and k != h["key"]}
    return hits


def files_for_hits(idx: "analyze.SourceIndex", hits: list[dict]) -> list[str]:
    out: list[str] = []
    for h in hits:
        ent = h["key"].split(".")[0]
        ent = ent.split("-", 1)[1] if "-" in ent else ent
        want = _canon(ent)
        if not want:
            continue
        for tname, rels in idx.simple.items():
            if _canon(tname) == want:
                out += [r for r in rels if r not in out]
    return out


def keyword_files(idx: "analyze.SourceIndex", text: str, limit: int = MAX_CHANGE_FILES) -> list[str]:
    words = {w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text)}
    scored = []
    for rel, src in idx.files.items():
        low = src.lower()
        score = sum(3 for w in words if w in rel.lower()) + sum(low.count(w) for w in words)
        if score:
            scored.append((score, rel))
    return [r for _s, r in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]


async def pick_files(st: dict, idx: "analyze.SourceIndex", instructions: str, hits: list[dict],
                     extra: list[str]) -> tuple[list[str], str]:
    chosen = [f for f in extra if f in idx.files]
    chosen += [f for f in files_for_hits(idx, hits) if f not in chosen]
    note = ""
    if len(chosen) < MAX_CHANGE_FILES and len(idx.files) > len(chosen):
        if len(idx.files) <= 3:
            chosen += [f for f in idx.files if f not in chosen]
        elif not settings.ai_mock:
            mod = st["mod"]
            prompt = "\n\n".join([
                f"Mod: {mod.get('name')} (id {mod.get('id')})",
                "Player's request:\n" + instructions.strip(),
                ("In-game names in the request (localization key = text):\n"
                 + "\n".join(f"- {h['key']} = {h['text']}" for h in hits)) if hits else "",
                ("Already chosen: " + ", ".join(chosen)) if chosen else "",
                "Files:\n" + "\n".join(outline(idx))])
            try:
                res = await chat_json([{"role": "system", "content": PICK_SYSTEM}, {"role": "user", "content": prompt}],
                                      PICK_SCHEMA, "pick_files", temperature=0.1, timeout=180, max_tokens=1024,
                                      model=settings.repair_model, reasoning=settings.repair_reasoning, hint=HINT)
                picked = [str(f).replace("\\", "/").lstrip("/") for f in res.get("files") or []]
                chosen += [f for f in picked if f in idx.files and f not in chosen]
                note = str(res.get("reason") or "")
            except AIError as e:
                note = f"AI 挑檔案失敗（{e}），改用關鍵字找"
        if len(chosen) < 1:
            chosen += [f for f in keyword_files(idx, instructions) if f not in chosen]
    return chosen[:MAX_CHANGE_FILES], note


def build_change_prompt(st: dict, idx: "analyze.SourceIndex", files: list[str], instructions: str, hits: list[dict]) -> str:
    mod = st["mod"]
    out = [f"Mod: {mod.get('name')} (id {mod.get('id')}, version {mod.get('version')}, assembly {mod.get('assembly')})",
           "What the player wants changed:\n" + instructions.strip()]
    if hits:
        lines = []
        for h in hits:
            lines.append(f"- {h['key']} = {h['text']}  ({h['file']})")
            for k, v in list(h.get("related", {}).items())[:6]:
                lines.append(f"    {k} = {v[:300]}")
        out.append("Localization entries the request refers to (read-only; in the pck):\n" + "\n".join(lines))
    out.append("Files:")
    for f in files:
        out.append(file_block(f, _norm(idx.files[f]), []))
    return "\n\n".join(out)


async def propose_change(d: Path, instructions: str, extra_files: list[str] | None = None) -> dict:
    """Edits that change the mod as the player describes (no errors needed)."""
    from . import art
    st = workspace.load_state(d)
    src = workspace.src_dir(d)
    workspace.clean_decompiled(src)
    idx = analyze.SourceIndex(src)
    hits = loc_hits(art.ws_pck(d, st), instructions)
    files, note = await pick_files(st, idx, instructions, hits, extra_files or [])
    base = {"mode": "modify", "matched": [{"key": h["key"], "text": h["text"]} for h in hits], "files": files,
            "pick_note": note, "issues": []}
    if settings.ai_mock:
        return base | {"id": "", "summary": "目前是離線示範模式（STS2_AI_BASE_URL=mock），AI 不會改程式。請在 AI 設定填真的端點，或直接在下面手動修改。",
                       "edits": [], "unresolved": []}
    if not files:
        return base | {"id": "", "summary": "找不到和你的描述有關的檔案。請在左邊點開要改的檔案再按一次，或在描述裡寫出卡片/遺物的名字。",
                       "edits": [], "unresolved": []}
    sizes = {f: len(idx.files[f]) for f in files}
    groups = batches(files, sizes)
    g = {"idx": idx}
    sem = asyncio.Semaphore(PARALLEL)

    async def one(group: list[str]):
        async with sem:
            try:
                return await _ask(st, g, group, instructions, True, CHANGE_SYSTEM,
                                  build_change_prompt(st, idx, group, instructions, hits))
            except AIError as e:
                return {"error": str(e)}

    results = await asyncio.gather(*(one(grp) for grp in groups))
    all_edits, summaries, unresolved, failures = [], [], [], []
    for group, r in zip(groups, results):
        if "error" in r:
            failures.append({"files": group, "error": r["error"]})
            continue
        all_edits += r["edits"]
        if r["res"].get("summary"):
            summaries.append(str(r["res"]["summary"]))
        unresolved += [str(u) for u in r["res"].get("unresolved") or []]
    if failures and len(failures) == len(groups):
        raise AIError(failures[0]["error"])
    for i, e in enumerate(all_edits):
        e["index"] = i
    prop = base | {"id": uuid.uuid4().hex[:10], "created": time.time(), "summary": "\n".join(summaries),
                   "edits": all_edits, "unresolved": unresolved, "failures": failures,
                   "instructions": instructions, "requests": len(groups)}
    st = workspace.load_state(d)
    st["proposal"] = prop
    workspace.save_state(d, st)
    return prop


def check_edits(files: dict[str, str], edits: list[dict], allowed: list[str]) -> list[dict]:
    """Validate each edit alone and attach a unified diff for the GUI."""
    out = []
    for i, e in enumerate(edits):
        f = str(e.get("file", "")).replace("\\", "/").lstrip("/")
        item = {"index": i, "file": f, "find": str(e.get("find", "")), "replace": str(e.get("replace", "")),
                "reason": str(e.get("reason", "")), "error": "", "diff": ""}
        if f not in files:
            item["error"] = "沒有這個檔案"
        else:
            text = _norm(files[f])
            r = locate_edit(text, item["find"])
            if isinstance(r, str):
                item["error"] = r
            else:
                new = text[:r[0]] + _norm(item["replace"]) + text[r[1]:]
                item["diff"] = "".join(difflib.unified_diff(text.splitlines(True), new.splitlines(True),
                                                            f"a/{f}", f"b/{f}", n=3))
                item["line"] = text.count("\n", 0, r[0]) + 1
        out.append(item)
    return out


def apply_proposal(d: Path, prop_id: str, indices: list[int]) -> dict:
    st = workspace.load_state(d)
    prop = st.get("proposal") or {}
    if not prop or prop.get("id") != prop_id:
        raise workspace.RepairError("這份修改建議已經過期，請重新請 AI 提出")
    chosen = [e for e in prop["edits"] if e["index"] in set(indices) and not e.get("error")]
    if not chosen:
        raise workspace.RepairError("沒有選到可以套用的修改")
    by_file: dict[str, list[dict]] = {}
    for e in chosen:
        by_file.setdefault(e["file"], []).append(e)
    changes, failed = {}, []
    for f, es in by_file.items():
        text = _norm(workspace.read_file(d, f))
        new, errs = apply_edits(text, es)
        failed += [f"{f}：{x}" for x in errs]
        if new != text:
            changes[f] = new
    if not changes:
        raise workspace.RepairError("修改都套不上：" + "；".join(failed))
    entry = workspace.write_files(d, changes, "ai", prop.get("summary", "")[:200])
    st = workspace.load_state(d)
    st.pop("proposal", None)
    workspace.save_state(d, st)
    return {"applied": len(chosen) - len(failed), "failed": failed, "history": entry}
