# Heiko Predictive Control 0.37.0: odporność zadań, lżejsza baza, serwer WWW

## Context

Przegląd z 19.12: baza ma 17,4 MB i rośnie o ok. 0,2 MB/dobę (ok. 95 MB za rok). Logika działa (w logach 72 h
zero błędów), ale:
- w `run_heiko` (`main.py`) wywołania `comfort.comfort_alarm` i `comfort.standby_alarm` nie mają własnego `try`,
  więc wyjątek w alarmie przerywa publikację MQTT całego cyklu (sensory w HA przestają się odświeżać);
- ok. 25 zadań harmonogramu w `main.py` powtarza schemat „otwórz bazę → try → logger.exception → close”;
- 71% wierszy pętli B (`cycles`, loop='attic') to bezczynność (fazy `poza_oknem`/`czeka`/`brak_dnia_roboczego`,
  moc ≤ 50 W), zapisywana co 5 min;
- UI chodzi na serwerze deweloperskim Flaska (ostrzeżenie w logu);
- z code-review 0.36.0 zostały: brak filtra `COP_SINCE` w `_telemetry_cop_samples` i dwa teksty w `data_gaps`.

Decyzje usera (19.12): bezczynność zapisywana **1 wiersz/h**; **waitress** tak; **wydanie od razu**, bez czekania
na koniec testu `slot12_ab` (id 16, doby 15–28.12).

Efekt: alarm nie zatrzyma cyklu, `main.py` krótszy, przyrost bazy mniejszy o ok. 15–20 MB/rok, bez ostrzeżenia
serwera; test `slot12_ab` przeżywa wydanie.

## Repo i zasady

- Repo `/config/addons/heiko_predictive_control` (PUBLICZNE, gałąź `main`, HEAD 932f158), kod w
  `heiko_predictive_control/heiko_predictive_control/`, testy `heiko_predictive_control/tests/`.
- Pierwszy krok: skopiować ten plan do `docs/ROADMAP_0_37.md` (+ `docs/PLAN_0_37_E<n>.md` dla etapów z Wykonawcą).
- Workery w worktree (`wt new`, notatka `reference_worktree_workflow`), skill `addon-conventions`, `tdd`.
- Testy: `cd <wt>/heiko_predictive_control && python3 -m pytest tests/<plik> -q --basetemp=/dev/shm/hpc`
  (plik po pliku; `test_analysis` ~160 s → w tle). Pełny zestaw raz przed wydaniem.
- Nie ruszać: `experiments.py`, `testkit/`, `tail_cut.py`, zapisy do pompy (`g13_exec`, `vacation_exec`) —
  trwa test `slot12_ab`. `test_no_pump_writes.py` musi zostać zielony.
- Przed pushem grep na prywatne dane (wzorzec w notatce pamięci add-onu) = 0 trafień.

## Etapy

### E1. Wspólny wrapper zadań + izolacja alarmów (`main.py`) — haiku-worker
Wykonawca:
- `main.py`: wewnątrz `main()` helper `db_job(label)` (dekorator, `functools.wraps` — `test_main_wiring` szuka
  zadań po `__name__`): otwiera `dbm.get_conn(db_path)`, woła funkcję z `c`, `logger.exception("%s nieudane", label)`,
  zawsze `close()`. Przepisać na niego zadania o schemacie try/except/close (`run_heiko`, `run_attic`,
  `bootstrap_model`, `peak_baseline`, `refit_model`, backfille, `run_tests`, `run_g13_peak`, `run_vacation`,
  `run_tail_cut`, `run_dhw_eta`, …). Zadania z inną logiką błędów zostawić bez zmian i wypisać w raporcie.
  Treść logów błędów bez zmian (te same komunikaty).
- Helper `guard(label, fn, *args)` → `try: fn(*args) except Exception: logger.exception(label)`. W `run_heiko`
  owinąć nim `comfort_alarm`, `standby_alarm`, `pump_errors.check`, `day_anomaly.check` (zastępuje dwa istniejące
  try). Publikacja MQTT musi pójść nawet przy wyjątku w alarmie.
