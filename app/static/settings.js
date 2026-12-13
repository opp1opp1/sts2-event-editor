"use strict";
// "AI 設定": pick models, reasoning level, endpoints and keys in the browser.
// Saving writes .env (comments kept) and applies at once. Keys are write-only.
// Uses helpers from app.js (h, $, api, S, loadConfig).

const AIS = { cur: null, pick: null };
const AIS_LEVEL = { default: "模型預設", off: "關閉推理", low: "低", medium: "中", high: "高" };
const AIS_IMG = { none: "不生圖（裁切你給的圖）", openrouter_chat: "OpenRouter 生圖模型", openai_images: "OpenAI 相容 /images 端點" };

function aisField(label, input, note) {
  return h("label", { class: "aisf" }, h("span", {}, label), input, note ? h("small", { class: "muted" }, note) : "");
}

function aisSelect(name, options, value) {
  return h("select", { name }, options.map(([v, t]) => h("option", { value: v, selected: v === value ? true : null }, t)));
}

async function openAISettings() {
  const dlg = $("#aiDlg"), box = $("#aiBox");
  box.innerHTML = "";
  if (!dlg.open) dlg.showModal();
  box.append(h("h3", {}, "AI 設定"), h("p", {}, h("span", { class: "spin" }), " 讀取設定中…"));
  try { AIS.cur = await api("/api/settings/ai"); }
  catch (e) { box.lastChild.replaceWith(h("p", { class: "warnbox" }, "讀不到設定：" + e.message)); return; }
  renderAISettings();
}

function renderAISettings() {
  const c = AIS.cur, eff = c.effective, box = $("#aiBox");
  box.innerHTML = "";
  const levels = c.reasoning_levels.map((v) => [v, AIS_LEVEL[v] || v]);
  const keyInput = (name, set, fallback) => h("input", {
    type: "password", name, autocomplete: "new-password",
    placeholder: set ? "已設定（不會顯示）；要換才填" : (fallback || "尚未設定"),
  });
  const modelRow = (name, value, target, kind, placeholder) => {
    const warn = h("small", { class: "aiswarn" });
    const check = (v) => { warn.textContent = /:batch$/.test(v.trim()) ? `「:batch」是批次專用版本，不能即時對話，請改用 ${v.trim().replace(/:batch$/, "")}` : ""; };
    const input = h("input", { name, value, placeholder, spellcheck: "false", oninput: (e) => check(e.target.value) });
    check(value || "");
    return h("div", {}, h("div", { class: "row aisrow" }, input,
      h("button", { type: "button", onclick: () => openPicker(name, target, kind) }, "從清單選")), warn);
  };

  const form = h("form", { id: "aiForm", onsubmit: (e) => { e.preventDefault(); saveAISettings(); } },
    h("fieldset", {}, h("legend", {}, "連線"),
      aisField("端點網址", h("input", { name: "base_url", value: c.base_url, placeholder: "https://openrouter.ai/api/v1（留空就用這個）", spellcheck: "false" }),
        "任何相容 OpenAI 的 /chat/completions 端點；填 mock 是離線示範模式"),
      aisField("API 金鑰", keyInput("api_key", c.api_key_set),
        c.api_key_set ? h("span", {}, h("label", {}, h("input", { type: "checkbox", name: "clear_api_key" }), " 清除已存的金鑰")) : "")),
    h("fieldset", {}, h("legend", {}, "文字＋看圖（生成事件、卡片、遺物）"),
      aisField("模型", modelRow("model", c.model, "ai", "vision", "例如 OpenRouter 上支援看圖的模型")),
      aisField("推理程度", aisSelect("reasoning", levels, c.reasoning || "default"),
        "推理模型想太久會把輸出額度用完；關閉或調低比較快也比較省")),
    h("fieldset", {}, h("legend", {}, "修復別人的模組"),
      aisField("模型", modelRow("repair_model", c.repair_model, "ai", "no_reasoning", "留空＝同上：" + (eff.model || "未設定"))),
      aisField("推理程度", aisSelect("repair_reasoning", [["", "預設（低）"], ...levels], c.repair_reasoning),
        "修復要輸出很長的 JSON，建議用不推理的模型，或把推理設成低或關閉")),
    h("fieldset", {}, h("legend", {}, "生成插圖（選用）"),
      aisField("方式", aisSelect("image_api", c.image_apis.map((v) => [v, AIS_IMG[v] || v]), c.image_api || "none")),
      aisField("模型", modelRow("image_model", c.image_model, "image", "image", "支援輸出圖片的模型")),
      aisField("端點網址", h("input", { name: "image_base_url", value: c.image_base_url, placeholder: "留空＝同上面的端點", spellcheck: "false" })),
      aisField("API 金鑰", keyInput("image_api_key", c.image_api_key_set, "留空＝用上面的金鑰"),
        c.image_api_key_set ? h("label", {}, h("input", { type: "checkbox", name: "clear_image_api_key" }), " 清除，改用上面的金鑰") : "")),
  );
  const status = h("div", { id: "aiStatusBox" });
  if (c.system_overrides.length) {
    status.append(h("p", { class: "warnbox" }, `這些設定是系統環境變數設的：${c.system_overrides.join("、")}。在這裡改會立刻生效，但重新啟動後會變回系統的值。`));
  }
  const picker = h("div", { id: "aisPicker" });
  box.append(
    h("h3", {}, "AI 設定"),
    h("p", { class: "muted" }, "存檔後立刻生效，不用重新啟動。設定會寫進 ", h("code", {}, c.env_file), "（原本的註解和其他設定會保留，舊檔備份成 .env.bak）。金鑰只能寫入，網頁讀不到。"),
    form, picker, status,
    h("div", { class: "row" },
      h("button", { class: "primary", onclick: saveAISettings }, "儲存"),
      h("button", { onclick: () => testAI("ai") }, "測試文字模型"),
      h("button", { onclick: () => testAI("repair") }, "測試修復模型"),
      h("span", { class: "grow" }),
      h("button", { onclick: () => $("#aiDlg").close() }, "關閉")),
  );
}

