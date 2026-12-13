"""What a decompiled mod contains: cards, relics, events, powers and potions,
recognized from the decompiled C# and the localization JSON in its pck, so they
can be edited item by item like the editor's own mods.

- Numbers that are literals in the code (card cost, `new DamageVar(12m, ...)`,
  `DynamicVars.Damage.UpgradeValueBy(4m)`, `EnergyCost.UpgradeBy(-1)`, ...) are
  edited in the C# source; the mod then needs a compile.
- Text (names, descriptions, event pages) lives in the pck's localization JSON;
  edits are kept in the workspace state and written into the rebuilt pck.
- Anything else (new maps, rest-site options, ancients, Harmony patches, ...)
  is listed by class name only; those are changed with the AI by description.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from ..importers import pck as pckmod
from ..models import to_upper_snake
from . import workspace

KIND_TXT = {"card": "卡片", "relic": "遺物", "event": "事件", "power": "能力", "potion": "藥水", "other": "其他"}
# terminal base type (outside the mod) -> kind; checked with endswith
BASE_KINDS = [("CardModel", "card"), ("RelicModel", "relic"), ("EventModel", "event"),
              ("PowerModel", "power"), ("PotionModel", "potion")]
LOC_FILES = {"card": "cards", "relic": "relics", "event": "events", "power": "powers", "potion": "potions"}
VAR_TXT = {"DamageVar": "傷害", "BlockVar": "格擋", "CardsVar": "張數", "EnergyVar": "能量", "HealVar": "回復",
           "GoldVar": "金幣", "HpLossVar": "失去生命", "MaxHpVar": "最大生命", "RepeatVar": "次數",
           "CalculatedDamageVar": "傷害", "CalculatedBlockVar": "格擋", "StarsVar": "星星", "ForgeVar": "鍛造"}
NUM = r"-?\d+(?:\.\d+)?"
CLASS_RE = re.compile(r"^[ \t]*((?:(?:public|internal|private|protected|sealed|abstract|static|partial|unsafe|file)\s+)*)"
                      r"class\s+(\w+)(?:<[^>{]*>)?(?:\s*\([^)]*\))?\s*:\s*([\w.]+(?:<[^>{]*>)?)", re.M)
CTOR_RE = re.compile(r"\bbase\(\s*(" + NUM + r")\s*,\s*CardType\.(\w+)\s*,\s*CardRarity\.(\w+)\s*,\s*TargetType\.(\w+)")
HDR_CTOR_RE = re.compile(r"\(\s*(" + NUM + r")\s*,\s*CardType\.(\w+)\s*,\s*CardRarity\.(\w+)\s*,\s*TargetType\.(\w+)")
VAR_RE = re.compile(r"\bnew\s+(\w*Var)(?:<([\w.]+)>)?\(\s*(?:\"(\w+)\"\s*,\s*)?(" + NUM + r")(m?)\b")
UPG_RE = re.compile(r"DynamicVars(?:\.(\w+)|\[\"(\w+)\"\])\.UpgradeValueBy\(\s*(" + NUM + r")(m?)\s*\)")
COST_UPG_RE = re.compile(r"EnergyCost\.UpgradeBy\(\s*(-?\d+)\s*\)")
RARITY_RE = re.compile(r"\b(Relic|Potion)Rarity\.(\w+)")


class ContentError(ValueError):
    pass


# ------------------------------------------------------------------ C# side

def _skip_literal(text: str, i: int) -> int:
    """i at a quote: index after the string/char literal (verbatim and plain)."""
    q = text[i]
    verbatim = i > 0 and text[i - 1] == "@"
    i += 1
    while i < len(text):
        c = text[i]
        if verbatim and c == '"':
            if i + 1 < len(text) and text[i + 1] == '"':
                i += 2
                continue
            return i + 1
        if not verbatim and c == "\\":
            i += 2
            continue
        if c == q:
            return i + 1
        i += 1
    return i


def class_body(text: str, start: int) -> tuple[int, int]:
    """(open brace, end) of the class whose header starts at start."""
    i = text.find("{", start)
    if i < 0:
        return start, start
    depth, j = 0, i
    while j < len(text):
        c = text[j]
        if c in "\"'":
            j = _skip_literal(text, j)
            continue
        if text.startswith("//", j):
            k = text.find("\n", j)
            j = len(text) if k < 0 else k
            continue
        if text.startswith("/*", j):
            k = text.find("*/", j + 2)
            j = len(text) if k < 0 else k + 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i, j + 1
        j += 1
    return i, len(text)


def _short(t: str) -> str:
    return re.sub(r"<.*", "", t).rsplit(".", 1)[-1]


def scan_classes(src: Path) -> list[dict]:
    out = []
    for cs in sorted(src.rglob("*.cs")):
        rel = cs.relative_to(src).as_posix()
        if rel.startswith(("obj/", "bin/")):
            continue
        text = cs.read_text(encoding="utf-8-sig", errors="replace")
        for m in CLASS_RE.finditer(text):
            o, e = class_body(text, m.end())
            out.append({"name": m.group(2), "base": _short(m.group(3)), "file": rel, "abstract": "abstract" in m.group(1),
                        "header": (m.start(), o), "body": (o, e)})
    return out


def _kind_of(c: dict, by_name: dict) -> tuple[str, str]:
    seen, base = set(), c["base"]
    while base in by_name and base not in seen:   # through the mod's own base classes
        seen.add(base)
        base = by_name[base]["base"]
    for suffix, kind in BASE_KINDS:
        if base.endswith(suffix):
            return kind, base
    return "", base


def _numbers(text: str, c: dict) -> tuple[list[dict], dict]:
    """Editable literals of one class, each with a stable key and its span in the file."""
    nums, info = [], {}
    h0, h1 = c["header"]
    b0, b1 = c["body"]
    m = CTOR_RE.search(text, b0, b1) or HDR_CTOR_RE.search(text, h0, h1)
    if m:
        nums.append({"key": "cost", "label": "費用", "value": m.group(1), "span": m.span(1), "int": True})
        info.update(type=m.group(2), rarity=m.group(3), target=m.group(4))
    for i, v in enumerate(VAR_RE.finditer(text, b0, b1)):
        typ, gen, name = v.group(1), v.group(2), v.group(3)
        label = VAR_TXT.get(name + "Var", name) if name else (_short(gen) if gen else VAR_TXT.get(typ, typ.removesuffix("Var") or typ))
        nums.append({"key": f"var{i}", "label": label, "var": name or (_short(gen) if gen else typ.removesuffix("Var")),
                     "value": v.group(4), "span": v.span(4), "int": not v.group(5) and "." not in v.group(4)})
    for i, u in enumerate(UPG_RE.finditer(text, b0, b1)):
        name = u.group(1) or u.group(2)
        nums.append({"key": f"upg{i}", "label": f"升級後 {VAR_TXT.get(name + 'Var', name)} 增加", "upgrade": True,
                     "value": u.group(3), "span": u.span(3), "int": not u.group(4) and "." not in u.group(3)})
    for i, u in enumerate(COST_UPG_RE.finditer(text, b0, b1)):
        nums.append({"key": f"costupg{i}", "label": "升級後費用增減", "upgrade": True,
                     "value": u.group(1), "span": u.span(1), "int": True})
    r = RARITY_RE.search(text, b0, b1)
    if r:
        info["rarity"] = r.group(2)
    return nums, info


# ------------------------------------------------------------------ pck side

def _loc_entries(pck: Optional[Path]) -> tuple[dict, list[str]]:
    """id -> {"file": "cards", "langs": {lang: {"path": pck path, "fields": {field: text}}}}"""
    ids: dict[str, dict] = {}
    notes: list[str] = []
    if not pck:
        return ids, notes
    try:
        pack = pckmod.read_pack(pck)
    except pckmod.PckError as e:
        return ids, [f"讀不了 pck 裡的文字：{e}"]
    for name, ent in pack.by_name().items():
        m = re.search(r"/localization/([\w-]+)/([\w-]+)\.json$", name)
        if not m:
            continue
        try:
            data = json.loads(pckmod.read_file(pck, ent).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            notes.append(f"{name} 不是正常的 JSON，略過")
            continue
        if not isinstance(data, dict):
            continue
        lang, fname = m.group(1), m.group(2)
        for k, v in data.items():
            if not isinstance(v, str) or "." not in k:
                continue
            eid, field = k.split(".", 1)
            e = ids.setdefault(eid, {"file": fname, "langs": {}})
            e["langs"].setdefault(lang, {"path": name, "fields": {}})["fields"][field] = v
    return ids, notes


def _match_id(cls: str, kind: str, ids: dict) -> Optional[str]:
    snake = to_upper_snake(cls)
    cands = [k for k in ids if k == snake or k.endswith("-" + snake) or k.endswith("_" + snake) or k.upper() == cls.upper()]
    if not cands:
        return None
    want = LOC_FILES.get(kind)
    return sorted(cands, key=lambda k: (ids[k]["file"] != want, len(k)))[0]


def _kind_from_file(fname: str) -> str:
    for kind, f in LOC_FILES.items():
        if fname == f:
            return kind
    return "other"


# ------------------------------------------------------------------ pictures

IMG_EXT_RE = re.compile(r"\.(png|jpe?g|webp|svg|tga|bmp|tres|ctex)$")
STR_RE = re.compile(r'(\$@|@\$|\$|@)?"((?:[^"\\\n]|\\.)*)"')
KIND_SUFFIX = re.compile(r"(card|relic|potion|power|event|model)$")
IMG_AFFIX = re.compile(r"(?:[_\-. ](?:big|small|outline|atlas|portrait|icon|art|image|img|hd|lg|sm|\d+x\d*))+$")
IMG_PREFIX = re.compile(r"^(?:card|relic|potion|power|event|icon|portrait)[_\-]")
GENERIC_STEMS = {"portrait", "icon", "image", "img", "art", "big", "small", "main", "card", "relic", "potion", "power", "event", "default", "base"}
IMAGE_SRC_TXT = {"code": "程式碼裡寫的路徑", "name": "名字相同", "manual": "你手動選的"}


def _compact(s: str) -> str:
    return re.sub(r"[\W_]", "", s.lower())


def _long_enough(k: str) -> bool:
    """Latin names need 4 letters to mean anything; 2 Chinese/Japanese characters do."""
    return len(k) >= (4 if k.isascii() else 2)


def _name_keys(cls: str, loc_id: Optional[str], text: Optional[dict] = None) -> set[str]:
    """Compact forms of the item's names: IronHeartCard, IRON_HEART_CARD, COOLMOD-IRON_HEART,
    and its titles in every language (pictures named 人理之剑.png or sword_of_humanity.png)."""
    raw = {cls}
    if loc_id:
        raw.add(loc_id.split("-", 1)[-1])
    for rows in (text or {}).values():
        raw |= {r["original"] for r in rows if r["field"] == "title" and r.get("original")}
    keys = set()
    for r in raw:
        c = _compact(r)
        keys |= {c, KIND_SUFFIX.sub("", c)}
    return {k for k in keys if _long_enough(k)}


def _image_index(images: list[dict]) -> list[dict]:
    """Per picture: its path without res://, path without extension, and compact name keys."""
    out = []
    for it in images:
        path = it["id"].replace("res://", "", 1)
        low = path.lower()
        stem_path = IMG_EXT_RE.sub("", low)
        parts = stem_path.split("/")
        stem = parts[-1]
        keys = set()
        for st in {stem, IMG_AFFIX.sub("", stem), IMG_PREFIX.sub("", stem), IMG_PREFIX.sub("", IMG_AFFIX.sub("", stem))}:
            c = _compact(st)
            if c in GENERIC_STEMS or not _long_enough(c) and len(c) < 3:
                if len(parts) > 1:      # .../iron_heart/portrait.png: the folder names it
                    keys.add(_compact(parts[-2]))
                continue
            keys |= {c, KIND_SUFFIX.sub("", c)}
        out.append({"id": it["id"], "path": low, "stem_path": stem_path, "keys": {k for k in keys if len(k) >= 3 or not k.isascii() and len(k) >= 2},
                    "stem": stem})
    return out


