"""Which broken mod should I fix first?

- severity: does the error touch gameplay (playing cards, combat, saves) or only
  sound, skins and screens? A Harmony patch that failed to apply usually just
  turns that mod's feature off; an exception during a game action can stop the
  game from working.
- Harmony tracing: when an exception happens inside the game's own code, the
  stack still names game methods. Any mod that patches one of those methods
  (read from its dll's [HarmonyPatch] attributes, or string names used with
  AccessTools) is listed as involved.
- symptom matching: the user says what they see ("打擊打不出去"); words are
  mapped to the names the game uses in its logs (STRIKE, PlayCardAction ...)
  and errors that mention them rank first. The AI can rank on top of that.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Optional

from . import metadata

# ----------------------------------------------------------- vocabulary

GAMEPLAY = re.compile(r"GameAction|PlayCard|CardPlay|ActionQueue|action queue|Combat|\bCards?\b|CardModel|"
                      r"Relic|Potion|Power|Damage|\bBlock\b|Energy|Creature|Hook|Cmd\b|Commands?\.|Intent|"
                      r"Monster|Enemy|\bTurn|Deck|Draw|Discard|Exhaust|Orb|Stance", re.I)
SAVE = re.compile(r"\bSave|Serializ|\bLoad(?:ing)?\b|Progress", re.I)
UI = re.compile(r"Screen|Nodes?\.|\bN[A-Z]\w+|Menu|\bMap|Tooltip|Hover|GameOver|CharacterSelect|\bUI\b|Button|Panel", re.S)
COSMETIC = re.compile(r"Audio|Sfx|Sound|Voice|Music|Vfx|Skin|Shader|Texture|Portrait|Animation|Spine|Font|"
                      r"Danmaku|Locali[sz]|Locale|Particle|Visual|Cosmetic|Bark|Syllable|"
                      r"皮膚|皮肤|語音|语音|音效|音樂|音乐|彈幕|弹幕|立繪|立绘|外觀|外观|聲音|声音|字體|字体", re.I)
RUNTIME_STOP = re.compile(r"invalid state|NullReference|InvalidOperation|KeyNotFound|IndexOutOfRange|"
                          r"Method not found|Field not found|MissingMethod|MissingField|TypeLoad|deadlock|stuck", re.I)

# symptom words (Traditional / Simplified Chinese, English) -> what the log says
SYMPTOMS: list[tuple[str, str, str]] = [
    (r"打擊|打击|strike", r"STRIKE", "打擊（STRIKE）"),
    (r"防禦|防御|defend", r"DEFEND", "防禦（DEFEND）"),
    (r"出牌|打不出|打出|出不去|用不了|不能用|卡牌|手牌|\bplay|\bcard", r"PlayCard|CardPlay|\bCARD\.|CardModel|\bCards?\b", "出牌／卡牌"),
    (r"能量|energy", r"Energy", "能量"),
    (r"遺物|遗物|relic", r"Relic", "遺物"),
    (r"藥水|药水|potion", r"Potion", "藥水"),
    (r"敵人|敌人|怪物|怪|monster|enemy", r"Monster|Enemy|Creature|Intent", "敵人"),
    (r"戰鬥|战斗|回合|combat|fight|turn", r"Combat|Turn|Fight", "戰鬥／回合"),
    (r"傷害|伤害|攻擊|攻击|damage|attack", r"Damage|Attack", "傷害"),
    (r"格擋|格挡|護甲|block", r"\bBlock", "格擋"),
    (r"地圖|地图|走不了|map", r"\bMap|Travel", "地圖"),
    (r"商店|shop|merchant", r"Shop|Merchant", "商店"),
    (r"事件|event", r"Event", "事件"),
    (r"存檔|讀檔|存档|读档|繼續|继续|save|load|continue", r"\bSave|Serializ|\bLoad|Progress", "存讀檔"),
    (r"選角|选角|角色|開始|开始|character|start", r"CharacterSelect|Character|StartRun|NewRun", "選角色／開局"),
    (r"死亡|結算|结算|遊戲結束|游戏结束|game ?over|died", r"GameOver|Death|Died", "結算畫面"),
    (r"聲音|声音|語音|语音|音效|音樂|音乐|沒聲|没声|voice|sound|audio|music", r"Audio|Sfx|Voice|Sound|Music", "聲音"),
    (r"皮膚|皮肤|外觀|外观|立繪|立绘|skin", r"Skin|Portrait|Texture", "皮膚／外觀"),
    (r"彈幕|弹幕|danmaku", r"Danmaku", "彈幕"),
    (r"文字|翻譯|翻译|亂碼|乱码|text|translat", r"Locali[sz]|Locale|Font|Text", "文字"),
    (r"卡住|當機|当机|沒反應|没反应|不動|不动|凍結|冻结|freeze|stuck|hang", r"invalid state|Finished|ActionQueue|action queue|deadlock|Timeout", "卡住"),
    (r"閃退|闪退|崩潰|崩溃|跳出|crash", r"Exception|Fatal|Unhandled", "閃退"),
]

LEVEL_TXT = {3: "影響玩法", 2: "可能影響", 1: "只影響外觀或附加功能", 0: "看不出影響"}


# ------------------------------------------------------- harmony tracing

FRAME_DMD = re.compile(r"DMD<(?:[^>]*?::)?(?P<inner>[^>]+)>")


def frame_method(where: str) -> Optional[tuple[str, str, bool]]:
    """(type simple name, method name, patched?) of a stack frame, or None.
    Handles Harmony's DMD<Type::Method> and Method_Patch1 frames, async
    state machines (<Method>d__5.MoveNext) and lambdas (<Method>b__0)."""
    w = where.strip()
    patched = False
    m = re.search(r"DMD<(?P<t>[\w.`+/]+)::(?P<m>[\w`<>]+)>", w)
    if m:
        return m["t"].split(".")[-1].split("+")[-1].split("/")[-1], m["m"], True
    m = FRAME_DMD.search(w)
    if m:
        w, patched = m["inner"], True
    w = w.split("(")[0].replace("::", ".")
    a = re.search(r"(?P<t>[\w`]+)[+/.]<(?P<m>\w+)>[a-z]__\w*", w)   # async / lambda
    if a:
        return a["t"].split("`")[0], a["m"], patched
    if re.search(r"_Patch\d+$", w):
        w, patched = re.sub(r"_Patch\d+$", "", w), True
    parts = [p for p in re.split(r"[.+/]", w) if p]
    if len(parts) < 2:
        return None
    meth, typ = parts[-1], parts[-2].split("`")[0]
    if meth in (".ctor", "ctor", ""):
        meth = ".ctor"
    if not re.match(r"[A-Za-z_.]", typ):
        return None
    return typ, meth, patched


def patch_index(mods: list[dict]) -> dict[str, dict]:
    """{mod id: {"patches": [...], "names": set, "typerefs": set}} for active mods with a dll."""
    out = {}
    for m in mods:
        if m.get("active") is False or not m.get("dll"):
            continue
        a = metadata.load(Path(m["dll"])) if metadata.available() else None
        if not a:
            continue
        try:
            out[m["id"]] = {"patches": a.harmony_patches(), "names": a.code_patch_names(), "typerefs": a.type_refs()}
        except Exception:  # noqa: BLE001 - odd dll: skip, don't break the log view
            continue
    return out


def trace(blocks: list[dict], index: dict[str, dict]) -> None:
    """block["patched_by"] = mods whose Harmony patches touch a method on the
    error's stack. A block no mod could be blamed on gets those mods."""
    for b in blocks:
        hits: dict[str, dict] = {}
        if b.get("consequence_of"):     # a knock-on error: blamed on its root, not on patches
            b["patched_by"] = []
            continue
        frames = [frame_method(f["where"]) for f in b.get("frames", [])]
        targets = set()
        for f in frames:
            if f:
                targets.add((f[0], f[1]))
        m = re.search(r"Patching exception in method .*?\b(?:[\w`]+\.)*(?P<t>[\w`]+)::(?P<m>\w+)\(", b.get("text", ""))
        if m:
            targets.add((m["t"], m["m"]))
        if not targets:
            b["patched_by"] = []
            continue
        for mid, info in index.items():
            for p in info["patches"]:
                if (p["simple"], p["method"]) in targets:
                    patched_here = any(f and f[2] and (f[0], f[1]) == (p["simple"], p["method"]) for f in frames)
                    hits.setdefault(mid, {"mod": mid, "target": f"{p['simple']}.{p['method']}", "via": "attribute",
                                          "patched_frame": patched_here})
            if mid not in hits:
                for t, me in targets:
                    if me in info["names"] and t in info["typerefs"]:
                        hits[mid] = {"mod": mid, "target": f"{t}.{me}", "via": "code", "patched_frame": False}
                        break
        b["patched_by"] = sorted(hits.values(), key=lambda x: (not x["patched_frame"], x["via"] != "attribute", x["mod"]))
        if not b.get("mods") and b["patched_by"]:
            b["mods"] = [x["mod"] for x in b["patched_by"]]
            b["via_patch"] = True


