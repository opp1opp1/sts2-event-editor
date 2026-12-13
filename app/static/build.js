"use strict";
// One-click build + install, path settings, and image regeneration.
// Uses helpers from app.js (h, $, api, S, applySummary, renderEditor, select, assetUrl, toast).

const ITEM_LABEL = { game: "殺戮尖塔2", sts2_dll: "sts2.dll 資料夾", dotnet: ".NET SDK", godot: "Godot .NET", templates: "Godot 匯出範本", baselib: "BaseLib（遊戲 mods）" };
const SOURCE_LABEL = { saved: "你選的", env: "環境變數", detected: "自動找到", missing: "" };
const STEP_ICON = { pending: "○", running: "◐", done: "✓", warn: "!", failed: "✕", skipped: "–" };

// ------------------------------------------------------------ paths
async function pathsDialog(banner) {
  const box = $("#buildBox"); box.innerHTML = "";
  const dlg = $("#buildDlg");
  if (!dlg.open) dlg.showModal();
  box.append(h("h3", {}, "遊戲與工具路徑"), h("p", { class: "muted" }, "通常會自動找到。找不到或找錯時，選一次位置，之後都會記住。"));
  if (banner) box.append(h("p", { class: "warnbox" }, banner));
  const body = h("div", {}, h("span", { class: "spin" }), " 偵測中…");
  box.append(body);
  let env;
  try { env = await api("/api/build/environment"); } catch (e) { body.textContent = e.message; return; }
  const inputs = {};
  const render = (env) => {
    body.innerHTML = "";
    const editable = { game: ["game_dir", "folder"], dotnet: ["dotnet", "file"], godot: ["godot", "file"], sts2_dll: ["data_dir", "folder"] };
    for (const k of ["game", "sts2_dll", "dotnet", "godot", "templates", "baselib"]) {
      const it = env.items[k];
      if (!it) continue;
      const icon = it.level === "ok" ? "✓" : it.level === "warn" ? "!" : it.level === "info" ? "–" : "✕";
      const row = h("div", { class: "envrow " + it.level },
        h("div", { class: "envhead" }, h("b", { class: "icon" }, icon), h("strong", {}, ITEM_LABEL[k]),
          it.source && SOURCE_LABEL[it.source] ? h("span", { class: "tag" }, SOURCE_LABEL[it.source]) : null,
          h("span", { class: "muted" }, it.message)),
        it.path ? h("div", { class: "path" }, it.path) : null);
      if (editable[k]) {
        const [field, kind] = editable[k];
        const inp = h("input", { type: "text", value: env.saved[field] || "", placeholder: k === "sts2_dll" ? "通常不用填，會從遊戲資料夾找" : "留空＝自動偵測" });
        inputs[field] = inp;
        row.append(h("div", { class: "row" }, inp,
          h("button", { class: "small", onclick: async () => {
            try { const r = await api("/api/build/browse", { method: "POST", json: { kind, title: ITEM_LABEL[k] } }); if (r.path) inp.value = r.path; }
            catch (e) { alert(e.message); }
          } }, "瀏覽…"),
          h("button", { class: "small", onclick: () => { inp.value = ""; } }, "清除")));
      }
      body.append(row);
    }
    if (env.mods_dir) body.append(h("p", { class: "muted" }, "安裝位置：" + env.mods_dir));
  };
  render(env);
  const err = h("div", { style: "color:var(--danger)" });
  box.append(err, h("div", { class: "row", style: "justify-content:flex-end" },
    h("button", { onclick: () => dlg.close() }, "關閉"),
    h("button", { onclick: async () => { body.innerHTML = '<span class="spin"></span> 偵測中…'; env = await api("/api/build/environment"); render(env); } }, "重新偵測"),
    h("button", { class: "primary", onclick: async () => {
      err.textContent = "";
      const json = {};
      for (const [f, inp] of Object.entries(inputs)) if ((env.saved[f] || "") !== inp.value.trim()) json[f] = inp.value.trim();
      try { env = await api("/api/build/settings", { method: "PUT", json }); render(env); err.style.color = "var(--ok)"; err.textContent = env.ready ? "已儲存，可以編譯了。" : "已儲存。"; }
      catch (e) { err.style.color = "var(--danger)"; err.textContent = e.message; }
    } }, "儲存"),
    h("button", { class: "primary", onclick: () => startBuild() }, "編譯並安裝")));
}

