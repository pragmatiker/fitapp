// FitApp PWA: plain JS, no build step. Talks to the FastAPI backend under /api.
const $ = s => document.querySelector(s);
// The app is meant to sit behind a login at the reverse proxy (e.g. Authelia forward auth).
// When that session has expired, API calls come back as 401 or as a redirect to the login page.
// A full page load lets the proxy send the browser to the login; the guard prevents reload loops.
function toLogin() {
  const last = +sessionStorage.getItem("loginRedirect") || 0;
  if (Date.now() - last > 30000) {
    sessionStorage.setItem("loginRedirect", Date.now());
    location.reload();
  }
  return new Error("Sitzung abgelaufen, bitte neu anmelden");
}
const api = async (path, opts = {}) => {
  const r = await fetch("/api" + path, { ...opts, redirect: "manual",
    headers: { Accept: "application/json", "X-Requested-With": "XMLHttpRequest", ...opts.headers } });
  if (r.status === 401 || r.type === "opaqueredirect") throw toLogin();
  if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).detail || r.statusText), { status: r.status });
  return r.status === 204 ? null : r.json();
};
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
// action = { label, run }: adds a button to the toast (used for undo) and keeps it open longer
const toast = (msg, action) => {
  const t = $("#toast"); t.textContent = msg;
  if (action) { const b = document.createElement("button"); b.textContent = action.label; b.onclick = () => { t.hidden = true; action.run(); }; t.append(b); }
  t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, action ? 6000 : 2500);
};
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";");
const icon = name => `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;  // icon set: see index.html
const fmt = n => n == null ? "–" : Math.round(n).toLocaleString("de-DE");

// ---------- date handling ----------
const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
let day = iso(new Date());
const shiftDay = n => { const d = new Date(day); d.setDate(d.getDate() + n); day = iso(d); refresh(); };
const goToday = () => { const t = iso(new Date()); if (day !== t) { day = t; refresh(); } };
$("#dayLabel").onclick = goToday;
$("#foodDayShow").onclick = () => showDay();
$("#prevDay").onclick = () => shiftDay(-1);
$("#nextDay").onclick = () => { if (day < iso(new Date())) shiftDay(1); };

// ---------- tabs ----------
document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav button").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
  // The day arrows only mean something where a day is logged or shown; Verlauf has its own range, Settings has no day.
  $("header").hidden = b.dataset.tab === "trends" || b.dataset.tab === "goals";
  if (b.dataset.tab === "trends") loadTrends();
  if (b.dataset.tab === "goals") { loadGoals(); loadKeys(); }
  if (b.dataset.tab !== "food") stopScan(); else { drawMealPick(); loadTemplates(); }
  if (b.dataset.tab === "today" && !keepDay) goToday();  // "Heute" always means today, whatever day was picked before
});
// The way back to a day picked with the arrows: opens the day view without the jump to today.
let keepDay = false;
const showDay = () => { keepDay = true; openTab("today"); keepDay = false; };
const logged = () => toast(`Eingetragen: ${MEALS[meal]} ✓`, { label: "Anzeigen", run: showDay });

// ---------- meals ----------
const MEALS = { breakfast: "Frühstück", lunch: "Mittagessen", dinner: "Abendessen", snack: "Snack" };
const mealByTime = () => { const h = new Date().getHours() + new Date().getMinutes() / 60;
  return h < 10 ? "breakfast" : h >= 11.5 && h < 14.5 ? "lunch" : h >= 17.5 && h < 21.5 ? "dinner" : "snack"; };
let meal = mealByTime(), mealPicked = false;  // a manual choice sticks until the app is reloaded
let templates = [], editingTemplate = null;   // meal templates (see further down) and the id of the one opened with the pencil
function drawMealPick() {
  if (!mealPicked) meal = mealByTime();
  $("#mealPick").replaceChildren(...Object.entries(MEALS).map(([k, label]) => {
    const b = Object.assign(document.createElement("button"), { textContent: label, className: k === meal ? "active" : "" });
    b.onclick = () => { meal = k; mealPicked = true; drawMealPick(); };
    return b;
  }));
  drawTemplates();
}

// ---------- meal templates ----------
// A template is a saved copy of the foods of one meal (made on the Heute tab). The Essen tab lists the templates saved
// from the chosen meal first and the others folded away; the plus logs every food as its own entry.
const sumOf = (items, k) => items.reduce((a, i) => a + (i[k] || 0), 0);
async function loadTemplates() {
  try { templates = await api("/meal-templates"); } catch (e) { toast("Fehler: " + e.message); return; }
  drawTemplates();
}
async function logTemplate(t) {
  let entries;
  try { entries = await post(`/meal-templates/${t.id}/log`, { day, meal, eaten_at: nowTime() }); }
  catch (e) { toast("Fehler: " + e.message); return; }
  refresh();
  toast(`${t.name} eingetragen: ${MEALS[meal]} ✓`, { label: "Rückgängig", run: async () => {
    await Promise.all(entries.map(e => api(`/food-log/${e.id}`, { method: "DELETE" }).catch(() => {})));
    refresh();
  } });
}
function templateRows(t, showMeal) {
  const where = showMeal && t.meal ? " · " + MEALS[t.meal] : "";
  const row = li(`<span>${esc(t.name)}<small>${t.items.length} Lebensmittel${where}</small></span><b>${fmt(sumOf(t.items, "kcal"))} kcal</b>
    <button class="tpledit" aria-label="Vorlage bearbeiten">${icon("edit")}</button>
    <button class="tpladd" aria-label="Vorlage eintragen">${icon("plus")}</button>
    <small class="rowmacros">${macros(sumOf(t.items, "protein_g"), sumOf(t.items, "carbs_g"), sumOf(t.items, "fat_g"))}</small>`);
  row.querySelector(".tpladd").onclick = () => logTemplate(t);
  row.querySelector(".tpledit").onclick = () => { editingTemplate = editingTemplate === t.id ? null : t.id; drawTemplates(); };
  if (editingTemplate !== t.id) return [row];
  const box = li(`<form><label>Name <input name="name" required maxlength="60" value="${esc(t.name)}"></label>
    <ul class="list">${t.items.map(i => `<li><span>${esc(i.name)}</span><b>${i.grams == null ? fmt(i.kcal) + " kcal" : fmt(i.grams) + " g"}</b></li>`).join("")}</ul>
    <div class="row"><button class="primary">Speichern</button><button type="button" class="danger">${icon("trash")} Vorlage löschen</button></div></form>`);
  box.className = "tplbox";
  const change = async (opts, msg) => {
    try { await api(`/meal-templates/${t.id}`, { headers: { "Content-Type": "application/json" }, ...opts }); toast(msg); }
    catch (e) { toast("Fehler: " + e.message); }
    editingTemplate = null; loadTemplates();
  };
  box.querySelector("form").onsubmit = e => { e.preventDefault();
    change({ method: "PATCH", body: JSON.stringify({ name: e.target.elements.name.value }) }, "Vorlage gespeichert ✓"); };
  box.querySelector(".danger").onclick = () => change({ method: "DELETE" }, `Vorlage „${t.name}“ gelöscht`);
  return [row, box];
}
function drawTemplates() {
  const mine = templates.filter(t => t.meal === meal), rest = templates.filter(t => t.meal !== meal);
  $("#tplList").replaceChildren(...mine.flatMap(t => templateRows(t, false)));
  $("#tplEmpty").hidden = mine.length > 0;
  $("#tplEmpty").textContent = templates.length ? `Noch keine Vorlage für ${MEALS[meal]}.`
    : "Noch keine Vorlagen. Auf dem Heute-Tab unter einer Mahlzeit „Als Vorlage speichern“ antippen.";
  $("#tplHint").hidden = !templates.length;
  $("#tplHint").textContent = `Plus trägt alles bei ${MEALS[meal]} ein. Einzelne Einträge kannst du danach auf Heute ändern oder löschen.`;
  $("#tplMore").hidden = !rest.length;
  $("#tplMore summary").textContent = `Weitere Vorlagen (${rest.length})`;
  $("#tplMoreList").replaceChildren(...rest.flatMap(t => templateRows(t, true)));
}
// Heute tab, under the entries of a meal: asks for a name and saves that meal of the shown day as a template.
function templateSaveButton(key, count) {
  const b = Object.assign(document.createElement("button"), { className: "mealact", innerHTML: `${icon("bookmark")} Als Vorlage speichern` });
  b.onclick = () => {
    const f = Object.assign(document.createElement("form"), { className: "tplsave" });
    f.innerHTML = `<label>Name der Vorlage <span class="row"><input name="name" required maxlength="60" placeholder="z. B. Standard-Frühstück"><button class="primary">Speichern</button></span></label>
      <small>${count} Lebensmittel mit ${count === 1 ? "seiner Menge wird" : "ihren Mengen werden"} gemerkt.</small>`;
    f.onsubmit = async e => {
      e.preventDefault();
      try { const t = await post("/meal-templates", { name: f.elements.name.value, day, meal: key }); toast(`Vorlage „${t.name}“ gespeichert ✓`); }
      catch (err) { toast("Fehler: " + err.message); return; }
      f.replaceWith(templateSaveButton(key, count));
    };
    b.replaceWith(f); f.elements.name.focus();
  };
  return b;
}

const nowTime = () => day === iso(new Date()) ? new Date().toTimeString().slice(0, 5) : null;

// ---------- goals: rings on the Heute tab and the goals form on the Settings tab ----------
// Macro values in words and in the ring colours, same order as the rings. Returns HTML.
const MACRO_COLOURS = { carbs: "#14b8a6", fat: "#a855f7", protein: "#f59e0b" };
const macros = (p, c, f) => [["Carbs", c, "carbs"], ["Fett", f, "fat"], ["Protein", p, "protein"]]
  .map(([label, v, k]) => `<span class="macro"><i class="dot" style="background:${MACRO_COLOURS[k]}"></i>${label} <b>${fmt(v)} g</b></span>`).join(" ");
const RINGS = [  // key in summary.intake, key in goals, label, unit, colour
  ["kcal", "kcal_target", "Kalorien", "kcal", "#22c55e"], ["carbs_g", "carbs_g", "Carbs", "g", MACRO_COLOURS.carbs],
  ["fat_g", "fat_g", "Fett", "g", MACRO_COLOURS.fat], ["protein_g", "protein_g", "Protein", "g", MACRO_COLOURS.protein]];
const R = 42, CIRC = 2 * Math.PI * R;
function ring(label, unit, colour, eaten, target) {
  eaten = Math.round(eaten || 0);
  const left = target == null ? null : Math.round(target) - eaten, over = left != null && left < 0;
  const part = target ? Math.min(eaten / target, 1) : 0;
  const el = Object.assign(document.createElement("div"), { className: "ring" });
  el.innerHTML = `<b style="color:${colour}">${label}</b>
    <svg viewBox="0 0 100 100" role="img" aria-label="${label}: ${eaten} ${unit}${target == null ? "" : " von " + Math.round(target)}">
      <circle class="track" cx="50" cy="50" r="${R}" fill="none" stroke-width="9"/>
      <circle ${over ? 'class="over"' : `stroke="${colour}"`} cx="50" cy="50" r="${R}" fill="none" stroke-width="9" stroke-linecap="round"
        stroke-dasharray="${part * CIRC} ${CIRC}" transform="rotate(-90 50 50)"/>
      <text x="50" y="${target == null ? 57 : 52}" text-anchor="middle">${fmt(eaten)}</text>
      ${target == null ? "" : `<text class="of" x="50" y="67" text-anchor="middle">/${fmt(target)} ${unit}</text>`}
    </svg>
    <small class="${over ? "warn" : ""}">${left == null ? unit : over ? `${fmt(-left)} ${unit} drüber` : `noch ${fmt(left)} ${unit}`}</small>`;
  return el;
}
function drawRings(intake, goals) {
  $("#rings").replaceChildren(...RINGS.map(([k, g, label, unit, colour]) => ring(label, unit, colour, intake[k], goals ? goals[g] : null)));
  $("#goalsHint").hidden = !!goals;
}
const openTab = name => document.querySelector(`nav button[data-tab=${name}]`).click();
$("#goalsHint").onclick = () => openTab("goals");

const GOAL_FIELDS = ["kcal_target", "protein_pct", "carbs_pct", "fat_pct"];
let currentWeight = null;  // latest Garmin weight from the last summary, for the hint under the target weight
function goalsPreview() {
  const f = $("#goalsForm"), v = Object.fromEntries(GOAL_FIELDS.map(k => [k, +f.elements[k].value || 0]));
  const sum = v.protein_pct + v.carbs_pct + v.fat_pct, g = (pct, per) => fmt(v.kcal_target * pct / 100 / per);
  $("#goalsPreview").textContent = (sum === 100 ? "Summe 100 % ✓" : `Summe ${fmt(sum)} %, es müssen 100 % sein`)
    + (v.kcal_target ? ` · Protein ${g(v.protein_pct, 4)} g · Carbs ${g(v.carbs_pct, 4)} g · Fett ${g(v.fat_pct, 9)} g` : "");
  const target = +f.elements.target_weight_kg.value || null, kg = n => n.toLocaleString("de-DE", { maximumFractionDigits: 1 });
  const diff = target && currentWeight ? Math.round((currentWeight - target) * 10) / 10 : null;
  $("#weightPreview").hidden = diff === null;
  if (diff !== null) $("#weightPreview").textContent = `Aktuell ${kg(currentWeight)} kg laut Garmin · `
    + (diff ? `noch ${kg(Math.abs(diff))} kg ${diff > 0 ? "abnehmen" : "zunehmen"}` : "Ziel erreicht");
  return sum === 100 ? { ...v, target_weight_kg: target } : null;
}
async function loadGoals() {
  try {
    const g = await api("/settings");
    if (g) for (const k of [...GOAL_FIELDS, "target_weight_kg"]) $("#goalsForm").elements[k].value = g[k] ?? "";
    goalsPreview();
  } catch (e) { toast("Fehler: " + e.message); }
}
$("#goalsForm").oninput = goalsPreview;
$("#goalsForm").onsubmit = async e => {
  e.preventDefault();
  const v = goalsPreview();
  if (!v) { toast("Protein, Carbs und Fett müssen zusammen 100 % ergeben"); return; }
  try {
    await api("/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(v) });
    toast("Ziele gespeichert ✓"); await refresh(); openTab("today");
  } catch (err) { toast("Fehler: " + err.message); }
};

// ---------- API keys (Settings tab): write-only, the server never sends a key back ----------
const keyForm = name => $(`.keyform[data-key="${name}"]`);
function drawKey(name, k) {
  const f = keyForm(name), end = k.last4 ? ` · endet auf ${k.last4}` : "";
  f.querySelector(".keystate").textContent = !k.is_set ? "Nicht gesetzt"
    : (k.source === "app" ? "In der App gespeichert" : "Aus der .env-Datei") + end;
  f.querySelector(".keydel").hidden = k.source !== "app";
}
async function loadKeys() {
  try { for (const [name, k] of Object.entries(await api("/settings/keys"))) drawKey(name, k); }
  catch (e) { toast("Fehler: " + e.message); }
}
// Garmin tries the key right away; the key is saved even if that login fails.
const keySaved = (name, k) => name !== "garmin" || k.connected == null ? "Schlüssel gespeichert ✓"
  : k.connected ? "Gespeichert, Garmin verbunden ✓" : "Gespeichert, aber die Anmeldung bei Garmin ist fehlgeschlagen";
document.querySelectorAll(".keyform").forEach(f => {
  const name = f.dataset.key;
  f.onsubmit = async e => {
    e.preventDefault();
    try {
      const k = await api("/settings/keys/" + name, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: f.elements.value.value }) });
      f.reset(); drawKey(name, k); toast(keySaved(name, k)); refresh();
    } catch (err) {
      toast(err.status === 422 ? (name === "garmin"
        ? "Nicht gespeichert: Das ist kein vollständiger Garmin-Schlüssel (Prüfsumme stimmt nicht)"
        : "Nicht gespeichert: Der Schlüssel ist zu kurz") : "Fehler: " + err.message);
    }
  };
  f.querySelector(".keydel").onclick = async () => {
    try {
      const k = await api("/settings/keys/" + name, { method: "DELETE" });
      drawKey(name, k); toast(k.is_set ? "Entfernt, es gilt wieder der Schlüssel aus der .env-Datei" : "Schlüssel entfernt"); refresh();
    } catch (err) { toast("Fehler: " + err.message); }
  };
});

// ---------- today ----------
function li(html, onDelete) {
  const el = document.createElement("li");
  el.innerHTML = html;
  if (onDelete) { const b = document.createElement("button"); b.className = "del"; b.innerHTML = icon("x"); b.ariaLabel = "Löschen"; b.onclick = onDelete; el.append(b); }
  return el;
}
// Swipe a row to the left and it stops with a red trash button docked at its right edge; only a tap on that button deletes.
// Touching anywhere else (also the row itself) closes it. Vertical movement stays a normal scroll (touch-action: pan-y in the CSS).
const SWIPE_OPEN = 70;   // px the row moves: trash button width plus gap, see style.css
let openRow = null;
let rowClosedAt = 0;   // a tap that only closes an open row must not also open the amount sheet
const closeRow = () => { if (openRow) { openRow.style.transform = ""; openRow = null; rowClosedAt = Date.now(); } };
document.addEventListener("pointerdown", e => { if (openRow && !e.target.closest(".trash")) closeRow(); }, true);
function swipeToDelete(el, onDelete) {
  const trash = Object.assign(document.createElement("button"), { className: "trash", innerHTML: icon("trash"), ariaLabel: "Löschen", tabIndex: -1 });
  trash.onclick = () => { openRow = null; onDelete(); };
  el.append(trash);
  let x0 = null, y0, dx, dir;   // dir: null = undecided, "x" = swiping, "y" = scrolling
  const settle = open => { el.style.transition = ""; el.style.transform = open ? `translateX(${-SWIPE_OPEN}px)` : ""; openRow = open ? el : openRow === el ? null : openRow; x0 = null; };
  el.addEventListener("touchstart", e => {
    if (e.touches.length !== 1) return settle(false);
    ({ clientX: x0, clientY: y0 } = e.touches[0]); dx = 0; dir = null; el._dragged = false;
  }, { passive: true });
  el.addEventListener("touchmove", e => {
    if (x0 == null || dir === "y") return;
    const mx = e.touches[0].clientX - x0, my = e.touches[0].clientY - y0;
    if (!dir) {
      if (Math.abs(mx) < 8 && Math.abs(my) < 8) return;
      dir = mx < 0 && Math.abs(mx) > Math.abs(my) ? "x" : "y";
      if (dir === "y") return;
      el.style.transition = "none"; el._dragged = true;
    }
    dx = Math.max(-SWIPE_OPEN, Math.min(0, mx));
    el.style.transform = `translateX(${dx}px)`;
  }, { passive: true });
  el.addEventListener("touchend", () => { if (dir === "x" && x0 != null) settle(-dx > SWIPE_OPEN / 2); });
  el.addEventListener("touchcancel", () => settle(false));
}
// Sheet to change the amount of a logged entry; kcal and macros scale with it (the server does the same sum on save).
function editAmount(f) {
  openSheet(`<h2>${esc(f.name)}</h2>
    <label for="eaGrams">Menge (g)</label>
    <input id="eaGrams" type="number" inputmode="decimal" min="0.1" step="any" value="${+f.grams}">
    <p class="muted"><b id="eaKcal"></b> kcal<br><span id="eaMacros"></span></p>
    <button id="eaSave" class="primary">Speichern</button>`);
  const input = $("#eaGrams");
  const preview = () => {
    const g = +input.value, k = g / f.grams;
    $("#eaKcal").textContent = g > 0 ? fmt(f.kcal * k) : "–";
    $("#eaMacros").innerHTML = g > 0 ? macros(f.protein_g * k, f.carbs_g * k, f.fat_g * k) : "";
    $("#eaSave").disabled = !(g > 0);
  };
  const save = async () => {
    const g = +input.value; if (!(g > 0)) return;
    try { await api(`/food-log/${f.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ grams: g }) }); }
    catch (e) { toast("Fehler: " + e.message); return; }
    closeSheet(); toast(`${f.name}: ${fmt(g)} g ✓`); refresh();
  };
  input.oninput = preview; input.onfocus = () => input.select(); input.onkeydown = e => { if (e.key === "Enter") save(); };
  $("#eaSave").onclick = save; preview(); input.focus(); input.select();
}
// Deletes at once and offers to put the entry back (a new row with the same values).
async function deleteFood(f) {
  try { await api(`/food-log/${f.id}`, { method: "DELETE" }); }
  catch (e) { toast("Fehler: " + e.message); return refresh(); }
  refresh();
  toast(`${f.name} gelöscht`, { label: "Rückgängig", run: async () => {
    const { day, eaten_at, meal, name, grams, kcal, protein_g, carbs_g, fat_g, note, source } = f;
    try { await post("/food-log", { day, eaten_at, meal, name, grams, kcal, protein_g, carbs_g, fat_g, note, source }); }
    catch (e) { toast("Fehler: " + e.message); }
    refresh();
  } });
}
function fillList(sel, items, render, empty) {
  const ul = $(sel); ul.innerHTML = "";
  if (!items.length) ul.append(Object.assign(document.createElement("li"), { className: "empty", textContent: empty }));
  items.forEach(i => ul.append(render(i)));
}

