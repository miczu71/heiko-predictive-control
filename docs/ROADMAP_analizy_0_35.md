# Heiko Predictive Control — co jeszcze można zmienić (stan 2026-12-19)

## Context
User pyta, jakie zmiany zostały w add-onie Heiko Predictive Control. Stan na żywo (19.12):
- Wersja 0.34.0 (`/config/addons/heiko_predictive_control`, publiczne repo, `main`).
- Test `slot12_ab` **id 16 w toku**, doby 15–28.12 (A = 5 min, B = 60 min). Do 28.12 bez zmian logiki testu i zapisów;
  drobne wydania (UI, odczyty) przeżywają restart (sprawdzone 15.12 i 17.12), ale nie w oknie kroku o północy.
- Odcinanie ogona wstrzymane do końca testu (zamierzone).
- Estymata końca CWU (`GET /api/dhw_cycles` → `eta`): model z 111 cykli; kalibracja ma po 2–3 cykle na koszyk,
  błąd 40+ min = 28 min (za mało danych, żeby coś stroić).
- Już zrobione (nie wracają): paleta stref taryfy (P1), odczyt `reduced_setpoint`, min 5 dla `circ_pump_stop_time`,
  całe T0–T4 jednego źródła taryf, H1–H5.

## Kandydaci (do wyboru przez usera)

### Teraz, w trakcie testu (bez zapisów do pompy)
1. **Alert błędów pompy (następca H4d).** Integracja `~/dev/heiko-heatpump-ha` 1.17.0: sensor aktywnych kodów błędów
   z `Err1`/`Err2` (sloty 0/1 ramki realtime, uint32 LE, opisy z `~/re/heiko/RAPORT_E2.md`); add-on: powiadomienie
   przy nowym kodzie. Ryzyko: odczyt nie sprawdzony na żywym błędzie — sensor `0` = brak błędu do potwierdzenia.
   Restart HA potrzebny dla integracji → po 28.12 albo za zgodą usera.
2. **Dług z przeglądów 0.32.0** (małe, jedno wydanie po 28.12): ręczna zmiana z przerwy > 30 min ginie przy starcie;
   oś doby w urlopie zapowiada wstrzymany docisk G13; `kwh_hdd` nie mówi, ile dób pominął; crash po ostatnim zapisie
   powrotnym gubi wynik; raport tygodniowy przy zerze HDD pisze „brak danych”.

### Po werdykcie `slot12_ab` (29.12)
3. **Wdrożenie wyniku testu**: zwycięski slot 12 jako stała nastawa (zapis przez integrację, za zgodą), wpis do
   Doradcy, powrót odcinania ogona (sam, po końcu testu — sprawdzić na żywo).
4. **Kolejny test A/B** z listy kandydatów testkitu (`docs/ROADMAP_new_tests.md`) — jeden naraz.

### Większe (wymagają wywiadu `grill-me` i roadmapy)
5. **Planer MPC z prognozą PV** (odkładany od 0.17.5): przesuwanie grzania podłogi/CWU na godziny z nadwyżką PV
   i taniej strefy G13. Prognoza PV już jest czytana w `day_extras.py` (tylko wyświetlanie). Największy potencjalny
   zysk, ale to nowe zapisy do pompy.
6. **Oszczędności wg źródła energii**: sensory `heiko_savings_*` nadal liczone zegarowo; koszt klimy poddasza
   wg źródła (PV/sieć/strefa) jak dla pompy.
7. **Estymata CWU v2**: model nieliniowy dopiero przy ~200 cyklach z przebiegiem (styczeń), skill `pomiar`.

### Obserwacja, bez kodu
8. Klima poddasza: skoki mocy > 800 W (defrost?) — rozstrzygnięcie wymaga próbkowania 1 min zamiast 5 min;
   watchdog AC poddasza nieprzećwiczony na żywo.

## Decyzja usera (19.12)
Do następnej roadmapy: **1. Alert błędów pompy** i **2. Dług z przeglądów 0.32.0**. Pozostałe (3–8) czekają.

Kolejność:
- E1 (teraz, bez restartów): wywiad `grill-me` dla alertu (format sensora: lista kodów vs liczba + atrybuty; które
  kody alarmują; kanał powiadomień), `docs/ROADMAP_errors_debt.md` w repo add-onu, plany z sekcją Wykonawca.
