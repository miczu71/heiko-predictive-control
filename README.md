# Heiko Predictive Control

Home Assistant add-on: predykcyjne sterowanie pompą ciepła Heiko (podłogówka, cały dom)
i klimatyzacją poddasza pod taryfę G13.

**Cel: rachunek za prąd.** Przesunięcie grzania podłogówki do tańszych godzin taryfy,
wykorzystując bezwładność wylewki jako darmowy magazyn ciepła. Osobno: wymuszony komfort
na poddaszu (klimatyzacja) w godzinach pracy (domyślnie dni robocze 8:00-16:00),
priorytet komfortu nad kosztem tam.

Pełny design i uzasadnienie architektury: dokument `BLUEPRINT_heiko_predictive_addon.md`
w repo konfiguracji Home Assistant tego domu (nie w tym repo — ten add-on jest jedną z
wielu integracji tamtej konfiguracji).

## Dwie pętle sterujące

- **A — Heiko (podłogówka):** krzywa grzewcza pompy i „ograniczona nastawa” z tygodniowym zegarem
  (ustawia użytkownik na panelu). Sama pętla niczego nie zapisuje — obserwuje skutek, uczy dwustanowy
  model domu, mierzy udział energii w szczycie i pilnuje komfortu (powiadomienie). Do pompy zapisują
  tylko testy uruchomione przez usera, tryby Szczyt G13, urlopowy i odcinanie ogona oraz zatwierdzony
  slot 52.
- **B — AC poddasze:** komfort w oknie pracy (domyślnie 8:00-16:00 dni robocze), koszt
  drugorzędny. **Steruje od 0.4.0:** przejmuje wyłączony klimatyzator, dogrzewa z
  wyprzedzeniem liczonym z uczonego tempa, utrzymuje temperaturę nie wyłączając klimy: reguluje jej moc nastawą (offset + odchyłka od celu,
  off dopiero powyżej cel+1,2°C),
  odpuszcza po ręcznej zmianie, pauzuje przy otwartym oknie i na urlop/święta lub gdy włączony
  jest ręczny przełącznik pauzy `attic_pause_entity` oraz wyłącza AC, gdy czujnik obecności
  pokazuje pustkę dłużej niż próg (szczegóły: `CHANGELOG.md`).

Pętla B ma dwa profile — **Komfort** i **Ekonomia**. Każda pętla ma niezależny wyłącznik
sezonowy — wyłączony gasi zapis do encji, add-on dalej zbiera dane (pętla B pokazuje dry-run,
czyli co by ustawiła).

## Panel (0.41.1)

Zakładki: **Pulpit**, **Wnioski** (odpowiedzi prostym językiem z pewnością, `GET /api/findings`), **Doradca i testy**,
**Koszty**, **Szczegóły** (Dom, Pompa, Ciepła woda, Przebiegi grzania, Poddasze, Model, Dane i dziennik), **Opcje**.

## Doradca — dane i katalog (0.8.0), propozycje bez zapisu (0.9.0)

Kierunek pętli A: **doradca z zatwierdzaniem** — add-on analizuje dane i parametry pompy, a zmiany
proponuje; wykona jedną zmianę dopiero po zatwierdzeniu w UI (dziś tylko slot 52). Wydanie 0.8.0 to
fundament, **bez żadnego zapisu do pompy**:

- **Katalog parametrów** pompy z klasami bezpieczeństwa A/B/C, zakresami i limitem kroku (`catalog.py`,
  `GET /api/catalog`); encje identyfikowane po sufiksie, bez pełnych identyfikatorów domu. Od 0.9.3 obejmuje też
  menu „Dodatkowe źródła ciepła” (sloty 47–52) i „ograniczoną nastawę” (77/78) jako **klasę C — tylko obserwacja**.
- **Telemetria** sensorów pompy i temperatur co 15 min (surowe 2 lata) oraz **dziennik każdej zmiany
  wartości parametru** (panel, HA, automatyzacja) z licznikiem na pulpicie. Przeładowanie HA (nowy `last_changed`
  bez zmiany wartości) nie jest zmianą; szybkie przełączenie tam i z powrotem w jednym cyklu daje dwa wpisy
  (wg historii recordera HA).
- **Dobowe streszczenia** pracy: sprężarka, cykle CWU, grzałki, pompa obiegowa, energia szczyt/poza szczytem.
- **Raport** (sekcje „Szczegółów”; przelicza się co noc): komfort, energia i udział szczytu, praca pompy wg temperatury,
  COP, hipotezy i luki w danych.
