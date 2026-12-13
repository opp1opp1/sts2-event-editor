"""One-click build, simulated: fake Steam libraries (Windows registry and
Linux), fake dotnet / Godot executables, then the real build pipeline through
the REST API. Also covers image regeneration."""
import io
import json
import re
import os
import stat
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="sts2build_"))
os.environ["STS2_DATA_DIR"] = str(TMP / "data")
os.environ["STS2_AI_BASE_URL"] = "mock"
for k in ("STS2_GAME_DIR", "STS2_DOTNET", "STS2_GODOT", "STS2_IMAGE_API", "STS2_IMAGE_MODEL"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.build import detect  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)


def ok(r):
    assert r.status_code < 300, (r.status_code, r.text[:1500])
    return r.json()


def png(w=640, h=480) -> bytes:
    im = Image.new("RGB", (w, h), (30, 60, 90))
    for x in range(0, w, 3):
        im.putpixel((x, h // 2), (255, 200, 0))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def make_exe(path: Path, body: str) -> str:
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


# ---------------------------------------------------------- fake world
steam = TMP / "Steam"
lib2 = TMP / "D" / "SteamLibrary"
(steam / "steamapps").mkdir(parents=True)
(steam / "steamapps" / "libraryfolders.vdf").write_text(
    '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t\t"apps" { "2868840" "123" }\n\t}\n}\n'
    % (str(steam).replace("\\", "\\\\"), str(lib2).replace("\\", "\\\\")))
(lib2 / "steamapps").mkdir(parents=True)
(lib2 / "steamapps" / "appmanifest_2868840.acf").write_text('"AppState"\n{\n\t"appid"\t"2868840"\n\t"installdir"\t"Slay the Spire 2"\n}\n')
game = lib2 / "steamapps" / "common" / "Slay the Spire 2"
data_dir = game / "data_sts2_windows_x86_64"
data_dir.mkdir(parents=True)
(data_dir / "sts2.dll").write_bytes(b"MZ")
(data_dir / "0Harmony.dll").write_bytes(b"MZ")
(game / "mods" / "BaseLib").mkdir(parents=True)
(game / "mods" / "BaseLib" / "BaseLib.json").write_text(json.dumps({"id": "BaseLib", "version": "3.4.9"}))

bin_dir = TMP / "bin"
bin_dir.mkdir()
FAKE_DOTNET = make_exe(bin_dir / "dotnet", r'''
import os, sys, re, glob, time, pathlib
a = sys.argv[1:]
if a[:1] == ["--list-sdks"]:
    print("8.0.400 [/fake/sdk]"); print("9.0.101 [/fake/sdk]"); sys.exit(0)
if a[:1] == ["build"]:
    assert os.environ.get("DOTNET_CLI_UI_LANGUAGE") == "en"
    assert any(x.startswith("-p:Sts2DataDir=") for x in a), a
    assert pathlib.Path("local.props").read_text().count("Sts2DataDir") == 2
    print("  Determining projects to restore...")
    if os.environ.get("FAKE_SLEEP"):
        time.sleep(30)
    if os.environ.get("FAKE_DOTNET_REF"):
        f = sorted(glob.glob("Scripts/Events/*.cs"))[0]
        lines = open(f, encoding="utf-8").read().splitlines()
        n = next(i for i, l in enumerate(lines, 1) if l.startswith("using MegaCrit."))
        m = next(i for i, l in enumerate(lines, 1) if "EventOption" in l)
        full = os.path.abspath(f)
        print("C:/dotnet/sdk/Microsoft.Common.CurrentVersion.targets(2413,5): warning MSB3245: Could not resolve this reference. "
              "Could not locate the assembly \"sts2\". Check to make sure the assembly exists on disk. [x.csproj]")
        print(f"{full}({n},7): error CS0246: The type or namespace name 'MegaCrit' could not be found (are you missing a using directive or an assembly reference?) [x.csproj]")
        print(f"{full}({m},33): error CS0246: The type or namespace name 'EventOption' could not be found (are you missing a using directive or an assembly reference?) [x.csproj]")
        print("Build FAILED.")
        sys.exit(1)
    if os.environ.get("FAKE_DOTNET_FAIL"):
        f = sorted(glob.glob("Scripts/Events/*.cs"))[0]
        lines = open(f, encoding="utf-8").read().splitlines()
        n = next((i for i, l in enumerate(lines, 1) if "UNVERIFIED" in l), None) or \
            next(i for i, l in enumerate(lines, 1) if l.strip().startswith("await ") and "Task.CompletedTask" not in l)
        full = os.path.abspath(f)
        msg = f"{full}({n},13): error CS0117: 'CreatureCmd' does not contain a definition for 'Heal' [{os.path.abspath('x.csproj')}]"
        print(msg); print(f"{full}(3,1): warning CS8618: Non-nullable field [x]")
        print("Build FAILED."); print(msg)  # summary repeats it
        print("    1 Error(s)")
        sys.exit(1)
    asm = re.search(r"<AssemblyName>(\w+)</AssemblyName>", open(glob.glob("*.csproj")[0]).read()).group(1)
    out = pathlib.Path(".godot/mono/temp/bin/Release"); out.mkdir(parents=True, exist_ok=True)
    (out / f"{asm}.dll").write_bytes(b"MZdll")
    print(f"  {asm} -> {out / (asm + '.dll')}"); print("Build succeeded.")
    sys.exit(0)
sys.exit(2)
''')
FAKE_GODOT = make_exe(bin_dir / "Godot_v4.5.1-stable_mono_linux_x86_64", r'''
import os, sys, pathlib
a = sys.argv[1:]
if "--version" in a:
    print("4.5.1.stable.mono.official.f62fdbde1"); sys.exit(0)
assert os.environ.get("IsInnerGodotExport") == "true"
if "--import" in a:
    print("Godot Engine v4.5.1.stable.mono"); sys.exit(0)
if "--export-pack" in a:
    i = a.index("--export-pack"); preset, out = a[i + 1], a[i + 2]
    assert preset == "Windows Desktop", preset
    if os.environ.get("FAKE_NO_TEMPLATES"):
        print("ERROR: Cannot export project with preset \"Windows Desktop\" due to configuration errors:")
        print("No export template found at the expected path:"); sys.exit(1)
    pathlib.Path(out).write_bytes(b"GDPC" + b"\0" * 60); print("savepack: end"); sys.exit(0)
sys.exit(2)
''')
FAKE_PLAIN_GODOT = make_exe(bin_dir / "godot-plain", 'import sys\nprint("4.5.1.stable.official.abc")\n')


# ------------------------------------------------------------ detection
def test_detect_windows_steam():
    regs = {("HKCU\\Software\\Valve\\Steam", "SteamPath"): str(steam)}
    home = TMP / "home"
    (home / "Downloads" / "Godot_v4.5.1-stable_mono_win64").mkdir(parents=True)
    gexe = home / "Downloads" / "Godot_v4.5.1-stable_mono_win64" / "Godot_v4.5.1-stable_mono_win64_console.exe"
    gexe.write_text("x")
    (home / "Downloads" / "Godot_v4.5.1-stable_mono_win64" / "Godot_v4.5.1-stable_mono_win64.exe").write_text("x")
    pf = TMP / "ProgramFiles"
    (pf / "dotnet").mkdir(parents=True)
    (pf / "dotnet" / "dotnet.exe").write_text("x")
    appdata = TMP / "AppData"
    (appdata / "Godot" / "export_templates" / "4.5.1.stable.mono").mkdir(parents=True)

    def run(cmd, timeout=30):
        if cmd[0].endswith("dotnet.exe") and cmd[1] == "--list-sdks":
            return 0, "9.0.101 [C:\\Program Files\\dotnet\\sdk]\n"
        if "Godot" in cmd[0] and cmd[1] == "--version":
            return 0, "4.5.1.stable.mono.official.f62fdbde1\n"
        return 1, ""
    h = detect.Host(platform="win32", environ={"ProgramFiles": str(pf), "APPDATA": str(appdata)},
                    home=home, registry=lambda k, n: regs.get((k, n)), run=run,
                    which=lambda n: None, drives=[])
    env = detect.detect_all(TMP / "data", h)
    it = env["items"]
    assert env["ready"], json.dumps(it, ensure_ascii=False, indent=1)
    assert Path(env["game_dir"]) == game and Path(env["data_dir"]) == data_dir
    assert it["game"]["source"] == "detected"
    assert it["godot"]["path"].endswith("_console.exe"), it["godot"]
    assert it["dotnet"]["version"] == "9.0.101"
    assert it["baselib"]["ok"] and it["baselib"]["version"] == "3.4.9"
    assert it["templates"]["level"] == "ok"
    assert Path(env["mods_dir"]) == game / "mods"

    # only .NET 8 -> clear error; plain Godot -> clear error
    h.run = lambda cmd, t=30: (0, "8.0.400 [x]\n") if "--list-sdks" in cmd else (0, "4.5.1.stable.official.x\n")
    env = detect.detect_all(TMP / "data", h)
    assert not env["ready"]
    assert "需要 .NET 9" in env["items"]["dotnet"]["message"]
    assert "mono" in env["items"]["godot"]["message"]


def test_detect_linux_and_overrides():
    home = TMP / "lhome"
    lsteam = home / ".steam" / "steam"
    lgame = lsteam / "steamapps" / "common" / "Slay the Spire 2"
    (lgame / "data_sts2_linuxbsd_x86_64").mkdir(parents=True)
    (lgame / "data_sts2_linuxbsd_x86_64" / "sts2.dll").write_bytes(b"MZ")
    h = detect.Host(platform="linux", environ={}, home=home, which=lambda n: {"dotnet": FAKE_DOTNET, "godot": FAKE_GODOT}.get(n))
    env = detect.detect_all(TMP / "data", h)
    assert env["ready"], env
    assert Path(env["game_dir"]) == lgame
    bl = env["items"]["baselib"]
    assert bl["level"] == "info" and "創意工坊" in bl["message"], bl  # nowhere: info only, build not blocked

    # BaseLib subscribed on the Steam Workshop counts (the game loads workshop mods too)
    ws = lsteam / "steamapps" / "workshop" / "content" / "2868840" / "3456789012" / "BaseLib"
    ws.mkdir(parents=True)
    (ws / "BaseLib.json").write_text(json.dumps({"id": "BaseLib", "version": "v3.4.9"}))
    env = detect.detect_all(TMP / "data", h)
    bl = env["items"]["baselib"]
    assert bl["ok"] and bl["level"] == "ok" and bl["source"] == "workshop", bl
    assert bl["workshop_item"] == "3456789012" and "創意工坊" in bl["message"]

    # environment variable beats detection; saved path beats both
    h.environ = {"STS2_GAME_DIR": str(game)}
    env = detect.detect_all(TMP / "data", h)
    assert Path(env["game_dir"]) == game and env["items"]["game"]["source"] == "env"
    detect.save_saved(TMP / "data", {"game_dir": str(data_dir / "sts2.dll")})  # sts2.dll path is accepted
    env = detect.detect_all(TMP / "data", h)
    assert Path(env["game_dir"]) == game and env["items"]["game"]["source"] == "saved"
    detect.save_saved(TMP / "data", {})


def test_vdf_parse():
    old = '"LibraryFolders"\n{\n "TimeNextStatsReport" "123"\n "1" "D:\\\\Games\\\\Steam"\n}'
    assert detect.parse_library_folders(old) == ["D:\\Games\\Steam"]


# ------------------------------------------------------------ settings API
def test_settings_api():
    r = c.put("/api/build/settings", json={"game_dir": str(TMP / "nope")})
    assert r.status_code == 400, r.text
    r = c.put("/api/build/settings", json={"godot": FAKE_PLAIN_GODOT})
    assert r.status_code == 400 and "mono" in r.json()["detail"]
    env = ok(c.put("/api/build/settings", json={"game_dir": str(game), "dotnet": FAKE_DOTNET, "godot": FAKE_GODOT}))
    assert env["ready"], env
    assert env["items"]["godot"]["source"] == "saved"
    saved = json.loads((TMP / "data" / "build_settings.json").read_text())
    assert saved["godot"] == FAKE_GODOT
    assert c.post("/api/build/browse", json={"kind": "folder"}).status_code in (200, 501)


# ------------------------------------------------------------ build API
def new_project():
    s = ok(c.post("/api/projects", json={"manifest": {"id": "BoshBuildTest", "name": "Build Test"}, "languages": ["eng", "zht"]}))
    key = s["key"]
    up = ok(c.post(f"/api/projects/{key}/assets", files={"files": ("a.png", png(), "image/png")}))
    ok(c.post(f"/api/projects/{key}/generate", json={"text": "古老神龕", "images": up["assets"]}))
    return key, up["assets"][0]


def test_build_success_and_failures():
    ok(c.put("/api/build/settings", json={"game_dir": str(game), "dotnet": FAKE_DOTNET, "godot": FAKE_GODOT}))
    key, _ = new_project()
    j = ok(c.post(f"/api/projects/{key}/build", json={"wait": True}))
    assert j["status"] == "succeeded", "\n".join(j["lines"])
    dst = game / "mods" / "BoshBuildTest"
    assert {p.name for p in dst.iterdir()} == {"BoshBuildTest.json", "BoshBuildTest.dll", "BoshBuildTest.pck"}
    assert json.loads((dst / "BoshBuildTest.json").read_text())["id"] == "BoshBuildTest"
    assert all(s["status"] == "done" for s in j["steps"]), j["steps"]
    bdir = Path(j["build_dir"])
    assert (bdir / "export" / ".gdignore").exists()
    assert "Sts2DataDir" in (bdir / "local.props").read_text()

    # polling API + latest
    lj = ok(c.get(f"/api/projects/{key}/build/latest"))
    assert lj["id"] == j["id"]
    part = ok(c.get(f"/api/build/jobs/{j['id']}?since=3"))
    assert part["lines"] == j["lines"][3:]

    # compile error on an UNVERIFIED line -> parsed, de-duplicated, mapped
    os.environ["FAKE_DOTNET_FAIL"] = "1"
    try:
        j = ok(c.post(f"/api/projects/{key}/build", json={"wait": True}))
    finally:
        del os.environ["FAKE_DOTNET_FAIL"]
    assert j["status"] == "failed" and j["failed_step"] == "dotnet"
    assert len(j["errors"]) == 1, j["errors"]
    e = j["errors"][0]
    assert e["code"] == "CS0117" and e["entity"]["kind"] == "event"
    assert e["file"].startswith("Scripts/Events/") and e["source"].startswith("await ")
    assert e["unverified"] == ("UNVERIFIED" in e["source"])
    assert j["warning_count"] == 1
    assert "CS0117" in j["report_text"] and ("[UNVERIFIED API]" in j["report_text"]) == e["unverified"]
    assert j["diagnosis"]["kind"] == "code" and "Diagnosis: CODE" in j["report_text"]

    # sts2.dll not found -> labelled as a reference problem, not a code problem
    os.environ["FAKE_DOTNET_REF"] = "1"
    try:
        j = ok(c.post(f"/api/projects/{key}/build", json={"wait": True}))
    finally:
        del os.environ["FAKE_DOTNET_REF"]
    assert j["status"] == "failed" and j["diagnosis"]["kind"] == "reference", j.get("diagnosis")
    assert "sts2.dll" in j["notes"][0] and "參考問題" in j["notes"][0], j["notes"]
    cats = {e["code"] + ":" + e["message"].split("'")[1]: e["category"] for e in j["errors"]}
    assert cats == {"CS0246:MegaCrit": "reference", "CS0246:EventOption": "code"}, cats
    assert "Diagnosis: REFERENCE" in j["report_text"] and "[REFERENCE]" in j["report_text"]

    # Godot without export templates -> clear message
    os.environ["FAKE_NO_TEMPLATES"] = "1"
    try:
        j = ok(c.post(f"/api/projects/{key}/build", json={"wait": True}))
    finally:
        del os.environ["FAKE_NO_TEMPLATES"]
    assert j["status"] == "failed" and j["failed_step"] == "pack"
    assert "匯出範本" in j["errors"][-1]["message"], j["errors"]

    # cancel a running build; a second build of the same mod is refused meanwhile
    os.environ["FAKE_SLEEP"] = "1"
    try:
        jid = ok(c.post(f"/api/projects/{key}/build", json={}))["id"]
        time.sleep(1.5)
        assert c.post(f"/api/projects/{key}/build", json={}).status_code == 409
        ok(c.post(f"/api/build/jobs/{jid}/cancel"))
        for _ in range(50):
            j = ok(c.get(f"/api/build/jobs/{jid}"))
            if j["status"] != "running":
                break
            time.sleep(0.2)
    finally:
        del os.environ["FAKE_SLEEP"]
    assert j["status"] == "cancelled", j["status"]

    # nothing set up -> 412 with what is missing
    detect.save_saved(TMP / "data", {"game_dir": "", "dotnet": "", "godot": str(TMP / "missing.exe")})
    r = c.post(f"/api/projects/{key}/build", json={})
    assert r.status_code == 412 and r.json()["detail"]["missing"], r.text
    ok(c.put("/api/build/settings", json={"game_dir": str(game), "dotnet": FAKE_DOTNET, "godot": FAKE_GODOT}))


def test_export_scripts_ascii():
    key, _ = new_project()
    r = c.post(f"/api/projects/{key}/export")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = z.namelist()
    ps1 = z.read("BoshBuildTest/build.ps1")
    ps1.decode("ascii")  # Windows PowerShell 5.1 safe
    assert b"Find-Game" in ps1 and b"__MID__" not in ps1 and b"BoshBuildTest" in ps1
    assert not any(n.endswith("local.props.template") for n in names)
    assert "__MID__" not in z.read("BoshBuildTest/build.sh").decode()


# Where each game/BaseLib type the generator writes really lives. Checked
# 2026-12-13 against BaseLib 3.4.9 (NuGet DLL metadata) and decompiled sts2.
KNOWN_TYPES = {
    "CustomEventModel": "BaseLib.Abstracts", "CustomCardModel": "BaseLib.Abstracts",
    "CustomRelicModel": "BaseLib.Abstracts", "Pool": "BaseLib.Utils", "CommonActions": "BaseLib.Utils",
    "CardPlay": "MegaCrit.Sts2.Core.Entities.Cards", "CardType": "MegaCrit.Sts2.Core.Entities.Cards",
    "CardRarity": "MegaCrit.Sts2.Core.Entities.Cards", "TargetType": "MegaCrit.Sts2.Core.Entities.Cards",
    "CardKeyword": "MegaCrit.Sts2.Core.Entities.Cards", "RelicRarity": "MegaCrit.Sts2.Core.Entities.Relics",
    "GoldLossType": "MegaCrit.Sts2.Core.Entities.Gold", "Player": "MegaCrit.Sts2.Core.Entities.Players",
    "EventOption": "MegaCrit.Sts2.Core.Events", "DynamicVar": "MegaCrit.Sts2.Core.Localization.DynamicVars",
    "DamageVar": "MegaCrit.Sts2.Core.Localization.DynamicVars", "BlockVar": "MegaCrit.Sts2.Core.Localization.DynamicVars",
    "CardsVar": "MegaCrit.Sts2.Core.Localization.DynamicVars", "EnergyVar": "MegaCrit.Sts2.Core.Localization.DynamicVars",
    "ValueProp": "MegaCrit.Sts2.Core.ValueProps", "PlayerChoiceContext": "MegaCrit.Sts2.Core.GameActions.Multiplayer",
    "ThrowingPlayerChoiceContext": "MegaCrit.Sts2.Core.GameActions.Multiplayer",
    "PlayerCmd": "MegaCrit.Sts2.Core.Commands", "CreatureCmd": "MegaCrit.Sts2.Core.Commands",
    "RelicCmd": "MegaCrit.Sts2.Core.Commands", "CardPileCmd": "MegaCrit.Sts2.Core.Commands",
    "PowerCmd": "MegaCrit.Sts2.Core.Commands", "RewardsCmd": "MegaCrit.Sts2.Core.Commands",
    "RelicFactory": "MegaCrit.Sts2.Core.Factories", "ModelDb": "MegaCrit.Sts2.Core.Models",
    "CardReward": "MegaCrit.Sts2.Core.Rewards", "PotionReward": "MegaCrit.Sts2.Core.Rewards",
    "CardCreationOptions": "MegaCrit.Sts2.Core.Runs", "ColorlessCardPool": "MegaCrit.Sts2.Core.Models.CardPools",
    "SharedRelicPool": "MegaCrit.Sts2.Core.Models.RelicPools", "ModInitializer": "MegaCrit.Sts2.Core.Modding",
}


def test_generated_usings_and_manifest():
    from app.writers import baselib
    key, _ = new_project()
    z = zipfile.ZipFile(io.BytesIO(c.post(f"/api/projects/{key}/export").content))
    files = {n: z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".cs")}
    gen = {n: t for n, t in files.items() if "/Scripts/" in n and n.split("/")[-2] in ("Events", "Cards", "Relics")}
    assert len(gen) >= 3, list(files)
    for n, t in gen.items():
        heads = {ln[6:-1] for ln in t.splitlines() if ln.startswith("using ")}
        for name, ns in KNOWN_TYPES.items():
            if re.search(rf"\b{name}\b", t) and name != "ModInitializer":
                assert ns in heads, f"{n}: {name} needs using {ns}"
        # PowerCmd.Apply<T>(PlayerChoiceContext, target(s), decimal, Creature?, CardModel?)
        for m in re.finditer(r"PowerCmd\.Apply<[^>]+>\(([^,]+),", t):
            assert "ontext" in m.group(1), (n, m.group(0))
        # game/own content by name is fully qualified
        for m in re.finditer(r"(?:AddCurseToDeck|Relic|Apply)<([^>]+)>", t):
            assert m.group(1).startswith("global::"), (n, m.group(0))
    me = next(t for n, t in files.items() if n.endswith("Scripts/ModEntry.cs"))
    assert "using MegaCrit.Sts2.Core.Modding;" in me
    gu = next(t for n, t in files.items() if n.endswith("Scripts/GlobalUsings.cs"))
    assert "MegaCrit" not in gu and "BaseLib" not in gu
    man = json.loads(z.read("BoshBuildTest/BoshBuildTest.json"))
    assert man["dependencies"] == [{"id": "BaseLib", "min_version": "0.0.0"}], man

    # files an older editor wrote once get upgraded on the next export
    src = TMP / "oldsrc"
    (src / "Scripts").mkdir(parents=True)
    (src / "Scripts" / "GlobalUsings.cs").write_text(baselib.OLD_GLOBAL_USINGS_HEAD + "\nglobal using BaseLib.Abstracts;\n")
    (src / "Scripts" / "ModEntry.cs").write_text("using Godot;\n[ModInitializer(nameof(Initialize))]\npublic partial class ModEntry {}\n")
    from app.models import ModProject
    out = TMP / "oldout"
    baselib.BaseLibWriter().write(ModProject(), TMP / "noassets", out, source_tree=src)
    assert "MegaCrit.Sts2.Core.Modding" in (out / "Scripts" / "ModEntry.cs").read_text()
    assert "global using BaseLib.Abstracts" not in (out / "Scripts" / "GlobalUsings.cs").read_text()


# ------------------------------------------------------------ art regeneration
def test_art_regenerate(monkeypatch=None):
    key, upload = new_project()
    p = ok(c.get(f"/api/projects/{key}"))["project"]
    card = p["cards"][0]
    relic = p["relics"][0]
    ev = p["events"][-1]
    assert card["art_source"] and card["art_source"]["image"] == upload

    up = ok(c.get(f"/api/projects/{key}/uploads"))
    assert upload in up["uploads"] and up["image_api_ready"] is False

    # no image API and no image picked -> tells the user to pick a crop
    r = c.post(f"/api/projects/{key}/cards/{card['id']}/art", json={"mode": "auto"})
    assert r.status_code == 400 and "裁切" in r.json()["detail"]
    r = c.post(f"/api/projects/{key}/cards/{card['id']}/art", json={"mode": "generate"})
    assert r.status_code == 400

    # crop
    res = ok(c.post(f"/api/projects/{key}/cards/{card['id']}/art",
                    json={"mode": "crop", "image": upload, "crop": [0.1, 0.1, 0.6, 0.48]}))
    assert res["previous"] == card["art"] and res["asset"] != card["art"]
    im = Image.open(TMP / "data" / "projects" / key / "assets" / res["asset"])
    assert im.size == (320, 182), im.size
    c2 = next(x for x in res["project"]["cards"] if x["id"] == card["id"])
    assert c2["art"] == res["asset"] and c2["art_source"]["crop"] == [0.1, 0.1, 0.6, 0.48]
    # undo
    res2 = ok(c.post(f"/api/projects/{key}/cards/{card['id']}/art", json={"mode": "asset", "image": res["previous"]}))
    assert next(x for x in res2["project"]["cards"] if x["id"] == card["id"])["art"] == card["art"]
    # bad input
    assert c.post(f"/api/projects/{key}/cards/{card['id']}/art", json={"mode": "crop", "image": "../x.png"}).status_code == 400
    assert c.post(f"/api/projects/{key}/cards/{card['id']}/art", json={"mode": "crop", "image": upload, "crop": [0.5, 0.5, 0.5, 0.5]}).status_code == 400
    assert c.post(f"/api/projects/{key}/cards/NOPE/art", json={"mode": "crop", "image": upload}).status_code == 404
    # event portrait + relic icon, whole image
    ok(c.post(f"/api/projects/{key}/events/{ev['id']}/art", json={"mode": "crop", "image": upload}))
    ok(c.post(f"/api/projects/{key}/relics/{relic['id']}/art", json={"mode": "auto", "image": upload, "crop": [0, 0, 0.5, 0.5]}))

    # with an image API: prompt is saved and used
    from app.ai import art as art_mod
    calls = []

    async def fake_gen(prompt, size="1024x1024"):
        calls.append((prompt, size))
        return png(300, 300)
    old_gen, old_ready = art_mod.generate_image, art_mod.image_api_ready
    art_mod.generate_image, art_mod.image_api_ready = fake_gen, (lambda: True)
    try:
        res = ok(c.post(f"/api/projects/{key}/relics/{relic['id']}/art", json={"mode": "auto", "prompt": "a cracked blue gem"}))
    finally:
        art_mod.generate_image, art_mod.image_api_ready = old_gen, old_ready
    assert res["mode"] == "generate" and res["art_prompt"] == "a cracked blue gem"
    assert calls and "a cracked blue gem" in calls[0][0] and calls[0][1] == "1024x1024"
    r2 = next(x for x in res["project"]["relics"] if x["id"] == relic["id"])
    assert r2["icon"] == res["asset"] and r2["art_prompt"] == "a cracked blue gem"

    # export still produces the relic icons from the new image
    z = zipfile.ZipFile(io.BytesIO(c.post(f"/api/projects/{key}/export").content))
    assert any(n.endswith("_big.png") for n in z.namelist())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("ALL OK")
