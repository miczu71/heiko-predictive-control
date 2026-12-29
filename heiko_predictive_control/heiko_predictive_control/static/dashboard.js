// Pulpit 0.2.0: hotspoty modelu domu (akordeon kart szczegółów) + odświeżanie
// wartości na żywo z /api/live co minutę.
const cards = Array.from(document.querySelectorAll(".detail[data-card]"));
const hotspots = Array.from(document.querySelectorAll(".house .hotspot[data-card]"));
const fmtT = (v) => (v == null ? "—" : `${Number(v).toFixed(1).replace(".", ",")}°C`);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function openCard(key, source) {
  let shown = null;
  for (const card of cards) {
    const match = card.dataset.card === key;
    card.hidden = !match;
    if (match) shown = card;
  }
  for (const h of hotspots) {
    const active = source ? h === source : h.dataset.card === key && h.classList.contains("equip");
    h.classList.toggle("active", active);
    if (h.hasAttribute("role")) h.setAttribute("aria-expanded", String(active));
  }
  // Na telefonie karta jest pod wysokim modelem — przewiń do niej, jeśli jej nie widać.
  if (shown && source) {
    const r = shown.getBoundingClientRect();
    if (r.top > window.innerHeight || r.bottom < 0) {
      shown.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }
}

for (const h of hotspots) {
  h.addEventListener("click", () => openCard(h.dataset.card, h));
  h.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      openCard(h.dataset.card, h);
    }
  });
}

function getPath(obj, path) {
  return path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);
}

async function refreshLive() {
  let data;
  try {
    data = await HPC.getJSON("/api/live");
  } catch (e) {
    return; // chwilowy brak HA — zostają ostatnie wartości
  }
  for (const el of document.querySelectorAll("[data-live]")) {
    const v = getPath(data, el.dataset.live);
    if (v !== undefined && v !== null) el.textContent = v;
  }
  for (const el of document.querySelectorAll("[data-tclass]")) {
    const room = data.rooms[el.dataset.tclass];
    if (!room) continue;
    el.classList.remove("t-cold", "t-cool", "t-ok", "t-warm", "t-none");
    el.classList.add(room.cls);
  }
  for (const el of document.querySelectorAll("[data-on]")) {
    const eq = data.equipment[el.dataset.on];
    if (eq) el.classList.toggle("is-on", eq.on);
  }
  const tariff = document.getElementById("tariff-label");
  if (tariff) tariff.classList.toggle("peak", data.tariff.peak === true);
  document.dispatchEvent(new CustomEvent("hpc:live", { detail: data }));
}

// ── Pętla A: udział w szczycie, model podłogówki, bezpiecznik ──

function renderKpi(data) {
  const k = data.kpi, b = data.kpi_baseline;
  const pct = (v) => (v == null ? "—" : `${(v * 100).toFixed(1).replace(".", ",")}%`);
  const label = document.getElementById("kpi-title");
  if (label) label.textContent = `Udział energii w szczycie popołudniowym${data.peak_price == null ? "" : ` (stawka ${data.peak_price.toFixed(2).replace(".", ",")} zł/kWh)`} — zmierzony`;
  if (!b) {
    return `<p class="note">Baza z zimy jest jeszcze liczona (pierwsze uruchomienie, kilka minut).</p>`;
  }
  const base = `Szczyt = tylko popołudniowy (dni robocze 16–21), liczony z poboru z sieci; baza z zimy ma to samo okno. Zima sprzed sterowania: ${pct(b.overall)} energii w szczycie popołudniowym (${b.hours} h danych, ${esc(b.at.slice(0, 10))}).`;
  if (!k) {
    return `<p>Za mało energii w ostatnich 7 dniach (poza sezonem grzewczym) — KPI pojawi się, gdy pompa zacznie grzać.</p>
      <p class="note">${base}</p>`;
  }
  const delta = k.delta_pp == null ? "—" : `${k.delta_pp > 0 ? "+" : ""}${k.delta_pp.toFixed(1).replace(".", ",")} p.p.`;
  return `<dl class="kv">
    <dt>Ostatnie 7 dni</dt><dd>${pct(k.share)} <small>(${k.kwh.toFixed(1).replace(".", ",")} kWh)</small></dd>
    <dt>Zima przy tej samej pogodzie</dt><dd>${pct(k.baseline_share)}</dd>
    <dt>Przesunięcie poza szczyt popołudniowy</dt><dd>${delta}</dd></dl>
    <p class="note">${base} Energia łącznie z CWU po obu stronach porównania; święta liczone jak dni robocze.</p>`;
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

async function refreshPlan() {
  const set = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
  let data;
  try {
    data = await HPC.getJSON("/api/plan");
  } catch (e) {
    set("heiko-kpi", "Błąd wczytywania danych.");
    set("heiko-model", "Błąd wczytywania danych.");
    return;
  }
  set("heiko-model", renderModel(data));
  set("heiko-kpi", renderKpi(data));
  const plan = data.plan;
  const nodata = document.getElementById("hp-nodata");
  if (nodata) nodata.hidden = !!plan;
  const fuse = document.getElementById("hp-fuse");
  if (fuse) {
    const active = !!(plan && plan.fuse_active);
    fuse.hidden = !active;
    fuse.textContent = active ? `Bezpiecznik: ${plan.min_room_name} ma ${fmtT(plan.min_room_c)} — poniżej minimum.` : "";
  }
}

openCard("loop_heiko", null);
refreshPlan();
setInterval(() => { refreshLive(); refreshPlan(); }, 60_000);
