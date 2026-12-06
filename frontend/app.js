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
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.status === 204 ? null : r.json();
};
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const toast = msg => { const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => t.hidden = true, 2500); };
const fmt = n => n == null ? "–" : Math.round(n).toLocaleString("de-DE");

// ---------- date handling ----------
const iso = d => new Date(d.getTime() - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
let day = iso(new Date());
const shiftDay = n => { const d = new Date(day); d.setDate(d.getDate() + n); day = iso(d); refresh(); };
const goToday = () => { const t = iso(new Date()); if (day !== t) { day = t; refresh(); } };
$("#dayLabel").onclick = goToday;
$("#prevDay").onclick = () => shiftDay(-1);
$("#nextDay").onclick = () => { if (day < iso(new Date())) shiftDay(1); };

// ---------- tabs ----------
document.querySelectorAll("nav button").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav button").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
  if (b.dataset.tab === "trends") loadTrends();
  if (b.dataset.tab !== "food") stopScan();
  if (b.dataset.tab === "today") goToday();  // "Heute" always means today, whatever day was picked before
});

const nowTime = () => day === iso(new Date()) ? new Date().toTimeString().slice(0, 5) : null;

// ---------- today ----------
function li(html, onDelete) {
  const el = document.createElement("li");
  el.innerHTML = html;
  if (onDelete) { const b = document.createElement("button"); b.className = "del"; b.textContent = "✕"; b.onclick = onDelete; el.append(b); }
  return el;
}
function fillList(sel, items, render, empty) {
  const ul = $(sel); ul.innerHTML = "";
  if (!items.length) ul.append(Object.assign(document.createElement("li"), { className: "empty", textContent: empty }));
  items.forEach(i => ul.append(render(i)));
}

async function refresh() {
  const today = iso(new Date());
  $("#dayLabel").textContent = day === today ? "Heute" : new Date(day).toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "short" });
  let s;
  try { s = await api(`/summary?date=${day}`); } catch (e) { toast("Fehler: " + e.message); return; }
  $("#kcalIn").textContent = fmt(s.intake.kcal);
  $("#kcalOut").textContent = fmt(s.burned.total);
  const bal = $("#kcalBal"); bal.textContent = s.balance == null ? "–" : (s.balance > 0 ? "+" : "") + fmt(s.balance);
  bal.className = "big " + (s.balance == null ? "" : s.balance > 0 ? "pos" : "neg");
  $("#mP").textContent = fmt(s.intake.protein_g); $("#mC").textContent = fmt(s.intake.carbs_g); $("#mF").textContent = fmt(s.intake.fat_g);
  $("#steps").textContent = fmt(s.steps); $("#weight").textContent = s.weight_kg ? s.weight_kg.toFixed(1) : "–";
  $("#garminActive").textContent = fmt(s.burned.garmin_active);
  fillList("#foodList", s.food, f => li(`<span>${f.name}<small>${fmt(f.grams)} g · P ${fmt(f.protein_g)} C ${fmt(f.carbs_g)} F ${fmt(f.fat_g)}</small></span><b>${fmt(f.kcal)} kcal</b>`,
    async () => { await api(`/food-log/${f.id}`, { method: "DELETE" }); refresh(); }), "Noch nichts eingetragen");
  fillList("#workoutList", s.workouts, w => li(`<span>${w.title}<small>${w.duration_min} min · ${INTENSITY[w.intensity]}${w.exercises.length ? " · " + w.exercises.map(x => x.exercise).join(", ") : ""}${w.recorded_on_watch ? " · in Garmin enthalten" : ""}</small></span><b${w.recorded_on_watch ? ' class="muted"' : ""}>${fmt(w.kcal)} kcal</b>`,
    async () => { await api(`/workouts/${w.id}`, { method: "DELETE" }); refresh(); }), "Kein Training");
  fillList("#activityList", s.activities || [], a => li(`<span>${a.name || a.type}<small>${a.duration_min} min${a.distance_km ? " · " + a.distance_km + " km" : ""}</small></span><b>${fmt(a.kcal)} kcal</b>`), "Keine (oder Garmin nicht verbunden)");
}

// ---------- food: barcode ----------
let currentFood = null, currentBarcode = null, scanStop = null;

