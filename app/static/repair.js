"use strict";
// Someone else's installed mod: read the game log to find which mod breaks,
// decompile a mod's dll into a workspace, change it (AI by description, by
// hand, pictures in its pck) or repair it (AI from errors), rebuild, install a
// local copy (the Workshop files are never touched), restore.
// Uses helpers from app.js (h, $, api, S, token) and STEP_ICON from build.js.

const R = { symptom: "", useAI: false, status: null, mods: [], log: null, logText: "", logPath: "", ws: null, file: null, diag: null, prop: null, timer: null };
const KIND_TXT = { harmony: "Harmony 修補失敗", exception: "例外", godot: "Godot 錯誤", error: "錯誤", warning: "警告" };
const SRC_TXT = { workshop: "創意工坊", local: "mods 資料夾" };
const ST_TXT = { imported: "已反編譯", broken: "編譯失敗", built: "編譯成功", installed: "修正版已安裝" };

const rq = (path, opts) => api("/api/repair" + path, opts);
const detail = (e) => { try { const o = JSON.parse(e.message); return [o.message, ...(o.missing || [])].join("\n"); } catch (_) { return e.message; } };

async function openRepair() {
  const dlg = $("#repairDlg");
  if (!dlg.open) dlg.showModal();
  await refreshHome();
}

function shell(main, title) {
  const box = $("#repairBox"); box.innerHTML = "";
  const side = h("div", { class: "rside" });
  box.append(h("div", { class: "rtop" }, h("h3", { style: "margin:0" }, title || "遊戲 log：找出壞掉的模組"),
    h("span", { class: "muted" }, "改好的版本只裝在你自己的 mods 資料夾，不會改到創意工坊的原檔。"),
    h("button", { class: "small", onclick: () => { $("#repairDlg").close(); openModPicker(); } }, "選擇其他模組"),
    h("span", { class: "grow" }),
    h("button", { onclick: () => $("#repairDlg").close() }, "關閉")),
  h("div", { class: "rgrid" }, side, main));
  return side;
}

// ------------------------------------------------------------------ home
async function refreshHome() {
  const main = h("div", { class: "rmain" }, h("span", { class: "spin" }), " 讀取中…");
  const side = shell(main);
  try { R.status = await rq("/status"); } catch (e) { main.textContent = detail(e); return; }
  drawStatus(side);
  if (!R.status.game.ok) { main.innerHTML = ""; main.append(h("p", { class: "warnbox" }, "找不到殺戮尖塔2，請先在「路徑設定」選遊戲資料夾。")); return; }
  try { R.mods = await rq("/mods"); } catch (e) { R.mods = []; main.textContent = detail(e); }
  let wss = [];
  try { wss = await rq("/workspaces"); } catch (_) { /* none yet */ }
  if (wss.length) {
    side.append(h("h4", {}, "打開過的模組"), h("ul", { class: "rlist" }, wss.map((w) =>
      h("li", { onclick: () => openWorkspace(w.id) }, h("strong", {}, w.mod.name || w.id), " ",
        h("span", { class: "tag" + (w.status === "broken" ? " warn" : "") }, ST_TXT[w.status] || w.status)))));
  }
  await showLog(main);
}

function drawStatus(side) {
  const st = R.status;
  const row = (ok, label, msg, extra) => h("div", { class: "envrow " + (ok ? "ok" : "error") },
    h("div", { class: "envhead" }, h("b", { class: "icon" }, ok ? "✓" : "✕"), h("strong", {}, label), h("span", { class: "muted" }, msg)), extra || null);
  side.append(h("h4", {}, "需要的工具"),
    row(st.game.ok, "遊戲", st.game.ok ? "" : st.game.message),
    row(st.sts2_dll.ok, "sts2.dll", st.sts2_dll.ok ? "" : st.sts2_dll.message),
    row(st.dotnet.ok, ".NET SDK", st.dotnet.ok ? (st.dotnet.version || "") : st.dotnet.message),
    row(st.ilspy.ok, "反編譯工具", st.ilspy.ok ? "ilspycmd" : "還沒安裝",
      st.ilspy.ok || !st.dotnet.ok ? null : h("div", { class: "row" },
        h("button", { class: "small primary", onclick: installTool }, "安裝 ilspycmd"),
        h("span", { class: "muted" }, "只裝在編輯器的 data/tools，需要網路"))),
    st.metadata.ok ? "" : h("p", { class: "muted" }, st.metadata.message));
  if (!st.dotnet.ok || !st.game.ok) side.append(h("button", { class: "small", onclick: () => { $("#repairDlg").close(); pathsDialog(); } }, "路徑設定"));
}

async function installTool() {
  const main = document.querySelector(".rmain"); main.innerHTML = "";
  let j;
  try { j = await rq("/tools/install", { method: "POST", json: {} }); } catch (e) { main.textContent = detail(e); return; }
  runJob(main, j.id, "安裝反編譯工具", () => refreshHome());
}

// ------------------------------------------------------------------- log
async function showLog(main) {
  main.innerHTML = "";
  const files = R.status.logs || [];
  const pick = h("select", {}, files.map((f) => h("option", { value: f.path }, `${f.name}（${new Date(f.mtime * 1000).toLocaleString()}）`)));
  if (R.logPath) pick.value = R.logPath;
  const paste = h("textarea", { rows: 4, placeholder: "或把 godot.log 的內容貼在這裡", value: R.logText });
  const out = h("div");
  const sym = h("input", { class: "rsym", value: R.symptom, placeholder: "遊戲裡看到什麼問題？例如：打擊打不出去、選角色後卡住、沒有聲音" });
  const read = async (ai) => {
    R.logText = paste.value.trim(); R.logPath = R.logText ? "" : pick.value; R.symptom = sym.value.trim();
    out.innerHTML = ai ? '<span class="spin"></span> 讀取 log，並請 AI 判斷最可能是哪個模組…' : '<span class="spin"></span> 讀取 log…';
    const json = { path: R.logPath, text: R.logText, symptom: R.symptom };
    try { R.log = ai ? await rq("/triage", { method: "POST", json: { ...json, use_ai: true } }) : await rq("/logs", { method: "POST", json }); }
    catch (e) { out.textContent = detail(e); return; }
    drawLog(out);
  };
  main.append(h("section", { class: "panel" }, h("h2", {}, "1. 看遊戲 log：哪個模組出錯"),
    files.length ? h("div", { class: "row" }, "log 檔：", pick, h("button", { onclick: () => read(false) }, "讀取")) :
      h("p", { class: "muted" }, "沒找到 log 檔。找過：" + (R.status.log_dirs || []).slice(0, 3).join("、")),
    h("p", { class: "muted" }, "先開一次遊戲，讓壞掉的模組出錯，再關掉遊戲來讀。"),
    paste, h("div", { class: "row" }, h("button", { onclick: () => read(false) }, "分析貼上的內容")),
    h("div", { class: "row" }, h("strong", {}, "症狀："), sym,
      h("button", { onclick: () => read(false) }, "依症狀排序"),
      h("button", { class: "primary", onclick: () => read(true) }, "請 AI 判斷是哪個模組")),
    h("p", { class: "muted" }, "描述你在遊戲裡看到的問題，會把跟它有關的錯誤排到最前面。「請 AI 判斷」會把錯誤摘要送給 AI 設定裡的修復用模型。"),
    out));
  main.append(drawMods());
  if (files.length || R.logText) read(false);
}

