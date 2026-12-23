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

**Wykonawca E1** (sonnet-worker, jedna paczka, „ryzyko”: zapisy do pompy). Ścieżki od `heiko_predictive_control/`.
- Pliki: `heiko_predictive_control/{g13_exec,vacation_exec,tail_cut}.py`, `heiko_predictive_control/testkit/schema.py`
  i testy tych modułów w `tests/`. Każdy punkt 1–4, 15: najpierw test czerwony, potem poprawka.
- 1: `g13_exec._run` przy `vacation_state.base != None` nic nie robi (też przy wyłączonym G13). Klucz z bazy
  (import `vacation_exec` z `g13_exec` byłby cykliczny).
- 2: `_return_to_auto`: `raw` trybu znany i różny od kodów `dhw`/`auto` → bez zapisu; `forced`/`alerted` False,
  `pause_until` jak po udanym powrocie, `last.reason` mówi o ręcznej zmianie. Dotyczy też `recover_on_start`.
- 3: `vacation_exec`: `dhw_active`, odczyt CWU != `dhw_target()`, brak `restore_pending("dhw")`, brak testu
  piszącego, brak wiersza CWU czekającego na potwierdzenie → jeden zapis na dobę przez `_dhw_write`
  + powiadomienie; dzień zapisywany w stanie PRZED zapisem, klucz w `_DHW_KEYS`; błąd zapisu też zużywa dobę.
- 4: `testkit/schema.py`: niepusty `abort.sustained_cold` → błąd walidacji (działa próg globalny); `{}` przechodzi.
  W żywej bazie żadna definicja go nie ma (sprawdzone 23.12).
- 15: `tail_cut`: własna blokada na całe `run`/`recover_on_start`; `experiments._lock` zwolniona na czas `sleep`
  w `_set_mode` i wzięta z powrotem (także po wyjątku). Test, który RUSZYŁ w trakcie czekania → żadnych dalszych
  zapisów trybu (ani drugiej próby, ani awaryjnego `auto`); wiersz dziennika nie zostaje z NULL. Test, który
  trwał już przed zapisem (powód „trwa test”), nie blokuje powrotu do Auto.
- Komenda: `python3 -m pytest tests/test_tail_cut.py tests/test_g13_exec.py tests/test_vacation_exec.py
  tests/test_testkit_schema.py tests/test_testkit_defs.py tests/test_testkit_compat.py tests/test_experiments.py
  tests/test_no_pump_writes.py tests/test_main_wiring.py -q --basetemp=<scratchpad>/e1` (z katalogu `heiko_predictive_control`).
- DONE: komenda zielona; raport: dla każdego punktu test i czy był czerwony przed poprawką, liczba testów z pytest.
- NIE RÓB: punktów 5–14 i 16–19, wersji/CHANGELOG, commitów, pushy, nowych miejsc zapisu do pompy.

**E2. Dane i testy** (`experiments.py`, `testkit/`, `costs.py`, `telemetry.py`)
5. Wiersz `pump_writes` powstaje przed wywołaniem HA (bez potwierdzenia), po błędzie `ok=0`; po awarii rozstrzyga
   go zwykłe potwierdzanie. Sprawdzić, że obejmuje też tryb pompy (ogon potwierdza sam).
6. Test ogona A/B pokazuje doby A bez żadnego cięcia; gdy w żadnej dobie A nie cięto → brak rozstrzygnięcia.
7. Pokrycie doby w `kwh_hdd` liczone z odstępów danych tej doby, nie z bieżącego `cycle_interval_min`.
8. Koszt „dziś”: udział PV sumowany z wierszy, bez przybliżenia.
16. Retencja `battery_mix` obok retencji telemetrii (`telemetry.py:306`); okres nie krótszy niż okno backfillu.
17. Uszkodzony `def_json` nie przerywa ticku ani G13: log, jedno powiadomienie, test zakończony z przywróceniem
    nastaw z dziennika.