def attribute_all(blocks: list[dict], mods: list[dict]) -> None:
    """Who caused each error, most certain first:
    1. a mod's namespace / assembly in the stack (logs.attribute);
    2. a knock-on error ("invalid state Finished") gets the mods of the error
       that started it (same game action);
    3. only then mods whose Harmony patches touch a method on the stack."""
    from . import logs
    logs.attribute(blocks, mods)
    logs.link_consequences(blocks)
    try:
        trace(blocks, patch_index(mods))
    except Exception:  # noqa: BLE001 - tracing is a bonus, never break the log view
        for b in blocks:
            b.setdefault("patched_by", [])
    logs.link_consequences(blocks)   # roots blamed by tracing pass it on too


# -------------------------------------------------------------- severity

def block_level(b: dict, mod: Optional[dict] = None) -> tuple[int, str]:
    text = b.get("message", "") + "\n" + "\n".join(f["where"] for f in b.get("frames", [])[:12]) + "\n" + \
        " ".join(x["target"] for x in b.get("patched_by", []))
    name = (mod or {}).get("name", "") + " " + (mod or {}).get("id", "")
    harmony = b.get("kind") == "harmony"
    game, save, ui = bool(GAMEPLAY.search(text)), bool(SAVE.search(text)), bool(UI.search(text))
    cosmetic = bool(COSMETIC.search(text)) or bool(COSMETIC.search(name))
    full = b.get("text", "")
    if b.get("kind") == "warning":
        return 1, "警告：這個模組有一部分沒接上遊戲（找不到要用的方法），那個功能可能沒作用"
    if harmony and re.search(r"PatchAll", full) and re.search(r"mod initializer|TargetInvocationException|Init\(\)", full):
        return 2, "載入時一個修補失敗，整批修補（PatchAll）跟著中斷，這個模組後面的修補可能全都沒套上"
    if harmony:
        if game and not cosmetic:
            return 2, "修補沒套上，這個模組跟戰鬥或卡牌有關的功能可能沒作用"
        return 1, "修補沒套上，這個模組的部分功能沒作用；遊戲本身通常照常"
    if game:
        return 3, "錯誤發生在出牌、戰鬥這類遊戲動作裡，可能讓遊戲卡住或動作失效"
    if save:
        return 3, "錯誤跟存檔、讀檔有關，可能讀不了或存不了"
    if ui and not cosmetic:
        return 2, "錯誤發生在畫面或選單，可能某個畫面打不開或按了沒反應"
    if cosmetic:
        return 1, "看起來只跟聲音、皮膚、文字這類外觀有關"
    if RUNTIME_STOP.search(text):
        return 2, "程式找不到遊戲裡的東西或狀態不對，影響要看在哪裡發生"
    return 0, "看不出會影響什麼"


