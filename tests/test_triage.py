"""Which mod to fix first: stack-frame parsing, Harmony patch targets read from
a real compiled dll (needs dotnet; skipped without it), severity, symptom
ranking on a log shaped like a real one, offline AI ranking, and turning a
mod off / on again."""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["STS2_DATA_DIR"] = tempfile.mkdtemp(prefix="sts2tri_")
os.environ["STS2_AI_BASE_URL"] = "mock"

from app.repair import analyze, disable, fix, logs, metadata, triage  # noqa: E402

PATCH_SRC = r'''
using System; using System.Reflection;
namespace HarmonyLib {
 public enum MethodType { Normal, Getter, Setter, Constructor }
 [AttributeUsage(AttributeTargets.All, AllowMultiple=true)]
 public class HarmonyPatch : Attribute {
  public HarmonyPatch(Type t){} public HarmonyPatch(Type t, string m){} public HarmonyPatch(string m){}
  public HarmonyPatch(Type t, string m, Type[] a){} public HarmonyPatch(Type t, string m, MethodType mt){} }
 public class HarmonyPrefix : Attribute {}
 public class Harmony { public Harmony(string id){} public void Patch(MethodBase m, object prefix=null){} }
 public static class AccessTools { public static MethodInfo Method(Type t, string n) => null; }
}
namespace MegaCrit.Sts2.Core.Nodes { public class NRun { public void ShowGameOverScreen(){} public class Inner { public void Go(){} } } }
namespace MegaCrit.Sts2.Core.GameActions { public class PlayCardAction { public void Execute(int x){} public int Hp {get;set;} } }
namespace SilentSkin {
 using HarmonyLib; using MegaCrit.Sts2.Core.Nodes; using MegaCrit.Sts2.Core.GameActions;
 [HarmonyPatch(typeof(PlayCardAction), "Execute")] public static class P1 { [HarmonyPrefix] public static void Prefix(){} }
 [HarmonyPatch(typeof(NRun))] public static class P2 { [HarmonyPatch("ShowGameOverScreen")] [HarmonyPrefix] public static void Prefix(){} }
 [HarmonyPatch(typeof(PlayCardAction), nameof(PlayCardAction.Execute), new Type[]{typeof(int)})] public static class P3 { public static void Prefix(){} }
 [HarmonyPatch(typeof(PlayCardAction), "Hp", MethodType.Getter)] public static class P4 { public static void Postfix(){} }
 [HarmonyPatch(typeof(NRun.Inner), "Go")] public static class P5 { public static void Postfix(){} }
}
'''

LOG = """\
[INFO] Loading mods
ERROR: GameAction PlayCardAction card: CARD.STRIKE_IRONCLAD (23095551) index: 3 targetid: 1 at the front of player action queue 1 is in invalid state Finished!
   at: MegaCrit.Sts2.Core.GameActions.ActionQueue.Update() (res://src/Core/GameActions/ActionQueue.cs:120)
   at DMD<MegaCrit.Sts2.Core.GameActions.PlayCardAction::Execute>(PlayCardAction this, Int32 x)
   at MegaCrit.Sts2.Core.Combat.CombatManager.Tick()
HarmonyLib.HarmonyException: Patching exception in method virtual System.Void MegaCrit.Sts2.Core.Nodes.Screens.CharacterSelect.NCharacterSelectScreen::SelectCharacter(NCharacterSelectButton charSelectButton) ---> System.Exception: Parameter "button" not found
   at HarmonyLib.PatchClassProcessor.Patch()
   at DanmakuSpire.Entry.Init()
[WARN] [VoiceModFramework] ERROR: failed to patch NRun.ShowGameOverScreen: System.Exception: Parameter "serializableRun" not found in method System.Void MegaCrit.Sts2.Core.Nodes.NRun::ShowGameOverScreen(PostRunProgressUpdateResult result)
System.AggregateException: One or more errors occurred. (Method not found: 'Int32 MegaCrit.Sts2.Core.Commands.MelodyCmd.MelodiesThisTurn(MegaCrit.Sts2.Core.Entities.Players.Player)'.)
   at FoolSyllable.Patches.SyllablePatch.Postfix()
"""

MODS = [
    {"id": "SilentSkinMod", "name": "SilentSkinMod", "namespaces": ["SilentSkin"], "assembly": "SilentSkinMod", "source": "workshop", "active": True},
    {"id": "DanmakuSpire", "name": "弹幕尖塔 DanmakuSpire", "namespaces": ["DanmakuSpire"], "assembly": "DanmakuSpire", "source": "workshop", "active": True},
    {"id": "voicemod", "name": "VoiceMod", "namespaces": ["VoiceModFramework"], "assembly": "VoiceMod", "source": "workshop", "active": True},
    {"id": "fool_syllable_replace", "name": "愚者音效和卡牌替换", "namespaces": ["FoolSyllable"], "assembly": "FoolSyllable", "source": "workshop", "active": True},
]