async function startScan() {
  const video = $("#scanVideo");
  $("#scanStatus").textContent = "Kamera startet…";
  try {
    if ("BarcodeDetector" in window) {
      const detector = new BarcodeDetector({ formats: ["ean_13", "ean_8", "upc_a", "upc_e", "code_128"] });
      const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
      video.srcObject = stream; video.hidden = false; await video.play();
      let running = true;
      scanStop = () => { running = false; stream.getTracks().forEach(t => t.stop()); video.hidden = true; scanStop = null; };
      const loop = async () => {
        if (!running) return;
        const codes = await detector.detect(video).catch(() => []);
        if (codes.length) { scanStop(); onBarcode(codes[0].rawValue); } else requestAnimationFrame(loop);
      };
      loop();
    } else {
      // iPhone / Firefox: no native detector, use ZXing
      const { BrowserMultiFormatReader } = await import("https://cdn.jsdelivr.net/npm/@zxing/browser@0.2.1/+esm");
      video.hidden = false;
      const controls = await new BrowserMultiFormatReader().decodeFromVideoDevice(undefined, video, (res) => {
        if (res) { scanStop(); onBarcode(res.getText()); }
      });
      scanStop = () => { controls.stop(); video.hidden = true; scanStop = null; };
    }
    $("#scanStatus").textContent = "Barcode in die Kamera halten";
  } catch (e) {
    $("#scanStatus").textContent = "Kamera nicht verfügbar (" + e.message + "). Hinweis: braucht HTTPS.";
  }
}
function stopScan() { if (scanStop) scanStop(); }
$("#scanBtn").onclick = () => scanStop ? stopScan() : startScan();
$("#barcodeGo").onclick = () => { const v = $("#barcodeInput").value.trim(); if (v) onBarcode(v); };

async function onBarcode(code) {
  currentBarcode = code; $("#barcodeInput").value = code;
  $("#scanStatus").textContent = `Suche ${code}…`;
  $("#foodFound").hidden = true; $("#labelCard").hidden = true;
  const r = await api(`/foods/barcode/${encodeURIComponent(code)}`).catch(e => ({ found: false }));
  if (r.found) {
    $("#scanStatus").textContent = r.food.source === "import" ? "Gefunden in Open Food Facts (gespeichert)" : "Aus deiner Datenbank";
    showFood(r.food);
  } else {
    $("#scanStatus").textContent = "Nicht gefunden";
    $("#labelCard").hidden = false; $("#labelForm").hidden = true; $("#labelForm").reset();
  }
}
function showFood(food) {
  currentFood = food;
  $("#ffName").textContent = food.name + (food.brand ? ` (${food.brand})` : "");
  $("#ffMacros").textContent = `pro 100 g: ${fmt(food.kcal_100g)} kcal · P ${food.protein_100g} · C ${food.carbs_100g} · F ${food.fat_100g}`;
  $("#ffGrams").value = food.serving_g || 100;
  $("#foodFound").hidden = false;
}
$("#ffLog").onclick = async () => {
  await post("/food-log/barcode", { day, barcode: currentFood.barcode, grams: +$("#ffGrams").value, eaten_at: nowTime() });
  toast("Eingetragen ✓"); $("#foodFound").hidden = true; refresh();
};

// ---------- food: label photo ----------
async function shrink(file, max = 1600) {
  const img = await createImageBitmap(file);
  const k = Math.min(1, max / Math.max(img.width, img.height));
  const c = Object.assign(document.createElement("canvas"), { width: img.width * k, height: img.height * k });
  c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
  return new Promise(res => c.toBlob(res, "image/jpeg", 0.85));
}
$("#labelPhoto").onchange = async e => {
  const file = e.target.files[0]; if (!file) return;
  $("#labelConfidence").textContent = "KI liest das Etikett…"; $("#labelForm").hidden = false;
  const fd = new FormData(); fd.append("image", await shrink(file), "label.jpg");
  try {
    const r = await api("/foods/label", { method: "POST", body: fd });
    const f = $("#labelForm");
    for (const k of ["name", "brand", "kcal_100g", "protein_100g", "carbs_100g", "fat_100g", "serving_g"]) if (r[k] != null) f[k].value = r[k];
    $("#labelConfidence").textContent = `Bitte prüfen. Lesesicherheit: ${Math.round((r.confidence ?? 0) * 100)} %`;
  } catch (err) { $("#labelConfidence").textContent = "Konnte nicht gelesen werden: " + err.message + ". Werte bitte von Hand eintragen."; }
  e.target.value = "";
};
$("#labelForm").onsubmit = async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  for (const k of ["kcal_100g", "protein_100g", "carbs_100g", "fat_100g", "serving_g"]) f[k] = f[k] === "" ? null : +f[k];
  const food = await post("/foods", { ...f, barcode: currentBarcode, source: "ai_label" });
  toast("Gespeichert ✓"); $("#labelCard").hidden = true; showFood(food);
};

// ---------- food: search ----------
let searchT;
$("#foodSearch").oninput = e => { clearTimeout(searchT); searchT = setTimeout(async () => {
  const q = e.target.value.trim();
  const items = q.length < 2 ? [] : await api(`/foods?q=${encodeURIComponent(q)}`);
  fillList("#searchResults", items, f => { const el = li(`<span>${f.name}<small>${fmt(f.kcal_100g)} kcal/100 g</small></span>`); el.onclick = () => showFood(f); return el; }, q.length < 2 ? "" : "Nichts gefunden");
}, 250); };