def symptom_groups(symptom: str) -> list[tuple[re.Pattern, str]]:
    s = symptom.lower()
    groups = [(re.compile(logre, re.I), label) for symre, logre, label in SYMPTOMS if re.search(symre, s, re.I)]
    for w in set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", symptom)):   # names typed as-is
        if w.lower() not in ("card", "play", "strike", "defend", "save", "load", "relic", "potion", "energy"):
            groups.append((re.compile(re.escape(w), re.I), w))
    return groups


def rank(blocks: list[dict], by_mod: list[dict], mods: list[dict], symptom: str = "") -> list[dict]:
    """Add level / severity / reason / score / matches to each by_mod row and
    sort: symptom matches first, then how badly it affects play, then errors."""
    info = {m["id"]: m for m in mods if m.get("active") is not False}
    groups = symptom_groups(symptom) if symptom.strip() else []
    rows = {r["id"]: r for r in by_mod}
    for b in blocks:
        for mid in b.get("mods", []):
            if mid not in rows:
                rows[mid] = {"id": mid, "name": info.get(mid, {}).get("name", mid), "errors": 0, "kinds": [], "first": b["message"]}
    by_line = {b["line"]: b for b in blocks}
    for r in rows.values():
        mine = [b for b in blocks if r["id"] in b.get("mods", [])]
        involved = [b for b in blocks if r["id"] not in b.get("mods", []) and
                    any(x["mod"] == r["id"] for x in b.get("patched_by", []))]
        lv, why, worst = 0, "看不出會影響什麼", None
        for b in mine + involved:
            l, w = block_level(b, info.get(r["id"]))
            if b in involved:
                l = min(l, 2)
            if b.get("kind") == "warning":
                l = min(l, 1)
            if l > lv or worst is None:
                lv, why, worst = l, w, b
        roots = [b for b in mine if b.get("root_of")]
        if roots:
            n = sum(len(b["root_of"]) * 1 for b in roots)
            why = (f"它的程式在遊戲動作（{roots[0]['action'].split('#')[0]}）裡丟出例外，"
                   f"後面 {n} 個「invalid state」錯誤都是這個造成的，遊戲的動作佇列因此卡住")
            worst = roots[0]
            lv = max(lv, 3)
        r["level"], r["severity"], r["reason"] = lv, LEVEL_TXT[lv], why
        r["worst"] = ((worst or {}).get("headline") if worst is not None and worst.get("root_of") else (worst or {}).get("message", "")) or ""
        r["root_cause"] = bool(roots)
        r["consequences"] = sum(len(b["root_of"]) for b in roots)
        r["involved"] = [{"target": x["target"], "message": b["message"][:200]}
                         for b in involved for x in b["patched_by"] if x["mod"] == r["id"]][:5]
        r["via_patch"] = any(b.get("via_patch") for b in mine)
        r["via_root"] = any(b.get("consequence_of") for b in mine)
        matches, best = [], 0.0
        for b in mine + involved:
            txt = b.get("text", "")
            got = [label for pat, label in groups if pat.search(txt)]
            # a root collects what its knock-on errors match ("卡住" lives in "invalid state")
            for ln in b.get("root_of", []):
                cb = by_line.get(ln)
                if cb:
                    got += [label for pat, label in groups if pat.search(cb.get("text", ""))]
            if got:
                weight = 1.0 if b in mine else 0.6
                if b.get("consequence_of"):
                    weight *= 0.5          # the root error carries the match
                if b.get("root_of"):
                    weight *= 1.5
                if b.get("kind") == "warning":
                    weight *= 0.5
                sc = len(set(got)) * weight + math.log1p(b.get("count", 1)) * 0.2
                if sc > best:
                    best = sc
                matches.append({"labels": sorted(set(got)), "message": (b.get("headline") or b["message"])[:240],
                                "direct": b in mine, "root": bool(b.get("root_of")),
                                "consequence": bool(b.get("consequence_of")), "_w": weight})
        matches.sort(key=lambda x: (-len(x["labels"]) * x["_w"], not x["root"], not x["direct"]))
        for m in matches:
            m.pop("_w", None)
        r["matches"] = matches[:3]
        r["score"] = round(best * 10 + lv * 3 + (6 if roots else 0) + min(r["errors"], 10) * 0.3, 2)
    return sorted(rows.values(), key=lambda r: (-r["score"], -r["level"], -r["errors"]))


