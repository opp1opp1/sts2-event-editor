"""BaseLib (Alchyr.Sts2.BaseLib) C# writer.

Every game-API call the generator emits lives in the tables below
(EFFECT_TEMPLATES, CARD_*, RELIC_*), each marked VERIFIED (seen in public
BaseLib / tutorial code) or UNVERIFIED (best guess, check when compiling).
If a call turns out wrong, fix the template here once and re-export.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .. import images
from ..models import Card, Effect, Event, ModProject, Relic, to_pascal
from ..validate import normalize_event
from .base import ModWriter, register

# ------------------------------------------------------------ namespaces

# Every generated .cs file starts with these, so it compiles on its own no
# matter what GlobalUsings.cs says. Checked 2026-12-13: BaseLib names from the
# BaseLib 3.4.9 NuGet DLL; game names from the type references in that DLL
# and from decompiled sts2 sources (0.111).
GAME_NS = "MegaCrit.Sts2.Core"
FILE_USINGS = [
    "System",
    "System.Collections.Generic",
    "System.Linq",
    "System.Threading.Tasks",
    "BaseLib.Abstracts",                         # CustomEventModel, CustomCardModel, CustomRelicModel
    "BaseLib.Utils",                             # [Pool], CommonActions
    GAME_NS + ".Combat",                         # CombatState
    GAME_NS + ".Commands",                       # PlayerCmd, CreatureCmd, RelicCmd, CardPileCmd, PowerCmd, RewardsCmd
    GAME_NS + ".Entities.Cards",                 # CardPlay, CardType, CardRarity, TargetType, CardKeyword
    GAME_NS + ".Entities.Creatures",             # Creature
    GAME_NS + ".Entities.Gold",                  # GoldLossType
    GAME_NS + ".Entities.Players",               # Player
    GAME_NS + ".Entities.Relics",                # RelicRarity
    GAME_NS + ".Events",                         # EventOption
    GAME_NS + ".Factories",                      # RelicFactory
    GAME_NS + ".GameActions.Multiplayer",        # PlayerChoiceContext, ThrowingPlayerChoiceContext
    GAME_NS + ".Localization.DynamicVars",       # DynamicVar, DamageVar, BlockVar, CardsVar, EnergyVar
    GAME_NS + ".Models",                         # ModelDb, ActModel
    GAME_NS + ".Models.CardPools",               # ColorlessCardPool, ...
    GAME_NS + ".Models.RelicPools",              # SharedRelicPool, ...
    GAME_NS + ".Rewards",                        # CardReward, PotionReward
    GAME_NS + ".Runs",                           # CardCreationOptions
    GAME_NS + ".ValueProps",                     # ValueProp
]
# Game content referenced by name (relics, cards, powers, acts) is written
# fully qualified, so a game class can never clash with one of the mod's own.
GAME_CONTENT_NS = {"relic": GAME_NS + ".Models.Relics", "card": GAME_NS + ".Models.Cards",
                   "power": GAME_NS + ".Models.Powers", "act": GAME_NS + ".Models.Acts"}
# Old editor defaults, now covered by FILE_USINGS.
OLD_DEFAULT_USINGS = {"BaseLib.Abstracts", "MegaCrit.Sts2.Core.GameActions.Multiplayer"}


def file_usings() -> str:
    return "".join(f"using {u};\n" for u in FILE_USINGS) + "\n"


# ------------------------------------------------------------ API tables

# (template, verified)
EFFECT_TEMPLATES: dict[str, tuple[str, bool]] = {
    "gain_gold": ("await PlayerCmd.GainGold({amount}, Owner!);", True),
    "lose_gold": ("await PlayerCmd.LoseGold({amount}, Owner!, GoldLossType.Stolen);", True),
    "lose_hp": ("await CreatureCmd.Damage(new ThrowingPlayerChoiceContext(), Owner!.Creature, {amount}, "
                "ValueProp.Unblockable | ValueProp.Unpowered, null, null);", True),
    "heal": ("await CreatureCmd.Heal(Owner!.Creature, {amount});", True),
    "gain_max_hp": ("await CreatureCmd.GainMaxHp(Owner!.Creature, {amount});", True),
    "lose_max_hp": ("await CreatureCmd.LoseMaxHp(new ThrowingPlayerChoiceContext(), Owner!.Creature, {amount}, false);", True),
    "obtain_relic_random": ("await RelicCmd.Obtain(RelicFactory.PullNextRelicFromFront(Owner!, Rng).ToMutable(), Owner!);", True),
    "obtain_relic": ("await RelicCmd.Obtain(ModelDb.Relic<{ref}>().ToMutable(), Owner!);", True),
    "add_curse": ("await CardPileCmd.AddCurseToDeck<{ref}>(Owner!);", True),
    # Same verified command; if it refuses non-curse cards, swap in the
    # game's add-to-deck command here.
    "add_card": ("await CardPileCmd.AddCurseToDeck<{ref}>(Owner!);", False),
    "card_reward": ("await RewardsCmd.OfferCustom(Owner!, [new CardReward(CardCreationOptions.ForNonCombatWithDefaultOdds("
                    "[Owner!.Character.CardPool]), {count}, Owner!)]);", True),
    "potion_reward": ("await RewardsCmd.OfferCustom(Owner!, [new PotionReward(Owner!)]);", True),
    "remove_card": ("// TODO remove_card x{count}: the game's card-removal selection command is not documented yet.", False),
    "upgrade_card": ("// TODO upgrade_card x{count}: the game's card-upgrade selection command is not documented yet.", False),
}

CARD_PLAY: dict[str, tuple[str, bool]] = {
    "attack_single": ('await CommonActions.CardAttack(this, play.Target, vfx: "vfx/vfx_attack_slash").Execute(choiceContext);', True),
    "attack_all": ('await CommonActions.CardAttack(this, play, vfx: "vfx/vfx_attack_slash").Execute(choiceContext);', True),
    "block": ("await CreatureCmd.GainBlock(Owner.Creature, DynamicVars.Block, play);", True),
    "draw": ("await CardPileCmd.Draw(choiceContext, DynamicVars.Cards.IntValue, Owner);", True),
    "energy": ("await PlayerCmd.GainEnergy(DynamicVars.Energy.IntValue, Owner);", True),
    "power_enemy": ("await PowerCmd.Apply<{power}Power>(choiceContext, play.Target!, {amount}, Owner.Creature, this);", True),
    "power_self": ("await PowerCmd.Apply<{power}Power>(choiceContext, Owner.Creature, {amount}, Owner.Creature, this);", True),
    "power_all": ("await PowerCmd.Apply<{power}Power>(choiceContext, CombatState!.HittableEnemies, {amount}, Owner.Creature, this);", True),
}

RELIC_HOOKS: dict[str, tuple[str, bool]] = {
    "turn_start": ("public override async Task AfterPlayerTurnStart(PlayerChoiceContext choiceContext, Player player)", True),
    "combat_start": ("public override async Task BeforeCombatStart()", True),
    "on_obtain": ("public override async Task AfterObtained()", True),
}

RELIC_ACTIONS: dict[str, tuple[str, bool]] = {
    "gain_block": ("await CreatureCmd.GainBlock(Owner.Creature, DynamicVars.Block, null);", True),
    "draw": ("await CardPileCmd.Draw({ctx}, DynamicVars.Cards.IntValue, Owner);", True),
    "gain_energy": ("await PlayerCmd.GainEnergy(DynamicVars.Energy.IntValue, Owner);", True),
    "apply_power_self": ("await PowerCmd.Apply<{power}Power>({ctx}, Owner.Creature, {amount}, Owner.Creature, null);", True),
    "apply_power_enemies": ("await PowerCmd.Apply<{power}Power>({ctx}, Owner.Creature.CombatState!.HittableEnemies, "
                            "{amount}, Owner.Creature, null);", True),
    "heal": ("await CreatureCmd.Heal(Owner.Creature, {amount});", True),
    "gain_gold": ("await PlayerCmd.GainGold({amount}, Owner);", True),
}

# Files written once and then left alone, so a user's manual fixes survive.
WRITE_ONCE = {"Scripts/GlobalUsings.cs", "Scripts/ModEntry.cs", "local.props"}

SKIP_COPY = {"bin", "obj", ".godot", ".vs", ".idea", "export"}


def _qualify(kind: str, name: str, ns: str, own: set[str]) -> str:
    """Own content -> global::<ns>.Cards.X; game content -> global::MegaCrit...X."""
    name = name.strip()
    if name.startswith("global::") or "." in name:
        return name if name.startswith("global::") else "global::" + name
    if name in own:
        sub = {"relic": "Relics", "card": "Cards"}[kind]
        return f"global::{ns}.{sub}.{name}"
    return f"global::{GAME_CONTENT_NS[kind]}.{name}"


def _cs_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _mark(code: str, verified: bool) -> str:
    return code if verified else code + "  // UNVERIFIED API"


def _indent(lines: list[str], n: int) -> str:
    pad = " " * n
    return "\n".join(pad + ln if ln else "" for ln in lines)


@register
class BaseLibWriter(ModWriter):
    name = "baselib"

    # --------------------------------------------------------- C# sources

    def event_cs(self, p: ModProject, ev: Event) -> str:
        ev = normalize_event(ev.model_copy(deep=True))
        res = p.manifest.id
        entry_lower = p.key_of(ev).lower()
        card_ids = {c.id for c in p.cards}
        relic_ids = {r.id for r in p.relics}
        pages = {pg.id: pg for pg in ev.pages}

        def option_list(page_id: str) -> str:
            pg = pages.get(page_id)
            if not pg:
                return "[]"
            if page_id == "INITIAL":
                return "[" + ", ".join(f"Option({to_pascal(o.id.lower())})" for o in pg.options) + "]"
            return "[" + ", ".join(f'Option({to_pascal(o.id.lower())}, "{page_id}")' for o in pg.options) + "]"

        methods = []
        for pg in ev.pages:
            for o in pg.options:
                body: list[str] = []
                for e in o.effects:
                    body.extend(self._effect(e, card_ids, relic_ids, p.ns))
                if o.next.type == "page" and pages.get(o.next.page) and pages[o.next.page].options:
                    body.append(f'SetEventState(PageDescription("{o.next.page}"), {option_list(o.next.page)});')
                else:
                    body.append(f'SetEventFinished(PageDescription("{o.next.page}"));')
                if not any(ln.lstrip().startswith("await") for ln in body):
                    body.insert(0, "await Task.CompletedTask;")
                methods.append(
                    f"    // page {pg.id}, option {o.id}\n"
                    f"    private async Task {to_pascal(o.id.lower())}()\n    {{\n{_indent(body, 8)}\n    }}"
                )

        acts = ""
        if ev.acts:
            acts = ("    // Limit to acts (UNVERIFIED property shape; remove to use the shared pool)\n"
                    "    // public override IEnumerable<ActModel> Acts => [" +
                    ", ".join(f"ModelDb.Act<{_qualify('act', a, p.ns, set())}>()" for a in ev.acts) + "];\n\n")
        portrait = ""
        if ev.portrait:
            portrait = (f'    public override string? CustomInitialPortraitPath => '
                        f'"res://{res}/images/events/{entry_lower}.png";\n\n')
        return (
            f"// <auto-generated> by StS2 Event Editor. Edit in the editor, not here. </auto-generated>\n"
            + file_usings() +
            f"namespace {p.ns}.Events;\n\n"
            f"public sealed class {ev.id} : CustomEventModel\n{{\n"
            f"{portrait}{acts}"
            f"    protected override IReadOnlyList<EventOption> GenerateInitialOptions() => {option_list('INITIAL')};\n\n"
            + "\n\n".join(methods) + "\n}\n"
        )

    def _effect(self, e: Effect, card_ids: set[str], relic_ids: set[str], ns: str = "") -> list[str]:
        if e.type == "custom_code":
            return (e.code or "").splitlines()
        key = e.type
        ref = (e.ref or "").strip()
        if e.type == "obtain_relic" and (not ref or ref.upper() == "RANDOM"):
            key = "obtain_relic_random"
        tpl, ok = EFFECT_TEMPLATES[key]
        if "{ref}" in tpl:
            if not re.fullmatch(r"(global::)?[A-Za-z_][A-Za-z0-9_.]*", ref):
                return [f"// skipped {e.type}: invalid reference {ref!r}"]
            if key == "obtain_relic":
                ref = _qualify("relic", ref, ns, relic_ids)
            else:
                ref = _qualify("card", ref, ns, card_ids)
        n = max(1, e.count or 1)
        line = _mark(tpl.format(amount=e.amount or 0, count=n, ref=ref), ok)
        if e.type == "add_card" and n > 1:
            return [f"for (var i = 0; i < {n}; i++)", "    " + line]
        if e.type == "card_reward":
            return [line]
        return [line]

    @staticmethod
    def _power(name: str) -> str:
        n = to_pascal(name)
        if n.endswith("Power"):
            n = n[:-5]
        return f"global::{GAME_CONTENT_NS['power']}.{n}"

    def card_cs(self, p: ModProject, c: Card) -> str:
        res = p.manifest.id
        vars_, play, upg = [], [], []
        if c.damage:
            vars_.append(f"new DamageVar({c.damage}, ValueProp.Move)")
            play.append(_mark(*CARD_PLAY["attack_all" if c.target == "AllEnemies" else "attack_single"]))
            if c.upgrade.damage:
                upg.append(f"DynamicVars.Damage.UpgradeValueBy({c.upgrade.damage}m);")
        if c.block:
            vars_.append(f"new BlockVar({c.block}, ValueProp.Move)")
            play.append(_mark(*CARD_PLAY["block"]))
            if c.upgrade.block:
                upg.append(f"DynamicVars.Block.UpgradeValueBy({c.upgrade.block}m);")
        if c.draw:
            vars_.append(f"new CardsVar({c.draw})")
            play.append(_mark(*CARD_PLAY["draw"]))
            if c.upgrade.draw:
                upg.append(f"DynamicVars.Cards.UpgradeValueBy({c.upgrade.draw}m);")
        if c.energy:
            vars_.append(f"new EnergyVar({c.energy})")
            play.append(_mark(*CARD_PLAY["energy"]))
            if c.upgrade.energy:
                upg.append(f"DynamicVars.Energy.UpgradeValueBy({c.upgrade.energy}m);")
        for pw in c.powers:
            key = {"enemy": "power_enemy", "self": "power_self", "all_enemies": "power_all"}[pw.target]
            tpl, ok = CARD_PLAY[key]
            play.append(_mark(tpl.format(power=self._power(pw.power), amount=pw.amount), ok))
        if c.upgrade.cost is not None and c.upgrade.cost != c.cost:
            upg.append(f"EnergyCost.UpgradeBy({c.upgrade.cost - c.cost});")
        if not play:
            play.append("await Task.CompletedTask;")
        keywords = ""
        if c.exhaust:
            keywords = "    public override IEnumerable<CardKeyword> CanonicalKeywords => [CardKeyword.Exhaust];\n\n"
        art = f'    public override string PortraitPath => "res://{res}/images/cards/{c.id}.png";\n\n' if c.art else ""
        return (
            f"// <auto-generated> by StS2 Event Editor. </auto-generated>\n"
            + file_usings() +
            f"namespace {p.ns}.Cards;\n\n"
            f"[Pool(typeof({c.pool}))]\n"
            f"public sealed class {c.id}() : CustomCardModel({c.cost}, CardType.{c.type}, CardRarity.{c.rarity}, TargetType.{c.target})\n{{\n"
            f"{art}{keywords}"
            f"    protected override IEnumerable<DynamicVar> CanonicalVars => [{', '.join(vars_)}];\n\n"
            f"    protected override async Task OnPlay(PlayerChoiceContext choiceContext, CardPlay play)\n    {{\n"
            f"{_indent(play, 8)}\n    }}\n\n"
            f"    protected override void OnUpgrade()\n    {{\n{_indent(upg, 8)}\n    }}\n}}\n"
        )

    def relic_cs(self, p: ModProject, r: Relic) -> str:
        res = p.manifest.id
        lower = p.key_of(r).lower()
        vars_, body = [], []
        ctx = "choiceContext" if r.trigger == "turn_start" else "new ThrowingPlayerChoiceContext()"
        for a in r.actions:
            if a.type == "custom_code":
                body.extend((a.code or "").splitlines())
                continue
            if a.type == "gain_block":
                vars_.append(f"new BlockVar({a.amount}, ValueProp.Unpowered)")
            elif a.type == "draw":
                vars_.append(f"new CardsVar({a.amount})")
            elif a.type == "gain_energy":
                vars_.append(f"new EnergyVar({a.amount})")
            tpl, ok = RELIC_ACTIONS[a.type]
            body.append(_mark(tpl.format(ctx=ctx, amount=a.amount, power=self._power(a.power or "Strength")), ok))
        hook = ""
        if r.trigger != "passive":
            sig, ok = RELIC_HOOKS[r.trigger]
            guard = ["if (player != Owner) return;"] if r.trigger == "turn_start" else []
            if r.first_turn_only and r.trigger == "turn_start":
                guard.append("if (Owner.Creature.CombatState?.RoundNumber != 1) return;")
            hook = (f"    {sig}{'' if ok else '  // UNVERIFIED hook name'}\n    {{\n"
                    + _indent(guard + ["Flash();"] + (body or ["await Task.CompletedTask;"]), 8)
                    + "\n    }\n")
        icons = ""
        if r.icon:
            icons = (f'    public override string PackedIconPath => "res://{res}/images/relics/{lower}.png";\n'
                     f'    protected override string PackedIconOutlinePath => "res://{res}/images/relics/{lower}_outline.png";\n'
                     f'    protected override string BigIconPath => "res://{res}/images/relics/{lower}_big.png";\n\n')
        return (
            f"// <auto-generated> by StS2 Event Editor. </auto-generated>\n"
            + file_usings() +
            f"namespace {p.ns}.Relics;\n\n"
            f"[Pool(typeof({r.pool}))]\n"
            f"public sealed class {r.id} : CustomRelicModel\n{{\n"
            f"    public override RelicRarity Rarity => RelicRarity.{r.rarity};\n\n"
            f"{icons}"
            f"    protected override IEnumerable<DynamicVar> CanonicalVars => [{', '.join(vars_)}];\n\n"
            f"{hook}}}\n"
        )

    def preview(self, project: ModProject, kind: str, ent_id: str) -> str:
        x = project.find(kind, ent_id)
        if x is None:
            raise KeyError(ent_id)
        if not x.managed:
            return f"// Imported {kind}: original code is kept as-is ({x.source_file})."
        return {"event": self.event_cs, "card": self.card_cs, "relic": self.relic_cs}[kind](project, x)

    # ------------------------------------------------------- localization

    @staticmethod
    def _card_desc(text: str) -> str:
        # {Damage} -> {Damage:diff()} so upgraded values are highlighted
        return re.sub(r"\{(Damage|Block)\}", r"{\1:diff()}", text)

    def localization(self, p: ModProject) -> dict[str, dict[str, dict[str, str]]]:
        """lang -> file -> key -> text"""
        out: dict[str, dict[str, dict[str, str]]] = {}
        for lang in p.languages:
            ev_j: dict[str, str] = {}
            for ev in p.events:
                ev = normalize_event(ev.model_copy(deep=True))
                k = p.key_of(ev)
                ev_j[f"{k}.title"] = _pick(ev.title, lang)
                for pg in ev.pages:
                    ev_j[f"{k}.pages.{pg.id}.description"] = _pick(pg.description, lang)
                    for o in pg.options:
                        ev_j[f"{k}.pages.{pg.id}.options.{o.id}.title"] = _pick(o.title, lang)
                        ev_j[f"{k}.pages.{pg.id}.options.{o.id}.description"] = _pick(o.description, lang)
            card_j: dict[str, str] = {}
            for c in p.cards:
                k = p.key_of(c)
                card_j[f"{k}.title"] = _pick(c.title, lang)
                card_j[f"{k}.description"] = self._card_desc(_pick(c.description, lang))
            relic_j: dict[str, str] = {}
            for r in p.relics:
                k = p.key_of(r)
                relic_j[f"{k}.title"] = _pick(r.title, lang)
                relic_j[f"{k}.description"] = _pick(r.description, lang)
                relic_j[f"{k}.flavor"] = _pick(r.flavor, lang)
            out[lang] = {"events.json": ev_j, "cards.json": card_j, "relics.json": relic_j}
        return out

    # ------------------------------------------------------------ project

    def _scaffold(self, p: ModProject) -> dict[str, str]:
        mid = p.manifest.id
        manifest = {
            "id": mid, "name": p.manifest.name, "author": p.manifest.author,
            "description": p.manifest.description, "version": p.manifest.version,
            "has_pck": True, "has_dll": True,
            # The game reads a list of {"id", "min_version"} objects
            # (MegaCrit.Sts2.Core.Modding.ModDependency), not plain strings.
            "dependencies": [{"id": d, "min_version": "0.0.0"} for d in p.manifest.dependencies if d],
            "affects_gameplay": p.manifest.affects_gameplay,
        }
        extras = [u for u in dict.fromkeys(x.strip() for x in p.csharp_usings)
                  if u and u not in FILE_USINGS and u not in OLD_DEFAULT_USINGS]
        usings = "".join(f"global using {u};\n" for u in extras)
        return {
            f"{mid}.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            f"{mid}.csproj": CSPROJ.format(mid=mid),
            "project.godot": PROJECT_GODOT.format(mid=mid),
            "export_presets.cfg": EXPORT_PRESETS.format(mid=mid),
                        "build.ps1": BUILD_PS1.replace("__MID__", mid),
            "build.sh": BUILD_SH.replace("__MID__", mid),
            "Scripts/GlobalUsings.cs": GLOBAL_USINGS_HEAD + usings,
            "Scripts/ModEntry.cs": MOD_ENTRY.format(ns=p.ns, mid=mid),
            "BUILD.md": BUILD_MD.format(mid=mid),
            ".gitignore": "bin/\nobj/\n.godot/\nlocal.props\n*.pck\nexport/\n",
        }

    @staticmethod
    def _upgrade_old_files(out_dir: Path) -> None:
        """Fix files that older editor versions wrote once and never touch again."""
        gu = out_dir / "Scripts" / "GlobalUsings.cs"
        if gu.exists() and gu.read_text(encoding="utf-8-sig", errors="replace").startswith(OLD_GLOBAL_USINGS_HEAD):
            gu.unlink()  # regenerated below
        me = out_dir / "Scripts" / "ModEntry.cs"
        if me.exists():
            t = me.read_text(encoding="utf-8-sig", errors="replace")
            if "[ModInitializer(" in t and "MegaCrit.Sts2.Core.Modding" not in t:
                me.write_text("using MegaCrit.Sts2.Core.Modding;\n" + t, encoding="utf-8")

    def write(self, project: ModProject, assets: Path, out_dir: Path,
              source_tree: Path | None = None) -> list[str]:
        p = project
        mid = p.manifest.id
        written: list[str] = []
        out_dir.mkdir(parents=True, exist_ok=True)

        if source_tree and source_tree.exists():
            for item in source_tree.iterdir():
                if item.name in SKIP_COPY:
                    continue
                dst = out_dir / item.name
                if item.is_dir():
                    shutil.copytree(item, dst, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns(*SKIP_COPY))
                else:
                    shutil.copy2(item, dst)

        res_root = self._resource_root(out_dir, mid)

        self._upgrade_old_files(out_dir)

        def put(rel: str, text: str) -> None:
            f = out_dir / rel
            if rel in WRITE_ONCE and f.exists():
                return
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
            written.append(rel)

        for rel, text in self._scaffold(p).items():
            if source_tree and rel.endswith((".csproj", "project.godot", "export_presets.cfg")) and (out_dir / rel).exists():
                continue  # keep the imported project's own build files
            put(rel, text)

        # deleted imported content
        for d in p.deleted_foreign:
            if d.source_file and (out_dir / d.source_file).exists():
                (out_dir / d.source_file).unlink()

        for ev in p.events:
            if ev.managed:
                put(f"Scripts/Events/{ev.id}.cs", self.event_cs(p, ev))
        for c in p.cards:
            if c.managed:
                put(f"Scripts/Cards/{c.id}.cs", self.card_cs(p, c))
        for r in p.relics:
            if r.managed:
                put(f"Scripts/Relics/{r.id}.cs", self.relic_cs(p, r))

        # localization: merge into existing files
        deleted_prefixes = tuple(d.entry_id + "." for d in p.deleted_foreign)
        for lang, files in self.localization(p).items():
            for fname, keys in files.items():
                f = res_root / "localization" / lang / fname
                data: dict[str, str] = {}
                if f.exists():
                    try:
                        data = json.loads(f.read_text(encoding="utf-8-sig"))
                    except json.JSONDecodeError:
                        data = {}
                data = {k: v for k, v in data.items() if not k.startswith(deleted_prefixes)}
                data.update(keys)
                if not data:
                    continue
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written.append(str(f.relative_to(out_dir)))

        # images
        img = res_root / "images"
        for ev in p.events:
            src = assets / ev.portrait if ev.portrait else None
            if src and src.exists():
                dst = img / "events" / f"{p.key_of(ev).lower()}.png"
                dst.parent.mkdir(parents=True, exist_ok=True)
                images.make_event_portrait(src, dst)
                written.append(str(dst.relative_to(out_dir)))
        for c in p.cards:
            src = assets / c.art if c.art else None
            if src and src.exists():
                dst = img / "cards" / f"{c.id}.png"
                dst.parent.mkdir(parents=True, exist_ok=True)
                images.make_card_art(src, dst)
                written.append(str(dst.relative_to(out_dir)))
        for r in p.relics:
            src = assets / r.icon if r.icon else None
            if src and src.exists():
                base = img / "relics" / p.key_of(r).lower()
                base.parent.mkdir(parents=True, exist_ok=True)
                images.make_relic_icons(src, Path(f"{base}_big.png"), Path(f"{base}.png"), Path(f"{base}_outline.png"))
                written += [str(Path(f"{base}{s}.png").relative_to(out_dir)) for s in ("_big", "", "_outline")]

        # editor sidecar: makes the exported mod re-importable losslessly
        side = out_dir / "sts2edit"
        side.mkdir(exist_ok=True)
        (side / "project.json").write_text(p.model_dump_json(indent=2), encoding="utf-8")
        used = {x for x in [*(e.portrait for e in p.events), *(c.art for c in p.cards), *(r.icon for r in p.relics)] if x}
        (side / "assets").mkdir(exist_ok=True)
        for name in used:
            if (assets / name).exists():
                shutil.copy2(assets / name, side / "assets" / name)
        written.append("sts2edit/project.json")
        return written

    @staticmethod
    def _resource_root(out_dir: Path, mid: str) -> Path:
        """The Godot resource folder holding localization/ and images/.
        Imported mods may use a folder name other than the mod id."""
        if (out_dir / mid / "localization").exists():
            return out_dir / mid
        for d in sorted(out_dir.iterdir()):
            if d.is_dir() and (d / "localization").is_dir() and d.name not in SKIP_COPY:
                return d
        return out_dir / mid


def _pick(loc: dict[str, str], lang: str) -> str:
    if loc.get(lang):
        return loc[lang]
    for fb in ("eng", "zht", "zhs"):
        if loc.get(fb):
            return loc[fb]
    return next(iter(loc.values()), "")


# --------------------------------------------------------------- templates

CSPROJ = """<Project Sdk="Godot.NET.Sdk/4.5.1">
  <!-- Generated by StS2 Event Editor. local.props (game paths) is written
       automatically by the editor's one-click build or by build.ps1. -->
  <Import Project="local.props" Condition="Exists('local.props')" />
  <PropertyGroup>
    <TargetFramework>net9.0</TargetFramework>
    <EnableDynamicLoading>true</EnableDynamicLoading>
    <Nullable>enable</Nullable>
    <LangVersion>latest</LangVersion>
    <RootNamespace>{mid}</RootNamespace>
    <AssemblyName>{mid}</AssemblyName>
  </PropertyGroup>
  <ItemGroup>
    <Reference Include="sts2">
      <HintPath>$(Sts2DataDir)/sts2.dll</HintPath>
      <Private>false</Private>
    </Reference>
    <Reference Include="0Harmony">
      <HintPath>$(Sts2DataDir)/0Harmony.dll</HintPath>
      <Private>false</Private>
    </Reference>
    <PackageReference Include="Alchyr.Sts2.BaseLib" Version="*" />
  </ItemGroup>