const LV_CLS = { 3: "bad", 2: "warn", 1: "", 0: "" };

function drawLog(out) {
  out.innerHTML = "";
  const L = R.log;
  if (L.message) { out.append(h("p", { class: "muted" }, L.message)); return; }
  out.append(h("p", { class: "muted" }, `${L.source === "pasted" ? "貼上的內容" : L.source}：${L.total} 個錯誤區塊`));
  if (L.ai_error) out.append(h("p", { class: "warnbox" }, "AI 判斷失敗：" + L.ai_error + "。下面是照規則排的順序。"));
  const ai = L.ai && L.ai.ranking && L.ai.ranking.length ? L.ai : null;
  const aiBy = {};
  if (ai) {
    ai.ranking.forEach((x, i) => { aiBy[x.id] = { ...x, rank: i }; });
    const name = (id) => (L.by_mod.find((m) => m.id === id) || { name: id }).name;
    out.append(h("div", { class: "rai" }, h("strong", {}, `AI 判斷（${ai.model}）`),
      ai.advice ? h("p", {}, ai.advice) : "",
      h("ol", {}, ai.ranking.slice(0, 5).map((x) => h("li", {}, h("strong", {}, name(x.id)), ` ${x.likelihood}%：${x.reason}`)))));
  }
  if (!L.by_mod.length) out.append(h("p", {}, L.total ? "有錯誤，但看不出是哪個已安裝的模組造成的。可以展開下面的錯誤看看。" : "✓ log 裡沒有錯誤。"));
  else {
    const rows = ai ? [...L.by_mod].sort((a, b) => (aiBy[a.id] ? aiBy[a.id].rank : 99) - (aiBy[b.id] ? aiBy[b.id].rank : 99)) : L.by_mod;
    const hasSym = !!(L.symptom || "").trim();
    out.append(h("p", { class: "muted" }, hasSym ? `依「${L.symptom}」排序：最上面的最可能。找兇手的方法：先暫時停用最上面那個，重開遊戲試試；好了就是它。`
      : "依影響程度排序。輸入症狀可以排得更準。"));
    out.append(h("table", { class: "rtable" }, h("tr", {}, h("th", {}, "模組"), h("th", {}, "影響"), h("th", {}, "錯誤"), h("th", {}, "為什麼"), h("th", {})),
      rows.map((m) => h("tr", {},
        h("td", {}, h("strong", {}, m.name), m.name !== m.id ? h("div", { class: "muted" }, m.id) : "",
          aiBy[m.id] ? h("div", {}, h("span", { class: "tag warn" }, `AI：${aiBy[m.id].likelihood}%`)) : ""),
        h("td", {}, h("span", { class: "tag " + (LV_CLS[m.level] || "") }, m.severity || "")),
        h("td", {}, String(m.errors), h("div", { class: "muted" }, (m.kinds || []).map((k) => KIND_TXT[k] || k).join("、"))),
        h("td", { class: "msg" },
          m.root_cause ? h("div", {}, h("span", { class: "tag bad" }, "根源"), ` 後面 ${m.consequences} 個卡住的錯誤是它造成的`) : "",
          (m.matches || []).length ? h("div", {}, h("span", { class: "tag ok" }, "符合症狀：" + m.matches[0].labels.join("、")), " ", m.matches[0].message) : "",
          h("div", {}, m.reason || ""),
          (m.involved || []).length ? h("div", { class: "muted" }, `它修補了出錯堆疊上的 ${m.involved.map((x) => x.target).join("、")}`) : "",
          m.via_patch ? h("div", { class: "muted" }, "錯誤不在它自己的程式碼裡，是從它的 Harmony 修補追到的") : "",
          !(m.matches || []).length ? h("div", { class: "muted" }, m.worst || m.first) : ""),
        h("td", {}, R.mods.some((x) => x.id === m.id) ? h("button", { class: "small primary", onclick: () => importMod(m.id) }, "開始修復") : "",
          R.mods.some((x) => x.id === m.id) ? h("button", { class: "small", onclick: () => disableMod(m.id, out) }, "暫時停用") : "")))));
  }
  drawDisabled(out, L.disabled || []);
  if (L.blocks.length) out.append(h("details", {}, h("summary", {}, `全部錯誤（${L.blocks.length}）`), L.blocks.slice(0, 100).map(blockView)));
}

function drawDisabled(out, list) {
  if (!list.length) return;
  out.append(h("div", { class: "rdis" }, h("strong", {}, "暫時停用中的模組"),
    h("ul", {}, list.map((d) => h("li", {}, h("strong", {}, d.name || d.id), h("span", { class: "muted" }, `（${d.at}）`), " ",
      h("button", { class: "small", onclick: () => enableMod(d.id) }, "恢復"),
      !d.parked_exists ? h("span", { class: "warnbox" }, "停用的資料夾不見了") : "")))));
}

async function disableMod(id, out) {
  const m = R.mods.find((x) => x.id === id && x.source === "local") || R.mods.find((x) => x.id === id);
  if (m && m.source !== "local") {
    alert(`${m.name || id} 是創意工坊的模組，編輯器不會移動或改到它的檔案。\n\n要暫時關掉它：在遊戲裡「設定 → 模組設定」取消勾選後重開遊戲，或在 Steam 的遊戲屬性 → 工作坊取消勾選。`);
    return;
  }
  if (!confirm(`暫時停用 ${id}？\n會把它的資料夾從 mods 移到旁邊的 mods_disabled_by_sts2edit，不會刪除，之後可以按「恢復」放回來。請先關掉遊戲。`)) return;
  let r;
  try { r = await rq(`/mods/${encodeURIComponent(id)}/disable`, { method: "POST", json: {} }); }
  catch (e) { alert("停用失敗：" + detail(e)); return; }
  alert(`已停用 ${id}，重開遊戲試試看問題還在不在。${r.note ? "\n" + r.note : ""}`);
  await refreshHome();
}

