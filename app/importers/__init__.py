"""Import an existing mod into an editor project.

Supported inputs (folder or .zip):
  1. A mod exported by this editor (has sts2edit/project.json): lossless.
  2. A BaseLib-style C# source project: events/cards/relics are detected from
     the C# classes and localization JSON. Their text is editable; their code
     is kept as-is (managed=False) and the whole source tree is preserved, so
     new events are added next to the existing ones.
  3. A built mod (manifest .json + .dll + .pck, no source): the pck's
     localization is read (experimental) and the editor creates an *add-on*
     project that depends on the original mod. New events go in the add-on;
     text edits to existing events are written as localization overrides.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from ..models import (Card, Event, EventOption, EventPage, Manifest, ModProject,
                      Relic, to_upper_snake)
from . import pck

SKIP_DIRS = {"bin", "obj", ".godot", ".vs", ".idea", ".git", "node_modules", "sts2edit"}
CLASS_RE = re.compile(
    r"class\s+(\w+)\s*(\([^)]*\))?\s*:\s*(?:[\w.]+\.)?(Custom(?:Event|Card|Relic)Model)\s*(\(([^)]*)\))?")
NS_RE = re.compile(r"^\s*namespace\s+([\w.]+)", re.M)


@dataclass
class ImportResult:
    project: ModProject
    assets: dict[str, Path] = field(default_factory=dict)  # asset name -> file to copy
    source_tree: Path | None = None
    report: list[str] = field(default_factory=list)
    kind: str = ""


def extract_zip(zpath: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zpath) as z:
        for m in z.infolist():
            target = (dest / m.filename).resolve()
            if not str(target).startswith(str(dest.resolve())):
                raise ValueError(f"unsafe path in zip: {m.filename}")
        z.extractall(dest)
    # a zip often wraps everything in one folder
    entries = [e for e in dest.iterdir() if e.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest


def import_path(root: Path) -> ImportResult:
    root = root.resolve()
    if root.is_file() and root.suffix.lower() == ".zip":
        tmp = Path(tempfile.mkdtemp(prefix="sts2imp_"))
        root = extract_zip(root, tmp)
    if (root / "sts2edit" / "project.json").exists():
        return _import_own(root)
    if any(root.rglob("*.cs")):
        return _import_source(root)
    if any(root.glob("*.pck")):
        return _import_built(root)
    raise ValueError("找不到可辨識的模組：需要 sts2edit/project.json、C# 原始碼，或 .pck")


# ------------------------------------------------------------------ own

def _import_own(root: Path) -> ImportResult:
    p = ModProject.model_validate_json((root / "sts2edit" / "project.json").read_text(encoding="utf-8"))
    r = ImportResult(project=p, kind="editor")
    adir = root / "sts2edit" / "assets"
    if adir.exists():
        r.assets = {f.name: f for f in adir.iterdir() if f.is_file()}
    p.has_source_tree = True
    r.source_tree = root
    r.report.append(f"編輯器匯出的模組：{len(p.events)} 個事件、{len(p.cards)} 張卡、{len(p.relics)} 個遺物，完整還原")
    return r


# --------------------------------------------------------------- source

def _find_manifest(root: Path) -> dict:
    for f in sorted(root.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(d, dict) and "id" in d and ("has_dll" in d or "has_pck" in d):
            return d
    return {}


def _load_loc(root: Path) -> dict[str, dict[str, dict[str, str]]]:
    """lang -> file -> keys, from any */localization/<lang>/*.json"""
    out: dict[str, dict[str, dict[str, str]]] = {}
    for f in root.rglob("localization/*/*.json"):
        if any(part in SKIP_DIRS for part in f.relative_to(root).parts):
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(d, dict):
            out.setdefault(f.parent.name, {}).setdefault(f.name, {}).update(
                {k: v for k, v in d.items() if isinstance(v, str)})
    return out


def _guess_key(class_name: str, keys: set[str], default: str) -> str:
    """Find the localization id used for a class (BaseLib: PREFIX-SNAKE;
    other libraries differ)."""
    if default in keys:
        return default
    snake = to_upper_snake(class_name)
    cands = [k for k in keys if k == snake or k.endswith("-" + snake) or k.endswith("_" + snake)]
    return sorted(cands, key=len)[0] if cands else default


