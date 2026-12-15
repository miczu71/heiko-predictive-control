// Oś doby na Pulpicie: cena (harmonogram taryfy), praca pompy (/api/day_summary), plan dnia i rozwijane wykresy
// temperatur, PV i kosztu (/api/day_extras). Wszystkie wiersze mają wspólną skalę 0–24 i znacznik „teraz”.
(() => {
const chart = document.getElementById("daychart");
const seed = document.getElementById("timeline-data");
if (!chart || !seed) return;
const extras = document.getElementById("extras");
const extrasChart = document.getElementById("extras-chart");
const info = document.getElementById("axis-info");
const list = document.getElementById("next-list");
const esc = HPC.esc, nf = HPC.nf;
const LANES = [["floor", "Podłoga"], ["dhw", "Woda"], ["ac", "Klima"]];
const LABEL_COL = 58;                                  // kolumna etykiet + odstęp (app.css .cr)

let timeline = JSON.parse(seed.textContent);
let day = null, dayFailed = false, yesterday = null, extra = null, extraFailed = false, extraAt = 0;

const pct = h => `${(Math.min(24, Math.max(0, h)) / 24 * 100).toFixed(3)}%`;
const signed = (v, d) => nf(v, d).replace("-", "−");
const clock = h => `${h}:00`;
const plotWidth = el => (el.clientWidth > LABEL_COL ? el.clientWidth - LABEL_COL : 276);

// Rozkład podpisów bez nakładania: każdy trafia do pierwszego wiersza, w którym się mieści (kolejność = priorytet),
// przy brzegach dosuwa się do środka. `row` = null, gdy nie ma dla niego miejsca.
function placeLabels(items, width, rows = 1) {
  const taken = Array.from({ length: rows }, () => []);
  return items.map(item => {
    const w = item.text.length * 7;
    const left = Math.max(0, Math.min(width - w, item.h / 24 * width - w / 2));
    const row = taken.findIndex(spans => spans.every(([a, b]) => left + w + 4 <= a || left >= b + 4));
    if (row >= 0) taken[row].push([left, left + w]);
    return { ...item, left: `${(left / width * 100).toFixed(3)}%`, row: row >= 0 ? row : null };
  });
}

const button = (key, cls, style, text, inner = "") =>
  `<button type="button" class="${cls}" style="${style}" data-key="${esc(key)}" data-info="${esc(text)}" aria-label="${esc(text)}">${inner}</button>`;

const chartRow = (label, inner, cls, style = "") =>
  `<div class="cr ${cls}"><span class="cl">${esc(label)}</span><div class="plot" style="${style}">${inner}<b class="nowline"></b></div></div>`;

function priceRow(t, width) {
  const values = t.prices.map(p => p.price);
  const max = Math.max(...values), min = Math.min(...values);
  const height = price => Math.max(2, max > 0 ? price / max * 100 : 0).toFixed(1);
  const cols = t.prices.map(p => {
    const cls = p.peak && p.price === max ? "hi" : p.price === min ? "lo" : "mid";
    const text = `${clock(p.h)}–${clock(p.h + 1)}: ${nf(p.price)} zł/kWh${p.peak ? ", szczyt" : ""}`;
    return button(`p${p.h}`, `${cls}${p.h + 1 <= t.now ? " past" : ""}`, "", text, `<i style="height:${height(p.price)}%"></i>`);
  }).join("");
  const tags = t.segments.filter(s => (s.to - s.from) / 24 * width >= nf(s.price).length * 7)
    .map(s => `<em style="left:${pct(s.from)};width:${pct(s.to - s.from)};bottom:${height(s.price)}%">${esc(nf(s.price))}</em>`).join("");
  return chartRow("zł/kWh", `<div class="cols">${cols}</div>${tags}`, "cr-price");
}

function laneRows() {
  if (!day) return dayFailed ? `<p class="chart-note">Nie udało się wczytać pracy pompy.</p>` : "";
  const note = day.error ? `<p class="chart-note">${esc(day.error)}</p>` : "";
  return LANES.filter(([kind]) => day[kind] && day[kind].configured !== false).map(([kind, name]) => {
    const blocks = (day.lanes || []).filter(l => l.kind === kind).map((l, i) => {
      const text = `${name} ${l.start}–${l.end}: ${nf(l.kwh)} kWh, ${nf(l.pln)} zł${l.live ? ", trwa" : ""}`;
      return button(`${kind}${i}`, `${kind}${l.live ? " live" : ""}`, `left:${pct(l.from)};width:${pct(l.to - l.from)}`, text);
    }).join("");
    return chartRow(name, blocks, "cr-lane");
  }).join("") + note;
}

function planRow(t, width) {
  const span = (key, cls, b) => b
    ? button(key, cls, `left:${pct(b.from)};width:${pct(b.to - b.from)}`, b.info) : "";
  const band = span("band", "band", t.g13_band);
  const preheat = span("preheat", "band preheat", t.g13_preheat);
  if (!band && !preheat && !t.marks.length) return "";
  const marks = t.marks.map((m, i) => button(`m${i}`, "mark", `left:${pct(m.h)}`, m.info)).join("");
  const labels = placeLabels(t.marks.map(m => ({ h: m.h, text: m.label })), width, 2).filter(l => l.row !== null);
  const texts = labels.map(l => `<em style="left:${l.left};top:${18 + l.row * 15}px">${esc(l.text)}</em>`).join("");
  const height = labels.some(l => l.row === 1) ? 50 : 35;
  return chartRow("Plan", preheat + band + marks + texts, "cr-plan", `height:${height}px`);
}

// Godziny pod osią: 0 i 24 zawsze, potem granice odcinków ceny, o ile się mieszczą (bez cennika co 6 h).
function hoursRow(t, width) {
  const bounds = new Set(t.segments ? t.segments.map(s => s.from) : [6, 12, 18]);
  bounds.delete(0);
  const items = [0, 24, ...[...bounds].sort((a, b) => a - b)].map(h => ({ h, text: String(h) }));
  const spans = placeLabels(items, width).filter(l => l.row !== null)
    .map(l => `<span style="left:${l.left}">${esc(l.text)}</span>`).join("");
  return `<div class="cr" aria-hidden="true"><span class="cl"></span><div class="hrs">${spans}</div></div>`;
}

function drawAxis() {
  const t = timeline;
  const visible = Boolean(t.prices);
  chart.hidden = !visible;
  info.hidden = !visible;
  if (!visible) return;
  chart.setAttribute("aria-label", t.peak_hours_text);
  const width = plotWidth(chart);
  put(chart, priceRow(t, width) + laneRows() + planRow(t, width) + hoursRow(t, width));
}

// Przerysowanie tylko przy zmianie; fokus wraca na ten sam element (oś odświeża się co minutę).
const drawn = new Map();
function put(el, markup) {
  if (drawn.get(el) === markup) return;
  const active = document.activeElement;
  const key = active && el.contains(active) && active.dataset ? active.dataset.key : null;
  el.innerHTML = markup;
  drawn.set(el, markup);
  if (key) el.querySelector(`[data-key="${key}"]`)?.focus({ preventScroll: true });
}

function drawNext() {
  const written = document.getElementById("writes-test");
  const writtenDay = document.getElementById("writes-test-day");
  const items = (timeline.next || []).filter(n => {
    // krok testu stoi już w „Zapisach do pompy” — tu zostaje tylko ewentualna data
    if (!written || n.kind !== "test" || n.iso.slice(0, 16) !== written.dataset.nextIso.slice(0, 16)) return true;
    if (writtenDay) writtenDay.textContent = n.at.length > 5 ? ` (${n.at.slice(0, -6)})` : "";
    return false;
  });
  put(list, items.map(n => `<li><b>${esc(n.at)}</b>${esc(n.text)}</li>`).join(""));
}

// ── Wykresy rozwijane ────────────────────────────────────────────────────────────────────────────────────
const X = h => (h * 10).toFixed(1);

const Y = (v, lo, hi, height) => (height - 3 - (v - lo) / (hi - lo) * (height - 6)).toFixed(1);

// Linia przerywa się tam, gdzie brakuje godzin.
function lines(points, lo, hi, height, cls) {
  const parts = [];
  points.forEach(([h, v], i) => {
    if (!i || h - points[i - 1][0] > 1.5) parts.push([]);
    parts[parts.length - 1].push(`${X(h)},${Y(v, lo, hi, height)}`);
  });
  return parts.map(p => `<polyline class="${cls}" points="${(p.length > 1 ? p : [p[0], p[0]]).join(" ")}"/>`).join("");
}

// Opis skali stoi nad wykresem, żeby nie zasłaniał linii.
function graphRow(label, scale, inner, height, tall) {
  return `<div class="cr cr-graph"><span class="cl">${esc(label)}</span><div class="plot"><p class="scale">${esc(scale)}</p>`
    + `<div class="graph${tall ? " tall" : ""}"><svg viewBox="0 0 240 ${height}" preserveAspectRatio="none" aria-hidden="true">${inner}</svg>`
    + `<b class="nowline"></b></div></div></div>`;
}

const note = text => `<p class="chart-note">${esc(text)}</p>`;

function range(values) {
  const lo = Math.min(...values), hi = Math.max(...values);
  return lo === hi ? [lo - 0.5, hi + 0.5] : [lo, hi];
}

function outdoorRow(temps) {
  if (!temps.outdoor.length) return note("Dwór: brak danych o temperaturze.");
  const values = temps.outdoor.map(p => p[1]);
  const [lo, hi] = range(values);
  return graphRow("Dwór", `min ${signed(Math.min(...values), 1)} °C, maks ${signed(Math.max(...values), 1)} °C`,
    lines(temps.outdoor, lo, hi, 72, "l-out"), 72);
}

function roomRow(temps) {
  if (!temps.room.length) return note("Pokój: brak danych o temperaturze.");
  const values = temps.room.map(p => p[1]);
  const [lo, hi] = range([...values, temps.min_room_c]);
  const y = Y(temps.min_room_c, lo, hi, 72);
  const min = `<line class="l-min" x1="0" x2="240" y1="${y}" y2="${y}"/>`;
  const name = temps.room_name ? `najzimniejszy (teraz ${temps.room_name}): ` : "najzimniejszy: ";
  return graphRow("Pokój", `${name}min ${signed(Math.min(...values), 1)} °C, maks ${signed(Math.max(...values), 1)} °C, próg ${signed(temps.min_room_c, 1)} °C`,
    min + lines(temps.room, lo, hi, 72, "l-room"), 72);
}

function pvRow(pv) {
  if (!pv) return "";
  const actual = pv.actual || [], forecast = pv.forecast || [];
  if (!actual.length && !forecast.length) return note("PV: brak danych o produkcji i prognozie.");
  const top = Math.max(0.1, ...actual.map(p => p[1]), ...forecast.map(p => p[1]));
  const sum = rows => nf(rows.reduce((a, p) => a + p[1], 0), 1);
  const bars = actual.filter(p => p[1] > 0).map(([h, v]) => {
    const height = Math.max(1, v / top * 90);
    return `<rect x="${h * 10 + 2}" y="${(93 - height).toFixed(1)}" width="6" height="${height.toFixed(1)}"/>`;
  }).join("");
  const scale = `0–${nf(top, 1)} kWh na godzinę; ${actual.length ? `dziś ${sum(actual)} kWh` : "brak danych z licznika"}, `
    + (forecast.length ? `prognoza na dobę ${sum(forecast)} kWh` : "prognoza niedostępna");
  return graphRow("PV", scale, lines(forecast.map(([h, v]) => [h + 0.5, v]), 0, top, 96, "l-forecast") + bars, 96, true);
}

// Wartość linii łamanej [[h, v]] w chwili `h`.
function at(points, h) {
  let prev = points[0];
  for (const p of points) {
    if (p[0] >= h) return p[0] === prev[0] ? p[1] : prev[1] + (p[1] - prev[1]) * (h - prev[0]) / (p[0] - prev[0]);
    prev = p;
  }
  return prev[1];
}

function costRow() {
  const today = (day && day.cost_cum) || [], before = (yesterday && yesterday.cost_cum) || [];
  if (!today.length && !before.length) return note("Koszt: brak danych.");
  const top = Math.max(0.01, ...today.map(p => p[1]), ...before.map(p => p[1]));
  const now = timeline.now;
  const scale = `0–${nf(top)} zł; ${today.length ? `dziś ${nf(today[today.length - 1][1])} zł` : "brak danych z dziś"}, `
    + (before.length ? `wczoraj o tej porze ${nf(at(before, now))} zł` : "brak danych z wczoraj");
  return graphRow("Koszt", scale, lines(before, 0, top, 96, "l-yesterday") + lines(today, 0, top, 96, "l-today"), 96, true);
}

function drawExtras() {
  if (!extras.open) return;
  const data = extra
    ? outdoorRow(extra.temps) + roomRow(extra.temps) + pvRow(extra.pv)
      + (extra.unavailable.length ? note(`Niepełne dane: ${extra.unavailable.join(", ")}.`) : "")
    : note(extraFailed ? "Nie udało się wczytać temperatur i PV." : "ładowanie…");
  put(extrasChart, data + costRow() + hoursRow(timeline, plotWidth(extrasChart)));
}

async function loadExtras() {
  extraAt = Date.now();
  try {
    extra = await HPC.getJSON("/api/day_extras");
    extraFailed = false;
  } catch (e) {
    console.error(e);
    extraFailed = true;
    extraAt = 0;                                       // następne rozwinięcie pyta od nowa
  }
  drawExtras();
}

function draw() {
  for (const el of [chart, extrasChart]) el.style.setProperty("--now", pct(timeline.now));
  drawAxis();
  drawNext();
  drawExtras();
}

for (const type of ["click", "focusin"]) {
  chart.addEventListener(type, ev => {
    const el = ev.target.closest("[data-info]");
    if (el) info.textContent = el.dataset.info;
  });
}
document.addEventListener("hpc:live", ev => { if (ev.detail.timeline) { timeline = ev.detail.timeline; draw(); } });
// Po nieudanym odświeżeniu zostają tylko dane z właściwej doby (po zmianie daty stare znikają).
const isoDay = back => { const d = new Date(); d.setDate(d.getDate() - back); return d.toLocaleDateString("sv-SE"); };
const sameDay = (data, back) => (data && data.day === isoDay(back) ? data : null);
document.addEventListener("hpc:day", ev => { dayFailed = !ev.detail; day = ev.detail || sameDay(day, 0); draw(); });
document.addEventListener("hpc:yesterday", ev => { yesterday = ev.detail || sameDay(yesterday, 1); draw(); });
extras.addEventListener("toggle", () => {
  if (!extras.open) return;
  drawExtras();
  if (Date.now() - extraAt > 300000) loadExtras();
});
setInterval(() => { if (extras.open && !document.hidden) loadExtras(); }, 300000);
window.addEventListener("resize", draw);
draw();
})();
