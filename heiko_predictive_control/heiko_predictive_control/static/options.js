const form = document.getElementById("options-form");
const status = document.getElementById("save-status");
let clearStatus;

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const data = new FormData(form);
  const payload = {};
  for (const [key, value] of data.entries()) {
    payload[key] = value;
  }
  // Checkboxy nieodhaczone nie trafiają do FormData — dopisujemy jawnie false.
  for (const cb of form.querySelectorAll('input[type=checkbox]:not([data-room])')) {
    if (!(cb.name in payload)) payload[cb.name] = false;
    else payload[cb.name] = true;
  }
  // Pokoje liczone do minimum komfortu: wszystkie zaznaczone (albo żaden) = pusta lista = wszystkie strefy.
  const rooms = [...form.querySelectorAll('input[data-room]')];
  const picked = rooms.filter(cb => cb.checked).map(cb => cb.dataset.room);
  if (rooms.length) payload.comfort_min_entities = picked.length === rooms.length ? "" : picked.join(",");
  // Pola liczbowe jako number, nie string.
  for (const input of form.querySelectorAll('input[type=number]')) {
    if (!(input.name in payload)) continue;
    if (payload[input.name] === "") payload[input.name] = null;   // puste pole = powrót do domyślnej
    else payload[input.name] = parseFloat(payload[input.name]);
  }
  clearTimeout(clearStatus);   // czyszczenie po poprzednim sukcesie nie może zjeść komunikatu błędu
  status.textContent = "Zapisywanie…";
  try {
    await HPC.postJSON("/api/settings", payload);
    status.textContent = "Zapisano.";
    clearStatus = setTimeout(() => { status.textContent = ""; }, 3000);
  } catch (e) {
    status.textContent = e.errors ? `Błąd zapisu: ${e.errors.join("; ")}` : "Błąd zapisu.";
  }
});
