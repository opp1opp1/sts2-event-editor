"""Find Slay the Spire 2, the .NET SDK and Godot (.NET build) on this machine.

Order for every item: a path the user saved in the GUI (build_settings.json)
> an environment variable > automatic detection. All OS access goes through a
`Host` object so tests can simulate Windows, Steam libraries and tools.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

STEAM_APP_ID = "2868840"          # Slay the Spire 2 on Steam
GAME_FOLDER = "Slay the Spire 2"
DATA_DIR_GLOB = "data_sts2_*"     # e.g. data_sts2_windows_x86_64 (holds sts2.dll)
NEED_DOTNET_MAJOR = 9
WANT_GODOT = (4, 5, 1)

SETTING_KEYS = ("game_dir", "data_dir", "dotnet", "godot")
ENV_KEYS = {"game_dir": "STS2_GAME_DIR", "data_dir": "STS2_DATA_DLL_DIR",
            "dotnet": "STS2_DOTNET", "godot": "STS2_GODOT"}


# ------------------------------------------------------------------ host

def _winreg_get(path: str, name: str) -> Optional[str]:
    try:
        import winreg  # type: ignore
    except ImportError:
        return None
    hive_name, sub = path.split("\\", 1)
    hive = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[hive_name]
    for view in (0, getattr(winreg, "KEY_WOW64_64KEY", 0), getattr(winreg, "KEY_WOW64_32KEY", 0)):
        try:
            with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | view) as k:
                v, _ = winreg.QueryValueEx(k, name)
                return str(v)
        except OSError:
            continue
    return None


def _run(cmd: list[str], timeout: float = 30) -> tuple[int, str]:
    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, **kw)
        return r.returncode, decode(r.stdout)
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)


def decode(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        import locale
        return b.decode(locale.getpreferredencoding(False) or "latin-1", errors="replace")


@dataclass
class Host:
    platform: str = sys.platform                 # "win32" | "linux" | "darwin"
    environ: dict = field(default_factory=lambda: dict(os.environ))
    home: Path = field(default_factory=Path.home)
    registry: Callable[[str, str], Optional[str]] = _winreg_get
    run: Callable[[list[str], float], tuple[int, str]] = _run
    which: Callable[[str], Optional[str]] = shutil.which
    drives: Optional[list[str]] = None           # Windows drive roots to scan

    @property
    def win(self) -> bool:
        return self.platform == "win32"

    def drive_roots(self) -> list[Path]:
        if self.drives is not None:
            return [Path(d) for d in self.drives]
        if not self.win:
            return []
        return [Path(f"{c}:\\") for c in "CDEFGHIJ" if os.path.exists(f"{c}:\\")]


# -------------------------------------------------------------- results

def item(path=None, source="missing", ok=False, level=None, message="", **extra) -> dict:
    return {"path": str(path) if path else "", "source": source, "ok": ok,
            "level": level or ("ok" if ok else "error"), "message": message, **extra}


def load_saved(data_dir: Path) -> dict:
    f = data_dir / "build_settings.json"
    if f.exists():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            return {k: d.get(k, "") for k in SETTING_KEYS}
        except (OSError, ValueError):
            pass
    return {k: "" for k in SETTING_KEYS}


def save_saved(data_dir: Path, values: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    f = data_dir / "build_settings.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: values.get(k, "") for k in SETTING_KEYS},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


# ----------------------------------------------------------------- steam

def parse_library_folders(text: str) -> list[str]:
    """Paths from steamapps/libraryfolders.vdf (new and old formats)."""
    out = []
    for m in re.finditer(r'^\s*"(path|\d+)"[ \t]+"([^"]+)"', text, re.M):
        v = m.group(2).replace("\\\\", "\\")
        if m.group(1) == "path" or re.match(r"^([A-Za-z]:\\|/)", v):
            out.append(v)
    return out


def steam_roots(h: Host) -> list[Path]:
    roots: list[str] = []
    if h.win:
        for key, name in (("HKCU\\Software\\Valve\\Steam", "SteamPath"),
                          ("HKLM\\SOFTWARE\\WOW6432Node\\Valve\\Steam", "InstallPath"),
                          ("HKLM\\SOFTWARE\\Valve\\Steam", "InstallPath")):
            v = h.registry(key, name)
            if v:
                roots.append(v)
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if h.environ.get(env):
                roots.append(str(Path(h.environ[env]) / "Steam"))
    elif h.platform == "darwin":
        roots.append(str(h.home / "Library/Application Support/Steam"))
    else:
        for p in (".steam/steam", ".local/share/Steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
            roots.append(str(h.home / p))
    seen, out = set(), []
    for r in roots:
        p = Path(r)
        key = str(p).lower() if h.win else str(p)
        if key not in seen and p.is_dir():
            seen.add(key)
            out.append(p)
    return out


def steam_libraries(h: Host) -> list[Path]:
    libs: list[Path] = []
    for root in steam_roots(h):
        libs.append(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            try:
                libs += [Path(p) for p in parse_library_folders(vdf.read_text(encoding="utf-8", errors="replace"))]
            except OSError:
                pass
    for d in h.drive_roots():  # common library folders when Steam isn't registered
        for sub in ("SteamLibrary", "Steam", "Program Files (x86)\\Steam", "Games\\Steam", "Games\\SteamLibrary"):
            libs.append(d / sub)
    seen, out = set(), []
    for p in libs:
        key = str(p).lower() if h.win else str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _installdir_from_manifest(lib: Path) -> Optional[Path]:
    acf = lib / "steamapps" / f"appmanifest_{STEAM_APP_ID}.acf"
    if acf.exists():
        m = re.search(r'"installdir"\s+"([^"]+)"', acf.read_text(encoding="utf-8", errors="replace"))
        if m:
            return lib / "steamapps" / "common" / m.group(1)
    return None


# ------------------------------------------------------------------ game

def find_data_dir(game: Path) -> Optional[Path]:
    """The folder inside the install that holds sts2.dll."""
    pats = [str(game / DATA_DIR_GLOB / "sts2.dll"),
            str(game / "*.app" / "Contents" / "Resources" / DATA_DIR_GLOB / "sts2.dll")]
    hits = []
    for pat in pats:
        hits += glob.glob(pat)
    if not hits and (game / "sts2.dll").exists():
        hits = [str(game / "sts2.dll")]
    hits.sort(key=lambda s: ("windows" not in s, s))
    return Path(hits[0]).parent if hits else None


def mods_dir_for(game: Path, data_dir: Optional[Path]) -> Path:
    if data_dir and data_dir.parent.name == "Resources" and data_dir.parent.parent.name == "Contents":
        return data_dir.parent.parent / "MacOS" / "mods"   # macOS .app bundle
    return game / "mods"


def normalize_game_dir(p: Path) -> Path:
    """Accept the game folder, its exe, the data_sts2_* folder or sts2.dll."""
    if p.is_file():
        p = p.parent
    if p.name.startswith("data_sts2_"):
        p = p.parent
        if p.name == "Resources" and p.parent.name == "Contents":
            p = p.parent.parent.parent  # Game/X.app/Contents/Resources -> Game
    return p


def detect_game(h: Host) -> list[Path]:
    found: list[Path] = []
    if h.win:
        v = h.registry(f"HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Steam App {STEAM_APP_ID}", "InstallLocation")
        if v:
            found.append(Path(v))
    for lib in steam_libraries(h):
        m = _installdir_from_manifest(lib)
        if m:
            found.append(m)
        found.append(lib / "steamapps" / "common" / GAME_FOLDER)
    return [g for g in found if g.is_dir() and find_data_dir(g)]


# ---------------------------------------------------------------- dotnet

def dotnet_sdks(h: Host, exe: str) -> list[str]:
    code, out = h.run([exe, "--list-sdks"], 30)
    if code != 0:
        return []
    return [m.group(1) for m in re.finditer(r"^\s*(\d+\.\d+\.\d+\S*)\s+\[", out, re.M)]


def dotnet_candidates(h: Host) -> list[str]:
    exe = "dotnet.exe" if h.win else "dotnet"
    c = []
    if h.environ.get("DOTNET_ROOT"):
        c.append(str(Path(h.environ["DOTNET_ROOT"]) / exe))
    w = h.which("dotnet")
    if w:
        c.append(w)
    if h.win:
        for env in ("ProgramFiles", "ProgramW6432"):
            if h.environ.get(env):
                c.append(str(Path(h.environ[env]) / "dotnet" / exe))
        c.append(r"C:\Program Files\dotnet\dotnet.exe")
    else:
        c += [str(h.home / ".dotnet" / exe), "/usr/share/dotnet/dotnet", "/usr/local/share/dotnet/dotnet",
              "/usr/lib/dotnet/dotnet", "/opt/homebrew/bin/dotnet", "/usr/local/bin/dotnet"]
    return _uniq([x for x in c if Path(x).is_file()], h.win)


def check_dotnet(h: Host, exe: str, source: str) -> dict:
    sdks = dotnet_sdks(h, exe)
    if not sdks:
        return item(exe, source, False, message="這個 dotnet 沒列出任何 SDK（可能只裝了 Runtime）。請安裝 .NET 9 SDK。")
    ok = [s for s in sdks if int(s.split(".")[0]) >= NEED_DOTNET_MAJOR]
    if not ok:
        return item(exe, source, False, version=sdks[-1],
                    message=f"只找到 .NET {', '.join(sdks)}，需要 .NET {NEED_DOTNET_MAJOR} 以上的 SDK。")
    return item(exe, source, True, version=ok[-1], message=f".NET SDK {ok[-1]}")


# ----------------------------------------------------------------- godot

GODOT_VER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?\.(\w+)\.([\w.]*)")


def godot_version(h: Host, exe: str) -> Optional[str]:
    code, out = h.run([exe, "--version"], 30)
    for line in out.splitlines()[::-1]:
        line = line.strip()
        if GODOT_VER_RE.match(line):
            return line
    return None


def godot_candidates(h: Host) -> list[str]:
    c: list[str] = []
    for env in ("GODOT", "GODOT_BIN", "GODOT4"):
        if h.environ.get(env):
            c.append(h.environ[env])
    for name in ("godot-mono", "godot4-mono", "godot_mono", "godot", "godot4", "Godot", "megadot"):
        w = h.which(name)
        if w:
            c.append(w)
    roots: list[Path] = []
    if h.win:
        e = h.environ
        roots += [h.home / "Desktop", h.home / "Downloads", h.home / "Documents", h.home / "Games",
                  h.home / "scoop" / "apps" / "godot-mono" / "current"]
        for k in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "APPDATA"):
            if e.get(k):
                roots.append(Path(e[k]))
                roots.append(Path(e[k]) / "Programs")
        for d in h.drive_roots():
            roots += [d / "Godot", d / "Tools", d / "Program Files" / "Godot", d / "Games" / "Godot"]
        for lib in steam_libraries(h):
            roots.append(lib / "steamapps" / "common" / "Godot Engine")
        pats = ["Godot*mono*.exe", "Godot*.exe", "MegaDot*.exe", "megadot*.exe"]
    elif h.platform == "darwin":
        roots += [Path("/Applications"), h.home / "Applications", h.home / "Downloads"]
        pats = ["Godot*mono*.app/Contents/MacOS/Godot", "Godot*.app/Contents/MacOS/Godot"]
    else:
        roots += [h.home / "Downloads", h.home / "Applications", h.home / ".local" / "bin",
                  h.home / "bin", Path("/opt"), h.home / "godot"]
        pats = ["Godot*mono*x86_64", "Godot*mono*.x86_64", "Godot*_x86_64"]
    for r in roots:
        if not r.is_dir():
            continue
        for depth in ("", "*/", "*/*/"):
            for pat in pats:
                c += glob.glob(str(r / (depth + pat)))
    files = [x for x in c if Path(x).is_file()]
    # prefer .NET builds, the console wrapper (prints to stdout), then 4.5.1
    files.sort(key=lambda s: ("mono" not in s.lower() and "megadot" not in s.lower(),
                              "_console" not in s.lower(), "4.5.1" not in s, s))
    return _uniq(files, h.win)


def check_godot(h: Host, exe: str, source: str) -> dict:
    v = godot_version(h, exe)
    if not v:
        return item(exe, source, False, message="無法執行這個 Godot，或讀不到版本。")
    m = GODOT_VER_RE.match(v)
    nums = tuple(int(x or 0) for x in m.groups()[:3]) if m else (0, 0, 0)
    if "mono" not in v.lower():
        return item(exe, source, False, version=v,
                    message=f"這是一般版 Godot（{v}），需要 .NET 版（檔名有 mono）。")
    if nums[:2] != WANT_GODOT[:2]:
        return item(exe, source, True, level="warn", version=v,
                    message=f"Godot {v}，遊戲用的是 4.5.1，版本不同可能打包失敗。")
    return item(exe, source, True, version=v, message=f"Godot {v}")


def export_templates_dir(h: Host, version: str) -> Path:
    m = GODOT_VER_RE.match(version or "")
    ver = ".".join(x for x in version.split(".")[:5]) if version else ""
    if m:  # "4.5.1.stable.mono.official.abc" -> "4.5.1.stable.mono"
        parts = version.split(".")
        n = 3 if m.group(3) else 2
        ver = ".".join(parts[:n + 2])
    if h.win:
        base = Path(h.environ.get("APPDATA", h.home / "AppData" / "Roaming")) / "Godot"
    elif h.platform == "darwin":
        base = h.home / "Library" / "Application Support" / "Godot"
    else:
        base = Path(h.environ.get("XDG_DATA_HOME", h.home / ".local" / "share")) / "godot"
    return base / "export_templates" / ver


# ---------------------------------------------------------------- baselib

def _baselib_in(root: Path, depth: int) -> Optional[dict]:
    """The game reads mod folders recursively, so look a few levels down."""
    if depth < 0 or not root.is_dir():
        return None
    try:
        kids = sorted(root.iterdir())
    except OSError:
        return None
    for j in kids:
        if j.is_file() and j.suffix.lower() == ".json":
            try:
                data = json.loads(j.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and str(data.get("id", "")).lower() == "baselib":
                return {"path": str(root), "version": str(data.get("version", ""))}
    if root.name.lower() == "baselib" and any(root.glob("*.dll")):
        return {"path": str(root), "version": ""}
    for d in kids:
        if d.is_dir() and not d.name.startswith("."):
            r = _baselib_in(d, depth - 1)
            if r:
                return r
    return None


def find_baselib(mods: Path) -> Optional[dict]:
    """BaseLib in the game's own mods folder."""
    if not mods.is_dir():
        return None
    for d in sorted(mods.iterdir()):
        if d.is_dir():
            r = _baselib_in(d, 2)
            if r:
                return r
    return None


