"use strict";
// "Check for updates": compare with GitHub (opp1opp1/sts2-event-editor) and install.
// Uses helpers from app.js (h, $, api, S).

const short = (sha) => (sha || "").slice(0, 7) || "未知";
const fmtDate = (d) => (d ? new Date(d).toLocaleString() : "");

function showUpdateBadge(res) {
  const b = $("#updBadge");
  if (res && res.update_available) {
    b.hidden = false;
    b.textContent = `有新版可用（${res.commits.length || 1} 個更新）`;
  } else b.hidden = true;
}

async function backgroundUpdateCheck() {
  if (S.cfg && S.cfg.update_check === false) return;
  try { showUpdateBadge(await api("/api/update/check?refresh=false")); } catch (_) { /* offline: stay quiet */ }
}

async function updateDialog() {
  const dlg = $("#updDlg"), box = $("#updBox");
  box.innerHTML = "";
  if (!dlg.open) dlg.showModal();
  const close = h("button", { onclick: () => dlg.close() }, "關閉");
  box.append(h("h3", {}, "檢查更新"));
  const body = h("div", {}, h("span", { class: "spin" }), " 正在問 GitHub 有沒有新版…");
  box.append(body, h("div", { class: "row" }, close));
  let res;
  try { res = await api("/api/update/check?refresh=true"); }
  catch (e) { body.innerHTML = ""; body.append(h("p", { class: "warnbox" }, "檢查失敗：" + e.message)); return; }
  showUpdateBadge(res);
  body.innerHTML = "";
  const where = res.mode === "git" ? "git 版本控制" : "zip 解壓";
  body.append(h("p", { class: "muted" }, `目前版本 ${short(res.current)}（${where}），來源 ${res.repo} 的 ${res.branch} 分支`));
  if (!res.update_available) { body.append(h("p", {}, "✓ 已經是最新版。")); return; }
  body.append(h("p", {}, h("strong", {}, `有新版 ${short(res.latest.sha)}`), " ", h("span", { class: "muted" }, fmtDate(res.latest.date))));
  if (res.commits.length) {
    body.append(h("ul", { class: "commits" }, res.commits.map((c) =>
      h("li", {}, h("code", {}, short(c.sha)), " ", c.title, h("span", { class: "muted" }, " · " + fmtDate(c.date))))));
  }
  if (res.local_changes && res.local_changes.length) {
    body.append(h("p", { class: "warnbox" }, `這些程式檔你改過，一般更新會先停下來：${res.local_changes.join("、")}`));
  }
  if (!res.supervised) body.append(h("p", { class: "muted" }, "更新後要關掉視窗、重新執行 run.ps1（或 run.sh）才會換成新版。用新版的 run 腳本啟動後，之後就會自動重啟。"));
  const go = h("button", { class: "primary", onclick: () => doUpdate(false) }, "下載並更新");
  close.before(go);
}

async function doUpdate(force) {
  const box = $("#updBox");
  box.innerHTML = "";
  box.append(h("h3", {}, "更新中"), h("p", {}, h("span", { class: "spin" }), " 下載並安裝新版，不會動到 .env、.venv 和 data…"));
  let res;
  try { res = await api("/api/update/apply", { method: "POST", json: { force } }); }
  catch (e) { box.append(h("p", { class: "warnbox" }, "更新失敗：" + e.message), h("button", { onclick: () => $("#updDlg").close() }, "關閉")); return; }
  box.innerHTML = "";
  box.append(h("h3", {}, "檢查更新"));
  const close = h("button", { onclick: () => $("#updDlg").close() }, "關閉");
  if (res.blocked) {
    box.append(h("p", { class: "warnbox" }, res.message),
      h("ul", { class: "commits" }, res.local_changes.map((f) => h("li", {}, h("code", {}, f)))),
      h("p", { class: "muted" }, "強制更新會先把這些檔案備份到 data/update-backups/，再換成新版。"),
      h("div", { class: "row" }, h("button", { class: "danger", onclick: () => doUpdate(true) }, "備份後強制更新"), close));
    return;
  }
  if (!res.updated) { box.append(h("p", {}, "✓ " + res.message), close); return; }
  box.append(h("p", {}, `✓ 已更新到 ${short(res.to)}，${res.files_changed.length} 個檔案有變。`));
  if (res.backup_dir) box.append(h("p", { class: "muted" }, "改過的舊檔備份在：" + res.backup_dir));
  if (res.pip) box.append(h("p", { class: res.pip.ok ? "muted" : "warnbox" }, res.pip.ok ? "已安裝新的套件。" : "安裝套件失敗，請看下面的訊息：", res.pip.ok ? null : h("pre", { class: "code" }, res.pip.output)));
  $("#updBadge").hidden = true;
  if (res.restart === "auto") {
    const st = h("p", {}, h("span", { class: "spin" }), " 重新啟動伺服器中，好了會自動重新整理…");
    box.append(st);
    waitForRestart(res.to, st);
  } else {
    box.append(h("p", { class: "warnbox" }, "請關掉編輯器的視窗，重新執行 run.ps1（或 run.sh），再重新整理這個網頁。"), close);
  }
}

async function waitForRestart(sha, st) {
  await new Promise((r) => setTimeout(r, 2000));
  for (let i = 0; i < 90; i++) {
    try {
      const s = await api("/api/update/status");
      if (s.current === sha) { location.reload(); return; }
    } catch (_) { /* server still restarting */ }
    await new Promise((r) => setTimeout(r, 1000));
  }
  st.textContent = "伺服器還沒回來。請看執行 run.ps1 的視窗有沒有錯誤，必要時重新執行它。";
}

window.addEventListener("DOMContentLoaded", () => {
  $("#btnUpdate").onclick = updateDialog;
  $("#updBadge").onclick = updateDialog;
  setTimeout(backgroundUpdateCheck, 1500);
});