# ------------------------------------------------------------------ AI

AI_SCHEMA = {
    "type": "object",
    "properties": {
        "ranking": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "likelihood": {"type": "integer"}, "reason": {"type": "string"}},
            "required": ["id", "likelihood", "reason"]}},
        "advice": {"type": "string"},
    },
    "required": ["ranking", "advice"],
}

AI_SYSTEM = """You help a Slay the Spire 2 player find which installed mod causes the problem they see.
You get the player's description (often Chinese), and for each mod with errors in the game log: the error
messages, top stack frames, which game methods the mod patches with Harmony, and a rule-based severity.
Rank the mods by how likely each one causes THIS symptom (likelihood 0-100, they need not sum to 100).
Think about what the error means in the game: e.g. "PlayCardAction card: CARD.STRIKE_IRONCLAD ... invalid state"
means playing the Strike card broke; a Harmony "Patching exception" means that mod's patch was not applied
(its feature is off) and rarely breaks unrelated gameplay by itself; audio/skin/voice errors rarely stop
cards from being played. "... is in invalid state Finished!" is a knock-on error: the action already
crashed earlier ("completed with exception" for the same action number) and the mod named in THAT stack is
the cause. A mod's own namespace in a stack is much stronger evidence than a Harmony patch on a game
method in that stack. A mod whose patch is on the failing stack is a suspect only when no mod's own code is. Write each reason and the advice in Traditional Chinese, one or two plain sentences,
naming the evidence (the error text or patched method). The advice says which mod to disable or fix first
and how to confirm (disable it, restart, try again). Return JSON only."""


