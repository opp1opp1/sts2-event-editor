"""HTTP API + GUI. Run:  python -m uvicorn app.main:app --port 8765
Interactive API docs at /docs (OpenAPI), so an AI agent can drive every
feature the GUI has."""
from __future__ import annotations

import asyncio
import hashlib
import io
import re
import shutil
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Literal, Optional

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import images, importers, settings_api, storage, updater
from .ai import art as art_mod
from .ai.client import AIError
from .ai.generator import generate, image_api_ready
from .build import detect as bdetect
from .build import runner as brunner
from .config import settings
from .repair import api as repair_api
from .models import (Card, DeletedForeign, Event, Manifest, ModProject, Relic)
from .validate import normalize_event, validate_project
from .writers.base import get_writer

app = FastAPI(title="StS2 Event Editor", version="0.1.0",
              description="Build and edit Slay the Spire 2 event mods from images and text.")
STATIC = Path(__file__).parent / "static"
_locks: dict[str, asyncio.Lock] = {}

Kind = Literal["event", "card", "relic"]
MODEL_OF = {"event": Event, "card": Card, "relic": Relic}
COLL_OF = {"event": "events", "card": "cards", "relic": "relics"}


def lock(key: str) -> asyncio.Lock:
    return _locks.setdefault(key, asyncio.Lock())


@app.middleware("http")
async def auth(request: Request, call_next):
    tok = settings.api_token
    if tok and request.url.path.startswith("/api/"):
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip() \
            or request.query_params.get("token", "")
        if given != tok:
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    resp = await call_next(request)
    if request.url.path.startswith("/static/"):
        # Always revalidate (cheap: ETag), so an update never mixes new and stale scripts.
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def _load(key: str) -> ModProject:
    try:
        return storage.load(key)
    except KeyError:
        raise HTTPException(404, f"project {key} not found") from None


def _summary(key: str, p: ModProject) -> dict:
    return {"key": key, "project": p.model_dump(), "issues": validate_project(p)}


# ------------------------------------------------------------ config

@app.get("/api/config", tags=["config"])
def get_config() -> dict:
    """AI endpoint settings (the API key itself is never returned)."""
    return settings.public()


# ---------------------------------------------------------- projects

class NewProject(BaseModel):
    manifest: Manifest = Field(default_factory=Manifest)
    languages: list[str] = Field(default_factory=lambda: ["eng", "zht"])
    namespace: str = ""


@app.get("/api/projects", tags=["projects"])
def list_projects() -> list[dict]:
    return storage.list_projects()


@app.post("/api/projects", tags=["projects"])
def create_project(body: NewProject) -> dict:
    p = ModProject(manifest=body.manifest, languages=body.languages, namespace=body.namespace)
    key = storage.create(p)
    return _summary(key, p)


@app.get("/api/projects/{key}", tags=["projects"])
def get_project(key: str) -> dict:
    return _summary(key, _load(key))


class ProjectSettings(BaseModel):
    manifest: Optional[Manifest] = None
    languages: Optional[list[str]] = None
    namespace: Optional[str] = None
    csharp_usings: Optional[list[str]] = None


@app.put("/api/projects/{key}/settings", tags=["projects"])
async def update_settings(key: str, body: ProjectSettings) -> dict:
    async with lock(key):
        p = _load(key)
        for k, v in body.model_dump(exclude_none=True).items():
            setattr(p, k, getattr(body, k))
        storage.save(key, p)
        return _summary(key, p)


@app.delete("/api/projects/{key}", tags=["projects"])
def delete_project(key: str) -> dict:
    _load(key)
    storage.delete(key)
    return {"deleted": key}


@app.post("/api/projects/import", tags=["projects"])
async def import_project(file: Optional[UploadFile] = File(None), path: Optional[str] = None) -> dict:
    """Import mod A from an uploaded .zip, or from a folder/zip path on the
    machine running the editor. Returns the new project."""
    tmp = Path(tempfile.mkdtemp(prefix="sts2up_"))
    try:
        if file is not None:
            src = tmp / "upload.zip"
            src.write_bytes(await file.read())
        elif path:
            src = Path(path)
            if not src.exists():
                raise HTTPException(400, f"path not found: {path}")
        else:
            raise HTTPException(400, "send a zip file or a path")
        try:
            res = importers.import_path(src)
        except (ValueError, zipfile.BadZipFile) as e:
            raise HTTPException(400, str(e)) from e
        key = storage.create(res.project)
        importers.copy_assets(res, storage.assets_dir(key))
        if res.source_tree:
            importers.copy_source(res, storage.project_dir(key) / "source")
        out = _summary(key, res.project)
        out["report"] = res.report
        out["import_kind"] = res.kind
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------ assets

