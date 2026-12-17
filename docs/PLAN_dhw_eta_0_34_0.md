# CWU: estymata końca grzania jako encja HA (Heiko Predictive 0.34.0)

## Context
User chce wiedzieć, kiedy skończy się grzanie CWU, i mieć to w HA jako **datę i godzinę końca**
(sensor `timestamp`, jak w integracjach pralek: HA pokazuje „za 23 min”, można dać wyzwalacz
`platform: time, at: sensor…` albo kartę timera). Decyzja usera: estymata **zawsze**, od początku cyklu.

Add-on już ma potrzebne dane: `dhw_model.fit_model()` (regresja tempa °C/min od temp. zewn. i wody,
dziś n=109, R²=0,70) i dziennik cykli z przebiegiem minutowym (`dhw_cycles`, pole `trace`).
Publikacja do HA idzie przez MQTT discovery (`publisher.py`, lista `_SENSORS`).

Test wsteczny (scratchpad, 24 cykle z przebiegiem, 2–16.12), błąd bezwzględny (mediana) wg czasu do końca:
<10 min ≈ 1 min · 10–20 min ≈ 4–5 min · 20–40 min ≈ 8 min · >40 min ≈ 17–25 min (zimne poranki,
pobór wody w trakcie, odszranianie). Sam model przeszacowuje o ok. +5 min, a korekta z obserwowanego
tempa częściowo to usuwa.

## Podejście
1. **Nowy moduł `heiko_predictive_control/dhw_eta.py`** (funkcje czyste + jedna funkcja `step`):
   - `estimate(model, water_c, target_c, outdoor_c, recent: list[(min, °C)], minute) -> minuty | None`:
     całkowanie krokiem 0,5 min `dT / rate(T)` z `dhw_model.predict()` od bieżącej temp. do `target − 0,2`;
     tempo z modelu mnożone przez współczynnik korekty `k = nachylenie z ostatnich 10 min / tempo z modelu`
     (przycięty do 0,5–2, waga rośnie od 0 w 5. min do 1 w 20. min, jak wariant „ratio” w teście).
     Brak modelu (`ok: False`) → samo nachylenie obserwowane; brak obu → None.
   - Po wejściu AH (licznik `ah_working_time` rośnie) korekta bierze tylko punkty od wejścia AH.
   - Pierwsze 5 min (spadek przez mieszanie): sam model od temp. startu.
2. **Stan cyklu w pamięci** (bufor minutowy temp. wody od startu CWU; reset przy wyjściu z DHW_CODES,
   `summaries.DHW_CODES`). Encje z `catalog.resolve_telemetry/resolve_params` jak w `dhw_cycles.store_cycles`
   (`working_mode`, `water_temperature`, `dhw_setpoint`, `ambient_air_temperature`, `ah_working_time`),
   odczyt `ha_client.get_numeric_state`. Model: `fit_model(load_cycles(conn))` cache'owany, odświeżany raz
   na dobę po `dhw_cycles_backfill` (00:25) i przy starcie.
3. **Job co minutę w `main.py`** (`scheduler.add_job(run_dhw_eta, "interval", minutes=1, …)`, wzorzec
   `run_tail_cut`). Tylko odczyt — zero zapisów do pompy.
4. **`publisher.py`**: nowy sensor `dhw_eta_end` „CWU: koniec grzania (szac.)”, `device_class: timestamp`,
   `mdi:water-boiler-alert`; dodany do `_CLEAR_WHEN_NONE` (poza grzaniem → unknown, bez starego retained).
   Przeliczenie co minutę; **każda zmiana wyliczonej godziny końca (z dokładnością do minuty) = nowa data
   opublikowana od razu** (retained). Pomijane tylko publikacje identycznej wartości — HA i tak nie zapisałby
   duplikatu, a wyzwalacz `time` z `at: sensor` przestawia się przy każdej nowej dacie.
5. Wersja 0.34.0 (`config.yaml`), CHANGELOG, README (sekcja encji). W README przykład użycia:
   encja jako wyzwalacz `trigger: time` z `at: sensor.…` (HA sam przesuwa godzinę przy każdej zmianie
   estymaty), a **nie** jednorazowe skopiowanie godziny do `timer` na starcie cyklu — na początku długich
   cykli estymata przesuwa się nawet o 20 min.

