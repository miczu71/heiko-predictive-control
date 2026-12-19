# PLAN A036 E6 — I. punkt równowagi budynku (add-on 0.36.0)

Źródło prawdy: `ROADMAP_analizy_0_36.md`. Tylko odczyt: bez wydań, push, restartu HA i zapisów do pompy
(test `slot12_ab` id 16 na żywo). Wersji nie ruszać; wpis do CHANGELOG `[0.36.0] unreleased`.
**Tylko raport**: bazy stopniodni (`HEATING_MAX_OUTDOOR_C` w `season`/`day_anomaly`) nie zmieniamy.

## Model
Dobowe kWh pompy (ogrzewanie + CWU) = `base` + `slope` · max(0, `tb` − T), T = średnia dobowa z czujnika pompy.
Dni cieplejsze od `tb` dają `base` (CWU i czuwanie).

## Dane (w bazie)
`daily_summary` temat `energy` (`kwh`) + telemetria `ambient_air_temperature`:
`day_anomaly._day_kwh(conn, day)` i `day_anomaly.day_mean_temp(conn, day, tz_name)` (użyj ich, nie pisz nowych).

## Algorytm (`analysis.py`, `balance_point(conn, settings, now) -> dict | None`)
Stałe: `BALANCE_GRID_C = (6.0, 20.0, 0.25)` (od, do, krok), `BALANCE_MIN_SIDE_DAYS = 14`, `BALANCE_F95 = 3.96`.
1. Doby z `daily_summary` z ostatnich 365 dób przed dzisiejszą (lokalnie, `now.astimezone(tz)`), bez dzisiejszej.
   Doba liczy się, gdy `kwh > 0`, próbek T ≥ `day_anomaly.MIN_SAMPLES` i nie jest urlopem
   (`vacation.is_active(settings, day)`). Doby testów zapisu zostają.
2. Dla każdego `tb` z siatki: OLS kWh ~ x, x = max(0, tb − T) (z wyrazem wolnym); pomiń `tb`, gdy x stałe.
   Najlepszy = najmniejsze SSE. Gdy brak dób albo żaden `tb` nie daje dopasowania, albo n < 3 → None.
3. Przedział `tb`: wszystkie `tb` z SSE ≤ SSE_min · (1 + BALANCE_F95 / (n − 3)) → (min, max); dla n ≤ 3 → None wynik.
4. Przy najlepszym `tb`: SE nachylenia = sqrt(SSE/(n−2)/Sxx), t = slope/SE (SE = 0: reliable gdy slope ≠ 0).
   `days_heating` = doby z T < tb, `days_flat` = reszta. `reliable` = slope > 0 i |t| ≥ 2 i obie liczby
   ≥ BALANCE_MIN_SIDE_DAYS i przedział nie dotyka żadnego końca siatki.
5. Cieplne straty: `cop` jak w `pv_shift` (średni COP z `_telemetry_cop_samples(conn, "compressor_frequency")`,
   ograniczony [1.5, 6.0]; wydziel wspólny helper, pv_shift ma go używać); `w_per_k = slope · cop · 1000 / 24`,
   bez `cop` None.
6. Porównanie z bazą `HEATING_MAX_OUTDOOR_C` (14 °C), RMSE w kWh/dobę na tych samych dobach:
   `rmse` (najlepszy), `rmse_base14` (OLS z wyrazem wolnym przy tb = 14), `rmse_hdd14` (model proporcjonalny
   kWh = r · max(0, 14 − T), r = Σx·y/Σx², tak liczą dziś sezon i anomalia doby; None gdy Σx² = 0).
7. Wynik: `{"days", "days_heating", "days_flat", "reliable", "tb_c" (2 miejsca), "tb_range": [lo, hi],
   "base_kwh" (2), "slope_kwh_k" (2), "t" (2), "cop" (2), "w_per_k" (0 miejsc), "hdd_base_c": 14.0,
   "rmse", "rmse_base14", "rmse_hdd14" (2), "t_range": [min T, max T] (1)}`.
8. `report["balance"]` tylko gdy nie None.
9. `ideas()`: tylko gdy `reliable`, jedna linia:
   „Punkt równowagi: ogrzewanie dochodzi od ok. X °C (przedział a–b); każdy 1 °C chłodniej to ok. +Y kWh/dobę
   (ok. Z W/K strat), stała część (CWU i czuwanie) W kWh/dobę.” (bez nawiasu z W/K, gdy None; X, a, b, Y, W z
   jednym miejscem po przecinku, Z bez miejsc.) Gdy `hdd_base_c` > `tb_range[1]`, dopisz:
   „ Stopniodni add-onu liczone są od 14 °C, czyli powyżej tego przedziału.”
10. `data_gaps()`:
    - brak klucza → „Punkt równowagi: za mało dób z energią pompy i temperaturą.”
    - nie `reliable` → „Punkt równowagi: za mało danych na wniosek (N dób: M grzewczych, K bez grzania).”
    - `reliable` → „Punkt równowagi: z dobowych sum, bez bezwładności domu, słońca i wiatru; przedział jest raczej
      zbyt wąski (kolejne doby są do siebie podobne); T z czujnika przy jednostce zewnętrznej.”

Bez UI (E7). Bez zmian w `season.py`, `day_anomaly.py`, `vacation.py`.

## Wykonawca (sonnet-worker; paczka W1)
Pliki (tylko te): `heiko_predictive_control/heiko_predictive_control/analysis.py`,
`heiko_predictive_control/tests/test_analysis.py`, `CHANGELOG.md`.
Test (z katalogu `heiko_predictive_control/` w worktree): `PYTHONPATH=. pytest tests/test_analysis.py -q
--basetemp=<BT>`, potem `tests/test_web.py` i `tests/test_no_pump_writes.py` (plik po pliku).
TDD, seamy: `balance_point` (syntetyczne doby ze znanym tb/base/slope odzyskane dokładnie; urlop i doba z małą
liczbą próbek pominięte; dzisiejsza pominięta; za mało dób po jednej stronie → nie `reliable`; None bez danych),
`compute_report` (klucz, linia w `ideas` tylko przy `reliable`, luki), istniejące testy bez zmian asercji.
DONE: nowe testy najpierw czerwone, potem całość zielona; `git status --short` pokazuje tylko trzy pliki.
NIE RÓB: commitów, wersji w config.yaml, UI/JS, zapisów do pompy, nowych zależności.
