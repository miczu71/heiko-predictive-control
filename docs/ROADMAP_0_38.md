# Heiko Predictive Control 0.38.0 — błędy pompy, degradacja, oszczędności trybów, prognoza

## Context
Wywiad 21.12 (decyzje usera): **jedno wydanie 0.38.0 dla pkt 1–4**; alarmy tylko przez `notify_service` add-onu;
rozliczenie oszczędności = przedział niepewności, bez wyniku punktowego (przedział obejmuje 0 → „brak dowodu”);
pkt 5 (adaptacyjny G13, zapisy) **poza tą roadmapą**: tylko jako test A/B w testkicie, po wyniku E3 i za osobną zgodą.
Kandydaci i uzasadnienia: `PLAN_0_38_kandydaci.md`. Tylko odczyt i powiadomienia, **zero nowych zapisów do pompy**
(bramka: `tests/test_no_pump_writes.py`). Rollback całości: wydanie 0.37.0 (schemat bazy bez zmian; nowe klucze
`settings` ignorowane przez 0.37.0). Okno wydania: nie 23:30–00:30. Nowe ustawienia mają domyślne w kodzie
(`seed_from_options` nie zasiewa istniejącej bazy).

## Korekta planu (21.12)
Pkt 1 już istnieje: integracja `heiko-heatpump-ha` 1.17.0 (sensor `Error Codes`, atrybut `codes`) i
`pump_errors.py` (alert raz na epizod, podpięty w `main.py:207`, `test_pump_errors.py`). Na żywo 21.12: sensor
`sensor.heiko_heat_pump_error_codes` stan 0, `codes: []`. Zostaje kafel na Pulpicie.

## E1 — Kafel „Błędy pompy”
- Kod: kafel na Pulpicie (aktywne kody z opisami `pump_errors.DESCRIPTIONS_PL`; brak błędów = „brak”),
  endpoint w `web.py`. Wzorzec: istniejące kafle (`season.py` + szablon w `templates/`, `static/`).
- DONE: test endpointu (kody aktywne / brak / sensor niedostępny), kafel 390 i 1280 px bez przewijania strony.

## E2 — Degradacja COP i odszranianie
- `analysis.py`: tygodniowy COP znormalizowany do warunków (siatka Tout × Tuo z `cop_curve_cond`/`cop_freq`), spadek
  tydzień do tygodnia, liczba i koszt odszraniań (z `telemetry`). Alert `notify_service` przy spadku > próg
  (`cop_drop_alert_pct`, domyślnie 15%, min. 5 dób danych w siatce), jedno powiadomienie na epizod, stan w `settings`.
- DONE: testy; **test wsteczny na kopii bazy add-onu: liczba alarmów w historii 26.09–teraz** (fałszywe → wracam
  do progu z userem); sekcja w „Analizy”.

## E3 — Rozliczenie oszczędności trybów
- Moduł `savings.py`: regresja kWh~HDD na dobach bez trybów (odcinanie ogona, G13, urlop — z tabeli `pump_writes`
  i `settings`), predykcja baseline dla dób z trybem, różnica z przedziałem 95%. Wynik na kaflu Sezon i w raporcie
  tygodniowym; przedział obejmuje 0 → „brak dowodu”.
- DONE: testy (za mało dób → „za mało danych”, przedział obejmujący 0, doby z kilkoma trybami); test wsteczny
  w `/config/docs/ANALIZA_savings_0_38.md` (bramka decyzji o pkt 5).

## E4 — Prognoza 24–72 h
- `forecast_view.py`: `ha_client.get_forecast` (encja pogody z ustawień) → HDD jutra i tygodnia × kWh/HDD sezonu
  (`season._forecast`) → kWh i zł; model podłogi (`floor_model`) → przewidywana temperatura pokoi.
  Kafel „Jutro”, linia w raporcie tygodniowym. Alert „dom stygnie szybciej niż model” (rzeczywistość vs model
  > `model_drift_k`, domyślnie 1,5°C przez 3 h), bez alarmu przy otwartych oknach/urlopie.