</Project>
"""

LOCAL_PROPS = """<Project>
  <PropertyGroup>
    <!-- Game install folder -->
    <Sts2Dir>C:\\Program Files (x86)\\Steam\\steamapps\\common\\Slay the Spire 2</Sts2Dir>
    <!-- Folder that contains sts2.dll inside the game install (check yours) -->
    <Sts2DataDir>$(Sts2Dir)\\data_sts2_windows_x86_64</Sts2DataDir>
  </PropertyGroup>
</Project>
"""

PROJECT_GODOT = """; Generated by StS2 Event Editor
config_version=5

[application]
config/name="{mid}"

[dotnet]
project/assembly_name="{mid}"
"""

EXPORT_PRESETS = """[preset.0]
name="Windows Desktop"
platform="Windows Desktop"
runnable=false
export_filter="resources"
export_files=PackedStringArray()
include_filter="{mid}/*"
exclude_filter="Scripts/*, sts2edit/*"
export_path="{mid}.pck"
"""

GLOBAL_USINGS_HEAD = """// Extra namespaces for your own hand-written code (editor: project settings,
// "C# using"). The generated files list their own usings at the top, so
// nothing here is needed for them. This file is not overwritten once it exists.
"""
# First line of the old (pre 2026-12-13) generated GlobalUsings.cs; a file that
# still starts with it was never hand-edited and gets replaced.
OLD_GLOBAL_USINGS_HEAD = "// Namespaces for the generated code. Only the ones confirmed in public docs"

MOD_ENTRY = """using Godot;
using HarmonyLib;
using MegaCrit.Sts2.Core.Modding;

