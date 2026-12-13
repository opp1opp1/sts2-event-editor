"""Mod repair, end to end, in a simulated world:

- a fake game whose sts2.dll changed between "v1" and "v2" (a method got a new
  required parameter, a patched method renamed its parameter, a private field
  was replaced),
- someone else's mod compiled against v1, subscribed through the Workshop
  (only json + dll + pck),
- a game log with the errors that mod would throw.

Then through the REST API: find the mod in the log, decompile it with the real
ilspycmd, compile against v2 with the real dotnet (errors expected), get
AI-style edits (the AI call is faked), apply them, compile and install as a
local copy, restore. Pure-Python parts run everywhere; the parts that need
dotnet + ilspycmd are skipped when those are missing.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="sts2repair_"))
os.environ["STS2_DATA_DIR"] = str(TMP / "data")
os.environ["STS2_AI_BASE_URL"] = "http://ai.invalid/v1"
os.environ["STS2_AI_MODEL"] = "fake-model"
os.environ["STS2_LOG_DIR"] = str(TMP / "logs")
for k in ("STS2_GODOT", "STS2_IMAGE_API"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.repair import fix, logs, metadata  # noqa: E402

c = TestClient(app)
DOTNET = shutil.which("dotnet")
ILSPY = os.environ.get("STS2_ILSPYCMD") or shutil.which("ilspycmd") or (
    "/tmp/ilspy/ilspycmd" if Path("/tmp/ilspy/ilspycmd").exists() else "")


def ok(r):
    assert r.status_code < 300, (r.status_code, r.text[:3000])
    return r.json()


# ------------------------------------------------------------- C# fixtures
HARMONY = """using System;
namespace HarmonyLib {
 [AttributeUsage(AttributeTargets.Class|AttributeTargets.Method, AllowMultiple=true)]
 public class HarmonyPatch : Attribute { public HarmonyPatch(Type t, string m){} public HarmonyPatch(Type t){} public HarmonyPatch(string m){} }
 public class HarmonyPrefix : Attribute {}
 public class Harmony { public Harmony(string id){} public void PatchAll(){} }
 public static class AccessTools {
   public static System.Reflection.FieldInfo Field(Type t, string n) => t.GetField(n);
   public static System.Reflection.MethodInfo Method(Type t, string n) => t.GetMethod(n); }
}"""
GAME_V1 = """
namespace MegaCrit.Sts2.Core.Commands { public static class CreatureCmd { public static int Damage(int amount, int times) => amount * times; } }
namespace MegaCrit.Sts2.Core.Entities { public class Player { private bool _triggeredThisTurn; public int Hp; public void Hit(int amount) { Hp -= amount; } } }
"""
GAME_V2 = """
namespace MegaCrit.Sts2.Core.Commands { public static class CreatureCmd { public static int Damage(int amount, int times, bool silent) => amount * times; } }
namespace MegaCrit.Sts2.Core.Entities { public class Player { private System.Collections.Generic.HashSet<int> _triggeredCompletions; public int Hp; public void Hit(int damage) { Hp -= damage; } } }
"""
MOD = """using HarmonyLib; using MegaCrit.Sts2.Core.Commands; using MegaCrit.Sts2.Core.Entities;
namespace CoolMod {
 public static class Entry { public static void Init() { new Harmony("cool").PatchAll(); } public static int Boom() => CreatureCmd.Damage(3, 2); }
 [HarmonyPatch(typeof(Player), "Hit")]
 public static class HitPatch { [HarmonyPrefix] public static void Prefix(Player __instance, int amount) { } }
 public static class Peek { public static object Get(Player p) => AccessTools.Field(typeof(Player), "_triggeredThisTurn").GetValue(p); }
}"""

LOG = """Godot Engine v4.5.1.stable.mono.official
[12:00:01] Loading mod CoolMod
[12:00:02] HarmonyLib.HarmonyException: Patching exception in method System.Void MegaCrit.Sts2.Core.Entities.Player::Hit(System.Int32 damage) ---> System.Exception: Parameter "amount" not found in method System.Void MegaCrit.Sts2.Core.Entities.Player::Hit(System.Int32 damage)
  at HarmonyLib.MethodPatcher.EmitCallParameter (System.Reflection.MethodInfo patch)
  at CoolMod.Entry.Init () [0x0000a]
   --- End of inner exception stack trace ---