- E2 (worktree, w trakcie testu): kod integracji (sensor błędów, test dekodowania na zrzuconych ramkach) i kod
  add-onu (alert + 5 poprawek długu), TDD, workery + verifier. Bez wydań.
- E3 (od 29.12, po werdykcie `slot12_ab`): wydanie integracji 1.17.0 (restart HA robi user) i add-onu 0.35.0;
  weryfikacja: sensor `0`/pusta lista przy braku błędu, alert sprawdzony wstrzykniętą wartością w teście, UI 390 px.
  Rollback: integracja 1.16.0, add-on 0.34.0.

## Analiza danych — kandydaci (pytanie usera 19.12)
Istnieje: `analysis.py` (komfort, energia wg klasy T zewn., godziny pracy, COP wg klasy, „ideas”), `kpi.py`
(udział szczytu), `season.py`, `costs.py`, `dhw_model.py`/`dhw_eta.py`, `heating_runs.py`, `attic_runs.py`,
`battery_replay.py`, `floor_learn.py` (UA, e). Brakuje (grep: brak defrost, solar gain, per-room, dryfu):
- A. **COP vs temperatura zasilania i T zewn.** (dane od 12.10, ~2 mies.): ile % COP daje −1°C na krzywej →
  liczby dla Doradcy przy krzywej grzewczej.
- B. **Taktowanie i odszranianie**: starty/h i długość biegów wg T zewn.; wykrywanie odszraniania z danych
  minutowych (spadek Tuo/odwrócenie ΔT), ile kosztuje dziennie.
- C. **Pokoje i słońce**: tempo nagrzewania/stygnięcia każdego pokoju, zysk słoneczny z produkcji PV jako
  zastępnika nasłonecznienia → które pokoje odstają, materiał pod przyszły planer z PV.
- D. **Straty zasobnika CWU i anomalie doby**: spadek T zasobnika między cyklami (koszt trzymania wyższej nastawy);
  doba zużycia odbiegająca od oczekiwanej z modelu (kWh/HDD) → powiadomienie.

**Decyzja usera 19.12: wszystkie cztery (A–D) wchodzą.** Wszystko tylko odczyt, zero zapisów do pompy.

## Roadmapa łączona (`docs/ROADMAP_analizy_0_35.md` w repo add-onu)
| Etap | Zakres | Kiedy |
|---|---|---|
| E0 | Kopia tego planu do repo; wywiad `grill-me`: format sensora błędów, które kody alarmują; gdzie pokazać analizy (zakładka „Analizy” vs kafle Raportu), progi anomalii | teraz |
| E1 | **Przegląd danych (tylko odczyt, SSH read-only do bazy + historia HA):** rozdzielczość `telemetry` (15 min) i historii recordera dla Tuo/Tui/częstotliwości (odszranianie wymaga ~1 min; po odchudzaniu recordera sprawdzić retencję), czujniki pokoi, T zasobnika, PV. Wynik: dla A–D „wykonalne / wymaga zbierania danych od teraz” | teraz |
| E2 | Alert błędów: sensor w `~/dev/heiko-heatpump-ha` (1.17.0) + powiadomienie w add-onie | kod w trakcie testu |
| E3 | Dług 0.32.0 (5 punktów) | kod w trakcie testu |
| E4 | A. COP vs zasilanie/T zewn. (`analysis.py`, rozszerzenie `cop_by_class`; liczba „% COP na 1°C” dla Doradcy) | kod w trakcie testu |
| E5 | B. Taktowanie (z `heating_runs`) + detektor odszraniania; jeśli brak danych minutowych — najpierw zbieranie w `telemetry` z gęstszym próbkowaniem tylko dla 2–3 encji | po E1 |
| E6 | C. Pokoje: tempo grzania/stygnięcia per pokój, zysk słoneczny z PV (regresja na dobach bez grzania) | po E1 |
| E7 | D. Straty zasobnika (spadek T między cyklami → kWh i zł/dobę na +1°C nastawy) + anomalia doby vs kWh/HDD z modelu → powiadomienie (raz na dobę, z wyjątkami: urlop, test) | po E1 |
| E8 | Wydanie integracji 1.17.0 i add-onu 0.35.0 (`simplify` → `code-review` → `release`), restart HA robi user | od 29.12 |

