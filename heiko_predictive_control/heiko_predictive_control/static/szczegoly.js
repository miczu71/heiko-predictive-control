// Strona „Szczegóły”: sekcje przełączane hashem (bez przeładowania, działa „wstecz”) i opis modelu podłogówki.
(() => {
const esc = HPC.esc;
const panes = [...document.querySelectorAll(".subpane")];
const links = [...document.querySelectorAll(".subnav a[data-section]")];
const RANGED = ["dom", "poddasze", "model"];                   // sekcje z wykresami zależnymi od zakresu 24 h / 7 / 30 dni

function showSection(hash) {
  const pane = panes.find(p => p.dataset.pane === hash) || panes.find(p => p.dataset.pane === "dom");
  if (!pane) return;
  const name = pane.dataset.pane;
  panes.forEach(p => { p.hidden = p !== pane; });
  links.forEach(a => { if (a.dataset.section === name) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
  const range = document.querySelector(".range-switch");
  if (range) range.hidden = !RANGED.includes(name);
  // Wykresy uPlot w ukrytej sekcji miałyby zerową szerokość — statistics.js rysuje je po tym zdarzeniu.
  document.dispatchEvent?.(new CustomEvent("hpc:section", { detail: name }));
}

function renderModel(data) {
  const m = data.model, boot = data.bootstrap, refit = data.refit;
  const num = (v, d = 2) => (v == null ? "—" : Number(v).toFixed(d).replace(".", ","));
  const bootTxt = boot ? `${boot.ok ? "udany" : "nieudany"} — ${esc(boot.reason)}` : "jeszcze nie próbowany";
  const refitTxt = refit ? `${esc(refit.at.slice(0, 16).replace("T", " "))}: ${esc(refit.reason)}` : "jeszcze nie było";
  return `<dl class="kv">
    <dt>Źródło parametrów</dt><dd>${esc(m.source)}${m.fitted_at ? ` (${esc(m.fitted_at.slice(0, 10))})` : ""}</dd>
    <dt>Stała czasowa wylewki τ</dt><dd>${num(m.tau_h, 1)} h</dd>
    <dt>Strata cieplna c</dt><dd>${num(m.c, 3)} /h</dd>
    <dt>Zysk g</dt><dd>${num(m.g, 3)} °C/h na kW</dd>
    <dt>Moc grzania e</dt><dd>${num(m.e, 2)} kW/K</dd>
    <dt>Błąd prognozy 6 h (dopasowanie)</dt><dd>${m.rmse_c == null ? "—" : num(m.rmse_c) + " °C"} <small>(bez modelu: ${num(m.persist_c)})</small></dd>
    <dt>Błąd 1 kroku na żywo (24 h)</dt><dd>${data.live_rmse_c == null ? "—" : num(data.live_rmse_c, 3) + " °C"} <small>(${data.live_samples} prób; 15 minut; to nie jest dowód trafności prognozy)</small></dd>
    <dt>${HPC.term("bezwladnosc", "Bezwładność domu")} (c, τ)</dt><dd>${m.identified ? "zidentyfikowana z wymuszenia" : "niezidentyfikowana"}</dd>
    ${refit && refit.excitation ? `<dt>Wymuszenie (14 dni)</dt><dd>${refit.excitation.transitions} przejść, śr. spadek ${num(refit.excitation.mean_drop_c, 1)} °C${refit.excitation.sufficient ? "" : " <small>(za mało)</small>"}</dd>` : ""}
    <dt>Bootstrap z zimy</dt><dd>${bootTxt}</dd>
    <dt>Ostatnie dobowe dopasowanie</dt><dd>${refitTxt}</dd>
  </dl>`;
}

async function loadModel() {
  try { HPC.put("heiko-model", renderModel(await HPC.getJSON("/api/plan"))); }
  catch (e) { HPC.put("heiko-model", "Błąd wczytywania danych."); }
}

// Ciepła woda ma własną stronę /cwu; stare linki #cwu przekierowują tam.
if (location.hash === "#cwu") location.replace(`${window.APP_BASE}/cwu`);
window.addEventListener("hashchange", () => showSection(location.hash.slice(1)));
showSection(location.hash.slice(1));
loadModel();
setInterval(loadModel, 60_000);
})();
