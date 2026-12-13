# Plan: test A/B „Max czas sprężarki na min. obrotach: 5 vs 60 min” (slot 12)

## Kontekst
Integracja heiko_heatpump 1.16.0 (HACS, 2026-12-09, czeka na restart HA) wystawia slot 12 jako
`number.heiko_heat_pump_max_compressor_run_time_at_min_speed` (5–60 min). User chce zmierzyć prąd
i komfort przy 5 (obecne) vs 60 min, start po zakończeniu testu id 13 `ogon_ab` (doby do 13.12).
Decyzje usera: tylko jeden test naraz; dodać miarę startów sprężarki; strażnik komfortu 19,5 °C.

## Odpowiedź: czy aktualizacja przerwie test 13? — Nie
- Restart HA nie restartuje add-onu; encje `unavailable` → `tick` czeka bez przerwania
  (`ha_client.py:43-50`). Dowód na żywo: HA restartował 08.12 07:44 (`sensor.uptime`), test 13 dalej `w_toku`.
- Test 13 to test samej nakładki (`overrides.tail_cut_enabled`), bez zapisów do pompy, więc nawet
  restart add-onu go nie przerywa (`experiments.py:603` `recover_on_start` przerywa tylko testy z zapisami;
  precedens: aktualizacja 0.28.7 w dobie A).
- Usunięty sensor `Low_Freq_Run_Duration` — add-on go nie używa (grep po całym repo: 0 trafień).
- Najlepszy moment restartu HA: dziś (09.12 = doba B, cięcia i tak wyłączone).

## Ograniczenie nowego testu
Nowy test ZAPISUJE do pompy → restart/aktualizacja add-onu w trakcie go przerwie i przywróci 5 min.
Przez 14 dób testu: bez wydań add-onu i bez zmian nastaw ręcznie (ręczna zmiana slotu 12 też przerywa).
Odcinanie ogona: na czas testu z zapisem jest wstrzymane (`tail_cut.py`: „trwa test”) w obu wariantach — ustalone w code-review; Szczyt G13 działa dalej (`coexist`). Wynik dotyczy więc pracy bez odcinania ogona.

## Zmiany w add-onie (`/config/addons/heiko_predictive_control`, gałąź main, wydanie 0.29.0)
Wzorzec: slot 52 (`SLOT52_SUFFIX`, minutowa nastawa `number`). Kod pakietu: `heiko_predictive_control/heiko_predictive_control/`.
1. `experiments.py` — `SLOT12_SUFFIX = "max_compressor_run_time_at_min_speed"`; reguła w `_WRITE_RULES`
   (`5 <= new <= 60`, całkowite, bez limitu skoku — test skacze 5↔60); gałąź powiadomienia w `_confirm_writes`.
2. `testkit/params.py` `PUMP_PARAMS["slot12"]`; `testkit/engine.py` `SUPPORTED_PARAMS` + `writes_target`
   (jedna nastawa jak slot52/dhw, komunikaty błędów).
3. `catalog.py` — wpis `_n(...)` dla slotu 12 (klasa jak slot 52, zakres 5–60, krok 1).
4. Nowa miara `compressor_starts` w `testkit/measures.py` (rejestr ~l. 297): czyta gotowe streszczenie dobowe
   `daily_summary` (temat `compressor`: `starts`, `mean_run_min`, `short_cycles` — liczone już w `summaries.py:141`),
   bez nowej logiki z telemetrii; wartość = średnia `starts`/dobę na ramię, `per_day` z `mean_run_min`. Doby bez
   streszczenia pomijane (n niższe). Dane na żywo 5–8.12: 6–9 startów/dobę, średni bieg 72–155 min.