def workshop_dirs(game: Optional[Path], h: Host) -> list[Path]:
    """steamapps/workshop/content/<appid> folders. The game also loads mods the
    player subscribed to on the Steam Workshop (ModManager, ModSource.SteamWorkshop),
    so a BaseLib from there counts."""
    out: list[Path] = []
    if game and game.parent.name.lower() == "common" and game.parent.parent.name.lower() == "steamapps":
        out.append(game.parent.parent / "workshop" / "content" / STEAM_APP_ID)
    for lib in steam_libraries(h):
        out.append(lib / "steamapps" / "workshop" / "content" / STEAM_APP_ID)
    seen, res = set(), []
    for p in out:
        k = str(p).lower() if h.win else str(p)
        if k not in seen:
            seen.add(k)
            res.append(p)
    return res


def find_workshop_baselib(game: Optional[Path], h: Host) -> Optional[dict]:
    for w in workshop_dirs(game, h):
        if not w.is_dir():
            continue
        for item_dir in sorted(w.iterdir()):
            if item_dir.is_dir():
                r = _baselib_in(item_dir, 3)
                if r:
                    r["workshop_item"] = item_dir.name
                    return r
    return None


# ------------------------------------------------------------- everything

def _uniq(xs: list[str], win: bool) -> list[str]:
    seen, out = set(), []
    for x in xs:
        k = os.path.normcase(os.path.abspath(x)) if win else os.path.abspath(x)
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out


