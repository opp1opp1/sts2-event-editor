"""REST API for repairing other people's mods (same endpoints the GUI uses)."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from ..ai.client import AIError
from ..build import detect as bdetect
from ..build import runner as brunner
from ..config import settings
from . import analyze, art, contents, disable, fix, logs, metadata, triage, workspace

router = APIRouter(prefix="/api/repair", tags=["repair"])
JOBS: dict[str, brunner.BuildJob] = {}


def bind_jobs(jobs: dict) -> None:
    """Share the build job table so /api/build/jobs/{id} also serves repair jobs."""
    global JOBS
    JOBS = jobs


def _env(need_dotnet: bool = True) -> dict:
    env = bdetect.detect_all(settings.data_dir)
    it = env["items"]
    missing = [f"{k}：{it[k]['message']}" for k in (("game", "sts2_dll", "dotnet") if need_dotnet else ("game",))
               if not it[k]["ok"]]
    if missing:
        raise HTTPException(412, {"message": "還缺少修復模組需要的東西（Godot 不需要）", "missing": missing})
    return env


def _ws(wid: str) -> Path:
    d = workspace.ws_dir(settings.data_dir, wid)
    if not (d / "state.json").exists():
        raise HTTPException(404, f"沒有 {wid} 的修復工作區，請先匯入")
    return d


def _start(job: brunner.BuildJob, target, *args) -> dict:
    JOBS[job.id] = job
    for old in sorted(JOBS.values(), key=lambda j: j.started)[:-30]:
        if old.status != "running":
            JOBS.pop(old.id, None)
    job.thread = threading.Thread(target=target, args=(job, *args), daemon=True)
    job.thread.start()
    return {"id": job.id, "status": job.status}


async def _maybe_wait(job_id: str, res: dict, wait: bool) -> dict:
    if wait:
        job = JOBS[job_id]
        await asyncio.to_thread(job.thread.join)
        return job.to_dict()
    return res


def _busy(key: str) -> None:
    run = [j for j in JOBS.values() if j.key == key and j.status == "running"]
    if run:
        raise HTTPException(409, f"這個模組正在處理中（{run[0].id}）")


# ------------------------------------------------------------------ status

@router.get("/status")
def status() -> dict:
    """What the repair flow needs: game, sts2.dll, dotnet (no Godot), ilspycmd, dnfile, log files."""
    env = bdetect.detect_all(settings.data_dir)
    it = env["items"]
    files = logs.find_logs(logs.log_dirs())
    return {
        "game": it["game"], "sts2_dll": it["sts2_dll"], "dotnet": it["dotnet"],
        "ilspy": workspace.find_ilspy(settings.data_dir),
        "metadata": {"ok": metadata.available(),
                     "message": "dnfile 已安裝" if metadata.available() else "缺少 Python 套件 dnfile，靜態檢查和 API 對照會跳過（pip install dnfile）"},
        "logs": files[:10], "log_dirs": [str(p) for p in logs.log_dirs()],
        "ready": all(it[k]["ok"] for k in ("game", "sts2_dll", "dotnet")) and workspace.find_ilspy(settings.data_dir)["ok"],
    }


class ToolInstall(BaseModel):
    wait: bool = False


@router.post("/tools/install")
async def install_tool(body: ToolInstall = ToolInstall()) -> dict:
    """Install ilspycmd into data/tools with `dotnet tool install --tool-path` (needs internet, nothing system-wide)."""
    env = bdetect.detect_all(settings.data_dir)
    if not env["items"]["dotnet"]["ok"]:
        raise HTTPException(412, "要先有 .NET SDK")
    _busy("__tools__")
    job = brunner.BuildJob("__tools__", "ilspycmd", workspace.TOOL_STEPS)
    job.kind = "repair-tool"
    res = _start(job, workspace.run_install_tool, env["items"]["dotnet"]["path"], settings.data_dir)
    return await _maybe_wait(job.id, res, body.wait)


# -------------------------------------------------------------------- mods

@router.get("/mods")
def mods() -> list[dict]:
    """Installed mods: the game's mods folder and Steam Workshop subscriptions."""
    env = _env(need_dotnet=False)
    return workspace.scan_mods(env, settings.data_dir)


class LogRequest(BaseModel):
    path: str = Field("", description="a log file; empty = newest godot log")
    text: str = Field("", description="pasted log text instead of a file")
    symptom: str = Field("", description="what the player sees in game, e.g. 打擊打不出去; ranks the mods by it")


