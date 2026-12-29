// Strona „Wnioski”: pytanie, odpowiedź i pewność na wierzchu, dowód pod „Dlaczego?”, całość pod linkiem.
// Dane w całości z GET /api/findings — tu tylko układ, żadnych obliczeń.
(() => {
const esc = HPC.esc;
const LEVEL = { measured: "zmierzone", likely: "dość pewne", unknown: "nie wiadomo" };
const VERDICT = { tak: "Tak", nie: "Nie", "nie wiadomo": "Nie wiadomo" };
const LINK_LABEL = { "/advisor": "Otwórz Doradcę →", "/tests": "Otwórz Testy →" };

const href = link => esc(HPC.base + link);
const day = iso => `${iso.slice(8, 10)}.${iso.slice(5, 7)}`;
const level = l => LEVEL[l] ? `<span class="w-level w-${esc(l)}">${LEVEL[l]}</span>` : "";
const more = (link, label = "Pełna analiza →") => `<a class="w-more" href="${href(link)}">${esc(label)}</a>`;

// Werdykt „nie wiadomo” sam mówi o pewności — bez drugiego znacznika z tym samym słowem.
const renderRow = r => `<li><span class="w-name">${esc(r.label)}</span>`
  + `<strong class="w-verdict">${esc(VERDICT[r.verdict] || r.verdict)}</strong>`
  + (r.verdict === "nie wiadomo" ? "" : level(r.level)) + `</li>`;

const renderReason = r => `<div class="w-reason"><h3>${esc(r.label)}</h3><p>${esc(r.answer)}</p>`
  + (r.caveat ? `<p class="w-caveat">${esc(r.caveat)}</p>` : "") + more(r.link) + `</div>`;

function renderProof(f) {
  const rows = f.rows || [], facts = f.facts || [];
  if (!rows.length && !facts.length && !f.caveat) return "";
  const list = facts.length
    ? `<dl class="w-facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>` : "";
  return `<details class="fold w-why" data-id="${esc(f.id)}"><summary>Dlaczego?</summary><div class="fold-body">`
    + rows.map(renderReason).join("") + list
    + (f.caveat ? `<p class="w-caveat">${esc(f.caveat)}</p>` : "")
    + (f.as_of ? `<p class="w-caveat">Dane z ${day(f.as_of)}</p>` : "")
    + `</div></details>`;
}

function renderFinding(f) {
  const rows = f.rows || [];
  return `<article class="finding" id="w-${esc(f.id)}">`
    + `<header><h2>${esc(f.question)}</h2>${level(f.level)}</header>`
    + (rows.length ? `<ul class="w-rows">${rows.map(renderRow).join("")}</ul>` : `<p class="w-answer">${esc(f.answer)}</p>`)
    + (f.action ? `<p class="w-action"><strong>Co zrobić:</strong> ${esc(f.action)}</p>` : "")
    + renderProof(f)
    // „Co się opłaca” ma linki przy każdym wierszu pod „Dlaczego?”
    + (rows.length || !f.link ? "" : more(f.link, f.id === "decision" ? LINK_LABEL[f.link] : undefined))
    + `</article>`;
}

const render = d => (d.findings || []).length
  ? d.findings.map(renderFinding).join("")
  : `<p class="notice-inline">Brak wniosków — dane jeszcze się zbierają.</p>`;

window.HPC_WNIOSKI = { render, renderFinding, renderRow };

async function load() {
  const list = document.getElementById("w-list");
  if (!list) return;
  try {
    const d = await HPC.getJSON("/api/findings");
    list.innerHTML = render(d);
    HPC.put("w-meta", d.generated ? `Stan na ${day(d.generated)}, ${esc(d.generated.slice(11, 16))}.` : "");
  } catch (e) {
    console.error(e);
    list.innerHTML = `<p class="notice-inline">Nie udało się wczytać wniosków. Odśwież stronę; jeśli to nie pomoże, sprawdź dziennik add-onu.</p>`;
    HPC.put("w-meta", "");
  }
}

load();
})();