def _pick(saved: dict, h: Host, key: str) -> tuple[str, str]:
    if saved.get(key):
        return saved[key], "saved"
    if h.environ.get(ENV_KEYS[key]):
        return h.environ[ENV_KEYS[key]], "env"
    return "", ""


def check_game_path(p: str, source: str) -> tuple[dict, Optional[Path], Optional[Path]]:
    g = normalize_game_dir(Path(p))
    if not g.is_dir():
        return item(p, source, False, message="這個資料夾不存在。"), None, None
    dd = find_data_dir(g)
    if not dd:
        return item(g, source, False, message="這個資料夾裡找不到 data_sts2_*/sts2.dll，不像是殺戮尖塔2的安裝位置。"), None, None
    return item(g, source, True, message="殺戮尖塔2"), g, dd


def detect_all(data_dir: Path, h: Optional[Host] = None) -> dict:
    h = h or Host()
    saved = load_saved(data_dir)
    res: dict = {}

    # game
    p, src = _pick(saved, h, "game_dir")
    game = dd = None
    if p:
        res["game"], game, dd = check_game_path(p, src)
    else:
        hits = detect_game(h)
        if hits:
            res["game"], game, dd = check_game_path(str(hits[0]), "detected")
        else:
            res["game"] = item(message="沒自動找到殺戮尖塔2。請選遊戲資料夾（裡面有 data_sts2_windows_x86_64）。")

    # sts2.dll folder (normally derived from the game folder)
    p, src = _pick(saved, h, "data_dir")
    if p:
        ok = (Path(p) / "sts2.dll").exists()
        res["sts2_dll"] = item(p, src, ok, message="sts2.dll" if ok else "這個資料夾裡沒有 sts2.dll。")
        if ok:
            dd = Path(p)
    elif dd:
        res["sts2_dll"] = item(dd, "detected", True, message="sts2.dll")
    else:
        res["sts2_dll"] = item(message="要先找到遊戲資料夾。")

    # dotnet
    p, src = _pick(saved, h, "dotnet")
    if p:
        res["dotnet"] = check_dotnet(h, p, src)
    else:
        res["dotnet"] = item(message="沒找到 .NET SDK。請安裝 .NET 9 SDK，或選 dotnet.exe 的位置。")
        for c in dotnet_candidates(h):
            r = check_dotnet(h, c, "detected")
            if r["ok"]:
                res["dotnet"] = r
                break
            res["dotnet"] = r

    # godot
    p, src = _pick(saved, h, "godot")
    if p:
        res["godot"] = check_godot(h, p, src)
    else:
        res["godot"] = item(message="沒找到 Godot 4.5.1 .NET 版。請選 Godot 執行檔（檔名像 Godot_v4.5.1-stable_mono_win64_console.exe）。")
        best = None
        for c in godot_candidates(h)[:8]:
            r = check_godot(h, c, "detected")
            if r["ok"] and r["level"] == "ok":
                best = r
                break
            if r["ok"] and not best:
                best = r
        if best:
            res["godot"] = best

    # export templates (only a hint)
    if res["godot"]["ok"]:
        t = export_templates_dir(h, res["godot"].get("version", ""))
        res["templates"] = (item(t, "detected", True, message="Godot 匯出範本") if t.is_dir() else
                            item(t, "missing", True, level="warn",
                                 message="沒看到 Godot 匯出範本。如果打包 pck 時說缺少 export template，到 Godot 編輯器的「編輯器 → 管理匯出範本」下載一次。"))

    # mods folder + BaseLib
    mods = mods_dir_for(game, dd) if game else None
    if mods:
        bl = find_baselib(mods)
        wb = None if bl else find_workshop_baselib(game, h)
        if bl:
            res["baselib"] = item(bl["path"], "detected", True, version=bl["version"],
                                  message=f"BaseLib {bl['version']}（mods 資料夾）".replace(" （", "（"))
        elif wb:
            res["baselib"] = item(wb["path"], "workshop", True, version=wb["version"],
                                  workshop_item=wb.get("workshop_item", ""),
                                  message=f"BaseLib {wb['version']}（Steam 創意工坊，遊戲會一起載入）".replace(" （", "（"))
        else:
            res["baselib"] = item(mods / "BaseLib", "missing", True, level="info",
                                  message="mods 資料夾和這台電腦的 Steam 創意工坊資料夾裡都沒看到 BaseLib。"
                                          "模組照樣可以編譯；如果你是用別的方式裝 BaseLib，可以不用理會這行。")
    required = ("game", "sts2_dll", "dotnet", "godot")
    return {
        "ready": all(res[k]["ok"] for k in required),
        "items": res,
        "game_dir": str(game) if game else "",
        "data_dir": str(dd) if dd else "",
        "mods_dir": str(mods) if mods else "",
        "saved": saved,
    }