- DONE: testy (brak prognozy, błąd usługi); odchyłka modelu na historii z bazy i liczba fałszywych alarmów.

## Wydanie 0.38.0 (po E4, jedna ciągłość)
`simplify` → `code-review` (+ silent-failure-hunter, pr-test-analyzer, security; repo + `<baza>..HEAD`,
baza = `6dc8ea5`) → poprawki → `release` (bump `config.yaml` na `0.38.0`, CHANGELOG, pełne testy w tle z
`--basetemp=/dev/shm`, grep danych prywatnych, push `main`, `gh release create v0.38.0`, `check_updates` → `update`)
→ weryfikacja na żywo (test `slot12_ab` id 16 nietknięty, log bez ERROR, ingress 390/1280 px).

## Status
- E0 ZROBIONE (21.12): roadmapa i plan w repo (commit 82183a0).
- E1 ZROBIONE (21.12): kafel „Błędy pompy” — `pump_errors.current()`, `GET /api/pump_errors` (bez cache, `get_state`
  wstrzykiwany do `create_app`), `errors-tile` + `static/pump_errors.js`. Commit 48fcb69 na `main` (bez pusha).
  Weryfikacja: test_pump_errors + test_web + test_no_pump_writes 191 passed (worker i verifier niezależnie),
  verifier APPROVE, `node --check` JS ok. **Nieweryfikowane: renderowanie kafla w przeglądarce 390/1280 px** —
  do zrobienia na żywo po wydaniu 0.38.0 (ingress). `check()` i alert bez zmian.
  Uwagi: /dev/shm (64 MB) zapełniony cudzymi katalogami testowymi → pytest z `--basetemp` w scratchpadzie;
  `pump_errors.js` bez testu JS (jak `season.js`).

## E2 — Wykonawca (paczka jedna, „ryzyko” → `sonnet-worker`; statystyka + alert)
Repo: `/config/addons/heiko_predictive_control`, pakiet `heiko_predictive_control/heiko_predictive_control/`. Baza `80ae234`.
Odchylenie od opisu E2: logika w **nowym module `cop_trend.py`** (analysis.py ma 935 linii), do `analysis.py` tylko
wpięcie `report["cop_trend"]` w `compute_report` (obok `cop_curve_cond`/`cop_freq`, ~l. 901).
- `cop_trend.py`: `weekly(conn, tz, now)` → lista tygodni (ISO, lokalny `tz`, tylko zakończone) z `index`, `days`,
  `drop_pct` vs tydzień wcześniej, `defrost: {episodes, kwh, cost_pln}`. Indeks tygodnia = Σ COP / Σ ref(komórka)
  po próbkach z `analysis._telemetry_cop_samples(conn, "water_temperature")`; komórka = (`outdoor_class(Tout)`, pasmo T wody
  z `COND_VARIANTS`), ref = średni COP komórki z całej historii (komórki n<5 pomijane; 1,0 = typowo). Tydzień z <5 dób
  próbek w siatce → `index: None` (bez alertu).
- Odszranianie: brak jawnego klucza w telemetrii, proxy = `working_mode`=2, `compressor_frequency`>0,
  `fan_1_speed`=0, `ambient_air_temperature`<7 (na kopii bazy ~4% próbek przy Tout<7). Epizod = ciąg kolejnych próbek.
  Energia z `electrical_power` × odstęp próbek (sprawdź jednostkę i interwał w telemetry.py), koszt wg ceny używanej w
  `season.py`/`costs.py` (nie wymyślaj nowej). W sekcji i docstringu opisz to jako **szacunek (proxy)**.
