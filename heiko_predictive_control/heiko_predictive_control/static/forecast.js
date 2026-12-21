// Kafel „Jutro” na pulpicie: prognoza zużycia i temperatury pokoi z prognozy pogody (GET /api/forecast). Tylko odczyt, szacunek.
(() => {
const body = document.getElementById("forecast-body");
const tile = document.getElementById("forecast-tile");
if (!body || !tile) return;
const esc = HPC.esc, nf = HPC.nf;

function render(d) {
  if (d.status !== "ok") {
    HPC.text("forecast-short", "brak prognozy");
    HPC.text("forecast-sub", "");
    body.innerHTML = `<p class="notice-inline">${esc(d.reason || "Brak prognozy.")}</p>`;
    return;
  }
  const t = d.tomorrow, w = d.week;
  const pln = v => v === null ? "" : `, ${nf(v, 0)} zł`;
  HPC.text("forecast-short", `${nf(t.kwh, 0)} kWh${pln(t.pln)}`);
  HPC.text("forecast-sub", `${nf(t.mean_c, 0)} °C`);
  body.innerHTML = `<p>Jutro: ok. <strong>${nf(t.kwh, 0)} kWh</strong>${pln(t.pln)}, średnio ${nf(t.mean_c, 1)} °C (${nf(t.hdd, 1)} stopniodni).</p>`
    + (t.room_c === null ? "" : `<p>Temperatura pokoi jutro o 6:00 wg modelu: <strong>${nf(t.room_c, 1)} °C</strong>.</p>`)
    + `<p class="sub">Najbliższe ${w.days} dób: ok. ${nf(w.kwh, 0)} kWh${pln(w.pln)}.</p>`
    + `<p class="sub">To szacunek z prognozy pogody i średniego zużycia na stopniodzień w tym sezonie, nie rachunek.</p>`;
}

async function load() {
  try { render(await HPC.getJSON("/api/forecast")); }
  catch (e) { console.error(e); HPC.text("forecast-short", "błąd wczytywania"); HPC.text("forecast-sub", ""); body.innerHTML = `<p class="notice-inline">Nie udało się wczytać prognozy.</p>`; }
  tile.hidden = false;
}

load();
})();
