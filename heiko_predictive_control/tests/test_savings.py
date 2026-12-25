"""Rozliczenie oszczędności trybów (E3): regresja kWh~HDD na dobach bez trybu, różnica baseline − rzeczywiste z przedziałem 95%."""
import json
import random
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments, floor_learn, savings, telemetry

TZ = ZoneInfo("Europe/Warsaw")
SETTINGS = {"timezone": "Europe/Warsaw"}
START = date(2026, 11, 1)
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=TZ)           # w sezonie; doby 1.11–20.12 = 50 dób
DAYS = [START + timedelta(days=i) for i in range(50)]


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


def add_run(conn, day, kwh):
    start = datetime(day.year, day.month, day.day, 8, tzinfo=TZ).astimezone(timezone.utc)
    row = {"start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(), "complete": True,
           "energy_kwh": kwh, "cost_pln": kwh * 0.7, "zones": {"cheap": {"kwh": kwh, "pln": kwh * 0.7, "pv_kwh": 0.0}},
           "split_complete": True}
    conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)", (row["start"], row["end"], json.dumps(row)))
    conn.commit()


def add_temp(conn, day, mean, samples=24):
    for h in range(samples):
        telemetry.store_sample(conn, datetime(day.year, day.month, day.day, h, tzinfo=TZ), {"ambient_air_temperature": mean})


def add_write(conn, day, entity, test_id=None, ok=1):
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES (?, ?, ?, 0, 1, ?)",
                 (f"{day.isoformat()}T10:00:00", test_id, entity, ok))
    conn.commit()


def fill(conn, effect=0.0, noise=0.3, mode_days=(), temp_days=None, seed=7):
    """kWh = 2 + 1,5·HDD − effect (na dobach z listy `mode_days`) + szum; HDD = 4…14."""
    rng = random.Random(seed)
    for i, d in enumerate(DAYS):
        hdd = 4 + (i * 7) % 11
        kwh = 2 + 1.5 * hdd + rng.gauss(0, noise) - (effect if d in mode_days else 0.0)
        add_run(conn, d, kwh)
        if temp_days is None or d in temp_days:
            add_temp(conn, d, floor_learn.HEATING_MAX_OUTDOOR_C - hdd)


def test_clear_saving_found_for_tail_cut(conn):
    cut = DAYS[30:40]
    fill(conn, effect=5.0, mode_days=cut)
    for d in cut:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "ok" and res["days_mode"] == 10 and res["days_baseline"] == 40
    t = res["by_mode"]["tail_cut"]
    assert t["verdict"] == "oszczędność" and t["kwh_lo"] > 0
    assert 40 < t["kwh"] < 60                          # 10 dób × 5 kWh
    assert res["total"]["verdict"] == "oszczędność"
    assert set(res["by_mode"]) == {"tail_cut"}


def test_interval_including_zero_is_no_evidence(conn):
    cut = DAYS[30:35]
    fill(conn, effect=0.0, noise=2.0, mode_days=cut)
    for d in cut:
        add_write(conn, d, "number.x_heating_curve_parallel_shift")
    res = savings.build(conn, SETTINGS, NOW)
    g13 = res["by_mode"]["g13"]
    assert g13["verdict"] == "brak dowodu" and g13["kwh_lo"] < 0 < g13["kwh_hi"]


def test_loss_when_mode_uses_more(conn):
    days = DAYS[20:30]
    fill(conn, effect=-6.0, mode_days=days)
    for d in days:
        add_write(conn, d, "number.x_heating_curve_parallel_shift")
    assert savings.build(conn, SETTINGS, NOW)["by_mode"]["g13"]["verdict"] == "strata"


def test_too_few_baseline_days(conn):
    fill(conn)
    for d in DAYS[:40]:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "za_malo_danych" and res["total"] is None and "bez trybu" in res["reason"]


def test_too_few_mode_days(conn):
    fill(conn)
    for d in DAYS[:2]:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "za_malo_danych" and res["days_mode"] == 2 and res["total"] is None


def test_day_with_several_modes_only_in_total(conn):
    cut = DAYS[30:36]
    fill(conn, effect=5.0, mode_days=cut)
    for d in cut:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    for d in cut[:3]:
        add_write(conn, d, "number.x_heating_curve_parallel_shift")
    res = savings.build(conn, SETTINGS, NOW)
    assert res["mixed_days"] == 3 and res["total"]["days"] == 6
    assert res["by_mode"]["tail_cut"]["days"] == 3 and "g13" not in res["by_mode"]


def test_vacation_window_labels_days(conn):
    fill(conn, effect=5.0, mode_days=DAYS[30:36])
    settings = {**SETTINGS, "vacation_enabled": True, "vacation_from": DAYS[30].isoformat(),
                "vacation_to": DAYS[35].isoformat()}
    res = savings.build(conn, settings, NOW)
    assert res["by_mode"]["urlop"]["days"] == 6 and res["by_mode"]["urlop"]["verdict"] == "oszczędność"


