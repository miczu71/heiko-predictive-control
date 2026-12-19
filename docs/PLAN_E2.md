# PLAN E2 — alert błędów pompy (integracja 1.17.0 + add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy.
Dwie paczki w osobnych repo (rozłączne, niezależne): **W1** integracja `~/dev/heiko-heatpump-ha`, **W2** add-on
`/config/addons/heiko_predictive_control`. Kontrakt między nimi poniżej.

## Kontrakt sensora (W1 → W2)
- Encja: `sensor.heiko_heat_pump_error_codes` (nazwa „Error Codes”, unique_id jak inne: `<mn>_error_codes`).
- Stan: liczba aktywnych kodów (int; `0` = brak błędu), `unavailable`/`unknown`, gdy brak ramki realtime.
- Atrybuty: `codes` (lista str, np. `["P01","F16"]`, kolejność wg bitów), `descriptions` (dict kod → opis EN
  z BLEDY.md §4), `err1`, `err2` (int, surowe słowa).
- Dekodowanie: `err1, err2 = struct.unpack_from('<II', payload, 2)` (sloty 0/1, uint32 LE, NIE float),
  `word = (err2 << 32) | err1`, `codes = [CODES[i] for i in range(60) if word >> i & 1]` (BLEDY.md §4, §6, §6a).
- Źródło wartości: `~/re/heiko/BLEDY.md` (tabela §4, tylko odczyt; to repo prywatne — do publicznej integracji
  kopiujemy wyłącznie kody i angielskie opisy).

## W1 — integracja (Wykonawca)
Repo: `~/dev/heiko-heatpump-ha`, worktree z `wt new`. Testy: `PYTHONPATH=. pytest tests -q --basetemp=/dev/shm/hk1`.
Pliki i zmiany:
1. `custom_components/heiko_heatpump/protocol.py`: stała `ERROR_CODES` (60 krotek `(kod, opis EN)` w kolejności
   bitów 0–59: P01–P13, E01–E08, F01–F12, F13–F18, F21, F22, F25, F27, F28, F29, F30, S01–S14) i funkcja
   `decode_error_words(payload) -> tuple[int,int] | None` (None, gdy payload < 10 B) oraz
   `active_error_codes(err1, err2) -> list[str]`. Bity ≥ 60 ignorowane.
2. `coordinator.py` (`_handle_realtime`): dopisać do `params` klucze `Err1`, `Err2` (float z int), gdy dekodowanie
   się udało. Nie ruszać reszty; nie dodawać do `PARAM_MAP` (to float-sloty).
3. `sensor.py`: klasa `HeikoErrorCodesSensor` (wzór: `HeikoLastSeenSensor`/`HeikoWorkingModeTextEntity`),
   `native_value` = liczba kodów, atrybuty jak w kontrakcie; zarejestrować w `async_setup_entry`.
4. `strings.json`/`translations/{en,pl}.json`: tylko jeśli encje mają tam wpisy (sprawdź `tests/test_translations.py`).
5. `tests/test_errors.py` (TDD, najpierw czerwone): dekodowanie na zrzucie `EXAMPLE_PAYLOAD` z `test_protocol.py`
   (brak błędów → `[]`); payload z ręcznie ustawionymi Err1/Err2 (P01; S05 = Err2 bit 18; F12 = Err2 bit 0;
   P01+F16 jednocześnie); payload za krótki → None; test, że `ERROR_CODES` ma 60 unikalnych kodów i kolejność
   z BLEDY.md §6; test, że bity ≥ 60 nie dają kodów.
6. `CHANGELOG.md` wpis `[1.17.0] - unreleased` (Added) po angielsku; `manifest.json` NIE ruszać (bump przy wydaniu E8).
DONE: nowe testy zielone, pełny `pytest tests` zielony, `git diff --stat` tylko pliki 1–6.
NIE RÓB: bump wersji, tag, push, zapisów do pompy (`build_*`), zmian w `tcp_client.py`, `README`.

