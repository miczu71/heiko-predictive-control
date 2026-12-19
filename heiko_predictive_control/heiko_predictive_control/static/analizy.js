// Zakładka „Analizy”: GET /api/report → sekcje A–D (COP, taktowanie, pokoje, CWU) i luki danych. Tylko odczyt.
(() => {
const esc = HPC.esc, nf = HPC.nf;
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

function renderCop(r) {
  const reg = r && r.regression;
  if (!reg) {
    const g = (r && r.grid) || {};
    const gr = byTemp(g).map(k => [`${esc(cls(k))} °C`, ...["<35", "35-45", ">=45"].map(b => { const c = g[k][b]; return c ? `${nf(c.mean)} (${c.n})` : NA; })]);
    return none("krzywa COP (za mało próbek grzania z pracującą sprężarką).") + (gr.length ? table(["T zewn.", "T wody <35", "35–45", "≥45"], gr) : "");
  }
  const water = reg.reliable_water;
  const ins = water
    ? `COP zmienia się o ${num(reg.pct_per_out_c, 1)} % na 1 °C T zewn. i o ${num(reg.pct_per_water_c, 1)} % na 1 °C T wody.`
    : `T wody nie tłumaczy COP w tych danych; COP zmienia się o ${num(reg.pct_per_out_c, 1)} % na 1 °C T zewn.`;
  const badge = water ? "" : `<span class="badge kind-eksperyment">nieistotne statystycznie</span>`;
  const rng = a => a ? `${num(a[0], 1)} do ${num(a[1], 1)} °C` : NA;
  const tiles = `<div class="cwu-tiles">${tile("Średni COP", num(reg.mean_cop), `n = ${reg.n}`)}`
    + `${tile("% COP na 1 °C T zewn.", `${num(reg.pct_per_out_c, 1)} %`, `zakres ${esc(rng(reg.out_range))}`)}`
    + `${tile("% COP na 1 °C T wody", `${num(reg.pct_per_water_c, 1)} %`, `${badge} zakres ${esc(rng(reg.water_range))}`)}</div>`;
  const bands = ["<35", "35-45", ">=45"];
  const grid = (r && r.grid) || {};
  const rows = byTemp(grid).map(k => [`${esc(cls(k))} °C`, ...bands.map(b => { const c = grid[k][b]; return c ? `${nf(c.mean)} (${c.n})` : NA; })]);
  return HPC.insight(ins) + tiles + (rows.length ? table(["T zewn.", "T wody <35", "35–45", "≥45"], rows) : none("siatka COP (komórki z n < 5 pominięte)."));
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

function renderRooms(r) {
  if (!r) return none("dynamika pokoi (za mało nocnych próbek przy bezczynnej pompie).");
  const rank = r.rank_cooling || [];
  const rest = Object.keys(r).filter(k => k !== "rank_cooling" && !rank.includes(k));
  const row = k => {
    const v = r[k] || {}, n = v.night, s = v.solar;
    const name = String(k).split(".").pop();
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
    + `${tile("+1 °C nastawy [zł/dobę]", num(r.per_k_setpoint_pln_day))}`
    + `${tile("Tempo spadku [K/h]", num(r.median_k_h, 3), "górne ograniczenie")}`
    + `${tile("Liczba przerw", r.n_gaps == null ? NA : r.n_gaps)}</div>`
    + `<p class="sub">Wartości to górne ograniczenie: pobór wody wlicza się w spadek temperatury.</p>`
    + `<p class="sub">Anomalia doby: powiadomienie raz na dobę, gdy zużycie jest o ponad 30 % powyżej modelu kWh/HDD.</p>`;
}

function renderGaps(gaps) {
  const l = gaps || [];
  return l.length ? `<ul>${l.map(g => `<li>${esc(g)}</li>`).join("")}</ul>` : `<p class="sub">Brak uwag.</p>`;
}

window.HPC_ANALIZY = { renderCop, renderCycling, renderRooms, renderDhw, renderGaps };

const $ = id => document.getElementById(id);
function render(payload) {
  const r = payload.report;
  $("an-meta").textContent = r
    ? `Raport z ${r.created}${payload.running ? " · Liczenie w toku…" : ""}${payload.error ? ` · błąd: ${payload.error}` : ""}`
    : (payload.running ? "Liczenie w toku…" : "Brak raportu — kliknij „Przelicz raport”.");
  const rep = r || {};
  HPC.put("an-cop", renderCop(rep.cop_curve));
  HPC.put("an-cycling", renderCycling(rep.cycling));
  HPC.put("an-rooms", renderRooms(rep.rooms));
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
