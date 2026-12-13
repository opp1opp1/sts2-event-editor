"""Static checks on decompiled mod source and the context the AI needs.

The compiler catches most breakage, but not names passed as strings:
`[HarmonyPatch(typeof(Player), "Hit")]`, `AccessTools.Field(typeof(X), "_f")`,
`typeof(X).GetMethod("M")`, Harmony patch parameters (`int amount`,
`___field`). Those fail only when the game runs. Here they are checked
against the current game assemblies' metadata.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from . import metadata

TYPE_DECL_RE = re.compile(r"\b(?:class|struct|interface|enum|record)\s+(?P<name>[A-Za-z_]\w*)")
NS_RE = re.compile(r"^\s*namespace\s+(?P<ns>[\w.]+)\s*[;{]?", re.M)
USING_RE = re.compile(r"^\s*using\s+(?:static\s+)?(?P<ns>[\w.]+)\s*;", re.M)
HP_RE = re.compile(r"\[\s*(?:HarmonyLib\.)?HarmonyPatch\s*\((?P<args>[^\]]*)\)\s*\]")
TYPEOF_RE = re.compile(r"typeof\s*\(\s*(?:global::)?(?P<t>[\w.]+(?:<[^>]*>)?)\s*\)")
STR_RE = re.compile(r'"(?P<s>(?:[^"\\]|\\.)*)"')
NAMEOF_RE = re.compile(r"nameof\s*\(")
ACCESS_RE = re.compile(
    r"AccessTools\.(?P<fn>Method|DeclaredMethod|Field|DeclaredField|Property|DeclaredProperty|PropertyGetter|"
    r"PropertySetter|DeclaredPropertyGetter|DeclaredPropertySetter)\s*\(\s*typeof\s*\(\s*(?:global::)?(?P<t>[\w.]+)\s*\)\s*,\s*"
    r'"(?P<m>[^"]+)"')
FIELDREF_RE = re.compile(r"AccessTools\.FieldRefAccess\s*<\s*(?:global::)?(?P<t>[\w.]+)\s*,[^>]*>\s*\(\s*\"(?P<m>[^\"]+)\"")
REFLECT_RE = re.compile(r"typeof\s*\(\s*(?:global::)?(?P<t>[\w.]+)\s*\)\s*\.\s*Get(?P<fn>Method|Field|Property)\s*\(\s*\"(?P<m>[^\"]+)\"")
PATCH_NAMES = {"Prefix", "Postfix", "Transpiler", "Finalizer", "Cleanup", "Prepare", "TargetMethod", "TargetMethods"}
SPECIAL_PARAMS = {"__instance", "__result", "__state", "__args", "__originalMethod", "__runOriginal",
                  "__exception", "__resultRef"}
METHOD_DECL_RE = re.compile(
    r"(?P<attrs>(?:\[[^\]]*\]\s*)*)(?:public|private|internal|protected)?\s*static\s+[\w<>\[\],.? ]+?\s+"
    r"(?P<name>[A-Za-z_]\w*)\s*\((?P<params>(?:[^()]|\([^()]*\))*)\)", re.S)


# ----------------------------------------------------------- source index

class SourceIndex:
    def __init__(self, src: Path):
        self.src = src
        self.files: dict[str, str] = {}
        self.types: dict[str, str] = {}        # full type name -> rel file
        self.simple: dict[str, list[str]] = {}
        for p in sorted(src.rglob("*.cs")):
            rel = p.relative_to(src).as_posix()
            if rel.startswith(("obj/", "bin/")):
                continue
            text = p.read_text(encoding="utf-8-sig", errors="replace")
            self.files[rel] = text
            m = NS_RE.search(text)
            ns = m["ns"] if m else ""
            for t in TYPE_DECL_RE.finditer(text):
                full = f"{ns}.{t['name']}" if ns else t["name"]
                self.types.setdefault(full, rel)
                self.simple.setdefault(t["name"], []).append(rel)

    def locate(self, where: str) -> Optional[dict]:
        """'Ns.Type.Method' or 'Ns.Type+Nested.<Method>b__0' from a stack trace -> file + line."""
        w = re.sub(r"\[.*?\]", "", where).replace("+", ".").replace("/", ".").replace("::", ".")
        parts = [p for p in w.split(".") if p]
        for k in range(len(parts), 0, -1):
            tname = ".".join(parts[:k])
            rel = self.types.get(tname)
            if not rel and k == len(parts) - 1:
                rel = (self.simple.get(parts[k - 1]) or [None])[0]
            if rel:
                rest = parts[k:]
                meth = ""
                for r in rest:
                    mm = re.search(r"<(\w+)>", r)
                    meth = mm.group(1) if mm else re.sub(r"\W.*$", "", r)
                    if meth:
                        break
                line = None
                if meth:
                    if meth in (".ctor", "ctor"):
                        meth = parts[k - 1]
                    for i, l in enumerate(self.files[rel].splitlines(), 1):
                        if re.search(r"\b" + re.escape(meth) + r"\s*(?:<[^>]*>)?\s*\(", l) and not l.strip().startswith("//"):
                            line = i
                            break
                return {"file": rel, "line": line, "method": meth}
        return None


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


# ---------------------------------------------------------- metadata set

class Game:
    """Metadata of the game and library assemblies the mod is compiled against."""

    def __init__(self, ref_paths: list[str]):
        self.asms: list[metadata.Assembly] = []
        for p in ref_paths:
            a = metadata.load(Path(p))
            if a:
                self.asms.append(a)

    def find(self, name: str, usings: Optional[list[str]] = None) -> list[metadata.TypeInfo]:
        hits: list[metadata.TypeInfo] = []
        for a in self.asms:
            hits += a.find_type(name)
        if len(hits) > 1 and usings:
            pref = [t for t in hits if t.namespace in usings]
            if pref:
                return pref
        return hits

    def base_chain(self, t: metadata.TypeInfo, depth: int = 6) -> list[metadata.TypeInfo]:
        out = [t]
        cur = t
        for _ in range(depth):
            if not cur.base:
                break
            nxt = self.find(cur.base.split("<")[0])
            if not nxt:
                break
            cur = nxt[0]
            out.append(cur)
        return out

    def similar_types(self, name: str) -> list[metadata.TypeInfo]:
        out = []
        for a in self.asms:
            out += a.similar_types(name)
        return out[:5]

    @property
    def ready(self) -> bool:
        return bool(self.asms)


def _members(game: Game, t: metadata.TypeInfo) -> tuple[set, dict]:
    names: set[str] = set()
    methods: dict[str, list[metadata.Method]] = {}
    for x in game.base_chain(t):
        names |= x.member_names()
        for m in x.methods:
            methods.setdefault(m.name, []).append(m)
    return names, methods


def _issue(kind, file, line, message, **kw) -> dict:
    return {"kind": kind, "file": file, "line": line, "message": message, **kw}


def check_member(game: Game, tname: str, member: str, usings: list[str], what: str,
                 file: str, line: int, kind: str = "reflection_member") -> Optional[dict]:
    ts = game.find(tname, usings)
    if not ts:
        return None                      # not a game type (the mod's own, or framework)
    t = ts[0]
    names, methods = _members(game, t)
    getter = member if what != "getter" else f"get_{member}"
    if member in names or getter in names or f"get_{member}" in names or f"set_{member}" in names:
        return None
    sugg = metadata.similar_members(t, member)
    return _issue(kind, file, line,
                  f"{t.full} 裡已經沒有 {member}" + (f"；名字相近的有 {', '.join(sugg)}" if sugg else ""),
                  type=t.full, member=member, suggestions=sugg)


def _patch_targets(attr_args: str) -> tuple[Optional[str], Optional[str], bool]:
    """(type, member, member_is_checked_by_compiler)"""
    t = TYPEOF_RE.search(attr_args)
    rest = attr_args[t.end():] if t else attr_args
    nameof = bool(NAMEOF_RE.search(rest.split(",")[0] if t else rest))
    s = STR_RE.search(rest)
    member = s["s"] if s and not nameof else None
    return (t["t"] if t else None), member, nameof


def static_checks(idx: SourceIndex, game: Game) -> list[dict]:
    issues: list[dict] = []
    if not game.ready:
        return issues
    for rel, text in idx.files.items():
        usings = [m["ns"] for m in USING_RE.finditer(text)]
        ns = NS_RE.search(text)
        if ns:
            usings.append(ns["ns"])
        # reflection by name
        for rx, what in ((ACCESS_RE, None), (FIELDREF_RE, "field"), (REFLECT_RE, None)):
            for m in rx.finditer(text):
                fn = m.groupdict().get("fn") or ""
                w = "getter" if "Getter" in fn else what
                iss = check_member(game, m["t"], m["m"], usings, w or "", rel, line_of(text, m.start()))
                if iss:
                    issues.append(iss)
        # Harmony patches: class-level attribute + method-level attributes
        for cm in re.finditer(r"(?P<attrs>(?:\[[^\]]*\]\s*)+)(?:public|internal|private)?\s*(?:static\s+)?(?:sealed\s+)?class\s+(?P<name>\w+)", text):
            cls_type = cls_member = None
            for a in HP_RE.finditer(cm["attrs"]):
                t, mem, _ = _patch_targets(a["args"])
                cls_type = t or cls_type
                cls_member = mem or cls_member
            if not cls_type and not cls_member:
                continue
            body_start = cm.end()
            nxt = re.search(r"\n(?:public|internal|private)?\s*(?:static\s+)?(?:sealed\s+)?class\s+\w+", text[body_start:])
            body = text[body_start: body_start + nxt.start()] if nxt else text[body_start:]
            seen_method = False
            for mm in METHOD_DECL_RE.finditer(body):
                m_type, m_member = cls_type, cls_member
                for a in HP_RE.finditer(mm["attrs"]):
                    t, mem, _ = _patch_targets(a["args"])
                    m_type = t or m_type
                    m_member = mem or m_member
                is_patch = mm["name"] in PATCH_NAMES or re.search(r"Harmony(?:Prefix|Postfix|Transpiler|Finalizer)", mm["attrs"])
                if not is_patch:
                    continue
                seen_method = True
                line = line_of(text, body_start + mm.start("name"))
                if mm["name"] in ("TargetMethod", "TargetMethods", "Prepare", "Cleanup"):
                    continue
                issues += check_patch(game, m_type, m_member, mm["params"], usings, rel, line, "getter" in mm["attrs"].lower())
            if not seen_method and cls_type and cls_member:
                iss = check_member(game, cls_type, cls_member, usings, "", rel, line_of(text, cm.start()), "harmony_target")
                if iss:
                    issues.append(iss)
    # one issue per place
    uniq, seen = [], set()
    for i in issues:
        k = (i["file"], i["line"], i["message"])
        if k not in seen:
            seen.add(k)
            uniq.append(i)
    return uniq


def split_params(params: str) -> list[str]:
    """'Dictionary<A, B> d, int x = 1, string[] args' -> one item per parameter
    (commas inside <>, (), [] and quotes don't split)."""
    out, depth, cur, quote = [], 0, [], ""
    for ch in params:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "<([{":
            depth += 1
        elif ch in ">)]}":
            depth -= 1
        elif ch == "," and depth <= 0:
            out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur).strip())
    return [x for x in out if x]


