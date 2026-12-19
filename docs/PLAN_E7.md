# PLAN E7 — D. Straty zasobnika CWU + anomalia doby (add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main; wersji nie ruszać. CHANGELOG (`[0.35.0] unreleased`, Added) robię ja po paczkach.

## Dane (kopia bazy prod, odczyt, 19.12)
- **Brak osobnego czujnika zasobnika.** `telemetry.water_temperature` to woda obiegu pompy, nie zasobnik. Zastępnik: `dhw_cycles`
  (v≥3, 144 pary kolejnych kompletnych cykli): `water_end_c` cyklu A i `water_start_c` cyklu B → spadek w przerwie; `kwh_total`,
  `cost_pln`, `target_c` w cyklu. Spadek w przerwie MIESZA straty z poborem wody (mediana K/h rośnie z długością przerwy:
  0,18 K/h przy przerwie <3 h, 0,6–1,0 przy dłuższych) → straty = **górne ograniczenie**, liczone tylko z przerw ≤ 3 h (n=13 — mało).
- kWh na 1 K: `kwh_total / (water_end_c − water_start_c)` per cykl (np. 1,77 kWh / 7 K ≈ 0,25 kWh/K; obejmuje grzałkę AH).
- Anomalia: `daily_summary` topic `energy` (`kwh` doby, od 19.09) + średnia doby `ambient_air_temperature` z telemetrii (≥ 80 próbek/dobę).
  Model: `kwh/HDD`, HDD = max(0, `floor_learn.HEATING_MAX_OUTDOOR_C` − średnia doby). Na 70 dób z HDD ≥ 3: mediana ≈ 1,0 kWh/HDD,
  odch. std. 0,18 (≈ 18 %) → próg 30 % to ok. 1,7 σ: możliwe fałszywe alarmy — liczę je w teście wstecznym.

## Zakres (tylko odczyt + jedno powiadomienie)
### W1 — `analysis.py`: straty zasobnika
`dhw_standby_loss(cycles: list[dict]) -> dict | None` (cycles = zdekodowane `data` z `dhw_cycles`, rosnąco po `start`).
- Pary kolejnych cykli, gdzie oba mają `complete` True oraz `water_start_c`/`water_end_c`; przerwa h = start_B − end_A (ISO UTC);
  bierzemy 0 < h ≤ `STANDBY_MAX_GAP_H` = 3; `k_h = (end_A − start_B) / h`.
- `kwh_per_k`: mediana `kwh_total / (water_end_c − water_start_c)` po cyklach z `kwh_total` > 0 i różnicą ≥ `MIN_DELTA_K` = 3 (z WSZYSTKICH cykli, nie tylko par).
- `pln_per_kwh`: Σ`cost_pln` / Σ`kwh_total` po cyklach, które mają oba.
- Wynik: `{"n_gaps", "median_k_h", "kwh_per_k", "loss_kwh_day" (= median_k_h·24·kwh_per_k), "loss_pln_day" (= loss_kwh_day·pln_per_kwh),
  "per_k_setpoint_pln_day" (= loss_pln_day / (mediana target_c − `TANK_AMBIENT_C` = 20.0)), "upper_bound": True}`.
  `None`, gdy n_gaps < `MIN_GAPS` = 8 albo brak `kwh_per_k`/`pln_per_kwh`. Spadek ujemny (B cieplejszy niż koniec A) → para pominięta.
- `compute_report`: `report["dhw_loss"] = dhw_standby_loss(<cykle>)`; cykle ładuje worker istniejącym wzorcem z `dhw_cycles.py:497`
  (zapytanie `SELECT data FROM dhw_cycles ORDER BY start`, `json.loads`, bez nowych importów cyklicznych); `data_gaps`: linia, gdy brak
  `dhw_loss` („Straty zasobnika: za mało krótkich przerw między cyklami CWU”) + stała uwaga „wynik to górne ograniczenie (pobór wody wlicza się w spadek)”.

### W2 — nowy `day_anomaly.py` + hook w `main.py`: anomalia doby
`check(conn, settings, now, notify=ha_client.notify) -> dict | None` — wywoływane obok `pump_errors.check` w `run_heiko` (try/except z `logger.exception`, jak tam).
- Dobą do oceny jest wczoraj (`now.date() − 1`); stan `dbm.get_setting/set_setting(conn, "day_anomaly_state")` = `{"last_day": "YYYY-MM-DD"}`;
  raz na dobę (jeśli `last_day` == wczoraj → `None`). Nie wcześniej niż 06:00 lokalnie (doba kompletna w `daily_summary`/telemetrii).
- Pomijane (zapisujemy `last_day`, bez powiadomienia): urlop (`vacation.is_active(settings, wczoraj)` albo dziś), doba z testem zapisu
  (jest wiersz `pump_writes` z `test_id` NOT NULL i `substr(ts,1,10)` = doba, albo test `w_toku` obejmuje dobę), brak `energy` kwh > 0,
  < 80 próbek temperatury, HDD < `MIN_HDD` = 3.