def _code_strings(text: str, spans: list[tuple[int, int]]) -> list[str]:
    out = []
    for a, b in spans:
        for m in STR_RE.finditer(text, a, b):
            v = m.group(2)
            if "/" not in v and not IMG_EXT_RE.search(v.lower()):
                continue
            if "$" in (m.group(1) or ""):
                v = re.sub(r"\{[^{}]*\}", "\x00", v)   # interpolation hole
            out.append(v.lower().replace("res://", "", 1).lstrip("/"))
    return out


def _images_from_code(strings: list[str], index: list[dict], keys: set[str]) -> list[str]:
    hits: list[str] = []
    for s in strings:
        if "\x00" in s:
            if len(s.replace("\x00", "")) < 4:
                continue
            pat = re.compile("(?:^|.*/)" + ".*".join(re.escape(x) for x in s.split("\x00"))
                             + ("" if IMG_EXT_RE.search(s) else r"(\.[a-z]+)?") + "$")
            found = [x for x in index if pat.match(x["path"])]
            near = [x for x in found if x["keys"] & keys]
            found = near or (found if len(found) == 1 else [])
        elif IMG_EXT_RE.search(s):
            found = [x for x in index if x["path"] == s or x["path"].endswith("/" + s)]
        else:
            s2 = s.rstrip("/")
            found = [x for x in index if x["stem_path"] == s2 or x["stem_path"].endswith("/" + s2)]
        hits += [x["id"] for x in found if x["id"] not in hits]
    return hits


