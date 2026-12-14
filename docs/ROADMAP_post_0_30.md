# Heiko Predictive Control — co dalej po 0.30.1 (grudzień 2026)

## Context
Stan na żywo 14.12 (`ha-addon heiko_predictive_control GET /api/tests`, `/api/settings`):
- 0.30.1, `tail_cut_enabled = true` (odcinanie włączone po wygranej A w teście 13), G13 i poddasze aktywne.
- Test `slot12_ab` w toku, doby **15.12–28.12** (A = 5 min, B = 60 min). **Restart add-onu przerywa test**, więc do
  28.12 nie ma wydań add-onu ani restartów HA.
- Wybrane przez usera kierunki: (1) analizy bez wydań teraz, (2) higiena testkitu po 28.12, (3) przegląd tematów
  odłożonych.

Repo: `/config/addons/heiko_predictive_control` (publiczne, `main`); docs po polsku. Całość pójdzie skillem
`roadmap` jako `docs/ROADMAP_post_0_30.md` w repo add-onu (ten plan kopiuję tam jako pierwszy krok).

## Etap H1 — analizy bez zmian w kodzie (teraz, w trakcie testu)
Tylko odczyty: baza add-onu przez SSH do hosta HA (`reference_ha_host_ssh`, read-only), `ha-addon … GET`, historia HA.

**H1a. Dlaczego `floor_cost` w teście 13 wyszedł przeciw zaleceniu.** ZROBIONE 14.12: miara przypisuje bieg przez
północ w całości do doby startu; po pocięciu biegów o północy wynik zgadza się z `kwh_hdd`. Raport z danymi domu
leży w prywatnym repo konfiguracji (`docs/HEIKO_test13_cost_report.md`), nie tutaj.

**H1b. Klima poddasza 0.28.8 — skoki mocy przy niskiej nastawie.** Tabela `cycles` (loop='attic') + historia mocy
AC z 3–19.12: czy skoki pokrywają się z niską temp. zewn. (defrost) czy z obniżaniem nastawy. Wynik dopisany do
notatki pamięci `project_heiko_predictive_addon`; zmiany sterowania tylko, jeśli dane jasno wskażą (wtedy do H2).

**H1c. Punkt kontrolny slot12_ab po 1. dobie B (17.12):** zapis 60 potwierdzony, `compressor_starts` liczone, bez alertów.

## Etap H2 — higiena testkitu, jedno wydanie 0.32.0 (od 29.12, po werdykcie slot12_ab)
Zakres z list „Po E2” (`docs/ROADMAP_tail_ab.md`), „Znane” (`docs/ROADMAP_slot12_ab.md`, `docs/ROADMAP_new_tests.md`):
1. `experiments.py:724` `tick`: limit czekania na odczyt encji (np. 30 min → przerwanie z przywróceniem + powiadomienie).
2. Restart przy pustej liście stanów HA: ponowienie przywrócenia wartości wyjściowej, zanim test zostanie uznany za
   zamknięty (`_abort`, `experiments.py:595`).
0. `testkit/measures.py` `floor_cost`: biegi przechodzące przez granicę okna dzielone (z licznika albo
   proporcjonalnie do czasu); test z biegiem przez północ przy wariantach na przemian (z H1a).
3. `kwh_hdd`: iloraz sum (Σ kWh / Σ HDD) zamiast średniej ilorazów + próg pokrycia danych doby; zachować stare
   wyniki (wersja miary w wyniku). Ewentualnie `floor_cost per=hdd` w definicjach.
4. UI testów z nakładką: bez „wartość wyjściowa 0°C” i „Przywróć 0°C”; odmiana „1–4 dób”.
5. Walidacja definicji: `writes` + `tail_cut_enabled` wymaga `pump_energy_entity`; podgląd w edytorze
   (`testkit/defs.preview`) przekazuje bieżącą nastawę do `_plan_def`.