async function enableMod(id) {
  try { await rq(`/mods/${encodeURIComponent(id)}/enable`, { method: "POST", json: {} }); }
  catch (e) { alert("恢復失敗：" + detail(e)); return; }
  await refreshHome();
}

function blockView(b) {
  return h("div", { class: "rblock" },
    h("div", {}, h("span", { class: "tag" }, KIND_TXT[b.kind] || b.kind), b.count > 1 ? h("span", { class: "tag" }, `×${b.count}`) : null, " ",
      b.mods && b.mods.length ? h("strong", {}, b.mods.join("、") + "：") : null, b.message),
    b.root_of && b.root_of.length ? h("div", {}, h("span", { class: "tag bad" }, "根源"), ` 第 ${b.root_of.join("、")} 行的卡住錯誤都是這個造成的`) : null,
    b.consequence_of ? h("div", { class: "muted" }, `連帶錯誤：這個動作在第 ${b.consequence_of} 行已經出錯，根源是 ${(b.root_mods || []).join("、") || "那個錯誤"}；先處理根源`) : null,
    b.patched_by && b.patched_by.length ? h("div", { class: "muted" }, "堆疊上的遊戲方法被這些模組修補：" + b.patched_by.map((x) => `${x.mod}（${x.target}）`).join("、")) : null,
    b.missing && b.missing.length ? h("div", { class: "muted" }, "遊戲裡找不到：" + b.missing.map((m) => `${m.type || ""}${m.member ? "." + m.member : ""}`).join("、")) : null,
    b.location ? h("div", {}, h("a", { href: "#", onclick: (e) => { e.preventDefault(); openFile(b.location.file, b.location.line); } }, `→ ${b.location.file}${b.location.line ? ":" + b.location.line : ""}`)) : null,
    h("details", {}, h("summary", { class: "muted" }, "原文"), h("pre", { class: "code log" }, b.text)));
}

function drawMods() {
  const sec = h("section", { class: "panel" }, h("h2", {}, "2. 打開一個已安裝的模組（修 BUG、改數值、換圖）"));
  if (!R.mods.length) { sec.append(h("p", { class: "muted" }, "mods 資料夾和創意工坊都沒有找到模組。")); return sec; }
  sec.append(h("table", { class: "rtable" }, h("tr", {}, h("th", {}, "模組"), h("th", {}, "版本"), h("th", {}, "來源"), h("th", {})),
    R.mods.map((m) => h("tr", { class: m.active === false ? "dim" : "" },
      h("td", {}, h("strong", {}, m.name || m.id), m.author ? h("span", { class: "muted" }, " · " + m.author) : null,
        m.repaired ? h("span", { class: "tag warn" }, "你的修正版") : null,
        m.upstream_changed ? h("div", { class: "warnbox" }, "作者已經更新了創意工坊的版本。可以先「還原原版」試試新版，還壞的話再重新修。") : null,
        m.note ? h("div", { class: "muted" }, m.note) : null),
      h("td", {}, m.version || ""), h("td", {}, SRC_TXT[m.source] || m.source, m.workshop_item ? h("div", { class: "muted" }, m.workshop_item) : null),
      h("td", {}, m.dll || m.pck ? h("button", { class: "small", onclick: () => openInstalled(m.id) }, m.workspace || m.repaired ? "打開" : "開始修復") : h("span", { class: "muted" }, "沒有 dll 也沒有 pck"))))));
  return sec;
}

// Open an installed mod: its workspace if there is one, else back it up and decompile it first.
async function openInstalled(id) {
  const dlg = $("#repairDlg");
  if (!dlg.open) dlg.showModal();
  const existing = await rq("/workspaces").catch(() => []);
  const ws = existing.find((w) => w.mod.id === id);
  if (ws) { await openWorkspace(ws.id); return; }
  const main = h("div", { class: "rmain" });
  const side = shell(main, "打開模組：" + id);
  try { R.status = await rq("/status"); drawStatus(side); } catch (_) { /* shown by the import error */ }
  await importMod(id, true);
}

async function importMod(id, fresh) {
  if (!fresh) {
    const existing = await rq("/workspaces").catch(() => []);
    const ws = existing.find((w) => w.mod.id === id);
    if (ws && !confirm(`用遊戲裡現在的 ${id} 重新備份並反編譯？改過的程式碼會另存一份，換過的圖會保留。`)) return;
  }
  const dlg = $("#repairDlg");
  if (!dlg.open) dlg.showModal();
  let main = document.querySelector("#repairBox .rmain");
  if (!main) { main = h("div", { class: "rmain" }); shell(main, "重新反編譯：" + id); }
  main.innerHTML = "";
  let j;
  try { j = await rq("/workspaces", { method: "POST", json: { mod_id: id } }); }
  catch (e) {
    main.append(h("p", { class: "warnbox" }, detail(e)));
    if (/ilspycmd/.test(e.message)) main.append(h("p", { class: "muted" }, "左邊「反編譯工具」按「安裝 ilspycmd」之後再打開一次。"));
    return;
  }
  runJob(main, j.id, `備份並反編譯 ${id}`, (job) => { if (job.status === "succeeded") openWorkspace(j.workspace); });
}

// ------------------------------------------------------------------ jobs
function runJob(host, id, label, done) {
  const title = h("h3", {}, h("span", { class: "spin" }), " " + label + "…");
  const steps = h("ul", { class: "steps" });
  const log = h("pre", { class: "code log" });
  const result = h("div");
  host.append(h("section", { class: "panel" }, title, steps, result, h("details", { open: true }, h("summary", {}, "輸出記錄"), log)));
  let since = 0;
  clearTimeout(R.timer);
  const poll = async () => {
    let j;
    try { j = await api(`/api/build/jobs/${id}?since=${since}`); } catch (e) { result.textContent = e.message; return; }
    since = j.next;
    steps.innerHTML = "";
    j.steps.forEach((s) => steps.append(h("li", { class: s.status }, h("b", {}, STEP_ICON[s.status] || "○"), " ", s.label)));
    if (j.lines.length) { log.append(document.createTextNode(j.lines.join("\n") + "\n")); log.scrollTop = log.scrollHeight; }
    if (j.status === "running") { R.timer = setTimeout(poll, 600); return; }
    title.innerHTML = "";
    title.append(j.status === "succeeded" ? h("span", { style: "color:var(--ok)" }, "✓ " + label + "完成") : h("span", { style: "color:var(--danger)" }, "✕ " + label + "失敗"));
    for (const n of j.notes || []) result.append(h("p", { class: "warnbox" }, n));
    if (j.installed_to) result.append(h("p", {}, `已安裝到 ${j.installed_to}。重新啟動殺戮尖塔2就會載入修正版。`));
    if (done) done(j);
  };
  poll();
}

