# H4c — raport tygodniowy

Część roadmapy `ROADMAP_post_0_30.md`. Tylko odczyt i jedno powiadomienie, zero zapisów do pompy.

**Gałąź:** `wt/h4` (worktree). `wt land` dopiero po wydaniu 0.31.0.

## Zachowanie
- Poniedziałek od 8:00 (czas lokalny), `notify_service`, tylko gdy dzień wysyłki mieści się w sezonie 15.10–15.04.
- Poprzedni tydzień pon.–nd. i w nawiasie tydzień wcześniej: kWh, zł, kWh na stopniodzień, udział taniej strefy,
  poddasze (kWh i zł). Liczby z `costs.build` (te same co `GET /api/costs`).
- Raz na tydzień: w bazie znacznik `weekly_report_state = {"week": <poniedziałek tygodnia wysyłki>}`. Add-on
  wyłączony w poniedziałek rano → raport idzie przy najbliższym przebiegu w tym tygodniu. Pierwsze uruchomienie
  w środku tygodnia też wysyła raport od razu.
- Nieudana wysyłka (`notify` = False) nie ustawia znacznika — ponowienie za godzinę.
- Dziury: kWh/HDD liczą tylko doby z temperaturą i kWh > 0; tydzień z mniej niż 7 dobami zużycia ma dopisek
  „dane z N/7 dób”. Poprzedni tydzień bez danych → brak wysyłki (i brak znacznika). Tydzień porównawczy bez danych
  → raport bez nawiasów.
- LTS temperatury niedostępne → raport bez linii o stopniodniach.
- Tania strefa: udział kWh stref spoza `tariff_feed.KNOWN_PEAK_ZONES`; strefy `all` i `no_tariff` nie wchodzą do
  mianownika; brak innych stref (G11) → linia pominięta.

## Wykonawca (`haiku-worker`)
**Pliki:** `heiko_predictive_control/heiko_predictive_control/weekly_report.py` (nowy), `.../main.py`,
`heiko_predictive_control/tests/test_weekly_report.py` (nowy), `.../tests/test_no_pump_writes.py`.

**Zmiana:**
1. `weekly_report.py`: `run(conn, settings, now, notify=ha_client.notify, get_statistics=ha_client.get_statistics)
   -> str | None` — zwraca `"sent"` po udanej wysyłce, inaczej `None`. `now` może być naiwne (czas systemowy) albo ze
   strefą; wszędzie `local = now.astimezone(tz)`, `_, tz = _tz(settings)` z `day_summary`.
   - Nic nie rób, gdy: `season._season(local.date())` jest None; `local` przed poniedziałkiem 8:00 bieżącego tygodnia;
     znacznik ma już ten poniedziałek.
   - `this_mon` = poniedziałek tygodnia `local`; raportowany tydzień `this_mon-7 … this_mon-1`, porównawczy
     `this_mon-14 … this_mon-8`. Dwa wywołania `costs.build(conn, settings, a, b, local, "day")`.
   - Temperatury: jedno `get_statistics([outdoor], start_iso, end_iso, period="day")` od `this_mon-14` 00:00 do
     `this_mon` 00:00; `outdoor = settings.get("heiko_bootstrap_outdoor_entity") or settings.get("outdoor_temp_entity", "")`.
     Pomocniki `season._by_day` (pole `mean`) i `season._hdd`.
   - Dla tygodnia: `kwh`, `pln` = `totals["total"]`; `ac` = `totals["ac"]`; `days` = liczba koszyków z
     `total.kwh > 0`; `kwh_hdd` = Σ kWh / Σ HDD po koszykach z temperaturą i kWh > 0 (None, gdy Σ HDD <= 0);
     `cheap` = udział taniej strefy z `totals["total"]["zones"]` (None bez stref).
   - Tytuł: `Heiko Predictive: raport tygodniowy DD.MM–DD.MM`. Treść, linie:
     `Zużycie: 85 kWh, 62 zł (poprzednio 76 kWh, 55 zł)`
     `Na stopniodzień: 0,95 kWh (poprzednio 1,02)`
     `Tania strefa: 71% (poprzednio 68%)`
     `Poddasze: 10 kWh, 8 zł (poprzednio 7 kWh, 5 zł)`
     `Dane z 5/7 dób.` / dla porównawczego `Poprzedni tydzień: dane z 6/7 dób.` (tylko gdy < 7).
     kWh i zł całkowite, kWh/HDD 2 miejsca z przecinkiem. Linia bez wartości bieżącej znika; bez wartości
     porównawczej znika tylko nawias.
2. `main.py`: job `run_weekly_report` (wzorzec `run_vacation`: własne połączenie, `try/except` z
   `logger.exception`, `finally: close`), `scheduler.add_job(run_weekly_report, "cron", minute=0, max_instances=1,
   coalesce=True)`; import modułu obok `comfort`.
3. `test_no_pump_writes.py`: `weekly_report` w imporcie i w `OBSERVING_MODULES`.
4. `test_weekly_report.py` — najpierw testy (czerwone), potem kod. Wzorce `add_run`, `row`, `conn` z
   `test_season.py`. Przypadki: przed pon. 8:00 nic, o 8:00 wysyła; drugi przebieg w tym tygodniu i po „restarcie”
   (nowe połączenie do tej samej bazy) nic; w środę bez znacznika wysyła; poza sezonem nic i LTS nie wołane;
   liczby i porównanie na ręcznym przykładzie; dziury (dopisek, kWh/HDD bez pustych dób); pusty tydzień
   raportowany → nic i brak znacznika; `notify` False → brak znacznika; LTS None → raport bez stopniodni.

**Test:** `cd <WORKTREE>/heiko_predictive_control && PYTHONPATH=. <VENV>/bin/pytest tests/test_weekly_report.py tests/test_season.py tests/test_no_pump_writes.py -q -p no:cacheprovider --basetemp=<SCRATCHPAD>/pt`

**DONE:** wymienione pliki testów zielone; job zarejestrowany w `main.py`.

**NIE RÓB:** wersji, `CHANGELOG.md`, `config.yaml`, `costs.py`, `season.py`, commitów, pushy.

## Rollback
Wydanie 0.31.0.