6. Test end-to-end `ogon_ab` (fałszywy zegar przez 2 doby A/B).
7. **Wznawianie testu z zapisami po restarcie add-onu** (decyzja usera 14.12). Dziś `recover_on_start` przerywa każdy
   taki test i przywraca wartość wyjściową. Docelowo wznawia, gdy po starcie da się potwierdzić, że nic się nie
   rozjechało: encja ma czytelny odczyt równy ostatniemu potwierdzonemu zapisowi testu, przerwa w działaniu była krótka
   (limit do ustalenia; automatyzacja w HA działa po 45 min ciszy), a w czasie przerwy nie przepadł krok harmonogramu
   (albo da się go bezpiecznie wykonać). W każdym innym przypadku jak dziś: powrót i przerwanie z powiadomieniem.
   Do rozstrzygnięcia w planie: ręczna zmiana na panelu w czasie przerwy, pusta lista stanów HA tuż po starcie
   (punkt 2), oznaczenie w wyniku doby z przerwą. Zapisy do pompy: ryzyko, przed kodem osobny plan i zgoda.
Wykonawca: paczki dla `sonnet-worker` (1–3 i 7 ryzyko) i `haiku-worker` (4–5), TDD, verifier.
Wydanie: `simplify` → `code-review` → `release`; przed wydaniem sprawdzić, że żaden test nie trwa.
Rollback: tag v0.30.1.

## Etap H3 — przegląd tematów odłożonych (decyzja usera, bez kodu)
Po H1 krótka karta decyzji dla każdego:
- **Następca pompa_fix** (skracanie grzania podłogi po osiągnięciu celu): odłożony 28.10 „aż problem będzie widoczny”.
  Wejście: z danych H1a sprawdzić korelację chwili stopu z Tuo/Tui i częstotliwością sprężarki
  (następny krok zapisany w `/config/docs/ROADMAP_heiko.md`). GO tylko przy widocznej stracie kWh.
- **Etap 6 — miernik ciepła + `climate`**: wymaga zakupu sprzętu; karta z kosztem, miejscem montażu i zyskiem (COP
  zamiast szacunku z Tuo/Tui).
- **Etap 4c — karta podłogówki w dashboardzie**: mała praca UI w HA (`decluttering-card`), może iść niezależnie
  od testu (nie restartuje add-onu).
User wybiera, co wchodzi do kolejnej roadmapy.

## Etap H4 — nowe funkcje (wywiad 14.12), wydanie 0.32.0 po 0.31.0
Tylko odczyt i powiadomienia, **zero nowych zapisów do pompy**. Kod w worktree może powstać w trakcie testu, wydanie
i restarty dopiero po werdykcie `slot12_ab`. Nowe ustawienia mają domyślne w kodzie (`seed_from_options` nie zasiewa
ich w istniejącej bazie). Przed kodowaniem każdy punkt dostaje `docs/PLAN_H4<x>.md` z sekcją Wykonawca.
Rollback każdego punktu: wydanie 0.31.0.

**H4a. Wcześniejszy alarm „stoi i stygnie”** (`comfort.py`, obok istniejącego alarmu 18,5°C/30 min, który zostaje).
- Warunek: tryb pompy 0 (Standby) przez ≥ 3 h, najzimniejszy pokój ≥ 1°C poniżej celu (`heiko_room_target_c`),
  na zewnątrz < 5°C. Jedno powiadomienie na epizod (`notify_service`), treść: sprawdź zegar na panelu (8.02/8.03).
- Bez alarmu: urlop, grzanie wyłączone w add-onie, trwające odcięcie ogona.
- DONE: testy warunków i wyjątków; **przed wydaniem przebieg po historii z bazy add-onu i liczba fałszywych alarmów**
  (pompa może normalnie stać z pokojem lekko poniżej celu). Jeśli są, wracam do progów z userem.

- **ZROBIONE 14.12** (`PLAN_H4a.md`): commit `ee77ec7` na gałęzi `wt/h4`, 48 testów, verifier APPROVE. Przebieg
  po historii 26.09–14.12 prawdziwą funkcją: 0 alarmów (bez wyjątku urlopu: 1). Kod H4a–c zbiera się na
  `wt/h4`; na `main` (`wt land`) dopiero po wydaniu 0.31.0, żeby H4 nie weszło do 0.31.0. CHANGELOG przy wydaniu 0.32.0.

**H4b. Kafel „Sezon”** (15.10–15.04).
- Koszt i kWh od 15.10: podłogówka, CWU, klima poddasza, z rozbiciem (`costs.build`).
- Prognoza do 15.04: kWh/HDD tego sezonu × HDD pozostałych dni z zimy 2025/26 (LTS temp. zewn.), po średniej cenie
  kWh tego sezonu; podpisana jako szacunek.