// ------------------------------------------------------------- workspace
// What the game loads now, compared with this workspace (someone may have put another version in).
function installedNote(w) {
  const n = w.installed_now || {};
  const where = `${n.name || w.mod.name || w.mod.id}${n.version ? " " + n.version : ""}（${SRC_TXT[n.source] || n.source || ""}）`;
  if (n.state === "other") {
    return h("div", { class: "warnbox" },
      h("p", {}, `遊戲現在載入的 ${where} 跟這裡打開的不是同一份，可能是作者更新的版本，或你自己放回去的。這裡的修改還在，但沒有在遊戲裡。`),
      h("p", { class: "muted" }, "想改新的那份：按「改用遊戲裡這份」，會重新備份和反編譯，換過的圖保留，改過的程式碼另存一份。想用你這裡改的蓋過它：照常按安裝，會先備份遊戲裡那份。"),
      h("button", { class: "primary small", onclick: () => importMod(w.mod.id) }, "改用遊戲裡這份"));
  }
  if (n.state === "original" && w.installed_to) {
    return h("p", { class: "muted" }, `你改過的版本已經不在遊戲裡，遊戲載入的是原版 ${where}。`);
  }
  return "";
}

// An installed mod opens in the main window, laid out like your own mods: its
// cards, relics, events... on the left, AI changes on top, the chosen item below.
// R.sel is what the editor shows: {type: "item", id} | {type: "file", path, line} | {type: "art"} | {type: "diag"} | null
function showWsView(on) {
  $("#app").hidden = on;
  $("#wsApp").hidden = !on;
  for (const id of ["#btnSettings", "#btnExport"]) $(id).hidden = on;
  R.view = on ? "ws" : "";
  if (!on) { R.ws = null; localStorage.setItem("sts2view", "project"); }
}

function closeWsView() { if (R.view === "ws") showWsView(false); }

async function reopenWorkspace() {
  const id = localStorage.getItem("sts2ws");
  if (localStorage.getItem("sts2view") !== "ws" || !id) return false;
  return openWorkspace(id, { quiet: true });
}

function wsBuildButton() {
  if (!R.ws) return;
  if (R.ws.code !== false) build(true); else installArt();
}

async function openWorkspace(wid, opts = {}) {
  const prevId = R.ws && R.ws.id;
  let w;
  try { w = await rq(`/workspaces/${wid}`); } catch (e) { if (!opts.quiet) alert(detail(e)); return false; }
  if ($("#repairDlg").open) $("#repairDlg").close();
  R.ws = w; R.prop = null;
  if (prevId !== wid) { R.sel = null; R.ctQuery = ""; R.diag = null; R.contents = null; R.ctImages = null; R.ctSaved = ""; R.aiMode = ""; }
  showWsView(true);
  localStorage.setItem("sts2view", "ws");
  localStorage.setItem("sts2ws", wid);
  $("#curMod").textContent = w.mod.name || w.mod.id;
  drawWsSide();
  drawWsMain();
  loadContents();
  if (w.code !== false) refreshDiag();
  return true;
}

function wsCounts(w) {
  return { art: Object.keys(w.art || {}).length, text: Object.values(w.text || {}).reduce((a, v) => a + Object.keys(v).length, 0) };
}

function drawWsSide() {
  const w = R.ws, m = w.mod, code = w.code !== false;
  const side = $("#wsSide");
  side.innerHTML = "";
  const n = wsCounts(w);
  const search = h("input", { class: "wssearch", placeholder: "搜尋名稱或類別", value: R.ctQuery || "" });
  search.oninput = () => { R.ctQuery = search.value; drawGroups(); };
  side.append(
    h("div", { class: "wshead" },
      h("strong", {}, m.name || m.id),
      h("span", { class: "muted small" }, `${m.id} · ${m.version || ""} · ${SRC_TXT[m.source] || m.source}${m.author ? " · " + m.author : ""}`),
      h("div", { class: "row" }, h("span", { class: "tag" + (w.status === "broken" ? " warn" : "") }, ST_TXT[w.status] || w.status),
        n.art ? h("span", { class: "tag" }, `換了 ${n.art} 張圖`) : null,
        n.text ? h("span", { class: "tag" }, `改了 ${n.text} 段文字`) : null),
      w.installed_to && (w.installed_now || {}).state !== "other" ? h("span", { class: "muted small" }, "你的版本裝在：" + w.installed_to) : ""),
    search,
    h("div", { id: "wsGroups" }, h("p", { class: "muted" }, h("span", { class: "spin" }), " 讀取模組內容…")),
    h("section", {}, h("h3", {}, "圖片"), h("ul", {}, sideLi("art", h("span", { class: "ttl", id: "wsArtCount" }, "全部圖片"), () => selectWs({ type: "art" })))),
    code ? h("section", {}, h("h3", {}, "檢查結果"), h("ul", { id: "wsIssues", class: "issues" }, h("li", { class: "info" }, "檢查中…"))) : null,
    code ? h("section", {}, h("details", { open: !!(R.sel && R.sel.type === "file") },
      h("summary", {}, `程式碼（${w.files.length} 個檔）`),
      h("ul", {}, w.files.map((f) => sideLi("file:" + f.path,
        [f.changed ? h("b", { style: "color:var(--accent)" }, "●") : null, h("span", { class: "ttl", title: f.path }, f.path)],
        () => openFile(f.path), "small"))))) : h("p", { class: "muted" }, "這個模組沒有 dll，只有資源：可以改文字、換圖。"));
  markSel();
}

function sideLi(key, kids, onclick, cls) {
  return h("li", { "data-key": key, class: cls || "", onclick }, kids);
}