- **Propozycje (0.9.0, D2)** — zakładka „Doradca”: analizatory krzywej (eksperyment ±1 przy zapasie komfortu),
  CWU (histereza, wskazówka o porze względem taryfy) i anomalii (alerty). Obie soczewki, Komfort i Oszczędność,
  liczone obok siebie; wyróżniona soczewka decyduje o powiadomieniach. **„Zatwierdź” zapisuje decyzję; do pompy
  trafia tylko zatwierdzony slot 52.** Ta sama propozycja się odświeża, nie dubluje;
  przy zatwierdzeniu analiza jest liczona ponownie. Odtworzenie zimy w „Szczegółach → Model” pokazuje, co analizator krzywej
  zaproponowałby w zeszłym sezonie.
- **Minimum komfortu z wybranych pokoi (0.9.0)** — w Opcjach wybierasz, które strefy dzienne liczą się do minimum
  (bezpiecznik, alarm, ocena propozycji); średnia stref zawsze ze wszystkich.

| Opcja | Znaczenie |
|---|---|
| `comfort_min_entities` | strefy liczone do minimum komfortu; puste = wszystkie |
| `grid_power_entity` | moc na liczniku sieci, W (+ oddawanie, − pobór; domyślnie `sensor.power_meter_active_power`). Wskazówka „CWU w szczycie” liczy próbkę w szczycie taryfy tylko przy poborze z sieci ≥ 500 W — CWU z nadwyżki PV albo z baterii to efekt zamierzony (0.11.2) |
| `attic_energy_entity` | licznik energii AC poddasza, kWh (np. `total_increasing`); energia cyklu pętli B = różnica stanu licznika (przy braku, niedostępności, resecie lub przerwie >30 min — całka mocy `attic_power_entity`) |
| `advisor_lens` | wyróżniona soczewka i powiadomienia: `żaden` / `komfort` / `ekonomia` |
| `advisor_notify_service` | usługa `notify` telefonu, na który idą powiadomienia doradcy |
| `advisor_link_path` | ścieżka linku w powiadomieniu (otwiera add-on w aplikacji HA) |
| `advisor_anomaly_entities` | czujniki ostrzegawcze z HA (aktywny = alert), po przecinku |

### Cykle CWU i grzałka AH (0.10.0, A2) — dziennik, zero propozycji

Strona „Ciepła woda” ma dziennik każdego cyklu CWU (`working_mode` w trybie CWU): cel, woda na starcie i w minucie 19,
deficyt, minuta i minuty pracy grzałki AH, kWh i koszt PLN z fazy C licznika pompy oraz konfiguracja slotów **49/50/52**
w chwili startu cyklu (z dziennika zmian, `docs/PLAN…` w prywatnym repo `/config`). Recorder HA trzyma tylko ~7 dni —
dziennik cykli jest zapisywany trwale w bazie add-onu (`GET /api/dhw_cycles`), z automatycznym uzupełnieniem brakujących
dób w zasięgu recordera. **Tylko odczyt, zero propozycji** — to surowe dane pod przyszłą decyzję o polityce AH, nie
analizator doradcy (żaden slot badany dotąd nie okazał się warunkiem wejścia AH).

| Opcja | Znaczenie |
|---|---|
| `ah_energy_entity` | licznik energii grzałki AH (domyślnie faza C licznika pompy) |

### Koniec grzania CWU (0.34.0) — encja `timestamp`

Sensor `sensor.heiko_predictive_control_cwu_koniec_grzania_szac` pokazuje szacowaną datę i godzinę końca bieżącego
grzania CWU (poza grzaniem: `unknown`). Estymata jest przeliczana co minutę i publikowana przy każdej zmianie, bo na
początku długich cykli (zimny poranek, woda startuje z 25–30 °C) potrafi się przesunąć nawet o 20 min; pod koniec cyklu
błąd to ok. 1 min. **Używaj encji bezpośrednio jako wyzwalacza czasu**, a nie kopiuj godziny do timera na starcie:

```yaml
triggers:
  - trigger: time
    at: sensor.heiko_predictive_control_cwu_koniec_grzania_szac
```

HA przestawia wyzwalacz sam przy każdej nowej wartości. Model tempa uczy się na własnych cyklach (okno 60 dni, nocne
dopasowanie) i kalibruje na swoich wcześniejszych pomyłkach; skuteczność w atrybutach sensora i w `GET /api/dhw_cycles` (`eta`).

## Pulpit

