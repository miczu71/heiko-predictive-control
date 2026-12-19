# PLAN A036 E4 — G. trafność modelu podłogi (add-on 0.36.0)

Źródło prawdy: `ROADMAP_analizy_0_36.md` („Wynik E1”). Bez wydań, push, restartu HA i zapisów do pompy.
Test `slot12_ab` id 16 na żywo: kod tylko w worktree → main. Wersji nie ruszać; wpis do CHANGELOG `[0.36.0] unreleased`.

Model jest dopasowywany co dobę na 14 dobach przed `fitted_at`, więc „ostatnie 14 dób” bywa prawie w całości
in-sample. „W próbie” = dokładnie to okno [`fitted_at` − 14 d, `fitted_at`] (nie wszystko sprzed `fitted_at`:
starsze cykle w dopasowaniu nie brały udziału).

## Zakres (`analysis.py`)
1. `floor_fit(conn, now) -> dict | None`. Model z `floor_learn.load_model`; bez `fitted_at` → None. Cykle:
   `SELECT ts, indoor_temp_c, outdoor_temp_c, heat_kw FROM cycles WHERE loop = 'heiko' ORDER BY id`. Tylko miesiące `HEATING_MONTHS`. `ts`,
   `fitted_at`, `now` to czas lokalny bez strefy (strefę z `now`/`fitted_at` odciąć przed porównaniem).
   Segmenty: `floor_learn.cycle_segments`, błędy: `fm.horizon_errors(model, seg, 0.25, h)` dla h = 1, 3, 6.
2. Okno dopasowania: dla `source == fm.SOURCE_BOOTSTRAP` brak (dane zimy, wszystkie cykle poza próbą);
   inaczej [fitted_at − 14 d, fitted_at] (stała `FLOOR_FIT_DAYS = 14`, końce włącznie).
3. Wynik (M = `{"h1": E, "h3": E, "h6": E}`, E = `{"rmse": x, "persist": y}` zaokr. 3, albo None gdy brak prognoz):
   - `fitted_at`, `source` — z modelu;
   - `recent`: M na cyklach z `ts >= now − 14 d`, plus `in_sample_share` (ułamek tych cykli w oknie, 2 miejsca);
   - `out_of_sample`: M na wszystkich cyklach poza oknem, plus `days` (liczba różnych dat z cykli, które weszły
     do segmentów mających choć jedną prognozę 1 h — inaczej doby bez danych zawyżają `days`; prościej:
     daty kompletnych cykli: indoor, outdoor i heat_kw nie None) i `reliable` = `days >= COND_MIN_DAYS`
     i `h6` nie None;
   - `weekly`: bloki 7 dób liczone wstecz od `now` (nie tygodnie kalendarzowe), rosnąco po czasie; pozycja
     `{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "in_sample": bool (blok ma choć jeden cykl z okna), **M}`;
     blok z mniej niż 96 kompletnymi cyklami albo bez prognozy 6 h pomijamy.
   - Gdy `recent`, `out_of_sample` i `weekly` nie mają żadnej prognozy (brak cykli) → None.
4. `report["floor_fit"]` = wynik, klucz tylko gdy nie None.
5. `ideas()`: tylko gdy `out_of_sample.reliable` i `h6.rmse >= h6.persist`:
   „Model podłogi: na N dobach spoza dopasowania prognoza 6 h myli się o X °C — nie lepiej niż „temperatura się
   nie zmieni” (Y °C); plan oparty na tym modelu traktuj ostrożnie.” (X, Y dwa miejsca po przecinku)
6. `data_gaps()`:
   - brak klucza → „Trafność modelu podłogi: brak dopasowanego modelu albo za mało cykli.”
   - nie `reliable` → „Trafność modelu podłogi: za mało dób spoza dopasowania na wniosek (N).”

Bez UI (E7). Bez zmian w `floor_model.py` / `floor_learn.py`.

## Wykonawca (sonnet-worker; paczka W1)
Pliki (tylko te): `heiko_predictive_control/heiko_predictive_control/analysis.py`,
`heiko_predictive_control/tests/test_analysis.py`, `CHANGELOG.md`.
Test (z katalogu `heiko_predictive_control/` w worktree): `PYTHONPATH=. pytest tests/test_analysis.py -q
--basetemp=<BT>`, potem `tests/test_web.py` i `tests/test_no_pump_writes.py` (plik po pliku).
TDD, seamy: `floor_fit` (klucze, okno i `in_sample`, bootstrap = bez okna, None bez `fitted_at`/cykli, bloki
7 dób), `compute_report` (linia w `ideas` tylko przy wiarygodnym i nie lepszym od `persist`; luki), istniejące
testy bez zmian asercji.
DONE: nowe testy najpierw czerwone, potem całość zielona; `git status --short` pokazuje tylko trzy pliki.
NIE RÓB: commitów, wersji w config.yaml, UI/JS, zapisów do pompy, nowych zależności.
