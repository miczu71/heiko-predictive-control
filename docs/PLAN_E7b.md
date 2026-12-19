# PLAN E7b — zakładka „Analizy” (UI analiz A–D, add-on 0.35.0)

Źródło prawdy: `ROADMAP_analizy_0_35.md`. Etap bez wydań, bez push, bez restartu HA, bez zapisów do pompy.
Test `slot12_ab` id 16 w toku: kod tylko w worktree → main; wersji nie ruszać (bump w E8). Tylko odczyt.

## Stan zastany (zbadane 19.12)
- Raport D1 jest już w `GET /api/report` → `{report, running, error}`; `report` ma klucze `cop_curve`, `cycling`, `rooms`, `dhw_loss`, `data_gaps`
  (kształty: `analysis.py` — `cop_regression`/`cop_grid`, `cycling_by_class`, `room_dynamics`, `dhw_standby_loss`). **Backend bez zmian.**
- Wzorzec stron: `web.py` `@app.get("/koszty")` → `render_template("koszty.html", base=base(), active="koszty")`, link w `templates/base.html` (nav),
  skrypt `static/koszty.js` (IIFE, `HPC.esc/nf/pct`, `HPC.collapsibleTable`, `HPC.insight`, `HPC.term`, kafle `.cwu-tile`), testy w `tests/test_web.py`
  (`test_koszty_page_and_nav`) i JS przez node (`tests/test_tests_tab_js.py`: vm + proxy `el`, skip bez node).
- Raport przelicza się w tle (`?refresh=1`, kilka minut) — zakładka go tylko czyta; przycisk „Przelicz” jak w Raporcie.

## Decyzja projektowa (bez `prototype`)
Układ jedyny sensowny w istniejącym systemie wizualnym: cztery sekcje (A–D) = nagłówek + 1–2 zdania „co z tego wynika” (`HPC.insight`) +
kafle/tabela, bez nowych komponentów CSS poza ewentualnym drobiazgiem. Warianty by niczego nie rozstrzygnęły → pomijam `prototype`/`impeccable`
(wizualna weryfikacja 390/1280 px na żywo w E8, po wdrożeniu).

## Zakres — jedna paczka (W1, `e7b-w1`)
Pliki: `web.py` (+1 trasa `/analizy`), `templates/base.html` (+1 link „Analizy” po „Raport”), nowe `templates/analizy.html`, nowe `static/analizy.js`,
`static/app.css` (tylko jeśli konieczne, ≤ 15 linii), `tests/test_web.py`, nowe `tests/test_analizy_js.py`.

Treść zakładki (wszystko z `payload.report`, brak → komunikat „Brak danych: …” z odpowiedniej linii `data_gaps`):
- Nagłówek + meta (data raportu `report.created`, „Liczenie w toku…”, błąd) + przycisk „Przelicz raport (kilka minut)”; cykliczne odpytanie co 5 s tylko gdy `running`.
- **A. COP** (`cop_curve`): kafle: średni COP (`regression.mean_cop`), „% COP na 1 °C T zewn.” (`pct_per_out_c`), „% COP na 1 °C T wody” (`pct_per_water_c`)
  z odznaką „nieistotne statystycznie”, gdy `reliable_water` false (wtedy insight: T wody nie tłumaczy COP); zakres T zewn./wody i `n`;
  tabela siatki (`grid`: wiersze = klasa T zewn. rosnąco liczbowo, kolumny pasm `<35`, `35-45`, `>=45`; komórka `mean (n)`, brak = „—”).
- **B. Taktowanie** (`cycling`): tabela wg klasy T zewn. (rosnąco): biegi, mediana okresu [min], starty/h, wypełnienie `duty` w %, krótkie biegi `short_share` w %,
  kWh/bieg. Insight: stały tekst o odczycie („okres 5–6 h i krótkie biegi < ~15 % = brak taktowania”) NIE — tylko liczby z danych: najwyższy `short_share`
  i jego klasa. Linia: „Odszranianie: zbieranie danych 1 min dopiero od E5b”.
- **C. Pokoje** (`rooms`): tabela w kolejności `rank_cooling` (najszybciej stygnące pierwsze), potem pokoje bez `night`: nazwa (końcówka entity_id po `.`),
  stygnięcie nocą [K/h] (`night.median_k_h`), zysk słoneczny [K/h na kW] (`solar.k_h_per_kw`), znacznik „orientacyjne”, gdy `solar.reliable` false.
  Notka: zysk liczony z eksportu do sieci to zastępnik (dolne ograniczenie PV).