function formValues() {
  const f = $("#aiForm"), v = (n) => f.elements[n].value.trim();
  const body = {};
  for (const n of ["base_url", "model", "reasoning", "repair_model", "repair_reasoning", "image_api", "image_model", "image_base_url"]) body[n] = v(n);
  body.clear = [];
  if (f.elements.clear_api_key && f.elements.clear_api_key.checked) body.clear.push("api_key");
  else if (v("api_key")) body.api_key = v("api_key");
  if (f.elements.clear_image_api_key && f.elements.clear_image_api_key.checked) body.clear.push("image_api_key");
  else if (v("image_api_key")) body.image_api_key = v("image_api_key");
  return body;
}

function aisStatus(node) { const s = $("#aiStatusBox"); s.querySelectorAll(".aismsg").forEach((n) => n.remove()); node.classList.add("aismsg"); s.append(node); }

async function saveAISettings() {
  let res;
  try { res = await api("/api/settings/ai", { method: "PUT", json: formValues() }); }
  catch (e) { aisStatus(h("p", { class: "warnbox" }, "存檔失敗：" + e.message)); return false; }
  AIS.cur = res;
  renderAISettings();
  aisStatus(h("p", {}, res.saved.length ? `✓ 已儲存並套用（${res.saved.length} 項）` : "✓ 沒有變更"));
  try { await loadConfig(); } catch (_) { /* badge only */ }
  return true;
}

async function testAI(target) {
  if (!(await saveAISettings())) return;
  aisStatus(h("p", {}, h("span", { class: "spin" }), " 測試中（會花一點點 token）…"));
  let r;
  try { r = await api("/api/settings/test", { method: "POST", json: { target } }); }
  catch (e) { aisStatus(h("p", { class: "warnbox" }, "測試失敗：" + e.message)); return; }
  aisStatus(r.ok ? h("p", {}, `✓ ${r.model}：${r.message}${r.seconds ? `（${r.seconds} 秒）` : ""}`)
    : h("p", { class: "warnbox" }, `✗ ${r.model}：${r.message}`));
}

// ------------------------------------------------------------ model picker
const AIS_KINDS = [["", "全部"], ["vision", "看圖"], ["image", "生圖"], ["no_reasoning", "不推理"], ["reasoning", "推理"]];

function openPicker(field, target, kind) {
  AIS.pick = { field, target, kind, q: "", models: null, base: "" };
  renderPicker();
  loadModels(false);
}

async function loadModels(refresh) {
  const p = AIS.pick;
  p.models = null; p.err = null;
  renderPicker();
  try {
    const r = await api(`/api/settings/models?target=${p.target}&refresh=${refresh}`);
    p.models = r.models; p.base = r.base_url; p.hidden = r.hidden || 0;
  } catch (e) { p.err = e.message; }
  if (AIS.pick === p) renderPicker();
}

