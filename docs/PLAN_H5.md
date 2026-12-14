# Heiko Predictive — nowa góra Pulpitu i wdrożenie H4 (0.31.0)

## Context
Kod H4a–c (alarm „stoi i stygnie”, kafel „Sezon”, raport tygodniowy) czeka na gałęzi `wt/h4`, niewydany, bo trwa test
`slot12_ab`. User chce wdrożyć gotowy kod, a w razie potrzeby uruchomić test od nowa. Wcześniej chce przebudować górną
część Pulpitu tak, żeby była bardziej zwarta, czytelna i nowoczesna. Warianty mam pokazać **po auto-handoffie** (w nowej
sesji), więc ta sesja kończy się zapisem planu i handoffem.

Stan na żywo (14.12, `ha-addon heiko_predictive_control GET /api/tests`): test 14 `slot12_ab` ma status `w_toku`,
krok 0, doby 15.12–28.12. Restart add-onu wywoła `experiments.recover_on_start`: test zostanie przerwany i wróci
wartość wyjściowa 5 min (tę samą, która jest teraz). **Restart testu jest więc konieczny.** Nowy start
(`POST /api/tests/slot12_ab/start`) planuje doby od nowa, od chwili startu, więc test przesunie się o tyle dni, ile
minie do wydania.

Repo: `/config/addons/heiko_predictive_control` (publiczne, `main`), kod w worktree `/tmp/claude-wt/h4` (`wt/h4`).
Roadmapa: `docs/ROADMAP_post_0_30.md` — dopisuję etap **H5** (ten plan) i kopiuję go do `docs/PLAN_H5.md`.

## Decyzje przyjęte w planie (weto przy zatwierdzaniu)
- „Wszystko” = H4a–c + nowa góra Pulpitu. H2 (higiena testkitu) nie jest napisane; nie wchodzi do tego wydania.
- Numeracja: to wydanie to **0.31.0**; H2 przesuwa się na 0.32.0 (po werdykcie nowego biegu testu).
- Zakres przebudowy: wszystko nad rzutem domu w `templates/dashboard.html`, czyli pasek trzech statystyk
  (`stat-strip`), trzy kafle trybów (`mode-strip`: Szczyt G13, Ogon grzania, Urlop) i kafle „Doba” oraz „Sezon”.
  Rzut domu i karty pod nim zostają bez zmian.

## Etap H5a — warianty (pierwsza sesja po handoffie)
1. Skill `prototype` (gałąź UI): 3–4 radykalnie różne warianty góry Pulpitu w jednym statycznym pliku HTML z
   przełącznikiem, na prawdziwym CSS add-onu (`static/app.css`) i danych podobnych do żywych (zrzuty JSON z
   `/api/day`, `/api/season`, `/api/g13`, `/api/tail_cut`, `/api/vacation` przez `ha-addon … GET`, bez tokenów w pliku).
   Kierunki na start:
   - **A. Jeden pasek KPI**: taryfa, pompa dziś, sezon, zapisy jako 4 zwarte kafle; tryby jako trzy „pigułki” statusu
     w jednym wierszu, szczegóły po kliknięciu.
   - **B. Karta „Teraz” + oś doby**: jedna karta z bieżącym stanem (taryfa, tryb pompy, zapis) i paskiem stref taryfy
     na dziś z naniesionym kosztem; tryby i sezon niżej jako zwijane wiersze.
   - **C. Siatka bento**: duży kafel koszt dziś/sezon, małe kafle trybów i taryfy, w 2 kolumnach na telefonie.
   - **D. Lista statusów**: minimalistyczne wiersze „etykieta — wartość — status”, bez ramek, maksymalnie zwarte.
2. Skill `impeccable` do dopracowania wybranych kierunków (typografia, odstępy, ciemny motyw HA).
3. Zrzuty każdego wariantu przy 400 px i 1280 px (Playwright, `/config/playwright/`), wysłane userowi
   (`SendUserFile`), potem wybór przez AskUserQuestion. **Stop do wyboru usera.**

## Etap H5b — wdrożenie wybranego wariantu w kodzie
- Sekcja Wykonawca w `docs/PLAN_H5.md` po wyborze: pliki `templates/dashboard.html`, `static/app.css`,
  `static/dashboard.js` (+ ewentualnie `day.js`, `season.js`, `g13.js`, `tail_cut.js`, `vacation.js`); te same API,
  bez zmian w Pythonie poza ewentualnym polem w `web.py` (kontekst szablonu). Wykonawca `sonnet-worker` (UI na wielu
  plikach), potem `verifier`.
