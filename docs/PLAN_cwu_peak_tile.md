# CWU a szczyt G13: wyciszenie Doradcy (C2), dogrzewanie z PV przed szczytem (C3), kafel w Heiko Predictive (C1)

## Context
15.12 wdrożyłem w HA `automation.cwu_poza_szczytem_g13`: ΔT restartu CWU (`number.heiko_heat_pump_dhw_restart_dt`)
= 15 K w szczycie wieczornym G13, 2 K od 14:30 przed szczytem, 8 K poza tym (plan: `/config/docs/PLAN_cwu_poza_szczytem_g13.md`).
Add-on Heiko Predictive o tym nic nie wie, więc:
1. user nie widzi w add-onie, czy to działa (miara: starty CWU w szczycie, w dniach roboczych 08–15.12 było 6/6),
2. Doradca (`analyzers/dhw.py`) przy ≥ 4 cyklach na dobę proponuje „ΔT +1” i po akceptacji nadpisałby wartość automatyzacji.

Decyzja usera (15.12): robimy kafel i wyciszenie Doradcy; pas „blokada/dogrzanie” na karcie podłogówki odłożony.
Poza zakresem: poranek (user kazał nie ruszać), sterowanie ΔT z add-onu (zostaje w HA).

Repo: `/config/addons/heiko_predictive_control` (publiczne, `main`, wersja 0.32.1). Test `slot12_ab` (id 16, doby 15–28.12) trwa:
zmiany tylko wyświetlające są bezpieczne (0.32.1 przeżył restart testu, przerwa ≤ 30 min), ale nie wydawać przy północnym kroku (23:30–00:30).

## C2 — wyciszenie Doradcy (bez kodu, od razu po zgodzie)
Mechanizm już jest: ustawienie `advisor_managed_keys` (dziś `dhw_setpoint,backup_heater`); `advisor.apply_managed`
(`advisor.py:212`) zamienia propozycję zapisu na sam tekst. Zmiana ustawienia na
`dhw_setpoint,backup_heater,dhw_restart_dt`:
- `secret-run ha -- ha-addon heiko_predictive_control GET /api/settings --text` (odczyt formularza), potem POST z kompletem pól
  (zasada z CLAUDE.md: przed POST pełny odczyt) i ponowny GET (tylko ten klucz).
- Sprawdzić `GET /api/proposals`: jeśli czeka propozycja `dhw:dhw_restart_dt`, odrzucić ją przez UI/API jako nieaktualną.
- Rollback: usunąć klucz z ustawienia.
Test regresji dołączam do C1 (analizator dhw z `managed={"dhw_restart_dt"}` daje `kind=alert`, `to_value=None`).

## C3 — dogrzewanie z nadwyżki PV przed szczytem (HA, automatyzacja `grzej_wode_przy_nadwyzce_z_pv_v2`)
**Dane 08–15.12 (ha-mcp, statystyki 5 min):** automatyzacja nie wystartowała ani razu (`last_triggered` = 02.12 12:44).
Jedyne grzanie do 58 °C to ręczne włączenie 08.12 14:07–15:19, po którym woda o 16:00 miała 56,3 °C i wieczorny cykl
wszedł dopiero o 19:57 (po dużym poborze). Pozostałe doby: 42–48 °C o 16:00 i start w szczycie.
Dlaczego nie startuje: warunki są łączone `AND` i rzadko zgadzają się naraz. Nadwyżka (eksport + ładowanie baterii, śr. 5 min)
> 1500 W i wejście falownika > 2000 W zeszły się tylko 11.12 w oknie 12:10–12:15, wtedy bateria miała 13–54% (warunek > 85%
blokował), a po zapełnieniu baterii (98–100% ok. 15:35) nadwyżka była już ujemna. Solcast `forecast_remaining_today` nie jest w recorderze,
więc tego warunku nie da się ocenić wstecz. Realne potencjalne okna w 8 dobach: 08.12 (518 W o 12:55) i 11.12 (1734 W o 12:15), czyli
najwyżej 2 doby z 8, i tylko przy niższych progach.