## W2 — add-on (Wykonawca)
Repo: `/config/addons/heiko_predictive_control`, worktree z `wt new`; skill `addon-conventions`.
Kod w `heiko_predictive_control/heiko_predictive_control/`, testy w `heiko_predictive_control/tests/`
(wzór: `comfort.py` + `tests/test_comfort.py`). Testy: `PYTHONPATH=. pytest tests/test_pump_errors.py -q --basetemp=/dev/shm/hk2`.
1. Nowy moduł `pump_errors.py`: `check(conn, settings, now, get_state=ha_client.get_state, notify=ha_client.notify) -> list[str]`
   (zwraca kody nowo zgłoszone w tym wywołaniu).
   - Encja: `settings.get("heiko_errors_entity") or "sensor.heiko_heat_pump_error_codes"` (domyślna w kodzie).
   - Stan epizodów w `dbm.set_setting(conn, "pump_errors_state", {"active": [kody]})`.
   - Stan `unavailable`/`unknown`/None/brak atrybutu `codes` → nic nie zmieniaj, zwróć `[]`.
   - Dla każdego kodu aktywnego i nieobecnego w zapisanym `active`: jedno powiadomienie (tytuł
     „Heiko: błąd pompy <KOD>”, treść z opisem PL z tabeli w module + opisem EN z atrybutu `descriptions` jako
     zapas dla nieznanego kodu); jedno na kod na epizod; kilka nowych kodów naraz = jedno powiadomienie
     z listą. Kody, które zniknęły, są usuwane z `active` (kolejne wystąpienie = nowy epizod).
   - Brak `notify_service` albo `notify()` zwraca False: nie zapisuj kodu jako zgłoszonego (ponowienie
     w następnym cyklu); brak `notify_service` → tylko `logger.warning` (jak `comfort_alarm`), kody oznacz jako zgłoszone.
   - Tabela `DESCRIPTIONS_PL` (60 kodów, polskie opisy z BLEDY.md §4; kolumna PL), bez żadnych danych domu.
2. `main.py`: wywołanie `pump_errors.check(c, settings, now)` w `run_heiko()` obok `comfort.standby_alarm`
   (tylko powiadomienie, w `try`/log jak sąsiedzi — błąd alertu nie przerywa cyklu).
3. `config.yaml`: NIE dodawać opcji (domyślna w kodzie; `seed_from_options` nie zasiewa).
4. `tests/test_pump_errors.py` (TDD): brak błędu → brak powiadomienia; nowy kod → 1 powiadomienie z opisem;
   ten sam kod w kolejnym wywołaniu → 0; zniknięcie i powrót → nowe powiadomienie; dwa nowe kody → 1 wiadomość
   z obiema; `unavailable` → stan bez zmian i brak powiadomienia; `notify` False → ponowienie następnym razem;
   restart (nowy conn z tym samym zapisem) nie dubluje; moduł nie woła usług pompy (wzór `test_alarm_module_never_calls_pump_services`).
   Dodać nazwę modułu do `tests/test_no_pump_writes.py`, jeśli ten test iteruje po liście modułów.
5. `CHANGELOG.md`: wpis `[0.35.0] - unreleased`; `config.yaml` i `__version__` NIE ruszać (bump przy E8).
DONE: nowe testy zielone, `pytest tests/test_comfort.py tests/test_no_pump_writes.py tests/test_pump_errors.py` zielone.
NIE RÓB: bump wersji, push, zmian w `experiments.py`, `cycle.py`, `telemetry.py`, żadnych zapisów do pompy.

## Weryfikacja etapu (ja)
`claimcheck` (repo publiczne) → `verifier` per paczka → `wt land` → pełne testy obu repo plik po pliku.
Weryfikacja na żywo czeka do E8 (sensor `0` przy braku błędu, wstrzyknięta wartość w teście alertu).

## Rollback
`wt drop` przed landem; po landzie `git revert` commitu. Wersje na żywo bez zmian (add-on 0.34.0, integracja 1.16.0).