def ai_prompt(symptom: str, ranked: list[dict], blocks: list[dict]) -> str:
    parts = [f"Player's symptom: {symptom.strip() or '(none given)'}", ""]
    for r in ranked[:12]:
        parts.append(f"## Mod {r['id']} ({r['name']}) — errors: {r['errors']}, severity: {r['severity']}")
        mine = sorted((b for b in blocks if r["id"] in b.get("mods", [])),
                      key=lambda b: (not b.get("root_of"), bool(b.get("consequence_of")), b.get("kind") == "warning"))[:4]
        for b in mine:
            fr = " <- ".join(f["where"] for f in b.get("frames", [])[:6])
            tag = ""
            if b.get("root_of"):
                tag = f" [ROOT CAUSE of {len(b['root_of'])} later 'invalid state' errors]"
            elif b.get("consequence_of"):
                tag = f" [knock-on error of the crash at log line {b['consequence_of']}]"
            elif b.get("via_patch"):
                tag = " [blamed only because this mod patches a method on the stack]"
            head = b.get("headline") or ""
            msg = b["message"][:300]
            parts.append(f"- [{b['kind']} x{b.get('count', 1)}]{tag} {head[:200]}" + (f"\n  exception: {msg}" if msg and msg not in head else "")
                         + (f"\n  stack: {fr[:500]}" if fr else ""))
            pb = [x for x in b.get("patched_by", []) if x["mod"] != r["id"]]
            if pb:
                parts.append("  other mods patching methods on this stack: " + ", ".join(f"{x['mod']} ({x['target']})" for x in pb))
        for x in r.get("involved", [])[:3]:
            parts.append(f"- patches {x['target']}, which is on the stack of: {x['message']}")
        parts.append("")
    return "\n".join(parts)


async def ai_rank(symptom: str, ranked: list[dict], blocks: list[dict]) -> dict:
    from ..ai.client import chat_json
    from ..config import settings
    from .fix import HINT
    if settings.ai_mock:  # offline demo: rule-based order dressed as an answer
        top = ranked[:5]
        return {"ranking": [{"id": r["id"], "likelihood": max(5, 90 - 20 * i), "reason": f"（示範）{r['reason']}"}
                            for i, r in enumerate(top)],
                "advice": f"（示範）先停用 {top[0]['name']} 再開遊戲試一次。" if top else "", "model": "mock"}
    res = await chat_json([{"role": "system", "content": AI_SYSTEM},
                           {"role": "user", "content": ai_prompt(symptom, ranked, blocks)}],
                          AI_SCHEMA, "mod_triage", temperature=0.2, timeout=180, max_tokens=4096,
                          model=settings.repair_model, reasoning=settings.repair_reasoning, hint=HINT)
    known = {r["id"] for r in ranked}
    rk = [x for x in res.get("ranking", []) if isinstance(x, dict) and x.get("id") in known]
    for x in rk:
        try:
            x["likelihood"] = max(0, min(100, int(x.get("likelihood", 0))))
        except (TypeError, ValueError):
            x["likelihood"] = 0
    rk.sort(key=lambda x: -x["likelihood"])
    return {"ranking": rk, "advice": str(res.get("advice", ""))[:1500], "model": settings.repair_model}
