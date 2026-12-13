"use strict";
// An installed mod's contents in the main window, laid out like your own mods:
// cards, relics, events, powers, potions (and "其他") recognized in the
// decompiled code and the pck's text, listed on the left, edited on the right.
// Numbers go into the C# source (compile afterwards); text and pictures go into
// the rebuilt pck. Anything else is changed with the AI panel.
// Uses helpers from app.js (h, $) and repair.js (R, rq, detail, previewUrl,
// lazyImg, imgCard, openFile, openWorkspace, selectWs, markSel, renderSel,
// drawAiTarget, focusAi, FIT_TXT).

const CT_KIND = { card: "卡片", relic: "遺物", event: "事件", power: "能力", potion: "藥水", other: "其他" };
const CT_ORDER = ["event", "card", "relic", "power", "potion", "other"];   // same order as your own mods
const CT_FIELD = { title: "名稱", description: "說明", flavor: "風味文字", smartDescription: "說明（動態）", selectionScreenPrompt: "選擇時的提示" };
const CT_LANG = { zhs: "簡體中文", zht: "繁體中文", eng: "英文", jpn: "日文", kor: "韓文", deu: "德文", fra: "法文", spa: "西班牙文", rus: "俄文", ptb: "葡萄牙文" };

function ctTitle(it) {
  for (const lang of ["zht", "zhs", "eng"]) {
    const r = (it.text[lang] || []).find((x) => x.field === "title");
    if (r && r.text) return r.text;
  }
  for (const rows of Object.values(it.text)) { const r = rows.find((x) => x.field === "title"); if (r && r.text) return r.text; }
  return it.class || it.loc_id;
}

function ctEdited(it) { return Object.values(it.text).some((rows) => rows.some((r) => r.edited)); }

async function loadContents() {
  const wid = R.ws.id;
  let C, imgs = null;
  try { C = await rq(`/workspaces/${wid}/contents`); }
  catch (e) { if (R.ws && R.ws.id === wid) { const g = $("#wsGroups"); if (g) { g.innerHTML = ""; g.append(h("p", { class: "warnbox" }, detail(e))); } } return; }
  try { imgs = await rq(`/workspaces/${wid}/images`); } catch (_) { /* no pictures */ }
  if (!R.ws || R.ws.id !== wid) return;
  R.contents = C;
  R.ctImages = Object.fromEntries(((imgs && imgs.images) || []).map((x) => [x.id, x]));
  const ac = $("#wsArtCount");
  if (ac) ac.textContent = imgs && imgs.images.length ? `全部圖片（${imgs.images.length} 張）` : "全部圖片（沒有）";
  drawGroups();
  drawAiTarget();
  if (!R.sel || R.sel.type === "item") renderSel();
}

// Left side: one section per kind, like 事件 / 卡片 / 遺物 for your own mods.
function drawGroups() {
  const g = $("#wsGroups");
  const C = R.contents;
  if (!g || !C) return;
  g.innerHTML = "";
  if (!C.items.length) {
    g.append(h("p", { class: "muted small" }, "沒有認出卡片、遺物、事件、能力或藥水。可能是修改遊戲原有的東西，或加了新系統，請用右邊的「AI 修改」。"));
    return;
  }
  const q = (R.ctQuery || "").trim().toLowerCase();
  let shown = 0;
  for (const kind of CT_ORDER) {
    const all = C.items.filter((it) => it.kind === kind);
    if (!all.length) continue;
    const items = all.filter((it) => !q || `${ctTitle(it)} ${it.class} ${it.loc_id}`.toLowerCase().includes(q));
    if (!items.length) continue;
    shown += items.length;
    g.append(h("section", {}, h("h3", {}, h("span", {}, CT_KIND[kind]), h("span", { class: "muted small" }, q ? `${items.length} / ${all.length}` : String(all.length))),
      h("ul", {}, items.map((it) => sideLi("item:" + it.id, [
        h("span", { class: "ttl", title: it.class || it.loc_id }, ctTitle(it)),
        ctEdited(it) ? h("span", { class: "tag" }, "改過") : null,
        !it.file ? h("span", { class: "tag", title: "pck 裡有文字，程式裡對不上，只能改文字" }, "只有文字") : null,
        it.kind !== "other" && !it.images.length && C.image_stats && C.image_stats.pictures ? h("span", { class: "tag dim", title: "沒有配對到圖片，點進去可以手動挑" }, "沒圖") : null,
      ], () => selectWs({ type: "item", id: it.id }))))));
  }
  if (!shown) g.append(h("p", { class: "muted small" }, "沒有符合的項目。"));
  markSel();
}