def _ids_in(loc: dict, fname: str) -> set[str]:
    ids = set()
    for files in loc.values():
        for k in files.get(fname, {}):
            ids.add(k.split(".", 1)[0])
    return ids


def _event_from_loc(ev: Event, key: str, loc: dict) -> None:
    pages: dict[str, EventPage] = {}
    for lang, files in loc.items():
        keys = files.get("events.json", {})
        if f"{key}.title" in keys:
            ev.title[lang] = keys[f"{key}.title"]
        for k, v in keys.items():
            m = re.fullmatch(re.escape(key) + r"\.pages\.(\w+)\.description", k)
            if m:
                pages.setdefault(m.group(1), EventPage(id=m.group(1))).description[lang] = v
                continue
            m = re.fullmatch(re.escape(key) + r"\.pages\.(\w+)\.options\.(\w+)\.(title|description)", k)
            if m:
                pg = pages.setdefault(m.group(1), EventPage(id=m.group(1)))
                opt = next((o for o in pg.options if o.id == m.group(2)), None)
                if not opt:
                    opt = EventOption(id=m.group(2))
                    pg.options.append(opt)
                getattr(opt, m.group(3))[lang] = v
    ev.pages = sorted(pages.values(), key=lambda p: 0 if p.id == "INITIAL" else 1)


def _import_source(root: Path) -> ImportResult:
    man = _find_manifest(root)
    mid = man.get("id") or root.name
    p = ModProject(manifest=Manifest(
        id=mid, name=man.get("name", mid), author=man.get("author", ""),
        description=man.get("description", ""), version=man.get("version", "0.1.0"),
        dependencies=[d if isinstance(d, str) else d.get("id", "") for d in man.get("dependencies", [])] or ["BaseLib"],
        affects_gameplay=man.get("affects_gameplay", True)))
    r = ImportResult(project=p, kind="source", source_tree=root)
    p.has_source_tree = True
    loc = _load_loc(root)
    if loc:
        p.languages = sorted(loc)
    ev_ids, card_ids, relic_ids = (_ids_in(loc, f) for f in ("events.json", "cards.json", "relics.json"))

    for cs in sorted(root.rglob("*.cs")):
        rel = cs.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        text = cs.read_text(encoding="utf-8-sig", errors="replace")
        ns_m = NS_RE.search(text)
        if ns_m and not p.namespace:
            p.namespace = ns_m.group(1)
        for m in CLASS_RE.finditer(text):
            cls, base, args = m.group(1), m.group(3), m.group(5) or ""
            if base == "CustomEventModel":
                ev = Event(id=cls, managed=False, source_file=str(rel))
                ev.loc_key = _guess_key(cls, ev_ids, p.entry_id(cls))
                _event_from_loc(ev, ev.loc_key, loc)
                if ev.loc_key == p.entry_id(cls):
                    ev.loc_key = None
                img = next(root.rglob(f"images/events/{p.key_of(ev).lower()}.png"), None)
                if img:
                    name = f"import_{img.name}"
                    r.assets[name] = img
                    ev.portrait = name
                p.events.append(ev)
            elif base == "CustomCardModel":
                c = Card(id=cls, managed=False, source_file=str(rel))
                a = re.match(r"\s*(\d+)\s*,\s*CardType\.(\w+)\s*,\s*CardRarity\.(\w+)\s*,\s*TargetType\.(\w+)", args)
                if a:
                    c.cost = int(a.group(1))
                    for attr, val in (("type", a.group(2)), ("rarity", a.group(3)), ("target", a.group(4))):
                        try:
                            setattr(c, attr, val)
                            Card.model_validate(c.model_dump())
                        except Exception:  # noqa: BLE001  (value outside the editor's enum)
                            pass
                dm = re.search(r"new\s+DamageVar\((\d+)", text)
                bm = re.search(r"new\s+BlockVar\((\d+)", text)
                c.damage = int(dm.group(1)) if dm else 0
                c.block = int(bm.group(1)) if bm else 0
                c.loc_key = _guess_key(cls, card_ids, p.entry_id(cls))
                for lang, files in loc.items():
                    k = files.get("cards.json", {})
                    c.title[lang] = k.get(f"{c.loc_key}.title", "")
                    c.description[lang] = k.get(f"{c.loc_key}.description", "")
                if c.loc_key == p.entry_id(cls):
                    c.loc_key = None
                img = next(root.rglob(f"images/cards/{cls}.png"), None) or \
                    next(root.rglob(f"images/cards/{p.key_of(c).lower()}.png"), None)
                if img:
                    r.assets[f"import_card_{cls}.png"] = img
                    c.art = f"import_card_{cls}.png"
                p.cards.append(c)
            elif base == "CustomRelicModel":
                rl = Relic(id=cls, managed=False, source_file=str(rel), trigger="passive")
                rm = re.search(r"RelicRarity\.(\w+)", text)
                if rm and rm.group(1) in ("Common", "Uncommon", "Rare", "Shop", "Event"):
                    rl.rarity = rm.group(1)  # type: ignore[assignment]
                rl.loc_key = _guess_key(cls, relic_ids, p.entry_id(cls))
                for lang, files in loc.items():
                    k = files.get("relics.json", {})
                    rl.title[lang] = k.get(f"{rl.loc_key}.title", "")
                    rl.description[lang] = k.get(f"{rl.loc_key}.description", "")
                    rl.flavor[lang] = k.get(f"{rl.loc_key}.flavor", "")
                if rl.loc_key == p.entry_id(cls):
                    rl.loc_key = None
                low = p.key_of(rl).lower()
                img = next(root.rglob(f"images/relics/{low}_big.png"), None) or \
                    next(root.rglob(f"images/relics/{low}.png"), None)
                if img:
                    r.assets[f"import_relic_{cls}.png"] = img
                    rl.icon = f"import_relic_{cls}.png"
                p.relics.append(rl)
    r.report.append(f"C# 原始碼模組 {mid}：找到 {len(p.events)} 個事件、{len(p.cards)} 張卡、{len(p.relics)} 個遺物")
    r.report.append("匯入的內容可改文字；程式碼保留原樣。新增的事件會和原有程式碼一起輸出。")
    return r