function badge(on, text, cls) { return on ? h("span", { class: "aitag " + (cls || "") }, text) : ""; }
function price(m) {
  if (m.price_in === null || m.price_in === undefined) return "";
  if (m.price_in === 0 && m.price_out === 0) return "免費";
  return `$${m.price_in} / $${m.price_out}`;
}

function renderPicker() {
  const box = $("#aisPicker"), p = AIS.pick;
  if (!box || !p) return;
  box.innerHTML = "";
  const close = h("button", { type: "button", class: "small", onclick: () => { AIS.pick = null; box.innerHTML = ""; } }, "收起");
  const search = h("input", { placeholder: "搜尋模型名稱，例如 claude、gemini、deepseek、gpt", value: p.q, spellcheck: "false",
    oninput: (e) => { p.q = e.target.value; drawList(); } });
  const kinds = h("span", {}, AIS_KINDS.map(([k, t]) => h("button", { type: "button", class: "small" + (p.kind === k ? " primary" : ""),
    onclick: () => { p.kind = k; renderPicker(); } }, t)));
  box.append(h("div", { class: "aispick" },
    h("div", { class: "row" }, h("strong", {}, `選「${p.field}」的模型`), kinds, h("span", { class: "grow" }),
      h("button", { type: "button", class: "small", onclick: () => loadModels(true) }, "重新整理"), close),
    search, h("div", { id: "aisList" })));
  drawList();
  search.focus();
}

function drawList() {
  const p = AIS.pick, el = $("#aisList");
  if (!el) return;
  el.innerHTML = "";
  if (p.err) { el.append(h("p", { class: "warnbox" }, "讀不到模型清單：" + p.err + "。也可以直接在欄位裡打模型名稱。")); return; }
  if (!p.models) { el.append(h("p", {}, h("span", { class: "spin" }), " 讀取模型清單…")); return; }
  const words = p.q.toLowerCase().split(/\s+/).filter(Boolean);
  const flag = { vision: ["image_in", true], image: ["image_out", true], reasoning: ["reasoning", true], no_reasoning: ["reasoning", false] }[p.kind];
  const sel = p.models.filter((m) => words.every((w) => (m.id + " " + m.name).toLowerCase().includes(w))
    && (!flag || m[flag[0]] === flag[1] || m[flag[0]] === null));
  const shown = sel.slice(0, 150);
  el.append(h("p", { class: "muted" }, `${p.base}：共 ${p.models.length} 個，符合 ${sel.length} 個` +
    (sel.length > shown.length ? `，先列 ${shown.length} 個，打字縮小範圍` : "") + "。價格是每百萬 token 的輸入 / 輸出美元。" +
    (p.hidden ? `已隱藏 ${p.hidden} 個不能用在這裡的模型（批次專用的 :batch 版本、只做嵌入或不會${p.target === "image" ? "出圖" : "輸出文字"}的）。` : "")));
  el.append(h("table", { class: "rtable aistable" },
    h("tr", {}, h("th", {}, "模型"), h("th", {}, "能力"), h("th", {}, "價格"), h("th", {}, "")),
    shown.map((m) => h("tr", {},
      h("td", {}, h("code", {}, m.id), m.name !== m.id ? h("div", { class: "muted" }, m.name) : ""),
      h("td", {}, badge(m.image_in, "看圖"), badge(m.image_out, "生圖"), badge(m.reasoning, "推理", "warn"),
        m.context ? h("span", { class: "muted" }, ` ${Math.round(m.context / 1000)}k`) : ""),
      h("td", { class: "muted" }, price(m)),
      h("td", {}, h("button", { type: "button", class: "small", onclick: () => choose(m.id) }, "選這個"))))));
}

function choose(id) {
  const f = $("#aiForm");
  f.elements[AIS.pick.field].value = id;
  f.elements[AIS.pick.field].dispatchEvent(new Event("input"));
  AIS.pick = null;
  $("#aisPicker").innerHTML = "";
  aisStatus(h("p", {}, `已填入 ${id}，按「儲存」才會套用。`));
}

window.addEventListener("DOMContentLoaded", () => {
  $("#btnAI").onclick = openAISettings;
  const b = $("#aiBadge");
  b.style.cursor = "pointer";
  b.title = "按一下打開 AI 設定";
  b.onclick = openAISettings;
});
