# Heiko 0.39.0 — naprawa wszystkich 19 drobnych długów

## Context
Przegląd z 23.12 znalazł w add-onie Heiko 0.38.0 19 długów: błędy sterowania, liczb i komunikatów oraz porządki.
Decyzja usera: naprawić wszystkie, w **jednym wydaniu 0.39.0**. Lista z `plik:linia`:
`/home/claude/docs/HANDOFF_heiko_dlugi_2026-12-23.md` (z samego czytania kodu — nic nie odtworzone testem).

Decyzje usera:
- CWU na urlopie: gdy coś zmieni nastawę, add-on przywraca ją **najwyżej raz na dobę** i powiadamia.
- Własny próg `abort.sustained_cold` w definicji testu: **odrzucać przy walidacji** (działa próg globalny).

Repo: `/config/addons/heiko_predictive_control`, kod w `heiko_predictive_control/heiko_predictive_control/`,
testy w `heiko_predictive_control/tests/`.

## Zasady dla każdego punktu
- Błąd zachowania lub liczb (1–8, 15, 17): najpierw test, który go odtwarza. Nie odtwarza się → nie zmieniam
  kodu, wpisuję „nieaktualne” z uzasadnieniem w ROADMAP.
- Wykonawca: `sonnet-worker` w worktree (`wt new`), po nim `verifier`. Etapy po kolei (wspólne pliki).
- Zapisy do pompy nadal tylko przez `experiments` (`tests/test_no_pump_writes.py`). Testy z `--basetemp` w scratchpadzie.

## Etapy
**E0.** Plan → `docs/ROADMAP_0_39.md` (kroki, rollback), potem `stage-end`.

**E1. Sterowanie** (`g13_exec.py`, `vacation_exec.py`, `tail_cut.py`, `testkit/schema.py`)
1. G13 po wyłączeniu urlopu: nie rusza krzywej, dopóki stan urlopu ma `base` (urlop jeszcze jej nie oddał).
2. `_return_to_auto`: gdy tryb to ani CWU, ani Auto (zmiana ręczna) — bez zapisu; kończę cięcie, pauza, ślad w `last`.
3. `vacation_exec`: przy `dhw_active` i nastawie innej niż `dhw_target()` jeden zapis na dobę (`experiments._write`,
   jak `_dhw_write`) + powiadomienie; nie podczas testu ani `restore_pending`.
4. Walidacja odrzuca niepuste `abort.sustained_cold`. Najpierw sprawdzam definicje wbudowane i zapisane w bazie.
15. Czekanie 2×70 s poza `experiments._lock`: ogon dostaje własną blokadę, wspólna tylko na zapis i bazę. Po
    ponownym wzięciu blokady: ruszył test → żadnych dalszych zapisów trybu (test na ten przypadek).

**E2. Dane i testy** (`experiments.py`, `testkit/`, `costs.py`, `telemetry.py`)
5. Wiersz `pump_writes` powstaje przed wywołaniem HA (bez potwierdzenia), po błędzie `ok=0`; po awarii rozstrzyga
   go zwykłe potwierdzanie. Sprawdzić, że obejmuje też tryb pompy (ogon potwierdza sam).
6. Test ogona A/B pokazuje doby A bez żadnego cięcia; gdy w żadnej dobie A nie cięto → brak rozstrzygnięcia.
7. Pokrycie doby w `kwh_hdd` liczone z odstępów danych tej doby, nie z bieżącego `cycle_interval_min`.
8. Koszt „dziś”: udział PV sumowany z wierszy, bez przybliżenia.
16. Retencja `battery_mix` obok retencji telemetrii (`telemetry.py:306`); okres nie krótszy niż okno backfillu.
17. Uszkodzony `def_json` nie przerywa ticku ani G13: log, jedno powiadomienie, test zakończony z przywróceniem
    nastaw z dziennika.

**E3. Panel i powiadomienia**
9. Tytuł i treść powiadomień o niepotwierdzonym zapisie według źródła (urlop / G13 / test).
10. `analyzers/dhw.py`: nazwa taryfy z danych, nie „G12w”.
11. `static/options.js`: powód błędu zapisu; wyczyszczone pole liczbowe wraca do domyślnej.
12. Nieudany powrót do Auto: ponowne powiadomienie co godzinę, dopóki trwa.
13. Brak encji potrzebnej do odcinania: ostrzeżenie w logu i stan na kaflu (raz, nie co minutę).
14. „Od kiedy jest podział na źródła” także dla podłogi i AC.

**E4. Porządki**
18. `pyyaml` w zależnościach testów, tak by `test_rooms.py` działał w pełnym przebiegu.
19. `settings_float` zamiast dwóch `_num`; wspólny alert epizodu (bez zmiany treści); opcje `cop_drop_alert_pct`
    i `model_drift_k` w `config.yaml` wg wzorca sąsiednich. Cache `cop_trend.section` i N+1: najpierw pomiar czasu
    widoku; zmiana tylko gdy > 200 ms, inaczej „nie warto” w ROADMAP.

**E5. Wydanie** (bez dodatkowych pytań): pełne testy → `simplify` → `code-review` → `release` 0.39.0
(`heiko_predictive_control/config.yaml`, CHANGELOG, opublikowane wydanie, aktualizacja w Supervisorze z backupem
add-onu; nie w 23:30–00:30).

## Weryfikacja
- Każdy etap: testy zmienionych modułów; przed wydaniem pełny zestaw raz.
- Na żywo: wersja 0.39.0, log add-onu bez błędów po kilku tickach, panel (Opcje, koszty, kafel ogona) w
  przeglądarce z konsolą; `pump_writes` bez nieoczekiwanych zapisów.
- Urlop i odcinanie ogona są rzadko aktywne — ich zachowanie potwierdzają testy, nie włączam ich na próbę.

## Rollback
Powrót do 0.38.0 z backupu add-onu (obejmuje bazę); w repo `git revert` commitów etapu.

## Status
- E0 (2026-12-23): zrobione — plan zapisany w repo. Następny: E1.
