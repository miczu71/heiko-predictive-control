# PLAN E5a — B. Taktowanie podłogówki wg T zewn. (add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main; wersji nie ruszać; wpis do `[0.35.0] unreleased` (Added).

## Dane (kopia bazy prod, odczyt, 19.12)
`heating_runs`: 170 biegów (26.10–18.12), wszystkie `complete`, czasy 13–745 min, `outdoor_c` zawsze obecne.
Pola: `start`, `end` (ISO UTC), `duration_min`, `energy_kwh`, `outdoor_c` (T zewn. na starcie), `water_start_c`, `water_end_c`.
Brak przebiegu minutowego → taktowanie liczone tylko z granic biegów (start/koniec); odszranianie to E5b.

## Zakres (`analysis.py`, tylko odczyt)
1. `cycling_by_class(runs: list[dict]) -> dict | None`: runy posortowane po `start`; klasa = `kpi.outdoor_class(outdoor_c)`
   (pomiń bieg bez `outdoor_c`). Okres taktu = odstęp start→start kolejnych biegów, liczony tylko gdy przerwa
   (start następnego − koniec poprzedniego) ≤ `CYCLE_GAP_MAX_H` = 6 h (dłuższa = przerwa w ogrzewaniu, nie takt);
   okres przypisany do klasy biegu poprzedzającego. Wynik per klasa (klucz str): `{"runs", "median_min", "mean_min",
   "short_share" (udział biegów < `SHORT_RUN_MIN` = 30 min), "gaps" (liczba okresów), "starts_per_h" (= gaps / suma
   okresów w h; None gdy gaps = 0), "duty" (suma czasu biegów / suma okresów; None gdy gaps = 0), "kwh_per_run"}`.
   Klasy z `runs` < 3 pominięte. `None` gdy żadna klasa nie przechodzi.
2. `compute_report`: `report["cycling"] = cycling_by_class(heating_runs.load_runs(conn, days=365))`
   (import `heating_runs`; bez nowych zapytań HA); `data_gaps`: linia, gdy brak `cycling` („Brak taktowania — za mało
   biegów podłogówki w klasach T zewn.”) oraz stała uwaga, że odszranianie wymaga próbkowania 1 min (E5b).
Bez UI (zakładka „Analizy” po E7).

## Wykonawca (haiku-worker; paczka W1, jedna)
Worktree: `wt new /config/addons/heiko_predictive_control e5a-w1` (plan commitowany PRZED `wt new`).
Kod: `heiko_predictive_control/heiko_predictive_control/analysis.py`; testy `heiko_predictive_control/tests/test_analysis.py`.
Test: `PYTHONPATH=. pytest tests/test_analysis.py -q --basetemp=<scratchpad>/bt/e5aw1` (z katalogu `heiko_predictive_control/`
repo; venv w scratchpadzie `<scratchpad>/venv`; katalog `bt` istnieje; /dev/shm nie używać).
TDD, najpierw czerwone:
 (a) 3 biegi w jednej klasie z przerwami 30 min: okresy, `starts_per_h`, `duty`, `short_share` odtworzone ręcznie;
 (b) przerwa > 6 h nie wchodzi do okresów (ale bieg liczy się w `runs`);
 (c) klasa z < 3 biegami pominięta; brak biegów → None; bieg bez `outdoor_c` pominięty;
 (d) `compute_report` z pustą bazą nie wywala się i nie ma `cycling` + linia w `data_gaps`; z biegami w bazie `dbm`
     zawiera `cycling`.
`CHANGELOG.md`: wiersz w `[0.35.0] unreleased` → Added (po polsku).
DONE: nowe testy zielone, cały `test_analysis.py` zielony, diff tylko `analysis.py`, `test_analysis.py`, `CHANGELOG.md`.
NIE RÓB: zmian w `static/`, `web.py`, `heating_runs.py`, `telemetry.py`; bump wersji; push; dotykania żywej bazy i HA;
zapisów do pompy; nowych zależności; liczb z domu w repo.

## Test wsteczny (ja, po paczce)
Skrypt w scratchpadzie (`python3 -I`, kopia `mode=ro`): `cycling_by_class(heating_runs.load_runs(conn, 365))`;
liczby domu tylko do `/config/docs/ANALIZA_E5a_taktowanie.md`.

## Rollback
Etap niewdrożony: `git revert` commitów E5a na main (lokalny).
