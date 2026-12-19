# Heiko Predictive Control — analizy E–I (0.36.0)

## Context
0.35.0 (19.12) dodała analizy A–D i zakładkę „Analizy”. User pyta, co jeszcze da się policzyć. Przegląd kodu
(`analysis.py`, `catalog.TELEMETRY_SENSORS`, `floor_model.py`, `season.py`) i wyników A–D (`/config/docs/ANALIZA_E*.md`):
- Analiza A nic nie wykazała: `water_temperature` to nie zasilanie. Telemetria 15 min ma jednak `condenser_temperature`,
  `water_circuit_delta_t`, `compressor_frequency`, `thermal_output_power`, `cop_estimated` (od 12.10).
- `floor_model.horizon_errors` już istnieje (błąd prognozy przy dopasowaniu), ale nikt go nie śledzi na nowych danych.
- PV: oddawanie z licznika sieci (`grid_power_entity`, + oddawanie) w telemetrii, prognoza Solcast w `day_extras.py`.

**Wybór usera (19.12):** E. A2 COP vs T skraplania, F. COP vs częstotliwość, G. trafność modelu podłogi,
H. potencjał PV dla planera, I. punkt równowagi budynku. Wszystko tylko odczyt, zero zapisów do pompy.
Ograniczenie: test `slot12_ab` (id 16) trwa do 28.12 — kod w worktree, wydanie 0.36.0 od 29.12 razem z E5b i kosmetyką.

## Roadmapa (`docs/ROADMAP_analizy_0_36.md` w repo add-onu; skill `roadmap`)
| Etap | Zakres | Moduł / wynik |
|---|---|---|
| E0 | Kopia planu do repo; krótki wywiad `grill-me` (progi wiarygodności, czy H liczy też taniej strefy G13, gdzie w zakładce) | ROADMAP |
| E1 | Przegląd danych na kopii bazy (`mode=ro`): pokrycie `condenser_temperature`, `compressor_frequency`, `thermal_output_power` w trybie grzania; czy `water_temperature + delta_t` ≈ skraplacz | wykonalność E–I |
| E2 | **E. A2**: `telemetry_cop_rows` z wyborem kolumny (skraplacz albo T wody + ΔT), ta sama `cop_regression`/`cop_grid` → „% COP na −1 °C krzywej” (`report["cop_curve_cond"]`); Doradca dostaje liczbę tylko przy `reliable` | `analysis.py` |
| E3 | **F. COP vs częstotliwość**: regresja COP ~ T zewn. + częstotliwość (wspólny `_solve` z E4), koszyki częstotliwości → `report["cop_freq"]`, insight „niska/wysoka modulacja” | `analysis.py` |
| E4 | **G. Trafność modelu podłogi**: `horizon_errors` na danych spoza okna dopasowania (ostatnie 14 dób), MAE 1/3/6 h per pokój, trend tygodniowy → `report["floor_fit"]` | `analysis.py` + `floor_model.py` (odczyt) |
| E5 | **H. Potencjał PV**: godziny oddawania > próg vs godziny pracy pompy poza PV; górna granica kWh i zł do przeniesienia (ceny z `energy_source.price`/`tariff_feed`), ograniczona pojemnością podłogi z `floor_learn` → `report["pv_shift"]` | `analysis.py` |
| E6 | **I. Punkt równowagi**: regresja odcinkowa dobowych kWh (`daily_summary`) vs średnia T zewn. → T równowagi i strata W/K; porównanie z bazą HDD w `season._hdd` i `day_anomaly`; tylko raport (zmiana bazy HDD = osobna decyzja) | `analysis.py` |
| E7 | UI: sekcje E–I w `static/analizy.js` + `data_gaps`; kosmetyka z 0.35.0 (ujemne zero „-0,0 %”, nazwy pokoi, przycisk „Przelicz”, ostrzeżenie w logu `pump_errors` przy braku encji) | `analizy.js`, `pump_errors.py` |
| E8 | Od 29.12: E5b (próbkowanie 1 min dla odszraniania) wg starego planu, potem `simplify` → `code-review` → `release` 0.36.0 | wydanie |