function contentsSummary(C) {
  const box = h("div");
  const counts = CT_ORDER.filter((k) => C.counts[k]).map((k) => `${CT_KIND[k]} ${C.counts[k]}`);
  if (counts.length) box.append(h("p", { class: "muted" }, "辨識到：" + counts.join("、") + "。"));
  box.append(h("p", { class: "muted" }, "數字改的是程式碼，改完要按「編譯並安裝到遊戲」；文字和圖片寫進 pck，只改這些可以按「只裝新圖和文字（不編譯）」。"
    + (C.counts.other ? "「其他」是認得出類別、但編輯器沒有表單的東西（例如新地圖、營火選項、先古之民），請用 AI 改。" : "")));
  const I = C.image_stats;
  if (I && I.items && I.pictures) {
    const how = [["code", "程式碼裡的路徑"], ["name", "名字"], ["manual", "手動"]].filter(([k]) => I[k]).map(([k, t]) => `${t} ${I[k]}`);
    box.append(h("p", { class: "muted" }, `圖片：${I.items} 項裡有 ${I.matched} 項配對到圖（${Math.round(100 * I.matched / I.items)}%${how.length ? "，" + how.join("、") : ""}）。`
      + (I.matched < I.items ? "沒配到的在左邊標「沒圖」，點進去可以從 pck 的圖片裡挑。" : "")));
  }
  for (const n of C.notes || []) box.append(h("p", { class: "muted" }, n));
  return box;
}

function drawItem(sec, it) {
  const thumb = it.images.length ? ctThumb(it.images[0]) : null;
  sec.append(h("h2", { class: "row" }, thumb, h("span", {}, ctTitle(it)), h("span", { class: "tag" }, CT_KIND[it.kind]),
    it.class && it.class !== ctTitle(it) ? h("span", { class: "muted small" }, it.class) : null));
  if (R.ctSaved) sec.append(h("p", { class: "okbox" }, R.ctSaved));
  sec.append(ctForm(it));
}

function ctThumb(imgId) {
  const im = (R.ctImages || {})[imgId];
  if (im && !im.previewable && !im.replaced) return null;
  return lazyImg(previewUrl(imgId, "current", 96, im && im.v), { class: "ctthumb", alt: "" });
}

