// Kafel „Ogon grzania” na pulpicie: stan odcinania końcówki cyklu, odliczanie i liczniki odcięć (GET /api/tail_cut).
(() => {
const body = document.getElementById("tail-cut-body");
const badge = document.getElementById("tail-cut-badge");
const summary = document.getElementById("tail-cut-summary");
if (!body || !badge || !summary) return;
const esc = HPC.esc;
let current = null, loadedAt = 0, shown = "";
const BADGE = { off: "", blocked: "warn", holding: "warn", test: "warn", pause: "", watching: "ok" };

function hm(iso) { return iso.slice(11, 16); }
function dm(iso) { return `${iso.slice(8, 10)}.${iso.slice(5, 7)} ${iso.slice(11, 16)}`; }

function stateLine(d) {
  if (d.status === "off") return "Wyłączone — pompa sama kończy cykl.";
  if (d.status === "blocked") return "Główny wyłącznik „Sterowanie aktywne (Heiko)” jest wyłączony — ogon nie jest odcinany.";
  if (d.status === "test") return "Trwa test zapisujący do pompy — ogon nie jest odcinany do jego końca.";
  if (d.status === "holding") return `Trzymam CWU${d.last_cut ? " od " + esc(hm(d.last_cut)) : ""}, powrót do Auto po ${esc(d.hold_min)} min.`;
  if (d.status === "pause") return d.pause_until ? `Przerwa do ${esc(hm(d.pause_until))}.` : "Przerwa po odcięciu.";
  if (d.missing && d.missing.length) return `Brak odczytu: ${esc(d.missing.join(", "))} — ogon nie jest odcinany.`;
  if (d.cut_in_s != null) return countdown(d);
  return d.tail_minutes != null ? "Odliczanie wstrzymane: brak świeżego odczytu z pompy lub czujników." : "Czekam na ogon.";
}

function countdown(d) {
  const passed = (Date.now() - loadedAt) / 1000;
  const left = Math.ceil((d.cut_in_s - passed) / 60);
  const head = left > 0
    ? `Do odcięcia zostało <strong>${esc(left)} min</strong> (ok. ${esc(hm(d.cut_eta))}) — trwa ${esc(Math.max(0, d.delay_min - left))} z ${esc(d.delay_min)} min.`
    : "Odcięcie w najbliższej minucie.";
  return `${head} Tylko jeśli pompa nadal grzeje, a pokoje są powyżej progu.`;
}

// Przepisanie tylko przy zmianie: pole ma aria-live, czytnik nie powinien powtarzać tego samego.
function showState() {
  const html = stateLine(current);
  if (html !== shown) summary.innerHTML = shown = html;
}

const setShort = text => HPC.text("tail-cut-short", text);

// 1 odcięcie, 2–4 odcięcia, 5+ odcięć (z wyjątkiem 12–14).
function cutsText(n) {
  const few = n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14);
  return `${n} ${n === 1 ? "odcięcie" : few ? "odcięcia" : "odcięć"} w 7 dni`;
}

function render(d) {
  badge.textContent = d.status_label;
  badge.className = "badge" + (BADGE[d.status] ? " " + BADGE[d.status] : "");
  const last = d.last_cut ? dm(d.last_cut) : "brak";
  setShort(cutsText(d.cuts_7d));
  current = d;
  loadedAt = Date.now();
  showState();
  body.innerHTML = `<table class="day-table"><thead><tr><th></th><th>Odcięcia</th></tr></thead>
    <tbody><tr><th scope="row">Dziś</th><td>${esc(d.cuts_today)}</td></tr>
    <tr><th scope="row">7 dni</th><td>${esc(d.cuts_7d)}</td></tr>
    <tr><th scope="row">Łącznie</th><td>${esc(d.cuts_total)}</td></tr></tbody></table>
    <p class="sub">Ostatnie odcięcie: ${esc(last)}</p>`;
}

async function load() {
  try { render(await HPC.getJSON("/api/tail_cut")); }
  catch (e) {
    console.error(e);
    current = null;
    shown = "";
    badge.textContent = "błąd";
    badge.className = "badge warn";
    setShort("");
    summary.textContent = "Nie udało się wczytać stanu ogona grzania.";
    body.innerHTML = "";
  }
}
load();
setInterval(() => { if (!document.hidden) load(); }, 60000);
// Nie liczymy z danych starszych niż 90 s (ukryta karta); po powrocie od razu pobieramy świeże.
setInterval(() => { if (!document.hidden && current && Date.now() - loadedAt < 90000) showState(); }, 15000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
})();