@router.post("/logs")
def read_logs(body: LogRequest = LogRequest()) -> dict:
    """Errors in the game log, attributed to installed mods."""
    text, src = body.text, "pasted"
    if not text:
        files = logs.find_logs(logs.log_dirs())
        path = body.path or (files[0]["path"] if files else "")
        if not path:
            return {"source": "", "files": [], "blocks": [], "by_mod": [],
                    "message": "沒找到遊戲 log。可以把 godot.log 的內容貼上來，或確認 log 資料夾：" +
                               "、".join(str(p) for p in logs.log_dirs()[:3])}
        if body.path and Path(body.path).resolve() not in {Path(f["path"]).resolve() for f in files}:
            if not Path(body.path).is_file() or Path(body.path).suffix.lower() not in (".log", ".txt"):
                raise HTTPException(400, "只能讀 .log 或 .txt 檔")
        text, src = logs.read_log(path), path
    try:
        env = bdetect.detect_all(settings.data_dir)
        installed = workspace.scan_mods(env, settings.data_dir) if env.get("mods_dir") else []
    except Exception:  # noqa: BLE001
        installed = []
    blocks = logs.parse(text)
    triage.attribute_all(blocks, installed)
    by_mod = triage.rank(blocks, logs.summarize(blocks, installed), installed, body.symptom)
    return {"source": src, "files": logs.find_logs(logs.log_dirs())[:10], "blocks": blocks[:300],
            "by_mod": by_mod, "total": len(blocks), "symptom": body.symptom,
            "disabled": disable.listing(settings.data_dir)}


class TriageRequest(LogRequest):
    use_ai: bool = Field(True, description="also ask the repair model to rank the mods")


@router.post("/triage")
async def triage_log(body: TriageRequest) -> dict:
    """Which mod most likely causes the symptom: the /logs result ranked by the
    symptom (rules), plus the AI's ranking and advice when use_ai is true."""
    r = await asyncio.to_thread(read_logs, LogRequest(path=body.path, text=body.text, symptom=body.symptom))
    r["ai"] = None
    if body.use_ai and r["by_mod"]:
        try:
            r["ai"] = await triage.ai_rank(body.symptom, r["by_mod"], r["blocks"])
        except AIError as e:
            r["ai_error"] = str(e)
    return r


@router.get("/disabled")
def list_disabled() -> list[dict]:
    """Mods turned off with /mods/{id}/disable (moved out of the mods folder)."""
    return disable.listing(settings.data_dir)


@router.post("/mods/{mod_id}/disable")
def disable_mod(mod_id: str) -> dict:
    """Turn a mod in the mods folder off for now by moving its folder next to the
    mods folder (nothing is deleted). Workshop mods: 409 with how to switch them
    off in the game or Steam instead."""
    env = bdetect.detect_all(settings.data_dir)
    mods = workspace.scan_mods(env, settings.data_dir, with_namespaces=False) if env.get("mods_dir") else []
    cands = [m for m in mods if m["id"] == mod_id]
    if not cands:
        raise HTTPException(404, f"找不到已安裝的模組 {mod_id}")
    m = next((x for x in cands if x["source"] == "local"), cands[0])
    try:
        return disable.disable(m, env, settings.data_dir)
    except disable.DisableError as e:
        raise HTTPException(409, str(e)) from None


@router.post("/mods/{mod_id}/enable")
def enable_mod(mod_id: str) -> dict:
    """Move a mod turned off here back into the mods folder."""
    try:
        return disable.enable(mod_id, settings.data_dir)
    except disable.DisableError as e:
        raise HTTPException(409, str(e)) from None


# --------------------------------------------------------------- workspaces

@router.get("/workspaces")
def list_ws() -> list[dict]:
    return workspace.list_workspaces(settings.data_dir)


class ImportRequest(BaseModel):
    mod_id: str = Field("", description="id of an installed mod (Workshop copy preferred over a repaired local copy)")
    path: str = Field("", description="or the mod's folder")
    wait: bool = False


