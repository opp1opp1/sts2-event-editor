"""Someone else's mod, item by item: cards, relics, events, powers and potions
recognized in its decompiled C# and the localization JSON in its pck.

- recognition on decompiled code shaped like ilspycmd's output (primary
  constructors turned into `: base(...)`, collection expressions turned into
  arrays, `12m` decimals), own abstract base classes, unknown model types
  listed as "other", text-only items from the pck, matching pictures
- saving numbers edits the C# literal in place (with undo history); bad values
  are refused; saving text keeps the edit in the workspace and the rebuilt pck
  carries it; resetting text; REST endpoints
- with dotnet and ilspycmd present: compile a small mod against stub game and
  BaseLib assemblies, decompile it for real, and recognize it

Checked against stub assemblies, not the real game or real mods.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="sts2ct_"))
os.environ["STS2_DATA_DIR"] = str(TMP / "data")
os.environ["STS2_AI_BASE_URL"] = "mock"
os.environ["STS2_GAME_DIR"] = str(TMP / "nogame")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.config import settings  # noqa: E402
from app.importers import pck as P  # noqa: E402
from app.main import app  # noqa: E402
from app.repair import art, contents, workspace  # noqa: E402

c = TestClient(app, base_url="http://127.0.0.1:8765")

IRON_HEART = """using System.Collections.Generic;
using BaseLib.Abstracts;
using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Localization.DynamicVars;
using MegaCrit.Sts2.Core.ValueProps;

namespace CoolMod.Cards;

public sealed class IronHeart : CustomCardModel
{
\tprotected override IEnumerable<DynamicVar> CanonicalVars => new _003C_003Ez__ReadOnlyArray<DynamicVar>(new DynamicVar[3]
\t{
\t\tnew DamageVar(12m, ValueProp.Move),
\t\tnew PowerVar<StrengthPower>(2m),
\t\tnew CardsVar(1)
\t});

\tpublic IronHeart()
\t\t: base(2, CardType.Attack, CardRarity.Uncommon, TargetType.AnyEnemy)
\t{
\t}

\tprotected override void OnUpgrade()
\t{
\t\tbase.DynamicVars.Damage.UpgradeValueBy(4m);
\t\tbase.DynamicVars["StrengthPower"].UpgradeValueBy(1m);
\t\tbase.EnergyCost.UpgradeBy(-1);
\t\tstring s = "{ not a brace }";
\t}
}
"""
WARD = """namespace CoolMod.Cards;

public abstract class CoolCard : CustomCardModel
{
\tprotected CoolCard(int c, CardType t, CardRarity r, TargetType tt)
\t\t: base(c, t, r, tt)
\t{
\t}
}

public sealed class Ward : CoolCard
{
\tprotected override IEnumerable<DynamicVar> CanonicalVars => new DynamicVar[1]
\t{
\t\tnew BlockVar(7.5m, ValueProp.Move)
\t};

\tpublic Ward()
\t\t: base(1, CardType.Skill, CardRarity.Common, TargetType.Self)
\t{
\t}
}
"""
OTHERS = """namespace CoolMod;

public sealed class LuckyCoin : CustomRelicModel
{
\tpublic override RelicRarity Rarity => RelicRarity.Rare;

\tprotected override IEnumerable<DynamicVar> CanonicalVars => new DynamicVar[1]
\t{
\t\tnew DynamicVar("Gold", 15m)
\t};
}

public sealed class StrengthPower : PowerModel
{
}

public sealed class OddShrine : CustomEventModel
{
}

public sealed class NewMapLayout : AbstractModel
{
}

