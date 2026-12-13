"""Runs one build: export source -> dotnet build -> Godot import + export-pack
-> copy json/dll/pck into <game>/mods/<id>/. Output is streamed line by line
into a BuildJob that the GUI and the REST API poll."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional
from xml.sax.saxutils import escape

from .detect import decode

KEEP_IN_BUILD_DIR = {".godot", "bin", "obj", "export"}
STEP_TIMEOUT = 20 * 60

STEPS = [
    ("export", "產生模組原始碼"),
    ("check", "檢查遊戲與 BaseLib"),
    ("dotnet", "編譯 DLL（dotnet build）"),
    ("import", "Godot 匯入資源"),
    ("pack", "打包 PCK（Godot export-pack）"),
    ("install", "安裝到遊戲 mods 資料夾"),
]

MSBUILD_RE = re.compile(
    r"^\s*(?P<file>\S.*?)\((?P<line>\d+),(?P<col>\d+)(?:,\d+,\d+)?\):\s*"
    r"(?P<kind>error|warning)\s+(?P<code>[A-Za-z]+\d+)\s*:\s*(?P<msg>.*?)(?:\s+\[[^\]]*\])?\s*$")
GENERIC_RE = re.compile(
    r"^\s*(?:(?P<file>\S.*?)\s*:\s*)?(?P<kind>error|warning)\s+(?P<code>[A-Za-z]+\d+)\s*:\s*"
    r"(?P<msg>.*?)(?:\s+\[[^\]]*\])?\s*$")
GODOT_ERR_RE = re.compile(r"^\s*(?:ERROR|SCRIPT ERROR|USER ERROR):\s*(?P<msg>.+)$")


class BuildCancelled(Exception):
    pass


class BuildJob:
    def __init__(self, key: str, mod_id: str, steps: Optional[list[tuple[str, str]]] = None):
        self.id = uuid.uuid4().hex[:12]
        self.step_labels = dict(steps or STEPS)
        self.kind = "build"
        self.key = key
        self.mod_id = mod_id
        self.status = "running"          # running | succeeded | failed | cancelled
        self.steps = [{"id": s, "label": l, "status": "pending"} for s, l in (steps or STEPS)]
        self.result: dict = {}
        self.report_fn: Optional[Callable[["BuildJob"], str]] = None
        self.lines: list[str] = []
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.notes: list[str] = []
        self.diagnosis: Optional[dict] = None
        self.failed_step = ""
        self.installed_to = ""
        self.build_dir = ""
        self.started = time.time()
        self.finished: Optional[float] = None
        self.proc: Optional[subprocess.Popen] = None
        self.cancel_requested = False
        self.thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ logging
    def log(self, line: str) -> None:
        with self._lock:
            self.lines.append(line.rstrip("\r\n"))
            if len(self.lines) > 20000:
                del self.lines[:5000]

    def step(self, sid: str, status: str) -> None:
        for s in self.steps:
            if s["id"] == sid:
                s["status"] = status
        if status == "running":
            label = self.step_labels.get(sid, sid)
            self.log(f"==> {label}")

    def to_dict(self, since: int = 0) -> dict:
        with self._lock:
            lines = self.lines[since:]
            n = len(self.lines)
        return {
            "id": self.id, "kind": self.kind, "project": self.key, "mod_id": self.mod_id, "result": self.result,
            "status": self.status, "steps": self.steps, "failed_step": self.failed_step,
            "lines": lines, "next": n, "errors": self.errors, "warnings": self.warnings[:50],
            "warning_count": len(self.warnings), "notes": self.notes, "diagnosis": self.diagnosis,
            "installed_to": self.installed_to, "build_dir": self.build_dir,
            "started": self.started, "finished": self.finished,
            "report_text": (self.report_fn or report_text)(self) if self.status in ("failed",) else "",
        }

    def cancel(self) -> None:
        self.cancel_requested = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass


# -------------------------------------------------------------- process

def run_cmd(job: BuildJob, cmd: list[str], cwd: Path, env_extra: dict,
            on_line: Optional[Callable[[str], None]] = None, timeout: float = STEP_TIMEOUT) -> int:
    if job.cancel_requested:
        raise BuildCancelled()
    job.log("$ " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    env = dict(os.environ)
    env.update(env_extra)
    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        job.proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
    except OSError as e:
        job.log(f"無法啟動：{e}")
        return -1
    timer = threading.Timer(timeout, job.cancel)
    timer.start()
    try:
        assert job.proc.stdout
        for raw in iter(job.proc.stdout.readline, b""):
            line = decode(raw).rstrip("\r\n")
            job.log(line)
            if on_line:
                on_line(line)
        code = job.proc.wait()
    finally:
        timer.cancel()
        job.proc = None
    if job.cancel_requested:
        raise BuildCancelled()
    job.log(f"(結束代碼 {code})")
    return code


DOTNET_ENV = {
    "DOTNET_CLI_UI_LANGUAGE": "en",       # English messages: easier to search / report
    "VSLANG": "1033",
    "DOTNET_NOLOGO": "1",
    "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
    "MSBUILDDISABLENODEREUSE": "1",       # no MSBuild nodes left holding files
}


# --------------------------------------------------------------- parsing

def entity_of(rel: str) -> Optional[dict]:
    m = re.match(r"Scripts[\\/](Events|Cards|Relics)[\\/](\w+)\.cs$", rel)
    if not m:
        return None
    return {"kind": {"Events": "event", "Cards": "card", "Relics": "relic"}[m.group(1)], "id": m.group(2)}


def enrich(err: dict, build_dir: Path) -> dict:
    f = err.get("file") or ""
    if not f:
        return err
    p = Path(f)
    if not p.is_absolute():
        p = build_dir / p
    try:
        rel = str(p.resolve().relative_to(build_dir.resolve()))
    except (ValueError, OSError):
        rel = f
    err["file"] = rel.replace("\\", "/")
    ent = entity_of(rel)
    if ent:
        err["entity"] = ent
    ln = err.get("line")
    if ln and p.exists():
        try:
            src = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            text = src[ln - 1] if 0 < ln <= len(src) else ""
            prev = src[ln - 2] if ln >= 2 and ln - 2 < len(src) else ""
            err["source"] = text.strip()
            err["unverified"] = "UNVERIFIED" in text or "UNVERIFIED" in prev
        except OSError:
            pass
    return err


class MsbuildParser:
    def __init__(self, job: BuildJob, build_dir: Path):
        self.job, self.dir, self.seen = job, build_dir, set()

    def __call__(self, line: str) -> None:
        m = MSBUILD_RE.match(line)
        d = None
        if m:
            d = {"file": m["file"], "line": int(m["line"]), "col": int(m["col"]),
                 "kind": m["kind"], "code": m["code"], "message": m["msg"]}
        else:
            m = GENERIC_RE.match(line)
            if m:
                d = {"file": m["file"] or "", "line": None, "col": None,
                     "kind": m["kind"], "code": m["code"], "message": m["msg"]}
        if not d:
            return
        key = (d["file"], d["line"], d["code"], d["message"])
        if key in self.seen:
            return  # MSBuild repeats every error in its summary
        self.seen.add(key)
        d = enrich(d, self.dir)
        d["step"] = "dotnet"
        (self.job.errors if d["kind"] == "error" else self.job.warnings).append(d)


REF_ROOTS = ("MegaCrit", "BaseLib", "HarmonyLib", "Godot")
REF_WHAT = {"sts2": "遊戲的 sts2.dll", "0harmony": "0Harmony.dll", "baselib": "BaseLib 套件",
            "godot": "Godot .NET 套件"}


def diagnose(job: BuildJob, data_dir: str = "") -> None:
    """Split dotnet errors into reference problems (sts2.dll / BaseLib / Harmony not
    found, NuGet restore failed) and code problems, so the report says which."""
    missing: dict[str, str] = {}
    for w in job.warnings:
        if w.get("code") in ("MSB3245", "MSB3243"):
            m = re.search(r'"([^"]+)"', w.get("message", ""))
            name = (m.group(1) if m else w.get("message", "")).split(",")[0].strip()
            missing.setdefault(name.lower(), name)
    restore = False
    for e in job.errors:
        if e.get("step") != "dotnet":
            continue
        code, msg = e.get("code", ""), e.get("message", "")
        root = re.match(r"The type or namespace name '(\w+)'", msg)
        if code.startswith("NU1") or code in ("MSB4236", "MSB4019"):
            e["category"] = "reference"
            restore = restore or code.startswith("NU1")
        elif code in ("CS0246", "CS0234") and root and root.group(1) in REF_ROOTS and (
                e.get("source", "").lstrip().startswith(("using ", "global using")) or code == "CS0234"):
            e["category"] = "reference"
            missing.setdefault(root.group(1).lower(), root.group(1))
        elif code == "CS0006":  # metadata file could not be found
            e["category"] = "reference"
        else:
            e["category"] = "code"
    ref = [e for e in job.errors if e.get("category") == "reference"]
    if missing or ref:
        parts = []
        for k, name in missing.items():
            what = REF_WHAT.get(k.replace("megacrit", "sts2").replace("harmonylib", "0harmony"), name)
            parts.append(what)
        msg = "參考問題（不是程式碼的錯）：編譯器找不到 " + ("、".join(dict.fromkeys(parts)) or "某些參考的組件") + "。"
        if any(k in missing for k in ("sts2", "megacrit", "0harmony", "harmonylib")):
            msg += f" 請在「路徑設定」確認 sts2.dll 的資料夾{('（目前：' + data_dir + '）') if data_dir else ''}。"
        if restore or "baselib" in missing:
            msg += " BaseLib 是從 NuGet 下載的，第一次編譯需要網路；請確認連得上 nuget.org 再按一次。"
        job.diagnosis = {"kind": "reference", "message": msg}
        job.notes.insert(0, msg)
    elif job.errors:
        job.diagnosis = {"kind": "code", "message": "參考都有找到，錯誤在產生的程式碼裡。"}


def godot_parser(job: BuildJob, step: str) -> Callable[[str], None]:
    seen = set()

    def f(line: str) -> None:
        m = GODOT_ERR_RE.match(line)
        if m and m["msg"] not in seen:
            seen.add(m["msg"])
            job.warnings.append({"step": step, "kind": "godot", "code": "", "file": "",
                                 "line": None, "message": m["msg"].strip()})
    return f


def report_text(job: BuildJob) -> str:
    """Plain text the user can paste back to have the generator fixed."""
    out = [f"StS2 Event Editor build report", f"Mod: {job.mod_id}",
           f"Failed step: {job.failed_step or '-'}"]
    if job.diagnosis:
        kind = {"reference": "REFERENCE problem (sts2.dll / BaseLib / Harmony not found)",
                "code": "CODE problem (references resolved)"}[job.diagnosis["kind"]]
        out.append(f"Diagnosis: {kind}")
    if job.errors:
        out.append(f"Errors ({len(job.errors)}):")
        for e in job.errors[:60]:
            loc = e.get("file") or ""
            if e.get("line"):
                loc += f":{e['line']}"
            tag = "  [UNVERIFIED API]" if e.get("unverified") else ""
            if e.get("category") == "reference":
                tag += "  [REFERENCE]"
            out.append(f"- {loc} {e.get('code', '')}: {e.get('message', '')}{tag}".replace("-  ", "- "))
            if e.get("source"):
                out.append(f"    > {e['source']}")
    else:
        tail = [l for l in job.lines if l and not l.startswith("$ ")][-40:]
        out.append("Last output:")
        out += ["    " + l for l in tail]
    gw = [w for w in job.warnings if w.get("kind") == "godot"][:10]
    if gw:
        out.append("Godot messages:")
        out += [f"- {w['message']}" for w in gw]
    return "\n".join(out)


# ------------------------------------------------------------------ build

def clean_build_dir(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for item in d.iterdir():
        if item.name in KEEP_IN_BUILD_DIR:
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()


def local_props(game_dir: str, data_dir: str) -> str:
    return ("<Project>\n  <!-- Written by StS2 Event Editor on every build. -->\n"
            "  <PropertyGroup>\n"
            f"    <Sts2Dir>{escape(game_dir)}</Sts2Dir>\n"
            f"    <Sts2DataDir>{escape(data_dir)}</Sts2DataDir>\n"
            "  </PropertyGroup>\n</Project>\n")


def find_csproj(d: Path, mod_id: str) -> Optional[Path]:
    p = d / f"{mod_id}.csproj"
    if p.exists():
        return p
    found = sorted(d.glob("*.csproj"))
    return found[0] if found else None


def assembly_name(csproj: Path) -> str:
    m = re.search(r"<AssemblyName>\s*([^<\s]+)\s*</AssemblyName>", csproj.read_text(encoding="utf-8-sig", errors="replace"))
    return m.group(1) if m else csproj.stem


def find_dll(d: Path, asm: str, since: float) -> Optional[Path]:
    hits = []
    for base in (d / ".godot" / "mono" / "temp" / "bin", d / "bin"):
        if base.exists():
            hits += [p for p in base.rglob(f"{asm}.dll") if "ref" not in p.parent.name.lower()]
    hits = [p for p in hits if p.stat().st_mtime >= since - 2] or hits
    hits.sort(key=lambda p: ("Release" not in str(p), -p.stat().st_mtime))
    return hits[0] if hits else None


def export_preset_name(d: Path) -> str:
    f = d / "export_presets.cfg"
    if f.exists():
        text = f.read_text(encoding="utf-8", errors="replace")
        names = re.findall(r'^name="([^"]+)"', text, re.M)
        plats = re.findall(r'^platform="([^"]+)"', text, re.M)
        for n, pl in zip(names, plats):
            if "windows" in pl.lower():
                return n
        if names:
            return names[0]
    return "Windows Desktop"


def manifest_file(d: Path, mod_id: str) -> Optional[Path]:
    p = d / f"{mod_id}.json"
    if p.exists():
        return p
    for j in d.glob("*.json"):
        try:
            data = json.loads(j.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and data.get("id") == mod_id:
                return j
        except (OSError, ValueError):
            continue
    return None


def run_build(job: BuildJob, export_fn: Callable[[Path], None], build_dir: Path,
              env_info: dict, deps: list[str], install: bool = True) -> None:
    """export_fn(out_dir) writes the mod source into out_dir."""
    job.build_dir = str(build_dir)
    cur = "export"
    try:
        it = env_info["items"]
        dotnet, godot = it["dotnet"]["path"], it["godot"]["path"]
        game_dir, data_dir, mods_dir = env_info["game_dir"], env_info["data_dir"], env_info["mods_dir"]

        # 1. source
        job.step(cur, "running")
        clean_build_dir(build_dir)
        export_fn(build_dir)
        (build_dir / "local.props").write_text(local_props(game_dir, data_dir), encoding="utf-8")
        out = build_dir / "export"
        out.mkdir(exist_ok=True)
        (out / ".gdignore").write_text("", encoding="utf-8")   # Godot must not scan build output
        if (build_dir / "sts2edit").is_dir():                   # nor the editor's own copy of the images
            (build_dir / "sts2edit" / ".gdignore").write_text("", encoding="utf-8")
        job.log(f"原始碼：{build_dir}")
        job.step(cur, "done")

        # 2. checks
        cur = "check"
        job.step(cur, "running")
        job.log(f"遊戲：{game_dir}")
        job.log(f"sts2.dll：{data_dir}")
        bl = it.get("baselib")
        if bl and bl.get("path") and bl["level"] == "ok":
            job.log(f"{bl['message']}：{bl['path']}")
        elif bl and any(d.lower() == "baselib" for d in deps):
            job.log(bl["message"])
        tpl = it.get("templates")
        if tpl and tpl["level"] == "warn":
            job.log("注意：" + tpl["message"])
        job.step(cur, "done" if not job.notes else "warn")

        # 3. dotnet build
        cur = "dotnet"
        job.step(cur, "running")
        csproj = find_csproj(build_dir, job.mod_id)
        if not csproj:
            raise RuntimeError("找不到 .csproj。")
        asm = assembly_name(csproj)
        t0 = time.time()
        code = run_cmd(job, [dotnet, "build", csproj.name, "-c", "Release", "-nologo", "-nodeReuse:false",
                             f"-p:Sts2Dir={game_dir}", f"-p:Sts2DataDir={data_dir}"],
                       build_dir, DOTNET_ENV, MsbuildParser(job, build_dir))
        if code != 0 or any(e["step"] == "dotnet" for e in job.errors):
            diagnose(job, data_dir)
            n = len([e for e in job.errors if e["step"] == "dotnet"])
            raise RuntimeError(f"編譯失敗，{n} 個錯誤。" if n else "編譯失敗，請看輸出記錄。")
        dll = find_dll(build_dir, asm, t0)
        if not dll:
            raise RuntimeError(f"編譯成功但找不到 {asm}.dll。")
        job.log(f"DLL：{dll}")
        job.step(cur, "done")

        # 4. godot import (first run creates .godot/)
        cur = "import"
        job.step(cur, "running")
        genv = dict(DOTNET_ENV, IsInnerGodotExport="true")
        code = run_cmd(job, [godot, "--headless", "--path", str(build_dir), "--import"],
                       build_dir, genv, godot_parser(job, cur))
        job.step(cur, "done" if code == 0 else "warn")

        # 5. pck
        cur = "pack"
        job.step(cur, "running")
        pck = out / f"{job.mod_id}.pck"
        if pck.exists():
            pck.unlink()
        preset = export_preset_name(build_dir)
        captured: list[str] = []
        gp = godot_parser(job, cur)

        def on_pack(line: str) -> None:
            captured.append(line)
            gp(line)
        code = run_cmd(job, [godot, "--headless", "--path", str(build_dir), "--export-pack", preset, str(pck)],
                       build_dir, genv, on_pack)
        if not pck.exists():
            text = "\n".join(captured).lower()
            if "export template" in text or "no export template" in text:
                msg = "打包 PCK 失敗：Godot 缺少匯出範本。到 Godot 編輯器「編輯器 → 管理匯出範本」下載 4.5.1 .NET 的範本後再試。"
            else:
                msg = f"打包 PCK 失敗（Godot 結束代碼 {code}），請看輸出記錄。"
            job.errors.append({"step": "pack", "kind": "error", "code": "", "file": "", "line": None, "message": msg})
            raise RuntimeError(msg)
        job.log(f"PCK：{pck} ({pck.stat().st_size} bytes)")
        job.step(cur, "done")

        # 6. install
        cur = "install"
        if not install:
            job.step(cur, "skipped")
        else:
            job.step(cur, "running")
            man = manifest_file(build_dir, job.mod_id)
            if not man:
                raise RuntimeError(f"找不到 {job.mod_id}.json。")
            dst = Path(mods_dir) / job.mod_id
            try:
                dst.mkdir(parents=True, exist_ok=True)
                for src, name in ((man, f"{job.mod_id}.json"), (dll, f"{job.mod_id}.dll"), (pck, f"{job.mod_id}.pck")):
                    shutil.copy2(src, dst / name)
                    job.log(f"複製 {name} -> {dst}")
            except PermissionError as e:
                msg = f"無法寫入 {dst}：檔案可能被遊戲占用。請先關閉殺戮尖塔2再試。（{e}）"
                job.errors.append({"step": cur, "kind": "error", "code": "", "file": "", "line": None, "message": msg})
                raise RuntimeError(msg)
            job.installed_to = str(dst)
            job.step(cur, "done")
        job.status = "succeeded"
        job.log("完成。" + (f"已安裝到 {job.installed_to}，重新啟動遊戲就會載入。" if job.installed_to else ""))
    except BuildCancelled:
        job.step(cur, "failed")
        job.status = "cancelled"
        job.failed_step = cur
        job.log("已取消。")
    except Exception as e:  # noqa: BLE001
        job.step(cur, "failed")
        job.status = "failed"
        job.failed_step = cur
        if not any(err["step"] == cur for err in job.errors) and cur != "dotnet":
            job.errors.append({"step": cur, "kind": "error", "code": "", "file": "", "line": None, "message": str(e)})
        job.log(f"失敗：{e}")
    finally:
        job.finished = time.time()