@router.post("/workspaces")
async def import_mod(body: ImportRequest) -> dict:
    """Back up the mod, decompile its dll and set up a project that compiles
    against the current game. Overwrites an earlier workspace of the same id."""
    env = _env(need_dotnet=False)
    installed = workspace.scan_mods(env, settings.data_dir)
    mod = workspace.find_mod(installed, body.mod_id, body.path)
    if not mod and body.path:
        try:
            mod = workspace.mod_from_folder(Path(body.path))
        except workspace.RepairError as e:
            raise HTTPException(400, str(e)) from None
    if not mod:
        raise HTTPException(404, "找不到這個模組")
    if mod.get("repaired"):
        info = mod.get("repair_info") or {}
        orig = info.get("original_path")
        if orig and Path(orig).is_dir():
            mod = workspace.mod_from_folder(Path(orig)) | {"source": info.get("source", "folder"),
                                                           "workshop_item": info.get("workshop_item", "")}
        else:
            raise HTTPException(409, "這是之前修過的副本；原始模組已經不在了，請先在工作區按「還原原版」")
    ilspy = {"ok": True, "path": ""}
    if mod.get("dll"):   # a pck-only mod needs no decompiler and no .NET SDK
        env = _env()
        ilspy = workspace.find_ilspy(settings.data_dir)
        if not ilspy["ok"]:
            raise HTTPException(412, {"message": ilspy["message"], "missing": ["ilspycmd"]})
    wid = workspace.safe_id(mod["id"])
    _busy(wid)
    d = workspace.ws_dir(settings.data_dir, wid)
    job = brunner.BuildJob(wid, mod["id"], workspace.IMPORT_STEPS)
    job.kind = "repair-import"
    job.report_fn = workspace.report_text
    res = _start(job, workspace.run_import, d, mod, env, installed, ilspy["path"], env["items"]["dotnet"].get("path", ""))
    res["workspace"] = wid
    return await _maybe_wait(job.id, res, body.wait)


@router.get("/workspaces/{wid}")
def get_ws(wid: str) -> dict:
    d = _ws(wid)
    st = workspace.load_state(d)
    st.pop("ilspy_csproj", None)
    st["files"] = workspace.list_files(d)
    idx = analyze.SourceIndex(workspace.src_dir(d))
    game = analyze.Game(st.get("references", []))
    st["issues"] = analyze.static_checks(idx, game)
    st["metadata_ready"] = game.ready
    try:
        mods = workspace.scan_mods(_env(need_dotnet=False), settings.data_dir, with_namespaces=False)
        st["installed_now"] = workspace.installed_now(d, st, mods)
    except Exception:  # noqa: BLE001 - game not found etc.: just no comparison
        st["installed_now"] = {"state": "unknown"}
    return st


@router.delete("/workspaces/{wid}")
def delete_ws(wid: str) -> dict:
    d = _ws(wid)
    st = workspace.load_state(d)
    if st.get("installed_to") and Path(st["installed_to"]).exists():
        raise HTTPException(409, "修正版還裝在遊戲裡，請先按「還原原版」再刪除工作區")
    workspace.delete_workspace(d)
    return {"deleted": wid}


@router.get("/workspaces/{wid}/file")
def get_file(wid: str, path: str) -> dict:
    d = _ws(wid)
    try:
        text = workspace.read_file(d, path)
    except workspace.RepairError as e:
        raise HTTPException(400, str(e)) from None
    orig = d / "pristine" / path
    return {"path": path, "text": text,
            "original": orig.read_text(encoding="utf-8-sig", errors="replace") if orig.is_file() else None}


class SaveFile(BaseModel):
    path: str
    text: str


@router.put("/workspaces/{wid}/file")
def save_file(wid: str, body: SaveFile) -> dict:
    d = _ws(wid)
    try:
        return workspace.write_files(d, {body.path: body.text}, "manual", f"手動修改 {body.path}")
    except workspace.RepairError as e:
        raise HTTPException(400, str(e)) from None


class ResetFile(BaseModel):
    path: str


@router.post("/workspaces/{wid}/reset-file")
def reset_file(wid: str, body: ResetFile) -> dict:
    try:
        return workspace.reset_file(_ws(wid), body.path)
    except workspace.RepairError as e:
        raise HTTPException(400, str(e)) from None


@router.post("/workspaces/{wid}/undo")
def undo(wid: str) -> dict:
    try:
        return workspace.undo(_ws(wid))
    except workspace.RepairError as e:
        raise HTTPException(400, str(e)) from None


class BuildRepair(BaseModel):
    install: bool = Field(False, description="copy the fixed mod into <game>/mods/<id>/ after compiling")
    wait: bool = False


