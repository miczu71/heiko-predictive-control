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
  const delta = (v, unit) => v === null ? "—" : Math.round(v) === 0 ? `0${unit}` : `${v > 0 ? "+" : "−"}${nf(Math.abs(v), 0)}${unit}`;
  return `<p class="sub">Pompa od ${day(d.from)} do wczoraj, porównane doby: ${c.days}. Podłoga i ciepła woda, bez klimatyzacji.</p>`
    + `<table class="day-table"><thead><tr><th></th><th>Teraz</th><th>Rok temu</th><th>Zmiana</th></tr></thead><tbody>`
    + `<tr><th scope="row">Energia, kWh</th><td>${nf(c.kwh, 0)}</td><td>${nf(c.prev_kwh, 0)}</td><td>${delta(c.pct, "%")}</td></tr>`
    + (c.pln === null ? "" : `<tr><th scope="row">Koszt*, zł</th><td>${nf(c.pln, 0)}</td><td>${nf(c.prev_pln, 0)}</td><td>${delta(c.pln - c.prev_pln, "")}</td></tr>`)
    + `<tr><th scope="row">kWh/stopniodzień</th><td>${nf(c.kwh_hdd)}</td><td>${nf(c.prev_kwh_hdd)}</td><td>${delta(c.pct_hdd, "%")}</td></tr>`
    + (c.pln_hdd === null ? "" : `<tr class="total"><th scope="row" colspan="2">Po pogodzie*</th><td colspan="2">${delta(c.pln_hdd, " zł")} (${delta(c.pct_hdd, "%")})</td></tr>`)
    + `</tbody></table>`
    + `<p class="sub">Plus oznacza więcej niż rok wcześniej. Różnica w kWh zależy od pogody, więc oceniaj ją na stopniodzień.`
    + (c.price === null ? "" : ` *Zł to szacunek: obie zimy wycenione dzisiejszą średnią ceną kWh pompy (${nf(c.price)} zł), bo dawnych cen nie mamy.`) + `</p>`;
}

function savings(d) {
  const s = d.savings;
  if (!s) return "";
  if (s.status !== "ok") return `<p class="sub">Oszczędność trybów: ${esc(s.reason || "brak danych")}</p>`;
  const t = s.total, range = `przedział 95%: ${nf(t.kwh_lo, 0)} do ${nf(t.kwh_hi, 0)} kWh`;
  const days = `doby: ${s.days_baseline} bez trybu, ${s.days_mode} z trybem`
    + (s.days_test > 0 ? `, pominięte doby testów: ${s.days_test}` : "");
  if (t.verdict === "brak dowodu") return `<p class="sub">Tryby (odcinanie ogona, G13, urlop): brak dowodu oszczędności (${range}; ${days}).</p>`;
  const pln = t.pln === null ? "" : `, ${nf(Math.abs(t.pln), 0)} zł`;
  return `<p>Tryby: <strong>${esc(t.verdict)}</strong> ok. ${nf(Math.abs(t.kwh), 0)} kWh${pln}</p>`
    + `<p class="sub">${range}; ${days}.</p>`;
}

const setShort = text => HPC.text("season-short", text);
const sign = v => v > 0 ? "gorzej" : "lepiej";
// zwinięta notka: koszt i % po wyrównaniu pogody (surowe kWh zimą 25% zimniejszą od poprzedniej mylą)
function vsShort(c) {
  if (!c || c.pct_hdd === null || c.pln_hdd === null) return "";
  if (Math.abs(c.pct_hdd) < 0.5 || Math.abs(c.pln_hdd) < 0.5) return "vs zeszły rok: bez zmian po pogodzie";
  return `vs zeszły rok: ${nf(Math.abs(c.pln_hdd), 0)} zł i ${nf(Math.abs(c.pct_hdd), 0)}% ${sign(c.pct_hdd)} po pogodzie`;
}

function render(d) {
  const title = document.getElementById("season-title");
  if (title) title.textContent = `Sezon od ${day(d.from)}`;
  setShort(`${nf(d.totals.total.kwh, 0)} kWh · ${nf(d.totals.total.pln, 0)} zł`);
  HPC.text("season-vs", vsShort(d.compare));
  body.innerHTML = `<p class="sub">Od ${day(d.from)} do dziś.</p>`
    + (d.data_from ? `<p class="notice-inline">Komplet dzienników dopiero od ${day(d.data_from)} — suma i szacunek są zaniżone o wcześniejsze doby.</p>` : "")
    + `<table class="day-table"><thead><tr><th></th><th>Energia</th><th>Koszt</th></tr></thead><tbody>${ROWS.map(r => row(r, d.totals)).join("")}</tbody></table>`
    + forecast(d) + compare(d) + savings(d);
}

async function load() {
  try {
    const d = await HPC.getJSON("/api/season");
    if (!d.active) return;
    render(d);
  }
  catch (e) { console.error(e); setShort("błąd wczytywania"); HPC.text("season-vs", ""); body.innerHTML = `<p class="notice-inline">Nie udało się wczytać podsumowania sezonu.</p>`; }
  tile.hidden = false;
}

load();
})();
