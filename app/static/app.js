"use strict";
// StS2 Event Editor GUI. Everything here goes through the same REST API that
// agents use (see /docs).

const S = { key: null, project: null, issues: [], sel: null, draft: null, aiImages: [], lang: null, page: "INITIAL", cfg: null };
const EFFECTS = ["gain_gold", "lose_gold", "lose_hp", "heal", "gain_max_hp", "lose_max_hp", "obtain_relic", "add_card", "add_curse", "card_reward", "potion_reward", "remove_card", "upgrade_card", "custom_code"];
const EFFECT_LABEL = { gain_gold: "獲得金幣", lose_gold: "失去金幣", lose_hp: "失去生命", heal: "回復生命", gain_max_hp: "增加最大生命", lose_max_hp: "減少最大生命", obtain_relic: "取得遺物", add_card: "加入卡片", add_curse: "加入詛咒", card_reward: "卡片獎勵", potion_reward: "藥水獎勵", remove_card: "移除卡片", upgrade_card: "升級卡片", custom_code: "自訂 C#" };
const RELIC_ACTIONS = ["gain_block", "draw", "gain_energy", "apply_power_self", "apply_power_enemies", "heal", "gain_gold", "custom_code"];
const KIND_LABEL = { event: "事件", card: "卡片", relic: "遺物" };

