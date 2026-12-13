"""Editor data model.

The project JSON (sts2edit.project.json) is the single source of truth.
Mod files (C#, localization, images) are *generated* from it by a writer
(see app/writers), so the on-disk mod format can change without touching
the model, the GUI, the API or the AI pipeline.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

SCHEMA_VERSION = 1

# Localized text: language code -> string. Codes follow the game's folders
# (eng, zhs confirmed; zht assumed for Traditional Chinese).
Loc = dict[str, str]

PASCAL_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
SNAKE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def to_pascal(s: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", s)
    out = "".join(p[:1].upper() + p[1:] for p in parts if p)
    if not out or not out[0].isalpha():
        out = "X" + out
    return out


def to_upper_snake(s: str) -> str:
    """PascalCase / free text -> UPPER_SNAKE (BaseLib-style entry ids)."""
    s = re.sub(r"[^A-Za-z0-9]+", "_", s)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    s = re.sub(r"_+", "_", s).strip("_").upper()
    if not s or not s[0].isalpha():
        s = "X_" + s
    return s


# ---------------------------------------------------------------- effects

EffectType = Literal[
    "gain_gold", "lose_gold",
    "lose_hp", "heal", "gain_max_hp", "lose_max_hp",
    "obtain_relic",      # ref = custom relic id in this mod, or "RANDOM"
    "add_card",          # ref = custom card id or base-game card class; count
    "add_curse",         # ref = base-game curse class (e.g. Clumsy, Regret, Doubt)
    "card_reward",       # offer a card reward (count = choices)
    "potion_reward",
    "remove_card",       # player picks cards to remove (count)
    "upgrade_card",      # player picks cards to upgrade (count)
    "custom_code",       # raw C# lines (advanced / imported)
]

EFFECT_TYPES: tuple[str, ...] = EffectType.__args__  # type: ignore[attr-defined]


class Effect(BaseModel):
    type: EffectType
    amount: Optional[int] = None
    count: Optional[int] = None
    ref: Optional[str] = None
    code: Optional[str] = None


class OptionNext(BaseModel):
    """What happens after an option's effects: go to another page, or end
    the event showing the given page's text."""
    type: Literal["page", "finish"] = "finish"
    page: str = "DONE"


class EventOption(BaseModel):
    id: str  # UPPER_SNAKE, unique inside the event (it becomes a C# method name)
    title: Loc = Field(default_factory=dict)
    description: Loc = Field(default_factory=dict)
    effects: list[Effect] = Field(default_factory=list)
    next: OptionNext = Field(default_factory=OptionNext)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return v if SNAKE_RE.match(v) else to_upper_snake(v)


class EventPage(BaseModel):
    id: str  # INITIAL is the entry page
    description: Loc = Field(default_factory=dict)
    options: list[EventOption] = Field(default_factory=list)  # empty = end page

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return v if SNAKE_RE.match(v) else to_upper_snake(v)


class Event(BaseModel):
    id: str  # PascalCase C# class name
    title: Loc = Field(default_factory=dict)
    portrait: Optional[str] = None  # asset file name in the project's assets/
    art_prompt: str = ""            # prompt used when the image is regenerated
    art_source: Optional[dict] = None  # {"image": upload asset, "crop": [x0,y0,x1,y1]} last used
    acts: list[str] = Field(default_factory=list)  # empty = shared pool
    pages: list[EventPage] = Field(default_factory=list)
    managed: bool = True        # False = imported code we must not regenerate
    source_file: Optional[str] = None  # relative path of imported C# file
    loc_key: Optional[str] = None      # localization id when it differs from the BaseLib default
    notes: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return v if PASCAL_RE.match(v) else to_pascal(v)


# ------------------------------------------------------------------ cards

class PowerApply(BaseModel):
    power: str  # base-game power name without suffix: Vulnerable, Weak, Strength, Dexterity...
    amount: int = 1
    target: Literal["enemy", "self", "all_enemies"] = "enemy"


class CardUpgrade(BaseModel):
    cost: Optional[int] = None
    damage: int = 0
    block: int = 0
    draw: int = 0
    energy: int = 0