Każdy etap: `docs/PLAN_<etap>.md` z sekcją Wykonawca, TDD, `sonnet-worker` w worktree + `verifier`; test wsteczny
na kopii bazy z wynikiem w prywatnym `/config/docs/ANALIZA_E*_*.md` (dane domu nie trafiają do publicznego repo).
Nowe ustawienia (próg PV itp.) z domyślnymi w kodzie — `seed_from_options` ich nie zasieje.

Do ponownego użycia: `analysis._ols1`, wspólny `_solve` (refaktor przed 0.35.0), `telemetry_cop_rows`, `_telemetry_series`,
`floor_model.horizon_errors`/`load_model`, `energy_source.price`, `heating_runs.load_runs`, `data_gaps`.

## Ryzyka
- E/F: `cop_estimated` może być wyliczany przez integrację z tych samych wielkości → zależność pozorna; E1 sprawdza,
  czy `thermal_output_power / electrical_power` daje to samo.
- H: oddawanie to dolne ograniczenie PV (bateria, zużycie domu) — wynik jako górna granica zysku, nie obietnica.
- I: wąski zakres T zewn. tej zimy; mało dób > 10 °C → T równowagi z dużym SE (zgłaszane w `data_gaps`).

## Weryfikacja
- Testy: `PYTHONPATH=. pytest` plik po pliku, `--basetemp` na dysku (nie /dev/shm), venv `uv` w scratchpadzie; testy node dla `analizy.js`.
- Każda analiza odtwarzalna skryptem na kopii bazy (liczby w `ANALIZA_*.md`).
- Po wydaniu 0.36.0 (od 29.12): `ha-addon heiko_predictive_control GET /api/report?refresh=1` ma klucze E–I, zakładka „Analizy” 390/1280 px
  bez poziomego przewijania, log bez ERROR/Traceback, `/api/tests` — test zakończony, nowy nie przerwany.
- Rollback: add-on 0.35.0.

## Decyzje z wywiadu E0 (19.12, user)
- Liczba jest wnioskiem (i trafia do Doradcy) tylko przy istotności |t| ≥ 2 i dość dobach; inaczej „za mało danych”.
- H liczony w dwóch wariantach: przesunięcie na nadwyżkę PV oraz sama tania strefa G13 bez PV.
- UI: kolejne sekcje w zakładce „Analizy”, A2 obok analizy A.
- Sukces: każda liczba odtwarzalna skryptem na kopii bazy; zero zapisów do pompy.

## Wynik E1 — przegląd danych (19.12, kopia bazy `mode=ro`)
Czujniki: `outdoor_unit_outlet_temperature` (Tuo) = zasilanie, `…inlet…` (Tui) = powrót, `condenser_temperature` (Tc) =
wolna temperatura obiegu grzewczego (nie skraplanie), `water_temperature` (Tw) = zasobnik CWU. `water_circuit_delta_t`
= Tw−Tc, miesza dwa obiegi — nie używać. Analiza A nic nie wykazała, bo brała Tw.
`cop_estimated` = stały przepływ × (Tuo−Tui) / moc z zewnętrznego licznika.

Poprawki do tabeli etapów (zastępują ją tam, gdzie się różnią):
- **E2 (A2):** regresja COP ~ T zewn. + Tc (czujnik niezależny od licznika COP), obok wariant z Tuo z zastrzeżeniem, że
  Tuo siedzi też w liczniku COP (pozorna zależność). Zamiast „T wody + ΔT”. Zakres Tc i Tuo w grzaniu jest wąski,
  więc możliwy wynik to „za mało zmienności” — to też wynik.
- **E3 (F):** częstotliwość ma szeroki zakres, wykonalne.
- **E4 (G):** model podłogi jest jednostrefowy (średnia pokoi, tabela `cycles` loop=heiko), więc bez „per pokój”;
  `horizon_errors` daje RMSE (nie MAE); tygodnie sprzed `fitted_at` są in-sample i tak oznaczone.
- **E5 (H):** jest licznik sieci (+ oddawanie), licznik energii pompy i `tariff_hours`; wykonalne. Oddawanie jest po baterii.
- **E6 (I):** `daily_summary` (energy.kwh, ok. 90 dób) + T zewn. z telemetrii; CWU jako stały składnik.