function selKey(sel) {
  if (!sel) return "";
  return sel.type === "item" ? "item:" + sel.id : sel.type === "file" ? "file:" + sel.path : sel.type;
}

function markSel() {
  const k = selKey(R.sel);
  document.querySelectorAll("#wsSide li[data-key]").forEach((li) => li.classList.toggle("sel", li.dataset.key === k));
}

function selectWs(sel) {
  R.sel = sel;
  R.ctSaved = "";
  markSel();
  drawAiTarget();
  renderSel();
}

function drawWsMain() {
  const w = R.ws, m = w.mod, code = w.code !== false;
  const main = $("#wsMain");
  main.innerHTML = "";
  const n = wsCounts(w);
  const codeChanged = w.files.some((f) => f.changed);
  const bar = h("div", { class: "row" },
    code ? h("button", { onclick: () => build(false) }, "編譯檢查") : null,
    code ? h("button", { class: "primary", onclick: () => build(true) }, "編譯並安裝到遊戲") : null,
    (n.art || n.text) && (!code || !codeChanged) ? h("button", { class: code ? "" : "primary", onclick: installArt, title: "不用編譯，只把換好的圖和改好的文字裝進遊戲" }, code ? "只裝新圖和文字（不編譯）" : "安裝到遊戲") : null,
    w.installed_to && ["ours", "unknown", undefined].includes((w.installed_now || {}).state) ? h("button", { onclick: restore }, "還原原版") : null,
    code ? h("button", { onclick: () => importMod(m.id) }, "重新反編譯") : null,
    h("span", { class: "grow" }),
    h("span", { class: "muted small" }, "改好的版本只裝在你自己的 mods 資料夾，不會改到創意工坊的原檔。"),
    h("button", { class: "danger small", onclick: async () => {
      if (!confirm("刪除這個工作區（反編譯出來的程式、你的修改和換過的圖）？原本的模組不受影響。")) return;
      try {
        await rq(`/workspaces/${w.id}`, { method: "DELETE" });
        showWsView(false);
        if (!(await loadProjects())) openModPicker();
      } catch (e) { alert(detail(e)); }
    } }, "刪除工作區"));
  const jobHost = h("div");
  R.jobHost = jobHost;
  main.append(bar, installedNote(w), jobHost);
  if (code) main.append(aiPanel());
  main.append(h("section", { class: "panel", id: "wsEditor" }));
  renderSel();
}

// The editor panel: the chosen item, file, the pictures or the problems.
function renderSel() {
  const sec = $("#wsEditor");
  if (!sec) return;
  const sel = R.sel;
  if (sel && sel.type === "file") { openFile(sel.path, sel.line); return; }
  sec.innerHTML = "";
  if (sel && sel.type === "art") { loadArt(sec); return; }
  if (sel && sel.type === "diag") { drawDiag(sec); return; }
  if (sel && sel.type === "item") {
    if (!R.contents) { sec.append(h("p", { class: "muted" }, h("span", { class: "spin" }), " 讀取中…")); return; }
    const it = R.contents.items.find((x) => x.id === sel.id);
    if (it) { drawItem(sec, it); return; }
    R.sel = null;
  }
  sec.append(h("p", { class: "muted" }, R.ws.code !== false
    ? "從左邊選一個卡片、遺物或事件來編輯，或用上面的 AI 修改。"
    : "從左邊選一個卡片、遺物或事件來改文字和圖片。"));
  if (R.contents) sec.append(contentsSummary(R.contents));
}

async function refreshDiag() {
  const wid = R.ws.id;
  let D;
  try { D = await rq(`/workspaces/${wid}/diagnose`, { method: "POST", json: { log_path: R.logPath, log_text: R.logText } }); }
  catch (e) { const ul = $("#wsIssues"); if (ul) { ul.innerHTML = ""; ul.append(h("li", { class: "warn" }, detail(e))); } return; }
  if (!R.ws || R.ws.id !== wid) return;
  R.diag = D;
  const ul = $("#wsIssues");
  if (!ul) return;
  ul.innerHTML = "";
  const lb = R.ws.last_build || {};
  const rows = [];
  if (D.compile.length) rows.push(["error", `編譯錯誤 ${D.compile.length} 個`]);
  if ((D.stale_compile || []).length) rows.push(["warn", "上次的編譯錯誤已改掉，要再編譯檢查"]);
  if (D.runtime.length) rows.push(["error", `遊戲 log 裡的錯誤 ${D.runtime.length} 個`]);
  if (D.issues.length) rows.push(["warn", `和目前遊戲對不上 ${D.issues.length} 處`]);
  if (!rows.length) rows.push(["info", !lb.status ? "還沒編譯過，按「編譯檢查」" : lb.status === "succeeded" ? "上次編譯沒有錯誤" : "上次編譯失敗，看編譯輸出"]);
  for (const [cls, text] of rows) ul.append(h("li", { class: cls, "data-key": "diag", onclick: () => selectWs({ type: "diag" }) }, text));
  markSel();
  if (R.sel && R.sel.type === "diag") renderSel();
}

async function installArt() {
  const host = R.jobHost; host.innerHTML = "";
  host.append(h("p", {}, h("span", { class: "spin" }), " 重新打包 pck 並安裝…"));
  try {
    const r = await rq(`/workspaces/${R.ws.id}/install-art`, { method: "POST" });
    await openWorkspace(R.ws.id);
    R.jobHost.append(h("section", { class: "panel" }, h("p", {}, "✓ " + r.message), h("pre", { class: "code log" }, (r.log || []).join("\n"))));
  } catch (e) { host.innerHTML = ""; host.append(h("p", { class: "warnbox" }, detail(e))); }
}

// ------------------------------------------------------------- pictures
const FIT_TXT = { cover: "填滿（多的裁掉）", contain: "完整放入（空白透明）", stretch: "拉伸成原尺寸" };

// v comes from /images and changes whenever the picture does, so the browser
// keeps thumbnails until then; without it the server says no-cache.
function previewUrl(id, which, max, v) {
  const q = new URLSearchParams({ id, which: which || "current", max: String(max || 0) });
  if (v) q.set("v", v);
  if (token()) q.set("token", token());
  return `/api/repair/workspaces/${R.ws.id}/images/preview?${q}`;
}

