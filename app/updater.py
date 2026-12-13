"""Check for and install new versions of this editor.

The only update source is the default branch of the GitHub repo below. No
other address is accepted from the GUI or the API.

Two kinds of install are supported:
- git: the folder is a git clone. We fetch from the fixed repo URL and
  fast-forward. Local edits to tracked files stop the update.
- zip: the folder came from a zip. `.update-manifest.json` records the commit
  and a hash of every program file, so we can tell which files were edited by
  hand. We download the repo's zip for the new commit and replace program
  files only.

Never touched in either mode: .env (and .env.*), .venv/venv, data/, the data
folder set by STS2_DATA_DIR, .git/, __pycache__.

Files we would overwrite after a forced update are copied to
data/update-backups/<time>/ first.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

import httpx

from .config import ROOT, settings

REPO = "opp1opp1/sts2-event-editor"
GIT_URL = f"https://github.com/{REPO}.git"
API = "https://api.github.com"
ALLOWED_DOWNLOAD_HOSTS = {"api.github.com", "codeload.github.com"}
MANIFEST = ".update-manifest.json"
MAX_ZIP = 50 * 1024 * 1024
RESTART_CODE = 3            # run.sh / run.ps1 restart the server on this exit code
CHECK_TTL = 3600            # seconds to cache the result of a background check

PROTECTED_DIRS = {".git", ".venv", "venv", "data", "__pycache__", "node_modules"}
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "result": None}


class UpdateError(Exception):
    pass


# ------------------------------------------------------------------ helpers

def is_protected(rel: str, root: Path = ROOT) -> bool:
    p = PurePosixPath(rel.replace("\\", "/"))
    parts = p.parts
    if not parts or p.is_absolute() or ".." in parts:
        return True
    if parts[0] in PROTECTED_DIRS or "__pycache__" in parts:
        return True
    name = parts[-1]
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name.endswith(".pyc") or rel == MANIFEST:
        return True
    try:  # a custom data folder inside the program folder
        data = settings.data_dir.resolve()
        (root / rel).resolve().relative_to(data)
        return True
    except (ValueError, OSError):
        pass
    return False


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(args: list[str], root: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def _git(root: Path, *args: str, timeout: int = 120) -> str:
    try:
        r = _run(["git", *args], root, timeout)
    except FileNotFoundError:
        raise UpdateError("找不到 git 指令") from None
    except subprocess.TimeoutExpired:
        raise UpdateError(f"git {args[0]} 逾時") from None
    if r.returncode != 0:
        raise UpdateError(f"git {args[0]} 失敗：{(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


def mode(root: Path = ROOT) -> str:
    if (root / ".git").exists() and shutil.which("git"):
        return "git"
    return "zip"


def read_manifest(root: Path = ROOT) -> Optional[dict]:
    f = root / MANIFEST
    if not f.exists():
        return None
    try:
        m = json.loads(f.read_text(encoding="utf-8"))
        return m if isinstance(m, dict) and m.get("repo") == REPO else None
    except (OSError, ValueError):
        return None


def write_manifest(root: Path, sha: str, files: list[str]) -> None:
    data = {"repo": REPO, "sha": sha, "installed": datetime.now().isoformat(timespec="seconds"),
            "files": {f: sha256(root / f) for f in sorted(files) if (root / f).is_file()}}
    (root / MANIFEST).write_text(json.dumps(data, indent=1), encoding="utf-8")


def current_sha(root: Path = ROOT) -> Optional[str]:
    if mode(root) == "git":
        try:
            return _git(root, "rev-parse", "HEAD").strip()
        except UpdateError:
            return None
    m = read_manifest(root)
    return m.get("sha") if m else None


def supervised() -> bool:
    """True when run.sh / run.ps1 will restart us after exit code 3."""
    return os.environ.get("STS2_SUPERVISED", "") == "1"


# ------------------------------------------------------------ GitHub (API)

class GitHub:
    """Read-only access to the fixed repo. Tests replace this object."""

    def __init__(self) -> None:
        self.headers = {"Accept": "application/vnd.github+json", "User-Agent": "sts2-event-editor-updater"}

    def _get(self, path: str, **params) -> httpx.Response:
        try:
            r = httpx.get(f"{API}/repos/{REPO}{path}", params=params or None, headers=self.headers, timeout=20)
        except httpx.HTTPError as e:
            raise UpdateError(f"連不上 GitHub：{e}") from None
        if r.status_code == 403 and "rate limit" in r.text.lower():
            raise UpdateError("GitHub 暫時限制查詢次數，請過一陣子再試")
        return r

    def latest(self) -> dict:
        r = self._get("")
        if r.status_code != 200:
            raise UpdateError(f"查不到 repo {REPO}（HTTP {r.status_code}）")
        branch = r.json().get("default_branch") or "main"
        r = self._get(f"/commits/{branch}")
        if r.status_code != 200:
            raise UpdateError(f"查不到最新版本（HTTP {r.status_code}）")
        return {"branch": branch, **_commit(r.json())}

    def commits_between(self, base: Optional[str], head: str, branch: str) -> list[dict]:
        if base:
            r = self._get(f"/compare/{base}...{head}")
            if r.status_code == 200:
                return [_commit(c) for c in reversed(r.json().get("commits", []))][:30]
        r = self._get("/commits", sha=branch, per_page=10)
        return [_commit(c) for c in r.json()] if r.status_code == 200 else []

    def download_zip(self, sha: str) -> bytes:
        url = f"{API}/repos/{REPO}/zipball/{sha}"
        try:
            with httpx.Client(headers=self.headers, timeout=120, follow_redirects=True) as c:
                with c.stream("GET", url) as r:
                    if r.url.host not in ALLOWED_DOWNLOAD_HOSTS:
                        raise UpdateError(f"下載被導向不明網址 {r.url.host}，已停止")
                    if r.status_code != 200:
                        raise UpdateError(f"下載新版失敗（HTTP {r.status_code}）")
                    buf = io.BytesIO()
                    for chunk in r.iter_bytes():
                        buf.write(chunk)
                        if buf.tell() > MAX_ZIP:
                            raise UpdateError("下載的檔案太大，已停止")
                    return buf.getvalue()
        except httpx.HTTPError as e:
            raise UpdateError(f"下載新版失敗：{e}") from None


def _commit(c: dict) -> dict:
    info = c.get("commit", {})
    msg = (info.get("message") or "").strip()
    return {"sha": c.get("sha", ""), "title": msg.splitlines()[0] if msg else "",
            "message": msg, "date": (info.get("committer") or {}).get("date", "")}


github = GitHub()


# ------------------------------------------------------------------ git mode

def _git_remote(root: Path) -> tuple[str, str]:
    """(default branch, newest sha) of the fixed repo, via git."""
    out = _git(root, "ls-remote", "--symref", GIT_URL, "HEAD", timeout=60)
    branch, sha = "main", ""
    for line in out.splitlines():
        if line.startswith("ref:") and "refs/heads/" in line:
            branch = line.split("refs/heads/", 1)[1].split()[0]
        elif line.endswith("\tHEAD"):
            sha = line.split("\t")[0]
    if not sha:
        raise UpdateError("查不到 GitHub 上的最新版本")
    return branch, sha


def _git_fetch(root: Path, branch: str) -> str:
    _git(root, "fetch", "--quiet", "--no-tags", GIT_URL, f"refs/heads/{branch}", timeout=300)
    return _git(root, "rev-parse", "FETCH_HEAD").strip()


def _git_local_changes(root: Path) -> list[str]:
    out = _git(root, "status", "--porcelain", "--untracked-files=no")
    files = [line[3:].strip().strip('"') for line in out.splitlines() if line.strip()]
    return [f.split(" -> ")[-1] for f in files if not is_protected(f.split(" -> ")[-1], root)]


def _git_log(root: Path, base: str, head: str) -> list[dict]:
    out = _git(root, "log", "--format=%H%x1f%s%x1f%cI%x1e", f"{base}..{head}", "-n", "30")
    commits = []
    for rec in out.split("\x1e"):
        parts = rec.strip().split("\x1f")
        if len(parts) == 3:
            commits.append({"sha": parts[0], "title": parts[1], "message": parts[1], "date": parts[2]})
    return commits


# ------------------------------------------------------------------ zip mode

def _zip_local_changes(root: Path, manifest: Optional[dict]) -> list[str]:
    if not manifest:
        return []
    changed = []
    for rel, h in manifest.get("files", {}).items():
        f = root / rel
        if is_protected(rel, root):
            continue
        if not f.exists() or sha256(f) != h:
            changed.append(rel)
    return sorted(changed)


def _extract(data: bytes) -> dict[str, bytes]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise UpdateError("下載的檔案不是有效的 zip") from None
    files: dict[str, bytes] = {}
    for info in z.infolist():
        if info.is_dir():
            continue
        parts = PurePosixPath(info.filename).parts
        if len(parts) < 2:
            continue
        rel = "/".join(parts[1:])            # GitHub zips have one top folder
        if is_protected(rel):
            continue
        files[rel] = z.read(info)
    if "app/main.py" not in files:
        raise UpdateError("下載的檔案看起來不是這個編輯器")
    return files


# ------------------------------------------------------------------ public

def status(root: Path = ROOT) -> dict:
    m = mode(root)
    man = read_manifest(root) if m == "zip" else None
    return {"repo": REPO, "mode": m, "current": current_sha(root),
            "has_manifest": bool(man), "supervised": supervised()}


def check(root: Path = ROOT, refresh: bool = True) -> dict:
    """Is a newer version on GitHub? Never changes files."""
    if not refresh and _cache["result"] and time.time() - _cache["at"] < CHECK_TTL:
        return _cache["result"]
    m = mode(root)
    cur = current_sha(root)
    res: dict = {"repo": REPO, "mode": m, "current": cur, "supervised": supervised()}
    if m == "git":
        try:
            branch, latest = _git_remote(root)
            if latest != cur:
                fetched = _git_fetch(root, branch)
                commits = _git_log(root, cur, fetched) if cur else []
            else:
                commits = []
            res["local_changes"] = _git_local_changes(root)
            res["latest"] = {"sha": latest, "title": commits[0]["title"] if commits else "", "date": commits[0]["date"] if commits else ""}
        except UpdateError:
            m = "git-api"                     # git offline/broken: fall back to the API for the check
    if m != "git":
        lat = github.latest()
        branch = lat["branch"]
        res["latest"] = lat
        commits = github.commits_between(cur, lat["sha"], branch) if lat["sha"] != cur else []
        if res["mode"] == "zip":
            res["local_changes"] = _zip_local_changes(root, read_manifest(root))
            res["has_manifest"] = read_manifest(root) is not None
        else:
            res.setdefault("local_changes", [])
    res["branch"] = branch
    res["commits"] = commits
    res["update_available"] = bool(res["latest"]["sha"]) and res["latest"]["sha"] != cur
    res["checked_at"] = datetime.now().isoformat(timespec="seconds")
    _cache.update(at=time.time(), result=res)
    return res


def _backup(root: Path, files: list[str]) -> Optional[str]:
    files = [f for f in files if (root / f).is_file()]
    if not files:
        return None
    dest = settings.data_dir / "update-backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    for f in files:
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / f, dest / f)
    return str(dest)


def _pip(root: Path, log: Callable[[str], None]) -> dict:
    log("requirements.txt 有變更，安裝套件中…")
    try:
        r = _run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"], root, timeout=900)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "pip install 逾時"}
    out = (r.stdout + r.stderr).strip()
    return {"ok": r.returncode == 0, "output": out[-2000:]}


def apply(root: Path = ROOT, force: bool = False, busy: Optional[str] = None) -> dict:
    """Install the newest version. `force` overwrites hand-edited files after
    backing them up. Returns what changed; the caller decides on restart."""
    if busy:
        raise UpdateError(busy)
    if not _lock.acquire(blocking=False):
        raise UpdateError("已經在更新中")
    try:
        logs: list[str] = []
        log = logs.append
        req = root / "requirements.txt"
        req_before = sha256(req) if req.exists() else ""
        m = mode(root)
        cur = current_sha(root)
        backup = None
        if m == "git":
            branch, latest = _git_remote(root)
            if latest == cur:
                return {"updated": False, "message": "已經是最新版", "current": cur, "mode": m}
            changed = _git_local_changes(root)
            if changed and not force:
                return {"updated": False, "blocked": "local_changes", "local_changes": changed, "mode": m,
                        "message": "這些程式檔你改過，直接更新會蓋掉，所以先停下來"}
            fetched = _git_fetch(root, branch)
            if changed:
                backup = _backup(root, changed)
                _git(root, "checkout", "--", *changed)
                log(f"已備份並還原 {len(changed)} 個改過的檔案")
            try:
                _git(root, "merge", "--ff-only", "--quiet", fetched)
            except UpdateError:
                raise UpdateError("你的資料夾有自己的 commit，無法自動更新；請用 git pull 手動合併") from None
            new = fetched
            files_changed = [f for f in _git(root, "diff", "--name-only", f"{cur}..{new}").splitlines() if f] if cur else []
        else:
            lat = github.latest()
            if lat["sha"] == cur:
                return {"updated": False, "message": "已經是最新版", "current": cur, "mode": m}
            man = read_manifest(root)
            changed = _zip_local_changes(root, man)
            incoming = _extract(github.download_zip(lat["sha"]))
            if man is None:
                # No record of what was installed: we can't tell edited files
                # apart, so list the files that differ and ask first.
                differ = sorted(r for r, b in incoming.items()
                                if (root / r).is_file() and (root / r).read_bytes() != b)
                if differ and not force:
                    return {"updated": False, "blocked": "no_manifest", "local_changes": differ, "mode": m,
                            "message": "這份程式沒有版本紀錄，分不出哪些檔案你改過；確定要更新的話，會先備份會被覆蓋的檔案"}
                changed = differ
            elif changed and not force:
                return {"updated": False, "blocked": "local_changes", "local_changes": changed, "mode": m,
                        "message": "這些程式檔你改過，直接更新會蓋掉，所以先停下來"}
            if changed:
                backup = _backup(root, [c for c in changed if c in incoming or (man and c in man.get("files", {}))])
            files_changed = []
            for rel, data in incoming.items():
                f = root / rel
                if f.is_file() and f.read_bytes() == data:
                    continue
                f.parent.mkdir(parents=True, exist_ok=True)
                tmp = f.with_name(f.name + ".updtmp")
                tmp.write_bytes(data)
                os.replace(tmp, f)
                files_changed.append(rel)
            # files we installed before that the new version no longer has
            for rel in (man or {}).get("files", {}):
                if rel not in incoming and not is_protected(rel, root) and (root / rel).is_file():
                    (root / rel).unlink()
                    files_changed.append(rel)
            write_manifest(root, lat["sha"], list(incoming))
            new = lat["sha"]
        log(f"更新完成：{(cur or '未知')[:7]} → {new[:7]}，{len(files_changed)} 個檔案有變")
        pip = None
        if req.exists() and sha256(req) != req_before:
            pip = _pip(root, log)
        _cache.update(at=0.0, result=None)
        return {"updated": True, "mode": m, "from": cur, "to": new, "files_changed": sorted(set(files_changed)),
                "backup_dir": backup, "pip": pip, "log": logs}
    finally:
        _lock.release()


def schedule_restart(delay: float = 1.0) -> None:
    """Exit with RESTART_CODE so run.sh / run.ps1 start the new version."""
    def _go() -> None:
        time.sleep(delay)
        os._exit(RESTART_CODE)
    threading.Thread(target=_go, daemon=True).start()