- `check(conn, settings, now, get_state/notify wstrzykiwane)`: alert, gdy `drop_pct` ostatniego zakończonego tygodnia >
  `settings.get("cop_drop_alert_pct", 15)`; tylko `notify` (`notify_service`), wzorzec `pump_errors.check` (stan w
  `settings` pod kluczem `cop_drop_alert`, epizod kończy tydzień z drop ≤ próg, nieudane `notify` → ponów, brak
  `notify_service` → tylko log). Wołane raz na dobę/po przeliczeniu raportu (NIE co cykl pętli A — zapytanie jest
  ciężkie): znajdź w `main.py`, gdzie liczy się `compute_report`, i podłącz przez `guard(...)`.
- Sekcja w „Analizy”: `static/` + szablon wg istniejących sekcji (np. `cop_freq`): tabela tygodni (indeks, spadek %,
  doby, odszraniania: epizody/kWh/zł) i jedna linia werdyktu; brak danych → „za mało danych”.
- Testy `tests/test_cop_trend.py` (tdd): tydzień bez spadku, spadek >próg → 1 powiadomienie, kolejny tydzień nadal
  spadek → brak 2. powiadomienia, powrót poniżej progu i nowy epizod → powiadomienie, <5 dób → `None`, `notify` zwraca
  False → ponowienie, proxy odszraniania (epizody, brak przy Tout≥7). `tests/test_no_pump_writes.py` musi przechodzić.
- DONE: testy zielone (`test_cop_trend`, `test_analysis`, `test_no_pump_writes`, `test_main_wiring`; pytest z
  `--basetemp` w scratchpadzie, `test_analysis` ~160 s → w tle); wpięcie w main + sekcja Analiz; skrypt wsteczny
  `scripts/`-niepotrzebny — **test wsteczny robię ja** na kopii bazy `.../scratchpad/db/heiko_predictive_control.db`
  (tylko do odczytu; worker dostarcza funkcję `weekly` działającą na dowolnym `conn`).
- NIE RÓB: żadnych zapisów do pompy/`ha_client.set_*`, zmian schematu bazy, zmian `pump_errors.py`, `season.py`,
  bumpu wersji/CHANGELOG, commitów, pushy, dotykania `/dev/shm`.
- E2 ZROBIONE (21.12): `cop_trend.py` (indeks tygodniowy Σcop/Σref po siatce Tout × pasmo T wody (35/45, nie COND_VARIANTS),
  odszranianie = proxy fan_1_speed=0 przy pracującej sprężarce i Tout<7), alert `notify_service` (stan `cop_drop_alert`,
  próg `cop_drop_alert_pct` 15), job `run_cop_trend` 01:10, sekcja w „Analizy”. Commit 079514f na `main` (bez pusha).
  Weryfikacja: test_cop_trend 12, analizy_js 48, main_wiring 10, no_pump_writes 45 (dodano cop_trend), test_analysis 91;
  verifier APPROVE. **Test wsteczny** na kopii bazy (dane od 12.10 = COP_SINCE, nie od 26.09): 10 tygodni, indeks 0,98–1,02,
  największy spadek 2,2% → 0 alarmów przy progu 15%; odszraniania 0–18 epizodów/tydz., 0–1,5 kWh, ~0,4 zł/tydz. (cena 0,73 zł/kWh).
  Nieweryfikowane: render sekcji w przeglądarce, cron na żywo. Uwagi z verifiera (do code-review): `section` nie łapie
  wyjątków (błąd położy `compute_report`); przy pustym `notify_service` epizod ustawiany bez ogłoszenia.

