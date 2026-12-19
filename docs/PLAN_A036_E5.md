# PLAN A036 E5 — H. potencjał PV dla planera (add-on 0.36.0)

Źródło prawdy: `ROADMAP_analizy_0_36.md`. Tylko odczyt: bez wydań, push, restartu HA i zapisów do pompy
(test `slot12_ab` id 16 na żywo). Wersji nie ruszać; wpis do CHANGELOG `[0.36.0] unreleased`.

Wynik to **górna granica** energii ogrzewania (tryb grzania, kupionej z sieci) do przeniesienia w obrębie doby,
w dwóch wariantach: A = na godziny oddawania do sieci, B = ze szczytu taryfy na tanią strefę bez PV.

## Dane (wszystko już w bazie)
- `cycles` (loop='heiko', co 15 min, `ts` lokalny bez strefy): `heating_active`, `energy_kwh`, `grid_kwh`,
  `tariff_peak`, `price_pln_kwh`, `rce_pln_kwh`.
- Telemetria: klucz = `settings["grid_power_entity"]` (W, + oddawanie), `electrical_power` (W);
  `_telemetry_series(conn, name)` zwraca (ts UTC w sekundach, wartość).

## Algorytm (`analysis.py`, `pv_shift(conn, settings, tz) -> dict | None`)
Stałe: `PV_SHIFT_MIN_EXPORT_KW = 0.5` (ustawienie `pv_shift_min_export_kw` nadpisuje; domyślna w kodzie),
`PV_DAY_MIN_CYCLES = 80`, `PV_MATCH_S = 450`.
1. Cykle z `HEATING_MONTHS`. Eksport cyklu = próbka sieci najbliższa w czasie (|Δ| ≤ PV_MATCH_S; `ts` cyklu
   z `tz` → UTC): `max(0, W)/1000` kW. Cykl kompletny: `energy_kwh`, `grid_kwh`, `price_pln_kwh`,
   `rce_pln_kwh` nie None, jest próbka eksportu. Doba (lokalna) liczona, gdy ma ≥ PV_DAY_MIN_CYCLES
   kompletnych cykli. Brak takich dób (albo brak klucza sieci) → None.
2. Pompa: `pmax_kw` = 95. percentyl próbek `electrical_power` > 100 W (kW); `cop` = średni COP z
   `_telemetry_cop_samples(conn, "compressor_frequency")`, ograniczony do [1.5, 6.0]; bez próbek None.
3. Pojemność: tylko gdy `load_model(conn).identified`, `g > 0` i jest `cop`:
   `cap_kwh_day = heiko_comfort_band_day_c (domyślnie 1.0) / g / cop` (kWh elektryczne); inaczej None (bez limitu).
4. Na dobę:
   - cykl z nadwyżką: eksport ≥ próg. Godziny nadwyżki = liczba takich cykli × 0.25.
   - `surplus_kwh` = Σ po cyklach z nadwyżką `min(eksport, pmax_kw) × 0.25` (gdy `pmax_kw` None → eksport × 0.25);
   - A: `shiftable` = Σ `grid_kwh` cykli z `heating_active` i bez nadwyżki; `moved = min(shiftable,
     surplus_kwh, cap)`; `pln = moved × (cena_źródła − rce_nadwyżki)`, gdzie cena_źródła = średnia
     `price_pln_kwh` ważona `grid_kwh` po cyklach shiftable, rce_nadwyżki = średnie `max(rce, 0)` cykli z nadwyżką;
     ujemny `pln` → moved = 0 i pln = 0 dla tej doby;
   - B: `shiftable` = Σ `grid_kwh` cykli z `heating_active` i `tariff_peak == 1`; `moved = min(shiftable, cap)`;
     cena_tania = min `price_pln_kwh` doby; `pln = moved × (cena_źródła − cena_tania)`.
5. Wynik:
   `{"days", "reliable": days >= COND_MIN_DAYS and cap is not None, "min_export_kw", "cap_kwh_day" (2 miejsca),
   "cop" (2), "heating_grid_kwh" (suma, 1), "surplus": {"hours", "surplus_kwh", "shiftable_kwh", "kwh", "pln"},
   "cheap": {"shiftable_kwh", "kwh", "pln"}, "months": {"YYYY-MM": {"days", "surplus_kwh", "surplus_pln",
   "cheap_kwh", "cheap_pln"}}}` — `kwh` = moved; w `months` `surplus_kwh`/`cheap_kwh` też moved. Sumy po dobach,
   kWh na 1 miejsce, zł na 2.
6. `report["pv_shift"]` tylko gdy nie None.
7. `ideas()`: tylko gdy `reliable` i (`surplus.pln > 0` lub `cheap.pln > 0`), jedna linia:
   „PV i taryfa: na N dobach grzewczych najwyżej X kWh (ok. Y zł) grzania dało się przenieść na nadwyżkę PV,
   a bez PV — ze szczytu na tanią strefę najwyżej V kWh (ok. W zł); to górne granice, nie obietnica (warianty się
   nie sumują).” (kWh bez miejsc po przecinku, zł z dwoma)
8. `data_gaps()`:
   - brak klucza → „Potencjał PV: za mało dób z kompletem danych o grzaniu i oddawaniu do sieci.”
   - nie `reliable`, `cap_kwh_day` None → „Potencjał PV: bez zmierzonej pojemności podłogi (albo COP) wynik nie jest wnioskiem.”
   - nie `reliable` z innego powodu → „Potencjał PV: za mało dób na wniosek (N).”
   - `reliable` → „Potencjał PV to górna granica: oddawanie widziane za baterią i zużyciem domu, próbka co 15 min;
     pomija kolejność godzin w dobie i straty z cieplejszego domu.”

Bez UI (E7). Bez zmian w innych modułach.

## Wykonawca (sonnet-worker; paczka W1)
Pliki (tylko te): `heiko_predictive_control/heiko_predictive_control/analysis.py`,
`heiko_predictive_control/tests/test_analysis.py`, `CHANGELOG.md`.
Test (z katalogu `heiko_predictive_control/` w worktree): `PYTHONPATH=. pytest tests/test_analysis.py -q
--basetemp=<BT>`, potem `tests/test_web.py` i `tests/test_no_pump_writes.py` (plik po pliku).
TDD, seamy: `pv_shift` (oba warianty z ręcznie policzonymi liczbami, limit pojemności, próg eksportu z
ustawienia, niekompletna doba pominięta, ujemny zysk = 0, None bez danych), `compute_report` (klucz, linia w
`ideas` tylko przy `reliable`, luki), istniejące testy bez zmian asercji.
DONE: nowe testy najpierw czerwone, potem całość zielona; `git status --short` pokazuje tylko trzy pliki.
NIE RÓB: commitów, wersji w config.yaml, UI/JS, zapisów do pompy, nowych zależności.
