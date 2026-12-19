# PLAN A036 E2 — A2. COP vs temperatura obiegu (Tc) i zasilania (Tuo) (add-on 0.36.0)

Źródło prawdy: `ROADMAP_analizy_0_36.md` („Wynik E1”). Bez wydań, push, restartu HA i zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main. Wersji nie ruszać; wpis do CHANGELOG `[0.36.0] unreleased`.

## Zakres (`analysis.py`)
1. `telemetry_cop_rows(conn, t_key="water_temperature")` — ta sama kwerenda i filtry, T z klucza `t_key`.
   Wywołanie bez argumentu działa jak dotąd (krotki `(cop, t, t_out)`). Liczba dób (UTC) z `ts` tych samych próbek
   musi być dostępna dla wariantów z pkt 3 (bez drugiej kopii filtrów).
2. `cop_grid(rows, edges=(35, 45))` — etykiety pasm z `edges`: `<35`, `35-45`, `>=45`.
3. `report["cop_curve_cond"] = {"tc": V, "tuo": V}`, `V = {"regression": …, "grid": …}`; klucz wariantu tylko gdy są wiersze,
   `cop_curve_cond` tylko gdy jest choć jeden wariant.
   - `tc`: `condenser_temperature`, pasma `(22, 24)`; `tuo`: `outdoor_unit_outlet_temperature`, pasma `(27, 32)`.
   - `regression` = `cop_regression(rows)` + `days` + `reliable` = `reliable_water and days >= 14`.
4. `ideas()`: linia tylko gdy `tc.reliable` i `per_water_c < 0`:
   „COP: każdy 1 °C niższej temperatury obiegu grzewczego (Tc) to ok. +X% COP — argument za niższą krzywą
   (do sprawdzenia testem).” X = `-pct_per_water_c`. Wariant `tuo` nigdy nie trafia do Doradcy (Tuo siedzi w liczniku COP).
5. `data_gaps()`:
   - brak `tc.regression` → „Brak krzywej COP(Tc) — za mało próbek grzania.”
   - `tc` niewiarygodny → „COP vs Tc: za mało danych na wniosek (N dób, Tc od A do B °C).”
   - `tc` wiarygodny, `per_water_c >= 0` → „COP vs Tc: COP rośnie z Tc — sprzeczne z fizyką, nie używamy.”
   - gdy jest `tuo.regression` → „COP(Tuo) obciążone pozorną zależnością: Tuo wchodzi też do licznika COP.”
   - w istniejącej linii o T wody: „powrót/zasobnik, nie zasilanie” → „zasobnik CWU, nie zasilanie”.

Bez UI (E7).

## Wykonawca (sonnet-worker; paczka W1)
Pliki (tylko te): `heiko_predictive_control/heiko_predictive_control/analysis.py`,
`heiko_predictive_control/tests/test_analysis.py`, `CHANGELOG.md`.
Test (z katalogu `heiko_predictive_control/` w worktree): `PYTHONPATH=. pytest tests/test_analysis.py -q
--basetemp=<BT>`, potem `tests/test_web.py` i `tests/test_no_pump_writes.py` (plik po pliku).
TDD, seamy: `telemetry_cop_rows` (inny klucz, brak klucza → pominięte), `cop_grid` z `edges`, `compute_report`
na bazie testowej (wariant wiarygodny → linia w `ideas`; < 14 dób → brak linii + luka; dodatni współczynnik → brak
linii + luka; `tuo` wiarygodny, `tc` nie → brak linii), istniejące testy (a)–(f) bez zmian asercji.
DONE: nowe testy najpierw czerwone, potem całość zielona; `git status --short` pokazuje tylko trzy pliki.
NIE RÓB: commitów, wersji w config.yaml, UI/JS, zapisów do pompy, nowych zależności.