# shaped like a real log (2026-12-13): the Strike action crashed inside another
# mod's code; the queue then reports "invalid state Finished" for the same action
# with only game frames, one of them a method SilentSkin patches.
KNOCK_ON = """\
[WARN] [ModCompatLayer] fool_syllable_replace: cannot repair missing method Int32 MelodyCmd.MelodiesThisTurn(Player)
[ERROR] GameAction PlayCardAction card: CARD.STRIKE_IRONCLAD (45479863) index: 5 targetid: 1 completed with exception: System.AggregateException: One or more errors occurred. (Method not found: 'Int32 MegaCrit.Sts2.Core.Commands.MelodyCmd.MelodiesThisTurn(MegaCrit.Sts2.Core.Entities.Players.Player)'.)
 ---> System.MissingMethodException: Method not found: 'Int32 MegaCrit.Sts2.Core.Commands.MelodyCmd.MelodiesThisTurn(MegaCrit.Sts2.Core.Entities.Players.Player)'.
   at MonoMod.Core.Interop.CoreCLR.V60.InvokeCompileMethod(IntPtr functionPtr)
   at FoolSyllableReplace.Watchers.MelodyTrioWatcher.OnCardPlayFinished(PlayCardAction action)
   at FoolSyllableReplace.Patches.CardActionPatch.OnFinishedCheckTrio(GameAction action)
   at MegaCrit.Sts2.Core.GameActions.GameAction.Execute()
   --- End of inner exception stack trace ---
   at MegaCrit.Sts2.Core.GameActions.ActionExecutor.ExecuteActions()

[ERROR] System.InvalidOperationException: GameAction PlayCardAction card: CARD.STRIKE_IRONCLAD (45479863) index: 5 targetid: 1 at the front of player action queue 1 is in invalid state Finished!
   at MegaCrit.Sts2.Core.GameActions.Multiplayer.ActionQueueSet.GetReadyAction()
   at MegaCrit.Sts2.Core.GameActions.ActionExecutor.ExecuteActions()

[ERROR] System.InvalidOperationException: GameAction PlayCardAction card: CARD.STRIKE_IRONCLAD (45479863) index: 5 targetid: 1 at the front of player action queue 1 is in invalid state Finished!
   at MegaCrit.Sts2.Core.GameActions.Multiplayer.ActionQueueSet.GetReadyAction()
   at DMD<MegaCrit.Sts2.Core.GameActions.PlayCardAction::Execute>(PlayCardAction this, Int32 x)
   at MegaCrit.Sts2.Core.Models.CardModel.EnqueueManualPlay(Creature target)
[INFO] Loading assembly DLL D:\\mods\\xueli\\xueli.dll
[WARN] [Xueli] Hypnosis could not bind Hook.ModifyHpLost for overkill suppression.
[ERROR] Exception thrown when calling mod initializer of type Xueli.Scripts.Entry: System.Reflection.TargetInvocationException: Exception has been thrown by the target of an invocation.
 ---> HarmonyLib.HarmonyException: Patching exception in method static System.Reflection.MethodBase Xueli.Scripts.Patches.HypnosisOverkillDamagePatch::TargetMethod()
 ---> System.Exception: Method static System.Reflection.MethodBase Xueli.Scripts.Patches.HypnosisOverkillDamagePatch::TargetMethod() returned an unexpected result: null
   at HarmonyLib.PatchClassProcessor.Patch()
   at HarmonyLib.Harmony.PatchAll()
   at Xueli.Scripts.Entry.Init()
[WARN] [com.ritsukage.sts2-RitsuLib] [Localization][DebugCompat] Missing localization key 'IRONCLAD.title'
"""

KNOCK_MODS = MODS + [{"id": "xueli", "name": "xuelili mod", "namespaces": ["Xueli"], "assembly": "xueli", "source": "local", "active": True}]