# ---------------------------------------------------------------- built

def _import_built(root: Path) -> ImportResult:
    man = _find_manifest(root)
    base_id = man.get("id") or root.name
    p = ModProject(manifest=Manifest(
        id=f"{base_id}Addon", name=f"{man.get('name', base_id)} Addon",
        author=man.get("author", ""), description=f"Add-on for {base_id}",
        dependencies=["BaseLib", base_id]))
    r = ImportResult(project=p, kind="built")
    loc: dict[str, dict[str, dict[str, str]]] = {}
    for pk in root.glob("*.pck"):
        try:
            files = pck.list_files(pk)
        except Exception as e:  # noqa: BLE001
            r.report.append(f"讀不了 {pk.name}：{e}")
            continue
        for name, ent in files.items():
            m = re.search(r"/localization/(\w+)/(\w+\.json)$", name)
            if not m:
                continue
            try:
                d = json.loads(pck.read_file(pk, ent).decode("utf-8-sig"))
            except Exception:  # noqa: BLE001
                continue
            loc.setdefault(m.group(1), {}).setdefault(m.group(2), {}).update(d)
    if loc:
        p.languages = sorted(loc)
    for key in sorted(_ids_in(loc, "events.json")):
        cls = re.sub(r"^.*?[-]", "", key)
        ev = Event(id="".join(w.capitalize() for w in cls.lower().split("_")) or "Imported",
                   managed=False, loc_key=key, notes=f"來自已編譯模組 {base_id}，只能改文字（輸出為覆寫）")
        _event_from_loc(ev, key, loc)
        p.events.append(ev)
    r.report.append(f"已編譯模組 {base_id}（沒有原始碼）：建立附加模組 {p.manifest.id}，依賴原模組")
    r.report.append(f"從 pck 讀到 {len(p.events)} 個事件的文字（實驗功能）。新事件會放進附加模組。")
    return r


def copy_assets(res: ImportResult, assets_dir: Path) -> None:
    for name, src in res.assets.items():
        shutil.copy2(src, assets_dir / name)


def copy_source(res: ImportResult, dest: Path) -> None:
    if not res.source_tree:
        return
    shutil.copytree(res.source_tree, dest, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(*SKIP_DIRS))