namespace {ns};

[ModInitializer(nameof(Initialize))]
public partial class ModEntry : Node
{{
    public const string ModId = "{mid}";

    public static void Initialize()
    {{
        // BaseLib registers CustomEventModel / CustomCardModel / CustomRelicModel
        // subclasses automatically ([Pool] attributes, shared event pool).
        new Harmony(ModId).PatchAll();
    }}
}}
"""

BUILD_PS1 = r"""# Build __MID__ without the editor: DLL with dotnet, PCK with Godot 4.5.1 (.NET),
# then copy into the game's mods folder. The editor's "build and install"
# button does the same thing for you.
# Keep this file ASCII-only: Windows PowerShell 5.1 misreads UTF-8 without BOM.
param(
  [string]$Godot = "",
  [string]$GameDir = "",
  [switch]$NoInstall
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$ModId = "__MID__"

function Find-Game {
  $roots = @()
  foreach ($k in @("HKCU:\Software\Valve\Steam", "HKLM:\SOFTWARE\WOW6432Node\Valve\Steam", "HKLM:\SOFTWARE\Valve\Steam")) {
    $v = Get-ItemProperty -Path $k -ErrorAction SilentlyContinue
    if ($v -and $v.SteamPath) { $roots += $v.SteamPath }
    if ($v -and $v.InstallPath) { $roots += $v.InstallPath }
  }
  $libs = @()
  foreach ($r in $roots) {
    $libs += $r
    $vdf = Join-Path $r "steamapps\libraryfolders.vdf"
    if (Test-Path $vdf) {
      foreach ($m in [regex]::Matches((Get-Content $vdf -Raw), '"path"\s+"([^"]+)"')) {
        $libs += ($m.Groups[1].Value -replace '\\\\', '\')
      }
    }
  }
  foreach ($l in $libs) {
    $g = Join-Path $l "steamapps\common\Slay the Spire 2"
    if (Test-Path (Join-Path $g "data_sts2_windows_x86_64\sts2.dll")) { return $g }
  }
  return $null
}

function Find-Godot {
  foreach ($n in @("godot-mono", "godot", "godot4")) {
    $c = Get-Command $n -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
  }
  $dirs = @("$env:USERPROFILE\Desktop", "$env:USERPROFILE\Downloads", "$env:USERPROFILE\Documents", "$env:LOCALAPPDATA\Programs", "$env:ProgramFiles", "C:\Godot")
  foreach ($d in $dirs) {
    if (-not (Test-Path $d)) { continue }
    $f = Get-ChildItem -Path $d -Recurse -Depth 2 -Filter "Godot*mono*console.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $f) { $f = Get-ChildItem -Path $d -Recurse -Depth 2 -Filter "Godot*mono*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 }
    if ($f) { return $f.FullName }
  }
  return $null
}

if (-not $GameDir) { $GameDir = Find-Game }
if (-not $GameDir) { Write-Error "Slay the Spire 2 not found. Run again with -GameDir 'D:\path\to\Slay the Spire 2'" }
$DataDir = Join-Path $GameDir "data_sts2_windows_x86_64"
if (-not $Godot) { $Godot = Find-Godot }
if (-not $Godot) { Write-Error "Godot 4.5.1 .NET not found. Run again with -Godot 'C:\path\to\Godot_v4.5.1-stable_mono_win64_console.exe'" }

$props = "<Project><PropertyGroup><Sts2Dir>$GameDir</Sts2Dir><Sts2DataDir>$DataDir</Sts2DataDir></PropertyGroup></Project>"
Set-Content -Path local.props -Value $props -Encoding ASCII
Write-Host "Game:  $GameDir"
Write-Host "Godot: $Godot"

$env:DOTNET_CLI_UI_LANGUAGE = "en"
$env:MSBUILDDISABLENODEREUSE = "1"
dotnet build -c Release -nologo -nodeReuse:false
if ($LASTEXITCODE -ne 0) { Write-Error "dotnet build failed" }

New-Item -ItemType Directory -Force export | Out-Null
Set-Content -Path export\.gdignore -Value "" -Encoding ASCII
$env:IsInnerGodotExport = "true"
& $Godot --headless --path . --import
& $Godot --headless --path . --export-pack "Windows Desktop" (Join-Path $PSScriptRoot "export\$ModId.pck")
if (-not (Test-Path "export\$ModId.pck")) { Write-Error "Godot did not create export\$ModId.pck" }

$dll = Get-ChildItem -Recurse -Filter "$ModId.dll" .godot\mono\temp\bin, bin -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($NoInstall) { Write-Host "Built: $($dll.FullName) and export\$ModId.pck"; exit 0 }
$dst = Join-Path $GameDir "mods\$ModId"
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item "$ModId.json", "export\$ModId.pck", $dll.FullName $dst -Force
Write-Host "Installed to $dst"
"""

BUILD_SH = r"""#!/usr/bin/env bash
# Build __MID__ without the editor: DLL with dotnet, PCK with Godot 4.5.1 (.NET),
# then install. The editor's "build and install" button does the same thing.
set -euo pipefail
cd "$(dirname "$0")"
MOD_ID="__MID__"
GODOT="${GODOT:-godot}"
if [ -z "${GAME_DIR:-}" ]; then
  for d in "$HOME/.steam/steam" "$HOME/.local/share/Steam" "$HOME/Library/Application Support/Steam"; do
    [ -d "$d/steamapps/common/Slay the Spire 2" ] && GAME_DIR="$d/steamapps/common/Slay the Spire 2" && break
  done
fi
[ -n "${GAME_DIR:-}" ] || { echo "Set GAME_DIR to your Slay the Spire 2 folder"; exit 1; }
DLL_DIR="$(dirname "$(find "$GAME_DIR" -name sts2.dll -path '*data_sts2_*' | head -1)")"
MODS_DIR="$GAME_DIR/mods"
case "$DLL_DIR" in *.app/Contents/Resources/*) MODS_DIR="${DLL_DIR%/Resources/*}/MacOS/mods";; esac
printf '<Project><PropertyGroup><Sts2Dir>%s</Sts2Dir><Sts2DataDir>%s</Sts2DataDir></PropertyGroup></Project>\n' "$GAME_DIR" "$DLL_DIR" > local.props
DOTNET_CLI_UI_LANGUAGE=en MSBUILDDISABLENODEREUSE=1 dotnet build -c Release -nologo -nodeReuse:false
mkdir -p export && : > export/.gdignore
IsInnerGodotExport=true "$GODOT" --headless --path . --import || true
IsInnerGodotExport=true "$GODOT" --headless --path . --export-pack "Windows Desktop" "$PWD/export/$MOD_ID.pck"
DLL="$(find .godot/mono/temp/bin bin -name "$MOD_ID.dll" 2>/dev/null | head -1)"
DST="$MODS_DIR/$MOD_ID"
mkdir -p "$DST"
cp "$MOD_ID.json" "export/$MOD_ID.pck" "$DLL" "$DST/"
echo "Installed to $DST"
"""

BUILD_MD = """# Building {mid}

Generated by StS2 Event Editor. Requirements: .NET 9 SDK, Godot 4.5.1 (.NET
build), Slay the Spire 2 installed, BaseLib installed in the game's mods folder.

Easiest: press "編譯並安裝到遊戲" in the editor. It finds the game, dotnet and
Godot, builds, packs and installs, and lists compile errors.

Without the editor: run `build.ps1` (Windows; finds the game through Steam,
`-GameDir` / `-Godot` to override) or `./build.sh` (`GAME_DIR` / `GODOT`).
Both write `local.props` themselves.

Lines marked `// UNVERIFIED API` use game calls that were not confirmed in
public docs when this was generated. If one fails to compile, fix the matching
template in the editor's `app/writers/baselib.py` and export again, so the fix
applies to every event.

`sts2edit/` holds the editor project; importing this folder back into the
editor restores everything losslessly.
"""