def test_knock_on(dll=None):
    mods = [dict(m) for m in KNOCK_MODS]
    mods[3]["namespaces"] = ["FoolSyllableReplace"]
    if dll:
        mods[0]["dll"] = str(dll)
    blocks = logs.parse(KNOCK_ON)
    assert not any("localization" in b["text"] for b in blocks), "noise warnings must be skipped"
    triage.attribute_all(blocks, mods)
    root = next(b for b in blocks if "completed with exception" in b["text"])
    knock = [b for b in blocks if b.get("consequence")]
    assert len(knock) == 2 and root["mods"] == ["fool_syllable_replace"] and sorted(root["root_of"]) == sorted(b["line"] for b in knock)
    for b in knock:
        assert b["mods"] == ["fool_syllable_replace"] and b["consequence_of"] == root["line"] and not b.get("via_patch"), b
        assert b["patched_by"] == []     # not blamed on SilentSkin's patch of PlayCardAction.Execute
    warn = next(b for b in blocks if "could not bind" in b["text"])
    assert warn["kind"] == "warning" and warn["mods"] == ["xueli"]
    assert {"type": "Hook", "member": "ModifyHpLost"}.items() <= warn["missing"][0].items(), warn["missing"]
    fool_warn = next(b for b in blocks if "cannot repair" in b["text"])
    assert fool_warn["missing"][0]["member"] == "MelodiesThisTurn"
    ranked = triage.rank(blocks, logs.summarize(blocks, mods), mods, "打擊打不出去")
    top = ranked[0]
    assert top["id"] == "fool_syllable_replace" and top["root_cause"] and top["consequences"] == 2 and top["level"] == 3, \
        [(r["id"], r["score"]) for r in ranked]
    assert top["matches"][0]["root"] and "STRIKE_IRONCLAD" in top["matches"][0]["message"], top["matches"]
    assert "invalid state" in top["reason"]
    xl = next(r for r in ranked if r["id"] == "xueli")
    assert xl["level"] == 2 and "PatchAll" in xl["reason"], xl
    assert not any(r["id"] == "SilentSkinMod" for r in ranked if r["errors"])
    prompt = triage.ai_prompt("打擊打不出去", ranked, blocks)
    assert "ROOT CAUSE of 2" in prompt and "knock-on" in prompt
    print("ok test_knock_on")


def test_log_files_for_ai():
    src = Path(tempfile.mkdtemp(prefix="sts2src_"))
    (src / "Xueli" / "Scripts" / "Patches").mkdir(parents=True)
    (src / "Xueli" / "Scripts" / "Entry.cs").write_text(
        "namespace Xueli.Scripts;\npublic static class Entry\n{\n\tpublic static void Init()\n\t{\n\t\tnew Harmony(\"x\").PatchAll();\n\t}\n}\n")
    (src / "Xueli" / "Scripts" / "Patches" / "HypnosisOverkillDamagePatch.cs").write_text(
        "namespace Xueli.Scripts.Patches;\n[HarmonyPatch]\npublic static class HypnosisOverkillDamagePatch\n{\n"
        "\tprivate static MethodBase TargetMethod()\n\t{\n\t\treturn AccessTools.Method(typeof(Hook), \"ModifyHpLost\");\n\t}\n}\n")
    (src / "Xueli" / "Scripts" / "Hypnosis.cs").write_text(
        "namespace Xueli.Scripts;\npublic static class Hypnosis\n{\n\tpublic static void Bind()\n\t{\n"
        "\t\tLog.Warn(\"[Xueli] Hypnosis could not bind \" + name + \" for overkill suppression.\");\n\t}\n}\n")
    idx = analyze.SourceIndex(src)
    blocks = logs.parse(KNOCK_ON)
    h = next(b for b in blocks if "Patching exception" in b["text"])
    locs = fix.log_locations(idx, h)
    assert [l["file"] for l in locs] == ["Xueli/Scripts/Patches/HypnosisOverkillDamagePatch.cs", "Xueli/Scripts/Entry.cs"], locs
    assert locs[0]["line"] == 5, locs[0]
    w = next(b for b in blocks if "could not bind" in b["text"])
    assert [l["file"] for l in fix.log_locations(idx, w)] == ["Xueli/Scripts/Hypnosis.cs"]
    print("ok test_log_files_for_ai")


def test_patch_params():
    sp = analyze.split_params
    assert sp("Player issuingPlayer, string[] args") == ["Player issuingPlayer", "string[] args"]
    assert sp("Dictionary<MapCoord, NMapPoint> ___points, ref int __result") == ["Dictionary<MapCoord, NMapPoint> ___points", "ref int __result"]
    assert sp('[HarmonyArgument("on")] bool visible, int x = 3') == ['[HarmonyArgument("on")] bool visible', "int x = 3"]
    m = analyze.METHOD_DECL_RE.search('[HarmonyPrefix] public static void Prefix([HarmonyArgument("on")] bool visible, string[] args) {}')
    assert m and m["name"] == "Prefix" and "string[] args" in m["params"], m and m["params"]
    print("ok test_patch_params")


def test_frames():
    f = triage.frame_method
    assert f("DMD<MegaCrit.Sts2.Core.GameActions.PlayCardAction::Execute>") == ("PlayCardAction", "Execute", True)
    assert f("MegaCrit.Sts2.Core.Nodes.NRun.ShowGameOverScreen_Patch1") == ("NRun", "ShowGameOverScreen", True)
    assert f("MegaCrit.Sts2.Core.Combat.CombatManager+<DoTurn>d__12.MoveNext") == ("CombatManager", "DoTurn", False)
    assert f("MegaCrit.Sts2.Core.GameActions.ActionQueue.Update") == ("ActionQueue", "Update", False)
    assert f("Foo") is None
    print("ok test_frames")


