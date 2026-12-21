// Kafel „Błędy pompy” na pulpicie: aktywne kody z encji integracji (GET /api/pump_errors). Tylko odczyt.
(() => {
const body = document.getElementById("errors-body");
const tile = document.getElementById("errors-tile");
if (!body || !tile) return;

function setShort(text) { HPC.text("errors-short", text); }

// Dane z encji wstawiane wyłącznie przez textContent (bez innerHTML).
function render(d) {
  if (!d.available) {
    setShort("brak danych");
    body.textContent = "Brak danych z pompy.";
    return;
  }
  if (!d.codes.length) {
    setShort("brak");
    body.textContent = "Brak aktywnych błędów.";
    return;
  }
  setShort(d.codes.map(c => c.code).join(", "));
  const list = document.createElement("ul");
  for (const c of d.codes) {
    const li = document.createElement("li");
    li.textContent = `${c.code} — ${c.text}`;
    list.appendChild(li);
  }
  body.replaceChildren(list);
}

async function load() {
  try {
    render(await HPC.getJSON("/api/pump_errors"));
  }
  catch (e) {
    console.error(e);
    setShort("błąd wczytywania");
    body.textContent = "Błąd wczytywania.";
  }
}

load();
})();