def _grams(k: str) -> set[str]:
    k = f"^{k}$"
    n = 3 if k.isascii() else 2
    return {k[i:i + n] for i in range(len(k) - n + 1)}


_GRAM_CACHE: dict[int, dict] = {}


def _gram_map(index: list[dict]) -> dict:
    """three-letter piece -> {(picture id, key)}; built once per picture list."""
    m = _GRAM_CACHE.get(id(index))
    if m is None or m.get("\x00") is not index:
        m = {"\x00": index}
        for x in index:
            for xk in x["keys"]:
                for g in _grams(xk):
                    m.setdefault(g, set()).add((x["id"], xk))
        _GRAM_CACHE.clear()
        _GRAM_CACHE[id(index)] = m
    return m


def _match_images(keys: set[str], strings: list[str], index: list[dict], links: dict, item_id: str) -> dict:
    """{"images": [...], "image_src": code|name|manual|"", "image_guess": [...]} for one item."""
    if item_id in links:
        have = {x["id"] for x in index}
        return {"images": [i for i in links[item_id] if i in have], "image_src": "manual", "image_guess": []}
    found = _images_from_code(strings, index, keys) if strings else []
    if found:
        return {"images": found, "image_src": "code", "image_guess": []}
    found = [x["id"] for x in index if x["keys"] & keys]
    if found:
        return {"images": found, "image_src": "name", "image_guess": []}
    # nothing: offer the closest names (shared three-letter pieces)
    scores: dict[str, float] = {}
    for k in keys:
        kg = _grams(k)
        if not kg:
            continue
        shared: dict[tuple[str, str], int] = {}
        for g in kg:
            for ref in _gram_map(index).get(g, ()):
                shared[ref] = shared.get(ref, 0) + 1
        for (iid, xk), n in shared.items():
            dice = 2 * n / (len(kg) + len(_grams(xk)))
            if dice > scores.get(iid, 0):
                scores[iid] = dice
    scored = sorted(((v, i) for i, v in scores.items() if v >= 0.5), key=lambda t: -t[0])
    return {"images": [], "image_src": "", "image_guess": [i for _, i in scored[:6]]}