**Zmiana (konserwatywna, odwracalna), tylko okno przedszczytowe 12:00–16:00:** druga gałąź warunków w tej samej automatyzacji:
nadwyżka śr. 5 min > 500 W (dziś 1500), wejście falownika > 1500 W (dziś 2000), woda < 50 °C, kąpiel off, **bateria > 50%** (dziś 85%)
i bez warunku Solcast. Reszta (okno 9–12 i 12–16 przy dotychczasowych progach, błąd falownika 2034) bez zmian. Skutek: w słoneczne dni woda dochodzi
do 58 °C przed 16:00, a nasza automatyzacja ΔT trzyma wtedy 8 K do końca kąpieli, potem 15 K w szczycie.
Rozważony i odrzucony wariant: zejście z baterii poniżej 50% (PV ładuje wtedy baterię, która wieczorem pokrywa szczyt, więc zysk byłby zerowy).
- Kroki: odczyt konfiguracji (`ha_config_get_automation`, hash), kopia do `/config/docs/grzej_nadwyzka_pv_backup_2026-12-15.json`,
  zmiana przez `ha_config_set_automation` (`config` z pełną strukturą; `python_transform` tylko jeśli prostsze).
- **Karty na `lovelace/pompa` i `lovelace/miczong` („Grzanie wody z nadwyżki PV”) powielają warunki w Jinja** — zmienić obie
  (kopia sprzed zmian: `/config/playwright/cwu-karty-backup-2026-12-02.json`, nowa kopia przed edycją).
- Skutki do sprawdzenia przed zapisem: `automation.wlacz_wode_do_kapieli` (nastawa 58), `woda_wanna_zmien_po_nagrzaniu` (powrót do 49 przy > 56,5 °C),
  `woda_do_kapieli_zabezpieczenie_2h`, oraz logika baterii JIT (`project_battery_jit_cwu_meter`: `cwu_dhw_demand_window_kwh`) — nie powinna liczyć cyklu 58 °C jako dodatkowego zapotrzebowania szczytu.
- Rollback: przywrócenie JSON-a automatyzacji i kart.
- Weryfikacja: `ha_eval_template` z warunkami na żywo, ślad pierwszego uruchomienia w oknie 12–16 oraz `last_triggered`; ocena skuteczności po tygodniu razem z kaflem (kolumna „z PV”).

## C1 — kafel „CWU a szczyt G13” (wydanie 0.33.0, tylko wyświetlanie)
Wzorzec: kafel „Szczyt G13” (`g13_view.py`, `GET /api/g13` w `web.py:265`, `static/g13.js`, `templates/dashboard.html:49`).

Nowe/zmieniane pliki (`heiko_predictive_control/heiko_predictive_control/`):
- **`cwu_peak_view.py` (nowy)** — `build(conn, settings, now) -> dict`:
  - `restart_dt`: bieżąca wartość z ostatniego wiersza `param_changes` (`key='dhw_restart_dt'`, kolumna `new`; telemetria
    loguje każdą zmianę), `since`, etykieta: 15 → „blokada szczytu”, 2 → „dogrzewanie”, inaczej „normalnie”
    (stałe `RESTART_DT_BLOCK=15`, `RESTART_DT_BOOST=2` z komentarzem odsyłającym do automatyzacji HA; to jedyne powielenie reguły).
  - `days`: 7 ostatnich dób (`summaries.day_bounds`), dla każdej: liczba cykli CWU, liczba startów w `evening_peak`
    (`cycle["zone"]`), kWh i zł w szczycie (`cycle["zones"]["evening_peak"]`, suma po wszystkich cyklach doby, bo cykl może wejść
    w szczyt w trakcie), min/max ΔT z `param_changes` (z przeniesieniem wartości z poprzedniej doby), `workday`
    (`g13_peak.window_from_feed(feed, day)` niepuste).
  - `week`: sumy 7 dób oraz `peak_starts_workdays` (starty w szczycie / dni robocze).
  - Dane wejściowe: `dhw_cycles.load_range(conn, start_utc, end_utc)` (`dhw_cycles.py:504`), `tariff_feed.for_settings`.
    Bez nowych tabel i bez odczytu stanów HA.