- Porównanie z 2025/26 tylko dla pompy (`floor_learn.season_window`); poddasze tylko, jeśli licznik ma historię.
- Bez kwoty-celu (470 zł z blueprintu to potencjał oszczędności, nie limit rachunku).
- DONE: testy liczenia; sumy zgodne z `GET /api/costs` dla tego samego zakresu.

- **ZROBIONE 14.12** (`PLAN_H4b.md`): commit `5867175` na `wt/h4`, 196 testów, verifier APPROVE. Kafel obejrzany 14.12
  lokalnie na danych testowych (400 px, renderowanie i ukrycie poza sezonem); przy wydaniu 0.32.0 obejrzeć na żywych.

**H4c. Raport tygodniowy** — poniedziałek 8:00, `notify_service`, tylko w sezonie 15.10–15.04.
- Poprzedni tydzień pon.–nd. i porównanie z tygodniem wcześniej: kWh, zł, kWh/HDD, udział taniej strefy, poddasze.
- Wysłany raz na tydzień także po restarcie (znacznik w bazie).
- DONE: testy terminu, braku duplikatu i tygodnia z dziurami w danych.

- **ZROBIONE 14.12** (`PLAN_H4c.md`): commit `920ad76` na `wt/h4`, pełny zestaw 1482 testy, verifier APPROVE.
  Spóźniony raport (add-on wyłączony w poniedziałek) idzie w dowolny dzień tego tygodnia.

**H4d. Szukanie słowa błędów w ramce chmury** — REA i zrzuty ramek, tylko odczyt, limit ok. 2 h, niezależne od testu.
- Znane: kody i bity (`Err1`/`Err2`), nieznane: indeks w ramce realtime (`~/re/heiko/RAPORT_E2.md`).
- Znalezione → sensor w `heiko-heatpump-ha` i alert w add-onie (osobny plan, po 28.12). Nie → notatka, punkt odłożony.
- **ZROBIONE 14.12:** `Err1` = slot 0, `Err2` = slot 1 ramki realtime, **surowe uint32 LE** (nie float). Ustalone
  statycznie; na żywym błędzie nie sprawdzone. Dalej: plan sensora w integracji (lista aktywnych kodów + opisy) i alertu.

Kolejność: H4d i kod H4a–c w trakcie testu → 28.12 werdykt → H2 (0.31.0) → H4 (0.32.0).

## Etap H5 — nowa góra Pulpitu i wydanie 0.31.0 (decyzja usera 14.12, `PLAN_H5.md`)
Zmienia wcześniejszą kolejność: H4 nie czeka na 28.12. Wydanie przerwie test `slot12_ab` (id 14); po aktualizacji
startuję go od nowa. To wydanie to **0.31.0** (H4a–c + nowy Pulpit), a H2 przesuwa się na 0.32.0.
- H5a: 3–4 warianty góry Pulpitu (prototyp + zrzuty), wybór usera. ZROBIONE 14.12: wybrany **B „Teraz i oś doby”**
  (sekcja Wykonawca w `PLAN_H5.md`).
- H5b: wdrożenie wybranego wariantu na `wt/h4`. ZROBIONE 14.12: commity `5e33e41` (dane), `48cd9c9` (UI), pełny
  zestaw zielony, verifier APPROVE, przegląd na demo 400/1280 px i ciemny motyw bez błędów w konsoli.
- H5c: `wt land` → `simplify` → `code-review` → `release` → aktualizacja → nowy start `slot12_ab` → weryfikacja.

## Weryfikacja
- H1: liczby w raporcie odtwarzalne zapytaniem SQL zapisanym w raporcie; zgodne z `GET /api/tests` (wynik testu 13).
- H2: `PYTHONPATH=. pytest` plik po pliku z `--basetemp=/dev/shm/...` (venv `uv venv` w scratchpadzie); po wydaniu
  zakładka Testy otwiera się, wynik testu 13 i slot12_ab bez zmian (wersja miary), Supervisor pokazuje 0.31.0.
- H3: decyzje usera zapisane w ROADMAP i pamięci.