**Wykonawca E2** (sonnet-worker, jedna paczka, „ryzyko”: dziennik zapisów do pompy). Ścieżki od `heiko_predictive_control/`.
- Pliki: `heiko_predictive_control/{experiments,costs,day_summary,telemetry}.py`, `testkit/{engine,measures}.py`,
  w `tail_cut.py` tylko to, co wymusi punkt 5, i testy w `tests/`. Każdy punkt 5–8, 16, 17: najpierw test czerwony.
- 5: `_write` i `_write_mode`: wiersz (`ok=1`, `confirmed_at` NULL) zapisany i zacommitowany PRZED wywołaniem HA;
  odmowa → `ok=0`; wyjątek writera → `ok=0` i wyjątek dalej; „supersede” jak dziś. Testy awarii w trakcie zapisu
  (writer rzuca `BaseException`): pompa przyjęła i nie przyjęła — test A/B kończy się powrotem do wartości
  wyjściowej, nie „ręczną zmianą”. `_confirm_writes` dla `MODE_WRITE_ID`: bez odczytu HA i bez powiadomienia,
  po `CONFIRM_MIN` → `NO_CONFIRMATION` (ogon potwierdza sam; zostają tylko sieroty po awarii).
- 6: wariant z `tail_cut_enabled` i niepustym `tail_cuts.per_day` samych zer → `verdict.winner` None,
  `confidence` None, powód „w żadnej dobie wariantu … nie odcięto ogona”. Ostrzeżenie o dobach bez cięcia już jest.
- 7: `_outdoor_coverage`: krok = mediana odstępów wszystkich cykli heiko w oknie (ograniczona do 1–60 min),
  nie `cycle_interval_min`; mniej niż 2 cykle → 0.
- 8: `day_summary.public` oddaje też `pv_kwh` i `pv_known_kwh`; `costs._from_public` sumuje z nich
  (bez mnożenia `pv_share × kwh`).
- 16: `telemetry.apply_retention` kasuje też `battery_mix` starsze niż 30 dni (stała; `ts` to naiwny czas
  lokalny; test pilnuje, że ≥ `dhw_cycles.BACKFILL_DAYS` + 1).
- 17: `engine.frozen_def` przy uszkodzonym `tests.def_json` (zły JSON albo nie obiekt) nie rzuca: definicja jak dla
  starego wiersza + `corrupt: True`. Trwający test z taką definicją (`tick`, `recover_on_start`, `abort`): cel
  wyprowadzony z encji w `pump_writes` tego testu, zastępcza definicja zapisana do `def_json`, potem zwykłe
  przerwanie z przywróceniem (`_abort`; odczyt niebędący wartością testu → `_abort_manual`, bez zapisu),
  jedno powiadomienie. Test bez zapisów → samo zakończenie. G13, ogon i panel działają dalej.
- Komenda (z `heiko_predictive_control/`): `python3 -m pytest $(ls tests/test_*.py | grep -E
  'experiments|testkit|testdefs|costs|day_summary|telemetry|tail|ogon|g13|vacation_exec|web|no_pump|main_wiring')
  -q --basetemp=<scratchpad>/e2`.
- DONE: komenda zielona; raport: dla każdego punktu test i czy był czerwony przed poprawką, liczba testów z pytest.
- NIE RÓB: punktów 9–14 i 18–19, wersji/CHANGELOG, commitów, pushy, nowych miejsc zapisu do pompy.

**E3. Panel i powiadomienia**
9. Tytuł i treść powiadomień o niepotwierdzonym zapisie według źródła (urlop / G13 / test).
10. `analyzers/dhw.py`: nazwa taryfy z danych, nie „G12w”.
11. `static/options.js`: powód błędu zapisu; wyczyszczone pole liczbowe wraca do domyślnej.
12. Nieudany powrót do Auto: ponowne powiadomienie co godzinę, dopóki trwa.
13. Brak encji potrzebnej do odcinania: ostrzeżenie w logu i stan na kaflu (raz, nie co minutę).
14. „Od kiedy jest podział na źródła” także dla podłogi i AC.