// Thumbnails load when they come near the screen, a few at a time, so a mod
// with hundreds of pictures doesn't fire hundreds of requests at once.
const IMGQ = { active: 0, max: 4, waiting: [] };
function pumpImgs() {
  while (IMGQ.active < IMGQ.max && IMGQ.waiting.length) {
    const img = IMGQ.waiting.shift();
    if (!img.isConnected) { if (imgObserver) imgObserver.observe(img); continue; }
    IMGQ.active++;
    const done = () => { IMGQ.active--; pumpImgs(); };
    img.addEventListener("load", done, { once: true });
    img.addEventListener("error", done, { once: true });
    img.src = img.dataset.src;
  }
}
const imgObserver = typeof IntersectionObserver === "function"
  ? new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) { imgObserver.unobserve(e.target); IMGQ.waiting.push(e.target); }
    pumpImgs();
  }, { rootMargin: "300px" })
  : null;
function lazyImg(src, attrs) {
  const img = h("img", Object.assign({}, attrs, { "data-src": src }));
  if (imgObserver) imgObserver.observe(img); else img.src = src;
  return img;
}

async function loadArt(sec, keepFilter) {
  let r;
  try { r = await rq(`/workspaces/${R.ws.id}/images`); } catch (e) { sec.lastChild.replaceWith(h("p", {}, detail(e))); return; }
  sec.innerHTML = "";
  sec.append(h("h2", {}, "圖片"));
  if (r.message) { sec.append(h("p", { class: "muted" }, r.message)); return; }
  if (!r.images.length) { sec.append(h("p", { class: "muted" }, `${r.pck} 裡沒有找到圖片。`)); return; }
  const fit = h("select", {}, Object.entries(FIT_TXT).map(([k, v]) => h("option", { value: k }, v)));
  fit.value = R.fit || "cover";
  fit.onchange = () => { R.fit = fit.value; };
  const filter = h("input", { placeholder: "搜尋檔名或資料夾", value: keepFilter || "", style: "max-width:240px" });
  const grid = h("div", { class: "imggrid" });
  const status = h("span", { class: "muted" });
  let showAll = false;
  const draw = () => {
    const q = filter.value.trim().toLowerCase();
    const list = r.images.filter((it) => !q || it.id.toLowerCase().includes(q));
    grid.innerHTML = "";
    const shown = showAll ? list : list.slice(0, 48);
    for (const it of shown) grid.append(imgCard(it, fit, status, () => loadArt(sec, filter.value)));
    if (list.length > shown.length) grid.append(h("button", { class: "small", onclick: () => { showAll = true; draw(); } }, `顯示全部 ${list.length} 張`));
  };
  filter.oninput = draw;
  const n = r.images.filter((x) => x.replaced).length;
  sec.append(h("p", { class: "muted" }, `${r.pck} 裡有 ${r.images.length} 張圖${n ? `，換了 ${n} 張` : ""}。上傳的圖會自動縮放成原圖的尺寸。`
      + "換好後按上面的「安裝到遊戲」或「編譯並安裝到遊戲」才會進遊戲；原本的 pck 有備份，「還原原版」或「還原這張」都能改回來。"),
    h("div", { class: "row" }, "尺寸不同時：", fit, filter, status), grid);
  draw();
}

function imgCard(it, fit, status, reload) {
  const file = h("input", { type: "file", accept: "image/*", hidden: true });
  file.onchange = async () => {
    if (!file.files.length) return;
    const fd = new FormData();
    fd.append("id", it.id); fd.append("fit", fit.value); fd.append("file", file.files[0]);
    status.textContent = "上傳中…";
    try { await rq(`/workspaces/${R.ws.id}/images/replace`, { method: "POST", body: fd }); status.textContent = `已換掉 ${it.label}`; reload(); }
    catch (e) { status.textContent = detail(e); }
  };
  const pic = it.previewable || it.replaced
    ? lazyImg(previewUrl(it.id, "current", 240, it.v), { alt: it.label, title: "按一下看原圖", onclick: () => window.open(previewUrl(it.id, "original", 0, it.v), "_blank") })
    : h("div", { class: "noprev" }, "顯示卡壓縮格式，無法預覽");
  return h("figure", { class: "imgcard" + (it.replaced ? " changed" : "") }, pic,
    h("figcaption", {}, h("strong", { title: it.id }, it.label), h("div", { class: "muted" }, `${it.width}×${it.height} · ${it.format || ""}`),
      it.folder ? h("div", { class: "muted small" }, it.folder) : null,
      h("div", { class: "row" },
        h("button", { class: "small", onclick: () => file.click() }, it.replaced ? "再換一次" : "換圖"),
        it.replaced ? h("button", { class: "small", onclick: async () => {
          try { await rq(`/workspaces/${R.ws.id}/images/reset`, { method: "POST", json: { id: it.id } }); reload(); } catch (e) { status.textContent = detail(e); }
        } }, "還原這張") : null),
      file));
}

function drawDiag(sec) {
  sec.innerHTML = ""; sec.append(h("h2", {}, "檢查結果"));
  const D = R.diag;
  if (!D) { sec.append(h("p", { class: "muted" }, h("span", { class: "spin" }), " 檢查中…")); return; }
  const link = (file, line) => file ? h("a", { href: "#", onclick: (e) => { e.preventDefault(); openFile(file, line); } }, `${file}${line ? ":" + line : ""}`) : null;
  const lb = R.ws.last_build || {};
  if (!lb.status) sec.append(h("p", { class: "muted" }, "還沒編譯過。按「編譯檢查」看這個模組對你目前的遊戲有哪些編譯錯誤。"));
  if (D.compile.length) sec.append(h("h4", {}, `編譯錯誤（${D.compile.length}）`), h("ul", { class: "errlist" }, D.compile.slice(0, 60).map((e) =>
    h("li", {}, h("div", {}, e.code ? h("code", {}, e.code) : null, " ", e.message), h("div", { class: "muted" }, link(e.file, e.line)), e.source ? h("pre", { class: "code src" }, e.source) : null))));
  else if (lb.status && !(D.stale_compile || []).length) sec.append(h("p", {}, lb.status === "succeeded" ? "✓ 上次編譯沒有錯誤。" : "上次編譯失敗，但不是程式碼的錯誤，請看編譯的輸出記錄。"));
  for (const c of D.cleaned || []) sec.append(h("p", { class: "muted" }, "已自動修正反編譯瑕疵：" + c));
  if ((D.stale_compile || []).length) sec.append(h("p", { class: "warnbox" }, `上次編譯的 ${D.stale_compile.length} 個錯誤所在的程式碼已經改掉了（${D.stale_compile.map((e) => e.file + ":" + e.line).join("、")}）。按「編譯檢查」看現在還剩哪些。`));
  if (D.runtime.length) sec.append(h("h4", {}, `遊戲 log 裡這個模組的錯誤（${D.runtime.length}）`), ...D.runtime.slice(0, 30).map(blockView));
  else sec.append(h("p", { class: "muted" }, R.log ? "目前讀的 log 裡沒有這個模組的錯誤。" : "還沒讀遊戲 log（上面的「看遊戲 log」）。"));
  if (D.issues.length) sec.append(h("h4", {}, `和目前遊戲對不上的地方（${D.issues.length}）`), h("p", { class: "muted" }, "這些是編譯器抓不到、要到遊戲裡才會出錯的寫法，例如 Harmony 修補的目標和用名字找的欄位。"),
    h("ul", { class: "errlist" }, D.issues.map((i) => h("li", {}, h("div", {}, i.message), h("div", { class: "muted" }, link(i.file, i.line))))));
  else if (!D.metadata_ready) sec.append(h("p", { class: "muted" }, "沒辦法讀遊戲的 dll，所以跳過 Harmony 和反射名稱的檢查。"));
  if (R.ws.code !== false) sec.append(h("div", { class: "row" }, h("button", { onclick: () => focusAi("fix") }, "請 AI 依這些錯誤修")));
}