def _image_note(item: dict, n_images: int) -> str:
    if item["images"] or item["kind"] == "other":
        return ""
    if not n_images:
        return "這個模組的 pck 裡沒有圖片，美術可能放在別的檔案或模組裡。"
    names = sorted({item["class"], (item.get("loc_id") or "").split("-", 1)[-1]} - {""})
    return (f"pck 裡 {n_images} 張圖都沒有叫 {'、'.join(names)} 的，程式碼裡也沒找到寫死的圖片路徑"
            "（可能是從設定檔或別的類別算出來的）。可以從下面挑一張配對。")


# ------------------------------------------------------------------ public

def scan(d: Path, st: dict) -> dict:
    from . import art   # late import: art imports workspace
    pck = art.ws_pck(d, st)
    loc, notes = _loc_entries(pck)
    edits = st.get("text") or {}
    try:
        images = art.ws_images(d, st)["images"]
    except Exception:  # noqa: BLE001 - pictures are optional here
        images = []
    index = _image_index(images)
    links = st.get("image_links") or {}
    items: list[dict] = []
    used: set[str] = set()
    src = workspace.src_dir(d)
    if st.get("code", True) and src.is_dir():
        classes = scan_classes(src)
        by_name = {c["name"]: c for c in classes}
        texts: dict[str, str] = {}
        for c in classes:
            if c["abstract"] or c["name"].startswith("<"):
                continue
            kind, terminal = _kind_of(c, by_name)
            if not kind:
                if terminal.endswith("Model") or c["base"].endswith("Model"):
                    items.append({"id": f"other:{c['name']}", "kind": "other", "class": c["name"], "base": terminal,
                                  "file": c["file"], "numbers": [], "text": {}, "images": [], "image_src": "", "image_guess": []})
                continue
            text = texts.setdefault(c["file"], (src / c["file"]).read_text(encoding="utf-8-sig", errors="replace"))
            nums, info = _numbers(text, c)
            for n in nums:
                n.pop("span")
            lid = _match_id(c["name"], kind, loc)
            if lid:
                used.add(lid)
            strings = _code_strings(text, [c["body"]])
            seen, base = set(), c["base"]
            while base in by_name and base not in seen:   # paths built in the mod's own base classes
                seen.add(base)
                b = by_name[base]
                btext = texts.setdefault(b["file"], (src / b["file"]).read_text(encoding="utf-8-sig", errors="replace"))
                strings += [x for x in _code_strings(btext, [b["body"]]) if "\x00" in x]
                base = b["base"]
            iid = f"{kind}:{c['name']}"
            tv = _text_view(lid, loc.get(lid), edits) if lid else {}
            items.append({"id": iid, "kind": kind, "class": c["name"], "base": terminal,
                          "file": c["file"], "numbers": nums, "info": info, "loc_id": lid or "", "text": tv,
                          **_match_images(_name_keys(c["name"], lid, tv), strings, index, links, iid)})
    # text that no class claimed (pck-only mods, unusual class names)
    for lid, e in sorted(loc.items()):
        if lid in used:
            continue
        kind = _kind_from_file(e["file"])
        if kind == "other" and e["file"] not in ("ancients", "monsters", "encounters", "characters", "orbs", "enchantments"):
            continue   # ui strings, settings, ...: not an item
        tv = _text_view(lid, e, edits)
        items.append({"id": f"text:{lid}", "kind": kind, "class": "", "base": "", "file": "", "numbers": [], "info": {},
                      "loc_id": lid, "loc_file": e["file"], "text": tv,
                      **_match_images(_name_keys(lid.split("-", 1)[-1], lid, tv), [], index, links, f"text:{lid}")})
    order = list(KIND_TXT)
    items.sort(key=lambda x: (order.index(x["kind"]), _title(x).lower()))
    counts = {k: sum(1 for x in items if x["kind"] == k) for k in KIND_TXT}
    for x in items:
        x["image_note"] = _image_note(x, len(images))
    real = [x for x in items if x["kind"] != "other"]
    image_stats = {"items": len(real), "matched": sum(1 for x in real if x["images"]), "pictures": len(images),
                   **{k: sum(1 for x in real if x["image_src"] == k) for k in IMAGE_SRC_TXT}}
    langs = sorted({lang for e in loc.values() for lang in e["langs"]})
    return {"items": items, "counts": counts, "languages": langs, "notes": notes,
            "text_edits": sum(len(v) for v in edits.values()), "has_pck": bool(pck), "image_stats": image_stats}