## Ciągłe uczenie (prośba usera)
Bez ciężkiego ML: przy ~2 cyklach CWU na dobę (111 cykli od 18.10, 30 z przebiegiem minutowym) sieć albo
boosting by się przeuczyły. Sprawdzone w scratchpadzie: regresja na punktach minutowych z cechą „AH włączona”
(leave-one-cycle-out) usuwa przeszacowanie w 10–40 min (bias +5 → ~0), ale >40 min dalej ok. 20 min
(pobór wody w trakcie, odszranianie — tego nie przewidzi żaden model z tych danych). Uczenie w trzech warstwach:
6. **Model z przebiegów minutowych** (`dhw_eta.fit_trace_model`): tempo = f(temp. zewn., temp. wody, AH 0/1),
   uczone na wszystkich punktach `trace` z ostatnich 60 dni (okno przesuwne → sam dopasowuje się do sezonu).
   Przeliczany co noc po `dhw_cycles_backfill` (00:25) i przy starcie; przy <8 cyklach z przebiegiem fallback
   na `dhw_model.fit_model`.
7. **Korekta w trakcie cyklu** (pkt 1: współczynnik `k` z ostatnich 10 min) — uczenie „na żywo”.
8. **Samoocena i kalibracja**: każda opublikowana estymata zapisywana (tabela `dhw_eta_log`: start cyklu,
   minuta, przewidziany koniec); po zakończeniu cyklu dopisany faktyczny koniec. Co noc: mediana błędu
   i przesunięcie (bias) w koszykach czasu do końca (<10/10–20/20–40/40+) z ostatnich 30 dni; bias odejmowany
   od kolejnych estymat. Wynik (MAE per koszyk, n) w `/api/dhw_cycles` i jako atrybuty sensora — widać,
   czy model się poprawia. Przegląd przy ~200 cyklach z przebiegiem: wtedy sens ma sprawdzić model nieliniowy
   (skill `pomiar`, GO tylko gdy LOO bije obecny).

## Pliki
- nowy: `heiko_predictive_control/heiko_predictive_control/dhw_eta.py`, `tests/test_dhw_eta.py`
- zmiany: `db.py` (tabela `dhw_eta_log`), `main.py` (job + nocne uczenie/kalibracja), `publisher.py` (sensor + `json_attributes_topic`), `web.py` (statystyki w `/api/dhw_cycles`), `tests/test_publisher.py`, `config.yaml`, `CHANGELOG.md`, `README.md`
- reużyte: `dhw_model.predict/fit_model`, `dhw_cycles.load_cycles`, `catalog.resolve_*`, `ha_client.get_numeric_state`, `summaries.DHW_CODES`

## Weryfikacja
- Testy jednostkowe: liniowy przebieg → dokładny czas; brak modelu → nachylenie; poza CWU → None;
  wejście AH przełącza korektę; spadek na starcie nie daje ujemnego/nieskończonego wyniku.
- Test wsteczny w testach (fixture z 3–4 przebiegów `trace`): mediana błędu przy <10 min ≤ 2 min.
- Pełny zestaw: venv uv w scratchpadzie, `PYTHONPATH=.`, `--basetemp=/dev/shm/…` (~6 min).
- Po wydaniu: encja `sensor.heiko_predictive_control_cwu_koniec_grzania_szac` istnieje; poza CWU `unknown`;
  przy najbliższym cyklu (rano ok. 05:00 / po południu) porównanie estymaty z faktycznym końcem (historia HA).

## Wydanie i ryzyka
- Łańcuch: `simplify` → `code-review` → `release` → weryfikacja na żywo.
- Trwa test `slot12_ab` (id 16, do 28.12): drobne wydania przeżywają restart (potwierdzone 15 i 17.12),
  ta zmiana nie dotyka logiki testu ani zapisów; **instalacja poza oknem kroku o północy** (np. w dzień).
- Rollback: reinstalacja 0.33.4; retained discovery nowego sensora usuwam pustym payloadem, jeśli trzeba.