- Testy: `tests/test_web.py` (renderowanie Pulpitu), `test_source_bar_js.py`, `test_tests_tab_js.py`, pełny zestaw.
- Sprawdzenie w przeglądarce lokalnie (serwer demo jak przy H4b, ścieżka w scratchpadzie) przy 400 i 1280 px,
  konsola bez błędów, kafle trybów nadal ładują dane.

## Etap H5c — wydanie 0.31.0 i ponowny start testu
1. `wt land` gałęzi `wt/h4` na `main`.
2. `simplify` → `code-review` (+ `silent-failure-hunter`, `pr-test-analyzer`, security review diffu
   `v0.30.1..HEAD`) → poprawki.
3. `release`: wersja 0.31.0 w `config.yaml` i `__init__.py` (sprawdzić plik, który czyta Supervisor), CHANGELOG
   (H4a–c + nowy Pulpit), tag i opublikowane wydanie GitHub, push.
4. Aktualizacja przez `ha_manage_updates(action="install", entity_ids=[update.<add-on>], backup=true)`. Restart
   add-onu przerwie test 14 (`recover_on_start`, wartość wyjściowa 5 min — bez zmiany na pompie).
5. Ponowny start testu: `secret-run ha -- ha-addon heiko_predictive_control POST /api/tests/slot12_ab/start`
   (przed POST odczyt `GET /api/tests`, czy test 14 ma status `przerwany`, a kolejny nie trwa).
6. Weryfikacja na żywo: Supervisor pokazuje 0.31.0; `GET /api/tests` — nowy test `w_toku`, nowe doby; nowy Pulpit
   w HA (Playwright, 400 px i desktop, konsola); kafel „Sezon” na żywych danych; `GET /api/season` 200;
   log add-onu bez wyjątków przy starcie (`run_weekly_report` zarejestrowany).
7. Zamknięcie: ROADMAP (nowe daty testu → H1c przesunięty na 3. dobę nowego biegu, H2 po nowym werdykcie),
   notatki pamięci `project_heiko_post_0_30`, `project_heiko_slot12_ab`.

## Rollback
- Pulpit: revert commitu H5b przed wydaniem.
- Wydanie: aktualizacja do v0.30.1 (backup add-onu z `ha_manage_updates`); test trzeba wtedy znów uruchomić.
- Raport tygodniowy i alarm są tylko powiadomieniami — wyłączenie przez rollback wydania.

## Kolejność i auto-handoff
Teraz: kopia planu do `docs/PLAN_H5.md`, wpis H5 w ROADMAP, commit docs na `main`, `stage-end` (handoff + marker
`nextStage: "H5a"`). Po H5a stop na wybór wariantu; H5b → H5c idą bez przerwy aż do weryfikacji na żywo.

## Wybór (H5a, 14.12): wariant B „Teraz i oś doby”
Wzór wyglądu (HTML i generator): `~/.claude/mods-data/auto-handoff/handoffs/heiko-h5a-prototype.{html,py}`
(funkcje `b()` i `axis()`, style `.vb-*`, `.axis`, `.rowfold`, `.dot`), przełącznik `?variant=B`.
Prototyp ma dane wpisane na sztywno; w kodzie wszystko z danych. Zrzuty: `/config/playwright/h5a-B-*.png`.

## Wykonawca (H5b)
`sonnet-worker` w `/tmp/claude-wt/h4`, potem `verifier`. Układ od góry, zamiast `stat-strip`, `mode-strip` i obu `day-tile`:

1. **Karta „Teraz”**: nazwa strefy (klasa `peak` w szczycie), pod nią cena i „tanieje o HH:00” / „drożeje o HH:00”
   (brak zmiany do końca doby → sama cena); po prawej (na telefonie pod spodem) koszt pompy dziś i wczoraj
   (`#pump-cost`, `#pump-cost-sub`). Nota o nieaktualnej taryfie (`tariff.note`) zostaje.
2. **Oś doby**: 24 h z `TariffFeed.at()` dla każdej godziny (strefy szczytowe wg `is_peak`, bez wpisanych na sztywno
   godzin G13), znacznik „teraz”, godziny granic pod osią; bez napisów w segmentach; `aria-label` z godzinami szczytów.
   Niepełna doba w harmonogramie → osi nie ma, reszta karty działa.
3. **Zaplanowane zmiany** pod osią: następna zmiana G13 (z `g13_view`) i następny krok testu (`writes.test`).
   Wszystkie stany dawnego „Zapisy do pompy” zostają: test, G13 teraz (przesunięcie, bazowe, faza), brak
   (włączone tryby albo „pompa na własnej krzywej”), link „propozycje Doradcy: N”.