@app.post("/api/projects/{key}/assets", tags=["assets"])
async def upload_assets(key: str, files: list[UploadFile] = File(...)) -> dict:
    """Upload images (png/jpg/webp). Returns asset names to pass to /generate."""
    adir = storage.assets_dir(key)
    names = []
    for f in files:
        try:
            names.append(images.save_upload(await f.read(), adir))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"{f.filename}: not an image ({e})") from e
    return {"assets": names}


class DataUrlAssets(BaseModel):
    images: list[str] = Field(description="data: URLs or bare base64 strings")


@app.post("/api/projects/{key}/assets/base64", tags=["assets"])
def upload_assets_b64(key: str, body: DataUrlAssets) -> dict:
    """Same as /assets but JSON-friendly for agents."""
    adir = storage.assets_dir(key)
    try:
        return {"assets": [images.save_upload(images.decode_data_url(s), adir) for s in body.images]}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"bad image data: {e}") from e


@app.get("/api/projects/{key}/assets/{name}", tags=["assets"])
def get_asset(key: str, name: str) -> FileResponse:
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "bad name")
    f = storage.assets_dir(key) / name
    if not f.exists():
        raise HTTPException(404, "asset not found")
    return FileResponse(f)


# ---------------------------------------------------------- entities

@app.put("/api/projects/{key}/{kind}s/{ent_id}", tags=["content"])
async def upsert_entity(key: str, kind: Kind, ent_id: str, body: dict = Body(...)) -> dict:
    """Create or replace an event / card / relic (full object, same shape as
    in GET /api/projects/{key}). Renames are allowed: send the new id in the
    body while the path holds the old one."""
    async with lock(key):
        p = _load(key)
        try:
            ent = MODEL_OF[kind].model_validate(body)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(422, str(e)) from e
        if kind == "event":
            ent = normalize_event(ent)
        coll = getattr(p, COLL_OF[kind])
        old = p.find(kind, ent_id)
        if ent.id != ent_id and p.find(kind, ent.id):
            raise HTTPException(409, f"{ent.id} already exists")
        if old is not None:
            coll[coll.index(old)] = ent
        else:
            coll.append(ent)
        storage.save(key, p)
        return _summary(key, p)


@app.delete("/api/projects/{key}/{kind}s/{ent_id}", tags=["content"])
async def delete_entity(key: str, kind: Kind, ent_id: str) -> dict:
    async with lock(key):
        p = _load(key)
        ent = p.find(kind, ent_id)
        if ent is None:
            raise HTTPException(404, f"{kind} {ent_id} not found")
        if not ent.managed or ent.source_file:
            p.deleted_foreign.append(DeletedForeign(kind=kind, entry_id=p.key_of(ent), source_file=ent.source_file))
        getattr(p, COLL_OF[kind]).remove(ent)
        storage.save(key, p)
        return _summary(key, p)


@app.post("/api/projects/{key}/{kind}s/{ent_id}/manage", tags=["content"])
async def take_over(key: str, kind: Kind, ent_id: str) -> dict:
    """Turn imported (code-preserved) content into editor-managed content.
    The original C# file is dropped on export and regenerated from the editor's
    model, so effects become editable but custom code is lost."""
    async with lock(key):
        p = _load(key)
        ent = p.find(kind, ent_id)
        if ent is None:
            raise HTTPException(404, "not found")
        if ent.source_file:
            p.deleted_foreign.append(DeletedForeign(kind=kind, entry_id="__none__", source_file=ent.source_file))
        ent.managed, ent.source_file = True, None
        storage.save(key, p)
        return _summary(key, p)


@app.get("/api/projects/{key}/{kind}s/{ent_id}/code", tags=["content"])
def entity_code(key: str, kind: Kind, ent_id: str) -> Response:
    """Generated C# for one item (what export will write)."""
    p = _load(key)
    try:
        return Response(get_writer(p.writer).preview(p, kind, ent_id), media_type="text/plain; charset=utf-8")
    except KeyError:
        raise HTTPException(404, "not found") from None


