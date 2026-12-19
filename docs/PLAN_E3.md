# PLAN E3 — dług z przeglądów 0.32.0 (add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy w trakcie
(testy używają fałszywych `writer`/`get_numeric`). Test `slot12_ab` id 16 jest na żywo: kod tylko w worktree → main,
nic nie jest wdrażane przed E8. Wersji (config.yaml/CHANGELOG nagłówek wydania) nie ruszać; wpisy do `[0.35.0] unreleased`.

Diagnoza (kod, bez uruchamiania na żywo):
1. `experiments.recover_on_start`: przy braku `test_resume` albo przerwie > `RESTART_MAX_GAP_MIN` wywołuje `_abort`,
   który zapisuje wartość wyjściową bez odczytu pompy → ręczna zmiana z przerwy ginie. (`tick` w tej samej sytuacji
   odczytuje i woła `_abort_manual`.)
2. `g13_view.timeline_view`, gałąź `status == "vacation"`: zapowiada docisk −3 zawsze; `vacation_exec` nie dociska,
   gdy stan urlopu (`vacation_state`, `vacation_exec.STATE_KEY`) ma `suspended_day == dziś` albo `tripped` z dziś.
3. `testkit/measures.kwh_hdd` pomija doby (HDD < 1, pokrycie < 90%, brak kWh) bez śladu w wyniku — `n` mówi tylko, ile
   zostało.
4. `experiments.tick`: po restarcie z `resume`, gdy crash nastąpił po zapisie kroku powrotnego (ostatni krok = wartość
   wyjściowa), a przed `step += 1`: `current == baseline != expected`, `uncounted` = True → przerwanie
   „zapis bez zaliczonego kroku” i utrata wyniku, choć test był skończony.
5. `weekly_report._kwh_hdd` zwraca None także przy Σ stopniodni = 0 (ciepły tydzień, są temperatury) → „brak danych”.

## W1 — paczka „ryzyko” (sonnet-worker): punkty 1 i 4, `experiments.py`
Worktree: `wt new /config/addons/heiko_predictive_control e3-w1`. Kod w `heiko_predictive_control/heiko_predictive_control/`,
testy w `heiko_predictive_control/tests/`. Test: `PYTHONPATH=. pytest tests/test_experiments.py tests/test_no_pump_writes.py -q --basetemp=/dev/shm/e3w1`
(z katalogu `heiko_predictive_control/` repo; venv jak w E2: `uv venv` + requirements.txt + pytest + pyyaml w scratchpadzie).
TDD: najpierw testy czerwone.
1. Punkt 1: `recover_on_start(conn, settings, now, writer=None, notify=None, get_numeric=ha_client.get_numeric_state)`.
   Gdy test z zapisami ma być przerwany (brak `test_resume` albo przerwa za długa/ujemna), a nie jest to
   `_only_awaits_dhw_log`: odczytaj `current = _current(target, settings, get_numeric)` (target jak w `tick`:
   `engine.writes_target(engine.frozen_def(test))[0]`). Jeśli `current` nie jest None i NIE jest „własny”
   (`_is_own(current, _expected(test), _last_writes(conn, test))` False, a `_count_uncounted`-owy wariant „uncounted”
   nie zachodzi) → `_abort_manual(...)` (bez zapisu). W każdym innym przypadku (odczyt None, wartość własna) zachowanie
   jak dziś (`_abort` z powrotem). `main.py:recover_tests` nie wymaga zmiany (domyślny `get_numeric`).
2. Punkt 4: w `tick`, gałąź `current != expected and uncounted`: jeśli niezaliczony krok jest ostatnim krokiem
   harmonogramu, jego wartość to `_baseline(test)` i `current == _baseline(test)` (pompa pokazuje powrót; ostatni zapis
   testu `ok`, niepotwierdzony tylko brakiem znacznika `NO_CONFIRMATION`) → zalicz krok (`UPDATE tests SET step = step + 1`,
   przeładuj `running_test`), `_resumed` jeśli `resume`, i idź dalej zwykłą ścieżką do `_complete` (wynik zostaje
   policzony). Pozostałe przypadki `uncounted` bez zmian. Nie zmieniaj `_count_uncounted` (jego pominięcie kroku
   powrotnego jest celowe dla `_abort`).
3. Testy: (a) restart po > 30 min z ręczną zmianą nastawy w przerwie → test przerwany jako „ręczna zmiana”, `writer`
   nie wołany; (b) ta sama przerwa, pompa ma wartość testu → powrót do wartości wyjściowej jak dziś; (c) odczyt None →
   powrót jak dziś; (d) crash po ostatnim zapisie powrotnym (krok niezaliczony, `current == baseline`) → test kończy się
   `done` z wynikiem, `writer` nie wołany; (e) crash przed ostatnim zapisem (current == wartość przedostatniego kroku) →
   jak dziś; (f) P0 (krotki) dla punktu 1.