function ctForm(it) {
  const box = h("div", { class: "ctform" });
  const status = h("span", { class: "muted" });
  const info = it.info || {};
  if (Object.keys(info).length) box.append(h("p", { class: "muted" }, [info.type, info.rarity, info.target].filter(Boolean).join(" · ")));
  if (it.kind === "other") {
    box.append(h("p", { class: "muted" }, `這是 ${it.base} 的子類別（可能是新地圖、營火選項、先古之民之類的新系統），編輯器沒有它的表單。用上面的「AI 修改」寫你想怎麼改，AI 會看這個檔案。`));
  }
  // numbers
  const numInputs = {};
  if (it.numbers.length) {
    const grid = h("div", { class: "ctnums" });
    for (const n of it.numbers) {
      const inp = h("input", { value: n.value, inputmode: "decimal", style: "width:6em" });
      numInputs[n.key] = [inp, n];
      grid.append(h("label", {}, h("span", {}, n.label), inp));
    }
    box.append(h("h4", {}, "數字"), grid);
  } else if (it.file && it.kind !== "other") {
    box.append(h("p", { class: "muted" }, "程式碼裡沒有找到寫死的數字（可能是算出來的，或寫在別的地方）。要改效果請用「用 AI 改這個」。"));
  }
  // text
  const textInputs = {};
  const langs = Object.keys(it.text).sort((a, b) => (a === "zht" ? -1 : b === "zht" ? 1 : a === "zhs" ? -1 : b === "zhs" ? 1 : a.localeCompare(b)));
  if (langs.length) {
    box.append(h("h4", {}, "文字"), h("p", { class: "muted small" }, "大括號裡的是數字或圖示的位置（例如 {Damage}），改上面的數字，遊戲裡的說明會跟著變，不用動它。"));
    for (const lang of langs) {
      const blk = h("div", { class: "ctlang" }, h("div", { class: "muted" }, CT_LANG[lang] || lang));
      for (const r of it.text[lang]) {
        const ta = h("textarea", { rows: Math.min(6, Math.max(1, Math.ceil(r.text.length / 50) + (r.text.match(/\n/g) || []).length)), value: r.text });
        if (r.edited) ta.title = "原文：" + r.original;
        textInputs[`${lang}\u0000${r.field}`] = [ta, r, lang];
        blk.append(h("label", { class: "ctfield" + (r.edited ? " changed" : "") }, h("span", {}, CT_FIELD[r.field] || r.field), ta));
      }
      box.append(blk);
    }
  } else if (it.kind !== "other") {
    box.append(h("p", { class: "muted" }, ctNoText(it)));
  }
  // pictures
  if (it.kind !== "other" && Object.keys(R.ctImages || {}).length) box.append(ctPictures(it, status));
  const save = h("button", { class: "primary", onclick: async () => {
    const numbers = {}, text = {};
    for (const [k, [inp, n]] of Object.entries(numInputs)) if (inp.value.trim() !== n.value) numbers[k] = inp.value.trim();
    for (const [ta, r, lang] of Object.values(textInputs)) if (ta.value !== r.text) (text[lang] = text[lang] || {})[r.field] = ta.value;
    if (!Object.keys(numbers).length && !Object.keys(text).length) { status.textContent = "沒有改動。"; return; }
    save.disabled = true; status.textContent = "儲存中…";
    try {
      const res = await rq(`/workspaces/${R.ws.id}/contents/save`, { method: "POST", json: { item: it.id, numbers, text } });
      R.ctSaved = `已儲存「${ctTitle(it)}」：${res.changed.join("、") || "沒有改動"}。`
        + (Object.keys(numbers).length ? "數字改在程式碼裡，記得按「編譯並安裝到遊戲」。" : "按「只裝新圖和文字」或「編譯並安裝到遊戲」才會進遊戲。");
      await openWorkspace(R.ws.id);
    } catch (e) { status.textContent = detail(e); save.disabled = false; }
  } }, "儲存");
  const anyEdited = Object.values(it.text).some((rows) => rows.some((r) => r.edited));
  box.append(h("div", { class: "row" },
    it.kind !== "other" && (it.numbers.length || langs.length) ? save : null,
    anyEdited ? h("button", { onclick: async () => {
      try { await rq(`/workspaces/${R.ws.id}/contents/reset-text`, { method: "POST", json: { item: it.id } }); openWorkspace(R.ws.id); }
      catch (e) { status.textContent = detail(e); }
    } }, "文字改回原文") : null,
    it.file && R.ws.code !== false ? h("button", { onclick: () => focusAi("item") }, "用 AI 改這個") : null,
    it.file ? h("button", { onclick: () => openFile(it.file) }, "看程式碼") : null,
    status));
  return box;
}

const CT_IMG_SRC = { code: "從程式碼裡寫的路徑找到", name: "依名字配對", manual: "你手動選的" };