5. Definicja `slot12_ab` jako builtin w `testkit/builtin.py` (bez kopii w `docs/testdefs/` — definicja wbudowana):
   `requires {heiko_enabled}`, `days {filter: all, count: 14}`, `design: alternate`, `order [A,B]`,
   A: `slot12 = base` (5), B: `slot12 = 60`, ostatni krok `restore`;
   `measures: [kwh_hdd, kwh_day, {floor_cost 00:00→00:00}, room_day, {min_room_at 06:00}, compressor_starts, safety_trips]`;
   `verdict {primary: kwh_hdd, better: lower, min_gain: 0.08, weather_band_c: 3.0, min_n: 5,
   guards: [min_room_at 06:00 >= 19.5]}` (guard czyta `.value` miary, a `room_day.value` to średnia — dlatego strażnik = `min_room_at 06:00 >= 19.5`, najgorsza doba).
6. UI: `static/tests.js` (jednostka min dla slot12), `static/glossary.js` (opis nastawy i miary).
7. Testy: `tests/test_no_pump_writes.py` (allowlista encji), `test_catalog.py`, `test_testkit_schema.py`,
   `test_testkit_engine.py`, nowe testy miary `compressor_starts` i reguły zapisu (TDD).
8. CHANGELOG, bump `config.yaml` 0.28.9 → 0.29.0; `simplify` → `code-review` → `release`.
   Wydanie możliwe przed 13.12 (test 13 przeżywa restart add-onu) — najlepiej w dobie B (11.12).

## Kolejność i bramki
1. User restartuje HA (dziś) → ja sprawdzam: encja slot 12 = 5, test 13 `w_toku`, brak błędów integracji w logu.
2. Test zapisu z HA (z poprzedniego planu): 6 → odczyt → 5. Potwierdza CMD 0x05 na idx 12 — warunek startu testu.
3. Implementacja + wydanie 0.29.0 (roadmapa `docs/ROADMAP_slot12_ab.md` w repo add-onu).
4. Po wyniku testu 13 (14.12): user ustawia odcinanie ogona wg werdyktu, startuje `slot12_ab` ręcznie (zakładka Testy).
5. Punkt kontrolny po 1. dobie B: zapis 60 potwierdzony, starty/dobę liczone.

## Weryfikacja
- `PYTHONPATH=. pytest` w `heiko_predictive_control/` (venv `uv venv` w scratchpadzie, /dev/shm basetemp).
- Po wydaniu: zakładka Testy pokazuje `slot12_ab` z planem 14 dób; podgląd startu bez błędu „nastawa nie jest obsługiwana”.
- Miara `compressor_starts` policzona wstecz na danych z ostatnich dób (sanity: kilka–kilkanaście startów/dobę).

## Rollback
Add-on: poprzednia wersja 0.28.9 (tag). Test: przerwanie w UI → `_abort` przywraca 5 min; awaryjnie panel
(Ustawienia → 9 Tryby pracy, str. 1/2). Integracja: 1.15.2 w HACS.

## Stan (2026-12-09)
- WYDANE: add-on 0.29.0 (tag v0.29.0, commit 95e6187), integracja heiko_heatpump 1.16.0. Testy add-onu: 1423 (plik po pliku), integracji: 54.
- Na żywo: add-on 0.29.0 działa, test 13 `w_toku` (przetrwał restart), karta `slot12_ab` w Testach, zablokowana „inny test jest w toku”.
- Code-review poprawione: `floor_cost` czeka na nocny dziennik (00:45), `coexist: g13_peak`, uczciwy opis wstrzymania ogona, średnia biegu ważona startami, blokada startu przy bazie 60.
- Znane, nieruszone (wspólne ze slotem 52/CWU): `tick` czeka bez limitu, gdy encja chwilowo bez odczytu; restart add-onu przy pustej liście stanów HA może zostawić 60 min po nieudanym przywróceniu (powiadomienie jest). `write_setting` nie ogranicza skoku slotu 12 poza testem (Doradca nie ma go w `WRITABLE_KEYS`).
- Czeka na usera: restart HA (integracja 1.16.0 → encja slot 12), test zapisu 6→5 z HA, werdykt testu 13 (14.12), ręczny start `slot12_ab`.
- 2026-12-12: restart HA zrobiony, encja slot 12 istnieje i = 5; test zapisu 5→6→5 potwierdzony 09.12 (notatka pamięci). `slot12_ab` zdefiniowany, niewystartowany; test 13 `w_toku`. Zostało: werdykt testu 13 (14.12) i ręczny start.
