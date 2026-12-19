# PLAN E6 — C. Pokoje i słońce (add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main; wersji nie ruszać; wpis do `[0.35.0] unreleased` (Added).

## Dane (kopia bazy prod, odczyt, 19.12)
`telemetry` (15 min, od 26.09, ~8000 chwil): 6 termometrów pokoi pod kluczem = entity_id (`sensor.termometr_*_temperature`,
to samo co `day_zone_temp_entities`), `electrical_power` (W pompy), `ambient_air_temperature`.
**Brak osobnego klucza PV** — roadmapa myliła „moc PV” z licznikiem sieci: `sensor.power_meter_active_power` (klucz = entity_id
z `grid_power_entity`, od 1.10, dodatnia = oddawanie (+ oddawanie, − pobór, jak README) do sieci). Zastępnik słońca: `eksport = max(0, moc_sieci)` — to dolne
ograniczenie nadwyżki PV (zużycie domu je zaniża), więc wynik opisujemy jako orientacyjny.
Wstępny odczyt: nocne stygnięcie przy bezczynnej pompie −0,12…0,00 K/h (n≈1030/pokój); wzrost w południe vs eksport — szum
(wstępny odczyt miał odwrócony znak licznika — wynik po poprawce w `/config/docs/ANALIZA_E6_pokoje.md`).

## Zakres (`analysis.py`, tylko odczyt)
1. `telemetry_room_samples(conn, rooms: list[str], grid_key: str | None, tz) -> dict[str, list[tuple]]`: dla każdego
   pokoju z kluczem w `telemetry_keys` kolejne pary próbek (a, b) z odstępem 600–1200 s, gdzie w obu chwilach jest
   `electrical_power` < `IDLE_POWER_W` = 50 (pompa bezczynna); krotka `(slope_k_h, hour_local, export_kw | None)`,
   `slope = (T_b − T_a)/(odstęp w h)`, `hour_local` = godzina `a` w `tz`, `export_kw` = max(0, moc_sieci_a)/1000 gdy jest
   `grid_key` i próbka (inaczej None). Brak klucza pokoju → pokój pominięty.
2. `room_dynamics(samples: dict[str, list[tuple]]) -> dict | None`: per pokój (klucz = entity_id):
   - `night`: próbki z `hour_local` ∈ [1, 5] → `{"n", "median_k_h", "mean_k_h"}` (None gdy n < 30);
   - `solar`: próbki z `hour_local` ∈ [10, 14] i `export_kw` ≠ None → OLS `slope = a + b·export_kw` →
     `{"n", "k_h_per_kw" (b), "se", "t", "reliable" (|t| ≥ 2 i n ≥ 30)}` (None gdy n < 30 albo brak zmienności eksportu);
   - `rank_cooling`: pokoje z `night` posortowane od najszybciej stygnących (lista entity_id);
   Pokój bez `night` i bez `solar` pominięty; None gdy żaden pokój nie został. Stałe `NIGHT_HOURS = (1, 5)`, `SOLAR_HOURS = (10, 14)`.
   OLS jednej zmiennej własnym kodem (bez numpy), SE = sqrt(σ²/Sxx), jak `cop_regression`.
3. `compute_report`: `report["rooms"] = room_dynamics(telemetry_room_samples(conn, zones, grid_key, tz))`, gdzie
   `zones = _entities(day_zone_temp_entities)`, `grid_key = settings.get("grid_power_entity") or None`; `data_gaps`: linia, gdy brak
   `rooms` („Brak dynamiki pokoi — za mało nocnych próbek przy bezczynnej pompie”) i stała uwaga, że zysk słoneczny liczony
   z eksportu do sieci to zastępnik (dolne ograniczenie PV).
Bez UI (zakładka „Analizy” po E7).

## Wykonawca (haiku-worker; paczka W1, jedna)
Worktree: `wt new /config/addons/heiko_predictive_control e6-w1` (plan commitowany PRZED `wt new`).
Kod: `heiko_predictive_control/heiko_predictive_control/analysis.py`; testy `heiko_predictive_control/tests/test_analysis.py`.
Test: `PYTHONPATH=. pytest tests/test_analysis.py -q --basetemp=/tmp/claude-950/s/849574129187/scratchpad/bt/e6w1` (z katalogu
`heiko_predictive_control/` repo; venv `/tmp/claude-950/s/983507643426/scratchpad/venv`; /dev/shm nie używać).
TDD, najpierw czerwone:
 (a) `telemetry_room_samples` na bazie w pamięci (schemat `telemetry`/`telemetry_keys`): para bezczynna wchodzi, para z
     `electrical_power` ≥ 50 nie, odstęp poza 600–1200 s nie, `export_kw` z dodatniej mocy sieci, None bez `grid_key`, brak klucza pokoju → pominięty;
 (b) `room_dynamics`: stała próbka nocna −0,1 K/h × 40 → `median_k_h` −0,1; n < 30 → `night` None;
     `solar` na danych syntetycznych `slope = 0,2·export` (n ≥ 30, zmienny eksport) → `k_h_per_kw` ≈ 0,2, `reliable` True;
     stały eksport → `solar` None; pokój bez danych pominięty; wszystko puste → None; `rank_cooling` w kolejności;
 (c) `compute_report` z pustą bazą nie wywala się, brak `rooms` + linie w `data_gaps`; z danymi w bazie `rooms` obecne.
`CHANGELOG.md`: wiersz w `[0.35.0] unreleased` → Added (po polsku, bez prefiksu „Dodane (Added):”).
DONE: nowe testy zielone, cały `test_analysis.py` zielony, diff tylko `analysis.py`, `test_analysis.py`, `CHANGELOG.md`.
NIE RÓB: zmian w `static/`, `web.py`, `telemetry.py`, `rooms.py`; bump wersji; push; dotykania żywej bazy i HA;
zapisów do pompy; nowych zależności; liczb z domu w repo.

## Test wsteczny (ja, po paczce)
Skrypt w scratchpadzie (`python3 -I`, kopia `mode=ro`): `room_dynamics(telemetry_room_samples(...))` na kopii prod;
liczby domu tylko do `/config/docs/ANALIZA_E6_pokoje.md`.

## Rollback
Etap niewdrożony: `git revert` commitów E6 na main (lokalny).
