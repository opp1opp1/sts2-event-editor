"""Updater: zip installs (manifest + fake GitHub), git installs (local bare
remote standing in for GitHub), and the REST endpoints."""
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["STS2_DATA_DIR"] = tempfile.mkdtemp(prefix="sts2upd_data_")
os.environ["STS2_AI_BASE_URL"] = "mock"

from app import updater  # noqa: E402

A = {"app/main.py": b"v1 main\n", "app/static/app.js": b"v1 js\n", "requirements.txt": b"fastapi\n",
     "old.txt": b"removed in v2\n", ".env.example": b"KEY=\n"}
B = {"app/main.py": b"v2 main\n", "app/static/app.js": b"v1 js\n", "requirements.txt": b"fastapi\nnewpkg\n",
     "app/new.py": b"new file\n", ".env.example": b"KEY=\n"}


def gh_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(f"opp1opp1-sts2-event-editor-abc1234/{k}", v)
        z.writestr("opp1opp1-sts2-event-editor-abc1234/.env", b"SHOULD_NOT_LAND=1\n")
        z.writestr("opp1opp1-sts2-event-editor-abc1234/data/x.json", b"{}")
    return buf.getvalue()


class FakeGitHub:
    def __init__(self, sha, files):
        self.sha, self.files, self.downloads = sha, files, 0

    def latest(self):
        return {"branch": "main", "sha": self.sha, "title": "Add new.py", "message": "Add new.py", "date": "2026-12-13T05:00:00Z"}

    def commits_between(self, base, head, branch):
        return [{"sha": head, "title": "Add new.py", "message": "Add new.py", "date": ""}]

    def download_zip(self, sha):
        assert sha == self.sha
        self.downloads += 1
        return gh_zip(self.files)


def zip_install(files, with_manifest=True) -> Path:
    root = Path(tempfile.mkdtemp(prefix="sts2upd_zip_"))
    for k, v in files.items():
        (root / k).parent.mkdir(parents=True, exist_ok=True)
        (root / k).write_bytes(v)
    (root / ".env").write_text("STS2_AI_API_KEY=secret\n")
    (root / "data").mkdir()
    (root / "data" / "project.json").write_text("mine")
    (root / "my_notes.txt").write_text("user file")
    if with_manifest:
        updater.write_manifest(root, "a" * 40, list(files))
    return root


def test_protected():
    for p in [".env", ".env.local", ".venv/x", "data/a.json", "app/__pycache__/m.pyc", ".git/HEAD",
              "../evil.py", "/abs.py", updater.MANIFEST]:
        assert updater.is_protected(p), p
    for p in [".env.example", "app/main.py", "run.ps1"]:
        assert not updater.is_protected(p), p


def test_zip_mode():
    pip_calls = []
    updater._pip = lambda root, log: pip_calls.append(root) or {"ok": True, "output": ""}
    fake = FakeGitHub("b" * 40, B)
    updater.github = fake

    root = zip_install(A)
    assert updater.mode(root) == "zip"
    st = updater.status(root)
    assert st["current"] == "a" * 40 and st["has_manifest"]
    res = updater.check(root)
    assert res["update_available"] and res["commits"][0]["title"] == "Add new.py"
    assert res["local_changes"] == []

    # hand edit -> blocked, nothing written
    (root / "app/main.py").write_bytes(b"my edit\n")
    res = updater.apply(root)
    assert res["blocked"] == "local_changes" and res["local_changes"] == ["app/main.py"], res
    assert (root / "app/main.py").read_bytes() == b"my edit\n"

    # forced -> backed up, then replaced
    res = updater.apply(root, force=True)
    assert res["updated"] and res["to"] == "b" * 40, res
    assert Path(res["backup_dir"], "app/main.py").read_bytes() == b"my edit\n"
    assert (root / "app/main.py").read_bytes() == b"v2 main\n"
    assert (root / "app/new.py").exists() and not (root / "old.txt").exists()
    assert (root / ".env").read_text() == "STS2_AI_API_KEY=secret\n"
    assert (root / "data/project.json").read_text() == "mine" and not (root / "data/x.json").exists()
    assert (root / "my_notes.txt").exists()
    assert pip_calls == [root] and res["pip"]["ok"]
    assert sorted(res["files_changed"]) == ["app/main.py", "app/new.py", "old.txt", "requirements.txt"]
    assert updater.read_manifest(root)["sha"] == "b" * 40

    # now up to date
    assert updater.check(root)["update_available"] is False
    assert updater.apply(root)["updated"] is False

    # clean install updates without force; requirements unchanged -> no pip
    pip_calls.clear()
    root2 = zip_install({**A, "requirements.txt": B["requirements.txt"]})
    res = updater.apply(root2)
    assert res["updated"] and res["backup_dir"] is None and res["pip"] is None and not pip_calls

    # no manifest -> ask first, list differing files; force backs them up
    root3 = zip_install(A, with_manifest=False)
    assert updater.status(root3)["current"] is None
    res = updater.apply(root3)
    assert res["blocked"] == "no_manifest" and "app/main.py" in res["local_changes"], res
    res = updater.apply(root3, force=True)
    assert res["updated"] and Path(res["backup_dir"], "app/main.py").read_bytes() == b"v1 main\n"
    assert updater.read_manifest(root3)["sha"] == "b" * 40

    # busy (a build is running)
    try:
        updater.apply(zip_install(A), busy="building")
        raise AssertionError("should refuse while busy")
    except updater.UpdateError:
        pass


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout


