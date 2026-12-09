# Test A/B „ogona grzania” — roadmapa

Szczegóły i kontrakt wykonawcy: `PLAN_tail_ab_E1.md`.

- [x] E1 — nakładka `tail_cut_enabled`, miary `kwh_hdd`/`room_day`/`tail_cuts`, definicja `ogon_ab` (tylko repo, bez wydania). Rollback: `git revert` commita E1.
- [x] E2 — wydanie 0.27.0 (2026-11-28, po zakończeniu testu P0). Rollback: wersja 0.26.0 z Supervisora.
- [x] E3 — 0.28.4 (2026-11-29, `PLAN_0_28_4.md`): odliczanie odporne na krótki błąd odczytu, plan dób w zakładce Testy, ostrzeżenie o dobach A bez cięcia. Rollback: wersja 0.28.3.
- [x] Punkt kontrolny po 1. dobie A nowego testu: `tail_cut_state` i `pump_writes` w bazie (tylko odczyt) — czy odliczanie przeżyło timeouty i czy było cięcie.
  Wynik 2026-12-06 (test 13 `w_toku`): cięcia (`set_mode` 4→3→4, ok=1, potwierdzone) 30.11 ×3, 02.12 ×3, 04.12 ×2, 06.12 ×1; w dobach nieparzystych (1, 3, 5.12 — domyślnie B) brak cięć, `alerted: false`. Odliczanie przeżyło.

## Handoff po E1 (2026-11-26)
- Zrobione: kod i testy w `main` (bez pusha, bez wydania). Wersja na żywo nadal 0.26.0.
- Do decyzji przy E2: `tail_cuts` liczy bieżącą, niepełną dobę jak pełną (wynik powstaje dopiero po zakończeniu testu, więc dziś nie szkodzi).
- 4 czerwone testy w `tests/test_dhw_cycles.py` (dane z 09.2026 poza oknem 60 dni) naprawione w E2.
- Wznowienie w niedzielę 2026-11-29: bramka „żaden test nie trwa”, potem E2 wg `PLAN_tail_ab_E1.md`.

## Po E2 — otwarte (z review, nieblokujące)
- Doby A bez cięcia (od 0.28.4 tylko ostrzeżenie) i doby z awarią liczą się do werdyktu jak zwykłe.
- Panel testu z nakładką pokazuje „wartość wyjściowa 0°C” i „Przerwij i przywróć 0°C”, choć test nie dotyka przesunięcia (review 0.28.4).
- `Harmonogram (N dób)`: brak odmiany dla 1–4 dób (testy własne).
- `kwh_hdd` to średnia dobowych ilorazów (ciepła doba waży mocno); brak progu pokrycia danych dla doby.
- Definicja nie wymaga `pump_energy_entity`; `writes` + `tail_cut_enabled` przechodzi walidację, choć nie działa.
- Brak testu end-to-end `ogon_ab`.
- Doradca, reguła „skróć” slot 52: patrzy tylko na zł/zaoszczędzoną minutę (bez kWh), liczy cykle, w których AH nie wchodzi, i ponawia propozycję tuż po ręcznej zmianie — **ODRZUCONE decyzją usera 2026-12-09** (nie ruszać reguły).
