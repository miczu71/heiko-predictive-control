// Wiersz „Doba” na pulpicie: koszt, pochodzenie energii (sieć wg strefy / PV, ze śladem baterii) i udział PV dla podłogówki, CWU i klimatyzacji (GET /api/day_summary).
(() => {
const body = document.getElementById("day-body");
const tile = document.getElementById("day-tile");
if (!body || !tile) return;
const esc = HPC.esc, nf = HPC.nf;
const ROWS = [["floor", "Podłoga"], ["dhw", "Ciepła woda"], ["ac", "Klimatyzacja"]];
let current = "today";

function row(label, d, total) {
  if (d.configured === false) return `<tr><th scope="row">${esc(label)}</th><td colspan="3" class="muted">nie skonfigurowano</td></tr>`;
  const approx = d.approx ? `<abbr class="approx" title="Wartość przybliżona: brak części danych o źródle energii lub run w toku">≈</abbr> ` : "";
  const bar = d.kwh > 0 ? `<tr class="zones-row"><td colspan="4">${HPC.sourceBar(d.sources, d.kwh)}</td></tr>` : "";
  return `<tr${total ? ' class="total"' : ""}><th scope="row">${esc(label)}</th><td>${approx}${nf(d.kwh)} kWh</td><td>${nf(d.pln)} zł</td><td>${HPC.pct(d.pv_share)}</td></tr>${bar}`;
}

function render(d) {
  const notice = d.error ? `<p class="notice-inline">${esc(d.error)} — wartości mogą być niepełne.</p>` : "";
  const live = d.in_progress ? `<p class="sub">Doba trwa — runy w toku liczone do tej chwili.</p>` : "";
  const rows = ROWS.map(([k, l]) => row(l, d[k] || { configured: false })).join("") + row("Razem", d.total, true);
  body.innerHTML = `${notice}<table class="day-table"><thead><tr><th></th><th>Energia</th><th>Koszt</th><th>Z PV</th></tr></thead><tbody>${rows}</tbody></table>`
    + (d.total && d.total.kwh > 0 ? "" : `<p class="sub">Brak zużycia w tej dobie.</p>`) + live;
}

// Koszt pompy w karcie „Teraz”: pole `pump` (podłoga + ciepła woda) z /api/day_summary.
const pumpPln = d => (d.pump && d.pump.configured && !d.error ? nf(d.pump.pln) + " zł" : "—");

// Skrót w nagłówku wiersza „Doba”: zawsze suma dzisiejsza.
const setShort = text => HPC.text("day-short", text);
const dayShort = d => (d.error && !(d.total.kwh > 0) ? "brak danych" : `${nf(d.total.pln)} zł · ${nf(d.total.kwh, 1)} kWh`);

// Oś doby (timeline.js) rysuje pasy i koszt z tych samych odpowiedzi.
const announce = (name, detail) => document.dispatchEvent(new CustomEvent(name, { detail }));
const failed = () => `<p class="notice-inline">Nie udało się wczytać podsumowania doby.</p>`;

async function loadToday() {
  try {
    const d = await HPC.getJSON("/api/day_summary?day=today");
    const el = document.getElementById("pump-cost");
    if (el) el.textContent = pumpPln(d);
    setShort(dayShort(d));
    announce("hpc:day", d);
    if (current === "today") render(d);
  } catch (e) {
    console.error(e);
    setShort("błąd wczytywania");
    announce("hpc:day", null);
    if (current === "today") body.innerHTML = failed();
  }
}

let yesterdayOf = null;           // data, z której pobrano komplet danych za wczoraj
async function loadYesterday() {
  try {
    const d = await HPC.getJSON("/api/day_summary?day=yesterday");
    yesterdayOf = d.error || d.in_progress ? null : new Date().toDateString();
    const el = document.getElementById("pump-cost-sub");
    if (el) el.textContent = `pompa dziś (podłoga i woda), wczoraj: ${pumpPln(d)}`;
    announce("hpc:yesterday", d);
    if (current === "yesterday") render(d);
  } catch (e) {
    console.error(e);
    announce("hpc:yesterday", null);
    if (current === "yesterday") body.innerHTML = failed();
  }
}

function show(day) {
  current = day;
  tile.querySelectorAll("[data-day]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.day === day)));
  body.innerHTML = "ładowanie…";
  if (day === "today") loadToday(); else loadYesterday();
}

tile.addEventListener("click", ev => { const b = ev.target.closest("[data-day]"); if (b) show(b.dataset.day); });
loadToday();
loadYesterday();
setInterval(() => { if (!document.hidden) { loadToday(); if (yesterdayOf !== new Date().toDateString()) loadYesterday(); } }, 300000);
})();