# ---------------------------------------------------------------- AI

class GenerateRequest(BaseModel):
    text: str = Field("", description="Story, theme or instruction, any language")
    images: list[str] = Field(default_factory=list, description="asset names from /assets")
    image_data: list[str] = Field(default_factory=list, description="extra images as data URLs (agents)")
    event_id: Optional[str] = Field(None, description="set to MODIFY this event instead of creating a new one")
    save: bool = Field(True, description="false = dry run, returns the result without saving")


@app.post("/api/projects/{key}/generate", tags=["ai"])
async def ai_generate(key: str, body: GenerateRequest) -> dict:
    """Images + text -> a new event (options, new cards, new relics), or a
    modification of an existing event when event_id is given."""
    async with lock(key):
        p = _load(key)
        names = list(body.images)
        adir = storage.assets_dir(key)
        for s in body.image_data:
            names.append(images.save_upload(images.decode_data_url(s), adir))
        if not body.text.strip() and not names:
            raise HTTPException(400, "請提供文案或圖片")
        try:
            result = await generate(p, adir, body.text, names, body.event_id)
        except KeyError:
            raise HTTPException(404, f"event {body.event_id} not found") from None
        except AIError as e:
            raise HTTPException(502, str(e)) from e
        if body.save:
            storage.save(key, p)
        result["project"] = p.model_dump()
        result["issues"] = validate_project(p)
        return result


class ArtRequest(BaseModel):
    mode: Literal["auto", "generate", "crop", "asset"] = Field(
        "auto", description="auto = generate when an image API is set up, else crop. "
        "generate = image API with prompt. crop = cut `image` with `crop`. asset = set `image` directly (undo).")
    prompt: Optional[str] = Field(None, description="new art prompt (saved on the item); omit to keep the current one")
    image: Optional[str] = Field(None, description="asset name of an uploaded image (crop / asset modes)")
    crop: Optional[list[float]] = Field(None, description="[x0, y0, x1, y1] in 0..1 of the source image; omit = whole image")


@app.get("/api/projects/{key}/uploads", tags=["assets"])
def list_uploads(key: str) -> dict:
    """Uploaded source images that can be cropped into card/relic/event art."""
    _load(key)
    return {"uploads": art_mod.list_uploads(storage.assets_dir(key)), "image_api_ready": image_api_ready()}


@app.post("/api/projects/{key}/{kind}s/{ent_id}/art", tags=["ai"])
async def regenerate_art(key: str, kind: Kind, ent_id: str, body: ArtRequest) -> dict:
    """Regenerate the image of a card (art), relic (icon) or event (portrait).
    The previous file is kept; its name comes back as `previous` so it can be
    restored with mode=asset."""
    async with lock(key):
        p = _load(key)
        try:
            res = await art_mod.regenerate(p, kind, ent_id, storage.assets_dir(key), body.mode,
                                           body.prompt, body.image, body.crop)
        except KeyError:
            raise HTTPException(404, f"{kind} {ent_id} not found") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except AIError as e:
            raise HTTPException(502, str(e)) from e
        storage.save(key, p)
        res.update(_summary(key, p))
        return res


# ------------------------------------------------------------ export

@app.get("/api/projects/{key}/validate", tags=["export"])
def validate(key: str) -> list[dict]:
    return validate_project(_load(key))


def _write_source(key: str, p: ModProject, out: Path) -> None:
    d = storage.project_dir(key)
    src = d / "source" if (d / "source").exists() else None
    get_writer(p.writer).write(p, storage.assets_dir(key), out, src)


@app.post("/api/projects/{key}/export", tags=["export"])
def export(key: str) -> Response:
    """Write the buildable mod project and return it as a zip. A copy is also
    kept under <data>/exports/<key>/."""
    p = _load(key)
    out = settings.data_dir / "exports" / key
    if out.exists():
        shutil.rmtree(out)
    _write_source(key, p, out)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                z.write(f, f"{p.manifest.id}/{f.relative_to(out)}")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{p.manifest.id}.zip"',
                             "X-Export-Dir": str(out)})


# ------------------------------------------------------------- build

_jobs: dict[str, brunner.BuildJob] = {}
repair_api.bind_jobs(_jobs)
app.include_router(repair_api.router)
app.include_router(settings_api.router)