## E3 — Wykonawca (paczka jedna, „ryzyko” → `sonnet-worker`; statystyka). Baza: `5bd2e03`
Repo: `/config/addons/heiko_predictive_control`, pakiet `heiko_predictive_control/heiko_predictive_control/`. Worktree `wt new … e3-savings`.
Nowy moduł **`savings.py`** (tylko odczyt; dopisać do `tests/test_no_pump_writes.py` jak `cop_trend`).
- Doba z trybem = (a) zapis `pump_writes` `ok=1`, `test_id IS NULL`, `entity_id = experiments.MODE_WRITE_ID` (odcinanie ogona, doba lokalna
  z `ts` — naiwny czas lokalny add-onu), (b) zapis `entity_id LIKE '%heating_curve_parallel_shift'`, `test_id IS NULL` (G13 / urlop),
  (c) doba w oknie urlopu (`vacation.is_active`-logika na `vacation_from/to`; brak historii okien → tylko z (b)). Doby z testami
  (`test_id NOT NULL`, `day_anomaly`) wykluczone z obu grup. Etykieta trybu(ów) per doba: `tail_cut` | `g13` | `urlop`.
- Doba bez trybu = baseline do regresji kWh ~ a + b·HDD (OLS, bez numpy jeśli go nie ma w `requirements.txt`). kWh doby = floor+dhw
  z `costs.build(..., "day")`, tylko `kwh > 0` i `d >= data_from`; HDD = `season._hdd` ze średniej dobowej temperatury zewn. z telemetrii
  (to samo źródło co `cop_trend`; jeśli brak → powód). Min. 14 dób baseline (`season.MIN_DAYS`) i ≥3 doby z trybem, inaczej „za mało danych”.
- Wynik per tryb i razem: Σ(baseline_pred − rzeczywiste) kWh i zł (cena `cop_trend.pump_price`) z przedziałem 95% (błąd predykcji OLS:
  t-Studenta/1,96 dla n>30, wariancja reszt + niepewność parametrów; doby sumowane niezależnie). Przedział obejmuje 0 → `verdict
  "brak dowodu"`; >0 → „oszczędność”, <0 → „strata”. Doba z kilkoma trybami: osobna etykieta `mieszane`, liczona tylko w sumie.
- Wyjście: `build(conn, settings, now)` → dict `{status, days_baseline, days_mode, by_mode:{...,kwh,kwh_lo,kwh_hi,pln,...,verdict}, total}`.
  Wpięcie: pole `savings` w `season.build` (kafel Sezon: 1–2 linie tekstu w `static/season.js`) i linia w `weekly_report.py`.
  Poza sezonem / błąd modułu → `None`, bez wyjątku do `season.build` (try/except z logiem, nie cichy).
- Testy `tests/test_savings.py` (tdd): za mało dób → „za mało danych”; przedział obejmuje 0 → „brak dowodu”; wyraźna oszczędność
  (syntetyczne dane z szumem, seed); doba z kilkoma trybami; doba z testem wykluczona; brak temperatury. + `test_season`, `test_web`
  (season), `test_weekly_report`, `test_no_pump_writes` zielone.
- DONE: testy zielone; **test wsteczny robię ja** na kopii bazy → `/config/docs/ANALIZA_savings_0_38.md` (bramka decyzji o pkt 5).
- NIE RÓB: zapisów do pompy/`ha_client.set_*`, zmian schematu bazy, zmian `pump_errors.py`/`cop_trend.py`, bumpu wersji/CHANGELOG,
  commitów, pushy, `/dev/shm` (pytest z `--basetemp` w scratchpadzie; testy >60 s w tle).
- E3 ZROBIONE (21.12): `savings.py` (OLS kWh~HDD na dobach bez trybów, przedział predykcji sumy 95%, „brak dowodu” gdy obejmuje 0),
  pole `savings` w `season.build` (try/except+log), linia w `weekly_report.py`, `season.js`. Commit 57df58d na `main` (bez pusha).
  Weryfikacja: 99 passed (test_savings 13, season, weekly_report, no_pump_writes) niezależnie worker i verifier; verifier APPROVE.
  **Test wsteczny** (kopia bazy 19.12): baseline tylko 14 dób, 24 dób z trybem → ogon „strata” −20 kWh (3 doby), G13 brak dowodu,
  razem −52 kWh [−96, −8] — najpewniej artefakt cienkiego baseline; raport `/config/docs/ANALIZA_savings_0_38.md`; **pkt 5 NO-GO**.
  Do code-review: podnieść próg dób baseline (~21) i/lub kontrola zakresu HDD baseline vs doby z trybem; hedge w
  `test_test_day_excluded_from_both_groups`; testy weekly_report z fake `costs.build` bez floor/dhw maskują błąd try/except;
  `season.build` robi dodatkowe `costs.build` (cache 3600 s). Nieweryfikowane: render w przeglądarce, `test_web` z nowym polem.

