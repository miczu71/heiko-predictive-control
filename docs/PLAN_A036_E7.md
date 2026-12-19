# PLAN A036 E7 — UI analiz E–I i kosmetyka 0.35.0 (add-on 0.36.0)

Źródło prawdy: `ROADMAP_analizy_0_36.md`. Tylko odczyt: bez wydań, push, restartu HA i zapisów do pompy
(test `slot12_ab` id 16 na żywo). Wersji nie ruszać; dopisać do CHANGELOG `[0.36.0] unreleased`.

## 1. `static/analizy.js` + `templates/analizy.html`
Istniejący styl (`tile`, `table`, `HPC.insight`, `none`, klasa `badge kind-eksperyment`); bez nowych bibliotek
i bez nowych wzorców wizualnych. Wszystkie teksty po polsku, przez `esc` tam, gdzie pochodzą z danych.
- Nagłówek `h2`: „Analizy”. Litery „A.”–„D.” w `h3` usunąć. Kolejność sekcji (id kontenera):
  „COP” (`an-cop`), „COP a temperatura obiegu” (`an-cond`), „COP a częstotliwość sprężarki” (`an-freq`),
  „Taktowanie podłogówki” (`an-cycling`), „Pokoje” (`an-rooms`), „Trafność modelu podłogi” (`an-floor`),
  „Punkt równowagi budynku” (`an-balance`), „PV i tania taryfa” (`an-pv`), „Ciepła woda” (`an-dhw`),
  „Czego jeszcze brakuje” (`an-gaps`).
- Nowe funkcje w `window.HPC_ANALIZY`: `renderCond`, `renderFreq`, `renderFloor`, `renderBalance`, `renderPv`.
  Brak klucza w raporcie (też stary raport z cache) → `none(...)`. Dokładne kształty danych: `analysis.py`
  (`cop_curve_cond`, `cop_freq`, `floor_fit`, `balance_point`, `pv_shift`) — czytać, nie zgadywać.
  Każda sekcja: jedno zdanie wniosku (`HPC.insight`), kafle, tabela. Gdy `reliable` fałszywe — badge
  „za mało danych na wniosek” i **bez** zdania z wnioskiem (zamiast niego zdanie, ilu dób/ czego brakuje).
  - Cond: dwa bloki (Tc: „temperatura obiegu”, Tuo: „temperatura zasilania”), `gridTable` z parametrem pasm
    (Tc `<22`, `22-24`, `>=24`; Tuo `<27`, `27-32`, `>=32`; A zostaje `<35`, `35-45`, `>=45`) i nagłówkiem
    zależnym od bloku. Tc z `per_water_c >= 0` → badge „sprzeczne z fizyką, nie używamy”, bez wniosku.
    Tuo zawsze z dopiskiem, że Tuo wchodzi też do licznika COP (zależność pozorna), bez wniosku.
  - Freq: kafle średni COP, % COP na 10 Hz (`pct_per_hz`·10), % COP na 1 °C T zewn.; zakres Hz; siatka
    `<50`, `50-65`, `>=65`.
  - Floor: tabela horyzont 1/3/6 h × (model, „bez zmian”) dla `out_of_sample` i `recent` (RMSE °C); druga
    tabela tygodnie (`weekly`): od–do, błąd 6 h modelu, „bez zmian”, „w próbie”/„poza próbą”. Wniosek jak w
    `ideas()`: tylko `out_of_sample.reliable`; model lepszy/nie lepszy niż „bez zmian” na 6 h.
  - Balance: kafle punkt równowagi „ok. X °C”, kWh/dobę na 1 °C, stała część kWh/dobę, W/K (None → „—”);
    tabela RMSE: punkt równowagi / baza 14 °C (z wyrazem stałym) / stopniodni 14 °C. **Nie pokazywać
    `tb_range`**; dopisek: niepewność punktu równowagi jest większa, niż wynika z samego dopasowania.
  - Pv: tabela wariantów „Na nadwyżkę PV” i „Ze szczytu na tanią strefę” (do przeniesienia najwyżej kWh, zł)
    i tabela miesięcy; dopisek: górne granice, warianty się nie sumują; liczba dób i próg `min_export_kw`.
- Ujemne zero: liczba zaokrąglająca się do zera nie dostaje minusa („0,0”, nie „-0,0”) — lokalny wrapper na
  `HPC.nf` w `analizy.js` (kafle, tabele i wnioski tej zakładki).
- Nazwy pokoi: `renderRooms(rooms, names)` bierze `names[entity_id]`, a bez niego końcówkę entity_id.
- Przycisk „Przelicz”: ten sam wygląd co `button[type=submit]` w `static/app.css` (dopisać selektor, nie
  kopiować reguł); `disabled` i widocznie przygaszony, gdy `payload.running`.
- Na 390 px bez poziomego przewijania strony (tabele w `.k-scroll`).

## 2. `analysis.py`
- `compute_report`: `report["room_names"] = {entity_id: friendly_name}` dla stref z `get_states()` (wywołać raz,
  użyć też do `resolve_telemetry`); tylko encje z niepustym `friendly_name`.
- `floor_fit` zwraca dodatkowo `"identified": model.identified`.
- `data_gaps`: gdy `report["floor_fit"]["identified"]`, zamiast zdania „Bezwładność domu nie jest
  zidentyfikowana…” dać „Model podłogi jest dopasowany (jedna strefa), ale przy prawie jednej nastawie —
  skutków zmian nastaw nie da się jeszcze pewnie przewidzieć.”
- `ideas()`, linia „Punkt równowagi”: usunąć „ (przedział a–b)”; ostatnie zdanie: „… czyli powyżej tego
  punktu.” (warunek `hdd_base_c > tb_range[1]` bez zmian).

## 3. `pump_errors.py`
Gdy `get_state` zwraca None albo encja nie ma listy `codes` (przy stanie innym niż unavailable/unknown) →
`logger.warning` z nazwą encji, **raz** na ciąg takich cykli (flaga w module, zerowana po udanym odczycie).

## Wykonawca (sonnet-worker; paczka W1)
Pliki (tylko te): w `heiko_predictive_control/heiko_predictive_control/`: `static/analizy.js`, `static/app.css`,
`templates/analizy.html`, `analysis.py`, `pump_errors.py`; `heiko_predictive_control/tests/test_analizy_js.py`,
`test_analysis.py`, `test_pump_errors.py`; `CHANGELOG.md`.
TDD, seamy: funkcje `render*` przez `js()` z `test_analizy_js.py` (brak klucza, niewiarygodne bez wniosku,
znak Tc, ujemne zero, nazwy pokoi, brak `tb_range` w HTML, escapowanie); `compute_report` (`room_names`),
`data_gaps`, `ideas` (nowe brzmienie — istniejące asercje o przedziale wolno zmienić, innych nie);
`pump_errors.check` (ostrzeżenie raz, ponownie po powrocie i zniknięciu).
Testy (z katalogu `heiko_predictive_control/` w worktree, plik po pliku, na pierwszym planie, każdy bieg
< 170 s — `test_analysis.py` porcjami przez `-k`):
`PYTHONPATH=. <VENV>/bin/pytest tests/<plik> -q --basetemp=<BT>`; potem `test_web.py` (porcjami)
i `test_no_pump_writes.py`.
DONE: nowe testy najpierw czerwone, potem zielone; `git status --short` pokazuje tylko pliki z listy.
NIE RÓB: commitów, wersji w config.yaml, zapisów do pompy, nowych zależności, zmian w innych zakładkach.