class BuildSettings(BaseModel):
    game_dir: Optional[str] = Field(None, description="Slay the Spire 2 folder (or its exe / data_sts2_* folder). Empty string = auto-detect again")
    data_dir: Optional[str] = Field(None, description="folder holding sts2.dll; normally derived from game_dir")
    dotnet: Optional[str] = Field(None, description="path to dotnet(.exe)")
    godot: Optional[str] = Field(None, description="path to the Godot 4.5.1 .NET executable")


@app.get("/api/build/environment", tags=["build"])
def build_environment() -> dict:
    """Where the game, sts2.dll, the .NET SDK, Godot .NET and BaseLib were
    found (saved path > environment variable > auto-detect). `ready` is true
    when a build can start."""
    return bdetect.detect_all(settings.data_dir)


@app.put("/api/build/settings", tags=["build"])
def save_build_settings(body: BuildSettings) -> dict:
    """Remember paths the user picked. Each one is checked before it is saved;
    send "" to forget a saved path and go back to auto-detection."""
    saved = bdetect.load_saved(settings.data_dir)
    h = bdetect.Host()
    for k, v in body.model_dump().items():
        if v is None:
            continue
        v = v.strip().strip('"')
        if not v:
            saved[k] = ""
            continue
        if k == "game_dir":
            r, g, _ = bdetect.check_game_path(v, "saved")
            if not r["ok"]:
                raise HTTPException(400, f"遊戲資料夾：{r['message']}")
            v = str(g)
        elif k == "data_dir":
            if not (Path(v) / "sts2.dll").exists():
                raise HTTPException(400, "這個資料夾裡沒有 sts2.dll。")
        elif k == "dotnet":
            if Path(v).is_dir():
                v = str(Path(v) / ("dotnet.exe" if h.win else "dotnet"))
            r = bdetect.check_dotnet(h, v, "saved")
            if not r["ok"]:
                raise HTTPException(400, f"dotnet：{r['message']}")
        elif k == "godot":
            r = bdetect.check_godot(h, v, "saved")
            if not r["ok"]:
                raise HTTPException(400, f"Godot：{r['message']}")
        saved[k] = v
    bdetect.save_saved(settings.data_dir, saved)
    return bdetect.detect_all(settings.data_dir)


class BrowseRequest(BaseModel):
    kind: Literal["folder", "file"] = "folder"
    title: str = ""