## Status etapów
- E0 ZROBIONE (19.12): plan w repo, decyzje z wywiadu.
- E1 ZROBIONE (19.12): przegląd danych (wyżej); weryfikacja: `quick_check` kopii bazy ok, liczby w `/config/docs/ANALIZA_E1_0_36_dane.md`. Commit a7efddb (lokalnie, bez push).
- E2 ZROBIONE (19.12): `report["cop_curve_cond"]` (tc, tuo), commit f5c6a0c (lokalnie, bez push). Weryfikacja:
  test_analysis 47 (verifier APPROVE), test_web 124, test_no_pump_writes 44; test wsteczny w
  `/config/docs/ANALIZA_E2_0_36_cop_obieg.md`. Tc wyszedł ze znakiem sprzecznym z fizyką, więc Doradca liczby nie dostaje.
- E3 ZROBIONE (19.12): `report["cop_freq"]` + linia w Doradcy, commit 96c1b91 (lokalnie, bez push). Weryfikacja:
  test_analysis 54 (verifier APPROVE), test_web 124, test_no_pump_writes 44; test wsteczny w
  `/config/docs/ANALIZA_E3_0_36_cop_czestotliwosc.md` — wynik wiarygodny, werdykt ten sam z błędem po dobach.
- E4 ZROBIONE (19.12): `report["floor_fit"]` + ostrzeżenie w Doradcy, commit 00702ae (lokalnie, bez push).
  „W próbie” = tylko 14 dób przed `fitted_at`; tylko miesiące grzewcze. Weryfikacja: test_analysis 64, test_web 124,
  test_no_pump_writes 44, verifier APPROVE; test wsteczny w `/config/docs/ANALIZA_E4_0_36_model_podlogi.md`.
  Do decyzji przy E7/wydaniu: ostrzeżenie opiera się głównie na danych wrzesień–październik, a `data_gaps` wciąż mówi „bezwładność niezidentyfikowana”, choć model ma `identified=True`.
- E5 ZROBIONE (19.12): `report["pv_shift"]` + linia w Doradcy, commit a19f4fb (lokalnie, bez push). Weryfikacja:
  test_analysis 75, test_web 124, test_no_pump_writes 44 (worker), verifier APPROVE (sam puścił `-k pv_shift`, 10
  passed); test wsteczny w `/config/docs/ANALIZA_E5_0_36_pv.md`: nadwyżka PV daje mało, więcej unikanie szczytu.
  Test_analysis trwa ~160 s (narzędzie Bash przenosi w tło po 180 s) — puszczać w tle albo porcjami.
- E6 ZROBIONE (19.12): `report["balance"]` + linia w Doradcy, commit 4ef5a2e (lokalnie, bez push). Weryfikacja:
  test_analysis 85 (verifier APPROVE), test_web 124, test_no_pump_writes 44 (worker); test wsteczny w
  `/config/docs/ANALIZA_E6_0_36_punkt_rownowagi.md`. Do decyzji przy E7/wydaniu: przedział Tb w raporcie jest zbyt
  wąski, a linia w Doradcy go podaje; rozważyć szerszy przedział albo bez niego.
- E7 ZROBIONE (19.12): sekcje E–I w „Analizy” i kosmetyka 0.35.0, commit 4ea71ae + poprawka tabel 390 px (lokalnie,
  bez push). Weryfikacja: pełne testy 1848 passed (przed poprawką; po niej `test_analysis -k "gaps or balance"` 14),
  verifier APPROVE, podgląd na kopii bazy 390/1280 px bez przewijania strony i błędów konsoli; tabele taktowania
  i trafności modelu przewijają się w swoim polu. Przedział punktu równowagi usunięty z Doradcy i UI (zostaje w danych).
- 0.36.0 wydana 19.12 na życzenie usera (przed końcem testu slot12_ab), bez E5b; simplify i code-review zrobione.
  Otwarte z przeglądu: filtr COP_SINCE w próbkach COP (w bazie brak starszych próbek), dwa teksty w `data_gaps`.
- Na żywo 19.12: add-on 0.36.0, wszystkie sekcje i nazwy pokoi, 390 px bez przewijania, log bez ERROR, test id 16 `w_toku`.
- Dalej: od 29.12 E5b i werdykt `slot12_ab`.