## E4 — Wykonawca (paczka jedna, „ryzyko” → `sonnet-worker`; prognoza + alert dryfu). Baza: `a465fa4`
Repo: `/config/addons/heiko_predictive_control`, pakiet `heiko_predictive_control/heiko_predictive_control/`. Worktree `wt new … e4-forecast`.
Nowy moduł **`forecast_view.py`** (tylko odczyt + `notify`; dopisać do `OBSERVING_MODULES` w `tests/test_no_pump_writes.py`).
- `build(conn, settings, now, get_forecast=ha_client.get_forecast)` → `{status, tomorrow:{hdd, kwh, pln, mean_c, room_c}, week:{hdd, kwh, pln}, reason}`.
  Prognoza: `get_forecast(settings["weather_entity"], "daily")` (przy braku/None: powód „brak prognozy”, bez wyjątku); temperatura
  dobowa = (temperature+templow)/2 gdy jest templow, inaczej temperature. HDD = `season._hdd`. kWh/HDD i cena = `season._forecast`
  (`rate` z `costs.build` sezonu, ta sama logika co kafel Sezon — wydziel wspólną funkcję zamiast kopiować, jeśli to proste; cena = `cop_trend.pump_price`).
  Poza sezonem / za mało dób (`season.MIN_DAYS`) → `status "za mało danych"`. Tydzień = 7 kolejnych dób od jutra (brakujące → tylko dostępne, `days` w wyniku).
- `room_c`: przewidywana temp. pokoi na jutro 06:00 z `floor_model.simulate` (`floor_learn.load_model`; start = ostatni `indoor_temp_c`
  z `cycles`, `qf0`=0, godzinowa prognoza `get_forecast(..., "hourly")` dla T zewn., nastawa = ostatnia `plan_setpoint_c`/`water_setpoint_c` z telemetrii);
  model niezaakceptowany (`rmse_c` None / źródło `domyślny`) → `room_c: None`.
- `drift_check(conn, settings, now, notify=ha_client.notify)`: alert „dom stygnie szybciej niż model”, gdy skumulowany błąd modelu
  (kolumna `model_err_c`, zmierzone − przewidziane; **sprawdź w `db.py`/`cycle.py` semantykę i tabelę**) z ostatnich 3 h < −`model_drift_k`
  (domyślnie 1,5 °C). Bez alarmu: okno otwarte (`open_since` / `window_open`), urlop (`vacation.is_active`), brak ≥ 80% próbek z 3 h.
  Wzorzec stanu i ponowień: `cop_trend.check` (klucz `settings` `model_drift_alert`, jedno powiadomienie na epizod, brak `notify_service` → log).
  Wołane co godzinę z jobu w `main.py` przez `db_job` (wzór `run_cop_trend`).
- Wpięcie: pole `forecast` w `GET /api/season`? **Nie** — osobny `GET /api/forecast` w `web.py` (cache jak sezon, bez zapisów),
  kafel „Jutro” (`static/forecast.js` + szablon obok kafla Sezon; kafel mieści się w 390 px bez przewijania strony), linia w `weekly_report.py`
  (błąd modułu → log + brak linii, jak `savings`).