## Stan (2026-12-14)
- H1a ZROBIONE (wyżej). Skutek dla H2: punkt 0 (`floor_cost`); w `slot12_ab` tę miarę czytać ostrożnie.
- H1b ZROBIONE: skoki mocy (>800 W) pojawiają się przy stałej nastawie (36 z 38), częściej w chłodne dni (≤0,5°C: 16–32%
  cykli pracy, ≥3°C: ok. 5%). Próbkowanie 5 min nie odróżnia odszraniania od zwykłej pracy. Sterowania nie zmieniamy.
- H1c CZEKA: 17.12, po pierwszej dobie B testu `slot12_ab`.
- H3 ZAMKNIĘTE (14.12, decyzja usera): następca `pompa_fix` zamknięty (robi to odcinanie ogona); miernik ciepła —
  na razie nie; karta podłogówki (4c) — ZROBIONE 14.12 (tylko dashboard HA,
  szczegóły w `/config/docs/ROADMAP_heiko.md`).
- H4a–d ZROBIONE 14.12. Dalej tylko na datę: H1c 17.12, H2 od 29.12 (0.31.0, po werdykcie `slot12_ab`), potem
  `wt land` `wt/h4` i wydanie 0.32.0 (CHANGELOG; obejrzeć kafel „Sezon” na żywych danych).
- **H5c ZROBIONE 14.12:** wydanie 0.31.0 (simplify + code review z trzema recenzentami, poprawki), na żywo na 400 i 1280 px
  bez błędów w konsoli. `pv_energy_entity` ustawione. Test `slot12_ab` wystartowany od nowa (id 15, doby 15–28.12).

## Stan po 0.31.0 (14.12) — zastępuje wcześniejsze numery wersji
- H1c: 17.12 (bez zmian, doby testu 15 są te same).
- H2 (higiena testkitu): od 29.12, po werdykcie `slot12_ab`, jako **0.32.0**. H4 jest już wydane.
- Do H2, odłożone z przeglądu 0.31.0: tytuł testu testkitu na Pulpicie to surowy klucz (`slot12_ab`); oś doby nie
  pokazuje docisku G13 w urlopie; brak encji prognozy PV blokuje cache `/api/day_extras`; `comfort_alarm` nie ponawia
  nieudanego powiadomienia; po zmianie daty otwarta karta trzyma stare wykresy przy błędzie odświeżania; raport
  tygodniowy bez LTS pomija wiersz „na stopniodzień”; brak testów zachowania nowego JS i podpięcia zadań w `main.py`.


## Stan H2 (od 14.12) — `PLAN_H2.md`
- Decyzja usera 14.12: kod H2 powstaje w trakcie testu `slot12_ab` na gałęzi `wt/h2`; na `main` i do wydania 0.32.0
  dopiero po werdykcie (od 29.12). Paczki W1 (wykonawca testu), W2 (miary), W3 (UI i uwagi 0.31.0); punkt 7 osobno,
  po zgodzie na `PLAN_H2_7.md`.
- **W1–W3 ZROBIONE 14.12** na `wt/h2` (nie na `main`): `f4829a2` (miary), `6c09641` (UI, uwagi 0.31.0), `1f7b023`
  (wykonawca testu), `1e7f602` (poprawka E2E po złożeniu paczek). Verifier APPROVE na każdej paczce. Pełny zestaw po
  złożeniu: 1570 zielonych, 1 czerwony (E2E bez `pump_energy_entity`), po poprawce ten plik zielony.
- Punkt 5a rozdzielony zgodnie z „Po E2”: `writes` + `tail_cut_enabled: true` to błąd definicji; miary kWh bez
  `pump_energy_entity` blokują Start. Nieudane przywrócenie ponawiane do 60 min.
- Do sprawdzenia przed wydaniem: przegląd UI 400/1280 px i ciemny motyw (niezrobiony); odczyt zapisanego wyniku
  testu 13 nowym kodem (kopia bazy, tylko odczyt).
- Do CHANGELOG 0.32.0: bez `pump_energy_entity` nie wystartują testy z miarami kWh; własne definicje łączące
  `writes` z `tail_cut_enabled: true` przestaną przechodzić walidację.