internal static class Patches
{
}
"""


def loc_files():
    return {
        "res://CoolMod/localization/zht/cards.json": {
            "COOLMOD-IRON_HEART.title": "鋼鐵之心", "COOLMOD-IRON_HEART.description": "造成 {Damage:diff()} 點傷害。",
            "COOLMOD-WARD.title": "守護", "COOLMOD-WARD.description": "獲得 {Block} 點格擋。"},
        "res://CoolMod/localization/eng/cards.json": {
            "COOLMOD-IRON_HEART.title": "Iron Heart", "COOLMOD-IRON_HEART.description": "Deal {Damage:diff()} damage."},
        "res://CoolMod/localization/zht/relics.json": {
            "COOLMOD-LUCKY_COIN.title": "幸運硬幣", "COOLMOD-LUCKY_COIN.description": "獲得 {Gold} 金幣。",
            "COOLMOD-LUCKY_COIN.flavor": "閃閃發亮。"},
        "res://CoolMod/localization/zht/events.json": {
            "COOLMOD-ODD_SHRINE.title": "奇怪的神龕", "COOLMOD-ODD_SHRINE.pages.INITIAL.description": "一座神龕。",
            "COOLMOD-ODD_SHRINE.pages.INITIAL.options.PRAY.title": "祈禱"},
        "res://CoolMod/localization/zht/potions.json": {
            "COOLMOD-FIRE_FLASK.title": "火焰瓶", "COOLMOD-FIRE_FLASK.description": "造成 10 點傷害。"},
        "res://CoolMod/localization/zht/ui.json": {"COOLMOD-SETTINGS.title": "設定"},
    }


def make_ws(wid="CoolMod", with_code=True):
    d = workspace.ws_dir(settings.data_dir, wid)
    (d / "original").mkdir(parents=True)
    files = {k: json.dumps(v, ensure_ascii=False).encode() for k, v in loc_files().items()}
    im = Image.new("RGBA", (64, 64), (0, 0, 255, 255))
    files["res://CoolMod/images/relics/lucky_coin.png"] = _png(im)
    files["res://CoolMod/images/cards/iron_heart.png"] = _png(im)
    files["res://CoolMod/images/other.png"] = _png(im)
    P.make_pack(d / "original" / "CoolMod.pck", files)
    src = d / "src"
    if with_code:
        (src / "CoolMod.Cards").mkdir(parents=True)
        (src / "CoolMod.Cards" / "IronHeart.cs").write_text(IRON_HEART, encoding="utf-8")
        (src / "CoolMod.Cards" / "Ward.cs").write_text(WARD, encoding="utf-8")
        (src / "CoolMod" / "Others.cs").parent.mkdir(parents=True)
        (src / "CoolMod" / "Others.cs").write_text(OTHERS, encoding="utf-8")
        shutil.copytree(src, d / "pristine")
    st = {"id": wid, "mod": {"id": wid, "name": "Cool Mod", "source": "workshop", "path": str(TMP / "ws"),
                             "pck": "CoolMod.pck", "dll": "x.dll" if with_code else ""},
          "code": with_code, "dll_name": "CoolMod.dll" if with_code else "", "history": [], "status": "imported"}
    workspace.save_state(d, st)
    return d


def _png(im):
    import io
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def ok(r):
    assert r.status_code == 200, (r.status_code, r.text)
    return r.json()


def test_scan_and_edit():
    d = make_ws()
    C = contents.scan(d, workspace.load_state(d))
    items = {x["id"]: x for x in C["items"]}
    assert C["counts"] == {"card": 2, "relic": 1, "event": 1, "power": 1, "potion": 1, "other": 1}, C["counts"]
    ih = items["card:IronHeart"]
    nums = {n["key"]: (n["label"], n["value"], n["int"]) for n in ih["numbers"]}
    assert nums["cost"] == ("費用", "2", True) and nums["var0"] == ("傷害", "12", False)
    assert nums["var1"][:2] == ("StrengthPower", "2") and nums["var2"] == ("張數", "1", True)
    assert nums["upg0"][1] == "4" and nums["costupg0"] == ("升級後費用增減", "-1", True)
    assert ih["info"] == {"type": "Attack", "rarity": "Uncommon", "target": "AnyEnemy"}
    assert ih["loc_id"] == "COOLMOD-IRON_HEART" and {r["field"] for r in ih["text"]["zht"]} == {"title", "description"}
    assert "eng" in ih["text"] and ih["images"] == ["res://CoolMod/images/cards/iron_heart.png"]
    ward = items["card:Ward"]   # through the mod's own abstract CoolCard
    assert {n["key"]: n["value"] for n in ward["numbers"]} == {"cost": "1", "var0": "7.5"} and ward["base"] == "CustomCardModel"
    assert "card:CoolCard" not in items
    coin = items["relic:LuckyCoin"]
    assert coin["info"]["rarity"] == "Rare" and coin["numbers"][0]["label"] == "金幣" and coin["images"]
    assert {r["field"] for r in coin["text"]["zht"]} == {"title", "description", "flavor"}
    shrine = items["event:OddShrine"]
    assert {r["field"] for r in shrine["text"]["zht"]} == {"title", "pages.INITIAL.description", "pages.INITIAL.options.PRAY.title"}
    assert items["power:StrengthPower"]["text"] == {}
    assert items["text:COOLMOD-FIRE_FLASK"]["kind"] == "potion" and not items["text:COOLMOD-FIRE_FLASK"]["file"]
    assert items["other:NewMapLayout"]["base"] == "AbstractModel"
    assert not any("SETTINGS" in x["id"] or "Patches" in x["id"] for x in C["items"])

    # numbers: edit the literals in place, with undo history
    res = contents.save(d, "card:IronHeart", {"var0": "8", "upg0": "2", "cost": "1"}, {})
    assert sorted(res["changed"]) == sorted(["傷害 12→8", "升級後 傷害 增加 4→2", "費用 2→1"]), res["changed"]
    text = (d / "src" / "CoolMod.Cards" / "IronHeart.cs").read_text(encoding="utf-8")
    assert "new DamageVar(8m, ValueProp.Move)" in text and "UpgradeValueBy(2m)" in text and ": base(1, CardType.Attack" in text
    assert text.count("\n") == IRON_HEART.count("\n") and "new CardsVar(1)" in text
    st = workspace.load_state(d)
    assert st["history"][-1]["source"] == "contents" and "鋼鐵之心" in st["history"][-1]["summary"]
    assert workspace.code_changed(d)
    for bad, why in (({"cost": "1.5"}, "整數"), ({"var0": "abc"}, "數字"), ({"var2": "2.5"}, "整數")):
        try:
            contents.save(d, "card:IronHeart", bad, {})
            raise AssertionError(f"accepted {bad}")
        except contents.ContentError as e:
            assert why in str(e), e
    workspace.undo(d)
    assert "new DamageVar(12m" in (d / "src" / "CoolMod.Cards" / "IronHeart.cs").read_text(encoding="utf-8")

    # text: kept in the workspace, written into the rebuilt pck
    res = contents.save(d, "card:IronHeart", {}, {"zht": {"title": "鐵心", "description": "造成 {Damage:diff()} 點傷害，抽 1 張牌。"}})
    assert len(res["changed"]) == 2 and any(r["edited"] for r in res["item"]["text"]["zht"])
    contents.save(d, "relic:LuckyCoin", {}, {"zht": {"flavor": "舊舊的。"}})
    contents.save(d, "text:COOLMOD-FIRE_FLASK", {}, {"zht": {"description": "造成 5 點傷害。"}})
    st = workspace.load_state(d)
    assert st["text"]["res://CoolMod/localization/zht/cards.json"]["COOLMOD-IRON_HEART.title"] == "鐵心"
    assert art.summary(st) == "改了 4 段文字"
    out = art.build_pck(d, st)
    by = P.read_pack(out).by_name()
    cards = json.loads(P.read_file(out, by["res://CoolMod/localization/zht/cards.json"]))
    assert cards["COOLMOD-IRON_HEART.title"] == "鐵心" and cards["COOLMOD-WARD.title"] == "守護"
    relics = json.loads(P.read_file(out, by["res://CoolMod/localization/zht/relics.json"]))
    assert relics["COOLMOD-LUCKY_COIN.flavor"] == "舊舊的。" and relics["COOLMOD-LUCKY_COIN.title"] == "幸運硬幣"
    eng = P.read_file(out, by["res://CoolMod/localization/eng/cards.json"])
    assert eng == P.read_file(d / "original" / "CoolMod.pck", P.read_pack(d / "original" / "CoolMod.pck").by_name()["res://CoolMod/localization/eng/cards.json"])
    # typing the original text back removes the edit; reset clears the rest
    contents.save(d, "card:IronHeart", {}, {"zht": {"title": "鋼鐵之心"}})
    st = workspace.load_state(d)
    assert "COOLMOD-IRON_HEART.title" not in st["text"]["res://CoolMod/localization/zht/cards.json"]
    r = contents.reset_text(d, "card:IronHeart")
    assert r["reset"] == 1 and "res://CoolMod/localization/zht/cards.json" not in workspace.load_state(d)["text"]
    try:
        contents.save(d, "text:COOLMOD-FIRE_FLASK", {"x": "1"}, {})
        raise AssertionError("numbers on a text-only item")
    except contents.ContentError:
        pass
    print("ok test_scan_and_edit")


def test_rest():
    make_ws("RestMod")
    C = ok(c.get("/api/repair/workspaces/RestMod/contents"))
    assert C["counts"]["card"] == 2 and C["languages"] == ["eng", "zht"]
    r = ok(c.post("/api/repair/workspaces/RestMod/contents/save", json={"item": "card:Ward", "numbers": {"var0": "9.5"},
                                                                        "text": {"zht": {"title": "大守護"}}}))
    assert "格擋 7.5→9.5" in r["changed"] and r["item"]["numbers"][1]["value"] == "9.5"
    assert [x for x in r["item"]["text"]["zht"] if x["field"] == "title"][0]["text"] == "大守護"
    bad = c.post("/api/repair/workspaces/RestMod/contents/save", json={"item": "card:Ward", "numbers": {"cost": "x"}})
    assert bad.status_code == 400 and "整數" in bad.json()["detail"]
    assert c.post("/api/repair/workspaces/RestMod/contents/save", json={"item": "card:Nope"}).status_code == 400
    r = ok(c.post("/api/repair/workspaces/RestMod/contents/reset-text", json={"item": "card:Ward"}))
    assert r["reset"] == 1
    print("ok test_rest")


def test_pck_only():
    d = make_ws("ArtOnly", with_code=False)
    C = contents.scan(d, workspace.load_state(d))
    kinds = sorted(x["kind"] for x in C["items"])
    assert kinds == ["card", "card", "event", "potion", "relic"], kinds
    assert all(not x["numbers"] and x["id"].startswith("text:") for x in C["items"])
    print("ok test_pck_only")


DOTNET = shutil.which("dotnet")
ILSPY = os.environ.get("STS2_ILSPYCMD") or shutil.which("ilspycmd") or (
    "/tmp/ilspy/ilspycmd" if Path("/tmp/ilspy/ilspycmd").exists() else "")

GAME_STUB = """
namespace MegaCrit.Sts2.Core.Models {
  public abstract class AbstractModel { }
  public abstract class CardModel : AbstractModel { protected virtual void OnUpgrade(){} public DynamicVarSet DynamicVars => new DynamicVarSet(); public EnergyCostX EnergyCost => new EnergyCostX(); protected virtual System.Collections.Generic.IEnumerable<MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar> CanonicalVars => new MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar[0]; }
  public abstract class RelicModel : AbstractModel { public virtual RelicRarity Rarity => RelicRarity.Common; protected virtual System.Collections.Generic.IEnumerable<MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar> CanonicalVars => new MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar[0]; }
  public abstract class PowerModel : AbstractModel { }
  public class EnergyCostX { public void UpgradeBy(int n){} }
  public class DynamicVarSet { public MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar Damage => null; public MegaCrit.Sts2.Core.Localization.DynamicVars.DynamicVar this[string k] => null; }
  public enum RelicRarity { Common, Uncommon, Rare }
}
namespace MegaCrit.Sts2.Core.Entities.Cards { public enum CardType { Attack, Skill, Power } public enum CardRarity { Basic, Common, Uncommon, Rare } public enum TargetType { None, Self, AnyEnemy } }
namespace MegaCrit.Sts2.Core.ValueProps { public enum ValueProp { None = 0, Move = 8 } }
namespace MegaCrit.Sts2.Core.Localization.DynamicVars {
  public class DynamicVar { public DynamicVar(string name, decimal v){} public void UpgradeValueBy(decimal d){} }
  public class DamageVar : DynamicVar { public DamageVar(decimal v, MegaCrit.Sts2.Core.ValueProps.ValueProp p) : base("Damage", v){} }
  public class CardsVar : DynamicVar { public CardsVar(int v) : base("Cards", v){} }
  public class PowerVar<T> : DynamicVar { public PowerVar(decimal v) : base(typeof(T).Name, v){} }
}
"""
BASELIB_STUB = """
using MegaCrit.Sts2.Core.Models; using MegaCrit.Sts2.Core.Entities.Cards;
namespace BaseLib.Abstracts {
  public abstract class CustomCardModel : CardModel { protected CustomCardModel(int cost, CardType t, CardRarity r, TargetType tt){} }
  public abstract class CustomRelicModel : RelicModel { }
}
"""
MOD_SRC = """
using System.Collections.Generic;
using BaseLib.Abstracts; using MegaCrit.Sts2.Core.Models; using MegaCrit.Sts2.Core.Entities.Cards;
using MegaCrit.Sts2.Core.Localization.DynamicVars; using MegaCrit.Sts2.Core.ValueProps;
namespace RealMod {
  public sealed class IronHeart() : CustomCardModel(2, CardType.Attack, CardRarity.Uncommon, TargetType.AnyEnemy) {
    protected override IEnumerable<DynamicVar> CanonicalVars => [new DamageVar(12m, ValueProp.Move), new PowerVar<Rage>(2m), new CardsVar(1)];
    protected override void OnUpgrade() { DynamicVars.Damage.UpgradeValueBy(4m); EnergyCost.UpgradeBy(-1); }
  }
  public sealed class LuckyCoin : CustomRelicModel { public override RelicRarity Rarity => RelicRarity.Rare;
    protected override IEnumerable<DynamicVar> CanonicalVars => [new DynamicVar("Gold", 15m)]; }
  public sealed class Rage : PowerModel { }
}
"""


def _proj(dirp: Path, name: str, src: str, refs: list[Path]):
    dirp.mkdir(parents=True)
    (dirp / f"{name}.cs").write_text(src, encoding="utf-8")
    items = "".join(f'<Reference Include="{r.stem}"><HintPath>{r}</HintPath></Reference>' for r in refs)
    (dirp / f"{name}.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework><LangVersion>preview</LangVersion>'
        f'<Nullable>disable</Nullable><AssemblyName>{name}</AssemblyName></PropertyGroup><ItemGroup>{items}</ItemGroup></Project>')
    r = subprocess.run([DOTNET, "build", "-nologo", "-o", str(dirp / "bin")], cwd=dirp, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:]
    return dirp / "bin" / f"{name}.dll"


XUELI = """namespace Xueli.Scripts.Cards;