def check_patch(game: Game, tname: Optional[str], member: Optional[str], params: str, usings: list[str],
                file: str, line: int, getter: bool) -> list[dict]:
    if not tname:
        return []
    ts = game.find(tname, usings)
    if not ts:
        return []
    t = ts[0]
    names, methods = _members(game, t)
    out = []
    targets: list[metadata.Method] = []
    if member:
        cand = [member, f"get_{member}", f"set_{member}"]
        if not any(c in names for c in cand):
            sugg = metadata.similar_members(t, member)
            out.append(_issue("harmony_target", file, line,
                              f"Harmony 要修補的 {t.full}.{member} 已經不存在" + (f"；名字相近的有 {', '.join(sugg)}" if sugg else ""),
                              type=t.full, member=member, suggestions=sugg))
            return out
        targets = methods.get(f"get_{member}" if getter else member, []) or methods.get(member, [])
    if not targets:
        return out
    fields = set()
    for x in game.base_chain(t):
        fields |= {f[0] for f in x.fields}
    tparams = {n for m in targets for _, n in m.params}
    for p in split_params(params):
        arg = re.search(r"\[\s*HarmonyArgument\s*\(\s*(?:\"(?P<n>\w+)\"|(?P<i>\d+))", p)
        p = re.sub(r"^\s*(?:\[[^\]]*\]\s*)+", "", p)      # attributes in front, not array brackets
        pname = p.split("=")[0].strip().split()[-1] if p.split() else ""
        if arg:                                             # [HarmonyArgument] renames the parameter
            if arg["i"] is not None:
                continue
            pname = arg["n"]
        if not pname or pname in SPECIAL_PARAMS or re.fullmatch(r"__\d+", pname):
            continue
        if pname.startswith("___"):
            f = pname[3:]
            if f not in fields:
                sugg = [s for s in metadata.similar_members(t, f) if s in fields]
                out.append(_issue("harmony_param", file, line,
                                  f"修補方法的參數 {pname} 要讀 {t.full} 的欄位 {f}，但這個欄位已經不存在"
                                  + (f"；名字相近的有 {', '.join(sugg)}" if sugg else ""),
                                  type=t.full, member=f, suggestions=sugg))
            continue
        if pname not in tparams:
            sig = "；".join(m.sig() for m in targets[:3])
            out.append(_issue("harmony_param", file, line,
                              f"修補方法的參數 {pname} 在 {t.full}.{member} 裡找不到（現在的簽名：{sig}）",
                              type=t.full, member=member or "", suggestions=sorted(tparams)))
    return out


