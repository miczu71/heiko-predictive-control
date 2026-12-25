// Zakładka „Analizy”: GET /api/report → sekcje raportu (COP, taktowanie, pokoje, podłoga, budynek, PV, CWU) i luki danych. Tylko odczyt.
(() => {
const esc = HPC.esc;
// Wartość zaokrąglająca się do zera nie dostaje minusa („0,0”, nie „-0,0”).
const nf = (v, d = 2) => HPC.nf(v != null && Number(Number(v).toFixed(d)) === 0 ? 0 : v, d);
const NA = "—";
const none = (txt) => `<p class="sub">Brak danych: ${esc(txt)}</p>`;
const pc = v => v == null ? NA : `${nf(v * 100, 0)} %`;
const num = (v, d = 2) => v == null ? NA : nf(v, d);
// Klucze klas temperatury są liczbami jako napisy ("-3", "0", "12") — sortuj liczbowo.
const byTemp = obj => Object.keys(obj || {}).sort((a, b) => Number(a) - Number(b));
const cls = k => String(k).replace("-", "−");
const tile = (label, value, sub) => `<div class="cwu-tile"><span class="cwu-tile-value">${value}</span><span class="cwu-tile-label">${esc(label)}</span>${sub ? `<span class="cwu-tile-delta">${sub}</span>` : ""}</div>`;
const table = (head, rows) => `<div class="k-scroll"><table class="day-table"><thead><tr>${head.map(h => `<th>${esc(h)}</th>`).join("")}</tr></thead>`
  + `<tbody>${rows.map(r => `<tr>${r.map((c, i) => i === 0 ? `<th scope="row">${c}</th>` : `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;

const BANDS = ["<35", "35-45", ">=45"];
const gridTable = (grid, bands = BANDS, head = ["T wody <35", "35–45", "≥45"]) => {
  const g = grid || {};
  const rows = byTemp(g).map(k => [`${esc(cls(k))} °C`, ...bands.map(b => { const c = g[k][b]; return c ? `${nf(c.mean)} (${c.n})` : NA; })]);
  return rows.length ? table(["T zewn.", ...head], rows) : "";
};
const badge = txt => `<span class="badge kind-eksperyment">${esc(txt)}</span>`;
const TOO_FEW = "za mało danych na wniosek";
const MIN_DAYS = 14;
const note = txt => `<p class="sub">${esc(txt)}</p>`;
const whyUnreliable = reg => reg.days < MIN_DAYS
  ? `${reg.days} dób z próbkami, potrzeba co najmniej ${MIN_DAYS}.`
  : `${reg.days} dób z próbkami, ale zależność jest nieistotna statystycznie — potrzeba większego rozrzutu danych.`;

function renderCop(r) {
  const reg = r && r.regression;
  if (!reg) return none("krzywa COP (za mało próbek grzania z pracującą sprężarką).") + gridTable(r && r.grid);
  const water = reg.reliable_water;
  const ins = water
    ? `COP zmienia się o ${num(reg.pct_per_out_c, 1)} % na 1 °C T zewn. i o ${num(reg.pct_per_water_c, 1)} % na 1 °C T wody.`
    : `T wody nie tłumaczy COP w tych danych; COP zmienia się o ${num(reg.pct_per_out_c, 1)} % na 1 °C T zewn.`;
  const flag = water ? "" : badge("nieistotne statystycznie");
  const rng = a => a ? `${num(a[0], 1)} do ${num(a[1], 1)} °C` : NA;
  const tiles = `<div class="cwu-tiles">${tile("Średni COP", num(reg.mean_cop), `n = ${reg.n}`)}`
    + `${tile("% COP na 1 °C T zewn.", `${num(reg.pct_per_out_c, 1)} %`, `zakres ${esc(rng(reg.out_range))}`)}`
    + `${tile("% COP na 1 °C T wody", `${num(reg.pct_per_water_c, 1)} %`, `${flag} zakres ${esc(rng(reg.water_range))}`)}</div>`;
  return HPC.insight(ins) + tiles + (gridTable(r.grid) || none("siatka COP (komórki z n < 5 pominięte)."));
}

function renderCycling(r) {
  const ks = byTemp(r);
  if (!ks.length) return none("taktowanie (za mało biegów podłogówki w klasach T zewn.).");
  let top = null;
  ks.forEach(k => { const s = r[k].short_share; if (s != null && (top === null || s > r[top].short_share)) top = k; });
  const ins = top === null ? "" : HPC.insight(`Najwięcej krótkich biegów: klasa ${cls(top)} °C T zewn. (${pc(r[top].short_share)}).`);
  const rows = ks.map(k => { const c = r[k]; return [`${esc(cls(k))} °C`, c.runs, num(c.median_min, 0), num(c.starts_per_h), pc(c.duty), pc(c.short_share), num(c.kwh_per_run)]; });
  return ins + table(["T zewn.", "Biegi", "Mediana okresu [min]", "Starty/h", "Wypełnienie", "Krótkie biegi", "kWh/bieg"], rows)
    + `<p class="sub">Odszranianie: zbieranie danych 1 min dopiero od E5b.</p>`;
}

function renderRooms(r, names) {
  if (!r) return none("dynamika pokoi (za mało nocnych próbek przy bezczynnej pompie).");
  const rank = r.rank_cooling || [];
  const rest = Object.keys(r).filter(k => k !== "rank_cooling" && !rank.includes(k));
  const row = k => {
    const v = r[k] || {}, n = v.night, s = v.solar;
    const name = (names && names[k]) || String(k).split(".").pop();
    const solar = s && s.k_h_per_kw != null ? `${num(s.k_h_per_kw, 3)}${s.reliable ? "" : ` <span class="muted">orientacyjne</span>`}` : NA;
    return [esc(name), n ? num(n.median_k_h, 3) : NA, solar];
  };
  const rows = [...rank, ...rest].map(row);
  if (!rows.length) return none("dynamika pokoi.");
  return table(["Pokój", "Stygnięcie nocą [K/h]", "Zysk słoneczny [K/h na kW]"], rows)
    + `<p class="sub">Zysk liczony z eksportu do sieci to zastępnik (dolne ograniczenie PV).</p>`;
}

function renderDhw(r) {
  if (!r) return none("straty zasobnika CWU (za mało krótkich przerw między cyklami).");
  return `<div class="cwu-tiles">${tile("Straty [kWh/dobę]", num(r.loss_kwh_day), "górne ograniczenie")}`
    + `${tile("Straty [zł/dobę]", num(r.loss_pln_day), "górne ograniczenie")}`
    + `${tile("+1 °C nastawy [zł/dobę]", num(r.per_k_setpoint_pln_day), "przy otoczeniu 20 °C")}`
    + `${tile("Tempo spadku [K/h]", num(r.median_k_h, 3), "górne ograniczenie")}`
    + `${tile("Liczba przerw", r.n_gaps == null ? NA : r.n_gaps)}</div>`
    + `<p class="sub">Wartości to górne ograniczenie: pobór wody wlicza się w spadek temperatury.</p>`;
}

const COND_BLOCKS = [
  { key: "tc", title: "temperatura obiegu", t: "Tc", bands: ["<22", "22-24", ">=24"], head: ["Tc <22", "22–24", "≥24"] },
  { key: "tuo", title: "temperatura zasilania", t: "Tuo", bands: ["<27", "27-32", ">=32"], head: ["Tuo <27", "27–32", "≥32"] },
];

function condBlock(b, v) {
  const title = `<p><strong>${b.title[0].toUpperCase()}${b.title.slice(1)} (${b.t})</strong></p>`;
  const reg = v && v.regression;
  const tuoNote = b.key === "tuo" ? note("Tuo wchodzi też do licznika COP, więc ta zależność jest pozorna — nie wyciągamy z niej wniosku.") : "";
  const grid = v ? gridTable(v.grid, b.bands, b.head) : "";
  if (!reg) return title + none(`krzywa COP(${b.t}) (za mało próbek grzania).`) + tuoNote + grid;
  const wrongSign = b.key === "tc" && reg.per_water_c >= 0;
  const badges = (reg.reliable ? "" : badge(TOO_FEW)) + (wrongSign ? badge("sprzeczne z fizyką, nie używamy") : "");
  let ins = "";
  if (!reg.reliable) ins = note(whyUnreliable(reg));
  else if (b.key === "tc" && !wrongSign) ins = HPC.insight(`Każdy 1 °C niższej Tc to ok. +${nf(-reg.pct_per_water_c, 1)} % COP (do sprawdzenia testem).`);
  const tiles = `<div class="cwu-tiles">${tile("Średni COP", num(reg.mean_cop), `n = ${reg.n}`)}`
    + `${tile(`% COP na 1 °C ${b.t}`, `${num(reg.pct_per_water_c, 1)} %`)}`
    + `${tile("% COP na 1 °C T zewn.", `${num(reg.pct_per_out_c, 1)} %`)}`
    + `${tile("Liczba dób", reg.days)}</div>`;
  return title + (badges ? `<p>${badges}</p>` : "") + ins + tuoNote + tiles + (grid || none("siatka COP (komórki z n < 5 pominięte)."));
}

function renderCond(r) {
  if (!r) return none("COP a temperatura obiegu (za mało próbek grzania).");
  return COND_BLOCKS.map(b => condBlock(b, r[b.key])).join("");
}

function renderFreq(r) {
  if (!r) return none("COP a częstotliwość sprężarki (za mało próbek grzania).");
  const grid = gridTable(r.grid, ["<50", "50-65", ">=65"], ["<50 Hz", "50–65", "≥65"]);
  const reg = r.regression;
  if (!reg) return none("zależność COP od częstotliwości (za mało próbek grzania).") + grid;
  let ins;
  if (!reg.reliable) ins = `<p>${badge(TOO_FEW)}</p>` + note(whyUnreliable(reg));
  else if (reg.per_hz === 0) ins = HPC.insight("Częstotliwość sprężarki nie zmienia COP w tych danych.");
  else ins = HPC.insight(`Przy tej samej temperaturze zewn. każde 10 Hz ${reg.per_hz < 0 ? "mniej" : "więcej"} na sprężarce to ok. `
    + `+${nf(Math.abs(reg.pct_per_hz) * 10, 1)} % COP (zależność z obserwacji, do sprawdzenia testem).`);
  const hz = reg.hz_range ? `zakres ${nf(reg.hz_range[0], 0)}–${nf(reg.hz_range[1], 0)} Hz` : "";
  const tiles = `<div class="cwu-tiles">${tile("Średni COP", num(reg.mean_cop), `n = ${reg.n}`)}`
    + `${tile("% COP na 10 Hz", `${num(reg.pct_per_hz == null ? null : reg.pct_per_hz * 10, 1)} %`, esc(hz))}`
    + `${tile("% COP na 1 °C T zewn.", `${num(reg.pct_per_out_c, 1)} %`)}</div>`;
  return ins + tiles + (grid || none("siatka COP (komórki z n < 5 pominięte)."));
}

function renderTrend(r) {
  if (!r || !(r.weeks || []).length) return none("degradacja COP tydzień do tygodnia (za mało próbek grzania).");
  const rated = r.weeks.filter(w => w.index != null);
  if (!rated.length) return `<p>${badge("za mało danych")}</p>` + note(`Żaden tydzień nie ma jeszcze 5 dób próbek w siatce COP.`);
  const last = r.weeks[r.weeks.length - 1];
  let ins;
  if (last.drop_pct != null && last.drop_pct > r.threshold_pct)
    ins = HPC.insight(`Ostatni tydzień (${last.week}): COP o ${nf(last.drop_pct, 1)} % niższy niż tydzień wcześniej (spadek powyżej progu ${nf(r.threshold_pct, 0)} %).`);
  else if (last.drop_pct != null)
    ins = HPC.insight(`Ostatni tydzień (${last.week}): zmiana COP ${nf(-last.drop_pct, 1)} %, spadek poniżej progu ${nf(r.threshold_pct, 0)} %.`);
  else ins = note(`Ostatni tydzień (${last.week}) bez oceny: za mało dób albo brak poprzedniego tygodnia.`);
  const rows = r.weeks.map(w => [esc(w.week), num(w.index), w.drop_pct == null ? NA : `${nf(w.drop_pct, 1)} %`, w.days,
    w.defrost.episodes, num(w.defrost.kwh), num(w.defrost.cost_pln)]);
  return ins + table(["Tydzień", "Indeks COP", "Spadek", "Doby", "Odszr. [epizody]", "Odszr. [kWh]", "Odszr. [zł]"], rows)
    + note("Indeks 1,00 = typowy COP w tych samych warunkach (T zewn. × T wody). Odszranianie to szacunek (proxy): tryb grzania, sprężarka pracuje, wentylator stoi, T zewn. < 7 °C.");
}

function renderFloor(r) {
  if (!r) return none("trafność modelu podłogi (brak dopasowanego modelu albo za mało cykli).");
  const oos = r.out_of_sample || {}, recent = r.recent || {};
  const pair = m => m ? [num(m.rmse), num(m.persist)] : [NA, NA];
  let ins;
  if (!oos.reliable || !oos.h6) {
    ins = `<p>${badge(TOO_FEW)}</p>` + note(oos.days < MIN_DAYS
      ? `${oos.days} dób spoza dopasowania, potrzeba co najmniej ${MIN_DAYS}.`
      : `${oos.days} dób spoza dopasowania, ale brakuje prognoz 6 h.`);
  } else {
    const better = oos.h6.rmse < oos.h6.persist;
    ins = HPC.insight(`Na ${oos.days} dobach spoza dopasowania model prognozuje na 6 h ${better ? "" : "nie "}lepiej niż „bez zmian” `
      + `(błąd ${nf(oos.h6.rmse)} wobec ${nf(oos.h6.persist)} °C).`);
  }
  const tiles = `<div class="cwu-tiles">${tile("Doby spoza dopasowania", oos.days)}`
    + `${tile("Błąd 6 h modelu [°C]", num(oos.h6 && oos.h6.rmse))}`
    + `${tile("Błąd 6 h „bez zmian” [°C]", num(oos.h6 && oos.h6.persist))}</div>`;
  const horizons = table(["Horyzont", "Spoza dopasowania: model [°C]", "Spoza dopasowania: bez zmian", "Ostatnie 14 dób: model", "Ostatnie 14 dób: bez zmian"],
    [1, 3, 6].map(h => [`${h} h`, ...pair(oos[`h${h}`]), ...pair(recent[`h${h}`])]));
  const weekly = (r.weekly || []).map(w => [`${esc(w.start)} – ${esc(w.end)}`, ...pair(w.h6), w.in_sample ? "w próbie" : "poza próbą"]);
  return ins + tiles + horizons + (weekly.length ? table(["Tydzień (od–do)", "Błąd 6 h modelu [°C]", "Bez zmian [°C]", "Próba"], weekly) : none("podział na tygodnie."));
}

function renderBalance(r) {
  if (!r) return none("punkt równowagi (za mało dób z energią pompy i temperaturą).");
  const ins = r.reliable
    ? HPC.insight(`Ogrzewanie dochodzi od ok. ${nf(r.tb_c, 1)} °C; każdy 1 °C chłodniej to ok. +${nf(r.slope_kwh_k, 1)} kWh/dobę.`)
    : `<p>${badge(TOO_FEW)}</p>` + note(`${r.days} dób: ${r.days_heating} grzewczych, ${r.days_flat} bez grzania — potrzeba co najmniej ${MIN_DAYS} `
      + "dób każdego rodzaju i wyraźnej zależności od temperatury.");
  const tiles = `<div class="cwu-tiles">${tile("Punkt równowagi", r.tb_c == null ? NA : `ok. ${nf(r.tb_c, 1)} °C`)}`
    + `${tile("kWh/dobę na 1 °C", num(r.slope_kwh_k, 1))}`
    + `${tile("Stała część [kWh/dobę]", num(r.base_kwh, 1))}`
    + `${tile("Straty [W/K]", num(r.w_per_k, 0))}</div>`;
  const base = nf(r.hdd_base_c, 0);
  const rows = [["Punkt równowagi", num(r.rmse)], [`Baza ${base} °C (z wyrazem stałym)`, num(r.rmse_base14)], [`Stopniodni ${base} °C`, num(r.rmse_hdd14)]];
  return ins + tiles + table(["Model", "RMSE [kWh/dobę]"], rows)
    + note("Niepewność punktu równowagi jest większa, niż wynika z samego dopasowania.");
}

function renderPv(r) {
  if (!r) return none("potencjał PV (za mało dób z danymi o grzaniu i oddawaniu do sieci).");
  const a = r.surplus || {}, b = r.cheap || {};
  const ins = r.reliable
    ? HPC.insight(`Na ${r.days} dobach grzewczych najwyżej ${nf(a.kwh, 0)} kWh (ok. ${nf(a.pln)} zł) grzania dało się przenieść na nadwyżkę PV, `
      + `a bez PV — ze szczytu popołudniowego na tanią strefę najwyżej ${nf(b.kwh, 0)} kWh (ok. ${nf(b.pln)} zł).`)
    : `<p>${badge(TOO_FEW)}</p>` + note(r.cap_kwh_day == null
      ? "Bez zmierzonej pojemności podłogi (albo COP) wynik nie jest wnioskiem."
      : `${r.days} dób z kompletem danych, potrzeba co najmniej ${MIN_DAYS}.`);
  const tiles = `<div class="cwu-tiles">${tile("Doby grzewcze", r.days)}`
    + `${tile("Na nadwyżkę PV [kWh]", num(a.kwh, 1), "górna granica")}`
    + `${tile("Na tanią strefę [kWh]", num(b.kwh, 1), "górna granica")}</div>`;
  const variants = table(["Wariant", "Do przeniesienia najwyżej [kWh]", "Najwyżej [zł]"],
    [["Na nadwyżkę PV", num(a.kwh, 1), num(a.pln)], ["Ze szczytu popołudniowego na tanią strefę", num(b.kwh, 1), num(b.pln)]]);
  const months = Object.keys(r.months || {}).sort().map(k => { const m = r.months[k];
    return [esc(k), m.days, num(m.surplus_kwh, 1), num(m.surplus_pln), num(m.cheap_kwh, 1), num(m.cheap_pln)]; });
  return ins + tiles + variants
    + (months.length ? table(["Miesiąc", "Doby", "PV [kWh]", "PV [zł]", "Tania [kWh]", "Tania [zł]"], months) : none("miesiące."))
    + note(`To górne granice, warianty się nie sumują. Liczba dób: ${r.days}; próg oddawania do sieci: ${nf(r.min_export_kw, 1)} kW.`);
}

function renderGaps(gaps) {
  const l = gaps || [];
  return l.length ? `<ul>${l.map(g => `<li>${esc(g)}</li>`).join("")}</ul>` : `<p class="sub">Brak uwag.</p>`;
}

window.HPC_ANALIZY = { renderCop, renderCond, renderFreq, renderTrend, renderCycling, renderRooms, renderFloor, renderBalance, renderPv, renderDhw, renderGaps };

const $ = id => document.getElementById(id);
function render(payload) {
  const r = payload.report;
  $("an-meta").textContent = r
    ? `Raport z ${r.created}${payload.running ? " · Liczenie w toku…" : ""}${payload.error ? ` · błąd: ${payload.error}` : ""}`
    : (payload.running ? "Liczenie w toku…" : "Brak raportu — kliknij „Przelicz raport”.");
  $("an-refresh").disabled = !!payload.running;
  const rep = r || {};
  HPC.put("an-cop", renderCop(rep.cop_curve));
  HPC.put("an-cond", renderCond(rep.cop_curve_cond));
  HPC.put("an-freq", renderFreq(rep.cop_freq));
  HPC.put("an-trend", renderTrend(rep.cop_trend));
  HPC.put("an-cycling", renderCycling(rep.cycling));
  HPC.put("an-rooms", renderRooms(rep.rooms, rep.room_names));
  HPC.put("an-floor", renderFloor(rep.floor_fit));
  HPC.put("an-balance", renderBalance(rep.balance));
  HPC.put("an-pv", renderPv(rep.pv_shift));
  HPC.put("an-dhw", renderDhw(rep.dhw_loss));
  HPC.put("an-gaps", renderGaps(rep.data_gaps));
}
let timer = null;
const poll = () => { if (timer) return; timer = setInterval(async () => { await load(false); }, 5000); };
async function load(refresh) {
  try {
    const p = await HPC.getJSON(`/api/report${refresh ? "?refresh=1" : ""}`);
    render(p);
    if (p.running) poll(); else if (timer) { clearInterval(timer); timer = null; }
  } catch (e) { $("an-meta").textContent = "Nie udało się pobrać raportu."; }
}
$("an-refresh")?.addEventListener("click", () => load(true));
load(false);
})();