**Wykonawca E3** (sonnet-worker, jedna paczka). Ścieżki od `heiko_predictive_control/`.
- Pliki: `heiko_predictive_control/{experiments,advisor,tail_cut,tail_cut_view,costs,web,main,db}.py`,
  `analyzers/{__init__,dhw}.py`, `static/{app,options,koszty,tail_cut}.js` i testy w `tests/`. Każdy punkt z testem.
- 9: `_confirm_writes` — tytuł i treść według źródła wiersza. `test_id` niepuste → tytuł `_title(<wiersz testu>)`
  (także slot 52 i CWU, dziś „Doradca”/„tryb urlopowy”), treść „przywrócenia …” jak dziś. `test_id` puste,
  przesunięcie: id == `vacation_state.last_write_id` → urlop (`vacation_exec` TITLE, „tryb urlopowy”);
  == `g13_peak_state.last_write_id` → G13 (`g13_exec.TITLE`); inne → „Heiko: zapis do pompy”, bez nazwy trybu.
  CWU bez testu → urlop; slot 52 bez testu → Doradca. Stałe bez importu cyklicznego.
- 10: `dhw_peak_share` oddaje też `tariff` (nazwa z `feed` z próbki w szczycie, najnowszej); `analyzers/dhw.py`
  pisze „szczyt <nazwa>”, a bez nazwy „szczyt taryfy”. Żadnego „G12w” na sztywno w tekście.
- 11: `HPC.postJSON` przy błędzie dołącza `errors` z odpowiedzi; `options.js` pokazuje powód i nie kasuje komunikatu
  błędu po 3 s. Puste pole liczbowe wysyła `null`; serwer: `null` = powrót do domyślnej — wartość z opcji add-onu
  (`_options_from_env`, ta sama co seed), a gdy klucza tam nie ma, usunięcie wiersza z `settings`. Dotyczy tylko
  kluczy liczbowych (`SETTING_RANGES` i liczbowe opcje add-onu); `null` dla innych kluczy → błąd 400.
- 12: `tail_cut`: zamiast `alerted` (bool) chwila ostatniego powiadomienia; nieudany powrót do Auto powiadamia
  ponownie co 60 min, dopóki trwa. Po udanym powrocie/końcu cięcia znacznik znika. Sposób i liczba zapisów
  trybu bez zmian.
- 13: `tail_cut._run`: brakujący odczyt (tryb pracy, Tc, nastawa wody, tryb pompy, temperatura pokoi) trafia do
  stanu `missing` także wtedy, gdy inny powód zeruje licznik; `logger.warning` tylko przy zmianie listy, po
  powrocie odczytów lista znika (tak samo przy wyłączonym trybie i w czasie testu). `tail_cut_view` oddaje
  `missing`, kafel (`tail_cut.js`) w stanie „czuwa” pisze, którego odczytu brak. Logika cięcia bez zmian.
- 14: `costs._coverage`: `sources_from` także dla `floor` (`v` ≥ 2) i `ac` (`v` ≥ 4); `koszty.js` pokazuje je jak CWU.
- Komenda (z `heiko_predictive_control/`): `python3 -m pytest $(ls tests/test_*.py | grep -E
  'experiments|testkit|advisor|tail|ogon|costs|weekly|web|g13|vacation|_js|no_pump|main_wiring|dhw_slot')
  -q --basetemp=<scratchpad>/e3`.
- DONE: komenda zielona; raport: dla każdego punktu 9–14 pliki i test, liczba testów z pytest.
- NIE RÓB: punktów 18–19, wersji/CHANGELOG, commitów, pushy, nowych miejsc zapisu do pompy, zmian kiedy i co
  add-on zapisuje do pompy.

**E4. Porządki**
18. `pyyaml` w zależnościach testów, tak by `test_rooms.py` działał w pełnym przebiegu.
19. `settings_float` zamiast dwóch `_num`; wspólny alert epizodu (bez zmiany treści); opcje `cop_drop_alert_pct`
    i `model_drift_k` w `config.yaml` wg wzorca sąsiednich. Cache `cop_trend.section` i N+1: najpierw pomiar czasu
    widoku; zmiana tylko gdy > 200 ms, inaczej „nie warto” w ROADMAP.