# ------------------------------------------------------------- AI context

QUOTED_RE = re.compile(r"'([^']+)'")
COMMON = {"int", "string", "bool", "object", "void", "float", "double", "long", "var", "System", "List", "Dictionary",
          "Task", "Action", "Func", "IEnumerable"}


def _type_candidates(s: str) -> list[str]:
    s = s.split("(")[0].replace("global::", "").strip()
    s = re.sub(r"<.*?>", "", s)
    parts = [p for p in re.split(r"[.+/]", s) if p]
    out = []
    for k in range(len(parts), 0, -1):
        out.append(".".join(parts[:k]))
    return out


def api_context(game: Game, errors: list[dict], runtime: list[dict], issues: list[dict],
                files: dict[str, str], max_chars: int = 30000) -> dict:
    """Types the broken code touches, as they look in the current game, plus
    where missing types / members probably went."""
    wanted: list[str] = []
    hints: list[str] = []

    def want(name: str):
        if name and name not in wanted:
            wanted.append(name)

    for e in errors:
        msg = e.get("message", "")
        for q in QUOTED_RE.findall(msg):
            for c in _type_candidates(q):
                if c.split(".")[-1] in COMMON:
                    continue
                if game.find(c):
                    want(game.find(c)[0].full)
                    break
        m = re.search(r"type or namespace name '(\w+)'", msg)
        if m:
            name = m.group(1)
            hits = game.find(name)
            if hits:
                hints.append(f"Type '{name}' exists as: " + ", ".join(t.full for t in hits[:4]) + " (namespace changed? add the using)")
                for t in hits[:2]:
                    want(t.full)
            else:
                sim = game.similar_types(name)
                if sim:
                    hints.append(f"Type '{name}' not found in the game. Similar names: " + ", ".join(t.full for t in sim))
        m = re.search(r"'([\w.<>`]+)' does not contain a definition for '(\w+)'", msg)
        if m:
            ts = game.find(m.group(1))
            if ts:
                sug = metadata.similar_members(ts[0], m.group(2))
                hints.append(f"{ts[0].full}.{m.group(2)} is gone. Similar members: {', '.join(sug) or '(none)'}")
        src = e.get("source", "")
        for ident in re.findall(r"\b([A-Z]\w+)\s*\.", src):
            if ident not in COMMON and game.find(ident):
                want(game.find(ident)[0].full)
    for b in runtime:
        for mi in b.get("missing", []):
            if mi.get("type"):
                ts = game.find(mi["type"])
                if ts:
                    want(ts[0].full)
                    if mi.get("member"):
                        sug = metadata.similar_members(ts[0], mi["member"])
                        hints.append(f"Runtime: {mi['signature']} is missing. Similar members now: {', '.join(sug) or '(none)'}")
                else:
                    sim = game.similar_types(mi["type"])
                    hints.append(f"Runtime: type {mi['type']} not found" + (f"; similar: {', '.join(t.full for t in sim)}" if sim else ""))
        for mm in re.finditer(r"(?:method|in method)\s+[\w.]+\s+([\w.]+)::(\w+)", b.get("text", "")):
            ts = game.find(mm.group(1))
            if ts:
                want(ts[0].full)
    for i in issues:
        if i.get("type"):
            want(i["type"])
    out, total = [], 0
    for name in wanted[:40]:
        ts = game.find(name)
        if not ts:
            continue
        d = ts[0].describe(limit=80)
        if total + len(d) > max_chars:
            break
        out.append(d)
        total += len(d)
    return {"types": out, "hints": list(dict.fromkeys(hints))[:40]}


def live_errors(errors: list[dict], idx: "SourceIndex") -> tuple[list[dict], list[dict]]:
    """Split the last build's errors into ones still in the code and ones whose
    source line is gone (fixed by hand, by an applied edit or by the automatic
    decompiler cleanup since that build)."""
    live, stale = [], []
    squash = lambda t: re.sub(r"\s+", "", t or "")  # noqa: E731
    for e in errors:
        if e.get("kind", "error") != "error":
            continue
        text = idx.files.get(e.get("file") or "")
        src = squash(e.get("source"))
        if text is not None and src and src not in squash(text):
            stale.append(e)
        else:
            live.append(e)
    return live, stale
