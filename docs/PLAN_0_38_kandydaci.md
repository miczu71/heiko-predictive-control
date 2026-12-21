# Heiko Predictive Control — kandydaci na następną roadmapę (po 0.37.0)

## Context
User pyta, jakie zaawansowane funkcje można jeszcze dodać do add-onu `heiko_predictive_control` (0.37.0, repo
`/config/addons/heiko_predictive_control`). Stan na 21.12: pętla B (AC poddasza) steruje, pętla A pisze do pompy
tylko przez `experiments._write` (allowlista, ±3) w trybach G13, urlop i odcinanie ogona; Doradca, analizy E–I,
kafel Sezon, raport tygodniowy, ETA CWU są wydane. Decyzje, których nie podważam: planer PV/Solcast odrzucony
02.11 (`/config/docs/ROADMAP_heiko.md:852`), zapisy nastawy podłogówki odrzucone w 3b′, cel = rachunek, bez ML.

## Kandydaci (bez nowych zapisów do pompy, chyba że zaznaczono)
1. **Alarm kodów błędów pompy**: dokończenie H4d. `Err1`/`Err2` = sloty 0/1 ramki realtime (uint32 LE). Sensor
   z listą aktywnych kodów i opisami w `heiko-heatpump-ha` (opisy z `~/re/heiko/RAPORT_E2.md`), alert w add-onie
   (`notify_service`, jedno powiadomienie na epizod) i kafel na Pulpicie.
2. **Trend degradacji / serwisowy**: COP znormalizowany do warunków (Tout, Tuo; `analysis.py` ma `cop_curve_cond`,
   `cop_freq`) tydzień do tygodnia, częstość i koszt odszraniania. Alert przy spadku > X% (zatkany filtr, mało
   czynnika). Rozstrzyga też otwartą hipotezę defrostu klimy poddasza.
3. **Prognoza 24–72 h z modelu domu**: `floor_model` (UA, τ zidentyfikowane) + prognoza pogody HA → przewidywana
   temperatura pokoi, kWh i zł na jutro/tydzień (kWh/HDD × prognozowane HDD). Kafel „Jutro” i linia w raporcie.
   Odchyłka rzeczywistość vs model > próg → alert „dom stygnie szybciej niż powinien” (okno, awaria obiegu).
4. **Rozliczenie oszczędności trybów**: baseline z regresji kWh~HDD (dni bez trybów) vs dni z odcinaniem ogona,
   G13, urlopem → „ten sezon tryby dały ~N kWh / ~M zł” z przedziałem niepewności. Kafel Sezon + raport tygodniowy.
5. **Adaptacyjny G13 (NOWE ZAPISY, osobna zgoda)**: wielkość i start przesunięcia przed szczytem z prognozy temp.
   i bezwładności (z 3), w tej samej ścieżce `g13_exec` → `experiments._write` (±3, bezpieczniki bez zmian).
   Tylko po 3 i 4 (najpierw dowód, że zwykły G13 coś daje) i jako test A/B w testkicie.
6. Mniejsze: automatyczny urlop z kalendarza/strefy HA (`vacation_exec` już jest), Etap 6 miernik ciepła
   (sprzęt, odłożony).

## Rekomendowana kolejność
1 → 4 → 2 → 3 → (5 tylko po wyniku 4). Wszystkie poza 5 = tylko odczyt i powiadomienia.

## Wybór usera (21.12)
Wszystkie cztery: 1+2 (błędy i degradacja), 4 (rozliczenie oszczędności), 3 (prognoza), 5 (adaptacyjny G13).
Kolejność jak wyżej; punkt 5 dostaje osobną bramkę zgody na zapisy po wyniku punktu 4 (rozliczenie pokazuje, czy
G13 w ogóle oszczędza). Każdy punkt = osobne wydanie (0.38.0 …), żeby rollback był prosty.

## Wykonanie E0 „jak zawsze” (decyzja usera 21.12)
Bez skryptu dla usera. Tak jak w poprzednich roadmapach:
1. `Write` → `/config/addons/heiko_predictive_control/docs/ROADMAP_0_38.md` (treść jak w
   `/tmp/claude-950/s/171006070276/scratchpad/roadmap_0_38.sh`) i `docs/PLAN_0_38_kandydaci.md` (kopia tego planu).
2. `git -C /config/addons/heiko_predictive_control add docs/ROADMAP_0_38.md docs/PLAN_0_38_kandydaci.md`, potem
   osobno `git -C … commit` (bez `cd`, bez heredoca w jednej komendzie: tak jak w CLAUDE.md).
3. Jeśli klasyfikator nadal odrzuci commit, zatrzymuję się i zgłaszam to (bez obchodzenia blokady).
4. Dalej E1 (kafel „Błędy pompy”) według roadmapy: worktree `wt new`, worker, verifier, `stage-end`.

## Następny krok po wyborze
Skill `roadmap`: wywiad `grill-me` dla wybranych punktów → `docs/ROADMAP_<nazwa>.md` w repo add-onu (etapy,
sekcja Wykonawca, rollback = 0.37.0), workery w worktree, `test_no_pump_writes` jako bramka dla punktów 1–4.

## Weryfikacja (ogólnie dla każdego punktu)
Testy jednostkowe + test wsteczny na kopii bazy add-onu (liczba fałszywych alarmów / błąd prognozy), pełne
`pytest` (w tle, /dev/shm basetemp), weryfikacja na żywo przez ingress po wydaniu, poza oknem 23:30–00:30.