**Pomiar E4 (23.12, przed zmianą).** `cop_trend.section` 1,7 s, ale liczy się tylko w tle (widok czyta gotowy raport
z bazy, `/api/report` ≈ narzut HTTP) → cache nie warto. `savings.build` 1,2–1,7 s i `forecast_view.build` 1,3–1,8 s:
to nie N+1 (100–170 zapytań SQL, ≈ 0,1 s), czas idzie na agregację w Pythonie w `costs.build`, a wynik trzyma cache
warstwy web → N+1 nie warto. Bez zmian w kodzie.

**Wykonawca E4** (sonnet-worker, jedna paczka). Ścieżki od `heiko_predictive_control/`.
- 18: nowy `requirements-test.txt` (`-r requirements.txt`, `pytest`, `pyyaml`); `requirements.txt` i `Dockerfile` bez zmian.
  Pełny przebieg: `uv run --no-project --python 3.12 --with-requirements requirements-test.txt python -m pytest`
  — komendę dopisać komentarzem w tym pliku.
- 19a: `db.settings_float(settings, key, default)` (`None`/brak → domyślna) zamiast `_num` w `g13_exec.py`
  i `vacation_exec.py`; `day_extras.py` importuje z `db`.
- 19b: nowy `heiko_predictive_control/episode.py` — wspólna końcówka `cop_trend.check` i `forecast_view.drift_check`
  (koniec epizodu, jedno powiadomienie, brak `notify_service` albo nieudane powiadomienie → ponowienie). Treści
  powiadomień i logów, klucze stanu i zwracane wartości bez zmian. `comfort.py` bez zmian.
- 19c: opcje `cop_drop_alert_pct` i `model_drift_k` wg wzorca sąsiednich: `config.yaml` (options + schema `float`,
  z komentarzem), `run.sh`, `main._options_from_env`; domyślne = `DEFAULT_DROP_PCT` / `DEFAULT_DRIFT_K`.
  Testy: seed daje liczby, `null` z Opcji wraca do domyślnej.
- Komenda (z `heiko_predictive_control/`): pełny przebieg z 18 dla plików pasujących do
  `rooms|g13|vacation|cop_trend|forecast|day_extras|web|main_wiring|no_pump|db`, z `--basetemp=<scratchpad>/e4`.
- DONE: komenda zielona razem z `test_rooms.py`; raport: pliki per punkt, liczba testów z pytest.
- NIE RÓB: wersji/CHANGELOG, commitów, pushy, zmian w zapisach do pompy, cache ani przeróbek `costs.build`.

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
- E1 (2026-12-23): zrobione — punkty 1, 2, 3, 4, 15; wszystkie odtworzone testem; 512 testów modułów zielonych,
  verifier APPROVE. Na żywo dopiero po wydaniu (E5). Następny: E2.
  - W E2 przy punkcie 5: `_confirm_writes` ma pomijać `MODE_WRITE_ID` (po zwolnieniu blokady `tick` widzi wiersz
    trybu z NULL i pyta HA o nieistniejącą encję).
  - Przed E5: sprawdzić pełny zestaw testów — verifier: z `--ignore=tests/test_rooms.py` nie skończył się w 600 s
    (nieustalone, czy wolny, czy wisi, i czy tak samo przed E1).
  - Poza zakresem, do raportu końcowego: ręczna zmiana trybu w czasie czekania nadal może zostać nadpisana
    (druga próba w `_set_mode`, awaryjne `auto` po niepotwierdzonym CWU); po wyłączeniu urlopu test `coexist`
    wstrzymuje G13 do końca testu; niepotwierdzony startowy zapis CWU zużywa dobowe przywrócenie.
