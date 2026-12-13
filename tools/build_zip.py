"""Make the zip that people download: the committed files at HEAD plus
.update-manifest.json, so the editor's "check for updates" can tell which
files were later edited by hand.

    python tools/build_zip.py [output.zip]
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.updater import MANIFEST, REPO  # noqa: E402


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / f"{ROOT.name}.zip"
    if git("status", "--porcelain", "--untracked-files=no").strip():
        sys.exit("Commit your changes first: the zip must match a commit on GitHub.")
    sha = git("rev-parse", "HEAD").strip()
    files = [f for f in git("ls-files", "-z").split("\0") if f]
    manifest = {"repo": REPO, "sha": sha, "installed": datetime.now().isoformat(timespec="seconds"),
                "files": {}}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            data = git_show(f)
            manifest["files"][f] = hashlib.sha256(data).hexdigest()
            z.writestr(f"{ROOT.name}/{f}", data)
        z.writestr(f"{ROOT.name}/{MANIFEST}", json.dumps(manifest, indent=1))
    print(f"{out}  ({len(files)} files, commit {sha[:7]})")


def git_show(f: str) -> bytes:
    return subprocess.run(["git", "show", f"HEAD:{f}"], cwd=ROOT, check=True, capture_output=True).stdout


if __name__ == "__main__":
    main()