class Card(BaseModel):
    id: str
    title: Loc = Field(default_factory=dict)
    description: Loc = Field(default_factory=dict)  # placeholders {Damage} {Block} {Cards} {Energy}
    cost: int = 1
    type: Literal["Attack", "Skill", "Power"] = "Skill"
    rarity: Literal["Common", "Uncommon", "Rare"] = "Uncommon"
    target: Literal["AnyEnemy", "AllEnemies", "Self", "None"] = "Self"
    pool: str = "ColorlessCardPool"
    damage: int = 0
    block: int = 0
    draw: int = 0
    energy: int = 0
    powers: list[PowerApply] = Field(default_factory=list)
    exhaust: bool = False
    upgrade: CardUpgrade = Field(default_factory=CardUpgrade)
    art: Optional[str] = None
    art_prompt: str = ""
    art_source: Optional[dict] = None
    managed: bool = True
    source_file: Optional[str] = None
    loc_key: Optional[str] = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return v if PASCAL_RE.match(v) else to_pascal(v)


# ----------------------------------------------------------------- relics

RelicTrigger = Literal["turn_start", "combat_start", "on_obtain", "passive"]


class RelicAction(BaseModel):
    type: Literal["gain_block", "draw", "gain_energy", "apply_power_self",
                  "apply_power_enemies", "heal", "gain_gold", "custom_code"]
    amount: int = 1
    power: Optional[str] = None
    code: Optional[str] = None


class Relic(BaseModel):
    id: str
    title: Loc = Field(default_factory=dict)
    description: Loc = Field(default_factory=dict)
    flavor: Loc = Field(default_factory=dict)
    rarity: Literal["Common", "Uncommon", "Rare", "Shop", "Event"] = "Event"
    pool: str = "SharedRelicPool"
    trigger: RelicTrigger = "turn_start"
    first_turn_only: bool = False
    actions: list[RelicAction] = Field(default_factory=list)
    icon: Optional[str] = None
    art_prompt: str = ""
    art_source: Optional[dict] = None
    managed: bool = True
    source_file: Optional[str] = None
    loc_key: Optional[str] = None

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return v if PASCAL_RE.match(v) else to_pascal(v)


# ---------------------------------------------------------------- project

class Manifest(BaseModel):
    id: str = "MyEventMod"
    name: str = "My Event Mod"
    author: str = ""
    description: str = ""
    version: str = "0.1.0"
    dependencies: list[str] = Field(default_factory=lambda: ["BaseLib"])
    affects_gameplay: bool = True

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return v if PASCAL_RE.match(v) else to_pascal(v)


class DeletedForeign(BaseModel):
    kind: Literal["event", "card", "relic"]
    entry_id: str
    source_file: Optional[str] = None


class ModProject(BaseModel):
    schema_version: int = SCHEMA_VERSION
    manifest: Manifest = Field(default_factory=Manifest)
    namespace: str = ""  # C# root namespace; defaults to manifest.id
    languages: list[str] = Field(default_factory=lambda: ["eng", "zht"])
    writer: str = "baselib"
    # Extra C# `using` lines (GlobalUsings.cs) for hand-written code only.
    # Generated files carry their own usings (writers/baselib.py FILE_USINGS).
    csharp_usings: list[str] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    cards: list[Card] = Field(default_factory=list)
    relics: list[Relic] = Field(default_factory=list)
    deleted_foreign: list[DeletedForeign] = Field(default_factory=list)
    has_source_tree: bool = False  # imported source kept under source/

    @property
    def ns(self) -> str:
        return self.namespace or self.manifest.id

    @property
    def id_prefix(self) -> str:
        """BaseLib prefixes model ids with the first namespace segment in
        upper case: namespace Test.Scripts + class TestCard -> TEST-TEST_CARD."""
        return self.ns.split(".")[0].upper()

    def entry_id(self, class_name: str) -> str:
        return f"{self.id_prefix}-{to_upper_snake(class_name)}"

    def key_of(self, ent) -> str:
        return ent.loc_key or self.entry_id(ent.id)

    def find(self, kind: str, ent_id: str):
        coll = {"event": self.events, "card": self.cards, "relic": self.relics}[kind]
        for x in coll:
            if x.id == ent_id:
                return x
        return None
