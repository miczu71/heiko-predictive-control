# H4a — alarm „pompa stoi, dom stygnie”

Część roadmapy `ROADMAP_post_0_30.md`. Tylko odczyt i powiadomienie, zero zapisów do pompy.

**Gałąź:** `wt/h4` (worktree). H4 nie trafia na `main` przed wydaniem 0.31.0; `wt land` dopiero po nim.

## Zachowanie
- Alarm, gdy: tryb pracy pompy (`working_mode` z telemetrii) = 0 (Standby) nieprzerwanie przez ≥ 3 h, najzimniejszy
  pokój ≤ cel (`heiko_room_target_c`) − 1,0°C, na zewnątrz < 5°C.
- Bez alarmu: trwa urlop, `heiko_enabled` wyłączone, trwa odcięcie ogona (`tail_cut_state.forced`).
- Jedno powiadomienie na epizod (`notify_service`). Epizod kończy się, gdy pompa wyjdzie ze Standby albo pokój
  wróci do celu − 0,7°C.
- Brak świeżej próbki trybu albo cyklu, przerwa w próbkach > 20 min: brak decyzji (stan bez zmian, historia Standby
  liczona od przerwy).
- Istniejący alarm 18,5°C / 30 min zostaje bez zmian.

## Przebieg po historii (26.09–14.12, przed implementacją, próg 1,0°C)
Jeden przypadek w czasie urlopu, więc wyciszony. Fałszywych alarmów: 0. Przy progu 0,7°C byłoby ich
kilka, przy 1,3°C żadnego także bez wyjątku urlopowego. Pompa w sezonie regularnie stoi 3–8 h z pokojem ok. 20°C,
więc progu 1,0°C nie obniżać.

## Wykonawca (`haiku-worker`)
**Pliki:** `heiko_predictive_control/heiko_predictive_control/comfort.py`, `.../main.py`,
`heiko_predictive_control/tests/test_comfort.py`.

**Zmiana:**
1. `comfort.py`: stałe `STANDBY_HOURS = 3`, `STANDBY_ROOM_DELTA_C = 1.0`, `STANDBY_OUTDOOR_MAX_C = 5.0`,
   `STANDBY_MAX_GAP_MIN = 20`; klucz stanu `heiko_standby_alarm`; funkcja
   `standby_alarm(conn, settings, now, notify=ha_client.notify) -> str | None` ("alarm" / "koniec" / None).
   - Próbki trybu: `telemetry` JOIN `telemetry_keys` (`name = 'working_mode'`), `ts` to sekundy UTC
     (`int(now.timestamp())`), okno `now - 3 h 20 min` … `now`. Seria = od najnowszej wstecz, dopóki `value == 0`
     i odstęp między próbkami ≤ 20 min. Wymagane: najnowsza próbka nie starsza niż 20 min i
     `now - pierwsza z serii >= 3 h - 1 min`.
   - Pokój i temp. zewn.: ostatni wiersz `cycles` z `loop = 'heiko'` nie starszy niż 30 min (`ts` = lokalny ISO),
     kolumny `min_room_c`, `min_room_name`, `outdoor_temp_c`. `None` = brak decyzji.
   - Urlop: `vacation.is_active(settings, now.date())`. Cięcie ogona:
     `(dbm.get_setting(conn, "tail_cut_state") or {}).get("forced")` (nie importować `tail_cut` — cykl importów).
     `heiko_enabled` falsy = wyciszone. Wyjątki blokują tylko nowy alarm, nie zakończenie epizodu.
   - Koniec epizodu: najnowsza świeża próbka trybu ≠ 0, albo `min_room_c >= cel - 1,0 + RECOVERY_MARGIN_C`.
   - Treść: tytuł `Heiko Predictive: pompa stoi, dom stygnie`; wiadomość:
     `Pompa stoi w Standby od ponad 3 h, {pokój} ma {x:.1f}°C (cel {cel:.1f}°C), na zewnątrz {y:.1f}°C. Sprawdź na panelu pompy ikonę zegara i menu 8.02/8.03.`
     Gdy `min_room_name` puste: „Pokój”. Do tego `logger.warning`.
   - Uzupełnić docstring modułu o drugi alarm.
2. `main.py`, `run_heiko`: `comfort.standby_alarm(c, settings, now)` zaraz po `comfort.comfort_alarm(...)`.
3. `tests/test_comfort.py` (najpierw testy, czerwone, potem kod): alarm raz na epizod z nazwą pokoju i „8.02” w treści;
   brak alarmu: seria 2 h 45 min, tryb 2 w środku okna, przerwa > 20 min, stara próbka, pokój cel − 0,9, na zewnątrz
   5,0, urlop, `heiko_enabled` False, `tail_cut_state.forced`; koniec po wyjściu ze Standby i po ogrzaniu pokoju,
   potem nowy alarm możliwy. Próbki trybu zapisywać przez `telemetry.store_sample(conn, when, {"working_mode": 0.0})`.

**Test:** `cd <WORKTREE>/heiko_predictive_control && PYTHONPATH=. <VENV>/bin/pytest tests/test_comfort.py -q --basetemp=/dev/shm/h4a`

**DONE:** nowe i stare testy `test_comfort.py` zielone; `test_no_pump_writes.py` zielony.

**NIE RÓB:** wersji, `CHANGELOG.md`, `config.yaml`, `tail_cut.py`, commitów, pushy.