- Model: `rate` = mediana `kwh/HDD` z ostatnich `BASELINE_DAYS` = 30 kompletnych dób przed oceną (te same filtry: HDD ≥ 3, kwh > 0,
  ≥ 80 próbek, bez dób z testem zapisu); wymagane ≥ `MIN_BASELINE` = 14 dób, inaczej pomijamy (bez zapisu `last_day`, próba jutro).
  `expected = rate·HDD`; anomalia, gdy `kwh > expected·(1 + ANOMALY_PCT/100)`, `ANOMALY_PCT` = 30 (ustawienie `day_anomaly_pct`, domyślnie 30 w kodzie — `seed_from_options` nie zasiewa).
- Powiadomienie (`settings["notify_service"]`, jak `pump_errors.check`): tytuł `Heiko: zużycie doby +NN % ponad model`, treść z doby, kWh, oczekiwane kWh, średnia T zewn.
  Nieudane `notify` → bez zapisu `last_day` (ponowi przy następnym cyklu), `logger.warning`.
- Zwraca `{"day", "kwh", "expected_kwh", "pct"}` przy alarmie, w przeciwnym razie `None`. Moduł nie zapisuje niczego do pompy (jest w teście `test_no_pump_writes`).
- Funkcje pomocnicze (testowalne): `day_mean_temp(conn, day, tz)`, `baseline_rate(conn, day, tz, ...)`.

Bez UI (zakładka „Analizy” po E7 — osobny krok).

## Wykonawca
Dwie rozłączne paczki, każda w osobnym worktree (haiku-worker; oba z TDD, najpierw czerwone). Plan commitowany PRZED `wt new`.
Repo: `/config/addons/heiko_predictive_control`; kod w `heiko_predictive_control/heiko_predictive_control/`, testy w `heiko_predictive_control/tests/`.
Test (z katalogu `heiko_predictive_control/` repo, venv `/tmp/claude-950/s/983507643426/scratchpad/venv`, /dev/shm NIE używać):
`PYTHONPATH=. pytest tests/<plik> -q --basetemp=/tmp/claude-950/s/143696840198/scratchpad/bt/<paczka>`

### W1 (`e7-w1`): `analysis.py`, `tests/test_analysis.py`
Testy: (a) 10 syntetycznych par cykli z przerwą 2 h i spadkiem 0,4 K/h → `median_k_h` 0,4, `loss_kwh_day`/`loss_pln_day` zgodne z ręcznym rachunkiem;
(b) przerwa > 3 h pomijana; (c) niekompletny cykl / brak `water_start_c` pomijany; (d) n_gaps < 8 → None; (e) spadek ujemny pomijany;
(f) `compute_report` na pustej bazie nie wywala się, `dhw_loss` None + linie w `data_gaps`; z danymi w bazie `dhw_loss` obecne.
DONE: nowe testy zielone, cały `test_analysis.py`, `test_advisor.py`, `test_no_pump_writes.py` zielone; diff tylko `analysis.py` i `test_analysis.py`.
NIE RÓB: zmian w `static/`, `web.py`, `telemetry.py`, `dhw_cycles.py`, `CHANGELOG.md`; bumpu wersji; push; dotykania żywej bazy i HA; zapisów do pompy; liczb z domu w repo.

### W2 (`e7-w2`): nowy `day_anomaly.py`, `main.py` (jedna linia hooka + import), `tests/test_day_anomaly.py`
Testy (baza w pamięci: `telemetry`/`telemetry_keys`, `daily_summary`, `pump_writes`, `tests`, `settings`; `notify` jako atrapa):
(a) 30 dób o stałym 1,0 kWh/HDD + wczoraj 1,5× → alarm, `notify` wywołane raz z kodem doby, drugi `check` tej samej doby → None;
(b) wczoraj 1,2× → bez alarmu, `last_day` zapisany; (c) urlop aktywny → bez alarmu; (d) doba z zapisem testowym → bez alarmu i wyłączona z bazy modelu;
(e) < 14 dób bazy → None i `last_day` NIE zapisany; (f) HDD < 3 → bez alarmu; (g) `notify` zwraca False → `last_day` NIE zapisany;
(h) przed 06:00 → None; (i) `day_anomaly_pct` w ustawieniach zmienia próg; (j) `day_anomaly_pct` ≤ 0 → None, bez zapisu stanu.
DONE: nowe testy zielone, `test_no_pump_writes.py` zielony (moduł dopisany do jego listy, jeśli test tego wymaga), diff tylko `day_anomaly.py`, `main.py`, testy.
NIE RÓB: zmian w `analysis.py`, `static/`, `web.py`, `telemetry.py`, `pump_errors.py`; `CHANGELOG.md`; bumpu wersji; push; żywej bazy i HA; zapisów do pompy; liczb z domu w repo.

## Test wsteczny (ja, po paczkach)
Skrypty w scratchpadzie (`python3 -I`, kopia `mode=ro`): `dhw_standby_loss` na 173 cyklach; `day_anomaly` na 70 dobach przesuwanym oknem
(ile alarmów przy 30 %, ile przy 40 %; kontrola znaku i jednostek). Liczby domu tylko do `/config/docs/ANALIZA_E7_zasobnik_anomalie.md`.

## Rollback
Etap niewdrożony: `git revert` commitów E7 na main (lokalny). Hook `day_anomaly.check` jest w try/except; po wdrożeniu wyłączenie = `day_anomaly_pct` = 0 (kod: ≤0 → brak oceny).