Izometryczny model domu z aktywnymi miejscami: pokoje z termometrami, klimatyzatory
(również kanałowe — nawiewy w pokojach) i pompa ciepła. Dotknięcie otwiera kartę
szczegółów; wartości odświeżają się co minutę (`GET /api/live`).

Od 0.11.0 temperatura (i opcjonalnie wilgotność) każdego pokoju jest na **plakietce-odnośniku
poza obrysem domu** — dwie kolumny po bokach, linia do kropki na środku pokoju; plakietka
w kolorze klasy temperatury, klik otwiera kartę pokoju. Nad podłogami i meblami nie ma
tekstu. Meble wyższe niż 120 cm są rysowane w **przekroju „domku dla lalek"** (ucięte, górna
ściana z przerywanym obrysem), żeby wysoka szafa od strony kamery nie zasłaniała pokoju;
bryły w całości powyżej 120 cm są pomijane, a `"cut": false` wyłącza przekrój (np. stopnie
schodów). Wilgotność jest wyłącznie informacją — nie wchodzi do sterowania.

**Układ domu jest prywatny** — plik JSON w konfiguracji Home Assistant, wskazany opcją
`house_layout_file` (domyślnie `/homeassistant/heiko_predictive/house.json`, add-on ma
do niej dostęp tylko do odczytu). To repo zawiera jedynie silnik rysowania (`rooms.py`),
wczytywanie i walidację (`layout.py`) oraz neutralny przykład
[`example_house.json`](heiko_predictive_control/heiko_predictive_control/example_house.json)
— wzór formatu: kondygnacje, pokoje, urządzenia, opcjonalnie meble (`boxes`), schody,
okna/cegła/TV na ścianach (`walls`), otwory w ścianach przednich (`fronts`, z parapetem `z0`).

| Pole (0.11.0) | Gdzie | Znaczenie |
|---|---|---|
| `humidity_entity` | pokój | czujnik wilgotności pokazywany na plakietce obok temperatury (opcjonalny) |
| `cut` | bryła (`boxes`) | `false` = bez przekroju na 120 cm (domyślnie `true`) |
| `z0` | otwór (`fronts`) | dolna krawędź nad podłogą — okno z parapetem (domyślnie 0 = drzwi) |
| style brył | `boxes` | nowe: `ceramic` (biała ceramika/meble), `glass` (szkło), `metal` (regały) |
| style otworów | `fronts` | nowe: `door` (drzwi), `garage` (brama) |
| style ścian | `walls` | nowy: `pegboard` (ciemna tablica/pas) |
| `floor_style` | pokój | nowe: `tile-dark`, `tile-light`, `concrete` (obok `wood`) |

## Status

**0.11.2 — wskazówka „CWU w szczycie” uwzględnia PV/baterię (pobór z sieci).** 0.11.0 — pulpit: plakietki poza obrysem, wilgotność, przekrój mebli, okna z parapetem.
0.10.0 — dziennik cykli CWU i grzałki AH. 0.9.2 — Doradca, etap D2: silnik propozycji i zakładka „Doradca” (zero zapisów do pompy, decyzje tylko próbne).
0.8.x — D1: dane i katalog (telemetria, dziennik zmian parametrów, dobowe streszczenia, raport). Poprzednio 0.7.0 — Etap 3b′: pętla A obserwuje natywny mechanizm pompy** (krzywa grzewcza + „ograniczona
nastawa” z zegarem, ustawiana na panelu): cel wody wg pompy, udział energii w szczycie vs zima,
uczenie bezwładności z wymuszenia, alarm komfortu; zero zapisów do pompy. (0.6.0: model
podłogówki.) Pętla B (AC poddasza) zapisuje do klimatyzatora
od 0.4.0 (tylko gdy `attic_enabled`). Patrz `CHANGELOG.md`.

## Rozwój

Stack: Python 3.12, Flask + waitress (ingress web UI), paho-mqtt (discovery), APScheduler (cykl
pętli A co 15 min, pętli B co 5 min), SQLite (`/data/heiko_predictive_control.db` — historia cykli,
stan przełączników). Wzorzec add-onu spójny z innymi add-onami tego domu
(`fuel_tracker`, `pv_roi_tracker`, `nokia_tracker`).

```
pip install -r heiko_predictive_control/requirements-test.txt
cd heiko_predictive_control && pytest
```

Nazwa i logo HEIKO są znakami towarowymi ich właściciela; ten add-on nie jest powiązany z producentem ani przez niego wspierany.