[12:00:05] System.MissingMethodException: Method not found: 'Int32 MegaCrit.Sts2.Core.Commands.CreatureCmd.Damage(Int32, Int32)'.
   at CoolMod.Entry.Boom()
   at OtherMod.Caller.Run()
[12:00:06] System.MissingMethodException: Method not found: 'Int32 MegaCrit.Sts2.Core.Commands.CreatureCmd.Damage(Int32, Int32)'.
   at CoolMod.Entry.Boom()
   at OtherMod.Caller.Run()
ERROR: Failed to load something unrelated
   at: some_func (core/thing.cpp:12)
"""


def build_dll(name: str, code: str, out: Path, refs=()) -> Path:
    d = TMP / "src" / f"{name}-{out.name}"
    d.mkdir(parents=True)
    (d / "Code.cs").write_text(code)
    ref_xml = "".join(f'<Reference Include="{Path(r).stem}"><HintPath>{r}</HintPath></Reference>' for r in refs)
    (d / f"{name}.csproj").write_text(
        f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework>'
        f'<AssemblyName>{name}</AssemblyName><Nullable>disable</Nullable><ImplicitUsings>disable</ImplicitUsings>'
        f'</PropertyGroup><ItemGroup>{ref_xml}</ItemGroup></Project>')
    r = subprocess.run([DOTNET, "build", "-c", "Release", "-o", str(d / "bin"), "-nologo", "-v", "q"],
                       cwd=d, capture_output=True, text=True, env=dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1"))
    assert r.returncode == 0, r.stdout[-3000:]
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(d / "bin" / f"{name}.dll", out / f"{name}.dll")
    return out / f"{name}.dll"


# ------------------------------------------------------- pure-Python parts

def test_log_parse():
    blocks = logs.parse(LOG)
    mods = [{"id": "CoolMod", "assembly": "CoolMod", "namespaces": ["CoolMod"]},
            {"id": "OtherMod", "assembly": "OtherMod", "namespaces": ["OtherMod"]}]
    logs.attribute(blocks, mods)
    harmony = [b for b in blocks if b["kind"] == "harmony"]
    assert harmony and harmony[0]["mods"] == ["CoolMod"], harmony
    mm = [b for b in blocks if "MissingMethodException" in b["exception"]]
    assert len(mm) == 1 and mm[0]["count"] == 2, mm
    assert mm[0]["mods"] == ["CoolMod"] and mm[0]["also"] == ["OtherMod"], mm  # culprit = innermost frame
    assert mm[0]["missing"][0]["type"] == "MegaCrit.Sts2.Core.Commands.CreatureCmd"
    assert mm[0]["missing"][0]["member"] == "Damage"
    by = logs.summarize(blocks, mods)
    assert by[0]["id"] == "CoolMod" and by[0]["errors"] == 3, by
    assert not any(r["id"] == "OtherMod" for r in by)
    print("ok test_log_parse")


def test_edit_matching():
    text = "a();\n    b(1,\n      2);\nc();\n"
    assert fix.locate_edit(text, "b(1, 2);") != "在檔案裡找不到要替換的原文"   # whitespace-tolerant
    assert isinstance(fix.locate_edit(text, "zzz"), str)
    assert "2 次" in fix.locate_edit("x;x;", "x;")
    new, errs = fix.apply_edits(text, [{"find": "c();", "replace": "d();"}])
    assert "d();" in new and not errs
    print("ok test_edit_matching")


def test_clean_decompiled():
    from app.repair.workspace import clean_source
    fixes = {
        "var (coord, nMapPoint2) = (KeyValuePair<MapCoord, NMapPoint>)(ref item);": "var (coord, nMapPoint2) = item;",
        "int k = ((KeyValuePair<int, string>)(ref pair)).Key;": "int k = (pair).Key;",
        "var v = ((global::Godot.Vector2)(ref this.pos)).Normalized();": "var v = (this.pos).Normalized();",
        "x = (ref arr[i]).Value;": "x = (arr[i]).Value;",
    }
    for a, b in fixes.items():
        assert clean_source(a + "\n")[0] == b + "\n", (a, clean_source(a))
    for keep in ("Foo(ref item);", "Bar(a, ref item);", "var d = GetFn(x)(ref y);", "ref int r = ref arr[0];",
                 "[assembly: AssemblyVersion(\"1.0\")]", "[HarmonyPatch(typeof(Player), \"Hit\")]",
                 "if ((int)(object)x == 1) {}"):
        assert clean_source(keep + "\n")[0] == keep + "\n", keep
    assert clean_source("[module: RefSafetyRules(11)]\n    [Nullable(0)]\nclass A {}\n")[0] == "class A {}\n"
    print("ok test_clean_decompiled")


def test_chat_json_robust():
    import asyncio
    import httpx
    from app.ai import client as aic
    real = httpx.AsyncClient

    def run(replies, **kw):
        sent = []

        def handler(req):
            body = json.loads(req.content)
            sent.append(body)
            r = replies[min(len(sent) - 1, len(replies) - 1)]
            if isinstance(r, tuple):
                return httpx.Response(r[0], text=r[1])
            return httpx.Response(200, json=r)

        aic.httpx.AsyncClient = lambda timeout=None: real(transport=httpx.MockTransport(handler))
        try:
            return asyncio.run(aic.chat_json([{"role": "user", "content": "x"}], {"type": "object"}, max_tokens=4096, **kw)), sent
        except aic.AIError as e:
            return e, sent
        finally:
            aic.httpx.AsyncClient = real

    msg = lambda content, fin="stop": {"choices": [{"message": {"content": content}, "finish_reason": fin}]}  # noqa: E731
    r, sent = run([msg('{"edits": [{"a": 1', "length"), msg('{"edits": []}')])
    assert r == {"edits": []} and sent[1]["max_tokens"] > sent[0]["max_tokens"], (r, sent)
    r, sent = run([msg("Sure! Here is the fix: change line 3."), msg('```json\n{"ok": true}\n```')])
    assert r == {"ok": True} and sent[1]["messages"][1]["role"] == "assistant", (r, sent)
    r, sent = run([(400, "response_format json_schema not supported"), msg('{"ok": 1}')])
    assert r == {"ok": 1} and sent[1]["response_format"]["type"] == "json_object"
    r, sent = run([msg("", "length")])
    assert isinstance(r, aic.AIError) and "finish_reason" in str(r), r
    r, sent = run([msg("I cannot help with that.")])
    assert isinstance(r, aic.AIError) and "I cannot help" in str(r), r
    r, sent = run([{"error": {"message": "rate limited"}}])
    assert isinstance(r, aic.AIError) and "rate limited" in str(r)
    r, sent = run([(502, "upstream exploded")])
    assert isinstance(r, aic.AIError) and "502" in str(r) and "upstream exploded" in str(r)
    # reasoning model that spends everything on thinking: lower the effort, then turn it off
    r, sent = run([msg("", "length"), msg("", "length"), msg('{"ok": 2}')], reasoning="default", model="deep/thinker")
    assert r == {"ok": 2}, r
    assert "reasoning" not in sent[0] and sent[1]["reasoning"] == {"effort": "low"} and sent[2]["reasoning"] == {"enabled": False}
    assert all(b["model"] == "deep/thinker" for b in sent)
    r, sent = run([msg("", "length")], reasoning="low", hint="換模型")
    assert isinstance(r, aic.AIError) and "low → off" in str(r) and "換模型" in str(r), r
    # endpoint that rejects the field: off -> low -> dropped
    r, sent = run([(400, "unknown field reasoning"), (400, "unknown field reasoning"), msg('{"ok": 3}')], reasoning="off")
    assert r == {"ok": 3} and sent[1]["reasoning"] == {"effort": "low"} and "reasoning" not in sent[2], sent
    assert aic.reasoning_fields("low", "https://api.openai.com/v1") == {"reasoning_effort": "low"}
    assert aic.reasoning_fields("default", "https://openrouter.ai/api/v1") == {}
    print("ok test_chat_json_robust")


def test_managed_check():
    assert not metadata.is_managed(Path(sys.executable))
    print("ok test_managed_check")


# ----------------------------------------------------------- end to end

def test_end_to_end():
    if not DOTNET or not ILSPY:
        print("SKIP test_end_to_end (needs dotnet and ilspycmd)")
        return
    os.environ["STS2_ILSPYCMD"] = ILSPY
    from app.build import detect
    detect.NEED_DOTNET_MAJOR = 8   # this container only has the .NET 8 SDK; the real game needs 9
    lib = TMP / "SteamLibrary"
    game = lib / "steamapps" / "common" / "Slay the Spire 2"
    data = game / "data_sts2_linux_x86_64"
    harmony = build_dll("0Harmony", HARMONY, TMP / "harmony")
    v1 = build_dll("sts2", GAME_V1, TMP / "v1")
    build_dll("sts2", GAME_V2, data)
    shutil.copy2(harmony, data / "0Harmony.dll")
    (game / "mods").mkdir(parents=True)
    ws_mod = lib / "steamapps" / "workshop" / "content" / "2868840" / "777001" / "CoolMod"
    mod_dll = build_dll("CoolMod", MOD, ws_mod, [v1, harmony])
    (ws_mod / "CoolMod.json").write_text(json.dumps({
        "id": "CoolMod", "name": "Cool Mod", "author": "someone", "version": "1.2.0", "has_dll": True,
        "has_pck": True, "dependencies": []}))
    from app.importers import pck as pckmod
    from app.repair import art
    from PIL import Image
    pckmod.make_pack(ws_mod / "CoolMod.pck", {
        "res://CoolMod/art/relic.png.import": b'[remap]\nimporter="texture"\ntype="CompressedTexture2D"\n'
                                              b'path="res://.godot/imported/relic.png-11111111111111111111111111111111.ctex"\n',
        "res://.godot/imported/relic.png-11111111111111111111111111111111.ctex": art.ctex_encode(Image.new("RGBA", (64, 64), (0, 0, 255, 255))),
        "res://CoolMod/localization/zht/relics.json": json.dumps({"COOLMOD-HIT_RELIC.title": "痛擊護符",
                                                                 "COOLMOD-HIT_RELIC.description": "每回合造成 {Damage} 點傷害。"},
                                                                ensure_ascii=False).encode()})
    orig_pck = (ws_mod / "CoolMod.pck").read_bytes()
    ws_sha = hashlib.sha256(mod_dll.read_bytes()).hexdigest()
    os.environ["STS2_GAME_DIR"] = str(game)
    os.environ["STS2_DOTNET"] = DOTNET
    (TMP / "logs").mkdir()
    (TMP / "logs" / "godot.log").write_text(LOG)

    st = ok(c.get("/api/repair/status"))
    assert st["ready"], st
    assert st["logs"][0]["name"] == "godot.log"

    mods = ok(c.get("/api/repair/mods"))
    cool = [m for m in mods if m["id"] == "CoolMod"]
    assert cool and cool[0]["source"] == "workshop" and cool[0]["workshop_item"] == "777001", cool
    assert "CoolMod" in cool[0]["namespaces"]

    lg = ok(c.post("/api/repair/logs", json={}))
    assert lg["by_mod"][0]["id"] == "CoolMod", lg["by_mod"]
    assert lg["by_mod"][0]["level"] >= 1 and lg["by_mod"][0]["reason"], lg["by_mod"][0]
    tr = ok(c.post("/api/repair/triage", json={"symptom": "遺物沒反應", "use_ai": True}))
    assert tr["by_mod"][0]["id"] == "CoolMod" and tr["ai"] is None and "連不到" in tr["ai_error"], tr   # AI down: rules still answer
    import app.ai.client as aic
    real_chat = aic.chat_json

    async def fake_triage(messages, schema, schema_name="", **kw):
        assert schema_name == "mod_triage" and "遺物沒反應" in messages[1]["content"]
        return {"ranking": [{"id": "CoolMod", "likelihood": 85, "reason": "錯誤在它的修補裡"},
                            {"id": "NoSuchMod", "likelihood": 50, "reason": "編的"}], "advice": "先停用 Cool Mod"}
    aic.chat_json = fake_triage
    tr = ok(c.post("/api/repair/triage", json={"symptom": "遺物沒反應"}))
    aic.chat_json = real_chat
    assert [x["id"] for x in tr["ai"]["ranking"]] == ["CoolMod"] and tr["ai"]["advice"], tr["ai"]   # made-up ids dropped
    r = c.post("/api/repair/mods/CoolMod/disable")
    assert r.status_code == 409 and "模組設定" in r.json()["detail"], r.text   # Workshop copy: not moved

    # import = backup + decompile + project
    job = ok(c.post("/api/repair/workspaces", json={"mod_id": "CoolMod", "wait": True}))
    assert job["status"] == "succeeded", "\n".join(job["lines"][-40:])
    w = ok(c.get("/api/repair/workspaces/CoolMod"))
    files = {f["path"] for f in w["files"]}
    assert "CoolMod/Entry.cs" in files, files
    kinds = sorted(i["kind"] for i in w["issues"])
    assert kinds == ["harmony_param", "reflection_member"], w["issues"]
    assert any("_triggeredCompletions" in i["message"] for i in w["issues"])

    # an ILSpy artifact like the one in a real mod (xueli): fixed automatically at build time
    e_src = ok(c.get("/api/repair/workspaces/CoolMod/file", params={"path": "CoolMod/Entry.cs"}))["text"]
    pos = e_src.index("\tpublic static int Boom()")
    artifact = ("\tpublic static int Pairs(System.Collections.Generic.Dictionary<string, int> d)\n\t{\n\t\tint s = 0;\n"
                "\t\tforeach (System.Collections.Generic.KeyValuePair<string, int> item in d)\n\t\t{\n"
                "\t\t\tvar (k, v) = (System.Collections.Generic.KeyValuePair<string, int>)(ref item);\n"
                "\t\t\ts += v + k.Length;\n\t\t}\n\t\treturn s;\n\t}\n")
    ok(c.put("/api/repair/workspaces/CoolMod/file", json={"path": "CoolMod/Entry.cs", "text": e_src[:pos] + artifact + e_src[pos:]}))

    # compile against v2: the changed signature shows up
    b = ok(c.post("/api/repair/workspaces/CoolMod/build", json={"wait": True}))
    assert any("自動修正反編譯瑕疵" in ln and "Entry.cs" in ln for ln in b["lines"]), b["lines"][:20]
    assert not any(e["code"] == "CS1525" for e in b["errors"]), b["errors"]
    assert b["status"] == "failed", b["lines"][-20:]
    codes = {(e["file"], e["code"]) for e in b["errors"]}
    assert ("CoolMod/Entry.cs", "CS7036") in codes, b["errors"]
    assert "CS7036" in b["report_text"]

    dg = ok(c.post("/api/repair/workspaces/CoolMod/diagnose", json={}))
    locs = [r.get("location", {}).get("file") for r in dg["runtime"]]
    assert "CoolMod/Entry.cs" in locs, dg["runtime"]

    # AI (faked): first answer has one bad find -> the retry fixes it
    seen = []

    async def fake_chat(messages, schema, schema_name="", temperature=0.8, timeout=180, max_tokens=None, **kw):
        assert max_tokens and max_tokens >= 4096
        seen.append(messages)
        prompt = messages[1]["content"]
        assert "static int Damage(int amount, int times, bool silent)" in prompt, prompt[:2000]
        assert "Parameter \"amount\" not found" in prompt or "amount" in prompt
        good = [
            {"file": "CoolMod/Entry.cs", "find": "CreatureCmd.Damage(3, 2)", "replace": "CreatureCmd.Damage(3, 2, false)",
             "reason": "Damage 多了 silent 參數"},
            {"file": "CoolMod/HitPatch.cs", "find": "int amount", "replace": "int damage", "reason": "參數改名"},
            {"file": "CoolMod/Peek.cs", "find": '"_triggeredThisTurn"', "replace": '"_triggeredCompletions"',
             "reason": "欄位換掉了"},
        ]
        if len(seen) == 1:
            return {"summary": "第一次", "edits": good[:2] + [{"file": "CoolMod/Peek.cs", "find": "does not exist",
                                                               "replace": "x", "reason": "錯的"}]}
        return {"summary": "修好三個地方", "edits": good, "unresolved": ["_triggeredCompletions 的意思和原本不同，要在遊戲裡確認"]}

    fix.chat_json = fake_chat
    prop = ok(c.post("/api/repair/workspaces/CoolMod/ai-fix", json={"instructions": "遺物沒反應"}))
    assert len(seen) == 2, "expected one retry"
    assert all(not e["error"] for e in prop["edits"]), prop["edits"]
    assert prop["edits"][0]["diff"].startswith("--- a/CoolMod/Entry.cs")
    assert "遺物沒反應" in seen[0][1]["content"]
    ok(c.post("/api/repair/workspaces/CoolMod/apply", json={"proposal_id": prop["id"], "edits": [0, 1, 2]}))
    w = ok(c.get("/api/repair/workspaces/CoolMod"))
    assert w["issues"] == [], w["issues"]
    dg = ok(c.post("/api/repair/workspaces/CoolMod/diagnose", json={}))
    assert dg["compile"] == [] and any(e["code"] == "CS7036" for e in dg["stale_compile"]), dg["compile"]
    assert sum(f["changed"] for f in w["files"]) == 3

    # undo + redo by hand through the file API
    ok(c.post("/api/repair/workspaces/CoolMod/undo"))
    f = ok(c.get("/api/repair/workspaces/CoolMod/file", params={"path": "CoolMod/Entry.cs"}))
    assert "Damage(3, 2)" in f["text"]
    ok(c.put("/api/repair/workspaces/CoolMod/file", json={"path": "CoolMod/Entry.cs",
                                                           "text": f["text"].replace("Damage(3, 2)", "Damage(3, 2, false)")}))
    for path, a, b2 in (("CoolMod/HitPatch.cs", "int amount", "int damage"),
                        ("CoolMod/Peek.cs", '"_triggeredThisTurn"', '"_triggeredCompletions"')):
        t = ok(c.get("/api/repair/workspaces/CoolMod/file", params={"path": path}))["text"]
        ok(c.put("/api/repair/workspaces/CoolMod/file", json={"path": path, "text": t.replace(a, b2)}))
    r = c.put("/api/repair/workspaces/CoolMod/file", json={"path": "../../escape.cs", "text": "x"})
    assert r.status_code == 400

    # "change it the way I describe" (AI faked): the relic's in-game name finds the class
    async def fake_change(messages, schema, schema_name="", **kw):
        prompt = messages[1]["content"]
        if schema_name == "pick_files":
            return {"files": ["CoolMod/HitPatch.cs"], "reason": "名字對到"}
        assert messages[0]["content"] == fix.CHANGE_SYSTEM and "痛擊護符太強" in prompt and "{Damage}" in prompt
        return {"summary": "傷害減半", "edits": [{"file": "CoolMod/Entry.cs", "find": "Damage(3, 2, false)",
                                                 "replace": "Damage(2, 2, false)", "reason": "調弱"}]}
    fix.chat_json = fake_change
    prop = ok(c.post("/api/repair/workspaces/CoolMod/ai-fix", json={"mode": "modify", "instructions": "痛擊護符太強，傷害少一點",
                                                                     "files": ["CoolMod/Entry.cs"]}))
    assert prop["mode"] == "modify" and prop["files"][0] == "CoolMod/Entry.cs" and prop["matched"][0]["text"] == "痛擊護符", prop
    ok(c.post("/api/repair/workspaces/CoolMod/apply", json={"proposal_id": prop["id"], "edits": [0]}))
    assert c.post("/api/repair/workspaces/CoolMod/ai-fix", json={"mode": "modify"}).status_code == 400

    # a new picture, then: code changed but not built -> install-art refuses
    import io as _io
    up = _io.BytesIO(); Image.new("RGBA", (10, 10), (255, 0, 0, 255)).save(up, "PNG")
    ok(c.post("/api/repair/workspaces/CoolMod/images/replace", data={"id": "res://CoolMod/art/relic.png"},
              files={"file": ("r.png", up.getvalue(), "image/png")}))
    assert c.post("/api/repair/workspaces/CoolMod/install-art").status_code == 409

    # compile + install as a local copy (new dll and the repacked pck)
    b = ok(c.post("/api/repair/workspaces/CoolMod/build", json={"wait": True, "install": True}))
    assert b["status"] == "succeeded", "\n".join(b["lines"][-30:])
    dst = game / "mods" / "CoolMod"
    assert (dst / "CoolMod.dll").exists() and (dst / "CoolMod.pck").read_bytes() != orig_pck
    ent = pckmod.read_pack(dst / "CoolMod.pck").by_name()["res://.godot/imported/relic.png-11111111111111111111111111111111.ctex"]
    assert art.ctex_decode(pckmod.read_file(dst / "CoolMod.pck", ent)).getpixel((5, 5))[:3] == (255, 0, 0)
    assert (ws_mod / "CoolMod.pck").read_bytes() == orig_pck, "Workshop pck must not change"
    assert ok(c.post("/api/repair/workspaces/CoolMod/install-art"))["installed_to"] == str(dst)   # built since: allowed
    assert (dst / ".sts2edit-repair.txt").exists() and not list(dst.glob("*.sts2edit*.json"))
    fixed = metadata.load(dst / "CoolMod.dll")
    assert fixed and fixed.find_type("HitPatch")[0].methods[0].params[1] == ("int", "damage")
    assert hashlib.sha256(mod_dll.read_bytes()).hexdigest() == ws_sha, "Workshop files must not change"

    mods = ok(c.get("/api/repair/mods"))
    loc = [m for m in mods if m["id"] == "CoolMod" and m["source"] == "local"][0]
    wsm = [m for m in mods if m["id"] == "CoolMod" and m["source"] == "workshop"][0]
    assert loc["repaired"] and loc["active"] and not wsm["active"], (loc, wsm)

    # author updates the Workshop mod -> flagged
    mod_dll.write_bytes(mod_dll.read_bytes() + b"\0")
    mods = ok(c.get("/api/repair/mods"))
    assert [m for m in mods if m["id"] == "CoolMod" and m["source"] == "local"][0].get("upstream_changed")

    # importing again picks the Workshop original, not our copy
    job = ok(c.post("/api/repair/workspaces", json={"mod_id": "CoolMod", "wait": True}))
    assert job["status"] == "succeeded"

    # turn the repaired local copy off and on again
    ok(c.post("/api/repair/mods/CoolMod/disable"))
    assert not dst.exists() and [d["id"] for d in ok(c.get("/api/repair/disabled"))] == ["CoolMod"]
    ok(c.post("/api/repair/mods/CoolMod/enable"))
    assert (dst / "CoolMod.dll").exists() and ok(c.get("/api/repair/disabled")) == []

    r = c.delete("/api/repair/workspaces/CoolMod")
    assert r.status_code == 409   # still installed
    ok(c.post("/api/repair/workspaces/CoolMod/restore"))
    assert not dst.exists()
    ok(c.delete("/api/repair/workspaces/CoolMod"))
    print("ok test_end_to_end")


if __name__ == "__main__":
    test_log_parse()
    test_edit_matching()
    test_clean_decompiled()
    test_chat_json_robust()
    test_managed_check()
    test_end_to_end()
    print("ALL OK")