- Testy (`tests/test_main_wiring.py`): (a) `comfort_alarm` rzuca → `publish_values` i tak wywołane;
  (b) to samo dla `standby_alarm`; (c) wyjątek w zadaniu → połączenie zamknięte, wyjątek nie wychodzi z zadania;
  istniejące 4 testy zielone.
- DONE: `test_main_wiring.py` + `test_no_pump_writes.py` zielone; `grep -c "get_conn(" main.py` spada z 26 do kilku.
- NIE RÓB: zmian kolejności/odstępów zadań w harmonogramie, zmian w modułach poza `main.py` i testem.

### E2. Rzadszy zapis bezczynnej pętli B — sonnet-worker (ryzyko: energia/koszt)
Wykonawca:
- `cycle.py` (`run_attic_cycle`, ok. l. 438–480):
  - całkowanie mocy liczy `dt_h` od ustawienia `attic_last_cycle_ts` (zapisywanego co cykl), a nie od
    `dbm.latest_cycle(conn, "attic")` — inaczej przy wierszu sprzed 60 min `dt_h` obcina się do 0,5 h;
  - „bezczynny” = faza ∈ {`poza_oknem`, `czeka`, `brak_dnia_roboczego`} AND `ac_power_w` ≤ `AC_ON_MIN_W`
    (lub None) AND `window_open`=0 AND `wrote`=0 AND brak zdarzeń/poleceń AND ta sama faza co ostatni zapisany
    wiersz AND od ostatniego zapisanego wiersza < 60 min − połowa interwału cyklu (stała `ATTIC_IDLE_ROW_MIN=60`);
  - bezczynny cykl nie robi `insert_cycle`; jego `attic_energy_kwh` i `attic_cost_pln` dodaje do ustawienia
    `attic_pending` {kwh, pln}; następny zapisany wiersz dostaje swoje + zaległe i zeruje `attic_pending`;
  - zwracany `result` (MQTT) bez zmian, także dla cykli niezapisanych.
- `stats.py` `_attic_summary`: `ac_on_h` i `window_open_h` z czasu trwania wiersza
  (`min(t_next − t, 3600 s)`, ostatni wiersz = interwał cyklu), nie z mediany kroku. `_heiko_summary` bez zmian.
- Testy (`test_attic_cycle.py`, `test_stats.py`): 12 bezczynnych cykli co 5 min → 1 wiersz; zmiana fazy,
  moc > 50 W, okno, zapis do AC → wiersz od razu; suma energii z dnia z pominięciami = suma bez pominięć
  (`attic_today_totals`); `dt_h` po pominięciach = 5 min; podsumowanie godzin dla mieszanych kroków.
- DONE: `test_attic_cycle.py`, `test_attic.py`, `test_stats.py`, `test_web.py` zielone.
- NIE RÓB: zmian decyzji sterowania (`attic.py`), migracji/kasowania starych wierszy, zmian w pętli A.
- Znane i akceptowane: w bezczynności `latest_cycle('attic')` w UI (`web.py` l. 208/237/363) może mieć do 60 min
  (faza się nie zmieniła z definicji); energia czuwania z ostatniej godziny przed północą trafia do następnej doby
  (rzędu 0,01 kWh).

### E3. waitress zamiast `app.run()` — robię sam (3 edycje)
- `requirements.txt`: `waitress>=3.0`.
- `main.py`: funkcja modułowa `_serve(app)` z importem w środku: `from waitress import serve;
  serve(app, host="0.0.0.0", port=8101, threads=8)`; `main()` woła `_serve(app)` zamiast `app.run(...)`.
  Import w funkcji → testy nie potrzebują waitress lokalnie.
- `test_main_wiring.py`: `_start_main` podmienia `main._serve` (zamiast `FakeApp.run`).
- Ryzyko: `request.stream.read` (upload, `web.py` ~l. 776) i wątki raportów (`threading.Thread`) — sprawdzić na żywo.

