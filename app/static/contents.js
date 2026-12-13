"use strict";
// "模組內容" in an installed mod's workspace: the cards, relics, events, powers
// and potions recognized in the decompiled code and the pck's text, editable
// item by item. Numbers go into the C# source (compile afterwards); text and
// pictures go into the rebuilt pck. Anything else is listed for the AI.
// Uses helpers from app.js (h) and repair.js (R, rq, detail, previewUrl, lazyImg, imgCard,
// openFile, openWorkspace, FIT_TXT).

const CT_KIND = { card: "卡片", relic: "遺物", event: "事件", power: "能力", potion: "藥水", other: "其他" };
const CT_FIELD = { title: "名稱", description: "說明", flavor: "風味文字", smartDescription: "說明（動態）", selectionScreenPrompt: "選擇時的提示" };
const CT_LANG = { zhs: "簡體中文", zht: "繁體中文", eng: "英文", jpn: "日文", kor: "韓文", deu: "德文", fra: "法文", spa: "西班牙文", rus: "俄文", ptb: "葡萄牙文" };

function contentsPanel() {
  const sec = h("section", { class: "panel", id: "rContents" }, h("h2", {}, "模組內容"), h("span", { class: "spin" }));
  loadContents(sec);
  return sec;
}

function ctTitle(it) {
  for (const lang of ["zht", "zhs", "eng"]) {
    const r = (it.text[lang] || []).find((x) => x.field === "title");
    if (r && r.text) return r.text;
  }
  for (const rows of Object.values(it.text)) { const r = rows.find((x) => x.field === "title"); if (r && r.text) return r.text; }
  return it.class || it.loc_id;
}

async function loadContents(sec) {
  let C;
  try { C = await rq(`/workspaces/${R.ws.id}/contents`); } catch (e) { sec.lastChild.replaceWith(h("p", {}, detail(e))); return; }
  try { R.ctImages = Object.fromEntries((await rq(`/workspaces/${R.ws.id}/images`)).images.map((x) => [x.id, x])); } catch (_) { R.ctImages = {}; }
  R.contents = C;
  sec.innerHTML = "";
  sec.append(h("h2", {}, "模組內容"));
  if (R.ctSaved) { sec.append(h("p", { class: "okbox" }, R.ctSaved)); R.ctSaved = ""; }
  const known = C.items.filter((x) => x.kind !== "other");
  const counts = Object.entries(C.counts).filter(([, n]) => n);
  if (!C.items.length) {
    sec.append(h("p", { class: "muted" }, "沒有認出卡片、遺物、事件、能力或藥水。這個模組可能是修改遊戲原有的東西，或加了新系統（地圖、營火選項、先古之民等），請用下面的「用 AI 修改」寫你想怎麼改。"));
    return;
  }
  sec.append(h("p", { class: "muted" }, "辨識到：" + counts.map(([k, n]) => `${CT_KIND[k]} ${n}`).join("、") + "。"
    + "數字改的是程式碼，改完要按「編譯並安裝到遊戲」；文字和圖片寫進 pck，只改文字或圖片可以按「只裝新圖和文字（不編譯）」。"
    + (C.counts.other ? "「其他」是認得出類別但沒有表單的東西，請按「用 AI 改這個」。" : "")));
  for (const n of C.notes || []) sec.append(h("p", { class: "muted" }, n));
  if (!known.length) sec.append(h("p", { class: "muted" }, "沒有認出卡片、遺物或事件，只有下面這些類別。"));
  let kind = R.ctKind && C.counts[R.ctKind] ? R.ctKind : "";
  const chips = h("div", { class: "row" });
  const search = h("input", { placeholder: "搜尋名稱或類別", value: R.ctQuery || "", style: "max-width:220px" });
  const list = h("div", { class: "ctlist" });
  const drawChips = () => {
    chips.innerHTML = "";
    chips.append(h("button", { class: "small" + (kind ? "" : " primary"), onclick: () => { kind = ""; R.ctKind = ""; drawChips(); draw(); } }, `全部 ${C.items.length}`));
    for (const [k, n] of counts) chips.append(h("button", { class: "small" + (kind === k ? " primary" : ""), onclick: () => { kind = k; R.ctKind = k; drawChips(); draw(); } }, `${CT_KIND[k]} ${n}`));
    chips.append(search);
  };
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    R.ctQuery = search.value;
    list.innerHTML = "";
    const shown = C.items.filter((it) => (!kind || it.kind === kind)
      && (!q || `${ctTitle(it)} ${it.class} ${it.loc_id}`.toLowerCase().includes(q)));
    for (const it of shown) list.append(ctRow(it, sec));
    if (!shown.length) list.append(h("p", { class: "muted" }, "沒有符合的項目。"));
  };
  search.oninput = draw;
  drawChips();
  sec.append(chips, list);
  draw();
  if (R.ctOpen) {
    const el = [...list.querySelectorAll(".ctitem")].find((x) => x.dataset.item === R.ctOpen);
    if (el) { el.open = true; el.dispatchEvent(new Event("toggle")); el.scrollIntoView({ block: "start" }); }
  }
}