@app.post("/api/build/browse", tags=["build"])
def browse(body: BrowseRequest, request: Request) -> dict:
    """Open a native folder/file picker on the computer running the editor
    (only for requests from that same computer). Returns {"path": ""} when
    cancelled or when no picker is available."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(403, "只能在執行編輯器的電腦上選路徑")
    import subprocess
    import sys
    code = (
        "import sys,tkinter as tk\nfrom tkinter import filedialog as fd\n"
        "r=tk.Tk();r.withdraw();r.attributes('-topmost',True)\n"
        "t=sys.argv[2]\n"
        "p=fd.askdirectory(title=t) if sys.argv[1]=='folder' else fd.askopenfilename(title=t)\n"
        "sys.stdout.write(p or '')\n")
    try:
        r = subprocess.run([sys.executable, "-c", code, body.kind, body.title or "選擇"],
                           capture_output=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise HTTPException(501, f"無法開啟選擇視窗：{e}") from e
    if r.returncode != 0:
        raise HTTPException(501, "這台電腦的 Python 沒有 tkinter，請直接貼上路徑。")
    return {"path": bdetect.decode(r.stdout).strip()}


class BuildRequest(BaseModel):
    install: bool = Field(True, description="copy json/dll/pck into <game>/mods/<id>/ after building")
    wait: bool = Field(False, description="true = block until the build ends and return the full result (for agents)")


@app.post("/api/projects/{key}/build", tags=["build"])
async def build_project(key: str, body: BuildRequest) -> dict:
    """Compile the mod (dotnet build), pack the pck (Godot --export-pack) and
    install it into the game's mods folder. Returns a job; poll
    GET /api/build/jobs/{id}?since=N for live output, or pass wait=true."""
    p = _load(key)
    running = [j for j in _jobs.values() if j.key == key and j.status == "running"]
    if running:
        raise HTTPException(409, f"這個模組已經在編譯中（{running[0].id}）")
    env = bdetect.detect_all(settings.data_dir)
    if not env["ready"]:
        missing = [f"{k}：{v['message']}" for k, v in env["items"].items()
                   if k in ("game", "sts2_dll", "dotnet", "godot") and not v["ok"]]
        raise HTTPException(412, {"message": "還缺少編譯需要的東西", "missing": missing, "environment": env})
    job = brunner.BuildJob(key, p.manifest.id)
    _jobs[job.id] = job
    for old in sorted(_jobs.values(), key=lambda j: j.started)[:-20]:
        if old.status != "running":
            _jobs.pop(old.id, None)
    build_dir = settings.data_dir / "builds" / key
    job.thread = threading.Thread(
        target=brunner.run_build, daemon=True,
        args=(job, lambda out: _write_source(key, p, out), build_dir, env, p.manifest.dependencies, body.install))
    job.thread.start()
    if body.wait:
        await asyncio.to_thread(job.thread.join)
        return job.to_dict()
    return {"id": job.id, "status": job.status}


@app.get("/api/build/jobs/{job_id}", tags=["build"])
def build_job(job_id: str, since: int = 0) -> dict:
    """Build status. `lines` holds output from line `since`; pass back `next`."""
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "build job not found")
    return job.to_dict(since)


@app.post("/api/build/jobs/{job_id}/cancel", tags=["build"])
def cancel_build(job_id: str) -> dict:
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "build job not found")
    job.cancel()
    return {"id": job.id, "status": job.status}


@app.get("/api/projects/{key}/build/latest", tags=["build"])
def latest_build(key: str) -> dict:
    jobs = sorted((j for j in _jobs.values() if j.key == key), key=lambda j: j.started)
    if not jobs:
        raise HTTPException(404, "no build yet")
    return jobs[-1].to_dict()


# ------------------------------------------------------------ updates

class ApplyUpdate(BaseModel):
    force: bool = Field(False, description="Overwrite program files you edited by hand (they are backed up first)")
    restart: bool = Field(True, description="Restart the server afterwards when started by run.sh / run.ps1")


@app.get("/api/update/status", tags=["update"])
def update_status() -> dict:
    """Installed version and how this copy can be updated (git or zip)."""
    return updater.status()


@app.get("/api/update/check", tags=["update"])
async def update_check(refresh: bool = True) -> dict:
    """Is there a newer version on GitHub (opp1opp1/sts2-event-editor, default
    branch)? Lists the new commits. Changes nothing. `refresh=false` reuses a
    result from the last hour."""
    try:
        return await asyncio.to_thread(updater.check, updater.ROOT, refresh)
    except updater.UpdateError as e:
        raise HTTPException(502, str(e)) from None


@app.post("/api/update/apply", tags=["update"])
async def update_apply(body: ApplyUpdate = Body(default_factory=ApplyUpdate)) -> dict:
    """Download and install the newest version. Never touches .env, .venv or
    data. Stops (blocked) if program files were edited by hand, unless
    `force`. Installs packages when requirements.txt changed. Then restarts
    the server if it was started by run.sh / run.ps1 (`restart: "auto"`);
    otherwise `restart: "manual"` means close and start it again."""
    busy = "有模組正在編譯，等編譯結束再更新" if any(j.status == "running" for j in _jobs.values()) else None
    try:
        res = await asyncio.to_thread(updater.apply, updater.ROOT, body.force, busy)
    except updater.UpdateError as e:
        raise HTTPException(409, str(e)) from None
    if res.get("updated"):
        if body.restart and updater.supervised():
            res["restart"] = "auto"
            updater.schedule_restart()
        else:
            res["restart"] = "manual"
    return res


# --------------------------------------------------------------- GUI

app.mount("/static", StaticFiles(directory=STATIC), name="static")


_ASSET_RE = re.compile(r'(/static/[\w.-]+\.(?:js|css))"')


def _versioned(m: re.Match) -> str:
    f = STATIC / m.group(1).removeprefix("/static/")
    try:
        v = hashlib.sha1(f.read_bytes()).hexdigest()[:10]
    except OSError:
        return m.group(0)
    return f'{m.group(1)}?v={v}"'


@app.get("/", include_in_schema=False)
def index() -> HTMLResponse:
    # Script and style URLs carry a content hash: after an update the browser
    # cannot keep an old repair.js next to a new pick.js.
    html = _ASSET_RE.sub(_versioned, (STATIC / "index.html").read_text(encoding="utf-8"))
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