- Znane po weryfikacji: przywrócenie przyjęte przez HA na niedostępną encję liczy się jako udane (tylko powiadomienie
  o braku potwierdzenia, bez ponawiania) — do rozstrzygnięcia w `PLAN_H2_7`; bieg przecinający koniec ostatniego okna
  testu może nie być zapisany w chwili wyniku; pokrycie doby liczone wg bieżącego `cycle_interval_min`.
- **Przegląd UI z `wt/h2` ZROBIONY 14.12** (demo, 400 i 1280 px, ciemny motyw, konsola czysta): docisk G13 w urlopie,
  tytuł testu na Pulpicie i panel testu z nakładką bez „0°C” działają. Znaleziony błąd (jest też w 0.31.0, zgłosił
  go też user): harmonogram testów slot12/slot52/CWU pokazywał stopnie zamiast minut („+60°C”). Naprawione w `9d16b0e`
  (`wt/h2`), 290 testów w 4 plikach zielonych; pełny zestaw po tej poprawce nieuruchomiony. Błąd dotyczy tylko
  wyświetlania, na żywo zniknie z 0.32.0.
- **Odczyt testu 13 nowym kodem ZROBIONY 14.12** (kopia bazy, tylko odczyt): kod 0.31.0 odtwarza zapisany wynik
  dokładnie; `wt/h2` daje ten sam werdykt przy nieco mniejszym zysku, a `floor_cost` przestaje przeczyć `kwh_hdd`
  (zgodnie z H1a). Zapisany wynik nie jest przeliczany.
- **Punkt 7: `PLAN_H2_7.md`, zgoda usera 14.12** — kod w realizacji na `wt/h2`.
- **Punkt 7 ZROBIONY 14.12** na `wt/h2`: `7670240` (wznawianie testu), `3631e36` (przestarzała asercja po `9d16b0e`).
  Verifier APPROVE po jednym REJECT (krok niepoliczony przez crash przy długiej przerwie). Pełny zestaw: 1634 zielone
  i ta jedna asercja, po poprawce plik zielony. **Cały kod H2 jest gotowy.**
- Dołożone ponad `PLAN_H2_7`: limit 30 min także w `tick` (liczony od pierwszego restartu), niepoliczony zapis
  zaliczany w każdym przerwaniu, nowy tekst warunków przerwania, ostrzeżenie o przerwie także w starszych testach.
- Znane po H2/7 (do przeglądu przed wydaniem): niepotwierdzony zapis starszy niż 10 min przy braku odczytu przerywa
  od razu, bez 30 min czekania; zapis G13/urlopu przed potwierdzeniem przywrócenia daje „Nie przywracam…”; crash
  między wywołaniem HA a zapisem wiersza w `pump_writes` nie zostawia śladu.
- Dalej wyłącznie na datę: H1c 17.12; po werdykcie `slot12_ab` (od 29.12) wydanie 0.32.0 wg `PLAN_H2.md`.
  CHANGELOG ma wymienić też wznawianie testu po restarcie.

## H2 ZAMKNIĘTE — wydanie 0.32.0 (14.12, decyzja usera: nie czekać do 29.12)
- `simplify`, `code-review` i trzech recenzentów, poprawki F1–F9 (m.in. G13 i urlop czekają na przywrócenie, wznowienie
  respektuje wyłączone sterowanie). Pełny zestaw: 1654 zielone + 1 test dodany potem (plik zielony).
- Na żywo: 0.32.0, zakładka Testy pokazuje minuty (390 px bez przewijania w bok), wynik testu 13 bez zmian, log bez
  błędów. Stary test `slot12_ab` przerwany przy aktualizacji bez zapisu, nowy **id 16**, te same doby 15–28.12.
- **Nie sprawdzone na żywo:** wznawianie testu po restarcie (tylko testy automatyczne).
- Dalej: H1c 17.12; werdykt `slot12_ab` 29.12. Przy trwającym teście nadal bez wydań.
- Odłożone z przeglądów 0.32.0: po przerwie > 30 min start add-onu przywraca wartość bez odczytu (ręczna zmiana z
  przerwy ginie, tak było i wcześniej); oś doby w urlopie może zapowiadać docisk G13, który jest wstrzymany; `kwh_hdd`
  nie mówi, ile dób pominął; crash tuż po ostatnim zapisie powrotnym gubi wynik testu; raport tygodniowy przy zerze
  stopniodni pisze „brak danych”.