def _text_view(lid: str, e: Optional[dict], edits: dict) -> dict:
    """lang -> [{field, text, original, edited, path}] with edits laid over the pck text."""
    out: dict[str, list] = {}
    if not e:
        return out
    for lang, le in e["langs"].items():
        rows = []
        for field, orig in le["fields"].items():
            new = (edits.get(le["path"]) or {}).get(f"{lid}.{field}")
            rows.append({"field": field, "text": orig if new is None else new, "original": orig,
                         "edited": new is not None, "path": le["path"]})
        out[lang] = rows
    return out


def _title(item: dict) -> str:
    for lang in ("zhs", "zht", "zh", "eng", "en"):
        for r in item["text"].get(lang, []):
            if r["field"] == "title":
                return r["text"]
    for rows in item["text"].values():
        for r in rows:
            if r["field"] == "title":
                return r["text"]
    return item["class"] or item.get("loc_id", "")


def find(d: Path, st: dict, item_id: str) -> dict:
    for it in scan(d, st)["items"]:
        if it["id"] == item_id:
            return it
    raise ContentError("找不到這個項目（程式碼可能改過，請重新整理）")


def save(d: Path, item_id: str, numbers: dict[str, str], text: dict[str, dict[str, str]]) -> dict:
    """numbers: key -> new literal; text: lang -> {field: new text}."""
    st = workspace.load_state(d)
    it = find(d, st, item_id)
    changed = []
    if numbers:
        if not it["file"]:
            raise ContentError("這個項目沒有程式碼，數字不能改")
        src = workspace.src_dir(d)
        text_cs = (src / it["file"]).read_text(encoding="utf-8-sig", errors="replace")
        c = next((x for x in scan_classes(src) if x["name"] == it["class"] and x["file"] == it["file"]), None)
        if not c:
            raise ContentError("程式碼裡找不到這個類別了，請重新整理")
        nums = {n["key"]: n for n in _numbers(text_cs, c)[0]}
        repl = []
        for key, val in numbers.items():
            n = nums.get(key)
            if not n:
                raise ContentError(f"找不到數字 {key}，請重新整理")
            val = str(val).strip()
            if not re.fullmatch(r"-?\d+" if n["int"] else NUM, val):
                raise ContentError(f"「{n['label']}」要填{'整數' if n['int'] else '數字'}：{val}")
            if val != n["value"]:
                repl.append((n["span"], val, n["label"], n["value"]))
        if repl:
            for (a, b), val, _, _ in sorted(repl, key=lambda r: -r[0][0]):
                text_cs = text_cs[:a] + val + text_cs[b:]
            name = _title(it)
            workspace.write_files(d, {it["file"]: text_cs}, "contents",
                                  f"{name}：" + "、".join(f"{lb} {old}→{new}" for _, new, lb, old in repl))
            changed += [f"{lb} {old}→{new}" for _, new, lb, old in repl]
            st = workspace.load_state(d)
    if text:
        edits = st.setdefault("text", {})
        for lang, fields in text.items():
            rows = {r["field"]: r for r in it["text"].get(lang, [])}
            for field, val in fields.items():
                r = rows.get(field)
                if not r:
                    raise ContentError(f"沒有 {lang} 的 {field} 這段文字")
                per = edits.setdefault(r["path"], {})
                key = f"{it['loc_id']}.{field}"
                if val == r["original"]:
                    if per.pop(key, None) is not None:
                        changed.append(f"{lang} {field} 改回原文")
                elif per.get(key) != val:
                    per[key] = val
                    changed.append(f"{lang} {field}")
                if not per:
                    edits.pop(r["path"], None)
        workspace.save_state(d, st)
    return {"changed": changed, "item": find(d, workspace.load_state(d), item_id)}