// Food of the day, grouped by meal with a kcal sum per meal. Entries without a meal come last.
function drawFood(food) {
  const box = $("#foodGroups"); box.innerHTML = "";
  if (!food.length) { box.innerHTML = `<ul class="list"><li class="empty">Noch nichts eingetragen</li></ul>`; return; }
  for (const [key, label] of [...Object.entries(MEALS), [null, "Ohne Mahlzeit"]]) {
    const items = food.filter(f => (f.meal ?? null) === key);
    if (!items.length) continue;
    // A frame per meal; its top edge is the legend: name and kcal with the frame line drawn between them. Macro sums are the first line inside.
    const group = Object.assign(document.createElement("fieldset"), { className: "meal" });
    const sum = k => items.reduce((a, f) => a + (f[k] || 0), 0);
    group.innerHTML = `<legend><div class="mealhead"><b>${label}</b><i></i><span>${fmt(sum("kcal"))} kcal</span></div></legend>
      <small class="mealmacros">${macros(sum("protein_g"), sum("carbs_g"), sum("fat_g"))}</small>`;
    const ul = Object.assign(document.createElement("ul"), { className: "list" });
    for (const f of items) {
      const el = li(`<span>${esc(f.name)}${f.grams == null ? "" : `<small>${fmt(f.grams)} g</small>`}</span><b>${fmt(f.kcal)} kcal</b><small class="rowmacros">${macros(f.protein_g, f.carbs_g, f.fat_g)}</small>`,
        () => deleteFood(f));
      swipeToDelete(el, () => deleteFood(f));
      if (f.grams) {   // tap on the row (not on its buttons) changes the amount
        el.classList.add("editable");
        el.onclick = e => { if (!e.target.closest("select, button") && !el._dragged && Date.now() - rowClosedAt > 500) editAmount(f); };
      }
      const move = Object.assign(document.createElement("select"), { className: "move", ariaLabel: "Mahlzeit ändern" });
      move.innerHTML = `<option value="" hidden></option>` + Object.entries(MEALS).filter(([k]) => k !== key).map(([k, l]) => `<option value="${k}">${l}</option>`).join("");
      move.onchange = async () => {
        try { await api(`/food-log/${f.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ meal: move.value }) }); }
        catch (e) { toast("Fehler: " + e.message); }
        refresh();
      };
      el.lastChild.before(move);
      ul.append(el);
    }
    group.append(ul, templateSaveButton(key, items.length)); box.append(group);
  }
  box.insertAdjacentHTML("beforeend", `<small class="swipehint">Antippen: Menge ändern · Nach links wischen: löschen</small>`);   // shown on touch screens only
}

// Garmin values are refreshed by the server at most every 15 minutes; the button asks right now.
$("#garminRefresh").onclick = async e => {
  const b = e.currentTarget;
  b.disabled = true;
  await refresh(true);
  b.disabled = false;
};

// ---------- coach: a card on Heute (today only) and a sheet with the numbers and the proposal ----------
let coachData = null;
async function loadCoach() {
  const card = $("#coachCard");
  card.hidden = true;
  if (day !== iso(new Date())) return;
  try { coachData = await api("/coach"); } catch { return; }
  const st = coachData.facts.status;
  if (st === "not_enough_data" || st === "no_target" || localStorage.coachLater === iso(new Date())) return;
  $("#coachText").textContent = coachData.text.headline;
  card.hidden = false;
}
$("#coachLater").onclick = () => { localStorage.coachLater = iso(new Date()); $("#coachCard").hidden = true; };
$("#coachOpen").onclick = () => openCoach();
function openCoach() {
  const { facts: f, text: t } = coachData, p = f.proposal;
  const tile = (v, label) => v == null ? "" : `<div><b>${v}</b><small>${label}</small></div>`;
  const declined = p && localStorage.coachDeclined === String(p.kcal_target);
  openSheet(`<h2>Coach</h2>
    <div class="coachtiles">${tile(f.real_burn_kcal == null ? null : fmt(f.real_burn_kcal), "Verbrauch geschätzt (kcal)")}
      ${tile(f.avg_garmin_kcal == null ? null : fmt(f.avg_garmin_kcal), "Garmin sagt (kcal)")}
      ${tile(f.trend_kg_per_week == null ? null : (Math.abs(f.trend_kg_per_week) < 0.05 ? "±0" : (f.trend_kg_per_week > 0 ? "+" : "") + kg1(f.trend_kg_per_week)) + " kg", "Gewicht pro Woche")}
      ${tile(f.avg_balance_kcal == null ? null : fmt(f.avg_balance_kcal), "Bilanz pro Tag (kcal)")}
      ${tile(f.sleep_h_7d == null ? null : kg1(f.sleep_h_7d) + " h", "Schlaf, 7 Tage" + (f.sleep_h_before == null ? "" : ` (davor ${kg1(f.sleep_h_before)})`))}
      ${tile(f.resting_hr_7d == null ? null : f.resting_hr_7d + " bpm", "Ruhepuls, 7 Tage" + (f.resting_hr_before == null ? "" : ` (davor ${f.resting_hr_before})`))}
      ${tile(f.hrv_ms_7d == null ? null : f.hrv_ms_7d + " ms", "HRV, 7 Tage" + (f.hrv_ms_before == null ? "" : ` (davor ${f.hrv_ms_before})`))}</div>
    <p>${esc(t.details)}</p>
    ${p && !declined ? `<div class="coachprop"><p><b>Vorschlag:</b> Tagesziel von ${fmt(p.current_kcal_target)} auf ${fmt(p.kcal_target)} kcal. ${esc(t.suggestion)}</p>
      <div class="coachbtns"><button id="coachApply" class="primary">Ziel übernehmen</button><button id="coachNo">Ablehnen</button></div></div>` : ""}
    <p class="muted">${coachData.ai ? "Formuliert von der KI aus berechneten Zahlen." : "Die KI ist gerade nicht erreichbar, der Text kommt aus Vorlagen."} Berechnet aus den letzten ${f.days_window} Tagen.</p>`);
  $("#coachApply")?.addEventListener("click", async () => {
    try { await post("/coach/apply", { kcal_target: p.kcal_target }); } catch (e) { toast("Fehler: " + e.message); return; }
    closeSheet(); toast(`Tagesziel: ${fmt(p.kcal_target)} kcal`); refresh();
  });
  $("#coachNo")?.addEventListener("click", () => { localStorage.coachDeclined = String(p.kcal_target); closeSheet(); });
}

async function refresh(askGarmin = false) {
  const today = iso(new Date());
  $("#dayLabel").textContent = day === today ? "Heute" : new Date(day).toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "short" });
  $("#foodDay").hidden = day === today; $("#foodDayName").textContent = $("#dayLabel").textContent;
  let s;
  try { s = await api(`/summary?date=${day}${askGarmin === true ? "&refresh=true" : ""}`); } catch (e) { toast("Fehler: " + e.message); return; }
  $("#garminSync").textContent = s.garmin_synced_at
    ? "Garmin-Stand: " + new Date(s.garmin_synced_at).toLocaleString("de-DE", { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" })
    : "Keine Garmin-Daten";
  if (askGarmin === true) toast(s.garmin_synced_at && Date.now() - new Date(s.garmin_synced_at) < 60000 ? "Garmin aktualisiert" : "Garmin nicht erreichbar");
  $("#kcalIn").textContent = fmt(s.intake.kcal);
  $("#kcalOut").textContent = fmt(s.burned.total);
  const bal = $("#kcalBal"); bal.textContent = s.balance == null ? "–" : (s.balance > 0 ? "+" : "") + fmt(s.balance);
  bal.className = "big " + (s.balance == null ? "" : s.balance > 0 ? "pos" : "neg");
  drawRings(s.intake, s.goals);
  loadCoach();
  $("#steps").textContent = fmt(s.steps); $("#weight").textContent = s.weight_kg ? s.weight_kg.toFixed(1) : "–";
  currentWeight = s.weight_kg || null;
  $("#garminActive").textContent = fmt(s.burned.garmin_active);
  drawFood(s.food);
  fillList("#workoutList", s.workouts, w => {
    const el = li(`<span>${esc(w.title)}<small>${esc(w.exercises.map(x => x.exercise).join(", "))}</small></span><span class="chev">${icon("next")}</span>`,
      async () => { await api(`/workouts/${w.id}`, { method: "DELETE" }); refresh(); });
    el.classList.add("tap");
    el.onclick = e => { if (!e.target.closest(".del")) openWorkout(w.id, { to: "heute" }); };   // the X stays a plain delete
    return el;
  }, "Kein Training");
  fillList("#activityList", s.activities || [], a => li(`<span>${esc(a.name || a.type)}<small>${a.duration_min} min${a.distance_km ? " · " + a.distance_km + " km" : ""}</small></span><b>${fmt(a.kcal)} kcal</b>`), "Keine (oder Garmin nicht verbunden)");
}

// ---------- food: barcode ----------
let currentFood = null, currentBarcode = null, scanStop = null, scanStarting = false;
const SCAN_FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e", "code_128"];

// Chrome on some desktops has BarcodeDetector but supports no formats; then ZXing is used as well.
async function nativeDetector() {
  if (!("BarcodeDetector" in window)) return null;
  const have = await BarcodeDetector.getSupportedFormats().catch(() => []);
  const formats = SCAN_FORMATS.filter(f => have.includes(f));
  return formats.includes("ean_13") ? new BarcodeDetector({ formats }) : null;
}

async function startScan() {
  if (scanStarting || scanStop) return;
  scanStarting = true;
  const video = $("#scanVideo");
  const camera = { video: { facingMode: "environment" } };
  $("#scanStatus").textContent = "Kamera startet…";
  $("#foodFound").hidden = true; $("#labelCard").hidden = true;
  try {
    const detector = await nativeDetector();
    if (detector) {
      const stream = await navigator.mediaDevices.getUserMedia(camera);
      video.srcObject = stream; video.hidden = false; await video.play();
      let running = true;
      scanStop = () => { running = false; stream.getTracks().forEach(t => t.stop()); video.hidden = true; scanStop = null; };
      const loop = async () => {
        if (!running) return;
        const codes = await detector.detect(video).catch(() => []);
        if (!running) return;
        if (codes.length) { scanStop(); onBarcode(codes[0].rawValue); } else requestAnimationFrame(loop);
      };
      loop();
    } else {
      // iPhone / Firefox: no native detector, use ZXing
      const { BrowserMultiFormatReader } = await import("https://cdn.jsdelivr.net/npm/@zxing/browser@0.2.1/+esm");
      video.hidden = false;
      let done = false;
      // The callback can fire before decodeFromConstraints returns, so it stops via its own controls argument.
      const controls = await new BrowserMultiFormatReader().decodeFromConstraints(camera, video, (res, _err, ctl) => {
        if (!res || done) return;
        done = true; ctl.stop(); video.hidden = true; scanStop = null;
        onBarcode(res.getText());
      });
      if (!done) scanStop = () => { done = true; controls.stop(); video.hidden = true; scanStop = null; };
    }
    if (scanStop) $("#scanStatus").textContent = "Barcode in die Kamera halten";
    if (!$("#tab-food").classList.contains("active")) stopScan();  // tab was left while the camera was starting
  } catch (e) {
    $("#scanVideo").hidden = true;
    $("#scanStatus").textContent = e.name === "NotAllowedError"
      ? "Kein Zugriff auf die Kamera. Bitte in den Browser-Einstellungen für diese Seite erlauben, oder den Barcode eintippen."
      : "Kamera nicht verfügbar (" + e.message + "). Hinweis: braucht HTTPS. Du kannst den Barcode auch eintippen.";
  }
  scanStarting = false;
}
function stopScan() { if (scanStop) { scanStop(); $("#scanStatus").textContent = ""; } }
$("#scanBtn").onclick = () => scanStop ? stopScan() : startScan();
$("#barcodeGo").onclick = () => { const v = $("#barcodeInput").value.trim(); if (v) onBarcode(v); };
$("#barcodeInput").onkeydown = e => { if (e.key === "Enter") $("#barcodeGo").click(); };

async function onBarcode(code) {
  currentBarcode = code; $("#barcodeInput").value = code;
  $("#scanStatus").textContent = `Suche ${code}…`;
  $("#foodFound").hidden = true; $("#labelCard").hidden = true;
  let r;
  try { r = await api(`/foods/barcode/${encodeURIComponent(code)}`); }
  catch (e) { $("#scanStatus").textContent = "Suche fehlgeschlagen: " + e.message + ". Bitte noch einmal versuchen."; return; }
  if (code !== currentBarcode) return;  // a newer scan has taken over
  if (r.found) {
    $("#scanStatus").textContent = r.food.source === "import" ? "Gefunden in Open Food Facts (gespeichert)" : "Aus deiner Datenbank";
    showFood(r.food);
  } else {
    currentBarcode = r.barcode || code;
    $("#scanStatus").textContent = `${currentBarcode} ist weder in deiner Datenbank noch bei Open Food Facts`;
    openLabelCard("Unbekanntes Produkt", null);
  }
}
function showFood(food) {
  currentFood = food;
  $("#ffName").textContent = food.name + (food.brand ? ` (${food.brand})` : "");
  $("#ffMacros").innerHTML = `pro 100 g: ${fmt(food.kcal_100g)} kcal · ${macros(food.protein_100g, food.carbs_100g, food.fat_100g)}`;
  $("#ffGrams").value = food.serving_g || 100;
  $("#foodFound").hidden = false;
}
$("#ffGrams").onfocus = e => e.target.select();   // the field holds the serving size: typing replaces it instead of continuing it ("40" -> 4042)
$("#ffLog").onclick = async () => {
  const grams = +$("#ffGrams").value;
  if (!(grams > 0)) { toast("Bitte die Menge in Gramm eintragen"); return; }
  try {
    await post("/food-log/barcode", { day, barcode: currentFood.barcode, grams, meal, eaten_at: nowTime() });
    logged(); $("#foodFound").hidden = true; refresh();
  } catch (e) { toast("Fehler: " + e.message); }
};
// Wrong values (Open Food Facts is crowd-sourced, the AI can misread): reopen the form with the saved values.
$("#ffEdit").onclick = () => { currentBarcode = currentFood.barcode; $("#foodFound").hidden = true; openLabelCard("Werte korrigieren", currentFood); };

// ---------- food: label photo ----------
const LABEL_NUMBERS = ["kcal_100g", "protein_100g", "carbs_100g", "fat_100g", "sugar_100g", "sat_fat_100g", "fiber_100g", "salt_100g", "serving_g"];
const LABEL_NAMES = { kcal_100g: "kcal", protein_100g: "Protein", carbs_100g: "Carbs", fat_100g: "Fett" };
let labelSource = "manual";  // becomes "ai_label" once a photo was read

function fillLabelForm(values) {
  const f = $("#labelForm");
  for (const k of ["name", "brand", ...LABEL_NUMBERS]) if (values[k] != null) f.elements[k].value = values[k];
}
// values = null: unknown product, the form stays closed until a photo was taken or "Von Hand" was tapped.
function openLabelCard(title, values) {
  $("#labelTitle").textContent = title;
  $("#labelForm").reset(); $("#labelConfidence").textContent = "";
  labelSource = values?.source || "manual";
  if (values) fillLabelForm(values);
  $("#labelForm").hidden = !values; $("#labelManual").hidden = !!values; $("#labelCard").hidden = false;
}
$("#labelManual").onclick = () => { $("#labelForm").hidden = false; $("#labelManual").hidden = true; };

async function shrink(file, max = 1600) {
  const img = await createImageBitmap(file);
  const k = Math.min(1, max / Math.max(img.width, img.height));
  const c = Object.assign(document.createElement("canvas"), { width: img.width * k, height: img.height * k });
  c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
  return new Promise(res => c.toBlob(res, "image/jpeg", 0.85));
}
$("#labelPhoto").onchange = async e => {
  const file = e.target.files[0]; if (!file) return;
  $("#labelConfidence").textContent = "KI liest das Etikett…"; $("#labelForm").hidden = false; $("#labelManual").hidden = true;
  try {
    // If the browser cannot decode the photo for shrinking, send it as it is.
    const blob = await shrink(file).catch(() => null) || file;
    const fd = new FormData(); fd.append("image", blob, "label.jpg");
    const r = await api("/foods/label", { method: "POST", body: fd });
    fillLabelForm(r); labelSource = "ai_label";
    const missing = Object.keys(LABEL_NAMES).filter(k => r[k] == null).map(k => LABEL_NAMES[k]);
    const pct = Math.round((r.confidence ?? 0) * 100);
    $("#labelConfidence").textContent = (pct < 70 ? "Unsicher gelesen, bitte genau prüfen" : "Bitte prüfen")
      + `. Lesesicherheit: ${pct} %.` + (missing.length ? ` Nicht lesbar: ${missing.join(", ")}.` : "");
  } catch (err) { $("#labelConfidence").textContent = "Konnte nicht gelesen werden: " + err.message + ". Werte bitte von Hand eintragen."; }
  e.target.value = "";
};
$("#labelForm").onsubmit = async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  for (const k of LABEL_NUMBERS) f[k] = f[k] === "" ? null : +f[k];
  f.name = f.name.trim(); f.brand = f.brand.trim() || null;
  try {
    const food = await post("/foods", { ...f, barcode: currentBarcode, source: labelSource });
    toast("Gespeichert ✓"); $("#labelCard").hidden = true; $("#scanStatus").textContent = "Aus deiner Datenbank"; showFood(food);
  } catch (err) { $("#labelConfidence").textContent = "Speichern fehlgeschlagen: " + err.message; }
};

// ---------- food: search ----------
let searchT;
$("#foodSearch").oninput = e => { clearTimeout(searchT); searchT = setTimeout(async () => {
  const q = e.target.value.trim();
  const items = q.length < 2 ? [] : await api(`/foods?q=${encodeURIComponent(q)}`);
  fillList("#searchResults", items, f => { const el = li(`<span>${esc(f.name)}${f.brand ? " (" + esc(f.brand) + ")" : ""}<small>${fmt(f.kcal_100g)} kcal/100 g</small></span>`); el.onclick = () => showFood(f); return el; }, q.length < 2 ? "" : "Nichts gefunden");
}, 250); };

// ---------- food: free text ----------
let mealEstimate = null;
$("#mealEstimate").onclick = async () => {
  const text = $("#mealText").value.trim(); if (!text) return;
  $("#mealEstimate").disabled = true; $("#mealEstimate").textContent = "KI schätzt…";
  try {
    mealEstimate = await post("/food-log/estimate", { text });
    $("#mealSummary").innerHTML = `<b>${esc(mealEstimate.name)}</b>: ${fmt(mealEstimate.kcal)} kcal<small>${macros(mealEstimate.protein_g, mealEstimate.carbs_g, mealEstimate.fat_g)}</small><small>${esc(mealEstimate.note)}</small>`
      + `<ul class="list">${(mealEstimate.items || []).map(i => `<li><span>${esc(i.name)}<small>${fmt(i.grams)} g</small></span><b>${fmt(i.kcal)} kcal</b><small class="rowmacros">${macros(i.protein_g, i.carbs_g, i.fat_g)}</small></li>`).join("")}</ul>`;
    $("#mealResult").hidden = false;
  } catch (e) { toast("KI nicht erreichbar: " + e.message); }
  $("#mealEstimate").disabled = false; $("#mealEstimate").textContent = "Schätzen";
};
$("#mealLog").onclick = async () => {
  const m = mealEstimate, btn = $("#mealLog");
  // One entry per ingredient (so each can be moved, changed or deleted on its own); the summary only if the AI sent no items.
  const rows = m.items?.length ? m.items : [{ name: m.name, grams: m.grams, kcal: m.kcal, protein_g: m.protein_g, carbs_g: m.carbs_g, fat_g: m.fat_g }];
  const at = nowTime();
  btn.disabled = true;
  try {
    for (const r of rows)   // one after the other, so the entries keep the order of the text
      await post("/food-log", { day, name: r.name, grams: r.grams || null, kcal: r.kcal, protein_g: r.protein_g, carbs_g: r.carbs_g, fat_g: r.fat_g, note: rows.length === 1 ? m.note : null, source: "ai_text", meal, eaten_at: at });
    logged(); $("#mealResult").hidden = true; $("#mealText").value = "";
  } catch (e) { toast("Fehler: " + e.message); }
  btn.disabled = false; refresh();
};

// ---------- workouts ----------
const KIND = { weight_reps: "Gewicht × Wdh.", max_reps: "Max. Wdh.", time: "Zeit" };
const est1rm = (reps, kg) => !reps || !kg || kg <= 0 ? null : reps === 1 ? kg : kg * (1 + reps / 30);
const num = v => v === "" || v == null ? null : +v;
const kgText = n => n.toLocaleString("de-DE");
let exerciseLib = [];                 // library from /api/exercises: suggestions, and the kind of known exercises
const progressCache = new Map();      // exercise id -> /api/exercises/{id}/progress (records and last session)
async function loadExercises() {
  try { exerciseLib = await api("/exercises"); } catch { return; }
  progressCache.clear();
  $("#exList").replaceChildren(...exerciseLib.flatMap(e => [e.name, ...e.aliases.map(a => a.name)])
    .map(name => Object.assign(document.createElement("option"), { value: name })));
}
function setsText(kind, sets) {
  if (kind === "time") return sets.map(s => `${s.duration_s} s`).join(", ");
  if (kind === "weight_reps") return sets.map(s => `${s.reps} × ${kgText(s.weight_kg || 0)}`).join(", ") + " kg";
  const kgs = new Set(sets.map(s => s.weight_kg || 0));
  if (kgs.size === 1) { const w = [...kgs][0]; return sets.map(s => s.reps).join(", ") + " Wdh." + (w ? ` mit ${w > 0 ? "+" : "−"}${kgText(Math.abs(w))} kg` : ""); }
  return sets.map(s => `${s.reps}${s.weight_kg ? ` @ ${s.weight_kg > 0 ? "+" : "−"}${kgText(Math.abs(s.weight_kg))} kg` : ""}`).join(", ");
}
// A set is a record if it beats what the exercise history holds (nothing is flagged without history).
function isPR(kind, rec, s) {
  if (!rec) return false;
  if (kind === "time") return rec.longest_s != null && s.duration_s > rec.longest_s;
  if (!s.reps) return false;
  if (kind === "weight_reps") {
    const e = est1rm(s.reps, s.weight_kg);
    return e != null && rec.est_1rm != null && (Math.round(e * 10) / 10 > rec.est_1rm || (s.reps <= 10 && s.weight_kg > (rec.rep_max[s.reps] ?? 0)));
  }
  if (!rec.reps_by_weight.length) return false;
  const w = s.weight_kg || 0, same = rec.reps_by_weight.find(x => x.weight_kg === w);
  return same ? s.reps > same.reps : w > Math.max(...rec.reps_by_weight.map(x => x.weight_kg));
}
async function addExerciseBlock(preset) {   // preset = { exercise, sets } fills the frame from a saved workout
  const box = document.createElement("div"); box.className = "exbox";
  box.innerHTML = `<div class="exhead"><input class="exname" list="exList" placeholder="Übung" autocomplete="off">
      <span class="chip"></span>
      <select class="kindsel" aria-label="Messart"><option value="auto">Messart: automatisch</option>${Object.entries(KIND).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>
      <button type="button" class="del" aria-label="Übung entfernen">${icon("x")}</button></div>
    <div class="exlast" hidden><span></span><button type="button" class="takeover">Übernehmen</button></div>
    <div class="sethead"></div><div class="exsets"></div>
    <div class="exbtns"><button type="button" data-a="add">+ Satz</button><button type="button" data-a="copy">Wie letzter Satz</button><button type="button" data-a="less">− Satz</button></div>
    <p class="muted exsum"></p>`;
  const q = sel => box.querySelector(sel);
  const st = { ex: null, kind: "auto", prog: null };   // "auto": a new exercise whose kind the server guesses from the sets
  const rows = () => [...box.querySelectorAll(".setrow")];
  const read = r => ({ reps: num(r.querySelector('[data-k="reps"]')?.value), weight_kg: num(r.querySelector('[data-k="weight_kg"]')?.value),
                       duration_s: num(r.querySelector('[data-k="duration_s"]')?.value) });
  const filled = s => st.kind === "time" ? !!s.duration_s : !!s.reps;
  function update() {
    const done = [];
    rows().forEach((r, i) => {
      const s = read(r), ok = filled(s);
      r.querySelector(".n").textContent = i + 1;
      r.querySelector(".ok").hidden = !ok;
      r.querySelector(".pr").hidden = !(ok && isPR(st.kind, st.prog?.records, s));
      if (ok) done.push(s);
    });
    const sum = q(".exsum");
    if (st.kind === "weight_reps") {
      const best = Math.max(0, ...done.map(s => est1rm(s.reps, s.weight_kg) ?? 0)), t = done.reduce((a, s) => a + (s.weight_kg > 0 ? s.reps * s.weight_kg : 0), 0);
      sum.textContent = best ? `Geschätztes 1RM bester Satz: ${fmt(best)} kg · Tonnage ${fmt(t)} kg` : "";
    } else if (st.kind === "max_reps" || st.kind === "auto") sum.textContent = done.length ? `Wiederholungen gesamt: ${done.reduce((a, s) => a + s.reps, 0)}` : "";
    else sum.textContent = done.length ? `Gesamtzeit: ${done.reduce((a, s) => a + s.duration_s, 0)} s` : "";
  }
  function addSet(v = {}, ph = {}) {
    const r = document.createElement("div"); r.className = "setrow";
    const inp = (k, ph_, extra) => `<input type="number" data-k="${k}" ${extra} placeholder="${ph_ ?? ""}" value="${v[k] ?? ""}">`;
    r.innerHTML = `<span class="n"></span>` + (st.kind === "time" ? inp("duration_s", ph.duration_s, 'inputmode="numeric" min="0"')
      : inp("reps", ph.reps, 'inputmode="numeric" min="0"') + inp("weight_kg", ph.weight_kg, 'inputmode="decimal" step="0.5"'))
      + `<span class="pr" hidden>PR</span><span class="ok" hidden>${icon("check")}</span>`;
    r.oninput = update;
    q(".exsets").append(r); update();
    return r;
  }
  // Grey hint values for a new set: the set before it, or the same set of the last session.
  function hints() {
    const all = rows().map(read), prev = all[all.length - 1] ?? st.prog?.last?.sets[all.length] ?? {};
    return { reps: prev.reps ?? undefined, weight_kg: prev.weight_kg ?? undefined, duration_s: prev.duration_s ?? undefined };
  }
  function head() {   // column headers follow the exercise's measure
    q(".sethead").innerHTML = `<span>#</span>` + (st.kind === "time" ? "<span>Sekunden</span>" : `<span>Wdh.</span><span>${st.kind === "max_reps" || st.kind === "auto" ? "± kg" : "kg"}</span>`) + "<span></span><span></span>";
    q(".sethead").className = "sethead" + (st.kind === "time" ? " time" : ""); q(".exsets").className = "exsets" + (st.kind === "time" ? " time" : "");
  }
  function layout() { head(); q(".exsets").replaceChildren(); addSet(); }
  async function resolve() {
    const name = q(".exname").value.trim();
    st.ex = name ? await api(`/exercises/resolve?name=${encodeURIComponent(name)}`).catch(() => null) : null;   // spelling, abbreviations, aliases
    q(".chip").hidden = !st.ex; q(".kindsel").hidden = !!st.ex; q(".exlast").hidden = true; st.prog = null;
    const kind = st.ex ? st.ex.kind : q(".kindsel").value;
    if (st.ex) q(".chip").textContent = KIND[st.ex.kind];
    if (kind !== st.kind || !rows().length) { st.kind = kind; layout(); }
    if (!st.ex) return update();
    try {
      st.prog = progressCache.get(st.ex.id) ?? await api(`/exercises/${st.ex.id}/progress`);
      progressCache.set(st.ex.id, st.prog);
    } catch { return; }
    const last = st.prog.last;
    if (last) {
      const d = new Date(last.day + "T00:00"), n = new Date();
      q(".exlast span").textContent = `Letztes Mal, ${d.toLocaleDateString("de-DE", { day: "numeric", month: "short", ...(d.getFullYear() !== n.getFullYear() && { year: "numeric" }) })}: ${setsText(st.kind, last.sets)}`;
      q(".exlast").hidden = false;
    }
    update();
  }
  q(".exname").onchange = resolve;
  q(".kindsel").onchange = () => {   // only the hold kind has other inputs; otherwise keep what was typed
    const wasTime = st.kind === "time"; st.kind = q(".kindsel").value;
    if (wasTime !== (st.kind === "time")) layout(); else { head(); update(); }
  };
  q(".takeover").onclick = () => {
    q(".exsets").replaceChildren();
    for (const s of st.prog.last.sets) addSet({ reps: s.reps, weight_kg: s.weight_kg, duration_s: s.duration_s });
  };
  box.onclick = e => {
    const a = e.target.closest("[data-a]")?.dataset.a;
    if (a === "add") addSet({}, hints());
    else if (a === "copy") { const all = rows(); addSet(all.length ? read(all[all.length - 1]) : {}); }
    else if (a === "less") { rows().at(-1)?.remove(); update(); }
    else if (e.target.closest(".del")) box.remove();
  };
  box.getSets = () => rows().map(read).filter(filled)
    .map(s => ({ reps: s.reps, weight_kg: s.weight_kg, duration_s: s.duration_s }));
  box.getExercise = () => ({ exercise: st.ex?.name ?? q(".exname").value.trim(), kind: st.ex || st.kind === "auto" ? null : st.kind, sets: box.getSets() });
  $("#exercises").append(box);
  layout();
  if (preset) {
    q(".exname").value = preset.exercise; await resolve();
    q(".exsets").replaceChildren(); preset.sets.forEach(x => addSet({ reps: x.reps, weight_kg: x.weight_kg, duration_s: x.duration_s })); if (!preset.sets.length) addSet();
  } else { resolve(); q(".exname").focus(); }
}
$("#addExercise").onclick = () => addExerciseBlock();
let editing = null;   // { id } while a saved workout is being corrected in the form
function resetForm() {
  $("#workoutForm").reset(); $("#exercises").innerHTML = ""; editing = null;
  $("#formTitle").textContent = "Training eintragen"; $("#dayField").hidden = true; $("#cancelEdit").hidden = true;
}
// Fill the form from a saved workout: mode "edit" saves over it (PUT), "copy" logs it again as a new one.
async function fillForm(w, mode) {
  resetForm();
  const f = $("#workoutForm").elements;
  f.title.value = w.title;
  f.note.value = w.note ?? "";
  if (mode === "edit") { editing = { id: w.id }; f.day.value = w.day; }
  $("#formTitle").textContent = editing ? "Training bearbeiten" : "Training eintragen";
  $("#dayField").hidden = !editing; $("#cancelEdit").hidden = !editing; $("#workoutResult").textContent = "";
  showTrainView("log");
  for (const ex of w.exercises) await addExerciseBlock({ exercise: ex.exercise, sets: ex.sets });
}
$("#cancelEdit").onclick = () => { const id = editing?.id; resetForm(); id ? openWorkout(id) : showTrainView("ex"); };
$("#workoutForm").onsubmit = async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const exercises = [...document.querySelectorAll("#exercises .exbox")].map(b => b.getExercise()).filter(x => x.exercise);
  const title = f.title || exercises.slice(0, 3).map(x => x.exercise).join(", ") || "Training";
  const body = { day: editing ? f.day : day, title,
    note: f.note || null, exercises };
  try {
    const was = editing;
    const w = was ? await api(`/workouts/${was.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
                  : await post("/workouts", body);
    $("#workoutResult").textContent = "Gespeichert";
    resetForm(); refresh(); loadExercises();
    if (was) openWorkout(w.id);
  } catch (err) { $("#workoutResult").textContent = "Fehler: " + err.message; }
};
loadExercises();

// ---------- exercise list and exercise page ----------
const TREND = { up: "trend-up", flat: "trend-flat", down: "trend-down" };
const trendIcon = t => t ? `<span class="trend ${t}">${icon(TREND[t])}</span>` : "";
const dayText = d => { const x = new Date(d + "T00:00"), n = new Date();
  return x.toLocaleDateString("de-DE", { day: "numeric", month: "short", ...(x.getFullYear() !== n.getFullYear() && { year: "numeric" }) }); };
const signed = w => (w > 0 ? "+" : "−") + kgText(Math.abs(w));
// The set that stands for a session in lists: heaviest estimate, most reps, longest hold.
function topSet(kind, sets) {
  const key = s => kind === "time" ? s.duration_s || 0 : kind === "max_reps" ? s.reps || 0 : s.est_1rm || 0;
  const s = sets.reduce((a, b) => key(b) > key(a) ? b : a);
  if (kind === "time") return `${s.duration_s} s`;
  if (kind === "weight_reps") return `${s.reps} × ${kgText(s.weight_kg || 0)} kg`;
  return `${s.reps} Wdh.` + (s.weight_kg ? ` mit ${signed(s.weight_kg)} kg` : "");
}
let exVariant = {}, overview = [], exRange = ["90", "180", "365", "all"].includes(localStorage.getItem("exRange")) ? localStorage.getItem("exRange") : "365";

function showTrainView(v) {
  document.querySelectorAll("#trainSeg button").forEach(b => b.classList.toggle("active", b.dataset.v === v));
  $("#workoutForm").hidden = v !== "log"; $("#exView").hidden = v !== "ex"; $("#wView").hidden = v !== "view";
  if (v === "ex") { $("#exDetail").hidden = true; $("#exListView").hidden = false; loadOverview(); }
}
document.querySelectorAll("#trainSeg button").forEach(b => b.onclick = () => showTrainView(b.dataset.v));

async function loadOverview() {
  try { overview = await api("/exercises/overview"); } catch (e) { $("#exHint").textContent = "Fehler: " + e.message; return; }
  drawOverview();
}
function drawOverview() {
  const q = $("#exSearch").value.trim().toLowerCase();
  const items = overview.filter(x => !q || x.name.toLowerCase().includes(q));
  $("#exCount").textContent = overview.length ? `${items.length} Übungen · zuletzt trainiert zuerst` : "";
  $("#exHint").textContent = overview.length ? "Pfeil: letzte Einträge im Vergleich zu den davor. Es erscheinen nur Übungen, die du schon gemacht hast."
    : "Noch keine Übungen. Trag unter „Eintragen“ ein Training mit Übungen ein.";
  $("#exOverview").replaceChildren(...items.map(x => {
    const el = document.createElement("li"); el.className = "exitem";
    const bestText = x.kind === "weight_reps" ? `1RM ${fmt(x.best)}` : x.kind === "max_reps" ? `Best ${x.best}` : `Best ${x.best} s`;
    el.innerHTML = `<span><b>${esc(x.name)}</b><small>${KIND[x.kind]} · zuletzt ${dayText(x.last.day)}</small></span>
      <span class="side"><span>${esc(topSet(x.kind, x.last.sets))}</span><small>${bestText} ${trendIcon(x.trend)}</small></span>
      <span class="chev">${icon("next")}</span>`;
    el.onclick = () => openExercise(x.id);
    return el;
  }));
}
$("#exSearch").oninput = drawOverview;

function niceStep(span) { const raw = span / 4, p = 10 ** Math.floor(Math.log10(raw || 1)), f = raw / p; return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p; }
// Scatter of every set per session with a line through the session bests, x scaled by date.
function chartSVG(sessions, unit) {
  const W = 380, H = 200, L = 40, B = 24, T = 14, R = 22;
  const t = d => new Date(d + "T00:00").getTime();
  const vals = sessions.flatMap(s => s.pts), lo0 = Math.min(...vals), hi0 = Math.max(...vals);
  const step = niceStep(hi0 - lo0 || hi0 || 1), lo = Math.max(0, Math.floor((lo0 - step / 2) / step) * step), hi = Math.ceil((hi0 + step / 2) / step) * step;
  const t0 = t(sessions[0].day), t1 = t(sessions.at(-1).day);
  const X = d => sessions.length === 1 || t1 === t0 ? (L + W - R) / 2 : L + (t(d) - t0) / (t1 - t0) * (W - L - R);
  const Y = v => H - B - (v - lo) / (hi - lo) * (H - B - T);
  let svg = `<svg class="exchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Verlauf">`;
  for (let v = lo; v <= hi + 1e-9; v += step) svg += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#263040"/><text x="0" y="${Y(v) + 3}">${kgText(Math.round(v * 10) / 10)} ${unit}</text>`;
  svg += `<path d="${sessions.map((s, i) => `${i ? "L" : "M"}${X(s.day).toFixed(1)},${Y(s.best).toFixed(1)}`).join(" ")}" fill="none" stroke="#22c55e" stroke-width="2" stroke-linejoin="round" opacity=".85"/>`;
  for (const s of sessions) for (const v of s.pts)
    svg += `<rect x="${X(s.day) - 2.5}" y="${Y(v) - 2.5}" width="5" height="5" fill="#9ca3af" opacity=".6" transform="rotate(45 ${X(s.day)} ${Y(v)})"/>`;
  const top = [...sessions].sort((a, b) => b.best - a.best).slice(0, 4);   // label the highest sessions only, so labels do not pile up
  for (const s of top) svg += `<text class="val" x="${X(s.day)}" y="${Y(s.best) - 8}" text-anchor="middle">${kgText(Math.round(s.best * 10) / 10)}</text>`;
  const first = new Date(t0), last = new Date(t1);
  for (let m = new Date(first.getFullYear(), first.getMonth() + 1, 1); m <= last; m.setMonth(m.getMonth() + 1)) {
    const span = (last.getFullYear() - first.getFullYear()) * 12 + last.getMonth() - first.getMonth(), every = span > 24 ? 6 : span > 12 ? 3 : span > 6 ? 2 : 1;
    if (m.getMonth() % every) continue;
    svg += `<text x="${X(m.toISOString().slice(0, 10))}" y="${H - 6}" text-anchor="middle">${m.toLocaleDateString("de-DE", { month: "short", ...(m.getMonth() === 0 && { year: "2-digit" }) })}</text>`;
  }
  return svg + "</svg>";
}

async function openExercise(id) {
  $("#exListView").hidden = true; const box = $("#exDetail"); box.hidden = false; box.textContent = "…";
  let p;
  try { p = await api(`/exercises/${id}/progress` + (exRange === "all" ? "" : `?days=${exRange}`)); }
  catch (e) { box.textContent = "Fehler: " + e.message; return; }
  const ex = p.exercise, rec = p.records, kind = ex.kind;
  let ss = p.sessions, monthly = p.monthly, variant = null;
  if (kind === "max_reps") {
    // Bodyweight and weighted / assisted reps are different things: show one weight at a time, picked with the Bestwerte tiles.
    const wOf = x => x.weight_kg || 0, weights = [...new Set(rec.reps_by_weight.map(x => x.weight_kg || 0))].sort((a, b) => b - a);
    const lastSet = ss.length ? ss[ss.length - 1].sets.filter(x => x.reps).at(-1) : null;
    variant = weights.includes(exVariant[id]) ? exVariant[id] : weights.includes(lastSet ? wOf(lastSet) : null) ? wOf(lastSet) : weights.at(-1) ?? 0;
    ss = ss.map(s => { const sets = s.sets.filter(x => x.reps && wOf(x) === variant); return { ...s, sets, max_reps: Math.max(0, ...sets.map(x => x.reps)), reps: sets.reduce((a, x) => a + x.reps, 0) }; }).filter(s => s.sets.length);
    const byMonth = {};
    ss.forEach(s => { const m = s.day.slice(0, 7); byMonth[m] = (byMonth[m] || 0) + s.reps; });
    monthly = Object.entries(byMonth).map(([month, reps]) => ({ month, reps }));
  }
  const lib = exerciseLib.find(e => e.id === id) ?? { aliases: [] };
  const sessionPts = ss.map(s => ({ day: s.day, ...(kind === "weight_reps"
    ? { pts: s.sets.map(x => x.est_1rm).filter(v => v != null), best: s.best_1rm }
    : kind === "max_reps" ? { pts: s.sets.map(x => x.reps).filter(Boolean), best: s.max_reps }
    : { pts: s.sets.map(x => x.duration_s).filter(Boolean), best: s.longest_s }) })).filter(s => s.pts.length && s.best);
  const title = kind === "weight_reps" ? "Geschätztes 1RM" : kind === "max_reps" ? "Beste Wiederholungen" : "Haltezeit";
  const wLabel = w => w ? `${signed(w)} kg` : "Körpergewicht";
  const unit = kind === "weight_reps" ? "kg" : kind === "max_reps" ? "Wdh." : "s";
  let tiles;
  if (kind === "weight_reps") tiles = [["1RM (gesch.)", rec.est_1rm], ["3 RM", rec.rep_max["3"]], ["5 RM", rec.rep_max["5"]], ["10 RM", rec.rep_max["10"]]].map(([l, v]) => [l, v == null ? "–" : kgText(v)]);
  else if (kind === "max_reps") tiles = [...rec.reps_by_weight].reverse().map(x => [wLabel(x.weight_kg), x.reps, x.weight_kg || 0]);
  else tiles = [["Längste", rec.longest_s == null ? "–" : rec.longest_s + " s"]];
  const months = monthly.slice(-6), metric = m => kind === "weight_reps" ? m.tonnage : m.reps, mx = Math.max(1, ...months.map(metric));
  box.innerHTML = `<div class="exdhead"><button type="button" id="exBack" aria-label="Zurück">${icon("prev")}</button><h2>${esc(ex.name)}</h2>
      <span class="chip">${KIND[kind]}</span><button type="button" id="exEditBtn" aria-label="Übung bearbeiten">${icon("edit")}</button></div>
    <form class="card exedit" id="exEdit" hidden>
      <label>Name <input name="name" required maxlength="80" value="${esc(ex.name)}"></label>
      <label>Messart <select name="kind">${Object.entries(KIND).map(([k, v]) => `<option value="${k}"${k === kind ? " selected" : ""}>${v}</option>`).join("")}</select></label>
      <button class="primary">Speichern</button>
      ${lib.aliases.length ? `<p class="muted">Auch bekannt als: ${esc(lib.aliases.map(a => a.name).join(", "))}</p>` : ""}
      <label>Ist dasselbe wie …<select id="exMerge"><option value="">Übung wählen</option>${exerciseLib.filter(e => e.id !== id).map(e => `<option value="${e.id}">${esc(e.name)}</option>`).join("")}</select></label>
      <button type="button" class="danger" id="exMergeBtn">Zusammenführen</button>
      <p class="muted">Alle Einträge wandern zur gewählten Übung, dieser Name bleibt als Alias erhalten. Das lässt sich nicht rückgängig machen.</p>
    </form>
    <div class="seg" id="exRangeSeg">${[["90", "3 M"], ["180", "6 M"], ["365", "1 J"], ["all", "Alle"]].map(([v, l]) => `<button type="button" data-r="${v}"${v === exRange ? ' class="active"' : ""}>${l}</button>`).join("")}</div>
    <div class="card"><h2>${title}${variant != null ? ` · ${wLabel(variant)}` : ""}</h2>${sessionPts.length ? chartSVG(sessionPts, unit) + '<small>Jeder Punkt ist ein Satz, die Linie der beste Satz des Trainings.</small>' : '<p class="muted">Im gewählten Zeitraum keine Einträge.</p>'}</div>
    <div class="card"><h2>Bestwerte</h2><div class="tiles">${tiles.map(([l, v, w]) => kind === "max_reps"
      ? `<button type="button" class="tile${w === variant ? " active" : ""}" data-v="${w}"><b>${v}</b><small>${esc(l)}</small></button>`
      : `<div class="tile"><b>${v}</b><small>${esc(l)}</small></div>`).join("")}</div>
      ${kind === "max_reps" ? "<small>Tippe einen Wert, um nur diese Variante zu sehen.</small>" : ""}
      ${kind === "weight_reps" ? "<small>RM = schwerster Satz mit mindestens so vielen Wiederholungen, nicht geschätzt.</small>" : ""}</div>
    ${kind !== "time" && months.length ? `<div class="card"><h2>${kind === "weight_reps" ? "Tonnage" : "Wiederholungen"} pro Monat</h2><div class="bars">${months.map(m =>
      `<div><b>${fmt(Math.round(metric(m)))}${kind === "weight_reps" ? " kg" : ""}</b><i style="height:${Math.max(3, metric(m) / mx * 70)}px"></i><small>${new Date(m.month + "-01T00:00").toLocaleDateString("de-DE", { month: "short" })}</small></div>`).join("")}</div>
      <small>${kind === "weight_reps" ? "Summe aus Wiederholungen × kg" : "Summe aller Sätze"}</small></div>` : ""}
    <div class="card"><h2>Letzte Einträge</h2><ul class="exhist">${[...ss].reverse().slice(0, 10).map(s =>
      `<li data-w="${s.workout_id}"><span>${esc(setsText(kind, s.sets))}</span><small>${dayText(s.day)}${s.title ? " · " + esc(s.title) : ""}</small></li>`).join("") || '<li class="muted">Keine Einträge.</li>'}</ul></div>`;
  box.querySelectorAll(".exhist li[data-w]").forEach(el => el.onclick = () => openWorkout(+el.dataset.w, { to: "ex", id }));
  box.querySelectorAll("button.tile[data-v]").forEach(b => b.onclick = () => { exVariant[id] = +b.dataset.v; openExercise(id); });
  $("#exBack").onclick = () => { $("#exDetail").hidden = true; $("#exListView").hidden = false; loadOverview(); };
  $("#exEditBtn").onclick = () => { $("#exEdit").hidden = !$("#exEdit").hidden; };
  $("#exRangeSeg").onclick = e => { const r = e.target.closest("button")?.dataset.r; if (r) { exRange = r; localStorage.setItem("exRange", r); openExercise(id); } };
  $("#exEdit").onsubmit = async e => {
    e.preventDefault(); const f = e.target.elements;
    try { await api(`/exercises/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: f.name.value, kind: f.kind.value }) });
      toast("Gespeichert ✓"); await loadExercises(); openExercise(id); } catch (err) { toast("Fehler: " + err.message); }
  };
  $("#exMergeBtn").onclick = async () => {
    const into = +$("#exMerge").value; if (!into) return toast("Erst eine Übung wählen");
    const target = exerciseLib.find(e => e.id === into);
    if (!confirm(`„${ex.name}“ mit „${target.name}“ zusammenführen? Das lässt sich nicht rückgängig machen.`)) return;
    try { await post(`/exercises/${id}/merge`, { into_id: into }); toast("Zusammengeführt ✓"); await loadExercises(); openExercise(into); }
    catch (err) { toast("Fehler: " + err.message); }
  };
}

// Age and weight from Garmin, shown under the form. The estimate uses the weight.

// ---------- trends ----------
// Target weight card: change expected from the logged balance next to what the weigh-ins show.
const kg1 = n => n.toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const perWeek = n => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} kg/Woche`;
function drawOutlook(o) {
  $("#outlookCard").hidden = !o;
  if (!o) return;
  const el = (tag, cls, text) => Object.assign(document.createElement(tag), { className: cls, textContent: text });
  const eta = d => d ? "Ziel ca. " + new Date(d + "T12:00").toLocaleDateString("de-DE", { day: "numeric", month: "short", year: "numeric" }) : "";
  $("#olNow").textContent = o.weight_kg ? kg1(o.weight_kg) : "–";
  $("#olTarget").textContent = o.target_weight_kg ? kg1(o.target_weight_kg) : "–";
  $("#olToGo").textContent = o.to_go_kg == null ? "–" : kg1(Math.abs(o.to_go_kg));
  $("#olToGoLabel").textContent = o.to_go_kg < 0 ? "noch zunehmen (kg)" : "noch (kg)";
  $("#olSetTarget").hidden = !!o.target_weight_kg;
  const reached = o.to_go_kg === 0, rows = [];
  const row = (label, rate, etaDate, missing) => {
    const cell = el("div", "", "");
    if (rate == null) cell.append(el("span", "", missing));
    else cell.append(el("b", "", perWeek(rate)), el("small", "", eta(etaDate)));
    rows.push(el("span", "", label), cell);
  };
  row("Laut Bilanz", o.avg_balance_kcal == null ? null : o.expected_kg_per_week, o.eta_by_balance,
    `noch zu wenig vollständige Tage (${o.balance_days} von mindestens 3)`);
  row("Laut Waage", o.actual_kg_per_week, o.eta_by_trend, "noch zu wenige Wiegungen für einen Trend");
  $("#olRows").replaceChildren(...rows);
  const e = o.expected_kg_per_week, a = o.actual_kg_per_week, losing = o.to_go_kg > 0;
  let hint = "";
  if (reached) hint = "Ziel erreicht.";
  else if (a != null && o.actual_pct_per_week < -1) hint = "Du nimmst schneller ab als 1 % deines Gewichts pro Woche. Auf Dauer kostet das Muskeln und Energie.";
  else if (e != null && a != null && a - e > 0.2 && e < 0) hint = "Die Waage zeigt weniger Verlust, als die Bilanz erwarten lässt. Meist fehlen Einträge im Essensprotokoll, oder der Verbrauch ist niedriger als von Garmin geschätzt.";
  else if (e != null && a != null && e - a > 0.2 && a < 0) hint = "Die Waage fällt schneller, als die Bilanz erwarten lässt. In den ersten Wochen ist das oft Wasser.";
  else if (losing && ((a != null && a >= 0) || (a == null && e != null && e >= 0))) hint = "Im Moment geht es nicht in Richtung Ziel.";
  $("#olHint").hidden = !hint; $("#olHint").textContent = hint;
  $("#olFoot").textContent = `Letzte ${o.days} Tage ohne heute`
    + (o.avg_balance_kcal != null ? `, Bilanz im Schnitt ${fmt(o.avg_balance_kcal).replace("-", "−")} kcal pro Tag an ${o.balance_days} Tagen` : "")
    + ". Gerechnet mit 7.500 kcal pro kg. Aktuell ist das Mittel der Wiegungen der letzten 7 Tage.";
}
$("#olSetTarget").onclick = () => openTab("goals");
const charts = {};
// Verlauf range: days shown in the charts. 4W = 28 days, 3M = 90 days, 1J = 365 days. The choice is kept on the device.
const RANGES = [7, 28, 90, 365];
let range = RANGES.includes(+localStorage.getItem("trendRange")) ? +localStorage.getItem("trendRange") : 28;
function drawRangePick() {
  document.querySelectorAll("#rangePick button").forEach(b => b.classList.toggle("active", +b.dataset.days === range));
}
document.querySelectorAll("#rangePick button").forEach(b => b.onclick = () => {
  range = +b.dataset.days; localStorage.setItem("trendRange", range); drawRangePick(); loadTrends();
});
drawRangePick();
async function loadTrends() {
  if (!window.Chart) return setTimeout(loadTrends, 300);
  const asked = range;
  // The outlook needs enough days to say anything, so it looks back at least two weeks even for 7T.
  const [t, o] = await Promise.all([api(`/trends?days=${asked}`), api(`/outlook?days=${Math.max(asked, 14)}`).catch(() => null)]);
  if (asked !== range) return;  // another range was picked while this one loaded
  const labels = t.map(d => asked > 31 ? new Date(d.date + "T12:00").toLocaleDateString("de-DE", { day: "numeric", month: "short" }) : d.date.slice(5));
  const dots = t.length > 60 ? 0 : 3;
  const draw = (id, datasets, type = "line") => {
    charts[id]?.destroy();
    charts[id] = new Chart($(id), { type, data: { labels, datasets },
      options: { plugins: { legend: { labels: { color: "#e5e7eb" } } }, scales: { x: { ticks: { color: "#9ca3af", maxRotation: 0, autoSkip: true, maxTicksLimit: 6 } }, y: { ticks: { color: "#9ca3af" } } } } });
  };
  drawOutlook(o);
  loadBody(asked);
  const weight = [{ label: "kg", data: t.map(d => d.weight_kg), borderColor: "#22c55e", spanGaps: true, pointRadius: dots }];
  if (o?.target_weight_kg) weight.push({ label: "Ziel", data: t.map(() => o.target_weight_kg), borderColor: "#9ca3af",
    borderDash: [6, 4], borderWidth: 1.5, pointRadius: 0 });
  draw("#chartWeight", weight);
  draw("#chartKcal", [
    { label: "gegessen", data: t.map(d => d.intake_kcal), backgroundColor: "#3b82f6" },
    { label: "verbrannt", data: t.map(d => d.burned_kcal), backgroundColor: "#f97316" }], "bar");
  draw("#chartSteps", [{ label: "Schritte", data: t.map(d => d.steps), backgroundColor: "#a855f7" }], "bar");
}

// ---------- body data on Verlauf: measurements and Garmin body composition ----------
const SITES = [["chest_cm", "Brust"], ["waist_cm", "Taille"], ["hip_cm", "Hüfte"], ["thigh_cm", "Oberschenkel"]];
const chg = (c, unit) => c == null ? "" : `${c > 0 ? "+" : c < 0 ? "−" : "±"}${kg1(Math.abs(c))}${unit}`;
const shortDay = d => new Date(d + "T12:00").toLocaleDateString("de-DE", { day: "numeric", month: "short" });
function openSheet(html) {
  $("#sheetContent").innerHTML = html; $("#sheet").hidden = false; $(".sheetbody").scrollTop = 0;
}
const closeSheet = () => { $("#sheet").hidden = true; $("#sheetContent").replaceChildren(); charts["#chartHist"]?.destroy(); };
$("#sheetBg").onclick = closeSheet;
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#sheet").hidden) closeSheet(); });

let measSummary = null;
async function loadBody(asked) {
  const [m, c] = await Promise.all([api("/measurements/summary").catch(() => null), api(`/body-composition?days=${asked}`).catch(() => null)]);
  if (asked !== range) return;
  drawMeasurements(m); drawComposition(c || []);
}
function drawMeasurements(m) {
  measSummary = m;
  const have = SITES.filter(([k]) => m?.sites[k]);
  $("#measRows").innerHTML = have.map(([k, label]) => { const s = m.sites[k];
    return `<button type="button" class="mrow" data-site="${k}"><span>${label}</span><span><b>${kg1(s.value)} cm</b><span class="chg">${chg(s.change, "")}</span></span></button>`; }).join("");
  $("#measRows").querySelectorAll("[data-site]").forEach(b => b.onclick = () => openHistory(b.dataset.site));
  const ago = m?.days_ago;
  $("#measFoot").textContent = !have.length ? "Noch keine Maße. Tippe auf „+ Messen“."
    : ago === 0 ? "Heute gemessen" : `Zuletzt gemessen vor ${ago} ${ago === 1 ? "Tag" : "Tagen"}`;
}
function drawComposition(c) {
  $("#compCard").hidden = !c.length;  // stays hidden until a Garmin scale with body analysis delivers data
  if (!c.length) return;
  const last = k => [...c].reverse().find(r => r[k] != null)?.[k];
  const first = k => c.find(r => r[k] != null)?.[k];
  const tile = (k, label, unit) => { const v = last(k);
    if (v == null) return "";
    const d = c.filter(r => r[k] != null).length > 1 ? v - first(k) : null;
    return `<div><b>${kg1(v)}${unit}</b><small>${label}</small><span class="chg">${d == null ? "" : chg(Math.round(d * 10) / 10, "")}</span></div>`; };
  $("#compTiles").innerHTML = tile("body_fat_pct", "Körperfett", " %") + tile("muscle_mass_kg", "Skelettmuskel", " kg") + tile("body_water_pct", "Wasser", " %");
  const labels = c.map(r => shortDay(r.date));
  const line = (key, label, color, axis) => ({ label, data: c.map(r => r[key]), borderColor: color, spanGaps: true, pointRadius: c.length > 30 ? 0 : 3, yAxisID: axis });
  charts["#chartComp"]?.destroy();
  charts["#chartComp"] = new Chart($("#chartComp"), { type: "line", data: { labels, datasets: [
      line("body_fat_pct", "Körperfett %", "#f97316", "y"), line("muscle_mass_kg", "Muskelmasse kg", "#22c55e", "y1")] },
    options: { plugins: { legend: { labels: { color: "#e5e7eb" } } }, scales: {
      x: { ticks: { color: "#9ca3af", maxRotation: 0, autoSkip: true, maxTicksLimit: 6 } },
      y: { position: "left", ticks: { color: "#f97316" } }, y1: { position: "right", grid: { drawOnChartArea: false }, ticks: { color: "#22c55e" } } } } });
}

// Torso sheet: tap a box, type the tape measure. Prefilled with the last values; an emptied box is not saved.
// Front view of a neutral athletic figure with a yellow tape measure at each place that is measured.
// y is the height of the tape in the 240 x 400 drawing; side is where its box sits (the tape end points there).
const TAPES = {
  chest_cm: { y: 108, x1: 77, x2: 163, side: "l" }, waist_cm: { y: 152, x1: 84, x2: 156, side: "r" },
  hip_cm: { y: 218, x1: 79, x2: 161, side: "r" },
  thigh_cm: { y: 270, x1: 81, x2: 116, side: "l" } };
const HALF = "M120 56 L110 58 L102 62 C88 66 76 70 74 84 L76 110 C80 130 85 150 85 170 C85 190 78 205 78 226 C78 250 82 280 84 310 C84 330 82 350 86 376 L84 390 L102 392 L104 376 C106 350 108 320 110 300 C112 270 114 240 116 226 L120 222 Z";
const ARM = "M74 78 C62 82 56 100 54 130 L48 178 L42 198 C42 206 52 208 56 202 L62 194 L68 160 C72 140 77 120 77 104 Z";
const torsoSvg = () => `<svg viewBox="0 0 240 400" aria-hidden="true">
  <g class="fig"><ellipse cx="120" cy="28" rx="16" ry="20"/><path d="M112 44h16v16h-16z"/>
    <path d="${HALF}"/><path d="${HALF}" transform="matrix(-1 0 0 1 240 0)"/><path d="${ARM}"/><path d="${ARM}" transform="matrix(-1 0 0 1 240 0)"/></g>
  <g class="fig2"><path d="M108 120q12 6 24 0M120 132v22"/></g>
  ${Object.values(TAPES).map(t => { const m = (t.x1 + t.x2) / 2, d = `M${t.x1} ${t.y} Q${m} ${t.y + 9} ${t.x2} ${t.y}`;
    const out = t.side === "l" ? `M${t.x1} ${t.y} H-40` : `M${t.x2} ${t.y} H280`;
    return `<path class="ln" d="${out}"/><path class="tape" d="${d}"/><path class="tick" d="${d}"/>`; }).join("")}</svg>`;
async function openMeasure() {
  const rows = await api("/measurements").catch(() => []), today = iso(new Date());
  const SCALE = 1.05;  // the torso is drawn 400 units high in 420 px
  // Today starts with the last values; another day (to add old measurements) starts with what is stored for that day.
  const valueFor = (k, d) => d === today ? measSummary?.sites[k]?.value : rows.find(r => r.day === d)?.[k];
  openSheet(`<h2>Maße</h2><div class="mday"><button type="button" id="measPrev" aria-label="Vorheriger Tag">${icon("prev")}</button>
    <input type="date" id="measDay" value="${today}" max="${today}" aria-label="Datum">
    <button type="button" id="measNext" aria-label="Nächster Tag">${icon("next")}</button></div>
    <p class="muted">Alle Maße in cm. Tippe auf ein Feld, leer lassen, was du nicht misst.</p>
    <div class="torso">${torsoSvg()}${SITES.map(([k, label]) => `<label class="tbox ${TAPES[k].side}" style="top:${Math.round((TAPES[k].y + 4) * SCALE - 25)}px"><small>${label}</small>
        <input data-site="${k}" inputmode="decimal" autocomplete="off" placeholder="–"></label>`).join("")}</div>
    <button type="button" class="primary" id="measSave">Speichern</button>`);
  const fill = () => document.querySelectorAll(".torso input").forEach(inp => {
    const v = valueFor(inp.dataset.site, $("#measDay").value);
    inp.value = v != null ? kg1(v) : ""; inp.parentElement.classList.toggle("has", v != null); });
  const go = d => { $("#measDay").value = d > today ? today : d; $("#measNext").disabled = $("#measDay").value >= today; fill(); };
  const step = n => { const d = new Date($("#measDay").value + "T12:00"); d.setDate(d.getDate() + n); go(iso(d)); };
  $("#measPrev").onclick = () => step(-1); $("#measNext").onclick = () => step(1);
  $("#measDay").onchange = () => go($("#measDay").value || today);
  // Desktop Chromium opens the calendar only from its small icon; a tap anywhere on the date should open it, as on phones.
  $("#measDay").onclick = () => { try { $("#measDay").showPicker(); } catch { /* already open or not supported */ } };
  go(today);
  $("#measSave").onclick = async () => {
    const body = { day: $("#measDay").value || today };
    for (const inp of document.querySelectorAll(".torso input")) {
      const k = inp.dataset.site, txt = inp.value.trim().replace(",", ".");
      if (txt) { const n = parseFloat(txt); if (!(n > 20 && n < 300)) return toast(`${SITES.find(s => s[0] === k)[1]}: bitte in Zentimetern angeben`); body[k] = n; }
      else if (rows.find(r => r.day === body.day)?.[k] != null) body[k] = null;  // emptied a value stored for this day
    }
    if (Object.keys(body).length === 1) return toast("Kein Wert eingetragen");
    try { await post("/measurements", body); closeSheet(); toast("Maße gespeichert ✓"); loadBody(range); }
    catch (e) { toast("Fehler: " + e.message); }
  };
}
$("#measAdd").onclick = openMeasure;

async function openHistory(site) {
  const label = SITES.find(s => s[0] === site)[1];
  const rows = (await api("/measurements")).filter(r => r[site] != null);
  const asc = [...rows].reverse();
  openSheet(`<h2>${label}</h2><p class="muted">Alle Messungen in cm</p>
    ${asc.length > 1 ? '<canvas id="chartHist"></canvas>' : ""}
    <div style="margin-top:8px">${rows.map(r => `<div class="mhist"><span>${shortDay(r.day)} ${r.day.slice(0, 4)}</span><b>${kg1(r[site])} cm</b>
      <button type="button" data-del="${r.day}" aria-label="Messung löschen">${icon("trash")}</button></div>`).join("")}</div>`);
  if (asc.length > 1 && window.Chart) charts["#chartHist"] = new Chart($("#chartHist"), { type: "line",
    data: { labels: asc.map(r => shortDay(r.day)), datasets: [{ label: label + " cm", data: asc.map(r => r[site]), borderColor: "#22c55e" }] },
    options: { plugins: { legend: { display: false } }, scales: { x: { ticks: { color: "#9ca3af", maxRotation: 0, autoSkip: true, maxTicksLimit: 6 } }, y: { ticks: { color: "#9ca3af" } } } } });
  document.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
    if (!confirm(`${label}-Messung vom ${shortDay(b.dataset.del)} löschen?`)) return;
    try { await post("/measurements", { day: b.dataset.del, [site]: null }); toast("Gelöscht"); await loadBody(range); openHistory(site); }
    catch (e) { toast("Fehler: " + e.message); }
  });
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
drawMealPick();
refresh();

// ---------- single workout viewer ----------
let wBack = { to: "heute" };
function wsetRows(kind, sets) {
  const prBadge = s => s.pr ? '<span class="pr">PR</span>' : "<span></span>";
  if (kind === "weight_reps") return `<div class="wset head"><span>#</span><span>Wdh. × kg</span><span></span><span class="r">1RM</span></div>` + sets.map((s, i) =>
    `<div class="wset"><span class="n">${i + 1}</span><span>${s.reps ?? "–"} × ${kgText(s.weight_kg || 0)} kg</span>${prBadge(s)}<span class="r">${s.est_1rm == null ? "" : fmt(s.est_1rm)}</span></div>`).join("");
  return sets.map((s, i) => `<div class="wset"><span class="n">${i + 1}</span><span>${kind === "time" ? s.duration_s + " s" : s.reps + " Wdh."}</span>${prBadge(s)}<span class="r">${kind !== "time" && s.weight_kg ? signed(s.weight_kg) + " kg" : ""}</span></div>`).join("");
}
async function openWorkout(id, back) {
  if (back) wBack = back;
  openTab("workout"); showTrainView("view");
  const box = $("#wView"); box.textContent = "…";
  let w;
  try { w = await api(`/workouts/${id}`); } catch (e) { box.textContent = "Fehler: " + e.message; return; }
  const d = new Date(w.day + "T00:00");
  box.innerHTML = `<div class="exdhead"><button type="button" id="wBack" aria-label="Zurück">${icon("prev")}</button><h2>${esc(w.title)}</h2>
      <button type="button" id="wEdit" aria-label="Training bearbeiten">${icon("edit")}</button><button type="button" id="wDel" class="danger" aria-label="Training löschen">${icon("trash")}</button></div>
    <div class="card"><div class="wmeta"><div><b>${d.toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "short", year: "numeric" })}</b></div></div>
      ${w.note ? `<p class="muted">Notiz: ${esc(w.note)}</p>` : ""}
      <div class="row" style="margin-top:12px"><button type="button" id="wAgain">Noch einmal eintragen</button></div></div>
    ${w.exercises.map(ex => {
      const kind = ex.kind ?? (ex.sets.some(s => s.duration_s && !s.reps) ? "time" : "max_reps");
      const sum = kind === "weight_reps" ? `Tonnage ${fmt(ex.sets.reduce((a, s) => a + (s.weight_kg > 0 ? s.reps * s.weight_kg : 0), 0))} kg`
        : kind === "time" ? `Gesamtzeit ${ex.sets.reduce((a, s) => a + (s.duration_s || 0), 0)} s` : `${ex.sets.reduce((a, s) => a + (s.reps || 0), 0)} Wdh. gesamt`;
      return `<div class="exbox"><div class="exhead"><b style="flex:1">${esc(ex.exercise)}</b><span class="chip">${KIND[kind]}</span></div>
        ${ex.sets.length ? wsetRows(kind, ex.sets) : '<p class="muted">Keine Sätze eingetragen.</p>'}
        ${ex.note ? `<p class="muted">${esc(ex.note)}</p>` : ""}
        <div class="wfoot"><small>${ex.sets.length ? sum : ""}</small>${ex.exercise_id ? `<button type="button" class="link" data-ex="${ex.exercise_id}">Verlauf ansehen ›</button>` : ""}</div></div>`; }).join("")}`;
  const goBack = () => wBack.to === "ex" ? (showTrainView("ex"), openExercise(wBack.id)) : openTab("heute");
  $("#wBack").onclick = goBack;
  $("#wEdit").onclick = () => fillForm(w, "edit");
  $("#wAgain").onclick = () => fillForm(w, "copy");
  $("#wDel").onclick = async () => {
    if (!confirm(`„${w.title}“ löschen? Das lässt sich nicht rückgängig machen.`)) return;
    try { await api(`/workouts/${id}`, { method: "DELETE" }); toast("Training gelöscht"); refresh(); goBack(); } catch (e) { toast("Fehler: " + e.message); }
  };
  box.querySelectorAll("[data-ex]").forEach(b => b.onclick = () => { showTrainView("ex"); openExercise(+b.dataset.ex); });
}
