# H4b — kafel „Sezon” na Pulpicie

Część roadmapy `ROADMAP_post_0_30.md`. Tylko odczyt, zero zapisów do pompy.

**Gałąź:** `wt/h4` (worktree). `wt land` dopiero po wydaniu 0.31.0.

## Zachowanie
- Sezon: 15.10 – 15.04 włącznie (doby lokalne). Poza sezonem kafel ukryty.
- „Od 15.10”: kWh i zł z `costs.build(start, dziś)` (te same liczby co `GET /api/costs`), z rozbiciem na podłogówkę,
  ciepłą wodę i klimę poddasza.
- Prognoza do 15.04 (szacunek): kWh/HDD = Σ kWh / Σ HDD z pełnych dób 15.10 … wczoraj; reszta = kWh/HDD × HDD dni
  dziś … 15.04 wziętych z tych samych dat zimy rok wcześniej. Koszt = koszt do wczoraj + reszta × średnia cena kWh.
  Temp. zewn. z LTS tego samego czujnika w obu zimach (`heiko_bootstrap_outdoor_entity`, pusty = `outdoor_temp_entity`).
- Porównanie z rokiem wcześniej: tylko pompa, z licznika `pump_energy_entity` (LTS) w obu sezonach, 15.10 … wczoraj:
  kWh i kWh/HDD. Bez zł (inne ceny). Klima poddasza nie ma historii z zeszłej zimy.
- Bez kwoty-celu.

## Wykonawca (`sonnet-worker`)
**Pliki:** `heiko_predictive_control/heiko_predictive_control/season.py` (nowy), `.../web.py`,
`.../templates/dashboard.html`, `.../static/season.js` (nowy), `.../static/app.css` (tylko gdy istniejące klasy nie
wystarczą), `heiko_predictive_control/tests/test_season.py` (nowy), `.../tests/test_web.py`.

**Zmiana:**
1. `season.py`: `build(conn, settings, now, today_fn=None, get_statistics=ha_client.get_statistics) -> dict`.
   - `now` świadome strefy; strefa z ustawień (`day_summary._tz`). Sezon trwa, gdy dziś ∈ [15.10 roku Y, 15.04 roku Y+1].
     Poza sezonem: `{"active": False}`, bez czytania bazy i LTS.
   - `costs.build(conn, settings, start, today, now, "day", today_fn=today_fn)`: `totals` → sumy od 15.10,
     `buckets` (doby) → kWh i zł na dobę do prognozy.
   - LTS jednym wywołaniem `get_statistics([outdoor, energy], start_iso, end_iso, period="day")` od 15.10.(Y−1) do
     dziś. Wiersz: `start` w ms UTC → doba lokalna; `mean` (temp.), `change` (kWh). HDD doby =
     `max(0, floor_learn.HEATING_MAX_OUTDOOR_C - mean)`.
   - Prognoza: w kWh/HDD liczą się tylko pełne doby (< dziś), które mają i temperaturę, i kWh > 0 z kosztów
     (doba bez rekordów to dziura, nie zero). Wymagane ≥ 14 takich dób i Σ HDD > 0. Dni dziś … 15.04.(Y+1) mapowane
     na datę rok wcześniej (29.02 → 28.02); wymagane pokrycie temperaturą ≥ 90% tych dni, braki uzupełnione średnim
     HDD pozostałych. Wynik: `kwh_total = kWh(start…wczoraj) + rate * HDD_reszty`, `pln_total` analogicznie ze średnią
     ceną `Σ zł / Σ kWh` z dób start…wczoraj. „Σ kWh” we wzorze na stawkę obejmuje tylko doby z parą, a „do wczoraj”
     wszystkie doby.
   - Porównanie: doby start … wczoraj i te same daty rok wcześniej; liczone tylko pary, w których obie doby mają
     `change` ≥ 0 i temperaturę. `{"days", "kwh", "prev_kwh", "kwh_hdd", "prev_kwh_hdd"}`; `None`, gdy < 14 par.
   - Zwraca: `{"active": True, "from", "to", "today", "totals": {floor,dhw,ac,total: {kwh,pln}}, "oldest":
     {floor,dhw,ac}, "forecast": {"kwh_total","pln_total","kwh_hdd","days_used"} | None, "forecast_reason": str | None,
     "compare": … | None}`. `oldest` z `coverage` kosztów.
   - LTS niedostępne (`None`) albo puste `pump_energy_entity`: sumy zostają, `forecast`/`compare` = None z powodem
     po polsku.
2. `web.py`: `GET /api/season` (wzorzec jak `/api/costs`, `today_fn` z `day_summary.build_today` i `day_summary.CACHE`).
   Wynik w pamięci procesu przez 1 h na klucz (data lokalna) — żeby każde wejście na Pulpit nie otwierało WebSocketu;
   nie zapamiętywać wyniku z nieudanym LTS. Cache w obrębie `create_app` (testy nie dzielą stanu).
3. `dashboard.html`: sekcja `id="season-tile"` `class="day-tile"` z `hidden`, pod kaflem „Doba”, ten sam układ
   `details.day-fold`; w `summary` nagłówek „Sezon grzewczy”, w środku `id="season-body"`. Skrypt `season.js?v={{ version }}`.
4. `season.js` (wzorzec `day.js`, `HPC.getJSON`, `HPC.nf`, `HPC.esc`): `active` false → kafel zostaje ukryty.
   Tabela: wiersze Podłoga / Ciepła woda / Klimatyzacja / Razem (kWh, zł) od 15.10; akapit „Szacunek do 15.04:
   ok. X kWh, Y zł” z dopiskiem, że to szacunek na podstawie pogody z zeszłej zimy; akapit porównania pompy z rokiem
   wcześniej (kWh i kWh na stopniodzień); przy braku prognozy powód. Liczby całkowite dla kWh i zł w szacunku.
5. Testy najpierw (czerwone, potem kod). `test_season.py`: poza sezonem (LTS nie wołane); sumy równe `costs.build` dla
   tego samego zakresu; prognoza na ręcznie policzonym przykładzie; doba bez rekordów nie zaniża kWh/HDD; < 14 dób →
   `forecast` None z powodem; LTS None → sumy są; porównanie liczy tylko pary; rok przestępny (29.02) nie wywala.
   `test_web.py`: `/api/season` 200 i cache (drugi GET nie woła LTS).

**Test:** `cd <WORKTREE>/heiko_predictive_control && PYTHONPATH=. <VENV>/bin/pytest tests/test_season.py tests/test_web.py tests/test_costs.py tests/test_no_pump_writes.py -q --basetemp=/dev/shm/h4b`

**DONE:** wymienione pliki testów zielone; `/api/season` zwraca opisany kształt; kafel ukryty poza sezonem.

**NIE RÓB:** wersji, `CHANGELOG.md`, `config.yaml`, `costs.py`, commitów, pushy.
