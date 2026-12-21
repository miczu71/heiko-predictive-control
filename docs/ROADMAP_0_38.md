# Heiko Predictive Control 0.38.0 — błędy pompy, degradacja, oszczędności trybów, prognoza

## Context
Wywiad 21.12 (decyzje usera): **jedno wydanie 0.38.0 dla pkt 1–4**; alarmy tylko przez `notify_service` add-onu;
rozliczenie oszczędności = przedział niepewności, bez wyniku punktowego (przedział obejmuje 0 → „brak dowodu”);
pkt 5 (adaptacyjny G13, zapisy) **poza tą roadmapą**: tylko jako test A/B w testkicie, po wyniku E3 i za osobną zgodą.
Kandydaci i uzasadnienia: `PLAN_0_38_kandydaci.md`. Tylko odczyt i powiadomienia, **zero nowych zapisów do pompy**
(bramka: `tests/test_no_pump_writes.py`). Rollback całości: wydanie 0.37.0 (schemat bazy bez zmian; nowe klucze
`settings` ignorowane przez 0.37.0). Okno wydania: nie 23:30–00:30. Nowe ustawienia mają domyślne w kodzie
(`seed_from_options` nie zasiewa istniejącej bazy).

## Korekta planu (21.12)
Pkt 1 już istnieje: integracja `heiko-heatpump-ha` 1.17.0 (sensor `Error Codes`, atrybut `codes`) i
`pump_errors.py` (alert raz na epizod, podpięty w `main.py:207`, `test_pump_errors.py`). Na żywo 21.12: sensor
`sensor.heiko_heat_pump_error_codes` stan 0, `codes: []`. Zostaje kafel na Pulpicie.

## E1 — Kafel „Błędy pompy”
- Kod: kafel na Pulpicie (aktywne kody z opisami `pump_errors.DESCRIPTIONS_PL`; brak błędów = „brak”),
  endpoint w `web.py`. Wzorzec: istniejące kafle (`season.py` + szablon w `templates/`, `static/`).
- DONE: test endpointu (kody aktywne / brak / sensor niedostępny), kafel 390 i 1280 px bez przewijania strony.

## E2 — Degradacja COP i odszranianie
- `analysis.py`: tygodniowy COP znormalizowany do warunków (siatka Tout × Tuo z `cop_curve_cond`/`cop_freq`), spadek
  tydzień do tygodnia, liczba i koszt odszraniań (z `telemetry`). Alert `notify_service` przy spadku > próg
  (`cop_drop_alert_pct`, domyślnie 15%, min. 5 dób danych w siatce), jedno powiadomienie na epizod, stan w `settings`.
- DONE: testy; **test wsteczny na kopii bazy add-onu: liczba alarmów w historii 26.09–teraz** (fałszywe → wracam
  do progu z userem); sekcja w „Analizy”.

## E3 — Rozliczenie oszczędności trybów
- Moduł `savings.py`: regresja kWh~HDD na dobach bez trybów (odcinanie ogona, G13, urlop — z tabeli `pump_writes`
  i `settings`), predykcja baseline dla dób z trybem, różnica z przedziałem 95%. Wynik na kaflu Sezon i w raporcie
  tygodniowym; przedział obejmuje 0 → „brak dowodu”.
- DONE: testy (za mało dób → „za mało danych”, przedział obejmujący 0, doby z kilkoma trybami); test wsteczny
  w `/config/docs/ANALIZA_savings_0_38.md` (bramka decyzji o pkt 5).

## E4 — Prognoza 24–72 h
- `forecast_view.py`: `ha_client.get_forecast` (encja pogody z ustawień) → HDD jutra i tygodnia × kWh/HDD sezonu
  (`season._forecast`) → kWh i zł; model podłogi (`floor_model`) → przewidywana temperatura pokoi.
  Kafel „Jutro”, linia w raporcie tygodniowym. Alert „dom stygnie szybciej niż model” (rzeczywistość vs model
  > `model_drift_k`, domyślnie 1,5°C przez 3 h), bez alarmu przy otwartych oknach/urlopie.
- DONE: testy (brak prognozy, błąd usługi); odchyłka modelu na historii z bazy i liczba fałszywych alarmów.

## Wydanie 0.38.0 (po E4, jedna ciągłość)
`simplify` → `code-review` (+ silent-failure-hunter, pr-test-analyzer, security; repo + `<baza>..HEAD`,
baza = `6dc8ea5`) → poprawki → `release` (bump `config.yaml` na `0.38.0`, CHANGELOG, pełne testy w tle z
`--basetemp=/dev/shm`, grep danych prywatnych, push `main`, `gh release create v0.38.0`, `check_updates` → `update`)
→ weryfikacja na żywo (test `slot12_ab` id 16 nietknięty, log bez ERROR, ingress 390/1280 px).

## Status
- E0 ZROBIONE (21.12): roadmapa i plan w repo (commit 82183a0).
- E1 ZROBIONE (21.12): kafel „Błędy pompy” — `pump_errors.current()`, `GET /api/pump_errors` (bez cache, `get_state`
  wstrzykiwany do `create_app`), `errors-tile` + `static/pump_errors.js`. Commit 48fcb69 na `main` (bez pusha).
  Weryfikacja: test_pump_errors + test_web + test_no_pump_writes 191 passed (worker i verifier niezależnie),
  verifier APPROVE, `node --check` JS ok. **Nieweryfikowane: renderowanie kafla w przeglądarce 390/1280 px** —
  do zrobienia na żywo po wydaniu 0.38.0 (ingress). `check()` i alert bez zmian.
  Uwagi: /dev/shm (64 MB) zapełniony cudzymi katalogami testowymi → pytest z `--basetemp` w scratchpadzie;
  `pump_errors.js` bez testu JS (jak `season.js`).