4. `CHANGELOG.md`: w sekcji `[0.35.0] unreleased` 2 wiersze (Fixed) po polsku.
DONE: nowe testy zielone, `test_experiments.py` i `test_no_pump_writes.py` w całości zielone, diff tylko `experiments.py`,
`test_experiments.py`, `CHANGELOG.md`. NIE RÓB: zmian w `g13_*`, `vacation_*`, `testkit/*`, `weekly_report.py`; bump wersji;
push; zmiany `_count_uncounted`/`_abort`; dotykania żywej bazy ani HA.

## W2 — paczka (haiku-worker): punkty 2, 3, 5
Worktree: `wt new /config/addons/heiko_predictive_control e3-w2`. Testy: `PYTHONPATH=. pytest tests/test_g13_view.py
tests/test_timeline.py tests/test_testkit_measures.py tests/test_testkit_engine.py tests/test_weekly_report.py -q --basetemp=/dev/shm/e3w2`.
TDD. Pliki rozłączne z W1.
1. Punkt 2 (`g13_view.timeline_view`): w gałęzi `vacation` zwróć None (brak zapowiedzi docisku), gdy
   `dbm.get_setting(conn, vacation_exec.STATE_KEY)` ma `suspended_day == now.date().isoformat()` albo `tripped` prawdziwe
   (sprawdź w `vacation_exec` i `vacation.py`, czy `tripped` ma datę; jeśli nie ma — samo `tripped` wystarcza). Import
   `vacation_exec` późny, jeśli powstaje cykl. Test w `test_g13_view.py`: urlop aktywny + zwykły stan → pas jest;
   `suspended_day` dziś → None; `suspended_day` wczoraj → pas jest.
2. Punkt 3 (`testkit/measures.kwh_hdd`): dodaj do zwracanego dict klucz `skipped` = liczba dób z `days`, które już się
   zaczęły (`ctx.now is None or d.start <= ctx.now`) i zostały pominięte, oraz `skipped_days` (lista ISO dat). Bez zmiany
   `value`, `n`, `per_day`, bez bumpu `MEASURE_VERSIONS`. W `testkit/engine.py` obok `_idle_tail_warnings` dodaj
   `_skipped_hdd_warnings(arms)`: dla wariantu z `skipped > 0` ostrzeżenie „Wariant X: pominięto N dób w kWh/HDD (dd.mm, …;
   za ciepło albo za mało danych o temperaturze)”; dołącz do listy `warnings` (werdykt bez zmian). Testy w
   `test_testkit_measures.py` i `test_testkit_engine.py`.
3. Punkt 5 (`weekly_report.py`): rozróżnij brak temperatur od zerowych stopniodni. `_kwh_hdd` zwraca też powód (np.
   krotka `(value, reason)` z reason `"no_temp"`/`"zero_hdd"`/None) albo `_summary` dostaje `hdd_reason`; w `_message`
   „Na stopniodzień: brak danych” tylko przy `no_temp`, a przy `zero_hdd` „Na stopniodzień: bez grzania (0 stopniodni)”.
   Zachowaj `_line`: None → linia pomijana nie dotyczy tego wiersza. Testy w `test_weekly_report.py`.
4. `CHANGELOG.md`: w `[0.35.0] unreleased` 3 wiersze po polsku (po jednym na punkt). Konflikt z W1 w tym pliku =
   rozwiązuje rodzic przy `wt land`.
DONE: nowe testy zielone, wymienione pliki testów w całości zielone, diff tylko `g13_view.py`, `testkit/measures.py`,
`testkit/engine.py`, `weekly_report.py`, ich testy i `CHANGELOG.md`. NIE RÓB: `experiments.py`, bumpu wersji, push,
zmian w kodzie sterującym pompą.

## Weryfikacja etapu (rodzic, po `wt land` obu paczek)
Pełny zestaw: `PYTHONPATH=. pytest tests -q --basetemp=/dev/shm/e3` plik po pliku, jeśli /dev/shm się zapycha (było 1701
zielonych). Verifier osobno dla W1 i W2 (BASELINE z `git status --short`).

## Rollback
Commity etapu są lokalne i niewdrożone: `git revert`/reset do `5721252`. Na żywo nic się nie zmienia do E8
(add-on 0.34.0, integracja 1.16.0).
