# Heiko — H2 (higiena testkitu) kodowana teraz w worktree, wydanie 0.32.0 po 28.12

## Context
`docs/ROADMAP_post_0_30.md` (repo `/config/addons/heiko_predictive_control`, publiczne, `main` @ `c35a52f`):
H1a/b, H3, H4, H5 zrobione; 0.31.0 na żywo. Test `slot12_ab` (id 15) trwa 15–28.12 (sprawdzone na żywo
`ha-addon heiko_predictive_control GET /api/tests`), więc **do 28.12 zero wydań i restartów add-onu/HA**.
Decyzja usera 14.12: kod H2 powstaje teraz na gałęzi `wt/h2` (jak H4), wydanie 0.32.0 dopiero po werdykcie.
Rozstrzygnięcia z wywiadu 14.12:
- `floor_cost`: bieg przez granicę okna dzielony **proporcjonalnie do czasu**.
- `kwh_hdd`: Σ kWh / Σ HDD, doba liczy się przy **≥ 90% pokrycia** danych; wersja miary w wyniku (stare wyniki bez zmian).
- Wszystkie 7 uwag z przeglądu 0.31.0 wchodzą do H2.
- Punkt 7 (wznawianie testu po restarcie): limit przerwy **≤ 30 min**; osobny `PLAN_H2_7.md` i zgoda usera przed kodem.

Kto korzysta: user (zakładka Testy, Pulpit, powiadomienia). Automatycznie: nic do 28.12 (kod tylko na gałęzi).
Za zgodą: kod punktu 7 (zapisy do pompy). Sukces: pełny zestaw testów zielony, verifier APPROVE na każdej paczce,
po 0.32.0 wyniki testów 13 i 15 bez zmian (wersja miary), zakładka Testy i Pulpit bez błędów w konsoli.

## Krok 0
Skopiować ten plan do `docs/PLAN_H2.md` (z sekcjami Wykonawca niżej) i dopisać do ROADMAP_post_0_30 sekcję
„Stan H2”; `wt new h2` od `main`. Commit docs na `main` (tylko docs, add-on bez zmian).

## Paczki (rozłączne pliki, równolegle w trzech worktree albo kolejno na `wt/h2`)
Wspólne: TDD, skill `addon-conventions`, venv `uv venv` w scratchpadzie, test:
`cd <WORKTREE>/heiko_predictive_control && PYTHONPATH=. <VENV>/bin/pytest <pliki> -q -p no:cacheprovider --basetemp=/dev/shm/h2-<W>`
(plik po pliku; /dev/shm 64 MB — sprzątać basetemp). NIE RÓB we wszystkich: wersji/CHANGELOG, `config.yaml`,
commitów, zmian w innych plikach niż wymienione, żadnych nowych zapisów do pompy.

**W1 — wykonawca testu (sonnet-worker, ryzyko)**: `experiments.py`, `testkit/defs.py`, `testkit/schema.py`,
`tests/test_experiments.py`, `tests/test_testkit_defs.py`.
1. `tick` (`experiments.py:724`): brak odczytu encji dłużej niż 30 min (od pierwszego braku, znacznik w bazie/teście)
   → `_abort` z przywróceniem + powiadomienie; krótszy brak dalej „czekam”.
2. `_abort` (`:595`) przy pustej liście stanów HA (ValueError / `restored=False`): nie zamykać „po cichu” — zapisać
   oczekujące przywrócenie i ponowić je w kolejnych `tick` (do potwierdzenia albo limitu, potem powiadomienie).
5a. `schema.validate`: `writes` + `tail_cut_enabled` w nadpisaniach wymaga `pump_energy_entity` w ustawieniach
   (błąd walidacji przy Start/podglądzie). 5b. `defs.preview` przekazuje bieżącą nastawę (`single` dla slot52/dhw/slot12)
   do `_plan_def`, jak Start.
DONE: testy dla 1, 2, 5a, 5b czerwone przed, zielone po; `test_experiments.py` + `test_testkit_defs.py` zielone.

**W2 — miary (sonnet-worker, ryzyko: wyniki testów)**: `testkit/measures.py`, `testkit/engine.py` (tylko wersja miary
w wyniku), `tests/test_testkit_measures.py`, nowy `tests/test_ogon_ab_e2e.py`.
0. `floor_cost`: wczytać biegi zaczęte do 24 h przed oknem, koszt biegu przecinającego granicę dzielony proporcjonalnie
   do czasu w oknie (`heating_runs.load_range` zostaje). Test: bieg przez północ, warianty A/B na przemian.