- E2 (2026-12-23): zrobione — punkty 5, 6, 7, 8, 16, 17; odtworzone testem; ok. 920 testów modułów zielonych
  (+129 `test_web.py`). Verifier dał REJECT (awaria na drugim zapisie pary P0 → fałszywa „ręczna zmiana”),
  poprawione w `_is_uncounted` z testem. Następny: E3.
  - Do raportu końcowego: po awarii zapisu, którego pompa nie przyjęła, test nie ponawia kroku, tylko po
    10 min przerywa z przywróceniem; `BaseException` bez restartu nadal może dać „ręczną zmianę”;
    `_abort_corrupt` przy braku odczytu przywraca bez sprawdzenia ręcznej zmiany.
- E3 (2026-12-23): zrobione — punkty 9–14 (commit 2ba59d4). 1243 testy modułów zielone, po poprawce nazw w
  komunikacie przywrócenia `test_experiments.py` 198 zielonych, verifier APPROVE. Testy E3 pisane razem z poprawką
  (bez czerwonego przebiegu). Panel w przeglądarce do sprawdzenia w E5. Następny: E4.
  - Do raportu końcowego: po zapisie pustego pola w Opcjach domyślna wartość pojawia się dopiero po przeładowaniu.
- E4 (2026-12-23): zrobione — punkty 18, 19 (commit 40015f6). 525 testów modułów zielone (razem z `test_rooms.py`),
  verifier APPROVE. Cache `cop_trend.section` i N+1: nie warto (pomiar wyżej). Następny: E5 (wydanie).
  - Do E5: pełny przebieg komendą z `requirements-test.txt` (w tle, może trwać > 10 min); po aktualizacji sprawdzić,
    że add-on wstał z nowymi opcjami `cop_drop_alert_pct`/`model_drift_k`.
  - Do raportu końcowego: `costs.build` liczy się dwa razy w `savings`/`forecast_view` (ok. 0,8 s każde, pod cache web).
- E5a (2026-12-23): zrobione — pełny zestaw 2037 zielonych (20 s na `/dev/shm`; wcześniejsze „zawieszenie” to fsync),
  `simplify` (commit 3e09c60) i `code-review` + 3 recenzentów: nic blokującego, bezpieczeństwo bez znalezisk.
  Poprawione: opcje `cop_drop_alert_pct`/`model_drift_k` edytowalne w panelu (po pierwszym starcie opcje add-onu
  nie nadpisują bazy), werdykt testu ogona z dwoma wariantami włączonymi, `cycle_interval_min: int(1,60)`.
  Następny: E5b — `release` 0.39.0, weryfikacja na żywo (panel: Opcje z nowymi polami, koszty, kafel ogona),
  zamknięcie ROADMAP i notatka pamięci. Nie w 23:30–00:30.
  - Do raportu końcowego (nieblokujące, bez zmian w 0.39.0): ręczna zmiana trybu w czasie 70 s czekania ogona może
    zostać nadpisana; ręczna zmiana trybu kończy cięcie bez powiadomienia; `_abort_corrupt` bez odczytu przywraca
    bazę; G13 stoi bez komunikatu, dopóki `vacation_state.base` nieoddane; sierota zapisu trybu bez ostrzeżenia w logu;
    po wyczyszczeniu pola w Opcjach wartość widać po przeładowaniu; `costs.build` liczone dwa razy.
- E5b (2026-12-23): zrobione — 0.39.0 wydane i zainstalowane z backupem add-onu. Na żywo: opcje `cop_drop_alert_pct`/`model_drift_k`
  (15 / 1,5) przeszły walidację i są w Opcjach; Koszty i Pulpit (390 px, kafel ogona) bez błędów konsoli; log bez ERROR,
  jedyne WARNING (timeout HA API, 16:48) sprzed aktualizacji; od aktualizacji zero zapisów do pompy. Test P0 A/B (id 17)
  przetrwał restart, pierwszy krok 24.12 00:00. Urlop i cięcie ogona na żywo nieaktywne — potwierdzają je testy.
  **Roadmapa zamknięta.**