@router.post("/workspaces/{wid}/build")
async def build(wid: str, body: BuildRepair = BuildRepair()) -> dict:
    """Compile the (edited) source against the current game; optionally install."""
    d = _ws(wid)
    st = workspace.load_state(d)
    if st.get("code") is False:
        raise HTTPException(400, "這個模組沒有程式（只有 pck），換好圖後按「安裝到遊戲」就好。")
    env = _env()
    _busy(wid)
    installed = workspace.scan_mods(env, settings.data_dir)
    job = brunner.BuildJob(wid, st["mod"]["id"], workspace.BUILD_STEPS)
    job.kind = "repair-build"
    job.report_fn = workspace.report_text
    res = _start(job, workspace.run_build, d, env, installed, env["items"]["dotnet"]["path"], body.install)
    return await _maybe_wait(job.id, res, body.wait)


@router.post("/workspaces/{wid}/restore")
def restore(wid: str) -> dict:
    """Take the fixed copy out of the game (Workshop mods) or put the backup back (local mods)."""
    d = _ws(wid)
    env = _env(need_dotnet=False)
    try:
        return workspace.restore(d, env)
    except workspace.RepairError as e:
        raise HTTPException(409, str(e)) from None


class Diagnose(BaseModel):
    log_path: str = ""
    log_text: str = ""


def _runtime_for(d: Path, body: Diagnose) -> list[dict]:
    st = workspace.load_state(d)
    r = read_logs(LogRequest(path=body.log_path, text=body.log_text))
    mid = st["mod"]["id"]
    blocks = [b for b in r["blocks"] if mid in b.get("mods", [])]
    if not blocks:
        # The mod may not be in the scan (e.g. picked by folder): match on its markers.
        marks = logs.mod_markers(st["mod"])
        blocks = [b for b in r["blocks"] if any(m in b["text"] for m in marks if m not in logs.GENERIC_NS)]
    return blocks


@router.post("/workspaces/{wid}/diagnose")
def diagnose(wid: str, body: Diagnose = Diagnose()) -> dict:
    """Everything known about what is wrong: last compile errors, this mod's
    errors in the game log (mapped to source lines), static checks."""
    d = _ws(wid)
    st = workspace.load_state(d)
    blocks = _runtime_for(d, body)
    cleaned = workspace.clean_decompiled(workspace.src_dir(d))
    idx = analyze.SourceIndex(workspace.src_dir(d))
    for b in blocks:
        locs = fix.log_locations(idx, b)
        if locs:
            b["location"], b["locations"] = locs[0], locs
    game = analyze.Game(st.get("references", []))
    live, stale = analyze.live_errors((st.get("last_build") or {}).get("errors", []), idx)
    return {"compile": live, "stale_compile": stale, "cleaned": cleaned, "runtime": blocks,
            "issues": analyze.static_checks(idx, game), "metadata_ready": game.ready}


class FixRequest(BaseModel):
    mode: str = Field("fix", description="fix = repair errors (compile, log, static checks); "
                      "modify = change the mod as `instructions` describe (e.g. weaker numbers), errors ignored")
    instructions: str = Field("", description="what you saw in game / what you want changed")
    files: list[str] = Field(default_factory=list, description="extra files the AI should look at")
    log_path: str = ""
    log_text: str = ""
    use_log: bool = True


@router.post("/workspaces/{wid}/ai-fix")
async def ai_fix(wid: str, body: FixRequest) -> dict:
    """Ask the configured AI for edits. Nothing changes until /apply."""
    d = _ws(wid)
    if workspace.load_state(d).get("code") is False:
        raise HTTPException(400, "這個模組沒有程式（只有 pck），只能換圖。")
    try:
        if body.mode == "modify":
            if not body.instructions.strip():
                raise HTTPException(400, "請寫想怎麼改，例如「這張卡太強，傷害改成 6」。")
            return await fix.propose_change(d, body.instructions, body.files)
        if body.mode != "fix":
            raise HTTPException(400, "mode 要是 fix 或 modify")
        runtime = _runtime_for(d, Diagnose(log_path=body.log_path, log_text=body.log_text)) if body.use_log else []
        return await fix.propose(d, runtime, body.instructions, body.files)
    except AIError as e:
        raise HTTPException(502, str(e)) from None


class ApplyRequest(BaseModel):
    proposal_id: str
    edits: list[int] = Field(description="indexes of the edits to apply")


@router.post("/workspaces/{wid}/apply")
def apply(wid: str, body: ApplyRequest) -> dict:
    try:
        return fix.apply_proposal(_ws(wid), body.proposal_id, body.edits)
    except workspace.RepairError as e:
        raise HTTPException(400, str(e)) from None


# ----------------------------------------------------------------- contents