// ------------------------------------------------------------ build
let buildTimer = null;
async function startBuild() {
  if (!S.key) { alert("先在上面選一個模組，或新增、匯入一個。"); return; }
  const errs = (S.issues || []).filter((i) => i.level === "error");
  if (errs.length && !confirm(`檢查結果還有 ${errs.length} 個錯誤，仍要編譯嗎？`)) return;
  let env;
  try { env = await api("/api/build/environment"); } catch (e) { alert(e.message); return; }
  if (!env.ready) { pathsDialog("還沒找到編譯需要的東西，請補上標成 ✕ 的位置。"); return; }
  let job;
  try { job = await api(`/api/projects/${S.key}/build`, { method: "POST", json: { install: true } }); }
  catch (e) { alert(e.message); return; }
  showJob(job.id);
}

function showJob(id) {
  const box = $("#buildBox"); box.innerHTML = "";
  const dlg = $("#buildDlg");
  if (!dlg.open) dlg.showModal();
  const title = h("h3", {}, h("span", { class: "spin" }), ` 編譯 ${S.project.manifest.id} 中…`);
  const steps = h("ul", { class: "steps" });
  const result = h("div");
  const log = h("pre", { class: "code log" });
  const logWrap = h("details", { open: true }, h("summary", {}, "輸出記錄"), log);
  const btnCancel = h("button", { class: "danger", onclick: () => api(`/api/build/jobs/${id}/cancel`, { method: "POST" }) }, "取消");
  const btns = h("div", { class: "row", style: "justify-content:flex-end" }, btnCancel);
  box.append(title, steps, result, logWrap, btns);
  let since = 0;
  clearTimeout(buildTimer);
  const poll = async () => {
    let j;
    try { j = await api(`/api/build/jobs/${id}?since=${since}`); } catch (e) { result.textContent = e.message; return; }
    since = j.next;
    steps.innerHTML = "";
    j.steps.forEach((s) => steps.append(h("li", { class: s.status }, h("b", {}, STEP_ICON[s.status] || "○"), " ", s.label)));
    if (j.lines.length) {
      const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
      log.append(document.createTextNode(j.lines.join("\n") + "\n"));
      if (atBottom) log.scrollTop = log.scrollHeight;
    }
    if (j.status === "running") { buildTimer = setTimeout(poll, 600); return; }
    btnCancel.remove();
    btns.append(h("button", { onclick: () => pathsDialog() }, "路徑設定"),
      h("button", { onclick: () => startBuild() }, "再編譯一次"),
      h("button", { class: "primary", onclick: () => dlg.close() }, "關閉"));
    renderResult(j, title, result, logWrap);
  };
  poll();
}

function renderResult(j, title, result, logWrap) {
  title.innerHTML = "";
  if (j.status === "succeeded") {
    title.append(h("span", { style: "color:var(--ok)" }, "✓ 編譯完成"));
    result.append(h("p", {}, j.installed_to ? `已安裝到 ${j.installed_to}。重新啟動殺戮尖塔2就會載入。` : "已編譯，沒有安裝。"));
    logWrap.open = false;
  } else if (j.status === "cancelled") {
    title.append("已取消");
  } else {
    title.append(h("span", { style: "color:var(--danger)" }, `✕ 失敗：${(j.steps.find((s) => s.id === j.failed_step) || {}).label || j.failed_step}`));
  }
  for (const n of j.notes || []) result.append(h("p", { class: "warnbox" }, n));
  if (j.errors.length) {
    const unv = j.errors.filter((e) => e.unverified).length;
    if (j.diagnosis && j.diagnosis.kind === "code") result.append(h("p", { class: "muted" }, j.diagnosis.message));
    result.append(h("p", {}, `${j.errors.length} 個錯誤` + (unv ? `，其中 ${unv} 個在標成 UNVERIFIED 的遊戲 API 呼叫上（產生器的猜測，需要依錯誤修正）` : "") + "："));
    const ul = h("ul", { class: "errlist" });
    for (const e of j.errors.slice(0, 80)) {
      const where = e.file ? `${e.file}${e.line ? ":" + e.line : ""}` : "";
      ul.append(h("li", {},
        h("div", {}, e.code ? h("code", {}, e.code) : null, " ", e.message, e.unverified ? h("span", { class: "tag warn" }, "UNVERIFIED API") : null, e.category === "reference" ? h("span", { class: "tag warn" }, "參考問題") : null),
        where ? h("div", { class: "muted" }, where, e.entity ? h("a", { href: "#", onclick: (ev) => { ev.preventDefault(); $("#buildDlg").close(); select(e.entity.kind, e.entity.id); } }, ` → 開啟 ${e.entity.id}`) : null) : null,
        e.source ? h("pre", { class: "code src" }, e.source) : null));
    }
    result.append(ul);
  }
  if (j.report_text) {
    result.append(h("div", { class: "row" },
      h("button", { onclick: async (ev) => {
        try { await navigator.clipboard.writeText(j.report_text); ev.target.textContent = "已複製"; }
        catch (_) { const t = h("textarea", { rows: 8, value: j.report_text }); ev.target.after(t); t.select(); }
      } }, "複製錯誤報告"),
      h("span", { class: "muted" }, "貼給 Claude 就能修正產生器")));
  }
}