3. `kwh_hdd`: Σ kWh / Σ HDD po dobach z pokryciem ≥ 90% (próbki temp. zewn. w `cycles` względem oczekiwanej liczby
   w oknie doby); `per_day` zostaje do wglądu.
   Wersja: nowe wyniki niosą `measure_version: 2` dla `floor_cost`/`kwh_hdd`; zapisane wyniki (bez wersji = 1) czytane
   i pokazywane bez przeliczania.
6. E2E `ogon_ab`: fałszywy zegar przez 2 doby A/B, wynik i werdykt policzone.
DONE: testy 0, 3, wersji i E2E; `test_testkit_*.py` zielone; wynik testu 13 z kopii bazy (read-only, scratchpad)
przeliczony starą ścieżką = zapisany.

**W3 — UI i uwagi 0.31.0 (haiku-worker)**: `static/*.js` / szablony zakładki Testy i Pulpitu, `day_extras.py`,
`comfort.py`, `weekly_report.py`, `main.py` (tylko podpięcie zadań, bez zmian logiki) + odpowiadające testy.
4. Panel testu z nakładką: bez „wartość wyjściowa 0°C” i „Przywróć 0°C”; odmiana „1 doba / 2–4 doby / 5+ dób”.
Uwagi 0.31.0: tytuł testu testkitu na Pulpicie zamiast klucza; oś doby pokazuje docisk G13 także w urlopie; brak encji
prognozy PV nie blokuje cache `/api/day_extras`; `comfort_alarm` ponawia nieudane powiadomienie (raz na epizod po
sukcesie); po błędzie odświeżenia karta nie trzyma starych wykresów (czyści + komunikat); raport tygodniowy bez LTS
pokazuje wiersz „na stopniodzień” z „brak danych”; testy podpięcia zadań w `main.py` i zachowania JS tylko w
istniejącym harnessie (`tests/test_source_bar_js.py` jako wzór).
DONE: każdy punkt z testem; dotknięte pliki testów zielone; przegląd lokalny 400/1280 px, ciemny motyw, konsola czysta.

Po każdej paczce: claimcheck (repo PUBLIC) → `verifier` (zadanie, raport, BASELINE `git status --short`, worktree)
→ commit na `wt/h2`. REJECT → raz ten sam tier, drugi → tier wyżej.

## Punkt 7 — wznawianie testu po restarcie (osobno, po W1)
Piszę `docs/PLAN_H2_7.md` i pytam usera o zgodę. Szkic: `recover_on_start` wznawia test z zapisami, gdy (a) przerwa
≤ 30 min (źródło czasu ostatniego działania ustali plan: znacznik zapisywany w `tick`), (b) encja ma czytelny odczyt
równy ostatniemu potwierdzonemu zapisowi, (c) żaden krok harmonogramu nie przypadł na przerwę (albo jest bezpieczny
do wykonania od razu). Pusta lista stanów HA tuż po starcie → czekanie do limitu jak w W1/1, potem przerwanie. Ręczna
zmiana na panelu w przerwie = (b) niespełnione → przerwanie bez nadpisywania. Doba z przerwą oznaczona w wyniku.
Wykonawca: sonnet-worker na `wt/h2` po W1. Bez zgody — punkt zostaje na później, reszta H2 idzie normalnie.

## Wydanie 0.32.0 (od 29.12, po werdykcie slot12_ab)
Sprawdzić, że żaden test nie trwa (`GET /api/tests`) → `wt land h2` → `simplify` → `code-review` (+ silent-failure-hunter,
pr-test-analyzer, security general-purpose na `<c35a52f>..HEAD`) → `release` 0.32.0 (CHANGELOG) → aktualizacja przez
Supervisor → weryfikacja na żywo: zakładka Testy (wyniki 13 i 15 bez zmian), Pulpit 400/1280 px bez błędów w konsoli,
podgląd definicji slot12 pokazuje bieżącą nastawę. Zamknięcie ROADMAP + notatka pamięci `project_heiko_post_0_30`.
Rollback: wydanie 0.31.0 (tag v0.31.0).

## Kolejność i auto-handoff
Krok 0 → W1/W2/W3 (każda zweryfikowana paczka = etap, `stage-end`) → PLAN_H2_7 + pytanie o zgodę → (kod 7) →
czekanie na 29.12 (H1c 17.12 osobno: odczyty, zapis 60 potwierdzony, `compressor_starts`, bez alertów) → wydanie.
