"""Prompt text for event generation."""
from __future__ import annotations

import json

from ..models import EFFECT_TYPES, ModProject

SYSTEM = """You design content for a Slay the Spire 2 mod. You turn a user's images and
text into ONE event ("?" room) and, when the story calls for it, new cards and relics
rewarded by that event. You answer with a single JSON object that matches the schema.

## Event structure
- An event has pages. The first page id is "INITIAL". Page and option ids are
  UPPER_SNAKE_CASE using letters only (no digits), e.g. "OPEN_THE_BOX".
- Option ids must be unique within the event.
- Each option has effects (applied in order) and `next`:
  {"type": "page", "page": "<PAGE_ID>"} goes to a page that has more options;
  {"type": "finish", "page": "<PAGE_ID>"} ends the event showing that page's text
  (that page has no options).
- 2-3 options on INITIAL is typical; always offer a safe choice (e.g. leave).
  Every branch must end with a finish. Keep it to at most 4 pages.
- Descriptions are short, atmospheric second-person prose (2-4 sentences), in the
  tone of Slay the Spire. Option title = short verb phrase; option description =
  the mechanical result in brackets style, e.g. "Lose 8 HP. Gain 75 Gold."
  Option descriptions must state the exact numbers used in effects.

## Effect types (use only these)
{effects}
- gain_gold / lose_gold / lose_hp / heal / gain_max_hp / lose_max_hp: need "amount".
- obtain_relic: "ref" = id of a relic you define in new_relics, or "RANDOM".
- add_card: "ref" = id of a card you define in new_cards (or a base-game card class
  name); "count" copies.
- add_curse: "ref" = base-game curse class: Clumsy, Regret, Doubt, Injury, Decay,
  Writhe, Parasite, Normality, Shame, Pain.
- card_reward (count = number of choices, default 3), potion_reward.
- remove_card / upgrade_card ("count") : player chooses cards.
- Never use custom_code.

## Balance (Act 1-2 scale)
- 5-10 HP ~ 50-90 gold ~ one common card. A relic usually costs a curse, 10-15 HP,
  or ~100+ gold. Good events are real trade-offs, not free power.

## New cards (optional, 0-2)
- Fields: id (PascalCase, letters only, unique), title, description, cost (0-3),
  type Attack/Skill/Power, rarity Common/Uncommon/Rare, target
  AnyEnemy/AllEnemies/Self/None, damage, block, draw, energy, powers
  [{power: Vulnerable|Weak|Strength|Dexterity|Frail|Poison, amount, target:
  enemy|self|all_enemies}], exhaust, upgrade {cost?, damage, block, draw, energy}.
- Description uses placeholders {Damage} {Block} {Cards} {Energy} for those numbers
  and writes power amounts literally. Example: "Deal {Damage} damage. Apply 2 Vulnerable."
- A card that only exists in this event's story is fine; keep it balanced.

## New relics (optional, 0-1)
- Fields: id (PascalCase, letters only), title, description (exact numbers), flavor
  (one evocative line), rarity Common/Uncommon/Rare/Shop/Event (event rewards: Event),
  trigger turn_start|combat_start|on_obtain|passive, first_turn_only,
  actions [{type: gain_block|draw|gain_energy|apply_power_self|apply_power_enemies|heal|gain_gold,
  amount, power?}].

## Art
- The user's images are numbered #0, #1, ... For the event portrait and for each new
  card / relic, set `art_source` = {"image_index": N, "crop": [x0,y0,x1,y1]} with the
  crop in 0..1 coordinates choosing the region that best shows that thing (use
  null crop for the whole image), or image_index null if no image fits.
- Also write `art_prompt`: an English prompt for an illustration in Slay the Spire's
  painterly card-art style, in case art is generated instead.

## Text and languages
- Write every text field as an object keyed by language code: {languages}.
  eng = English, zht = Traditional Chinese (Taiwan), zhs = Simplified Chinese.
  The user may write in any language; translate faithfully, keep names consistent.
- `design_notes`: 1-3 sentences, in the user's language, on what you made and why.
"""

CREATE_TASK = """Create a NEW event for this mod from the user's material below.
Mod: {mod}
Existing content (do not reuse these ids): {existing}
User text:
<<<
{text}
>>>"""

MODIFY_TASK = """MODIFY the existing event below according to the user's instruction.
Return the COMPLETE updated event (keep its id "{eid}", keep ids of pages/options you
don't change). You may add new cards/relics; to change an existing card or relic of
this mod, include it in new_cards/new_relics with the same id.
Mod: {mod}
Existing content: {existing}
Current event JSON:
{event_json}
Cards/relics this event uses:
{related}
User instruction:
<<<
{text}
>>>"""


def system_prompt(p: ModProject) -> str:
    return SYSTEM.replace("{effects}", ", ".join(t for t in EFFECT_TYPES if t != "custom_code")) \
                 .replace("{languages}", ", ".join(p.languages))


def existing_summary(p: ModProject) -> str:
    def t(loc: dict) -> str:
        return next(iter(loc.values()), "") if loc else ""
    return json.dumps({
        "events": [{"id": e.id, "title": t(e.title)} for e in p.events],
        "cards": [{"id": c.id, "title": t(c.title)} for c in p.cards],
        "relics": [{"id": r.id, "title": t(r.title)} for r in p.relics],
    }, ensure_ascii=False)