// ------------------------------------------------------------- art
const ART_FIELD = { event: "portrait", card: "art", relic: "icon" };
const ART_ASPECT = { card: 1000 / 760, relic: 1, event: null };

async function openArtDialog(kind) {
  if (!S.sel) return;
  const id = S.sel.id;
  const ent = S.draft;
  const dlg = $("#artDlg"), box = $("#artBox");
  box.innerHTML = "";
  dlg.showModal();
  const status = h("div", { class: "muted" });
  const current = h("div", { class: "row" });
  let lastPrev = null;
  const showCurrent = () => {
    current.innerHTML = "";
    const name = ent[ART_FIELD[kind]];
    current.append(h("span", { class: "muted" }, "目前："), name ? h("img", { src: assetUrl(name), class: "artcur" }) : h("span", { class: "muted" }, "（無）"));
    if (lastPrev) current.append(h("button", { class: "small", onclick: () => apply({ mode: "asset", image: lastPrev }) }, "復原上一張"));
  };
  const apply = async (json) => {
    status.innerHTML = '<span class="spin"></span> 處理中…';
    try {
      const r = await api(`/api/projects/${S.key}/${kind}s/${id}/art`, { method: "POST", json });
      applySummary(r);
      lastPrev = json.mode === "asset" ? null : r.previous;
      ent[ART_FIELD[kind]] = r.asset;
      ent.art_prompt = r.art_prompt;
      const saved = (S.project[kind + "s"] || []).find((x) => x.id === id);
      if (saved) ent.art_source = saved.art_source;
      status.textContent = json.mode === "asset" ? "已復原" : "已更新";
      showCurrent(); renderEditor();
    } catch (e) { status.textContent = e.message; status.style.color = "var(--danger)"; return; }
    status.style.color = "";
  };
  box.append(h("h3", {}, `重新生成圖片：${id}`), current, status);
  showCurrent();

  // AI image generation
  const prompt = h("textarea", { rows: 3, value: ent.art_prompt || "", placeholder: "描述想要的畫面（英文效果通常較好）。留空就用名稱和描述。" });
  if (S.cfg && S.cfg.image_ready) {
    box.append(h("fieldset", {}, h("legend", {}, `用 AI 生圖（${S.cfg.image_model}）`), prompt,
      h("div", { class: "row" }, h("button", { class: "primary", onclick: () => apply({ mode: "generate", prompt: prompt.value }) }, "重新生成"),
        h("span", { class: "muted" }, "每次生成都會呼叫生圖 API，舊圖會保留可復原。"))));
  } else {
    box.append(h("p", { class: "muted" }, "沒有設定生圖 API（.env 的 STS2_IMAGE_API、STS2_IMAGE_MODEL），所以從你上傳的圖片重新選一塊。"));
  }

  // crop from uploads
  const fs = h("fieldset", {}, h("legend", {}, "從上傳的圖片裁切"));
  box.append(fs, h("div", { class: "row", style: "justify-content:flex-end" }, h("button", { onclick: () => dlg.close() }, "關閉")));
  let ups;
  try { ups = (await api(`/api/projects/${S.key}/uploads`)).uploads; } catch (e) { fs.append(e.message); return; }
  const thumbs = h("div", { class: "thumbs" });
  const stage = h("div");
  const upload = h("input", { type: "file", accept: "image/*", hidden: true, onchange: async (e) => {
    if (!e.target.files.length) return;
    const fd = new FormData(); fd.append("files", e.target.files[0]);
    const r = await api(`/api/projects/${S.key}/assets`, { method: "POST", body: fd });
    ups.push(r.assets[0]); drawThumbs(); pick(r.assets[0], null);
  } });
  fs.append(thumbs, h("label", { class: "link" }, "上傳新圖片", upload), stage);
  const drawThumbs = () => {
    thumbs.innerHTML = "";
    ups.forEach((u) => thumbs.append(h("figure", {}, h("img", { src: assetUrl(u), class: "pick", onclick: () => pick(u, null) }))));
    if (!ups.length) thumbs.append(h("span", { class: "muted" }, "這個專案還沒有上傳過圖片。"));
  };
  const pick = (name, crop) => {
    stage.innerHTML = "";
    const cropper = makeCropper(assetUrl(name), ART_ASPECT[kind], crop);
    stage.append(h("p", { class: "muted" }, ART_ASPECT[kind] ? "在圖上拖曳選範圍（比例已固定）。" : "在圖上拖曳選範圍。"), cropper.el,
      h("div", { class: "row" },
        h("button", { class: "primary", onclick: () => apply({ mode: "crop", image: name, crop: cropper.get() }) }, "套用裁切"),
        h("button", { onclick: () => cropper.clear() }, "用整張圖")));
  };
  drawThumbs();
  const src = ent.art_source;
  if (src && src.image && ups.includes(src.image)) pick(src.image, src.crop);
  else if (ups.length === 1) pick(ups[0], null);
}
window.openArtDialog = openArtDialog;

