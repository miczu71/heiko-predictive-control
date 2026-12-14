# H2 punkt 7 — wznawianie testu z zapisami po restarcie add-onu

Status: **wdrożone 14.12 na `wt/h2` (`7670240`), czeka na wydanie 0.32.0** (dotyczy zapisów do pompy). Gałąź `wt/h2`, wydanie razem z 0.32.0.

## Dziś
- `recover_on_start` przerywa każdy test z zapisami (poza czekającym już tylko na dziennik CWU) i zapisuje wartość
  wyjściową. Dzieje się to nawet, gdy ktoś w czasie przerwy zmienił nastawę na panelu.
- `_abort` uznaje przywrócenie za udane, gdy HA przyjął wywołanie. Na niedostępnej encji HA też je przyjmuje, więc
  zostaje samo powiadomienie o braku potwierdzenia, bez ponawiania.

## Po zmianie

### A. Znacznik działania i przerwa
- `tick` przy trwającym teście z zapisami zapisuje `settings.test_alive = {test_id, at}`.
- `main()` przed `scheduler.start()` woła `ex.note_boot(conn, now)`: przepisuje znacznik do `test_resume`
  (`{test_id, from, boot}`), zanim pierwszy `tick` go nadpisze. Istniejące `test_resume` zostaje (restart po restarcie).
- `recover_on_start`: brak znacznika dla tego testu, przerwa > 30 min albo ujemna (cofnięcie zegara) → jak dziś,
  powrót i przerwanie z powodem „restart add-onu (przerwa N min)”. W przeciwnym razie nic nie robi, decyduje `tick`.
- Znacznik powstaje co 5 min, więc realnie dopuszczalne wyłączenie to 25–30 min. Watchdog krzywej w HA (45 min) przy
  takiej przerwie nie zadziała.

### B. Weryfikacja w `tick` (tylko gdy jest `test_resume`)
| Sytuacja po starcie | Skutek |
|---|---|
| brak odczytu (HA jeszcze wstaje) | czekanie; po 30 min od pierwszego braku przerwanie z przywróceniem (jak W1) |
| zapis sprzed przerwy niepotwierdzony | istniejące `_confirm_writes` (potwierdzenie albo przerwanie) |
| przepadły ≥ 2 kroki harmonogramu | przerwanie z przywróceniem |
| odczyt = oczekiwana wartość testu | **wznowienie**; przepadły 1 krok wykonuje się od razu (spóźnienie ≤ 30 min) |
| odczyt = ostatni zapis testu, ale ≠ oczekiwana (crash między zapisem a licznikiem kroku) | przerwanie z przywróceniem |
| odczyt inny (ktoś zmienił na panelu albo w HA) | przerwanie **bez nadpisywania** (jak przy działającym add-onie) |

- Po wznowieniu jedno powiadomienie: „Add-on zrestartowany, test wznowiony (przerwa N min)”.
- Każde zakończenie testu czyści `test_alive`, `test_resume`.

### C. Ślad w wyniku
- Przerwy zbierane w `settings.test_gaps` `{test_id, gaps: [[od, do]]}`; `engine.result` dopisuje do `warnings`
  „Przerwa w działaniu add-onu: dd.mm HH:MM–HH:MM”. Ostrzeżenia pokazują już zakładka Testy i powiadomienie o końcu.
- Doba z przerwą **nie jest wyrzucana** z miar (30 min to ok. 2% doby; luki w temp. zewn. łapie próg 90%).

### D. Przywrócenie na niedostępną encję
- `_abort` ustawia `PENDING_RESTORE_KEY` po **każdym** zapisie przywracającym, także przyjętym.
- `_retry_restore`: wszystkie zapisy przywracające potwierdzone → czyści i nic więcej nie porównuje (późniejsza ręczna
  zmiana zostaje). Brak potwierdzenia i brak odczytu → czeka; odczyt z wartością testu → ponawia; po 60 min
  powiadomienie.
- Skutek uboczny: nowego testu nie da się wystartować do potwierdzenia przywrócenia (zwykle ≤ 10 min).

## Poza zakresem
- Testy samych nakładek (wznawiają się już dziś), `tail_cut`, G13, urlop.
- Zasada „bez wydań w trakcie testu” zostaje: wznowienie to zabezpieczenie, nie droga do aktualizacji w trakcie.
- Żeby zatrzymać test, używa się „Przerwij”, nie restartu.

## Wykonawca
`sonnet-worker` (ryzyko), worktree `/tmp/claude-wt/h2`, TDD, skill `addon-conventions`.
- Pliki: `heiko_predictive_control/heiko_predictive_control/experiments.py`, `main.py` (tylko `note_boot` i docstring
  `recover_tests`), `testkit/engine.py` (tylko ostrzeżenie o przerwie), teksty o restarcie w docstringu
  `experiments.py`; testy `tests/test_experiments.py`, `tests/test_testkit_engine.py`, `tests/test_main_wiring.py`.
- Testy czerwone przed, zielone po: każdy wiersz tabeli B, przerwa 31 min i ujemna, brak znacznika, podwójny restart,
  P0 (para), ostrzeżenie w wyniku, D (encja niedostępna → ponowienie; potwierdzone → ręczna zmiana zostaje).
  Dotychczasowe testy „restart przerywa” (bez znacznika) mają przejść bez zmian.
- Test: `cd /tmp/claude-wt/h2/heiko_predictive_control && PYTHONPATH=. <venv>/bin/pytest tests/<plik> -q -p no:cacheprovider --basetemp=<scratchpad>/pt`
- NIE RÓB: wersji, CHANGELOG, `config.yaml`, commitów, nowych encji ani usług w allowliście zapisów.

Po paczce: `verifier` → commit na `wt/h2`. Przed wydaniem pełny zestaw testów.
Rollback: revert commita na `wt/h2`; po wydaniu — 0.31.0.