Każdy etap: `docs/PLAN_<etap>.md` z sekcją Wykonawca, TDD, `sonnet-worker`/`haiku-worker` w worktree + verifier;
nowe ustawienia z domyślnymi w kodzie (`seed_from_options` nie zasiewa). Każda analiza ma test wsteczny na kopii
bazy produkcyjnej (liczby odtwarzalne zapytaniem). Rollback: add-on 0.34.0, integracja 1.16.0.
Ryzyka: brak danych minutowych (B) i krótka historia COP (A, od 12.10 — tylko przedział T zewn. tej zimy);
publiczne repo — wyniki z danymi domu tylko w prywatnym `/config/docs`.

## Dalszy tok
Wybrane punkty → skill `roadmap` (wywiad, `docs/ROADMAP_*.md` w repo add-onu, plan z rollbackiem do 0.34.0,
workery + verifier, `simplify` → `code-review` → `release`). Zapisy do pompy tylko po osobnym planie i zgodzie.

## Weryfikacja
- Testy: `PYTHONPATH=. pytest` plik po pliku, `--basetemp=/dev/shm/...`, venv `uv venv` w scratchpadzie.
- Po wydaniu: `ha-addon heiko_predictive_control GET /api/tests` (test id 16 dalej `w_toku`, jeśli przed 28.12),
  log add-onu bez błędów, UI 390/1280 px.

## Decyzje z wywiadu E0 (19.12, user)
- Alert błędów: powiadomienie przy każdym nowym kodzie (bit Err1/Err2), jedno na epizod, z opisem kodu; wyciszanie pojedynczych kodów później.
- Analizy A–D: nowa zakładka „Analizy” (Pulpit bez zmian).
- Anomalia doby: powiadomienie raz na dobę, próg ostrożny (>30% ponad model kWh/HDD, doba kompletna), bez urlopu i dób z testem zapisu.
- Sukces: sensor błędów pokazuje brak błędu na żywo, alert odpala się na wstrzykniętej wartości w teście; analizy odtwarzalne zapytaniem na kopii bazy.

## Wynik E1 — przegląd danych (19.12, tylko odczyt bazy add-onu)
- `telemetry`: próbkowanie **15 min**, 8063 chwil (26.09–19.12), 35 kluczy: częstotliwość sprężarki, ciśnienia, wentylatory,
  zawór, ΔT obiegu, 6 termometrów pokoi, moc PV (od 1.10), `cop_estimated` i `thermal_output_power` (od 12.10, tylko
  w trakcie pracy, 1813 punktów). `telemetry_hourly` pusta.
- `heating_runs`: 170 biegów od 26.10, **bez przebiegu minutowego** (start/koniec, kWh, zł, T zewn., T wody start/koniec).
- `dhw_cycles`: 173 cykle, przebieg minutowy `trace` (min, T wody) w cyklu; `daily_summary`: 451 wpisów.
- Wykonalność: **A (COP)** tak — `cop_estimated` + T wody + T zewn. z 15-min telemetrii (~19 dni pracy, wąski przedział T zewn.).
  **B taktowanie** tak, z `heating_runs`; **B odszranianie** tylko zgrubnie — 15 min nie rozdziela odszraniania (trwa kilka min);
  wymaga gęstszego próbkowania 2–3 kluczy (częstotliwość, ΔT, wentylator) od teraz, wynik po kilku tygodniach.
  **C pokoje** tak (6 termometrów, PV jako zastępnik słońca); pokoje bez termometru poza zakresem.
  **D straty CWU** tak, z `water_temperature` w telemetrii między cyklami (osobnego czujnika zasobnika nie sprawdzano);
  **anomalia doby** tak, z `daily_summary` i modelu kWh/HDD.
- Skutek dla planu: E5 dzieli się na E5a (taktowanie, od razu) i E5b (zbieranie 1-min dla odszraniania — zmiana
  `telemetry.py`, więc po 28.12 razem z wydaniem; niczego nie zmieniam w trakcie testu `slot12_ab`).