- **D. CWU** (`dhw_loss`): kafle: straty [kWh/dobę] i [zł/dobę], „+1 °C nastawy ≈ X zł/dobę” (`per_k_setpoint_pln_day`, może być null → „—”), tempo spadku [K/h],
  liczba przerw `n_gaps`; etykieta „górne ograniczenie” (pobór wody wlicza się w spadek). Pod spodem akapit: „Anomalia doby: powiadomienie raz na dobę, >30 % ponad model kWh/HDD” (tekst stały, bez liczb domu).
- Na dole: `data_gaps` jako lista „Czego jeszcze brakuje”.

Format liczb: `HPC.nf` (pl). Wszystkie teksty po polsku; wyświetlanie przez `HPC.esc`; JS bez `innerHTML` z surowych danych.
Funkcje czyste (testowalne): `renderCop(r)`, `renderCycling(r)`, `renderRooms(r)`, `renderDhw(r)`, `renderGaps(r)` → zwracają napis HTML; `analizy.js` eksportuje je
przez `window.HPC_ANALIZY` (węzeł: `vm`, jak w `test_tests_tab_js.py`).

## Wykonawca
Repo: `/config/addons/heiko_predictive_control`; kod `heiko_predictive_control/heiko_predictive_control/`, testy `heiko_predictive_control/tests/`.
Test (z katalogu `heiko_predictive_control/` repo, venv `/tmp/claude-950/s/983507643426/scratchpad/venv`, /dev/shm NIE używać):
`PYTHONPATH=. pytest tests/<plik> -q --basetemp=<scratchpad>/bt/e7b-<plik>`
Wykonawca: `sonnet-worker` (≥6 edycji, JS + szablon; haiku za słaby przy renderze warunkowym). TDD: najpierw czerwone testy.

Testy:
(a) `test_web.py`: `GET /analizy` → 200, `href="/analizy"` w nav na każdej stronie (`/report`), `static/analizy.js`, id `an-cop`, `an-cycling`, `an-rooms`, `an-dhw`, `an-gaps`, `an-refresh`;
    `active` podświetla „Analizy”.
(b) `test_analizy_js.py` (node, skip bez node): `renderCop` z `reliable_water` false → zawiera „nieistotne”; z true → bez; `grid` sortowany liczbowo (−3 przed 0 przed 12);
    `renderCycling` z danych → wiersze i % (`duty` 0.5 → „50 %”); null → komunikat braku; `renderRooms` zachowuje kolejność `rank_cooling`, pokój z `solar.reliable` false ma „orientacyjne”,
    pokój bez `night` na końcu; `renderDhw` z `per_k_setpoint_pln_day` null → „—” i „górne ograniczenie”; null → brak danych; `renderGaps` escapuje HTML (`<b>` w linii → `&lt;b&gt;`).
(c) Nazwy pokoi i linie `data_gaps` przechodzą przez `HPC.esc`.
DONE: nowe testy zielone; `test_web.py` cały, `test_analysis.py`, `test_no_pump_writes.py` zielone; diff tylko pliki z listy wyżej;
`node --check static/analizy.js` czysty; zero zmian w `analysis.py`, `main.py`, `CHANGELOG.md`, wersjach.
NIE RÓB: zmian backendu raportu, zapisów do pompy, bumpu wersji, push, dotykania żywej bazy/HA, liczb z domu w repo (fixtury syntetyczne), nowych zależności/bibliotek JS, nowych kolorów poza zmiennymi z `app.css`.

## Weryfikacja (ja)
Po paczce: verifier (diff vs ten plan), claimcheck, testy plik po pliku; render lokalny: `flask test_client` `/analizy` + node-render na kopii raportu z kopii bazy
(`compute_report` na `prod_copy.db`, liczby tylko do `/config/docs`). Weryfikacja wizualna 390/1280 px na żywo dopiero w E8. CHANGELOG `[0.35.0]`: wpis „Dodane: zakładka Analizy”.

## Rollback
Etap niewdrożony: `git revert` commitów E7b na main (lokalny). Po wdrożeniu: add-on 0.34.0 (zakładka znika, backend raportu zgodny wstecz).