// The item's pictures: replace them in place, or pick which pck picture is this item's.
function ctPictures(it, status) {
  const box = h("div");
  const pick = h("div");
  const linkTo = async (images) => {
    status.textContent = "配對中…";
    try {
      const r = await rq(`/workspaces/${R.ws.id}/contents/images`, { method: "POST", json: { item: it.id, images } });
      const i = R.contents.items.findIndex((x) => x.id === it.id);
      if (i >= 0) R.contents.items[i] = r.item;
      R.ctSaved = images ? `「${ctTitle(it)}」的圖改成你選的。換圖或改文字後按安裝才會進遊戲。` : `「${ctTitle(it)}」改回自動配對。`;
      drawGroups();
      renderSel();
    } catch (e) { status.textContent = detail(e); }
  };
  const chooser = () => {
    pick.innerHTML = "";
    const q = h("input", { class: "wssearch", placeholder: "搜尋圖片名稱或資料夾" });
    const grid = h("div", { class: "imggrid pickgrid" });
    const all = Object.values(R.ctImages || {});
    const draw = () => {
      grid.innerHTML = "";
      const t = q.value.trim().toLowerCase();
      const list = all.filter((im) => !t || `${im.folder}/${im.label}`.toLowerCase().includes(t));
      for (const im of list.slice(0, 200)) grid.append(ctPickCard(im, () => linkTo([im.id])));
      if (list.length > 200) grid.append(h("p", { class: "muted small" }, `還有 ${list.length - 200} 張，請用搜尋縮小範圍。`));
      if (!list.length) grid.append(h("p", { class: "muted small" }, "沒有符合的圖片。"));
    };
    q.oninput = draw;
    draw();
    pick.append(h("p", { class: "muted small" }, "點一張圖就配對給這一項（只改編輯器裡的配對，不會動到模組）。"), q, grid,
      h("button", { class: "small", onclick: () => { pick.innerHTML = ""; } }, "收起"));
    q.focus();
  };
  const actions = h("div", { class: "row" },
    h("button", { class: "small", onclick: chooser }, it.images.length ? "配對別張圖" : "從全部圖片挑一張"),
    it.image_src === "manual" ? h("button", { class: "small", onclick: () => linkTo(null) }, "改回自動配對") : null);
  if (it.images.length) {
    const fit = h("select", {}, Object.entries(FIT_TXT).map(([k, v]) => h("option", { value: k }, v)));
    fit.value = R.fit || "cover";
    fit.onchange = () => { R.fit = fit.value; };
    const grid = h("div", { class: "imggrid" });
    for (const id of it.images) {
      const im = (R.ctImages || {})[id];
      if (im) grid.append(imgCard(im, fit, status, () => openWorkspace(R.ws.id)));
    }
    box.append(h("h4", {}, "圖片 ", h("span", { class: "muted small" }, CT_IMG_SRC[it.image_src] || "")),
      h("div", { class: "row" }, "換圖時尺寸不同：", fit), grid, actions, pick);
  } else {
    box.append(h("h4", {}, "圖片"), h("p", { class: "warnbox" }, it.image_note || "沒有配對到圖片。"));
    const guess = (it.image_guess || []).map((id) => (R.ctImages || {})[id]).filter(Boolean);
    if (guess.length) {
      box.append(h("p", { class: "muted small" }, "名字接近的圖，點一下就配對："),
        h("div", { class: "imggrid pickgrid" }, guess.map((im) => ctPickCard(im, () => linkTo([im.id])))));
    }
    box.append(actions, pick);
  }
  return box;
}

function ctPickCard(im, onpick) {
  const pic = im.previewable || im.replaced ? lazyImg(previewUrl(im.id, "current", 160, im.v), { alt: "" }) : h("div", { class: "noprev" }, "無法預覽");
  return h("button", { class: "imgcard pickcard", title: im.id, onclick: onpick }, pic,
    h("span", { class: "small" }, h("strong", {}, im.label), h("span", { class: "muted" }, im.folder)));
}

function ctNoText(it) {
  return it.loc_id ? "pck 裡沒有這個項目的文字。" : "pck 裡找不到這個項目的文字（名稱可能寫在程式碼或別的檔案裡）。";
}