async function build(install) {
  const host = R.jobHost; host.innerHTML = "";
  let j;
  try { j = await rq(`/workspaces/${R.ws.id}/build`, { method: "POST", json: { install } }); } catch (e) { host.append(h("p", { class: "warnbox" }, detail(e))); return; }
  runJob(host, j.id, install ? "編譯並安裝" : "編譯檢查", (job) => {
    const wid = R.ws.id;
    const again = h("div", { class: "row" });
    if (job.report_text) again.append(h("button", { onclick: async (ev) => {
      try { await navigator.clipboard.writeText(job.report_text); ev.target.textContent = "已複製"; }
      catch (_) { const t = h("textarea", { rows: 8, value: job.report_text }); ev.target.after(t); t.select(); }
    } }, "複製報告"));
    again.append(h("button", { class: "primary", onclick: () => openWorkspace(wid) }, job.status === "succeeded" ? "好" : "看錯誤"));
    host.querySelector(".panel").append(again);
  });
}

async function restore() {
  const m = R.ws.mod;
  const msg = m.source === "workshop" ? "移除你的修正版，遊戲會改回載入創意工坊的原版。" : "把修正版換回修復前備份的原檔。";
  if (!confirm(msg + "\n工作區的程式碼會保留。")) return;
  try { const r = await rq(`/workspaces/${R.ws.id}/restore`, { method: "POST" }); alert(r.message || "已還原。"); } catch (e) { alert(detail(e)); }
  openWorkspace(R.ws.id);
}

// ------------------------------------------------------- AI change / fix
// Same idea as "AI 生成" for your own mods: pick what to change, describe it.
const AI_MODES = {
  item: { label: "修改目前選取的", button: "修改", hint: "想怎麼改？例如「傷害改成 6、升級加 2」「每回合只觸發一次」。" },
  modify: { label: "照描述修改整個模組", button: "修改", hint: "想怎麼改？例如「鋼鐵之心太強了，傷害改成 6」「所有遺物的金幣減半」。編輯器會從名字找出相關的檔案。" },
  fix: { label: "修復 BUG", button: "修復", hint: "可以寫你在遊戲裡看到的狀況，例如「拿到遺物後沒反應」，也可以留空。AI 會看編譯錯誤、遊戲 log 和檢查結果。" },
};

function aiTarget() {
  const sel = R.sel;
  if (sel && sel.type === "file") return { file: sel.path, name: sel.path.split("/").pop() };
  if (sel && sel.type === "item" && R.contents) {
    const it = R.contents.items.find((x) => x.id === sel.id);
    if (it && it.file) return { file: it.file, name: ctTitle(it), cls: it.class };
    if (it) return { file: "", name: ctTitle(it), textOnly: true };
  }
  return null;
}

function aiPanel() {
  const ins = h("textarea", { id: "rAiText", rows: 3 });
  const useLog = h("input", { type: "checkbox", checked: true });
  const logLabel = h("label", { title: "修 BUG 時一起看遊戲 log" }, useLog, " 一起看遊戲 log");
  const radios = h("div", { class: "row", id: "rAiModes" });
  const go = h("button", { class: "primary" });
  const out = h("div");
  const ask = async () => {
    const mode = R.aiMode || "modify";
    const t = aiTarget();
    if (mode !== "fix" && !ins.value.trim()) { out.innerHTML = ""; out.append(h("p", { class: "warnbox" }, "請先寫想怎麼改。")); return; }
    if (mode === "item" && !(t && t.file)) { out.innerHTML = ""; out.append(h("p", { class: "warnbox" }, t ? "這一項只有文字、沒有程式碼，文字請直接在下面改。" : "先從左邊選一項。")); return; }
    go.disabled = true;
    out.innerHTML = mode === "fix" ? '<span class="spin"></span> AI 正在看程式碼，每個有問題的檔案問一次，可能要幾分鐘…'
      : '<span class="spin"></span> AI 正在找相關的程式並提出修改…';
    const instructions = mode === "item" ? `「${t.name}」${t.cls ? `（${t.cls}）` : ""}：${ins.value}` : ins.value;
    try {
      R.prop = await rq(`/workspaces/${R.ws.id}/ai-fix`, { method: "POST",
        json: { mode: mode === "fix" ? "fix" : "modify", instructions, use_log: useLog.checked, log_path: R.logPath, log_text: R.logText,
          files: mode === "item" ? [t.file] : [] } });
      drawProposal(out);
    } catch (e) { out.innerHTML = ""; out.append(h("p", { class: "warnbox" }, detail(e))); }
    go.disabled = false;
  };
  go.onclick = ask;
  R.aiDraw = () => {
    const t = aiTarget();
    if (!R.aiMode) R.aiMode = t && t.file ? "item" : "modify";
    if (R.aiMode === "item" && !(t && t.file)) R.aiMode = "modify";
    radios.innerHTML = "";
    for (const [k, v] of Object.entries(AI_MODES)) {
      const disabled = k === "item" && !(t && t.file);
      const label = k === "item" ? `${v.label}：${t ? t.name : "（先從左邊選一項）"}${t && t.textOnly ? "（只有文字）" : ""}` : v.label;
      const rb = h("input", { type: "radio", name: "rAiMode", value: k, checked: R.aiMode === k, disabled });
      rb.onchange = () => { R.aiMode = k; R.aiDraw(); };
      radios.append(h("label", { class: disabled ? "muted" : "" }, rb, " ", label));
    }
    ins.placeholder = AI_MODES[R.aiMode].hint;
    go.textContent = AI_MODES[R.aiMode].button;
    logLabel.hidden = R.aiMode !== "fix";
  };
  R.aiDraw();
  return h("section", { class: "panel", id: "rAi" }, h("h2", {}, "AI 修改"), radios, ins,
    h("div", { class: "row" }, go, logLabel,
      S.cfg ? h("span", { class: "muted" }, `模型：${S.cfg.repair_model || "未設定"}（推理：${({ default: "模型預設", off: "關閉", low: "低", medium: "中", high: "高" })[S.cfg.repair_reasoning] || S.cfg.repair_reasoning || "預設"}） `,
        h("a", { href: "#", onclick: (e) => { e.preventDefault(); openAISettings(); } }, "換模型")) : ""),
    h("p", { class: "muted small" }, "AI 只會提出修改，你勾選並按套用之前不會動到程式碼。"), out);
}