// ------------------------------------------------------------- helpers
const $ = (s) => document.querySelector(s);
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = !!v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
const clone = (x) => JSON.parse(JSON.stringify(x));
function token() { return localStorage.getItem("sts2token") || ""; }
async function api(path, opts = {}) {
  const headers = opts.headers || {};
  if (token()) headers["Authorization"] = "Bearer " + token();
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const r = await fetch(path, { ...opts, headers });
  if (r.status === 401) {
    const t = prompt("這個編輯器設定了存取權杖，請輸入：");
    if (t) { localStorage.setItem("sts2token", t); return api(path, opts); }
  }
  if (!r.ok) {
    let msg = await r.text();
    try { msg = JSON.parse(msg).detail; } catch (_) { /* keep text */ }
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  const ct = r.headers.get("content-type") || "";
  if (ct.includes("json")) return r.json();
  if (ct.includes("zip")) return r.blob();
  return r.text();
}
function toast(msg, bad) { const s = $("#aiStatus"); s.textContent = msg; s.style.color = bad ? "var(--danger)" : ""; }
function assetUrl(name) { return name ? `/api/projects/${S.key}/assets/${encodeURIComponent(name)}${token() ? "?token=" + encodeURIComponent(token()) : ""}` : ""; }
function langs() { return S.project ? S.project.languages : ["eng"]; }
function tx(loc) { if (!loc) return ""; return loc[S.lang] || loc.zht || loc.eng || Object.values(loc)[0] || ""; }
function snake(s) { return s.replace(/[^A-Za-z]+/g, "_").replace(/([a-z])([A-Z])/g, "$1_$2").replace(/_+/g, "_").replace(/^_|_$/g, "").toUpperCase(); }
function pascal(s) { return s.split(/[^A-Za-z0-9]+/).filter(Boolean).map((p) => p[0].toUpperCase() + p.slice(1)).join(""); }

// ------------------------------------------------------------ projects
async function loadConfig() {
  S.cfg = await api("/api/config");
  const b = $("#aiBadge");
  if (S.cfg.ai_mock) { b.textContent = "AI：離線示範模式"; b.className = "badge mock"; }
  else if (!S.cfg.ai_model) { b.textContent = "AI：未設定模型"; b.className = "badge bad"; }
  else { b.textContent = `AI：${S.cfg.ai_model}${S.cfg.ai_key_set ? "" : "（無金鑰）"}`; b.className = "badge " + (S.cfg.ai_key_set ? "ok" : "bad"); }
  b.title = S.cfg.ai_base_url + "（按一下打開 AI 設定）";
}
async function loadProjects(selectKey) {
  const list = await api("/api/projects");
  S.projects = list;
  const want = selectKey || localStorage.getItem("sts2key");
  if (want && list.some((p) => p.key === want)) { await loadProject(want); return true; }
  $("#curMod").textContent = "選擇模組";
  return false;
}
function applySummary(sum) {
  if (typeof closeWsView === "function") closeWsView();   // back from an installed mod (repair.js)
  S.key = sum.key; S.project = sum.project; S.issues = sum.issues || [];
  if (!S.lang || !langs().includes(S.lang)) S.lang = langs().includes("zht") ? "zht" : langs()[0];
  localStorage.setItem("sts2key", S.key);
  $("#curMod").textContent = S.project.manifest.name || S.project.manifest.id;
  renderSidebar();
}
async function loadProject(key) {
  if (!key) return;
  applySummary(await api(`/api/projects/${key}`));
  if (S.sel && findEnt(S.sel.kind, S.sel.id)) select(S.sel.kind, S.sel.id); else { S.sel = null; renderEditor(); }
}
function findEnt(kind, id) { return S.project && S.project[kind + "s"].find((x) => x.id === id); }

function renderSidebar() {
  for (const kind of ["event", "card", "relic"]) {
    const ul = $("#list" + kind[0].toUpperCase() + kind.slice(1));
    ul.innerHTML = "";
    for (const x of S.project[kind + "s"]) {
      const li = h("li", { class: S.sel && S.sel.kind === kind && S.sel.id === x.id ? "sel" : "", onclick: () => select(kind, x.id) },
        h("span", {}, tx(x.title) || x.id), x.managed ? null : h("span", { class: "tag", title: "匯入的程式碼，保留原樣" }, "匯入"));
      ul.append(li);
    }
  }
  const iu = $("#issues"); iu.innerHTML = "";
  if (!S.issues.length) iu.append(h("li", { class: "info" }, "沒有問題"));
  for (const i of S.issues) iu.append(h("li", { class: i.level, onclick: () => { const [k, id] = i.where.split(":"); if (findEnt(k, id)) select(k, id); } }, `${i.where.split(":")[1]}：${i.msg}`));
}

// -------------------------------------------------------------- editor
function select(kind, id) {
  S.sel = { kind, id };
  S.draft = clone(findEnt(kind, id));
  S.page = "INITIAL";
  renderSidebar();
  renderEditor();
}
function locInputs(obj, field, multiline, onchange) {
  obj[field] = obj[field] || {};
  return h("div", { class: "loc" }, langs().map((lg) => [
    h("span", {}, lg),
    multiline
      ? h("textarea", { rows: 2, value: obj[field][lg] || "", oninput: (e) => { obj[field][lg] = e.target.value; onchange && onchange(); } })
      : h("input", { type: "text", value: obj[field][lg] || "", oninput: (e) => { obj[field][lg] = e.target.value; onchange && onchange(); } }),
  ]));
}
function numIn(obj, field, label, onchange) {
  return h("label", {}, label + " ", h("input", { type: "number", value: obj[field] ?? 0, oninput: (e) => { obj[field] = e.target.value === "" ? null : parseInt(e.target.value, 10); onchange && onchange(); } }));
}
function selIn(obj, field, options, label, onchange) {
  return h("label", {}, label ? label + " " : "", h("select", { onchange: (e) => { obj[field] = e.target.value; onchange && onchange(); } },
    options.map((o) => { const [v, t] = Array.isArray(o) ? o : [o, o]; return h("option", { value: v, selected: obj[field] === v ? "selected" : null }, t); })));
}
function imageField(label, current, onset, artKind) {
  const input = h("input", { type: "file", accept: "image/*", hidden: true, onchange: async (e) => {
    if (!e.target.files.length) return;
    const fd = new FormData(); fd.append("files", e.target.files[0]);
    const r = await api(`/api/projects/${S.key}/assets`, { method: "POST", body: fd });
    onset(r.assets[0]);
  } });
  return h("div", { class: "row" }, h("span", { class: "muted" }, label),
    current ? h("img", { src: assetUrl(current), style: "height:60px;border-radius:6px" }) : h("span", { class: "muted" }, "（無）"),
    h("label", { class: "link" }, "上傳", input),
    artKind && S.sel ? h("button", { class: "small", title: "用 AI 重新生圖，或重選上傳圖片的裁切範圍", onclick: () => window.openArtDialog && window.openArtDialog(artKind) }, "重新生成") : null,
    current ? h("button", { class: "small", onclick: () => onset(null) }, "移除") : null);
}
function headerBar(kind, ent) {
  const codeBox = h("pre", { class: "code", hidden: true });
  return [h("div", { class: "row" },
    h("h2", { style: "margin:0" }, KIND_LABEL[kind]),
    h("label", {}, "類別名稱 ", h("input", { type: "text", value: ent.id, oninput: (e) => { ent.id = pascal(e.target.value) || ent.id; } })),
    h("button", { class: "primary", onclick: saveDraft }, "儲存"),
    h("button", { onclick: async () => {
      if (!codeBox.hidden) { codeBox.hidden = true; return; }
      await saveDraft();  // re-renders the editor, so fill the new code box
      const pre = document.querySelector("#editor pre.code");
      pre.hidden = false;
      pre.textContent = await api(`/api/projects/${S.key}/${kind}s/${S.sel.id}/code`);
    } }, "檢視 C#"),
    ent.managed ? null : h("button", { title: "改由編輯器產生程式碼，效果就能編輯；原本的自訂程式碼會被取代", onclick: async () => {
      if (!confirm("轉換後原本的 C# 檔會在匯出時被取代，確定嗎？")) return;
      applySummary(await api(`/api/projects/${S.key}/${kind}s/${ent.id}/manage`, { method: "POST" })); select(kind, ent.id);
    } }, "改由編輯器管理"),
    h("button", { class: "danger", onclick: async () => {
      if (!confirm(`刪除 ${ent.id}？`)) return;
      applySummary(await api(`/api/projects/${S.key}/${kind}s/${S.sel.id}`, { method: "DELETE" })); S.sel = null; renderEditor();
    } }, "刪除")),
  ent.managed ? null : h("p", { class: "muted" }, `這是匯入的內容（${ent.source_file || "已編譯模組"}）：可以改文字，程式碼保留原樣。`),
  codeBox].filter(Boolean);
}
async function saveDraft() {
  try {
    const sum = await api(`/api/projects/${S.key}/${S.sel.kind}s/${S.sel.id}`, { method: "PUT", json: S.draft });
    S.sel.id = S.draft.id;
    applySummary(sum);
    S.draft = clone(findEnt(S.sel.kind, S.sel.id));
    toast("已儲存");
    renderEditor();
  } catch (e) { toast("儲存失敗：" + e.message, true); }
}
function renderEditor() {
  const box = $("#editor"); box.innerHTML = "";
  if (!S.project) { box.append(h("p", { class: "muted" }, "先新增或匯入一個模組。")); return; }
  if (!S.sel) { box.append(h("p", { class: "muted" }, "從左邊選一個事件、卡片或遺物來編輯，或用上面的 AI 生成。")); return; }
  ({ event: renderEvent, card: renderCard, relic: renderRelic })[S.sel.kind](box, S.draft);
}

// ---- event
function renderEvent(box, ev) {
  const left = h("div"), right = h("div");
  const prev = h("div", { class: "preview" });
  const refresh = () => renderEventPreview(prev, ev);
  const locked = !ev.managed;
  left.append(...headerBar("event", ev),
    h("fieldset", {}, h("legend", {}, "標題"), locInputs(ev, "title", false, refresh)),
    imageField("事件圖", ev.portrait, (n) => { ev.portrait = n; renderEditor(); }, "event"),
    h("div", { class: "row" }, h("label", {}, "限定章節（留空＝共用池）", h("input", { type: "text", value: (ev.acts || []).join(","), oninput: (e) => { ev.acts = e.target.value.split(",").map((s) => s.trim()).filter(Boolean); } }))));
  const pageIds = () => ev.pages.map((p) => p.id);
  ev.pages.forEach((pg, pi) => {
    const pbox = h("div", { class: "page" },
      h("div", { class: "row" }, h("strong", {}, "頁面 "),
        h("input", { type: "text", value: pg.id, disabled: pg.id === "INITIAL" || locked, onchange: (e) => { const old = pg.id; pg.id = snake(e.target.value) || old; ev.pages.forEach((p) => p.options.forEach((o) => { if (o.next.page === old) o.next.page = pg.id; })); renderEditor(); } }),
        pg.id === "INITIAL" ? h("span", { class: "muted" }, "（起始頁）") : null,
        pg.options.length ? null : h("span", { class: "muted" }, "結束頁"),
        pg.id === "INITIAL" || locked ? null : h("button", { class: "small danger", onclick: () => { ev.pages.splice(pi, 1); renderEditor(); } }, "刪除頁")),
      locInputs(pg, "description", true, refresh));
    pg.options.forEach((o, oi) => pbox.append(renderOption(ev, pg, o, oi, pageIds, refresh, locked)));
    if (!locked) pbox.append(h("button", { class: "small", onclick: () => {
      pg.options.push({ id: "NEW_OPTION", title: {}, description: {}, effects: [], next: { type: "finish", page: pageIds().find((x) => x !== "INITIAL") || "DONE" } }); renderEditor();
    } }, "＋ 選項"));
    left.append(pbox);
  });
  if (!locked) left.append(h("button", { onclick: () => { let id = "PAGE"; let n = 0; while (pageIds().includes(id)) id = "PAGE_" + "BCDEFGHJK"[n++]; ev.pages.push({ id, description: {}, options: [] }); renderEditor(); } }, "＋ 頁面"));
  right.append(h("div", { class: "row" }, h("strong", {}, "預覽"), selIn(S, "lang", langs(), "", refresh), h("button", { class: "small", onclick: () => { S.page = "INITIAL"; refresh(); } }, "從頭開始")), prev);
  box.append(h("div", { class: "grid2" }, left, right));
  refresh();
}
function renderOption(ev, pg, o, oi, pageIds, refresh, locked) {
  const effBox = h("div");
  const drawEffects = () => {
    effBox.innerHTML = "";
    o.effects.forEach((e, ei) => {
      const row = h("div", { class: "effect" },
        selIn(e, "type", EFFECTS.map((t) => [t, EFFECT_LABEL[t]]), "", () => drawEffects()));
      if (["gain_gold", "lose_gold", "lose_hp", "heal", "gain_max_hp", "lose_max_hp"].includes(e.type)) row.append(numIn(e, "amount", "數量", refresh));
      if (["add_card", "card_reward", "remove_card", "upgrade_card"].includes(e.type)) row.append(numIn(e, "count", "張數"));
      if (e.type === "obtain_relic") row.append(selIn(e, "ref", [["RANDOM", "隨機遺物"], ...S.project.relics.map((r) => [r.id, tx(r.title) || r.id])], "遺物"));
      if (e.type === "add_card") row.append(h("label", {}, "卡片 ", h("input", { type: "text", list: "cardIds", value: e.ref || "", oninput: (x) => { e.ref = x.target.value; } })));
      if (e.type === "add_curse") row.append(selIn(e, "ref", ["Clumsy", "Regret", "Doubt", "Injury", "Decay", "Writhe", "Parasite", "Normality", "Shame", "Pain"], "詛咒"));
      if (e.type === "custom_code") row.append(h("textarea", { rows: 2, style: "width:100%;font-family:monospace", value: e.code || "", oninput: (x) => { e.code = x.target.value; } }));
      row.append(h("button", { class: "small danger", onclick: () => { o.effects.splice(ei, 1); drawEffects(); } }, "✕"));
      if (locked) row.querySelectorAll("input,select,textarea,button").forEach((x) => (x.disabled = true));
      effBox.append(row);
    });
  };
  drawEffects();
  const nextPageSel = h("select", { disabled: locked, onchange: (e) => { o.next.page = e.target.value; refresh(); } },
    pageIds().filter((p) => p !== "INITIAL").map((p) => h("option", { value: p, selected: p === o.next.page ? "selected" : null }, p)));
  const div = h("div", { class: "option" },
    h("div", { class: "row" }, h("strong", {}, "選項"),
      h("input", { type: "text", value: o.id, disabled: locked, onchange: (e) => { o.id = snake(e.target.value) || o.id; } }),
      locked ? null : h("button", { class: "small danger", onclick: () => { pg.options.splice(oi, 1); renderEditor(); } }, "刪除")),
    h("div", { class: "muted" }, "按鈕文字"), locInputs(o, "title", false, refresh),
    h("div", { class: "muted" }, "效果說明"), locInputs(o, "description", false, refresh),
    h("div", { class: "muted" }, "效果"), effBox,
    locked ? null : h("button", { class: "small", onclick: () => { o.effects.push({ type: "gain_gold", amount: 50 }); drawEffects(); } }, "＋ 效果"),
    h("div", { class: "row" }, "之後：",
      h("select", { disabled: locked, onchange: (e) => { o.next.type = e.target.value; refresh(); } },
        h("option", { value: "page", selected: o.next.type === "page" ? "selected" : null }, "前往頁面"),
        h("option", { value: "finish", selected: o.next.type === "finish" ? "selected" : null }, "結束並顯示頁面")),
      nextPageSel));
  return div;
}
function renderEventPreview(box, ev) {
  box.innerHTML = "";
  const pg = ev.pages.find((p) => p.id === S.page) || ev.pages[0];
  if (!pg) { box.append(h("p", { class: "muted" }, "沒有頁面")); return; }
  if (ev.portrait) box.append(h("img", { class: "portrait", src: assetUrl(ev.portrait) }));
  box.append(h("h4", {}, tx(ev.title) || ev.id), h("div", { class: "desc" }, tx(pg.description)));
  if (!pg.options.length) box.append(h("button", { class: "opt", onclick: () => { S.page = "INITIAL"; renderEventPreview(box, ev); } }, "［繼續］"));
  for (const o of pg.options) box.append(h("button", { class: "opt", onclick: () => { S.page = o.next.page; renderEventPreview(box, ev); } },
    `［${tx(o.title)}］`, h("small", {}, tx(o.description))));
}

// ---- card
function renderCard(box, c) {
  const prev = h("div");
  const refresh = () => { prev.innerHTML = ""; prev.append(h("div", { class: "cardPrev" }, h("div", { class: "cost" }, c.cost), h("strong", {}, tx(c.title) || c.id), c.art ? h("img", { src: assetUrl(c.art) }) : h("div", { class: "muted", style: "height:120px" }, "（無卡圖）"), h("div", { class: "muted" }, `${c.type} · ${c.rarity}`), h("p", {}, tx(c.description).replace(/\{Damage\}/g, c.damage).replace(/\{Block\}/g, c.block).replace(/\{Cards\}/g, c.draw).replace(/\{Energy\}/g, c.energy)))); };
  const left = h("div");
  const locked = !c.managed;
  const stats = h("div", { class: "row" },
    numIn(c, "cost", "費用", refresh), selIn(c, "type", ["Attack", "Skill", "Power"], "類型", refresh), selIn(c, "rarity", ["Common", "Uncommon", "Rare"], "稀有度", refresh),
    selIn(c, "target", ["AnyEnemy", "AllEnemies", "Self", "None"], "目標"), h("label", {}, "卡池 ", h("input", { type: "text", value: c.pool, oninput: (e) => { c.pool = e.target.value; } })));
  const nums = h("div", { class: "row" }, numIn(c, "damage", "傷害", refresh), numIn(c, "block", "格擋", refresh), numIn(c, "draw", "抽牌", refresh), numIn(c, "energy", "能量", refresh),
    h("label", {}, h("input", { type: "checkbox", checked: c.exhaust, onchange: (e) => { c.exhaust = e.target.checked; } }), " 消耗"));
  const upg = h("div", { class: "row" }, h("span", { class: "muted" }, "升級："), numIn(c.upgrade, "damage", "傷害 +"), numIn(c.upgrade, "block", "格擋 +"), numIn(c.upgrade, "draw", "抽牌 +"), numIn(c.upgrade, "cost", "費用變為"));
  const pw = h("div");
  const drawPw = () => { pw.innerHTML = ""; c.powers.forEach((p, i) => pw.append(h("div", { class: "effect" }, h("input", { type: "text", value: p.power, oninput: (e) => { p.power = e.target.value; } }), numIn(p, "amount", "層數"), selIn(p, "target", [["enemy", "敵人"], ["self", "自己"], ["all_enemies", "所有敵人"]], "對象"), h("button", { class: "small danger", onclick: () => { c.powers.splice(i, 1); drawPw(); } }, "✕")))); };
  drawPw();
  if (locked) [stats, nums, upg].forEach((b) => b.querySelectorAll("input,select").forEach((x) => (x.disabled = true)));
  left.append(...headerBar("card", c), h("fieldset", {}, h("legend", {}, "名稱"), locInputs(c, "title", false, refresh)),
    h("fieldset", {}, h("legend", {}, "描述（可用 {Damage} {Block} {Cards} {Energy}）"), locInputs(c, "description", true, refresh)),
    stats, nums, h("fieldset", {}, h("legend", {}, "能力（Vulnerable、Weak、Strength…）"), pw, locked ? null : h("button", { class: "small", onclick: () => { c.powers.push({ power: "Vulnerable", amount: 1, target: "enemy" }); drawPw(); } }, "＋ 能力")),
    upg, imageField("卡圖", c.art, (n) => { c.art = n; renderEditor(); }, "card"));
  box.append(h("div", { class: "grid2" }, left, h("div", {}, h("strong", {}, "預覽"), prev)));
  refresh();
}

// ---- relic
function renderRelic(box, r) {
  const prev = h("div");
  const refresh = () => { prev.innerHTML = ""; prev.append(h("div", { class: "relicPrev preview" }, r.icon ? h("img", { src: assetUrl(r.icon) }) : h("div", { class: "muted" }, "（無圖示）"), h("div", {}, h("h4", {}, tx(r.title) || r.id), h("div", {}, tx(r.description)), h("i", { class: "muted" }, tx(r.flavor))))); };
  const locked = !r.managed;
  const acts = h("div");
  const drawActs = () => { acts.innerHTML = ""; r.actions.forEach((a, i) => { const row = h("div", { class: "effect" }, selIn(a, "type", RELIC_ACTIONS, "", drawActs), numIn(a, "amount", "數量")); if (a.type.startsWith("apply_power")) row.append(h("label", {}, "能力 ", h("input", { type: "text", value: a.power || "Strength", oninput: (e) => { a.power = e.target.value; } }))); if (a.type === "custom_code") row.append(h("textarea", { rows: 2, style: "width:100%;font-family:monospace", value: a.code || "", oninput: (e) => { a.code = e.target.value; } })); row.append(h("button", { class: "small danger", onclick: () => { r.actions.splice(i, 1); drawActs(); } }, "✕")); acts.append(row); }); };
  drawActs();
  const stats = h("div", { class: "row" }, selIn(r, "rarity", ["Common", "Uncommon", "Rare", "Shop", "Event"], "稀有度"), selIn(r, "trigger", [["turn_start", "回合開始"], ["combat_start", "戰鬥開始"], ["on_obtain", "取得時"], ["passive", "被動（無效果）"]], "觸發"),
    h("label", {}, h("input", { type: "checkbox", checked: r.first_turn_only, onchange: (e) => { r.first_turn_only = e.target.checked; } }), " 只在第一回合"),
    h("label", {}, "遺物池 ", h("input", { type: "text", value: r.pool, oninput: (e) => { r.pool = e.target.value; } })));
  if (locked) stats.querySelectorAll("input,select").forEach((x) => (x.disabled = true));
  const left = h("div");
  left.append(...headerBar("relic", r), h("fieldset", {}, h("legend", {}, "名稱"), locInputs(r, "title", false, refresh)),
    h("fieldset", {}, h("legend", {}, "描述"), locInputs(r, "description", true, refresh)),
    h("fieldset", {}, h("legend", {}, "風味文字"), locInputs(r, "flavor", false, refresh)), stats,
    h("fieldset", {}, h("legend", {}, "效果"), acts, locked ? null : h("button", { class: "small", onclick: () => { r.actions.push({ type: "gain_block", amount: 3 }); drawActs(); } }, "＋ 效果")),
    imageField("圖示", r.icon, (n) => { r.icon = n; renderEditor(); }, "relic"));
  box.append(h("div", { class: "grid2" }, left, h("div", {}, h("strong", {}, "預覽"), prev)));
  refresh();
}

// ------------------------------------------------------------------ AI
async function addAiImages(files) {
  if (!S.key) return toast("先選一個模組", true);
  const fd = new FormData(); for (const f of files) fd.append("files", f);
  toast("上傳中…");
  try { const r = await api(`/api/projects/${S.key}/assets`, { method: "POST", body: fd }); S.aiImages.push(...r.assets); renderThumbs(); toast(""); }
  catch (e) { toast("上傳失敗：" + e.message, true); }
}
function renderThumbs() {
  const t = $("#aiThumbs"); t.innerHTML = "";
  S.aiImages.forEach((n, i) => t.append(h("figure", {}, h("img", { src: assetUrl(n), title: `#${i}` }), h("button", { class: "small", onclick: () => { S.aiImages.splice(i, 1); renderThumbs(); } }, "✕"))));
}
async function runGenerate() {
  if (!S.key) return toast("先選一個模組", true);
  const mode = document.querySelector("input[name=aiMode]:checked").value;
  const body = { text: $("#aiText").value, images: S.aiImages };
  if (mode === "modify") {
    if (!S.sel || S.sel.kind !== "event") return toast("修改模式要先在左邊選一個事件", true);
    body.event_id = S.sel.id;
  }
  if (!body.text.trim() && !body.images.length) return toast("請輸入文案或放圖片", true);
  const btn = $("#btnGenerate"); btn.disabled = true;
  $("#aiStatus").innerHTML = ""; $("#aiStatus").append(h("span", { class: "spin" }), " AI 生成中，通常要 20–90 秒…");
  try {
    const r = await api(`/api/projects/${S.key}/generate`, { method: "POST", json: body });
    S.project = r.project; S.issues = r.issues; renderSidebar();
    const res = $("#aiResult"); res.innerHTML = "";
    res.append(h("div", { class: "result" },
      h("div", {}, h("strong", {}, mode === "modify" ? "已修改：" : "已建立："), tx(r.event.title) || r.event.id,
        r.cards.length ? `，卡片：${r.cards.map((c) => tx(c.title)).join("、")}` : "", r.relics.length ? `，遺物：${r.relics.map((x) => tx(x.title)).join("、")}` : ""),
      r.notes ? h("p", { class: "muted" }, r.notes) : null,
      ...r.warnings.map((w) => h("div", { class: "warn" }, w))));
    toast("完成");
    select("event", r.event.id);
  } catch (e) { toast("生成失敗：" + e.message, true); }
  finally { btn.disabled = false; }
}

// ------------------------------------------------------------- dialogs
function dialog(title, fields, onok) {
  const f = $("#dlgForm"); f.innerHTML = "";
  const inputs = {};
  f.append(h("h3", {}, title));
  for (const fd of fields) {
    if (fd.type === "note") { f.append(h("p", { class: "muted" }, fd.text)); continue; }
    const el = fd.type === "textarea" ? h("textarea", { rows: 3, value: fd.value || "" }) : h("input", { type: fd.type || "text", value: fd.value || "", accept: fd.accept });
    inputs[fd.name] = el; f.append(h("label", {}, fd.label), el);
  }
  const err = h("div", { style: "color:var(--danger)" });
  f.append(err, h("div", { class: "row", style: "justify-content:flex-end" }, h("button", { value: "cancel" }, "取消"),
    h("button", { class: "primary", onclick: async (e) => { e.preventDefault(); try { await onok(inputs); $("#dlg").close(); } catch (x) { err.textContent = x.message; } } }, "確定")));
  $("#dlg").showModal();
}
function newProjectDialog() {
  dialog("新增模組", [
    { name: "id", label: "模組 ID（英文，例如 BoshEvents）", value: "MyEventMod" },
    { name: "name", label: "顯示名稱", value: "My Event Mod" },
    { name: "author", label: "作者", value: "" },
    { name: "langs", label: "語言（逗號分隔；eng=英文，zht=繁中，zhs=簡中）", value: "eng,zht" },
  ], async (i) => {
    const sum = await api("/api/projects", { method: "POST", json: { manifest: { id: i.id.value, name: i.name.value, author: i.author.value }, languages: i.langs.value.split(",").map((s) => s.trim()).filter(Boolean) } });
    S.sel = null; await loadProjects(sum.key);
  });
}
function importDialog() {
  dialog("匯入模組", [
    { type: "note", text: "可匯入：這個編輯器匯出的模組（完整還原）、BaseLib C# 原始碼專案（保留原有程式碼，可新增事件、修改文字），或已編譯的模組（json+dll+pck，會建立附加模組）。" },
    { name: "file", label: "上傳 .zip", type: "file", accept: ".zip" },
    { name: "path", label: "或填執行編輯器這台電腦上的資料夾路徑", value: "" },
  ], async (i) => {
    let r;
    if (i.file.files.length) { const fd = new FormData(); fd.append("file", i.file.files[0]); r = await api("/api/projects/import", { method: "POST", body: fd }); }
    else if (i.path.value.trim()) r = await api("/api/projects/import?path=" + encodeURIComponent(i.path.value.trim()), { method: "POST" });
    else throw new Error("請選檔案或填路徑");
    S.sel = null; await loadProjects(r.key);
    $("#aiResult").innerHTML = ""; $("#aiResult").append(h("div", { class: "result" }, ...(r.report || []).map((x) => h("div", {}, x))));
  });
}
function settingsDialog() {
  if (!S.project) return;
  const m = S.project.manifest;
  dialog("模組設定", [
    { name: "id", label: "模組 ID", value: m.id }, { name: "name", label: "顯示名稱", value: m.name },
    { name: "author", label: "作者", value: m.author }, { name: "version", label: "版本", value: m.version },
    { name: "description", label: "說明", value: m.description, type: "textarea" },
    { name: "deps", label: "依賴模組（逗號分隔）", value: m.dependencies.join(",") },
    { name: "langs", label: "語言", value: S.project.languages.join(",") },
    { name: "ns", label: "C# 命名空間（留空＝模組 ID；第一段決定 ID 前綴）", value: S.project.namespace },
    { name: "usings", label: "額外的 C# using（每行一個；只給你自己手寫的程式碼用，產生的檔案已經自帶）", value: S.project.csharp_usings.join("\n"), type: "textarea" },
  ], async (i) => {
    const split = (s, sep) => s.split(sep).map((x) => x.trim()).filter(Boolean);
    applySummary(await api(`/api/projects/${S.key}/settings`, { method: "PUT", json: {
      manifest: { ...m, id: i.id.value, name: i.name.value, author: i.author.value, version: i.version.value, description: i.description.value, dependencies: split(i.deps.value, ",") },
      languages: split(i.langs.value, ","), namespace: i.ns.value.trim(), csharp_usings: split(i.usings.value, "\n") } }));
    renderEditor();
  });
}
async function addEntity(kind) {
  if (!S.key) return;
  const name = prompt(`新${KIND_LABEL[kind]}的類別名稱（英文）`, kind === "event" ? "NewEvent" : kind === "card" ? "NewCard" : "NewRelic");
  if (!name) return;
  const id = pascal(name);
  const blank = {
    event: { id, title: {}, pages: [{ id: "INITIAL", description: {}, options: [{ id: "LEAVE", title: { eng: "Leave", zht: "離開" }, description: {}, effects: [], next: { type: "finish", page: "DONE" } }] }, { id: "DONE", description: {}, options: [] }] },
    card: { id, title: {}, description: {}, cost: 1, type: "Attack", rarity: "Common", target: "AnyEnemy", damage: 6 },
    relic: { id, title: {}, description: {}, flavor: {}, rarity: "Common", trigger: "turn_start", actions: [{ type: "gain_block", amount: 3 }] },
  }[kind];
  try { applySummary(await api(`/api/projects/${S.key}/${kind}s/${id}`, { method: "PUT", json: blank })); select(kind, id); }
  catch (e) { alert(e.message); }
}
async function exportMod() {
  if (!S.key) return;
  const errs = S.issues.filter((i) => i.level === "error");
  if (errs.length && !confirm(`還有 ${errs.length} 個錯誤，仍要匯出嗎？`)) return;
  try {
    const blob = await api(`/api/projects/${S.key}/export`, { method: "POST" });
    const a = h("a", { href: URL.createObjectURL(blob), download: `${S.project.manifest.id}.zip` }); document.body.append(a); a.click(); a.remove();
    toast("已匯出原始碼。想直接玩，按「編譯並安裝到遊戲」");
  } catch (e) { toast("匯出失敗：" + e.message, true); }
}

// ---------------------------------------------------------------- init
window.addEventListener("DOMContentLoaded", async () => {
  document.body.append(h("datalist", { id: "cardIds" }));
  $("#btnSettings").onclick = settingsDialog;
  $("#btnExport").onclick = exportMod;
  $("#btnGenerate").onclick = runGenerate;
  document.querySelectorAll("[data-add]").forEach((b) => (b.onclick = () => addEntity(b.dataset.add)));
  $("#aiFiles").onchange = (e) => addAiImages(e.target.files);
  const drop = $("#drop");
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); addAiImages(e.dataTransfer.files); };
  document.addEventListener("paste", (e) => { const files = [...e.clipboardData.files]; if (files.length) addAiImages(files); });
  await loadConfig();
  // reopen what was open last: an installed mod's workspace or one of your own mods
  const reopened = typeof reopenWorkspace === "function" && await reopenWorkspace();
  if (!reopened && !(await loadProjects()) && window.openModPicker) openModPicker();
  setInterval(() => { const dl = $("#cardIds"); if (S.project) { dl.innerHTML = ""; S.project.cards.forEach((c) => dl.append(h("option", { value: c.id }))); } }, 2000);
});