@router.get("/workspaces/{wid}/contents")
def get_contents(wid: str) -> dict:
    """Cards, relics, events, powers and potions recognized in the decompiled code and
    the pck's localization, with their editable numbers, text and matching pictures;
    other model classes (maps, rest-site options, ancients, ...) by name only."""
    d = _ws(wid)
    return contents.scan(d, workspace.load_state(d))


class ContentSave(BaseModel):
    item: str = Field(..., description="item id from /contents, e.g. card:IronHeart")
    numbers: dict[str, str] = Field(default_factory=dict, description="number key -> new value (edits the C# source)")
    text: dict[str, dict[str, str]] = Field(default_factory=dict, description="lang -> {field: text} (goes into the pck)")


@router.post("/workspaces/{wid}/contents/save")
def save_contents(wid: str, body: ContentSave) -> dict:
    """Numbers change the source (compile and install afterwards); text is written into
    the rebuilt pck on install (no compile needed for text alone)."""
    d = _ws(wid)
    _busy(wid)
    try:
        return contents.save(d, body.item, body.numbers, body.text)
    except (contents.ContentError, workspace.RepairError) as e:
        raise HTTPException(400, str(e)) from None


class ContentItem(BaseModel):
    item: str


@router.post("/workspaces/{wid}/contents/reset-text")
def reset_contents_text(wid: str, body: ContentItem) -> dict:
    d = _ws(wid)
    try:
        return contents.reset_text(d, body.item)
    except contents.ContentError as e:
        raise HTTPException(400, str(e)) from None


class ContentImages(BaseModel):
    item: str
    images: Optional[list[str]] = Field(None, description="picture ids from /images; null goes back to automatic matching")


@router.post("/workspaces/{wid}/contents/images")
def link_contents_images(wid: str, body: ContentImages) -> dict:
    """Pick an item's pictures by hand when the automatic match is wrong or missing."""
    d = _ws(wid)
    try:
        return contents.link_images(d, body.item, body.images)
    except contents.ContentError as e:
        raise HTTPException(400, str(e)) from None


# ----------------------------------------------------------------- pictures

@router.get("/workspaces/{wid}/images")
def images(wid: str) -> dict:
    """Pictures in the mod's pck (from the workspace backup), with size, format and whether replaced."""
    d = _ws(wid)
    return art.ws_images(d, workspace.load_state(d))


@router.get("/workspaces/{wid}/images/preview")
def image_preview(wid: str, id: str, which: str = "current", max: int = 0, v: str = "") -> Response:
    """One picture: `current` = the replacement if there is one, `original` = as in the mod.
    `max` > 0 gives a cached WebP thumbnail, 0 the full-size PNG. With `v` (the
    item's `v` from /images, which changes with the picture) the browser may keep it."""
    d = _ws(wid)
    try:
        out = art.preview(d, workspace.load_state(d), id, which, max)
    except art.ArtError as e:
        raise HTTPException(404, str(e)) from None
    if out is None:
        raise HTTPException(415, "這張圖是顯示卡壓縮格式，這裡沒辦法預覽（換圖還是可以）")
    data, mt = out
    cc = "private, max-age=31536000, immutable" if v else "no-cache"
    return Response(data, media_type=mt, headers={"Cache-Control": cc})


@router.post("/workspaces/{wid}/images/replace")
async def image_replace(wid: str, id: str = Form(...), fit: str = Form("cover"),
                        file: UploadFile = File(...)) -> dict:
    """Upload a new picture; it is fitted to the original size (cover = fill and crop,
    contain = fit inside with transparent edges, stretch). Installed with /install-art or /build."""
    d = _ws(wid)
    data = await file.read()
    if len(data) > 30 * 1024 * 1024:
        raise HTTPException(413, "圖片太大（上限 30 MB）")
    try:
        return art.replace_image(d, workspace.load_state(d), id, data, fit)
    except art.ArtError as e:
        raise HTTPException(400, str(e)) from None


class ImageId(BaseModel):
    id: str


@router.post("/workspaces/{wid}/images/reset")
def image_reset(wid: str, body: ImageId) -> dict:
    d = _ws(wid)
    return art.reset_image(d, workspace.load_state(d), body.id)


@router.post("/workspaces/{wid}/install-art")
def install_art(wid: str) -> dict:
    """Install a local copy with the new pictures without compiling. If the code
    was edited too, uses the last successful build (or asks you to build)."""
    d = _ws(wid)
    env = _env(need_dotnet=False)
    _busy(wid)
    try:
        return workspace.install_art(d, env)
    except workspace.RepairError as e:
        raise HTTPException(409, str(e)) from None