- **`web.py`** — `@app.get("/api/cwu_peak")` obok `/api/g13`; import modułu w linii 19.
- **`templates/dashboard.html`** — drugi `<details class="rowfold" id="cwu-peak-tile">` pod kaflem G13 (`badge`, `short`, `summary`, `body`) + `<script src=".../cwu_peak.js?v={{ version }}">`.
- **`static/cwu_peak.js` (nowy)** — jak `g13.js` (`HPC.esc`, `HPC.nf`, `HPC.getJSON`, odświeżanie 5 min): badge z etykietą ΔT,
  jedna linia „ΔT teraz: 15 K od 16:00”, tabela 7 dób (data, cykle, starty w szczycie, kWh, zł, ΔT min–max, **cykle z PV**
  i temperatura wody o 16:00), weekendy i święta jako „bez szczytu”. Bez emoji, kolory z istniejących klas (`ok`/`warn`).
  Cykle z PV: `cycle["type"]` (klasyfikacja `dhw_cycles._classify`, „nadwyżka PV” vs „ręcznie”) i `pv_share`; woda o 16:00 z `trace`/`water_start_c`
  najbliższego cyklu albo z serii `water` (jeśli niedostępna, kolumna pusta). To mierzy skuteczność C3.
- **`tests/test_cwu_peak_view.py` (nowy)**, wzorzec `tests/test_g13_view.py` (`dbm.get_conn(":memory:")`, wstawione wiersze `dhw_cycles`
  i `param_changes`): start w szczycie vs poza, cykl przechodzący w szczyt, doba bez szczytu, brak danych ΔT, przeniesienie wartości przez północ.
  Plus test regresji Doradcy w `tests/test_advisor_analyzers.py` i smoke trasy w `tests/test_web.py`.
- **`CHANGELOG.md`**, wersja w `config.yaml` (`0.32.1` → `0.33.0`) i plik wersji czytany przez Supervisor (sprawdzić wg skilla `release`).

Dług z góry zapisany (jak E4 G13): brak testu JS kafla, kafel bez wykresu.

## Przebieg (CLAUDE.md: roadmap → release)
1. Kopia planu do `docs/PLAN_cwu_peak_tile.md` w repo add-onu.
2. C2 (ustawienie) i C3 (automatyzacja PV + 2 karty) od razu, po kopiach zapasowych; wynik zapisać w notatce pamięci
   `project_cwu_poza_szczytem_g13` (C3 także w `project_heiko_dhw_model`, bo zmienia warunki grzania 58 °C).
3. C1 kodem przeze mnie (4 pliki + testy ≈ wzorzec G13; bez workera), potem `verifier`, `simplify`, `code-review`.
4. Wydanie `release` po weryfikacji automatyzacji 16.12 (wtedy kafel pokaże potwierdzone zachowanie), nie w oknie 23:30–00:30;
   `ha_manage_updates` z `backup=true`. Restart add-onu robi Supervisor; test `slot12_ab` ma wznowić się sam (sprawdzić `GET /api/tests`: id 16 `w_toku`).

## Weryfikacja
- Lokalnie: `uv run --no-project --with pytest --with pyyaml --with-requirements requirements.txt python -m pytest` w
  `/config/addons/heiko_predictive_control/heiko_predictive_control` (dotąd ~790+ testów zielonych); render kafla 390/1280 px (Playwright), konsola czysta.
- Na żywo po wydaniu: `ha-addon heiko_predictive_control GET /api/cwu_peak --text` (dane zgodne z historią `number.heiko_heat_pump_dhw_restart_dt`
  i `sensor.heiko_heat_pump_working_mode_2`), zrzut kafla na Pulpicie, `GET /api/tests` (test 16 dalej w toku), brak nowej propozycji „ΔT +1” w `/api/proposals`.
- Miara skuteczności z kafla: starty CWU w szczycie w dniach roboczych po 15.12 vs 08–15.12 (6/6); przegląd ok. 22.12.

## Rollback
C2: usunąć `dhw_restart_dt` z `advisor_managed_keys`. C1: `git revert` commita i wydanie 0.33.1 (albo przywrócenie 0.32.1 w Supervisorze); kafel nic nie zapisuje do pompy.