## Status etapów (19.12)
- E0 ZROBIONE (wywiad, decyzje wyżej). E1 ZROBIONE (wynik wyżej; tylko odczyt bazy, bez zmian w systemie). Commit 849bd3c (lokalnie, bez push).
- E2 ZROBIONE (19.12): integracja `~/dev/heiko-heatpump-ha` commit 1c67ff7 (sensor `sensor.heiko_heat_pump_error_codes`, 66 testów) i add-on commit 1881620 (`pump_errors.py`, powiadomienie na każdy nowy kod; 1701 testów). Bez wydań, bez push; verifier ACCEPT obu paczek; plan `docs/PLAN_E2.md`. Na żywo nieweryfikowane (sensor `0` przy braku błędu → E8).
- E3 ZROBIONE (19.12): dług 0.32.0, 5 punktów. Plan `docs/PLAN_E3.md` (5df92da); main: 9ea49c5 (pkt 1 i 4, `experiments.py`: restart po długiej przerwie nie nadpisuje ręcznej zmiany; crash po ostatnim zapisie powrotnym nie gubi wyniku, także przy przerwie >30 min) i 60882a9 (pkt 2 oś doby w urlopie bez zapowiedzi wstrzymanego docisku, pkt 3 `kwh_hdd` zwraca `skipped`/`skipped_days` + ostrzeżenie w wyniku, pkt 5 raport tygodniowy „bez grzania (0 stopniodni)”). Verifier: W1 REJECT→APPROVE (druga runda), W2 APPROVE. Pełny zestaw 1715 testów zielony (plik po pliku, basetemp na dysku — /dev/shm zapchany cudzym `hkf4`). Bez wydań, bez push, wersje nieruszone; `CHANGELOG [0.35.0] unreleased` ma wpisy.
- E4 ZROBIONE (19.12): A. COP vs T wody i T zewn. Plan `docs/PLAN_E4.md` (1912ef2); main: 77c8cdd (`analysis.py`: `telemetry_cop_rows`, `cop_regression` OLS z SE i `reliable_water`, `cop_grid`, `report["cop_curve"]`, linie w `data_gaps`; 20 testów w test_analysis, advisor/no_pump_writes zielone). Verifier APPROVE (SE zgodny z niezależnym Frisch-Waugh). Bez wydań, bez push, bez UI (zakładka „Analizy” po E7). Test wsteczny na kopii bazy: wynik (T wody nie tłumaczy COP, `reliable_water`=false) opisany w `/config/docs/ANALIZA_E4_cop.md`; odstępstwo: brak klucza `days`.
- E5a ZROBIONE (19.12): B. taktowanie. Plan `docs/PLAN_E5a.md` (953fad6); main: 102f36a (`analysis.py`: `cycling_by_class` — okres start→start przy przerwie ≤6 h, mediana/średnia, `starts_per_h`, `duty`, `short_share`, `kwh_per_run` per klasa T zewn.; `report["cycling"]`, 2 linie w `data_gaps`; 25 testów w test_analysis). Odstępstwo: `duty` = czas biegów mających okres / suma okresów (≤1). Verifier APPROVE (uwagi nieblokujące: brak testu granicy 6 h i strefy czasowej). Bez wydań, bez push, bez UI. Test wsteczny na kopii bazy (170 biegów): okres ok. 5–6,5 h, 0,15–0,20 startów/h, krótkie biegi ≤12 % — brak taktowania; wynik z liczbami domu: `/config/docs/ANALIZA_E5a_taktowanie.md`.
- E6 ZROBIONE (19.12): C. pokoje i słońce. Plan `docs/PLAN_E6.md` (7a7a8ab); main: 156c893 (`analysis.py`: `telemetry_room_samples`, `room_dynamics` — stygnięcie nocą (1–5) per pokój i nachylenie K/h na kW oddawania do sieci (10–14, OLS z SE, `reliable`), `rank_cooling`; `report["rooms"]`, 2 linie w `data_gaps`; 8 testów, test_analysis 33 zielone). Verifier REJECT→poprawione: znak licznika (`grid_power_entity`: + oddawanie, − pobór, README) — błąd był w planie, nie w workerze; poprawka kodu/testu/planu po potwierdzeniu na danych (noc mediana −881 W, południe p90 +3566 W). Bez wydań, bez push, bez UI. Test wsteczny (kopia bazy): salon odstaje (−0,12 K/h; 0,16 K/h na kW), reszta −0,04…0 i 0,015–0,056; wszystkie `reliable`; liczby domu: `/config/docs/ANALIZA_E6_pokoje.md`. Brak osobnego klucza PV w telemetrii (E1 mylił to z licznikiem sieci).
- E7 ZROBIONE (19.12): D. straty zasobnika + anomalia doby. Plan `docs/PLAN_E7.md` (fd62449); main: b7791b8 (W2: `day_anomaly.py` + hook w `main.py`, 14 testów; ACCEPT) i 50f235a (W1: `analysis.dhw_standby_loss`, `report["dhw_loss"]`, 7 testów; APPROVE). Bez wydań, bez push, bez UI. Test wsteczny (kopia bazy): straty ok. 1,1 kWh/dobę (górne ograniczenie, n=9 przerw), anomalie 30 %: 0 alarmów na 35 dobach — próg ostrożny; liczby: `/config/docs/ANALIZA_E7_zasobnik_anomalie.md`. Uwagi nieblokujące: brak testu braku `notify_service`, brak testów granic h≤0 i delta<3 K w W1.
- E7b-ui ZROBIONE (19.12): zakładka „Analizy”. Plan `docs/PLAN_E7b.md` (afa4f46); main: f1a2fbd (`/analizy`, `analizy.html`, `static/analizy.js` — sekcje A–D + `data_gaps`, polling tylko przy `running`; 14 testów node, `test_web` 124 zielone; backend bez zmian). Verifier APPROVE (uwagi: `none()` nie czyta `data_gaps`, słaba asercja w teście insightu B; siatka COP bez regresji poprawiona). Bez wydań, bez push; wizualna weryfikacja 390/1280 px w E8.
- Dalej: E5b i E8 (wydanie) od 29.12.
- E8 WYDANIE ZROBIONE (19.12, 10:57, na życzenie usera w trakcie testu `slot12_ab`): add-on 0.35.0 (GitHub release v0.35.0, main 3c74bdd, 1770 testów; na żywo `version` 0.35.0, log 0 ERROR/Traceback, test id 16 nadal `w_toku`, następny krok 20.12 00:00 → 60) i integracja 1.17.0 (`miczu71/heiko-heatpump-ha`, master a839414, CI release v1.17.0, 66 testów). Przed wydaniem: `simplify` (cf22e31), `code-review` high (1eb60b3), silent-failure-hunter (fb49b3a), security: bez podatności. Pominięte świadomie: refaktory altitude (experiments.py, wspólny model kWh/HDD, rejestr alertów), `recover_on_start` przy braku odczytu nadal przerywa test.
- OTWARTE po wydaniu: (1) user aktualizuje integrację w HACS do 1.17.0 i restartuje HA; (2) sprawdzić na żywo `sensor.heiko_heat_pump_error_codes` = 0 przy braku błędu; (3) UI zakładki „Analizy” 390/1280 px po przeliczeniu raportu (cache z 13.10, `?refresh=1` wystartowany 19.12); (4) E5b (gęstsze próbkowanie, odszranianie) od 29.12 — wydanie 0.36.0; (5) werdykt `slot12_ab` 29.12.
- WERYFIKACJA NA ŻYWO (19.12, ok. 11:30, po restarcie HA przez usera): integracja 1.17.0; sensor błędów `0`, `codes: []`. HA utworzyło go z prefiksem obszaru (`sensor.lazienka_dol_heiko_heat_pump_error_codes`), a add-on czyta `sensor.heiko_heat_pump_error_codes` → zmienione `entity_id` w rejestrze HA (cofnięcie: przywrócić starą nazwę). Zakładka „Analizy” v0.35.0: raport 10:55 z A–D, 390 i 1280 px bez poziomego przewijania, błędy konsoli tylko z przerwanych fetchy Pulpitu. Test id 16 `w_toku`. Punkty (1)–(3) z „OTWARTE” zamknięte; zostają (4) E5b i (5) werdykt.
- Kosmetyka do 0.36.0: „-0,0 %” w kaflu COP (ujemne zero), nazwy pokoi jako końcówki entity_id, niestylowany przycisk „Przelicz”; `pump_errors` przy braku encji milczy — dodać ostrzeżenie w logu.