def build_patch_dll() -> Path | None:
    if not shutil.which("dotnet"):
        print("skip: no dotnet")
        return None
    d = Path(tempfile.mkdtemp(prefix="sts2hp_"))
    (d / "SilentSkinMod.csproj").write_text('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework>'
                                            '<AssemblyName>SilentSkinMod</AssemblyName></PropertyGroup></Project>')
    (d / "a.cs").write_text(PATCH_SRC)
    r = subprocess.run(["dotnet", "build", "-c", "Release", "-o", str(d / "out")], cwd=d, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout[-2000:]
    return d / "out" / "SilentSkinMod.dll"


def test_patches_and_rank():
    dll = build_patch_dll()
    mods = [dict(m) for m in MODS]
    if dll:
        a = metadata.Assembly(dll)
        got = {(p["simple"], p["method"]) for p in a.harmony_patches()}
        assert got == {("PlayCardAction", "Execute"), ("NRun", "ShowGameOverScreen"), ("PlayCardAction", "Hp"), ("Inner", "Go")}, got
        mods[0]["dll"] = str(dll)
    blocks = logs.parse(LOG)
    # the STRIKE error names no mod: only the Harmony patch on its stack ties it to SilentSkinMod
    logs.attribute(blocks, mods)
    strike = next(b for b in blocks if "STRIKE" in b["text"])
    assert strike["mods"] == [], strike["mods"]
    triage.trace(blocks, triage.patch_index(mods))
    if dll:
        assert strike["mods"] == ["SilentSkinMod"] and strike["via_patch"], strike
        assert strike["patched_by"][0]["patched_frame"] and strike["patched_by"][0]["target"] == "PlayCardAction.Execute"
    else:
        strike["mods"] = ["SilentSkinMod"]   # what tracing would give
    ranked = triage.rank(blocks, logs.summarize(blocks, mods), mods, "打擊打不出去")
    ids = [r["id"] for r in ranked]
    assert ids[0] == "SilentSkinMod", [(r["id"], r["score"], r["level"]) for r in ranked]
    top = ranked[0]
    assert top["level"] == 3 and "出牌" in top["reason"] and top["matches"] and "打擊（STRIKE）" in top["matches"][0]["labels"], top
    by = {r["id"]: r for r in ranked}
    assert by["voicemod"]["level"] == 1, by["voicemod"]       # patch not applied + voice
    assert by["DanmakuSpire"]["level"] <= 2
    assert set(ids) == {m["id"] for m in MODS}, ids
    # no symptom: still sorted by impact
    plain = triage.rank(blocks, logs.summarize(blocks, mods), mods, "")
    assert plain[0]["level"] == max(r["level"] for r in plain)
    ai = asyncio.run(triage.ai_rank("打擊打不出去", ranked, blocks))
    assert ai["ranking"][0]["id"] == "SilentSkinMod" and ai["advice"], ai
    prompt = triage.ai_prompt("打擊打不出去", ranked, blocks)
    assert "STRIKE_IRONCLAD" in prompt and "打擊打不出去" in prompt
    print("ok test_patches_and_rank")


def test_disable():
    data = Path(os.environ["STS2_DATA_DIR"])
    game = Path(tempfile.mkdtemp(prefix="sts2game_"))
    mods_dir = game / "mods"
    (mods_dir / "CoolMod").mkdir(parents=True)
    (mods_dir / "CoolMod" / "CoolMod.json").write_text('{"id": "CoolMod"}')
    env = {"mods_dir": str(mods_dir)}
    mod = {"id": "CoolMod", "name": "Cool", "source": "local", "path": str(mods_dir / "CoolMod")}
    r = disable.disable(mod, env, data)
    assert not (mods_dir / "CoolMod").exists() and (game / disable.PARKING / "CoolMod" / "CoolMod.json").exists(), r
    assert [x["id"] for x in disable.listing(data)] == ["CoolMod"]
    disable.enable("CoolMod", data)
    assert (mods_dir / "CoolMod" / "CoolMod.json").exists() and disable.listing(data) == []
    try:
        disable.disable({**mod, "source": "workshop"}, env, data)
        raise AssertionError("workshop mod moved")
    except disable.DisableError as e:
        assert "模組設定" in str(e)
    try:
        disable.disable({**mod, "path": str(game / "elsewhere")}, env, data)
        raise AssertionError("outside mods dir")
    except disable.DisableError:
        pass
    print("ok test_disable")


if __name__ == "__main__":
    test_frames()
    test_patch_params()
    test_log_files_for_ai()
    test_knock_on(build_patch_dll())
    test_patches_and_rank()
    test_disable()
    print("ALL OK")