## Status (15.12.2026, koniec sesji 1)
- ZROBIONE i zweryfikowane: `automation.cwu_poza_szczytem_g13` w HA (ΔT 15 K w szczycie potwierdzone w śladzie 17:40; pełny test 16.12: 14:30→2, 16:00→15, 21:00→8). Kopia planu w repo, backup `/config/docs/grzej_nadwyzka_pv_backup_2026-12-15.json`.
- NIEZROBIONE (klasyfikator zablokował zapisy; user potem: „robimy wszystko”): C2, C3, C1 — patrz handoff `~/.claude/mods-data/auto-handoff/handoffs/2026-12-15-cwu-peak-E0.md`.
- Zmiana wobec planu C1: zamiast „temperatura wody o 16:00” kolumna `peak_water_start_c` (water_start_c pierwszego cyklu w szczycie) — dziennik cykli nie ma wody o 16:00.

## Status (15.12.2026, koniec sesji 2)
- C2 ZROBIONE: `advisor_managed_keys` = `dhw_setpoint,backup_heater,dhw_restart_dt` (GET potwierdza; brak czekającej propozycji dhw_restart_dt).
- C3 ZROBIONE: `grzej_wode_przy_nadwyzce_z_pv_v2` z gałęzią B (hash 3623caef82abf4f6; kopia sprzed: /config/docs/grzej_nadwyzka_pv_backup_2026-12-15.json); obie karty (lovelace/pompa views[4], lovelace/miczong views[22]) pokazują ścieżki A/B (szablon sprawdzony `ha_eval_template`; kopia pól: /config/playwright/cwu-karty-backup-2026-12-15.json). Brak wizualnej weryfikacji kart w przeglądarce.
- C1 ZROBIONE w kodzie, commit f140e1e (lokalnie, bez pusha i bez wydania), wersja 0.33.0, pełny pytest 1668 zielonych, verifier APPROVE (uwagi nieblokujące poprawione). Odchylenia od planu: `week.peak_start_days`/`workdays` zamiast `peak_starts_workdays`; bez `pv_share`.
- ZOSTAJE: `code-review` (jawne repo + `<baza>..HEAD`, baza cf60a0e), render kafla 390/1280 px (Playwright), potem `release` dopiero po weryfikacji 16.12 (ΔT: 14:30→2, 16:00→15, 21:00→8; brak „Sanitary Hot Water” 16–21), nie w oknie 23:30–00:30; po wydaniu `GET /api/tests` id 16 w_toku, `GET /api/cwu_peak`. Przegląd skuteczności ok. 22.12.

## Status (16.12.2026, wieczór, sesja 3)
- Weryfikacja 16.12 ZALICZONA: `dhw_restart_dt` 14:30→2, 16:00→15, 21:00→8 (przy każdej zmianie wartość mignęła na kilka sekund, 8→2→8→2, ustaliła się docelowo); `working_mode_2` 16–21 tylko Heating/Standby, brak „Sanitary Hot Water”.
- WYDANE 0.33.0: pytest 1668 passed (`/dev/shm` zapchany, basetemp w scratchpadzie), pubguard 0/7, push cf60a0e..efb3ad9, release v0.33.0 nie-draft, update z backup=true; zainstalowane 0.33.0, test `slot12_ab` id 16 `w_toku` (przeżył restart), `GET /api/cwu_peak` OK, brak propozycji „ΔT +1” (pending 0).
- Render kafla Playwright: 1280 px — kafel i odznaka v0.33.0 OK, konsola czysta. USTERKA: tabela 7 dób ma 603 px i wystaje z kontenera (1280: ucięta kolumna „Woda na starcie”; 390: poziome przewijanie całej strony, dokument 623 px). Poprawka: `class="day-body k-scroll"` na `#cwu-peak-body` (sprawdzona na żywo wstrzyknięciem klasy, dokument = 390 px); commit lokalny, NIE wydane — czeka na decyzję o 0.33.1.
- ZOSTAJE: decyzja o 0.33.1 (po poprawce render 390 px ponownie), pierwszy start gałęzi B (`last_triggered`), przegląd skuteczności ok. 22.12.
