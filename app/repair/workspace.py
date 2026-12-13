"""Repair someone else's mod that a game update broke.

A mod we didn't write is just <id>.json + <id>.dll + <id>.pck. The flow:

1. scan_mods(): list mods in <game>/mods and in the Steam Workshop folders.
2. import: copy the whole mod folder to data/repair/<id>/original (the backup),
   decompile the dll with ilspycmd into data/repair/<id>/src, and write our own
   csproj that references the *current* sts2.dll / GodotSharp / BaseLib.
3. build: dotnet build -> compiler errors show exactly what no longer fits.
4. fix (by hand in the GUI or AI-proposed edits the user approves), build again.
5. install: original folder with only the dll swapped, into <game>/mods/<id>/.
   The pck is reused unchanged. For a Workshop mod this is a *new local copy*:
   the game disables the Workshop copy when the same id is in the mods folder,
   and the Workshop files are never touched. Nothing is uploaded anywhere.
6. restore: remove the local copy (Workshop mods) or put the backup back.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

from ..build import runner as brunner
from ..build.detect import Host, workshop_dirs
from . import metadata

MARKER = ".sts2edit-repair.txt"          # not .json: the game reads *.json as manifests
ILSPY_VERSION = "9.1.0.7988"             # targets net8.0; runs on newer runtimes via roll-forward
FRAMEWORK_PREFIXES = ("System", "Microsoft.", "mscorlib", "netstandard", "WindowsBase")
IMPORT_STEPS = [("copy", "備份原始模組"), ("decompile", "反編譯 DLL（ilspycmd）"), ("project", "建立編譯專案")]
BUILD_STEPS = [("compile", "對目前的遊戲編譯（dotnet build）"), ("install", "安裝修好的版本到 mods 資料夾")]
TOOL_STEPS = [("tool", "安裝反編譯工具 ilspycmd")]
NO_WARN = "CS0108;CS0114;CS0162;CS0168;CS0169;CS0219;CS0414;CS0618;CS0649;CS1998;CS8500;CS8981;CS0612;CS0672"


class RepairError(RuntimeError):
    pass


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_id(s: str) -> str:
    s = re.sub(r"[^\w.\-]", "_", s.strip())[:80]
    if not s or s in (".", ".."):
        raise RepairError("模組 id 不合法")
    return s


def root(data_dir: Path) -> Path:
    p = data_dir / "repair"
    p.mkdir(parents=True, exist_ok=True)
    return p


def ws_dir(data_dir: Path, wid: str) -> Path:
    return root(data_dir) / safe_id(wid)


# ------------------------------------------------------------------ scan

def read_manifest(p: Path) -> Optional[dict]:
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"].strip():
        return d
    return None


def dep_ids(man: dict) -> list[str]:
    out = []
    for d in man.get("dependencies") or []:
        if isinstance(d, str):
            out.append(d)
        elif isinstance(d, dict) and d.get("id"):
            out.append(str(d["id"]))
    return out


def _mod_folders(base: Path, depth: int):
    """Yield (folder, manifest path, manifest) for every mod under base."""
    if depth < 0 or not base.is_dir():
        return
    try:
        kids = sorted(base.iterdir())
    except OSError:
        return
    found = False
    for j in kids:
        if j.is_file() and j.suffix.lower() == ".json":
            m = read_manifest(j)
            if m:
                found = True
                yield base, j, m
    if found:
        return
    for d in kids:
        if d.is_dir() and not d.name.startswith("."):
            yield from _mod_folders(d, depth - 1)


def main_dll(folder: Path, man: dict) -> Optional[Path]:
    mid = man["id"]
    p = folder / f"{mid}.dll"
    if p.exists():
        return p
    dlls = [d for d in folder.glob("*.dll") if metadata.is_managed(d)]
    for d in dlls:
        if d.stem.lower() == mid.lower():
            return d
    return dlls[0] if len(dlls) == 1 else (dlls[0] if dlls else None)


def root_namespaces(dll: Path) -> list[str]:
    a = metadata.load(dll)
    if not a:
        return []
    out: set[str] = set()
    for t in a.types:
        if t.namespace and not t.namespace.startswith(("System", "Microsoft", "<")):
            parts = t.namespace.split(".")
            out.add(parts[0])
            if len(parts) > 1:
                out.add(".".join(parts[:2]))
    return sorted(out)


def assembly_refs(dll: Path) -> list[str]:
    a = metadata.load(dll)
    if not a or not a.md.AssemblyRef:
        return []
    return [metadata._s(r.Name) for r in a.md.AssemblyRef.rows]


def _shipped_hashes(folder: Path) -> dict[str, str]:
    """sha256 of the files a fixed copy can differ in: top-level dlls and pcks."""
    return {f.name: sha256(f) for f in sorted(folder.iterdir())
            if f.is_file() and f.suffix.lower() in (".dll", ".pck")}


def is_ours(folder: Path, ws: Optional[Path] = None) -> Optional[bool]:
    """Is this folder still the copy the editor installed? False when its marker
    file is left over but someone pasted another version over it (e.g. the
    author's own fix). None when an old marker gives nothing to check against."""
    mk = folder / MARKER
    if not mk.is_file():
        return False
    try:
        info = json.loads(mk.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        inst = info.get("installed")
        if isinstance(inst, dict) and inst:
            return all((folder / n).is_file() and sha256(folder / n) == h for n, h in inst.items())
        # markers written before 2026-12-13 recorded no hashes: compare the dll
        found = next(_mod_folders(folder, 0), None)
        dll = main_dll(folder, found[2]) if found else None
        if not dll:
            return None
        cur = sha256(dll)
        if info.get("original_sha256") and cur == info["original_sha256"]:
            return False   # that is the unfixed original, not ours
        if ws:
            try:
                st = load_state(ws)
            except (KeyError, OSError, ValueError):
                st = {}
            built = ws / "out" / st.get("dll_name", "") if st.get("dll_name") else None
            if built and built.is_file():
                return sha256(built) == cur
    except OSError:
        return None
    return None


def scan_mods(env: dict, data_dir: Path, h: Optional[Host] = None, with_namespaces: bool = True) -> list[dict]:
    h = h or Host()
    mods_dir = Path(env["mods_dir"]) if env.get("mods_dir") else None
    game = Path(env["game_dir"]) if env.get("game_dir") else None
    places: list[tuple[Path, str]] = []
    if mods_dir:
        places.append((mods_dir, "local"))
    for w in workshop_dirs(game, h):
        places.append((w, "workshop"))
    out = []
    for base, source in places:
        if not base.is_dir():
            continue
        for folder, man_path, man in _mod_folders(base, 4):
            dll = main_dll(folder, man)
            pck = folder / f"{man['id']}.pck"
            r = {
                "id": man["id"], "name": str(man.get("name") or man["id"]), "version": str(man.get("version", "")),
                "author": str(man.get("author", "")), "source": source, "path": str(folder),
                "manifest": str(man_path), "dll": str(dll) if dll else "", "pck": str(pck) if pck.exists() else "",
                "dependencies": dep_ids(man), "assembly": dll.stem if dll else "",
                "workshop_item": "", "repaired": False, "workspace": ws_dir(data_dir, man["id"]).joinpath("state.json").exists(),
            }
            if source == "workshop":
                try:
                    r["workshop_item"] = folder.relative_to(base).parts[0]
                except (ValueError, IndexError):
                    pass
            mk = folder / MARKER
            if mk.exists():
                try:
                    r["repair_info"] = json.loads(mk.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
                if is_ours(folder, ws_dir(data_dir, man["id"])) is False:
                    r["replaced"] = True   # leftover marker; another version was pasted over our copy
                else:
                    r["repaired"] = True
            if with_namespaces and dll:
                r["namespaces"] = root_namespaces(dll)
            out.append(r)
    # Same id in the mods folder and the Workshop: the game loads the local one.
    local_ids = {m["id"] for m in out if m["source"] == "local"}
    for m in out:
        m["active"] = not (m["source"] == "workshop" and m["id"] in local_ids)
        if m["source"] == "workshop" and not m["active"]:
            m["note"] = "mods 資料夾有同 id 的副本，遊戲會用那份"
        if m.get("replaced"):
            m["note"] = "這個資料夾已經換成別的版本，不是編輯器裝的那份"
    # Workshop author updated the mod after we fixed it?
    by_ws = {m["id"]: m for m in out if m["source"] == "workshop"}
    for m in out:
        info = m.get("repair_info") or {}
        if m["repaired"] and info.get("source") == "workshop" and m["id"] in by_ws:
            w = by_ws[m["id"]]
            if w.get("dll") and info.get("original_sha256"):
                try:
                    if sha256(Path(w["dll"])) != info["original_sha256"]:
                        m["upstream_changed"] = True
                        m["note"] = "原作者在創意工坊更新了這個模組；你的修正版還在蓋過它，可以先還原試試新版"
                except OSError:
                    pass
    return out


def find_mod(mods: list[dict], mod_id: str = "", path: str = "") -> Optional[dict]:
    if path:
        for m in mods:
            if os.path.normcase(os.path.abspath(m["path"])) == os.path.normcase(os.path.abspath(path)):
                return m
    # the copy the game loads, unless it is our own fixed copy; then the Workshop original
    for m in mods:
        if m["id"] == mod_id and m.get("active", True) and not m.get("repaired"):
            return m
    for pref in ("workshop", "local"):
        for m in mods:
            if m["id"] == mod_id and m["source"] == pref and not m.get("repaired"):
                return m
    for m in mods:
        if m["id"] == mod_id:
            return m
    return None


def installed_now(d: Path, st: dict, mods: list[dict]) -> dict:
    """What the game loads now for this mod id, compared with this workspace:
    ours (the fixed copy we installed), original (the copy we decompiled),
    other (a different version, e.g. the author's update), none."""
    act = next((m for m in mods if m["id"] == st.get("mod", {}).get("id") and m.get("active", True)), None)
    if not act:
        return {"state": "none"}
    out = {k: act.get(k, "") for k in ("name", "version", "source", "path")}
    if act.get("repaired"):
        out["state"] = "ours"
        return out
    try:
        if st.get("dll_name") and act.get("dll"):
            same = sha256(Path(act["dll"])) == st.get("original_sha256")
        elif act.get("pck"):
            ref = d / "original" / Path(act["pck"]).name
            same = ref.is_file() and sha256(ref) == sha256(Path(act["pck"]))
        else:
            same = False
    except OSError:
        same = False
    out["state"] = "original" if same else "other"
    return out


def mod_from_folder(folder: Path) -> dict:
    """A mod folder the user picked by hand (not under mods/ or the Workshop)."""
    for f, mp, man in _mod_folders(folder, 1):
        dll = main_dll(f, man)
        return {"id": man["id"], "name": str(man.get("name") or man["id"]), "version": str(man.get("version", "")),
                "author": str(man.get("author", "")), "source": "folder", "path": str(f), "manifest": str(mp),
                "dll": str(dll) if dll else "", "dependencies": dep_ids(man), "assembly": dll.stem if dll else "",
                "workshop_item": "", "repaired": False}
    raise RepairError("這個資料夾裡沒有模組的 json 清單檔")


# ---------------------------------------------------------------- tools

def ilspy_candidates(data_dir: Path, h: Optional[Host] = None) -> list[str]:
    h = h or Host()
    exe = "ilspycmd.exe" if h.win else "ilspycmd"
    out = []
    if h.environ.get("STS2_ILSPYCMD"):
        out.append(h.environ["STS2_ILSPYCMD"])
    out.append(str(data_dir / "tools" / exe))
    out.append(str(h.home / ".dotnet" / "tools" / exe))
    w = h.which("ilspycmd")
    if w:
        out.append(w)
    return out


def find_ilspy(data_dir: Path, h: Optional[Host] = None) -> dict:
    for c in ilspy_candidates(data_dir, h):
        if c and Path(c).is_file():
            return {"ok": True, "path": c, "message": "ilspycmd（反編譯工具）"}
    return {"ok": False, "path": "", "message": "還沒有反編譯工具 ilspycmd。按「安裝反編譯工具」會用 dotnet 下載到編輯器的 data/tools（不會動到系統），需要網路。"}


TOOL_ENV = dict(brunner.DOTNET_ENV, DOTNET_ROLL_FORWARD="Major")


def run_install_tool(job: brunner.BuildJob, dotnet: str, data_dir: Path) -> None:
    try:
        job.step("tool", "running")
        tools = data_dir / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        code = brunner.run_cmd(job, [dotnet, "tool", "install", "ilspycmd", "--version", ILSPY_VERSION,
                                     "--tool-path", str(tools)], tools, TOOL_ENV)
        if code != 0 and not find_ilspy(data_dir)["ok"]:
            raise RepairError("安裝 ilspycmd 失敗，請看輸出記錄（通常是連不上 nuget.org）。")
        job.step("tool", "done")
        job.status = "succeeded"
        job.log("反編譯工具已安裝。")
    except brunner.BuildCancelled:
        job.status, job.failed_step = "cancelled", "tool"
    except Exception as e:  # noqa: BLE001
        job.step("tool", "failed")
        job.status, job.failed_step = "failed", "tool"
        job.errors.append({"step": "tool", "kind": "error", "code": "", "file": "", "line": None, "message": str(e)})
        job.log(f"失敗：{e}")
    finally:
        job.finished = time.time()


# ------------------------------------------------------------ workspace

def load_state(d: Path) -> dict:
    f = d / "state.json"
    if not f.exists():
        raise KeyError(d.name)
    return json.loads(f.read_text(encoding="utf-8"))


def save_state(d: Path, st: dict) -> None:
    tmp = d / "state.json.tmp"
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(d / "state.json")


def list_workspaces(data_dir: Path) -> list[dict]:
    out = []
    for d in sorted(root(data_dir).iterdir()):
        if (d / "state.json").exists():
            try:
                st = load_state(d)
            except (OSError, ValueError, KeyError):
                continue
            out.append({"id": d.name, "mod": st.get("mod", {}), "status": st.get("status", ""),
                        "last_build": {k: st.get("last_build", {}).get(k) for k in ("status", "error_count", "finished")},
                        "installed_to": st.get("installed_to", ""), "updated": st.get("updated", 0)})
    return out


def src_dir(d: Path) -> Path:
    return d / "src"


def safe_rel(d: Path, rel: str) -> Path:
    """A path inside src/ only."""
    rel = rel.replace("\\", "/").lstrip("/")
    p = (src_dir(d) / rel).resolve()
    base = src_dir(d).resolve()
    if p != base and base not in p.parents:
        raise RepairError("路徑不在模組原始碼資料夾裡")
    return p


def list_files(d: Path) -> list[dict]:
    s = src_dir(d)
    pristine = d / "pristine"
    out = []
    if not s.is_dir():
        return out
    for p in sorted(s.rglob("*.cs")):
        rel = p.relative_to(s).as_posix()
        if rel.startswith(("obj/", "bin/")):
            continue
        orig = pristine / rel
        changed = (not orig.exists()) or orig.read_bytes() != p.read_bytes()
        out.append({"path": rel, "size": p.stat().st_size, "changed": changed})
    return out


def resolve_references(mod: dict, env: dict, mods: list[dict]) -> tuple[list[Path], list[str]]:
    """dll paths to reference when recompiling, and names we could not find."""
    dll = Path(mod["dll"])
    data_dir = Path(env["data_dir"]) if env.get("data_dir") else None
    folder = Path(mod["path"])
    refs: list[Path] = []
    missing: list[str] = []
    names = assembly_refs(dll)
    for name in names:
        if name.startswith(FRAMEWORK_PREFIXES) or name == dll.stem:
            continue
        cands: list[Path] = []
        if data_dir:
            cands.append(data_dir / f"{name}.dll")
        cands.append(folder / f"{name}.dll")
        others = sorted(mods, key=lambda m: (m["source"] != "local", not m.get("active", True)))
        for m in others:
            if m["path"] == mod["path"]:
                continue
            cands.append(Path(m["path"]) / f"{name}.dll")
        hit = next((c for c in cands if c.is_file()), None)
        if hit:
            refs.append(hit)
        else:
            missing.append(name)
    return refs, missing


def target_framework(ilspy_csproj_text: str, sdk_major: int) -> str:
    m = re.search(r"<TargetFramework>\s*([^<\s]+)\s*</TargetFramework>", ilspy_csproj_text or "")
    tf = m.group(1) if m else ""
    mm = re.match(r"(?:netcoreapp|net)(\d+)\.(\d+)$", tf)
    if mm and int(mm.group(1)) >= 5:
        major = int(mm.group(1))
        if sdk_major and major > sdk_major:
            major = sdk_major
        return f"net{major}.0"
    return f"net{sdk_major or 9}.0"


def extra_items(ilspy_csproj_text: str) -> str:
    """EmbeddedResource / None items ilspy wrote (resources inside the dll)."""
    blocks = re.findall(r"(<(EmbeddedResource|None)\s[^>]*?(?:/>|>.*?</\2>))", ilspy_csproj_text or "", re.S)
    return "\n    ".join(b[0] for b in blocks)


def write_csproj(d: Path, asm: str, tf: str, refs: list[Path], extra: str = "") -> Path:
    s = src_dir(d)
    info = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in s.rglob("AssemblyInfo.cs"))
    gen_tf = "false" if "TargetFramework(" in info else "true"
    ref_xml = "\n    ".join(
        f'<Reference Include="{escape(p.stem)}"><HintPath>{escape(str(p))}</HintPath><Private>false</Private></Reference>'
        for p in refs)
    text = f"""<Project Sdk="Microsoft.NET.Sdk">
  <!-- Written by StS2 Event Editor (mod repair). Rewritten on every build. -->
  <PropertyGroup>
    <TargetFramework>{tf}</TargetFramework>
    <AssemblyName>{escape(asm)}</AssemblyName>
    <RootNamespace></RootNamespace>
    <LangVersion>latest</LangVersion>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
    <Nullable>disable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <GenerateAssemblyInfo>false</GenerateAssemblyInfo>
    <GenerateTargetFrameworkAttribute>{gen_tf}</GenerateTargetFrameworkAttribute>
    <AppendTargetFrameworkToOutputPath>false</AppendTargetFrameworkToOutputPath>
    <CopyLocalLockFileAssemblies>false</CopyLocalLockFileAssemblies>
    <EnableDefaultEmbeddedResourceItems>false</EnableDefaultEmbeddedResourceItems>
    <EnableDefaultNoneItems>false</EnableDefaultNoneItems>
    <NoWarn>$(NoWarn);{NO_WARN}</NoWarn>
  </PropertyGroup>
  <ItemGroup>
    {ref_xml}
  </ItemGroup>
  <ItemGroup>
    {extra}
  </ItemGroup>
</Project>
"""
    for old in s.glob("*.csproj"):
        if old.name != f"{asm}.csproj":
            old.unlink()
    p = s / f"{asm}.csproj"
    p.write_text(text, encoding="utf-8")
    return p


def sdk_major(dotnet: str) -> int:
    from ..build.detect import Host as _H, dotnet_sdks
    try:
        vs = dotnet_sdks(_H(), dotnet)
    except Exception:  # noqa: BLE001
        return 0
    best = 0
    for v in vs:
        m = re.match(r"(\d+)\.", v)
        if m:
            best = max(best, int(m.group(1)))
    return best


def copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(MARKER))


# Decompiler artifacts that never compile. Each pattern only matches text that is
# not valid C#, so running them again (also on hand-edited files) is safe.
_RESERVED_ATTRS = ("RefSafetyRules|Embedded|NullablePublicOnly|Nullable|NullableContext|IsReadOnly|IsByRefLike|"
                   "IsUnmanaged|ScopedRef|CompilerFeatureRequired|RequiredMember|ParamCollection|"
                   "IsExternalInit|ExtensionMarker")
# a whole line holding only such an attribute, e.g. "[module: RefSafetyRules(11)]" or "[Nullable(0)]"
_RESERVED = re.compile(r"^[ \t]*\[(?:(?:module|assembly|return|param):\s*)?(?:global::)?(?:System\.Runtime\.CompilerServices\.)?"
                       r"(?:" + _RESERVED_ATTRS + r")(?:Attribute)?(?:\([^()\]\n]*\))?\][ \t]*\r?\n", re.M)
_TYPE = r"(?:global::)?[A-Za-z_][\w.]*(?:<[^()\n;{}]*?>)?(?:\[\])*\??"
_REFX = r"(?:this|[A-Za-z_@][\w@]*)(?:\.[A-Za-z_@][\w@]*|\[[^\[\]\n]*\])*"
# "(KeyValuePair<A, B>)(ref item)" -> "item": ILSpy's way of taking a ref local's value.
# Not preceded by a name, ">" or "]" so method calls "Foo(x)(ref y)" are left alone.
_REF_CAST = re.compile(r"(?<![\w>\]\)])\(\s*" + _TYPE + r"\s*\)\s*\(\s*ref\s+(" + _REFX + r")\s*\)")
# "(ref item).Key" -> "(item).Key"; "Foo(ref item)" (a real ref argument) is untouched.
_REF_PAREN = re.compile(r"(?<![\w>\]\)\s])(\s*)\(\s*ref\s+(" + _REFX + r")\s*\)(?=\s*[.\[;,)])")


def clean_source(text: str) -> tuple[str, list[str]]:
    """Fix decompiler artifacts in one file. Returns (new text, what was fixed)."""
    what = []
    new, n = _RESERVED.subn("", text)
    if n:
        what.append(f"{n} 個編譯器保留屬性")
    new, n = _REF_CAST.subn(r"\1", new)
    if n:
        what.append(f"{n} 個 (型別)(ref x) 寫法")
    new, n = _REF_PAREN.subn(r"\1(\2)", new)
    if n:
        what.append(f"{n} 個 (ref x) 寫法")
    return new, what


def clean_decompiled(root: Path) -> list[str]:
    """Run clean_source on every .cs file. Returns "file: what" lines for the files touched."""
    touched = []
    for f in sorted(root.rglob("*.cs")):
        rel = f.relative_to(root).as_posix()
        if rel.startswith(("obj/", "bin/")):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        new, what = clean_source(text)
        if new != text:
            f.write_text(new, encoding="utf-8")
            touched.append(f"{rel}（{'、'.join(what)}）")
    return touched


STATE_KEYS = ("id", "name", "version", "author", "source", "path", "manifest", "dll", "pck", "dependencies",
              "assembly", "workshop_item", "namespaces")


def _carry_over(d: Path, st: dict, job: brunner.BuildJob) -> None:
    """Keep what a re-import must not forget: an installed copy, replaced pictures."""
    try:
        prev = load_state(d)
    except (KeyError, ValueError):
        prev = {}
    if prev.get("installed_to") and Path(prev["installed_to"]).exists() and is_ours(Path(prev["installed_to"]), d) is not False:
        st["installed_to"] = prev["installed_to"]   # a fixed copy from before is still in the game
        job.log("注意：之前修好的版本還裝在遊戲裡，重新安裝會換掉它，或按「還原原版」移除。")
    if prev.get("art"):
        st["art"] = prev["art"]
        job.log(f"保留之前換過的 {len(prev['art'])} 張圖。")
    if prev.get("text"):
        st["text"] = prev["text"]
        job.log(f"保留之前改過的 {sum(len(v) for v in prev['text'].values())} 段文字。")


def _import_art_only(job: brunner.BuildJob, d: Path, mod: dict) -> None:
    """A mod with no dll (only a pck): nothing to decompile, pictures can still be replaced."""
    for key in ("decompile", "project"):
        job.step(key, "skipped")
    src_dir(d).mkdir(exist_ok=True)
    st = {"id": d.name, "mod": {k: mod.get(k) for k in STATE_KEYS}, "dll_name": "", "original_sha256": "",
          "code": False, "references": [], "missing_references": [], "created": time.time(), "updated": time.time(),
          "status": "imported", "history": [], "last_build": {}, "installed_to": ""}
    _carry_over(d, st, job)
    save_state(d, st)
    job.log("這個模組沒有 dll，只有資源；可以換圖，沒有程式可以改。")
    job.status = "succeeded"
    job.result = {"workspace": d.name}
    job.finished = time.time()


def run_import(job: brunner.BuildJob, d: Path, mod: dict, env: dict, mods: list[dict],
               ilspy: str, dotnet: str) -> None:
    cur = "copy"
    try:
        d.mkdir(parents=True, exist_ok=True)
        job.step(cur, "running")
        copy_tree(Path(mod["path"]), d / "original")
        job.log(f"原始模組備份在：{d / 'original'}")
        job.step(cur, "done")
        if not mod.get("dll"):
            _import_art_only(job, d, mod)
            return
        dll_name = Path(mod["dll"]).name
        orig_dll = d / "original" / dll_name

        cur = "decompile"
        job.step(cur, "running")
        refs, missing = resolve_references(mod, env, mods)
        for m in missing:
            job.notes.append(f"找不到這個模組引用的 {m}.dll；如果編譯時說找不到它，請先安裝它依賴的模組。")
        tmp = d / "decompiled.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        rdirs = list(dict.fromkeys(str(p.parent) for p in refs))
        cmd = [ilspy, "-p", "-o", str(tmp), "--disable-updatecheck"]
        for r in rdirs:
            cmd += ["-r", r]
        cmd.append(str(orig_dll))
        code = brunner.run_cmd(job, cmd, d, TOOL_ENV)
        if code != 0 or not any(tmp.rglob("*.cs")):
            raise RepairError("反編譯失敗，請看輸出記錄。")
        ilspy_csproj = next(iter(tmp.glob("*.csproj")), None)
        ilspy_text = ilspy_csproj.read_text(encoding="utf-8", errors="replace") if ilspy_csproj else ""
        if ilspy_csproj:
            ilspy_csproj.rename(tmp / "ilspy-original.csproj.txt")
        for line in clean_decompiled(tmp):
            job.log("自動修正反編譯瑕疵：" + line)
        if (d / "src").is_dir() and (d / "pristine").is_dir() and code_changed(d):
            keep = d / "old-src" / time.strftime("%Y%m%d-%H%M%S")
            shutil.copytree(d / "src", keep, ignore=shutil.ignore_patterns("obj", "bin"))
            job.log(f"之前改過的程式碼另存在 {keep}")
        for sub in ("src", "pristine"):
            if (d / sub).exists():
                shutil.rmtree(d / sub)
        shutil.copytree(tmp, d / "pristine")
        tmp.rename(d / "src")
        n = len(list((d / "src").rglob("*.cs")))
        job.log(f"反編譯出 {n} 個 .cs 檔")
        job.step(cur, "done")

        cur = "project"
        job.step(cur, "running")
        tf = target_framework(ilspy_text, sdk_major(dotnet))
        write_csproj(d, Path(mod["dll"]).stem, tf, refs, extra_items(ilspy_text))
        st = {
            "id": d.name, "mod": {k: mod.get(k) for k in STATE_KEYS}, "code": True,
            "dll_name": dll_name, "original_sha256": sha256(orig_dll), "target_framework": tf,
            "ilspy_csproj": ilspy_text, "references": [str(p) for p in refs], "missing_references": missing,
            "created": time.time(), "updated": time.time(), "status": "imported", "history": [],
            "last_build": {}, "installed_to": "",
        }
        _carry_over(d, st, job)
        save_state(d, st)
        job.log(f"編譯專案：{tf}，引用 {len(refs)} 個 dll")
        job.step(cur, "done")
        job.status = "succeeded"
        job.result = {"workspace": d.name}
    except brunner.BuildCancelled:
        job.step(cur, "failed")
        job.status, job.failed_step = "cancelled", cur
    except Exception as e:  # noqa: BLE001
        job.step(cur, "failed")
        job.status, job.failed_step = "failed", cur
        job.errors.append({"step": cur, "kind": "error", "code": "", "file": "", "line": None, "message": str(e)})
        job.log(f"失敗：{e}")
    finally:
        job.finished = time.time()


# ----------------------------------------------------------------- build

def installed_dst(st: dict, env: dict) -> Path:
    mod = st["mod"]
    mods_dir = Path(env["mods_dir"])
    if mod.get("source") == "local":
        return Path(mod["path"])
    return mods_dir / safe_id(mod["id"])


def run_build(job: brunner.BuildJob, d: Path, env: dict, mods: list[dict], dotnet: str, install: bool) -> None:
    cur = "compile"
    st = load_state(d)
    try:
        job.step(cur, "running")
        mod = st["mod"]
        asm = Path(mod["dll"]).stem if mod.get("dll") else Path(st["dll_name"]).stem
        # references are re-resolved every time: the game may have updated again
        refs, missing = resolve_references(dict(mod, dll=str(d / "original" / st["dll_name"]), path=mod["path"]),
                                           env, mods)
        write_csproj(d, asm, st.get("target_framework") or "net9.0", refs, extra_items(st.get("ilspy_csproj", "")))
        st["references"], st["missing_references"] = [str(p) for p in refs], missing
        out = d / "out"
        if out.exists():
            shutil.rmtree(out)
        s = src_dir(d)
        for line in clean_decompiled(s):   # also fixes workspaces imported by an older version
            job.log("自動修正反編譯瑕疵：" + line)
        t0 = time.time()
        parser = brunner.MsbuildParser(job, s)
        code = brunner.run_cmd(job, [dotnet, "build", f"{asm}.csproj", "-c", "Release", "-nologo",
                                     "-nodeReuse:false", "-o", str(out)], s, brunner.DOTNET_ENV, parser)
        errs = [e for e in job.errors if e.get("step") == "dotnet"]
        for e in errs:
            e["step"] = "compile"
        for w in job.warnings:
            if w.get("step") == "dotnet":
                w["step"] = "compile"
        built = out / f"{asm}.dll"
        if code != 0 or errs or not built.exists():
            brunner.diagnose(job, env.get("data_dir", ""))
            raise RepairError(f"編譯失敗，{len(errs)} 個錯誤。" if errs else "編譯失敗，請看輸出記錄。")
        job.log(f"DLL：{built}")
        job.step(cur, "done")

        cur = "install"
        if not install:
            job.step(cur, "skipped")
        else:
            job.step(cur, "running")
            dst = installed_dst(st, env)
            new_pck = _art_pck(d, st, job)
            install_copy(d, st, built, dst, job, new_pck)
            st["installed_to"] = str(dst)
            job.installed_to = str(dst)
            job.step(cur, "done")
        job.status = "succeeded"
        job.log("完成。" + (f"已安裝到 {job.installed_to}，重新啟動遊戲就會載入。" if job.installed_to else ""))
    except brunner.BuildCancelled:
        job.step(cur, "failed")
        job.status, job.failed_step = "cancelled", cur
    except Exception as e:  # noqa: BLE001
        job.step(cur, "failed")
        job.status, job.failed_step = "failed", cur
        if cur != "compile" or not any(e2.get("step") == "compile" for e2 in job.errors):
            job.errors.append({"step": cur, "kind": "error", "code": "", "file": "", "line": None, "message": str(e)})
        job.log(f"失敗：{e}")
    finally:
        job.finished = time.time()
        st["last_build"] = {"status": job.status, "error_count": len(job.errors), "finished": job.finished,
                            "errors": job.errors[:200], "diagnosis": job.diagnosis, "job": job.id}
        st["status"] = "installed" if job.installed_to else ("built" if job.status == "succeeded" else "broken")
        st["updated"] = time.time()
        save_state(d, st)


def _art_pck(d: Path, st: dict, job) -> Optional[Path]:
    from . import art   # late import: art imports this module
    try:
        p = art.build_pck(d, st)
    except (art.ArtError, ValueError) as e:
        raise RepairError(f"重新打包 pck 失敗：{e}") from e
    if p:
        job.log(f"重新打包 pck：{art.summary(st)}")
    return p


def code_changed(d: Path) -> bool:
    return any(f["changed"] for f in list_files(d))


def fresh_build(d: Path, st: dict) -> Optional[Path]:
    """The dll of the last successful build, if it is newer than every source edit."""
    if (st.get("last_build") or {}).get("status") != "succeeded" or not st.get("dll_name"):
        return None
    dll = d / "out" / st["dll_name"]
    if not dll.is_file():
        dll = d / "out" / (Path(st["dll_name"]).stem + ".dll")
    if not dll.is_file():
        return None
    s = src_dir(d)
    newest = max((p.stat().st_mtime for p in s.rglob("*.cs") if not p.relative_to(s).as_posix().startswith(("obj/", "bin/"))),
                 default=0)
    return dll if dll.stat().st_mtime >= newest else None


class _Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def log(self, line: str) -> None:
        self.lines.append(line)


def install_art(d: Path, env: dict) -> dict:
    """Install the mod with only its pictures changed (no compile needed),
    or with the last compiled dll if the code was edited and built since."""
    st = load_state(d)
    built = None
    if st.get("code", True) and st.get("dll_name") and code_changed(d):
        built = fresh_build(d, st)
        if not built:
            raise RepairError("程式碼也改過，但還沒編譯成功。請按「編譯並安裝到遊戲」，新的圖和文字會一起裝上。")
    log = _Log()
    new_pck = _art_pck(d, st, log)
    if not new_pck and not built:
        raise RepairError("沒有換過圖或文字，也沒有改過程式，不需要安裝。")
    dst = installed_dst(st, env)
    install_copy(d, st, built, dst, log, new_pck)
    st["installed_to"] = str(dst)
    st["status"] = "installed"
    st["updated"] = time.time()
    save_state(d, st)
    return {"installed_to": str(dst), "log": log.lines,
            "message": f"已安裝到 {dst}。重新啟動殺戮尖塔2就會載入。"}


def install_copy(d: Path, st: dict, built: Optional[Path], dst: Path, job, new_pck: Optional[Path] = None) -> None:
    """original folder + new dll and/or new pck -> dst. Backs up whatever is at dst first."""
    mod = st["mod"]
    foreign = dst.exists() and is_ours(dst, d) is False
    if mod.get("source") == "workshop" and foreign:
        # someone else's local copy with the same id: keep it safe
        bk = d / "backups" / time.strftime("%Y%m%d-%H%M%S")
        shutil.copytree(dst, bk)
        job.log(f"mods 資料夾原本就有 {dst.name}，已備份到 {bk}")
    elif mod.get("source") == "local" and foreign:
        if (dst / MARKER).exists():   # another version was pasted over our copy
            bk = d / "backups" / time.strftime("%Y%m%d-%H%M%S")
            shutil.copytree(dst, bk)
            job.log(f"{dst} 已經換成別的版本，先備份到 {bk}")
        else:
            job.log(f"原始檔的備份在 {d / 'original'}")
    tmp = dst.parent / f".{dst.name}.repair-tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(d / "original", tmp, ignore=shutil.ignore_patterns(MARKER))
    if built:
        shutil.copy2(built, tmp / st["dll_name"])
    if new_pck:
        shutil.copy2(new_pck, tmp / new_pck.name)
    (tmp / MARKER).write_text(json.dumps({
        "tool": "StS2 Event Editor mod repair", "source": mod.get("source"), "original_path": mod.get("path"),
        "workshop_item": mod.get("workshop_item", ""), "original_sha256": st.get("original_sha256", ""),
        "fixed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "changed": [x for x, on in (("dll", bool(built)), ("pck", bool(new_pck))) if on],
        "installed": _shipped_hashes(tmp),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        if dst.exists():
            old = dst.parent / f".{dst.name}.repair-old"
            if old.exists():
                shutil.rmtree(old)
            dst.rename(old)
            try:
                tmp.rename(dst)
            except OSError:
                old.rename(dst)
                raise
            shutil.rmtree(old, ignore_errors=True)
        else:
            tmp.rename(dst)
    except PermissionError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RepairError(f"無法寫入 {dst}：檔案可能被遊戲占用。請先關閉殺戮尖塔2再試。（{e}）") from e
    swapped = [x for x in ((st["dll_name"] if built else ""), (new_pck.name if new_pck else "")) if x]
    job.log(f"安裝到 {dst}（其他檔案沿用原版，換了 {'、'.join(swapped)}）")


def restore(d: Path, env: dict) -> dict:
    st = load_state(d)
    dst = Path(st["installed_to"]) if st.get("installed_to") else installed_dst(st, env)
    mod = st["mod"]
    if not dst.exists():
        msg = "mods 資料夾裡沒有修正版，不用還原。"
    elif not (dst / MARKER).exists():
        raise RepairError(f"{dst} 不是這個編輯器裝的修正版，不會動它。")
    elif is_ours(dst, d) is False:
        st["installed_to"] = ""
        st["status"] = "imported"
        save_state(d, st)
        raise RepairError(f"{dst} 已經換成別的版本（不是編輯器裝的那份，可能是你放回去的作者版本），不會動它。")
    elif mod.get("source") == "workshop":
        shutil.rmtree(dst)
        msg = f"已移除 {dst}。遊戲會改回載入創意工坊的原版。"
    else:
        shutil.rmtree(dst)
        shutil.copytree(d / "original", dst)
        msg = f"已把原版放回 {dst}。"
    st["installed_to"] = ""
    st["status"] = "restored"
    st["updated"] = time.time()
    save_state(d, st)
    return {"message": msg}


# --------------------------------------------------------------- editing

def read_file(d: Path, rel: str) -> str:
    p = safe_rel(d, rel)
    if not p.is_file():
        raise RepairError(f"沒有這個檔案：{rel}")
    return p.read_text(encoding="utf-8-sig", errors="replace")


def write_files(d: Path, changes: dict[str, str], source: str, summary: str) -> dict:
    """Save several files at once, keeping the old versions for undo."""
    st = load_state(d)
    n = len(st.get("history", [])) + 1
    hd = d / "history" / str(n)
    entry = {"n": n, "ts": time.time(), "source": source, "summary": summary, "files": []}
    for rel, text in changes.items():
        p = safe_rel(d, rel)
        if p.suffix.lower() != ".cs":
            raise RepairError("只能修改 .cs 檔")
        backup = hd / rel
        backup.parent.mkdir(parents=True, exist_ok=True)
        existed = p.exists()
        if existed:
            shutil.copy2(p, backup)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        entry["files"].append({"path": p.relative_to(src_dir(d)).as_posix(), "existed": existed})
    st.setdefault("history", []).append(entry)
    st["updated"] = time.time()
    save_state(d, st)
    return entry


def undo(d: Path) -> dict:
    st = load_state(d)
    hist = st.get("history", [])
    if not hist:
        raise RepairError("沒有可以復原的修改")
    entry = hist.pop()
    hd = d / "history" / str(entry["n"])
    for f in entry["files"]:
        p = safe_rel(d, f["path"])
        if f["existed"]:
            shutil.copy2(hd / f["path"], p)
        elif p.exists():
            p.unlink()
    shutil.rmtree(hd, ignore_errors=True)
    st["updated"] = time.time()
    save_state(d, st)
    return entry


def reset_file(d: Path, rel: str) -> dict:
    orig = (d / "pristine" / rel.replace("\\", "/").lstrip("/"))
    if not orig.is_file():
        raise RepairError("這個檔案不是反編譯出來的，沒有原版")
    return write_files(d, {rel: orig.read_text(encoding="utf-8-sig", errors="replace")}, "manual", f"還原 {rel}")


def delete_workspace(d: Path) -> None:
    if d.exists():
        shutil.rmtree(d)


# ------------------------------------------------------------- reporting

def report_text(job: brunner.BuildJob, st: Optional[dict] = None) -> str:
    out = ["StS2 Event Editor mod repair report", f"Mod: {job.mod_id}", f"Failed step: {job.failed_step or '-'}"]
    if job.diagnosis:
        out.append("Diagnosis: " + {"reference": "REFERENCE problem (a dll was not found)",
                                    "code": "CODE problem (references resolved)"}.get(job.diagnosis["kind"], ""))
    if job.errors:
        out.append(f"Errors ({len(job.errors)}):")
        for e in job.errors[:60]:
            loc = e.get("file") or ""
            if e.get("line"):
                loc += f":{e['line']}"
            out.append(f"- {loc} {e.get('code', '')}: {e.get('message', '')}".replace("-  ", "- "))
            if e.get("source"):
                out.append(f"    > {e['source']}")
    else:
        out.append("Last output:")
        out += ["    " + l for l in [l for l in job.lines if l and not l.startswith("$ ")][-40:]]
    return "\n".join(out)