4. **Wiersze** `<details>` (od 861 px w dwóch kolumnach): Szczyt G13, Ogon grzania, Urlop, Doba, Sezon. Nagłówek:
   kropka stanu (klasa badge ok/warn/brak), nazwa, status · skrót; treść jak dziś (te same id `*-body`, przełącznik
   Dziś/Wczoraj, linki). Skrót „Doby” to suma dzisiejsza, „Sezonu” kWh i zł od 15.10; Sezon poza sezonem ukryty.
   Komunikaty stanu (`*-summary`, `aria-live`, odliczanie ogona) widoczne po rozwinięciu; błąd ładowania widać
   w nagłówku.

Python: jedno nowe pole w kontekście taryfy (`web.live_data`, więc także w `/api/live`): segmenty doby, chwila
„teraz” (ułamek doby w strefie czasowej add-onu) i następna zmiana. Oś i podpis odświeżają się z `/api/live`.
API i zapisy do pompy bez zmian. Kolory i typografia z `app.css` (jasny i ciemny motyw), ikony tylko SVG, bez
przewijania w poziomie przy 400 px. Style po starych klasach, których nic już nie używa, usunąć (`.stat-strip`
zostaje — używa go `/ogrzewanie`).

Testy (TDD dla pola taryfy): pełna doba, niepełna doba, brak zmiany ceny do północy, zmiana czasu nie dotyczy
sezonu testu; `test_web.py` (id `day-tile`, `season-tile` z `hidden`, stany zapisów). Potem pełny zestaw i przegląd
w przeglądarce na serwerze demo (`handoffs/heiko-pulpit-demo.py`) przy 400 i 1280 px, konsola bez błędów.

## Zmiana zakresu (user, 14.12): oś doby „1–3 widoczne, reszta rozwijana”, całość w 0.31.0
Zastępuje punkt 2 („Oś doby”) i 3 sekcji Wykonawca oraz zdanie „jedno nowe pole”. Reszta sekcji obowiązuje.
Wzór: `~/.claude/mods-data/auto-handoff/handoffs/heiko-h5a-os-doby.{html,py}` + `heiko-h5a-os-lanes.json`
(M = część widoczna, W = po rozwinięciu), zrzuty `/config/playwright/h5a-os-*.png`.

**Widoczne w karcie** (wspólna oś 0–24, znacznik „teraz” przez wszystkie wiersze):
- cena jako wysokość słupka (24 godziny, `TariffFeed.at`), podpis ceny nad każdym ciągłym odcinkiem;
- pasy pracy: podłogówka, CWU, klima poddasza, z biegów doby łącznie z trwającymi (te same dane co `day_summary.build_today`);
- wiersz „Plan”: okno G13 i zmiany przesunięcia, następny krok testu, odcięcia ogona, które już były (przyszłych nie zgadujemy);
- dotknięcie słupka, pasa albo znacznika pokazuje godziny, kWh i zł w polu `aria-live` (elementy dostępne też z klawiatury);
- pod osią lista zaplanowanych zmian i stany dawnych „Zapisów do pompy” (punkt 3 sekcji Wykonawca).

**Rozwijane** (`<details>` „Temperatury, PV i koszt”; dane pobierane dopiero po rozwinięciu, osobne API tylko do odczytu),
wykresy pod tą samą osią, wyższe niż w makiecie i z opisanymi skalami (opis nie zasłania linii):
- temperatura zewnętrzna (`outdoor_temp_entity`) i najzimniejszy pokój stref dziennych wybierany z danych
  (nie czujnik na sztywno), z progiem `g13_peak_min_room_c`;
- PV: produkcja godzinowa (słupki) z licznika energii (w HA `sensor.energy_pv`; `inverter_pv_power` nie ma statystyk)
  i prognoza (Solcast `sensor.solcast_pv_forecast_forecast_today`, atrybut `detailedHourly`). Encje jako nowe
  ustawienia z domyślnymi w kodzie (publiczne repo: domyślne neutralne albo puste, wartość u usera w opcjach);
  brak encji → wiersza nie ma;
- koszt narastający dziś i wczoraj, liczony z biegów (nie z równego rozłożenia sumy dobowej jak w makiecie).

Testy (TDD): budowa segmentów ceny i pasów (bieg przez północ, trwający, pusta doba), najzimniejszy pokój,
brak encji PV/prognozy, niedostępne statystyki HA, koszt narastający zgodny z `day_summary`.