def test_git_mode():
    base = Path(tempfile.mkdtemp(prefix="sts2upd_git_"))
    remote = base / "remote"
    remote.mkdir()
    git(remote, "init", "-q", "-b", "main")
    for k, v in A.items():
        (remote / k).parent.mkdir(parents=True, exist_ok=True)
        (remote / k).write_bytes(v)
    git(remote, "add", "-A")
    git(remote, "commit", "-qm", "v1")
    git(base, "clone", "-q", str(remote), "local")
    local = base / "local"
    (local / ".env").write_text("secret")
    updater.GIT_URL = str(remote)
    updater._pip = lambda root, log: {"ok": True, "output": ""}

    assert updater.mode(local) == "git"
    assert updater.check(local)["update_available"] is False

    (remote / "app/main.py").write_bytes(b"v2 main\n")
    (remote / "requirements.txt").write_bytes(b"fastapi\nnewpkg\n")
    git(remote, "commit", "-qam", "Fix PowerCmd")
    new = git(remote, "rev-parse", "HEAD").strip()
    res = updater.check(local)
    assert res["update_available"] and res["latest"]["sha"] == new and res["branch"] == "main", res
    assert [c["title"] for c in res["commits"]] == ["Fix PowerCmd"]
    assert git(local, "rev-parse", "HEAD").strip() != new     # check changes nothing

    (local / "app/static/app.js").write_bytes(b"my edit\n")
    res = updater.apply(local)
    assert res["blocked"] == "local_changes" and res["local_changes"] == ["app/static/app.js"], res

    res = updater.apply(local, force=True)
    assert res["updated"] and res["to"] == new and res["pip"]["ok"], res
    assert Path(res["backup_dir"], "app/static/app.js").read_bytes() == b"my edit\n"
    assert (local / "app/main.py").read_bytes() == b"v2 main\n"
    assert (local / ".env").read_text() == "secret"
    assert sorted(res["files_changed"]) == ["app/main.py", "requirements.txt"]
    assert updater.apply(local)["updated"] is False


def test_api():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    calls = {}
    updater.check = lambda root, refresh=True: {"update_available": True, "refresh": refresh}
    updater.apply = lambda root, force=False, busy=None: calls.setdefault("apply", (force, busy)) and {
        "updated": True, "to": "c" * 40, "files_changed": []}
    updater.schedule_restart = lambda delay=1.0: calls.setdefault("restart", True)
    assert c.get("/api/update/status").json()["repo"] == "opp1opp1/sts2-event-editor"
    assert c.get("/api/update/check?refresh=false").json() == {"update_available": True, "refresh": False}
    os.environ.pop("STS2_SUPERVISED", None)
    r = c.post("/api/update/apply", json={"force": True}).json()
    assert r["restart"] == "manual" and calls["apply"] == (True, None) and "restart" not in calls
    os.environ["STS2_SUPERVISED"] = "1"
    r = c.post("/api/update/apply").json()
    assert r["restart"] == "auto" and calls["restart"]
    assert c.get("/api/config").json()["update_check"] is True
    html = c.get("/").text
    assert "btnUpdate" in html and "update.js" in html


if __name__ == "__main__":
    test_protected()
    test_zip_mode()
    test_git_mode()
    test_api()
    print("ALL OK")