public abstract class XueliCard : CustomCardModel
{
\tprotected XueliCard(int c, CardType t, CardRarity r, TargetType tt)
\t\t: base(c, t, r, tt)
\t{
\t}

\tpublic override string CustomPortraitPath => $"res://Xueli/images/portraits/{GetType().Name}.png";
}

public sealed class SwordOfHumanityCard : XueliCard
{
\tpublic SwordOfHumanityCard()
\t\t: base(3, CardType.Attack, CardRarity.Ancient, TargetType.AnyEnemy)
\t{
\t}
}

public sealed class IHaveStartedCard : CustomCardModel
{
\tpublic override string CustomPortraitPath => "res://Xueli/art/fate/start_art.png";

\tpublic IHaveStartedCard()
\t\t: base(1, CardType.Skill, CardRarity.Rare, TargetType.Self)
\t{
\t}
}

public sealed class AmberSundaePotion : CustomPotionModel
{
\tpublic override PotionRarity Rarity => PotionRarity.Uncommon;
}

public sealed class MysteryCard : CustomCardModel
{
\tpublic MysteryCard()
\t\t: base(0, CardType.Skill, CardRarity.Common, TargetType.Self)
\t{
\t}
}
"""


def test_image_matching():
    """Pictures found by name in any spelling, by paths written in the code (also
    built in the mod's own base class), picked by hand, and why when none matched."""
    d = workspace.ws_dir(settings.data_dir, "Xueli")
    (d / "original").mkdir(parents=True)
    im = _png(Image.new("RGBA", (32, 32), (255, 0, 0, 255)))
    files = {"res://Xueli/localization/zhs/cards.json": json.dumps({
        "XUELI-SWORD_OF_HUMANITY_CARD.title": "人理之剑", "XUELI-I_HAVE_STARTED_CARD.title": "我已启动",
        "XUELI-MYSTERY_CARD.title": "谜"}, ensure_ascii=False).encode(),
        "res://Xueli/localization/zhs/potions.json": json.dumps({"XUELI-AMBER_SUNDAE_POTION.title": "琥珀圣代"}, ensure_ascii=False).encode()}
    for name in ("images/portraits/SwordOfHumanityCard.png", "images/portraits/Other.png", "art/fate/start_art.png",
                 "images/potions/AmberSundae_big.png", "images/misc/mistery.png", "images/ui/frame.png", "images/cards/我已启动_.png"):
        files["res://Xueli/" + name] = im
    P.make_pack(d / "original" / "Xueli.pck", files)
    (d / "src" / "Xueli.Scripts.Cards").mkdir(parents=True)
    (d / "src" / "Xueli.Scripts.Cards" / "Cards.cs").write_text(XUELI, encoding="utf-8")
    workspace.save_state(d, {"id": "Xueli", "mod": {"id": "Xueli", "name": "xueli", "source": "local", "path": str(TMP / "x"),
                                                     "pck": "Xueli.pck", "dll": "x.dll"},
                             "code": True, "dll_name": "Xueli.dll", "history": [], "status": "imported"})
    C = contents.scan(d, workspace.load_state(d))
    items = {x["id"]: x for x in C["items"]}
    sw = items["card:SwordOfHumanityCard"]
    assert sw["images"] == ["res://Xueli/images/portraits/SwordOfHumanityCard.png"] and sw["image_src"] == "code", sw
    st_ = items["card:IHaveStartedCard"]   # the path in its code wins over its Chinese title
    assert st_["images"] == ["res://Xueli/art/fate/start_art.png"] and st_["image_src"] == "code", st_
    am = items["potion:AmberSundaePotion"]
    assert am["images"] == ["res://Xueli/images/potions/AmberSundae_big.png"] and am["image_src"] == "name", am
    my = items["card:MysteryCard"]
    assert my["images"] == [] and my["image_guess"][0] == "res://Xueli/images/misc/mistery.png", my
    assert "MysteryCard" in my["image_note"] and "7 張圖" in my["image_note"], my["image_note"]
    assert C["image_stats"] == {"items": 4, "matched": 3, "pictures": 7, "code": 2, "name": 1, "manual": 0}, C["image_stats"]
    # a picture named by the item's title
    src = d / "src" / "Xueli.Scripts.Cards" / "Cards.cs"
    src.write_text(XUELI.replace('\tpublic override string CustomPortraitPath => "res://Xueli/art/fate/start_art.png";\n', ""), encoding="utf-8")
    it = contents.find(d, workspace.load_state(d), "card:IHaveStartedCard")
    assert it["images"] == ["res://Xueli/images/cards/我已启动_.png"] and it["image_src"] == "name", it
    src.write_text(XUELI, encoding="utf-8")
    # pick by hand, then back to automatic
    r = ok(c.post("/api/repair/workspaces/Xueli/contents/images", json={"item": "card:MysteryCard", "images": ["res://Xueli/images/misc/mistery.png"]}))
    assert r["item"]["images"] == ["res://Xueli/images/misc/mistery.png"] and r["item"]["image_src"] == "manual" and not r["item"]["image_note"]
    assert workspace.load_state(d)["image_links"] == {"card:MysteryCard": ["res://Xueli/images/misc/mistery.png"]}
    r = c.post("/api/repair/workspaces/Xueli/contents/images", json={"item": "card:MysteryCard", "images": ["res://nope.png"]})
    assert r.status_code == 400 and "沒有這張圖" in r.json()["detail"]
    r = ok(c.post("/api/repair/workspaces/Xueli/contents/images", json={"item": "card:MysteryCard", "images": None}))
    assert r["item"]["image_src"] == "" and "image_links" not in workspace.load_state(d)
    # a picked picture that left the pck is dropped, not shown broken
    contents.link_images(d, "card:SwordOfHumanityCard", ["res://Xueli/images/ui/frame.png"])
    st = workspace.load_state(d)
    st["image_links"]["card:SwordOfHumanityCard"].append("res://Xueli/gone.png")
    workspace.save_state(d, st)
    assert contents.find(d, workspace.load_state(d), "card:SwordOfHumanityCard")["images"] == ["res://Xueli/images/ui/frame.png"]
    print("ok test_image_matching")


def test_real_decompile():
    if not (DOTNET and ILSPY):
        print("SKIP test_real_decompile (needs dotnet and ilspycmd)")
        return
    base = TMP / "real"
    game = _proj(base / "game", "sts2", GAME_STUB, [])
    lib = _proj(base / "lib", "BaseLib", BASELIB_STUB, [game])
    mod = _proj(base / "mod", "RealMod", MOD_SRC, [game, lib])
    out = base / "dec"
    r = subprocess.run([ILSPY, "-p", "-o", str(out), "-r", str(game.parent), "-r", str(lib.parent), "--disable-updatecheck", str(mod)], cwd=base,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    workspace.clean_decompiled(out)
    cls = contents.scan_classes(out)
    by = {x["name"]: x for x in cls}
    found = {}
    for x in cls:
        kind, _ = contents._kind_of(x, by)
        if kind:
            text = (out / x["file"]).read_text(encoding="utf-8-sig")
            found[x["name"]] = (kind, {n["key"]: n["value"] for n in contents._numbers(text, x)[0]})
    assert found["IronHeart"] == ("card", {"cost": "2", "var0": "12", "var1": "2", "var2": "1", "upg0": "4", "costupg0": "-1"}), found
    assert found["LuckyCoin"] == ("relic", {"var0": "15"}) and found["Rage"][0] == "power", found
    print("ok test_real_decompile")


if __name__ == "__main__":
    test_scan_and_edit()
    test_rest()
    test_pck_only()
    test_image_matching()
    test_real_decompile()
    print("ALL OK")
