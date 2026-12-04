# Klima poddasza: taktowanie on/off zamiast modulacji (heiko-predictive-control)

## Context — diagnoza (odczyty na żywo 2026-12-04)

**To add-on wyłącza i włącza klimę, nie sama klima.** Log add-onu (`docker logs <kontener add-onu>`):
3.12: off 07:50 → heat 08:15 → off 09:10 → heat 09:45 → off 10:00 → heat 10:50 → off 11:10 → … co ~75 min;
4.12: off 07:50 → heat 08:05 → off 08:20.

Mechanizm (`attic.py` `decide()`, linie 319–343):
- cel komfort 21,5 °C; wyuczony `offset_c` = 1,775 → nastawa AC **23,5 °C** (`_setpoint`);
- w „utrzymaniu” add-on robi termostat dwustanowy: **off przy T > cel+0,5 (22,0)**, **on dopiero przy T < cel−0,3 (21,2)**;
- przy nastawie 23,5 klima grzeje pełną mocą (~4,6 °C/h, `heat_rate_c_h`), w ~15 min przebija 22,0 → `turn_off`; poddasze stygnie ~60 min do 21,2 → znów `heat`. Klima nie dochodzi do własnej nastawy, więc nigdy nie moduluje — tylko pełna moc albo stop.
- `offset_c` uczy się tylko w trakcie grzania i nie wcześniej niż 600 s po ostatnim zapisie, a grzanie trwa ~15 min — offset praktycznie nie spada, nastawa zostaje za wysoka.

Co się zmieniło:
- **2.11 (commit 62af857)** próg wyłączenia zaostrzony z cel+0,7 na **cel+0,5** (po przeglądzie „AC trzymało 21,2–22,2”). To zawęziło pasmo i przyspieszyło taktowanie.
- Dziennik runów (`attic_runs`, od 26.10) pokazuje krótkie runy 15–25 min już w listopadzie (do 10/dzień), a od **30.11** piła temperatury jest wyraźnie większa (skoki ≥0,4 °C/5 min, 21,1–22,4) — mróz → szybsze stygnięcie, więcej cykli.
- Pełny ciągły tryb „cały dzień heat i klima sama moduluje” był przy starej automatyzacji (przed add-onem, 25.09) — wtedy nastawę trzymała sama klima.
- Uwaga poboczna: encja klimy poddasza nie jest nagrywana przez recorder (odchudzanie 3.12) — historii klimy w HA nie ma, dane są w bazie add-onu.

Czy ciągła praca jest lepsza: tak, dla inwertera. Przy niskiej mocy COP jest wyższy, każdy start w trybie grzania zaczyna się od kilku minut podgrzewania wymiennika bez nawiewu, a 6–10 startów dziennie zużywa sprężarkę. Taktowanie daje też piłę 21,1–22,4 °C zamiast ±0,3.

## Proponowana zmiana — regulacja nastawą zamiast on/off

Repo `/config/addons/heiko_predictive_control`, gałąź `main`, plik `heiko_predictive_control/heiko_predictive_control/attic.py` + `tests/test_attic.py`.

1. **W utrzymaniu klima zostaje w `heat`; moc reguluje nastawa.** Do `_setpoint` w trybie „utrzymanie” dochodzi człon proporcjonalny:
   `sp = cel + offset + KP·(cel − T)`, `KP = 2.0`, zaokrąglenie do 0,5, clamp `AC_MIN_C..AC_MAX_C`. Przy T = cel+0,5 nastawa spada o 1 °C (22,5) → klima dochodzi do nastawy (czujnik wbudowany zawyża ~1,3 °C) i sama zdejmuje moc, zamiast dostać `turn_off`.
2. **`turn_off` tylko awaryjnie:** `TOO_WARM_ABOVE_C` 0,5 → **1,2** (off przy T > 22,7). Powrót do `heat` bez zmian (T < cel−0,3), więc awaryjny off nie taktuje.
3. **Szybsze uczenie offsetu w dół:** offset uczy się też, gdy T > cel+deadband, bez czekania 600 s, jeśli ostatni zapis był tylko korektą nastawy (nie zmianą hvac). Gain bez zmian.
4. Bez zmian: dogrzewanie poranne (`PREHEAT_BOOST_C`), okna, pusto, pauza, koniec okna o 16:00, limit 1 zapisu na 5 min (`REGULATION_MIN_GAP_S`).

Testy: zaktualizować testy, które oczekują `turn_off` przy cel+0,5 (z 62af857), i dodać: (a) T = cel+0,6 w utrzymaniu → `set_temperature` z niższą nastawą, nie `turn_off`; (b) T = cel+1,3 → `turn_off`; (c) seria cykli symulowana prostym modelem (grzanie 4,6 °C/h przy pełnej nastawie, stygnięcie ~0,8 °C/h) → 0 `turn_off` w 8–16.

Wydanie: `simplify` → `code-review` → `release` (bump patch 0.28.8, CHANGELOG, opublikowane, `ha_manage_updates` z backupem). Rollback: poprzedni release 0.28.7 przez Supervisor.

## Weryfikacja

- `pytest` w repo add-onu (cały zestaw, zielony).
- Na żywo pierwszy dzień roboczy po wydaniu: w `docker logs … | grep "cycle\] Poddasze"` między 8:00 a 16:00 tylko `set_temperature` (żadnego `turn_off` poza pustką/końcem okna); `attic_runs` z tego dnia: 1–2 długie runy zamiast 7–10 krótkich; temperatura w `cycles` (loop='attic') 9–15 w pasie cel ±0,5 bez skoków ≥0,4.
- Energia dnia (`attic_runs.energy_kwh`) porównana z 1–3.12 przy podobnej temp. zewnętrznej — tylko informacyjnie.
