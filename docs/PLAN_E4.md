# PLAN E4 — A. COP vs temperatura wody i T zewn. (add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main, nic nie jest wdrażane przed E8. Wersji nie ruszać;
wpis do `[0.35.0] unreleased` w CHANGELOG (Added).

## Diagnoza danych (kopia bazy produkcyjnej, tylko odczyt, 19.12)
Kopia: `<scratchpad>/db/prod_copy.db` (`sqlite3.backup` w kontenerze add-onu → ssh; nic nie zmieniane na żywo).
- Klucze `telemetry` (15 min): `cop_estimated`, `water_temperature`, `ambient_air_temperature`,
  `compressor_frequency`, `working_mode`. `cop_estimated` jest tylko przy `working_mode == 2` (grzanie) i pracującej
  sprężarce: **1815 próbek, 66 dób**, T zewn. −10,5…15,1 °C, T wody 25,0…56,6 °C (śr. 42,7). Tryb 1 = CWU.
- Regresja `COP ~ a + b·T_zewn + c·T_wody` (n=1815): b = +0,107 /°C (+3,9 %/°C), **c ≈ −0,0004 /°C (−0,01 %/°C)**,
  odch. reszt 0,28 przy σ(COP)=0,50, korelacja T_wody–T_zewn 0,14. Wniosek wstępny: w tych danych COP nie zależy od
  T_wody (fizycznie oczekiwane ok. −2…−3 %/°C) — `water_temperature` to najpewniej temperatura powrotu/zasobnika
  w trakcie biegu, nie zasilania; albo `cop_estimated` (ΔT·przepływ/moc) maskuje efekt. Analiza ma to **uczciwie
  raportować** (współczynnik, błąd standardowy, `reliable` gdy |t| ≥ 2), a nie wymuszać liczby dla Doradcy.

## Zakres
`analysis.py` (tylko odczyt telemetrii z bazy add-onu):
1. `telemetry_cop_rows(conn) -> list[tuple[cop, t_water, t_out]]`: próbki z jednego `ts`, gdzie `cop_estimated`
   w (0, 12], `compressor_frequency` > 0, `working_mode` == 2, wszystkie cztery klucze obecne (SQL po `telemetry`
   + `telemetry_keys`, bez `telemetry_hourly`).
2. `cop_regression(rows) -> dict | None`: OLS `COP = a + b·T_out + c·T_water` (czysty Python, równania normalne
   3×3, bez numpy). `None` gdy n < 30 lub macierz osobliwa (T_water albo T_out stałe). Wynik:
   `{"n", "days", "intercept", "per_out_c", "per_water_c", "se_water", "t_water", "pct_per_water_c" (c/średnie COP·100),
   "pct_per_out_c", "mean_cop", "resid_sd", "reliable_water": bool, "out_range": [min, max], "water_range": [min, max]}`.
   Liczby `_r(…, 4)` dla współczynników.
3. `cop_grid(rows) -> dict`: średnie COP i n w siatce klasa T zewn. (`kpi.outdoor_class`) × pasmo T wody
   (<35, 35–45, ≥45 °C); komórki z n < 5 pominięte.
4. `compute_report`: `report["cop_curve"] = {"regression": …, "grid": …}` gdy są wiersze (po `cop`), obok
   istniejącego `cop_by_class` (LTS, bez zmian). `data_gaps`: dopisz linię, gdy `reliable_water` False
   („T wody nie tłumaczy COP w danych od 12.10 — …”) albo gdy brak `cop_curve`.
Bez UI (zakładka „Analizy” to osobny etap po E7; raport jest już serwowany przez `/api/report`).

## Wykonawca (haiku-worker; paczka W1, jedna)
Worktree: `wt new /config/addons/heiko_predictive_control e4-w1` (plan commitowany PRZED `wt new`). Kod:
`heiko_predictive_control/heiko_predictive_control/analysis.py`; testy: `heiko_predictive_control/tests/test_analysis.py`.
Test: `PYTHONPATH=. pytest tests/test_analysis.py -q --basetemp=<scratchpad>/bt/e4w1` (z katalogu
`heiko_predictive_control/` repo; venv `uv venv` + requirements.txt + pytest + pyyaml w scratchpadzie; katalog
`<scratchpad>/bt` musi istnieć; /dev/shm zapchany — nie używać).
TDD, najpierw czerwone testy:
 (a) `cop_regression` na syntetycznych danych COP = 2 + 0,1·To − 0,03·Tw (bez szumu) → współczynniki odtworzone,
     `reliable_water` True, `pct_per_water_c` ≈ −0,03/śr.COP·100;
 (b) T_water niezależne od COP (szum) → `reliable_water` False;
 (c) n < 30 → None; stałe T_water → None;
 (d) `telemetry_cop_rows` na bazie `dbm` w pamięci: filtry (tryb ≠ 2, freq = 0, cop > 12, brak klucza → pominięte);
 (e) `cop_grid`: klasy i pasma, komórka n < 5 pominięta;
 (f) `compute_report` z fałszywymi `get_statistics`/`get_states` zawiera `cop_curve`; `data_gaps` zawiera nową linię,
     gdy `reliable_water` False.
`CHANGELOG.md`: wiersz w `[0.35.0] unreleased` → Added (po polsku).
DONE: nowe testy zielone, `tests/test_analysis.py` w całości zielony, diff tylko `analysis.py`, `test_analysis.py`,
`CHANGELOG.md`. NIE RÓB: zmian w `static/`, `web.py`, `kpi.py`, `telemetry.py`; bump wersji; push; dotykania żywej bazy
i HA; zapisów do pompy; numpy/nowych zależności; wpisywania danych domu (liczb z diagnozy) do repo.

## Test wsteczny na kopii bazy (robię ja po wdrożeniu paczki)
Skrypt w scratchpadzie (`python3 -I`, baza otwarta `mode=ro`): `cop_regression(telemetry_cop_rows(conn))` na kopii →
n=1815, c ≈ −0,0004 (zgodnie z diagnozą); zapytanie odtwarzalne. Wynik z liczbami domu tylko do `/config/docs`.

## Rollback
Add-on 0.34.0 na żywo — etap nie jest wdrożony; wystarczy `git revert` commitów E4 na main (lokalny, bez push).