### E4. Pozostałości z review 0.36.0 (`analysis.py`) — robię sam
- `_telemetry_cop_samples`: `AND c.ts >= ?` z `int(COP_SINCE.timestamp())` (dziś starszych próbek nie ma, więc
  wynik bez zmian; zabezpieczenie na przyszłość) + test: próbka sprzed `COP_SINCE` pomijana.
- Dwa teksty `data_gaps`: najpierw ustalić dokładne brzmienie zarzutu z code-review 0.36.0 (transkrypt sesji 19.12:
  `grep -l data_gaps ~/.claude/projects/-config/*.jsonl`). Kandydaci: zdanie o „starszym COP pominiętym” (prawdziwe
  dopiero po filtrze) i zdanie o modelu podłogi. Gdy zarzutu nie da się odtworzyć — pomijam i zgłaszam w raporcie.
- Test: `test_analysis.py -k "gaps or cop"`.

## Wydanie (od razu po E4, decyzja usera)

`simplify` → `code-review` (+ równolegle silent-failure-hunter, pr-test-analyzer, security general-purpose;
repo + `932f158..HEAD`) → poprawki → `release`:
- bump `config.yaml` `version: "0.37.0"` (plik czytany przez Supervisora), `CHANGELOG.md`, pełne testy,
  grep prywatnych danych, push `main`, `gh release create v0.37.0` (nie draft), `ha_manage_app check_updates` →
  `update` (w auto-mode może wymagać zatwierdzenia przez usera).
- **Okno wydania: nie między 23:30 a 00:30** (krok testu o północy). Wcześniej dwa wydania (0.32.1, 0.33.4)
  przeżyły restart bez przerwania testu.

## Weryfikacja na żywo

1. Test `slot12_ab` id 16 dalej `w_toku` (zakładka Testy / tabela `tests`), log bez ERROR po starcie.
2. Log startu: brak „development server”, UI przez ingress działa: Pulpit, Analizy, Testy, upload na stronie,
   która go ma; raport D1 w tle się kończy.
3. Po ≥ 2 h: `SELECT phase, count(*) FROM cycles WHERE loop='attic' AND ts >= <start>` — bezczynne fazy ~1/h;
   `sensor.heiko_predictive_control_ac_poddasze_ostatni_cykl` odświeża się co 5 min (watchdog HA nietknięty).
4. Następny dzień roboczy 8–16: energia poddasza z `attic_today_totals` vs licznik AC w HA (różnica < 2%),
   wiersze co 5 min w oknie pracy.
5. Po 7 dniach: przyrost bazy/dobę (oczekiwane ok. 0,15 MB zamiast 0,2).

## Rollback

Każdy etap = osobny commit. Wycofanie: `gh release` poprzedniej wersji — reinstalacja 0.36.0 przez
`ha_manage_app` (schemat bazy bez zmian, nowe ustawienia `attic_last_cycle_ts`/`attic_pending` są ignorowane przez
0.36.0). Restart przy rollbacku jak przy wydaniu — poza oknem 23:30–00:30.

## Status

E1–E4 zrobione, 0.37.0 wydana i zainstalowana 19.12 ok. 23:05 (testy 1855 + 18 `test_rooms`, test `slot12_ab` id 16
po restarcie `w_toku`, log bez ERROR, UI przez ingress 1280/390 px bez błędów konsoli).

Różnice wobec planu (po review): stan pętli B w `attic_pending` (z `ts`) i `attic_last_result` zamiast
`attic_last_cycle_ts`; suma „dziś” obejmuje zaległości; ostatni cykl przed północą zawsze zapisywany; średnie
pętli B ważone czasem; waitress ≥3.0.1 z limitem żądania 1 MiB.

Świadomie zostawione: insert wiersza i zerowanie `attic_pending` to dwa commity; powtarzająca się awaria alarmu
komfortu widoczna tylko w logu.

Do sprawdzenia: krok testu o 00:00 (20.12); wiersze pętli B ok. 1/h w bezczynności; pierwszy dzień roboczy —
energia poddasza vs licznik AC; po 7 dniach przyrost bazy (ok. 0,15 MB/dobę).