function drawAiTarget() { if (R.aiDraw && $("#rAiModes")) R.aiDraw(); }

function focusAi(mode) {
  if (!$("#rAiText")) return;
  if (mode) R.aiMode = mode;
  drawAiTarget();
  $("#rAi").scrollIntoView({ block: "start" });
  $("#rAiText").focus();
}

function drawProposal(out) {
  out.innerHTML = "";
  const P = R.prop;
  if (P.mode === "modify") {
    if ((P.matched || []).length) out.append(h("p", { class: "muted" }, "從模組的文字找到：" + P.matched.map((x) => `${x.text}（${x.key}）`).join("、")));
    if ((P.files || []).length) out.append(h("p", { class: "muted" }, "看了這些檔案：" + P.files.join("、") + (P.pick_note ? `。${P.pick_note}` : "")));
  }
  if (P.summary) out.append(h("p", { style: "white-space:pre-wrap" }, P.summary));
  for (const u of P.unresolved || []) out.append(h("p", { class: "warnbox" }, "沒把握的地方：" + u));
  for (const f of P.failures || []) out.append(h("p", { class: "warnbox" }, `${f.files.join("、")}：AI 這次沒回好，${f.error}。可以再按一次重試。`));
  if (!P.edits || !P.edits.length) return;
  const boxes = [];
  out.append(...P.edits.map((e) => {
    const cb = h("input", { type: "checkbox", checked: !e.error, disabled: !!e.error });
    boxes.push([cb, e.index]);
    return h("div", { class: "redit" + (e.error ? " bad" : "") },
      h("label", { class: "row" }, cb, h("strong", {}, `${e.file}${e.line ? ":" + e.line : ""}`), h("span", {}, e.reason)),
      e.error ? h("p", { class: "warnbox" }, "這個修改套不上：" + e.error) : h("pre", { class: "code diff" }, e.diff.split("\n").map((l) =>
        h("span", { class: l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : "" }, l + "\n"))));
  }));
  const status = h("span", { class: "muted" });
  out.append(h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
    const idx = boxes.filter(([cb]) => cb.checked).map(([, i]) => i);
    if (!idx.length) { status.textContent = "沒有勾選任何修改。"; return; }
    try {
      await rq(`/workspaces/${R.ws.id}/apply`, { method: "POST", json: { proposal_id: P.id, edits: idx } });
      R.prop = null;
      await openWorkspace(R.ws.id);
      R.jobHost.append(h("p", { class: "warnbox" }, `已套用 ${idx.length} 個修改。接著按「編譯檢查」或「編譯並安裝到遊戲」。不滿意可以在編輯區按「復原上一步」。`));
    } catch (e) { status.textContent = detail(e); }
  } }, "套用勾選的修改"), status));
}

// --------------------------------------------------------------- editor
async function openFile(path, line) {
  const sec = $("#wsEditor");
  if (!sec) return;
  if (!(R.sel && R.sel.type === "file" && R.sel.path === path)) { R.sel = { type: "file", path, line }; R.ctSaved = ""; markSel(); drawAiTarget(); }
  R.sel.line = line;
  const det = document.querySelector("#wsSide details");
  if (det) det.open = true;
  let f;
  try { f = await rq(`/workspaces/${R.ws.id}/file?path=${encodeURIComponent(path)}`); } catch (e) { sec.innerHTML = ""; sec.append(h("p", { class: "warnbox" }, detail(e))); return; }
  if (!(R.sel && R.sel.type === "file" && R.sel.path === path)) return;   // something else was picked meanwhile
  const ta = h("textarea", { class: "rcode", spellcheck: "false", rows: 28, value: f.text });
  const status = h("span", { class: "muted" });
  sec.innerHTML = "";
  sec.append(h("h2", {}, "程式碼：" + path),
    h("div", { class: "row" },
      h("button", { class: "primary", onclick: async () => {
        try { await rq(`/workspaces/${R.ws.id}/file`, { method: "PUT", json: { path, text: ta.value } }); status.textContent = "已儲存"; }
        catch (e) { status.textContent = detail(e); }
      } }, "儲存"),
      h("button", { onclick: async () => {
        try { await rq(`/workspaces/${R.ws.id}/undo`, { method: "POST" }); await openWorkspace(R.ws.id); } catch (e) { status.textContent = detail(e); }
      } }, "復原上一步"),
      f.original !== null && f.original !== f.text ? h("button", { onclick: async () => {
        if (!confirm("把這個檔案改回剛反編譯出來的樣子？")) return;
        try { await rq(`/workspaces/${R.ws.id}/reset-file`, { method: "POST", json: { path } }); openFile(path); } catch (e) { status.textContent = detail(e); }
      } }, "改回反編譯原樣") : null,
      status),
    ta);
  if (line) {
    const pos = f.text.split("\n").slice(0, line - 1).join("\n").length + (line > 1 ? 1 : 0);
    ta.focus(); ta.setSelectionRange(pos, pos);
    ta.scrollTop = Math.max(0, (line - 5) * 18);
    sec.scrollIntoView({ block: "start" });
  }
}

window.addEventListener("DOMContentLoaded", () => {
  $("#btnRepair").onclick = openRepair;
});