def link_images(d: Path, item_id: str, images: Optional[list[str]]) -> dict:
    """Pick the item's pictures by hand (None: back to automatic matching)."""
    from . import art
    st = workspace.load_state(d)
    find(d, st, item_id)
    links = st.setdefault("image_links", {})
    if images is None:
        links.pop(item_id, None)
    else:
        have = {x["id"] for x in art.ws_images(d, st)["images"]}
        bad = [i for i in images if i not in have]
        if bad:
            raise ContentError("pck 裡沒有這張圖：" + "、".join(bad))
        links[item_id] = list(dict.fromkeys(images))
    if not links:
        st.pop("image_links", None)
    workspace.save_state(d, st)
    return {"item": find(d, workspace.load_state(d), item_id)}


def reset_text(d: Path, item_id: str) -> dict:
    st = workspace.load_state(d)
    it = find(d, st, item_id)
    n = 0
    for rows in it["text"].values():
        for r in rows:
            per = (st.get("text") or {}).get(r["path"]) or {}
            if per.pop(f"{it['loc_id']}.{r['field']}", None) is not None:
                n += 1
            if not per:
                (st.get("text") or {}).pop(r["path"], None)
    workspace.save_state(d, st)
    return {"reset": n, "item": find(d, st, item_id)}


def text_replacements(d: Path, st: dict, pck: Path) -> dict[str, bytes]:
    """pck path -> new JSON bytes for the edited localization files."""
    out: dict[str, bytes] = {}
    edits = {p: kv for p, kv in (st.get("text") or {}).items() if kv}
    if not edits:
        return out
    by = pckmod.read_pack(pck).by_name()
    for path, kv in edits.items():
        ent = by.get(path)
        if not ent:
            raise ContentError(f"pck 裡已經沒有 {path}（模組可能更新過）")
        data = json.loads(pckmod.read_file(pck, ent).decode("utf-8-sig"))
        data.update(kv)
        out[path] = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    return out
