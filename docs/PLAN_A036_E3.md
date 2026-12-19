# PLAN A036 E3 — F. COP vs częstotliwość sprężarki (add-on 0.36.0)

Źródło prawdy: `ROADMAP_analizy_0_36.md` („Wynik E1”). Bez wydań, push, restartu HA i zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main. Wersji nie ruszać; wpis do CHANGELOG `[0.36.0] unreleased`.

## Zakres (`analysis.py`)
1. `cop_freq(conn) -> dict | None`: próbki `_telemetry_cop_samples(conn, "compressor_frequency")`; bez próbek None.
   Wynik `{"regression": R | None, "grid": …}`.
   - `R` z `cop_regression(rows)` (model COP = a + b·T_zewn + c·Hz), klucze przemianowane: `per_water_c`→`per_hz`,
     `se_water`→`se_hz`, `t_water`→`t_hz`, `pct_per_water_c`→`pct_per_hz`, `water_range`→`hz_range`,
     `reliable_water` usunięty; pozostałe bez zmian. Dodane `days` (doby UTC) i
     `reliable` = `reliable_water and days >= COND_MIN_DAYS`.
   - `grid` = `cop_grid(rows, (50, 65))` (pasma `<50`, `50-65`, `>=65`).
2. `report["cop_freq"]` = wynik, klucz tylko gdy nie None.
3. `ideas()`: tylko gdy `reliable`; X = `abs(pct_per_hz) * 10`, jedno miejsce po przecinku.
   - `per_hz < 0`: „COP: przy tej samej temperaturze zewn. każde 10 Hz mniej na sprężarce to ok. +X% COP — argument
     za niską modulacją (zależność z obserwacji, do sprawdzenia testem).”
   - `per_hz > 0`: „COP: przy tej samej temperaturze zewn. każde 10 Hz więcej na sprężarce to ok. +X% COP — argument
     za wyższą modulacją (zależność z obserwacji, do sprawdzenia testem).”
4. `data_gaps()`:
   - brak `cop_freq.regression` → „Brak zależności COP od częstotliwości sprężarki — za mało próbek grzania.”
   - niewiarygodna → „COP vs częstotliwość: za mało danych na wniosek (N dób, od A do B Hz).” (A, B bez miejsc po przecinku)

Bez UI (E7). Błąd klastrowany po dobach zostaje w teście wstecznym (nie w kodzie): na 19.12 t = −6,0 (z próbek −16,3),
werdykt ten sam.

## Wykonawca (sonnet-worker; paczka W1)
Pliki (tylko te): `heiko_predictive_control/heiko_predictive_control/analysis.py`,
`heiko_predictive_control/tests/test_analysis.py`, `CHANGELOG.md`.
Test (z katalogu `heiko_predictive_control/` w worktree): `PYTHONPATH=. pytest tests/test_analysis.py -q
--basetemp=<BT>`, potem `tests/test_web.py` i `tests/test_no_pump_writes.py` (plik po pliku).
TDD, seamy: `cop_freq` (nazwy kluczy, `days`, pasma), `compute_report` na bazie testowej (wiarygodny ujemny →
linia „mniej”; dodatni → linia „więcej”; < 14 dób → brak linii + luka; bez próbek → brak klucza + luka),
istniejące testy bez zmian asercji.
DONE: nowe testy najpierw czerwone, potem całość zielona; `git status --short` pokazuje tylko trzy pliki.
NIE RÓB: commitów, wersji w config.yaml, UI/JS, zapisów do pompy, nowych zależności.
