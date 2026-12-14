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

## Etap H2 — higiena testkitu, jedno wydanie 0.31.0 (od 29.12, po werdykcie slot12_ab)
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
Wykonawca: paczki dla `sonnet-worker` (1–3 ryzyko) i `haiku-worker` (4–5), TDD, verifier.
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
