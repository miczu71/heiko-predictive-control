// Kafel „CWU a szczyt G13” na pulpicie: histereza CWU teraz i 7 dób startów w szczycie (GET /api/cwu_peak).
(() => {
const body = document.getElementById("cwu-peak-body");
const badge = document.getElementById("cwu-peak-badge");
const summary = document.getElementById("cwu-peak-summary");
if (!body || !badge || !summary) return;
const esc = HPC.esc, nf = HPC.nf;

function dtRange(d) {
  if (d.dt_min == null) return "—";
  return d.dt_min === d.dt_max ? `${nf(d.dt_min, 0)} K` : `${nf(d.dt_min, 0)}–${nf(d.dt_max, 0)} K`;
}

function dayRow(d) {
  const date = esc(d.date.slice(5).split("-").reverse().join("."));
  if (d.workday === false) {
    return `<tr><th scope="row">${date}</th><td>${d.cycles}</td><td colspan="4">bez szczytu</td><td>${d.pv_cycles}</td><td>${dtRange(d)}</td></tr>`;
  }
  if (d.workday == null) {
    return `<tr><th scope="row">${date}</th><td>${d.cycles}</td><td colspan="4">brak harmonogramu taryfy</td><td>${d.pv_cycles}</td><td>${dtRange(d)}</td></tr>`;
  }
  const start = d.peak_starts ? `<strong>${d.peak_starts}</strong>` : "0";
  const water = d.peak_water_start_c == null ? "—" : `${nf(d.peak_water_start_c, 1)} °C`;
  return `<tr><th scope="row">${date}</th><td>${d.cycles}</td><td>${start}</td><td>${nf(d.peak_kwh)} kWh</td><td>${nf(d.peak_pln)} zł</td><td>${water}</td><td>${d.pv_cycles}</td><td>${dtRange(d)}</td></tr>`;
}

function render(d) {
  const r = d.restart_dt;
  badge.textContent = r ? r.label : "brak danych";
  badge.className = "badge" + (r && r.label === "blokada szczytu" ? " ok" : "");
  const w = d.week;
  summary.textContent = (r ? `ΔT teraz: ${nf(r.value, 0)} K. ` : "Brak zapisanej histerezy CWU. ")
    + (w.workdays ? `Starty w szczycie: ${w.peak_start_days} z ${w.workdays} dni roboczych (7 dób).` : "Brak dni roboczych ze szczytem w ostatnich 7 dobach.");
  HPC.text("cwu-peak-short", r ? `${nf(r.value, 0)} K` : "");
  body.innerHTML = `<table class="day-table"><thead><tr><th>Doba</th><th>Cykle</th><th>Starty w szczycie</th><th>Energia</th><th>Koszt</th><th>Woda na starcie</th><th>Z PV</th><th>ΔT</th></tr></thead>
    <tbody>${d.days.map(dayRow).join("")}</tbody></table>
    <p class="sub">Energia i koszt dotyczą części cykli przypadającej na szczyt. „Z PV” to cykle włączone z nadwyżki PV.</p>`;
}

async function load() {
  try { render(await HPC.getJSON("/api/cwu_peak")); }
  catch (e) {
    console.error(e);
    badge.textContent = "błąd";
    badge.className = "badge warn";
    HPC.text("cwu-peak-short", "");
    summary.textContent = "Nie udało się wczytać danych CWU.";
    body.innerHTML = "";
  }
}
load();
setInterval(() => { if (!document.hidden) load(); }, 300000);
})();