- Testy `tests/test_forecast_view.py` (tdd): brak prognozy (None), błąd usługi (wyjątek/None), poza sezonem, za mało dób,
  poprawny HDD/kWh/zł na danych syntetycznych, `room_c` None przy modelu domyślnym; drift: alarm raz na epizod, brak przy otwartym oknie / urlopie / za mało próbek,
  powrót poniżej progu kończy epizod, `notify` False → ponowienie. + `test_web` (endpoint), `test_weekly_report`, `test_no_pump_writes`, `test_main_wiring`.
- DONE: testy zielone; **test wsteczny robię ja** na kopii bazy (`.../scratchpad/bt/copy.db`): rozkład 3-h skumulowanego błędu modelu i liczba
  alarmów od 12.10 przy progu 1,5 °C (fałszywe → wracam do progu z userem).
- NIE RÓB: zapisów do pompy/`ha_client.set_*`, zmian schematu bazy, zmian `pump_errors.py`/`cop_trend.py`/`savings.py` (poza ewent. wydzieleniem
  wspólnej funkcji w `season.py` bez zmiany zachowania), bumpu wersji/CHANGELOG, commitów, pushy, `/dev/shm` (pytest z `--basetemp` w scratchpadzie; testy >60 s w tle).
- E4 ZROBIONE (21.12): `forecast_view.py` (`build`, `line`, `drift_check`), `GET /api/forecast`, kafel „Jutro” (`forecast.js`), linia w raporcie
  tygodniowym, job `run_model_drift` co godz. (:20), `season._rate` wydzielone z `_forecast` (bez zmiany zachowania). Commit f88e037 na `main` (bez pusha).
  Weryfikacja: worker 151 + test_web 129 passed; verifier APPROVE (126 passed, test_web tylko `-k forecast`). **Test wsteczny** (kopia bazy 19.12):
  2019 okienek 3 h, suma `model_err_c` mediana −0,03, p5 −0,45, min −1,47 °C → 0 alarmów przy progu 1,5 (próg bez fałszywych alarmów, czułości nie da się zmierzyć).
  Nieweryfikowane: render kafla 390/1280 px, format `datetime` z encji pogody w HA, cron na żywo. Uwagi do code-review: `_rate` liczy kWh z klimatyzacją,
  a cena = pompa (podłoga+CWU); `drift_check` sprawdza tylko ostatni wiersz `window_open=1`.
- SIMPLIFY ZROBIONE (21.12): `pump_price` → `costs.py`, `_tz` w cop_trend (fca26d8). Pominięte (do raportu): wspólny `episode_alert`, `settings_float`,
  rejestr linii raportu, cache `cop_trend.section`, N+1 w `savings`/`forecast_view` po dobach, dublet `costs.build` w season/savings.