// ---------- food: free text ----------
let mealEstimate = null;
$("#mealEstimate").onclick = async () => {
  const text = $("#mealText").value.trim(); if (!text) return;
  $("#mealEstimate").disabled = true; $("#mealEstimate").textContent = "KI schätzt…";
  try {
    mealEstimate = await post("/food-log/estimate", { text });
    $("#mealSummary").innerHTML = `<b>${mealEstimate.name}</b>: ${mealEstimate.kcal} kcal · P ${mealEstimate.protein_g} · C ${mealEstimate.carbs_g} · F ${mealEstimate.fat_g}<br><small>${mealEstimate.note}</small>`;
    $("#mealResult").hidden = false;
  } catch (e) { toast("KI nicht erreichbar: " + e.message); }
  $("#mealEstimate").disabled = false; $("#mealEstimate").textContent = "Schätzen";
};
$("#mealLog").onclick = async () => {
  const m = mealEstimate;
  await post("/food-log", { day, name: m.name, kcal: m.kcal, protein_g: m.protein_g, carbs_g: m.carbs_g, fat_g: m.fat_g, note: m.note, source: "ai_text", eaten_at: nowTime() });
  toast("Eingetragen ✓"); $("#mealResult").hidden = true; $("#mealText").value = ""; refresh();
};

// ---------- workouts ----------
const INTENSITY = { light: "locker", moderate: "mittel", vigorous: "hart" };
function addExerciseRow(ex = {}) {
  const row = document.createElement("div"); row.className = "exrow";
  row.innerHTML = `<input placeholder="Übung" value="${ex.exercise || ""}" data-k="exercise">
    <input type="number" inputmode="numeric" placeholder="Sätze" data-k="sets">
    <input type="number" inputmode="numeric" placeholder="Wdh." data-k="reps">
    <input type="number" inputmode="decimal" step="0.5" placeholder="+kg" data-k="added_weight_kg">
    <button type="button" class="del">✕</button>`;
  row.querySelector(".del").onclick = () => row.remove();
  $("#exercises").append(row);
}
$("#addExercise").onclick = () => addExerciseRow();
$("#workoutForm").onsubmit = async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const exercises = [...document.querySelectorAll(".exrow")].map(r => {
    const o = {}; r.querySelectorAll("input").forEach(i => { if (i.value !== "") o[i.dataset.k] = i.type === "number" ? +i.value : i.value; });
    return o;
  }).filter(o => o.exercise);
  try {
    const w = await post("/workouts", { day, title: f.title || f.workout_type, workout_type: f.workout_type, intensity: f.intensity,
      duration_min: +f.duration_min, kcal: f.kcal === "" ? null : +f.kcal, recorded_on_watch: !!f.recorded_on_watch, note: f.note || null, exercises });
    $("#workoutResult").textContent = `Gespeichert: ${w.kcal_is_manual ? "" : "ca. "}${fmt(w.kcal)} kcal${w.recorded_on_watch ? " (in Garmin enthalten, zählt nicht extra)" : ""}`;
    e.target.reset(); $("#exercises").innerHTML = ""; refresh();
  } catch (err) { $("#workoutResult").textContent = "Fehler: " + err.message; }
};

// Age and weight from Garmin, shown under the form. The estimate uses the weight.
async function loadProfile() {
  let p;
  try { p = await api("/profile"); } catch { return; }
  const parts = [];
  if (p.weight_kg) parts.push(`${p.weight_kg.toLocaleString("de-DE", { maximumFractionDigits: 1 })} kg`);
  if (p.age != null) parts.push(`${p.age} Jahre`);
  $("#profileLine").textContent = parts.length ? `Garmin-Profil: ${parts.join(" · ")}. Die kcal-Schätzung rechnet mit dem Gewicht.` : "";
}

// ---------- trends ----------
const charts = {};
async function loadTrends() {
  if (!window.Chart) return setTimeout(loadTrends, 300);
  const t = await api("/trends?days=30");
  const labels = t.map(d => d.date.slice(5));
  const draw = (id, datasets, type = "line") => {
    charts[id]?.destroy();
    charts[id] = new Chart($(id), { type, data: { labels, datasets },
      options: { plugins: { legend: { labels: { color: "#e5e7eb" } } }, scales: { x: { ticks: { color: "#9ca3af" } }, y: { ticks: { color: "#9ca3af" } } } } });
  };
  draw("#chartWeight", [{ label: "kg", data: t.map(d => d.weight_kg), borderColor: "#22c55e", spanGaps: true }]);
  draw("#chartKcal", [
    { label: "gegessen", data: t.map(d => d.intake_kcal), backgroundColor: "#3b82f6" },
    { label: "verbrannt", data: t.map(d => d.burned_kcal), backgroundColor: "#f97316" }], "bar");
  draw("#chartSteps", [{ label: "Schritte", data: t.map(d => d.steps), backgroundColor: "#a855f7" }], "bar");
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
refresh();
loadProfile();