function makeCropper(url, aspect, initial) {
  const img = h("img", { src: url, draggable: "false" });
  const sel = h("div", { class: "cropsel", hidden: true });
  const el = h("div", { class: "cropper" }, img, sel);
  let rect = null;   // normalized [x0,y0,x1,y1]
  const draw = () => {
    if (!rect) { sel.hidden = true; return; }
    const W = img.clientWidth, H = img.clientHeight;
    Object.assign(sel.style, { left: rect[0] * W + "px", top: rect[1] * H + "px", width: (rect[2] - rect[0]) * W + "px", height: (rect[3] - rect[1]) * H + "px" });
    sel.hidden = false;
  };
  img.onload = () => {
    if (initial && initial.length === 4) rect = initial.slice();
    else if (aspect) {   // centered default box with the right shape
      const r = img.naturalWidth / img.naturalHeight;
      let w = 1, hgt = r / aspect;
      if (hgt > 1) { w = aspect / r; hgt = 1; }
      rect = [(1 - w) / 2, (1 - hgt) / 2, (1 + w) / 2, (1 + hgt) / 2];
    }
    draw();
  };
  let start = null;
  const pos = (e) => { const b = img.getBoundingClientRect(); return [Math.min(Math.max(e.clientX - b.left, 0), b.width), Math.min(Math.max(e.clientY - b.top, 0), b.height)]; };
  el.addEventListener("pointerdown", (e) => { e.preventDefault(); start = pos(e); el.setPointerCapture(e.pointerId); });
  el.addEventListener("pointermove", (e) => {
    if (!start) return;
    const W = img.clientWidth, H = img.clientHeight;
    let [x, y] = pos(e);
    let dx = x - start[0], dy = y - start[1];
    if (aspect) {
      const w = Math.max(Math.abs(dx), Math.abs(dy) * aspect);
      let ww = w, hh = w / aspect;
      const maxW = dx >= 0 ? W - start[0] : start[0], maxH = dy >= 0 ? H - start[1] : start[1];
      if (ww > maxW) { ww = maxW; hh = ww / aspect; }
      if (hh > maxH) { hh = maxH; ww = hh * aspect; }
      dx = Math.sign(dx || 1) * ww; dy = Math.sign(dy || 1) * hh;
    }
    const x0 = Math.min(start[0], start[0] + dx), y0 = Math.min(start[1], start[1] + dy);
    rect = [x0 / W, y0 / H, (x0 + Math.abs(dx)) / W, (y0 + Math.abs(dy)) / H];
    draw();
  });
  el.addEventListener("pointerup", () => { start = null; if (rect && (rect[2] - rect[0] < 0.02 || rect[3] - rect[1] < 0.02)) { rect = null; draw(); } });
  window.addEventListener("resize", draw);
  return { el, get: () => (rect ? rect.map((v) => Math.round(v * 10000) / 10000) : null), clear: () => { rect = null; draw(); } };
}

window.addEventListener("DOMContentLoaded", () => {
  // an installed mod open in the main window builds its workspace instead (repair.js)
  $("#btnBuild").onclick = () => (typeof R !== "undefined" && R.view === "ws" ? wsBuildButton() : startBuild());
  $("#btnPaths").onclick = () => pathsDialog();
});
