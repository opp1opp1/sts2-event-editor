"""Offline stand-in for the model (STS2_AI_BASE_URL=mock). Lets you try the
GUI, API and mod export without an API key."""
from __future__ import annotations

import hashlib

from ..models import ModProject


def _l(p: ModProject, eng: str, zh: str) -> dict:
    out = {}
    for lang in p.languages:
        out[lang] = zh if lang.startswith("zh") else eng
    return out


def mock_result(p: ModProject, task: str, n_images: int) -> dict:
    h = hashlib.md5(task.encode()).hexdigest()
    tag = "".join(ch for ch in h if ch.isalpha())[:3].upper() or "ABC"
    suffix = tag.capitalize()
    gold = 50 + int(h[:2], 16) % 40
    hp = 5 + int(h[2:4], 16) % 6
    img0 = 0 if n_images else None
    return {
        "event": {
            "id": f"WhisperingShrine{suffix}",
            "title": _l(p, "Whispering Shrine", "低語神龕"),
            "art_source": {"image_index": img0, "crop": None},
            "pages": [
                {"id": "INITIAL",
                 "description": _l(p, "A cracked shrine hums with a voice only you can hear. It promises power, for a price.",
                                   "一座龜裂的神龕發出只有你聽得見的低語，它許諾力量，但要付出代價。"),
                 "options": [
                     {"id": "OFFER_BLOOD",
                      "title": _l(p, "Offer Blood", "獻上鮮血"),
                      "description": _l(p, f"Lose {hp} HP. Obtain Shrine Shard.", f"失去 {hp} 點生命。獲得神龕碎片。"),
                      "effects": [{"type": "lose_hp", "amount": hp},
                                  {"type": "add_card", "ref": f"ShrineShard{suffix}", "count": 1}],
                      "next": {"type": "finish", "page": "BLOOD"}},
                     {"id": "PRY_THE_GEM",
                      "title": _l(p, "Pry the Gem", "撬下寶石"),
                      "description": _l(p, f"Gain {gold} Gold. Obtain Humming Gem. Become Cursed - Doubt.",
                                        f"獲得 {gold} 金幣與嗡鳴寶石。被詛咒：疑慮。"),
                      "effects": [{"type": "gain_gold", "amount": gold},
                                  {"type": "obtain_relic", "ref": f"HummingGem{suffix}"},
                                  {"type": "add_curse", "ref": "Doubt"}],
                      "next": {"type": "finish", "page": "GEM"}},
                     {"id": "LEAVE",
                      "title": _l(p, "Leave", "離開"),
                      "description": _l(p, "Nothing happens.", "什麼也沒發生。"),
                      "effects": [],
                      "next": {"type": "finish", "page": "LEFT"}},
                 ]},
                {"id": "BLOOD", "description": _l(p, "The shrine drinks deep, and a sliver of it stays with you.",
                                                   "神龕痛飲之後，一片碎片留在你手中。"), "options": []},
                {"id": "GEM", "description": _l(p, "The voice turns to a scream as the gem comes loose.",
                                                 "寶石脫落的瞬間，低語化為尖叫。"), "options": []},
                {"id": "LEFT", "description": _l(p, "You walk on. The whispering fades.", "你繼續前行，低語漸漸淡去。"),
                 "options": []},
            ],
        },
        "new_cards": [{
            "id": f"ShrineShard{suffix}", "title": _l(p, "Shrine Shard", "神龕碎片"),
            "description": _l(p, "Deal {Damage} damage. Apply 1 Vulnerable.", "造成 {Damage} 點傷害。給予 1 層易傷。"),
            "cost": 1, "type": "Attack", "rarity": "Uncommon", "target": "AnyEnemy",
            "damage": 8, "powers": [{"power": "Vulnerable", "amount": 1, "target": "enemy"}],
            "upgrade": {"damage": 3},
            "art_source": {"image_index": img0, "crop": [0.2, 0.2, 0.8, 0.8]},
            "art_prompt": "a glowing shard of a cracked stone shrine, painterly fantasy card art",
        }],
        "new_relics": [{
            "id": f"HummingGem{suffix}", "title": _l(p, "Humming Gem", "嗡鳴寶石"),
            "description": _l(p, "At the start of each combat, gain 1 Energy on your first turn.",
                              "每場戰鬥的第一回合開始時，獲得 1 點能量。"),
            "flavor": _l(p, "It never stops whispering.", "它從未停止低語。"),
            "rarity": "Event", "trigger": "turn_start", "first_turn_only": True,
            "actions": [{"type": "gain_energy", "amount": 1}],
            "art_source": {"image_index": img0, "crop": [0.3, 0.3, 0.7, 0.7]},
            "art_prompt": "a humming violet gem, relic icon, painterly",
        }],
        "design_notes": "（離線示範模式）這是固定範本，不是真的 AI 產生的。設定 STS2_AI_BASE_URL 和金鑰後會改用真模型。",
    }