def test_vacation_day_with_shift_write_is_only_urlop(conn):
    fill(conn, effect=5.0, mode_days=DAYS[30:36])
    for d in DAYS[30:36]:
        add_write(conn, d, "number.x_heating_curve_parallel_shift")      # zapis robi vacation_exec
    settings = {**SETTINGS, "vacation_enabled": True, "vacation_from": DAYS[30].isoformat(),
                "vacation_to": DAYS[35].isoformat()}
    res = savings.build(conn, settings, NOW)
    assert res["by_mode"]["urlop"]["days"] == 6 and "g13" not in res["by_mode"] and res["mixed_days"] == 0


def test_t975_large_df_smooth():
    assert savings._t975(31) == pytest.approx(2.040, abs=0.01)
    assert savings._t975(58) == pytest.approx(2.002, abs=0.01)
    assert savings._t975(30) == 2.042


def test_test_day_excluded_from_both_groups(conn):
    fill(conn)
    add_write(conn, DAYS[5], experiments.MODE_WRITE_ID, test_id=1)
    add_write(conn, DAYS[6], experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["days_baseline"] == 48 and res["days_mode"] == 1


def test_rejected_write_is_not_a_mode(conn):
    fill(conn)
    for d in DAYS[:10]:
        add_write(conn, d, experiments.MODE_WRITE_ID, ok=0)
    assert savings.build(conn, SETTINGS, NOW)["days_mode"] == 0


def test_no_temperature(conn):
    fill(conn, temp_days=set())
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "brak_temperatury" and res["total"] is None


def test_outside_season_is_none(conn):
    assert savings.build(conn, SETTINGS, datetime(2026, 7, 1, 12, tzinfo=TZ)) is None


def test_pln_priced_from_pump_cost(conn):
    cut = DAYS[30:40]
    fill(conn, effect=5.0, mode_days=cut)
    for d in cut:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["total"]["pln"] is not None and res["total"]["pln"] > 0       # koszty z heating_runs dają cenę


def test_line_for_weekly_report():
    ok = {"total": {"verdict": "oszczędność", "kwh": 45.4, "kwh_lo": 20.2, "kwh_hi": 70.1, "pln": 33.0}}
    assert savings.line(ok) == "Tryby w sezonie: oszczędność ok. 45 kWh, ok. 33 zł (przedział 95%: 20 do 70 kWh)."
    none = {"total": {"verdict": "brak dowodu", "kwh": 1.0, "kwh_lo": -9.0, "kwh_hi": 11.0, "pln": 0.7}}
    assert "brak dowodu" in savings.line(none)
    assert savings.line(None) is None and savings.line({"total": None}) is None


# ── E3: powód „za mało danych” i doby testów ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("mode_days,reason", [
    (DAYS[:42], "Za mało danych: 8 z 14 dób bez trybu."),
    (DAYS[:2], "Za mało danych: 2 z 3 dób z trybem."),
])
def test_reason_names_only_what_is_missing(conn, mode_days, reason):
    fill(conn)
    for d in mode_days:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["reason"] == reason and res["days_test"] == 0


def test_reason_names_both_and_missing_temperature(conn):
    fill(conn, temp_days=set(DAYS[:10]))
    for d in DAYS[:2]:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["reason"] == ("Za mało danych: 8 z 14 dób bez trybu, 2 z 3 dób z trybem. "
                             "Bez temperatury zewnętrznej: 40.")


@pytest.mark.parametrize("n,word", [(1, "1 dobę"), (2, "2 doby"), (5, "5 dób"), (12, "12 dób"), (22, "22 doby")])
def test_reason_counts_skipped_test_days(conn, n, word):
    fill(conn)
    for d in DAYS[:n]:
        add_write(conn, d, experiments.MODE_WRITE_ID, test_id=1)
    res = savings.build(conn, SETTINGS, NOW)                 # brak dób z trybem → za mało danych
    assert res["days_test"] == n and res["reason"].endswith(f"z trybem. Pominięto {word} testów.")


def test_only_test_days_is_not_missing_temperature(conn):
    fill(conn, temp_days=set())
    for d in DAYS:
        add_write(conn, d, experiments.MODE_WRITE_ID, test_id=1)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "za_malo_danych" and res["days_test"] == 50


def test_mostly_test_days_with_one_missing_temperature_names_the_tests(conn):
    fill(conn, temp_days=set())
    for d in DAYS[1:]:
        add_write(conn, d, experiments.MODE_WRITE_ID, test_id=1)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "za_malo_danych" and "Pominięto 49 dób testów." in res["reason"]


def test_days_test_in_ok_and_no_temperature_results(conn):
    cut = DAYS[30:40]
    fill(conn, effect=5.0, mode_days=cut)
    for d in cut:
        add_write(conn, d, experiments.MODE_WRITE_ID)
    add_write(conn, DAYS[0], experiments.MODE_WRITE_ID, test_id=1)
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "ok" and res["days_test"] == 1
    conn.execute("DELETE FROM telemetry")
    res = savings.build(conn, SETTINGS, NOW)
    assert res["status"] == "brak_temperatury" and res["days_test"] == 1
