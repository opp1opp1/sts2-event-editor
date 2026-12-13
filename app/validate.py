"""Normalization and validation of project content."""
from __future__ import annotations

import re

from .models import Card, Event, ModProject, Relic, to_pascal, to_upper_snake

# Effects whose C# call has not been confirmed against public docs yet.
UNVERIFIED_EFFECTS = {"heal", "gain_max_hp", "lose_max_hp", "card_reward",
                      "remove_card", "upgrade_card"}
NEEDS_AMOUNT = {"gain_gold", "lose_gold", "lose_hp", "heal", "gain_max_hp", "lose_max_hp"}


def stable_option_id(oid: str) -> str:
    oid = re.sub(r"[0-9]+", "", oid.upper()) or "OPTION"
    return to_upper_snake(to_pascal(oid.lower()))


def normalize_event(ev: Event) -> Event:
    """Make an event structurally safe to generate code from."""
    if not ev.pages:
        ev.pages = []
    ids = [p.id for p in ev.pages]
    if "INITIAL" not in ids and ev.pages:
        ev.pages[0].id = "INITIAL"
    # put INITIAL first
    ev.pages.sort(key=lambda p: 0 if p.id == "INITIAL" else 1)
    # option ids must be unique in the whole event (they are C# method names)
    # and must survive  UPPER_SNAKE -> PascalCase method -> UPPER_SNAKE  unchanged
    seen: set[str] = set()
    for page in ev.pages:
        for opt in page.options:
            opt.id = stable_option_id(opt.id)
            base, n = opt.id, 0
            while opt.id in seen:
                opt.id = f"{base}_{'BCDEFGHJKLMNPQRSTUVWXYZ'[n % 23]}"
                n += 1
            seen.add(opt.id)
    # dangling next-page references -> add an end page
    page_ids = {p.id for p in ev.pages}
    from .models import EventPage
    for page in list(ev.pages):
        for opt in page.options:
            if opt.next.page not in page_ids:
                ev.pages.append(EventPage(id=opt.next.page, description=dict(opt.description)))
                page_ids.add(opt.next.page)
    return ev


def validate_project(p: ModProject) -> list[dict]:
    """Return a list of {level, where, msg}."""
    out: list[dict] = []

    def add(level: str, where: str, msg: str) -> None:
        out.append({"level": level, "where": where, "msg": msg})

    card_ids = {c.id for c in p.cards}
    relic_ids = {r.id for r in p.relics}
    all_ids: dict[str, str] = {}
    for kind, coll in (("event", p.events), ("card", p.cards), ("relic", p.relics)):
        for x in coll:
            if x.id in all_ids:
                add("error", f"{kind}:{x.id}", f"類別名稱與 {all_ids[x.id]} 重複，C# 會編譯失敗")
            all_ids[x.id] = kind

    for kind, coll in (("event", p.events), ("card", p.cards), ("relic", p.relics)):
        for x in coll:
            if x.managed and (re.search(r"[0-9]", x.id) or re.search(r"[A-Z]{2}", x.id)):
                add("warn", f"{kind}:{x.id}", "類別名稱含數字或連續大寫，BaseLib 轉出的 ID 可能和在地化鍵不同")

    for ev in p.events:
        w = f"event:{ev.id}"
        if not ev.managed:
            add("info", w, "匯入的事件：可改文字，程式碼保留原樣（要改選項效果請轉成受管理事件）")
        pages = {pg.id: pg for pg in ev.pages}
        if "INITIAL" not in pages:
            add("error", w, "缺少 INITIAL 起始頁")
        for lang in p.languages:
            if not ev.title.get(lang):
                add("warn", w, f"缺少 {lang} 標題")
        reachable = {"INITIAL"}
        frontier = ["INITIAL"]
        while frontier:
            cur = pages.get(frontier.pop())
            if not cur:
                continue
            for o in cur.options:
                if o.next.page not in reachable:
                    reachable.add(o.next.page)
                    frontier.append(o.next.page)
        for pg in ev.pages:
            if ev.managed and pg.id not in reachable:
                add("warn", w, f"頁面 {pg.id} 沒有選項會到達")
            for o in pg.options:
                if ev.managed and o.next.page not in pages:
                    add("error", w, f"選項 {o.id} 指向不存在的頁面 {o.next.page}")
                if ev.managed and o.next.type == "finish" and pages.get(o.next.page) and pages[o.next.page].options:
                    add("warn", w, f"選項 {o.id} 結束事件，但頁面 {o.next.page} 還有選項，那些選項不會顯示")
                for e in o.effects:
                    if e.type in NEEDS_AMOUNT and not e.amount:
                        add("error", w, f"選項 {o.id} 的 {e.type} 缺少數量")
                    if e.type == "obtain_relic" and e.ref not in (None, "", "RANDOM") and e.ref not in relic_ids:
                        add("warn", w, f"選項 {o.id} 取得遺物 {e.ref}，模組內沒有這個遺物（若是原版遺物可忽略）")
                    if e.type == "add_card" and e.ref and e.ref not in card_ids:
                        add("warn", w, f"選項 {o.id} 加入卡片 {e.ref}，模組內沒有這張卡（若是原版卡可忽略）")
                    if e.type in UNVERIFIED_EFFECTS:
                        add("warn", w, f"選項 {o.id} 的 {e.type} 使用尚未對照遊戲確認的 API，編譯時請檢查")
    for c in p.cards:
        w = f"card:{c.id}"
        if c.type == "Attack" and c.damage <= 0:
            add("warn", w, "攻擊卡沒有傷害")
        if not c.art:
            add("warn", w, "沒有卡圖")
    for r in p.relics:
        w = f"relic:{r.id}"
        if not r.actions and r.trigger != "passive":
            add("warn", w, "遺物沒有任何效果")
        if r.trigger in ("combat_start", "on_obtain"):
            add("warn", w, f"觸發時機 {r.trigger} 的掛鉤名稱尚未確認，編譯時請檢查")
        if not r.icon:
            add("warn", w, "沒有遺物圖示")
    return out