## Poprawki po code-review (R1) — Wykonawca (`sonnet-worker`, jedna paczka). Baza: HEAD po `fca26d8`
Pakiet `heiko_predictive_control/heiko_predictive_control/`. Wszystko TDD, test-first.
1. `savings.py` (~l.50-56): doba z etykietą `urlop` NIE dostaje `g13` (zapis przesunięcia krzywej na urlopie robi `vacation_exec` tą samą ścieżką). Test: doba urlopu z zapisem shift → tylko `urlop`.
2. `analysis.py` (~l.901-908): wywołanie `cop_trend.section` w `try/except Exception` + `logger.warning(..., exc_info=True)` → `report["cop_trend"] = None`. Test: `section` rzuca → `compute_report` nie rzuca (znajdź istniejący tani test wzorca; nie uruchamiaj pełnego test_analysis więcej niż raz).
3. `cop_trend.check` i `forecast_view.drift_check`: przy pustym `notify_service` tylko log (warning) i `return None` BEZ `set_setting(active=True)` (powiadomienie dojdzie, gdy usługę ustawiono później). Dostosuj istniejące testy „brak notify_service”. NIE zmieniaj `pump_errors.py`.
4. `savings._t975`: df>30 → `1.96 + 2.4/df` (df=58 ≈ 2.00); test na wartości df 31 i 58 (tolerancja 0,01 względem 2.040 i 2.002).
5. `forecast_view._room_c`: start z ostatniego `indoor_temp_c` tylko gdy `ts` ≤ 1 h od `now` (`_same_clock`), inaczej `None`; test.
6. Testy: (a) `test_forecast_view.py::test_drift_alert_once_per_episode` — po pierwszym alercie dosyp świeże próbki `-0.2` do NOW+1h, by dedupe było realnie sprawdzane (usunięcie `if active: return None` ma wywalić test); (b) `test_weekly_report.py` — fake `costs.build` rozszerz o `coverage`, `buckets[].floor/dhw`, `totals.floor/dhw`, żeby `savings.build`/`forecast_view.build` nie rzucały KeyError połykanego przez except, oraz jeden test, że linie „Tryby”/„Prognoza” faktycznie powstają przy realnych (niezmockowanych) modułach, jeśli to tanie; (c) `test_costs.py`: `costs.pump_price` — średnia ważona Σpln/Σkwh floor+dhw (`pytest.approx`), kwh==0 → None, wyjątek z `build` → None; (d) `test_savings.py:~130` usuń hedge `or status=="za_malo_danych"`; (e) `test_analizy_js.py` zamień `"3" in html` na asercję wiersza/kolumny dób.
DONE: `pytest tests/test_savings.py tests/test_cop_trend.py tests/test_forecast_view.py tests/test_costs.py tests/test_weekly_report.py tests/test_analizy_js.py tests/test_main_wiring.py tests/test_no_pump_writes.py tests/test_season.py` zielone (--basetemp w scratchpadzie).
NIE RÓB: zmian pump_errors.py, schematu bazy, zapisów do pompy, bumpu wersji/CHANGELOG, commitów, /dev/shm, refaktorów poza listą.

## WYDANIE 0.38.0 — ZAMKNIĘTE (21.12, ~20:10)
Commit release f113535, `gh release v0.38.0` (nie draft), Supervisor: zainstalowana 0.38.0, stan `started`. Pełne testy: **1941 passed** (bez `tests/test_rooms.py` —
brak modułu `yaml` w tym środowisku, plik poza diffem). pubguard 0 oflagowanych; grep LAN/sekretów w diffie pusty; brak nowych obrazów/zależności.
Review: simplify (fca26d8), code-review high + silent-failure-hunter + pr-test-analyzer + security → poprawki R1 (c008493), verifier APPROVE (test mutacyjny dedupe dryfu).
Na żywo: log po restarcie 0 ERROR/CRITICAL/Traceback, joby `run_cop_trend`/`run_model_drift` dodane; `/api/forecast` i `/api/pump_errors` 200; Pulpit 1280 i 390 px
(bez przewijania poziomego): plakietka v0.38.0, kafle Błędy pompy („brak”), Jutro („13 kWh, 9 zł · 3 °C”), Sezon; sekcja „Degradacja COP” w Analizach renderuje „za mało próbek”.
Zrzuty: /config/playwright/heiko038-{1280,390}.png, heiko038-analizy-390.png.
Nieweryfikowane: pierwsze uruchomienie crona 01:10 (`run_cop_trend`) i godzinnego `run_model_drift` (log po restarcie obejmował 6 min); wiersz „Tryby” w rozwiniętym kaflu Sezon;
Analizy przy 1280 px; test `slot12_ab` id 16 (przerwany 20.12) nie sprawdzany osobno. Do sprawdzenia jutro: log po 01:10 bez ERROR.
Rollback: wydanie 0.37.0 (schemat bazy bez zmian). Propozycje na później (poza wydaniem): wspólny `episode_alert`, `settings_float`, cache `cop_trend.section`, N+1 po dobach w savings/forecast_view, `config.yaml` bez opcji `cop_drop_alert_pct`/`model_drift_k` (tylko ustawienia w bazie).
