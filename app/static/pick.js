"use strict";
// One place to choose what to work on: your own mods (the editor's projects)
// and the mods installed in the game (Workshop and mods folder). Picking an
// installed mod decompiles it once into a workspace, where it can be changed
// (AI by description, by hand, pictures) or repaired.
// Uses helpers from app.js (h, $, api, S, loadProject, newProjectDialog,
// importDialog) and repair.js (openInstalled, openRepair, detail, SRC_TXT).

const PICK = { mods: null, modsErr: "", wss: [] };

async function openModPicker() {
  const dlg = $("#pickDlg");
  if (!dlg.open) dlg.showModal();
  const box = $("#pickBox");
  box.innerHTML = "";
  box.append(h("p", {}, h("span", { class: "spin" }), " 讀取模組…"));
  let projects = [];
  try { projects = await api("/api/projects"); S.projects = projects; } catch (e) { box.textContent = e.message; return; }
  PICK.mods = null; PICK.modsErr = "";
  try { PICK.mods = await api("/api/repair/mods"); } catch (e) { PICK.modsErr = detail(e); }
  try { PICK.wss = await api("/api/repair/workspaces"); } catch (_) { PICK.wss = []; }
  drawPicker(projects);
}

function drawPicker(projects) {
  const box = $("#pickBox");
  box.innerHTML = "";
  const close = () => $("#pickDlg").close();
  box.append(h("div", { class: "row" }, h("h3", { style: "margin:0" }, "選擇模組"), h("span", { class: "grow" }),
    h("button", { onclick: close }, "關閉")));

  // ---- own projects
  const own = h("section", { class: "picksec" }, h("h4", {}, "我做的模組"),
    h("div", { class: "row" },
      h("button", { class: "small", onclick: () => { close(); newProjectDialog(); } }, "＋ 新增模組"),
      h("button", { class: "small", onclick: () => { close(); importDialog(); } }, "匯入模組（zip 或資料夾）")));
  if (!projects.length) own.append(h("p", { class: "muted" }, "還沒有。按「新增模組」開始做自己的事件、卡片和遺物。"));
  else own.append(h("ul", { class: "rlist picklist" }, projects.map((p) =>
    h("li", { class: p.key === S.key && R.view !== "ws" ? "sel" : "", onclick: async () => { close(); S.sel = null; await loadProject(p.key); } },
      h("strong", {}, p.name || p.id), " ", h("span", { class: "muted" }, `${p.id} · ${p.events} 事件 · ${p.cards} 卡片 · ${p.relics} 遺物`)))));
  box.append(own);

  // ---- installed in the game
  const inst = h("section", { class: "picksec" }, h("h4", {}, "遊戲裡裝的模組"),
    h("p", { class: "muted" }, "選別人的模組會先備份並反編譯，之後可以照你的描述改（例如調弱數值）、手動改程式、換圖，壞掉時按「修復 BUG」。"
      + "改好的版本只裝成你 mods 資料夾裡的副本，不會動到創意工坊的原檔，隨時可以還原。"));
  if (PICK.modsErr) inst.append(h("p", { class: "warnbox" }, PICK.modsErr), h("button", { class: "small", onclick: () => { close(); pathsDialog(); } }, "路徑設定"));
  else if (!PICK.mods.length) inst.append(h("p", { class: "muted" }, "mods 資料夾和創意工坊都沒有找到模組。"));
  else {
    const ownIds = new Set(projects.map((p) => p.id));
    const filter = h("input", { placeholder: "搜尋名稱或作者", style: "max-width:260px" });
    const table = h("table", { class: "rtable" });
    const draw = () => {
      const q = filter.value.trim().toLowerCase();
      table.innerHTML = "";
      table.append(h("tr", {}, h("th", {}, "模組"), h("th", {}, "版本"), h("th", {}, "來源"), h("th", {}, "狀態"), h("th", {})));
      for (const m of PICK.mods) {
        if (q && !`${m.name} ${m.id} ${m.author}`.toLowerCase().includes(q)) continue;
        table.append(modRow(m, ownIds, projects, close));
      }
    };
    filter.oninput = draw;
    draw();
    inst.append(filter, table);
  }
  box.append(inst);
  box.append(h("p", { class: "muted" }, "遊戲出問題、不知道是哪個模組造成的？",
    h("a", { href: "#", onclick: (e) => { e.preventDefault(); close(); openRepair(); } }, "看遊戲 log 找出來")));
}

function modRow(m, ownIds, projects, close) {
  const ws = PICK.wss.find((w) => w.mod.id === m.id);
  const state = [];
  if (m.repaired) state.push(h("span", { class: "tag warn" }, "你改過的版本"));
  if (m.replaced) state.push(h("span", { class: "tag" }, "已換成別的版本"));
  const loaded = PICK.mods.find((x) => x.id === m.id && x.active !== false);
  const gone = ws && ws.status === "installed" && !(loaded && loaded.repaired);
  if (ws) state.push(h("span", { class: "tag" }, gone ? "改過的版本不在遊戲裡" : (ST_TXT[ws.status] || ws.status)));
  if (m.active === false) state.push(h("div", { class: "muted" }, m.note || "沒有載入"));
  else if (m.note) state.push(h("div", { class: "muted" }, m.note));
  let action;
  if (ownIds.has(m.id) && !m.repaired) {
    const p = projects.find((x) => x.id === m.id);
    action = h("button", { class: "small", onclick: async () => { close(); S.sel = null; await loadProject(p.key); } }, "你的專案");
  } else if (!m.dll && !m.pck) action = h("span", { class: "muted" }, "沒有 dll 也沒有 pck");
  else {
    const label = ws ? "打開" : (m.dll ? "反編譯並打開" : "打開（只有圖片）");
    action = h("button", { class: "small" + (ws ? " primary" : ""), onclick: () => {
      // an old repair.js left in the browser cache would not have openInstalled
      if (typeof openInstalled !== "function") { alert("瀏覽器還留著舊版的網頁檔案。請按 Ctrl+F5 重新整理後再試。"); return; }
      close(); openInstalled(m.id);
    } }, label);
  }
  return h("tr", { class: m.active === false ? "dim" : "" },
    h("td", {}, h("strong", {}, m.name || m.id), m.author ? h("span", { class: "muted" }, " · " + m.author) : null),
    h("td", {}, m.version || ""),
    h("td", {}, SRC_TXT[m.source] || m.source),
    h("td", {}, ...state),
    h("td", {}, action));
}

window.addEventListener("DOMContentLoaded", () => {
  $("#btnPick").onclick = openModPicker;
});
