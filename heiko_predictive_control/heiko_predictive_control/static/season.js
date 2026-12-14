// Kafel „Sezon” na pulpicie: kWh i zł od 15.10, szacunek do 15.04 i porównanie pompy z rokiem wcześniej (GET /api/season). Poza sezonem ukryty.
(() => {
const body = document.getElementById("season-body");
const tile = document.getElementById("season-tile");
if (!body || !tile) return;
const esc = HPC.esc, nf = HPC.nf;
const ROWS = [["floor", "Podłoga"], ["dhw", "Ciepła woda"], ["ac", "Klimatyzacja"], ["total", "Razem"]];
const day = iso => `${iso.slice(8, 10)}.${iso.slice(5, 7)}`;

function row([key, label], totals) {
  const d = totals[key];
  return `<tr${key === "total" ? ' class="total"' : ""}><th scope="row">${esc(label)}</th><td>${nf(d.kwh, 0)} kWh</td><td>${nf(d.pln, 0)} zł</td></tr>`;
}

function forecast(d) {
  const f = d.forecast;
  if (!f) return `<p class="notice-inline">Brak szacunku do ${day(d.to)}. ${esc(d.forecast_reason)}</p>`;
  return `<p>Szacunek do ${day(d.to)}: ok. <strong>${nf(f.kwh_total, 0)} kWh</strong>, <strong>${nf(f.pln_total, 0)} zł</strong>.</p>`
    + `<p class="sub">To szacunek na podstawie pogody z zeszłej zimy, nie rachunek.</p>`;
}

function compare(d) {
  const c = d.compare;
  // bez prognozy powód (np. brak statystyk) stoi już wyżej
  if (!c) return d.forecast ? `<p class="sub">Porównanie z rokiem wcześniej: za mało wspólnych dób.</p>` : "";
  return `<p>Pompa od ${day(d.from)} do wczoraj (porównane doby: ${c.days}): <strong>${nf(c.kwh, 0)} kWh</strong>, rok wcześniej ${nf(c.prev_kwh, 0)} kWh. `
    + `Na stopniodzień: <strong>${nf(c.kwh_hdd)} kWh</strong>, rok wcześniej ${nf(c.prev_kwh_hdd)} kWh.</p>`;
}

const setShort = text => HPC.text("season-short", text);

function render(d) {
  const title = document.getElementById("season-title");
  if (title) title.textContent = `Sezon od ${day(d.from)}`;
  setShort(`${nf(d.totals.total.kwh, 0)} kWh · ${nf(d.totals.total.pln, 0)} zł`);
  body.innerHTML = `<p class="sub">Od ${day(d.from)} do dziś.</p>`
    + (d.data_from ? `<p class="notice-inline">Komplet dzienników dopiero od ${day(d.data_from)} — suma i szacunek są zaniżone o wcześniejsze doby.</p>` : "")
    + `<table class="day-table"><thead><tr><th></th><th>Energia</th><th>Koszt</th></tr></thead><tbody>${ROWS.map(r => row(r, d.totals)).join("")}</tbody></table>`
    + forecast(d) + compare(d);
}

async function load() {
  try {
    const d = await HPC.getJSON("/api/season");
    if (!d.active) return;
    render(d);
  }
  catch (e) { console.error(e); setShort("błąd wczytywania"); body.innerHTML = `<p class="notice-inline">Nie udało się wczytać podsumowania sezonu.</p>`; }
  tile.hidden = false;
}

load();
})();