function ctRow(it, sec) {
  const edited = Object.values(it.text).some((rows) => rows.some((r) => r.edited));
  const thumb = it.images.length ? ctThumb(it.images[0]) : h("span", { class: "ctthumb" });
  const nums = it.numbers.filter((n) => !n.upgrade).map((n) => `${n.label} ${n.value}`)
    .concat(it.numbers.filter((n) => n.upgrade).map((n) => `${n.label} ${n.value}`)).join(" · ");
  const det = h("details", { class: "ctitem", "data-item": it.id },
    h("summary", {}, thumb,
      h("span", { class: "ctname" }, h("strong", {}, ctTitle(it)), " ", h("span", { class: "tag" }, CT_KIND[it.kind]),
        edited ? h("span", { class: "tag warn" }, "文字改過") : null,
        h("div", { class: "muted small" }, it.kind === "other" ? `${it.class}（${it.base}）· ${it.file}` : (nums || (it.file ? it.class : "只有文字，沒有程式碼"))))));
  det.addEventListener("toggle", () => {
    if (!det.open) { if (R.ctOpen === it.id) R.ctOpen = ""; return; }
    R.ctOpen = it.id;
    if (!det.querySelector(".ctform")) det.append(ctForm(it, sec));
  });
  return det;
}

function ctThumb(imgId) {
  const im = (R.ctImages || {})[imgId];
  if (im && !im.previewable && !im.replaced) return h("span", { class: "ctthumb" });
  return lazyImg(previewUrl(imgId, "current", 96, im && im.v), { class: "ctthumb", alt: "" });
}

function ctForm(it, sec) {
  const box = h("div", { class: "ctform" });
  const status = h("span", { class: "muted" });
  const info = it.info || {};
  if (Object.keys(info).length) box.append(h("p", { class: "muted" }, [info.type, info.rarity, info.target].filter(Boolean).join(" · ")));
  if (it.kind === "other") {
    box.append(h("p", { class: "muted" }, `這是 ${it.base} 的子類別，編輯器沒有它的表單。按「用 AI 改這個」寫你想怎麼改，AI 會看這個檔案。`));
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
  if (it.images.length) {
    const fit = h("select", {}, Object.entries(FIT_TXT).map(([k, v]) => h("option", { value: k }, v)));
    fit.value = R.fit || "cover";
    fit.onchange = () => { R.fit = fit.value; };
    const grid = h("div", { class: "imggrid" });
    for (const id of it.images) {
      const im = (R.ctImages || {})[id];
      if (im) grid.append(imgCard(im, fit, status, () => openWorkspace(R.ws.id)));
    }
    box.append(h("h4", {}, "圖片"), h("div", { class: "row" }, "尺寸不同時：", fit), grid);
  }
  const save = h("button", { class: "primary", onclick: async () => {
    const numbers = {}, text = {};
    for (const [k, [inp, n]] of Object.entries(numInputs)) if (inp.value.trim() !== n.value) numbers[k] = inp.value.trim();
    for (const [ta, r, lang] of Object.values(textInputs)) if (ta.value !== r.text) (text[lang] = text[lang] || {})[r.field] = ta.value;
    if (!Object.keys(numbers).length && !Object.keys(text).length) { status.textContent = "沒有改動。"; return; }
    save.disabled = true; status.textContent = "儲存中…";
    try {
      const res = await rq(`/workspaces/${R.ws.id}/contents/save`, { method: "POST", json: { item: it.id, numbers, text } });
      R.ctOpen = it.id;
      R.ctSaved = `已儲存「${ctTitle(it)}」：${res.changed.join("、") || "沒有改動"}。`
        + (Object.keys(numbers).length ? "數字改在程式碼裡，記得按「編譯並安裝到遊戲」。" : "按「只裝新圖和文字」或「編譯並安裝到遊戲」才會進遊戲。");
      openWorkspace(R.ws.id);
    } catch (e) { status.textContent = detail(e); save.disabled = false; }
  } }, "儲存");
  const anyEdited = Object.values(it.text).some((rows) => rows.some((r) => r.edited));
  box.append(h("div", { class: "row" },
    it.kind !== "other" && (it.numbers.length || langs.length) ? save : null,
    anyEdited ? h("button", { onclick: async () => {
      try { await rq(`/workspaces/${R.ws.id}/contents/reset-text`, { method: "POST", json: { item: it.id } }); R.ctOpen = it.id; openWorkspace(R.ws.id); }
      catch (e) { status.textContent = detail(e); }
    } }, "文字改回原文") : null,
    it.file ? h("button", { onclick: () => ctAskAI(it) }, "用 AI 改這個") : null,
    it.file ? h("button", { onclick: () => openFile(it.file) }, "看程式碼") : null,
    status));
  return box;
}

function ctNoText(it) {
  return it.loc_id ? "pck 裡沒有這個項目的文字。" : "pck 裡找不到這個項目的文字（名稱可能寫在程式碼或別的檔案裡）。";
}

function ctAskAI(it) {
  const ta = document.querySelector("#rAiText");
  if (!ta) return;
  R.aiFiles = [it.file];
  ta.value = `「${ctTitle(it)}」（${it.class}）：`;
  ta.scrollIntoView({ block: "center" });
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);
}
