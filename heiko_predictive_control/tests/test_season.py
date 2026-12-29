"""Kafel „Sezon” (H4b): sumy od 15.10 z kosztów, prognoza do 15.04 ze stopniodni i porównanie pompy z rokiem wcześniej."""
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import costs, season
from heiko_predictive_control import db as dbm

TZ = ZoneInfo("Europe/Warsaw")
OUT, PUMP = "sensor.test_outdoor", "sensor.test_pump_energy"
SETTINGS = {"pump_energy_entity": PUMP, "outdoor_temp_entity": OUT, "timezone": "Europe/Warsaw"}
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=TZ)
START = date(2026, 10, 15)
PAST = [START + timedelta(days=i) for i in range(21)]                                # 15.10 … 04.11
REST = [date(2026, 11, 5) + timedelta(days=i) for i in range(162)]                   # 05.11 … 15.04.2027


def year_back(day):
    return day.replace(year=day.year - 1, day=28 if (day.month, day.day) == (2, 29) else day.day)


@pytest.fixture
def conn(tmp_path):
    c = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(c)
    return c


def add_run(conn, day, kwh=10.0, pln=5.0):
    start = datetime(day.year, day.month, day.day, 8, tzinfo=TZ).astimezone(timezone.utc)
    zones = {"cheap": {"kwh": kwh, "pln": pln, "pv_kwh": 0.0}}
    row = {"start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(), "complete": True,
           "energy_kwh": kwh, "cost_pln": pln, "zones": zones, "split_complete": True}
    conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)",
                 (row["start"], row["end"], json.dumps(row)))
    conn.commit()


def row(day, **values):
    midnight = datetime(day.year, day.month, day.day, tzinfo=TZ)
    return {"start": int(midnight.timestamp() * 1000), **values}


class Lts:
    """Statystyki dobowe: {doba: średnia temp.} i {doba: przyrost licznika}."""

    def __init__(self, temps, energy):
        self.temps, self.energy, self.calls = temps, energy, []

    def __call__(self, ids, start_iso, end_iso, period="hour"):
        self.calls.append((list(ids), start_iso, end_iso, period))
        return {OUT: [row(d, mean=v) for d, v in sorted(self.temps.items())],
                PUMP: [row(d, change=v) for d, v in sorted(self.energy.items())]}


def lts():
    """Ta zima 4°C (HDD 10), zeszła 9°C (HDD 5); licznik: 6 kWh na dobę teraz, 8 kWh rok temu."""
    temps = {d: 4.0 for d in PAST}
    temps.update({year_back(d): 9.0 for d in PAST + REST})
    energy = {d: 6.0 for d in PAST}
    energy.update({year_back(d): 8.0 for d in PAST})
    return Lts(temps, energy)


def build(conn, stats, now=NOW, settings=SETTINGS, **kw):
    return season.build(conn, settings, now, get_statistics=stats, **kw)


def fill(conn, days=PAST):
    for d in days:
        add_run(conn, d)


@pytest.mark.parametrize("day", [date(2026, 4, 16), date(2026, 7, 1), date(2026, 10, 14)])
def test_outside_season_reads_nothing(day):
    stats = lts()
    now = datetime(day.year, day.month, day.day, 12, tzinfo=TZ)
    assert season.build(None, SETTINGS, now, get_statistics=stats) == {"active": False}
    assert stats.calls == []


@pytest.mark.parametrize("day, first, last", [(date(2026, 10, 15), "2026-10-15", "2027-04-15"),
                                              (date(2027, 4, 15), "2026-10-15", "2027-04-15")])
def test_season_boundaries_are_inclusive(conn, day, first, last):
    res = build(conn, lts(), now=datetime(day.year, day.month, day.day, 12, tzinfo=TZ))
    assert res["active"] is True and (res["from"], res["to"], res["today"]) == (first, last, day.isoformat())


def test_totals_equal_costs_build_including_today(conn):
    fill(conn)
    today_fn = lambda: {"floor": {"kwh": 3.0, "pln": 2.0, "runs": 1}}
    res = build(conn, lts(), today_fn=today_fn)
    want = costs.build(conn, SETTINGS, START, NOW.date(), NOW, "day", today_fn=today_fn)["totals"]
    assert set(res["totals"]) == {"floor", "dhw", "ac", "total"}
    for name, part in res["totals"].items():
        assert part == {"kwh": want[name]["kwh"], "pln": want[name]["pln"]}
    assert res["totals"]["total"] == {"kwh": 213.0, "pln": 107.0}
    assert res["oldest"] == {"floor": "2026-10-15", "dhw": None, "ac": None}


def test_single_lts_call_covers_both_winters(conn):
    stats = lts()
    build(conn, stats)
    assert len(stats.calls) == 1
    ids, start_iso, end_iso, period = stats.calls[0]
    assert ids == [OUT, PUMP] and period == "day"
    assert datetime.fromisoformat(start_iso) == datetime(2025, 10, 15, tzinfo=TZ)
    assert datetime.fromisoformat(end_iso) == NOW


def test_bootstrap_outdoor_entity_wins(conn):
    stats = lts()
    build(conn, stats, settings={**SETTINGS, "heiko_bootstrap_outdoor_entity": "sensor.test_station"})
    assert stats.calls[0][0] == ["sensor.test_station", PUMP]


def test_forecast_hand_example(conn):
    fill(conn)
    res = build(conn, lts())
    # 21 dób × 10 kWh / (21 × HDD 10) = 1 kWh/HDD; reszta: 162 doby × HDD 5 = 810 kWh po 0,50 zł
    assert res["forecast"] == {"kwh_total": 1020.0, "pln_total": 510.0, "kwh_hdd": 1.0, "days_used": 21}
    assert res["forecast_reason"] is None


def test_forecast_skips_days_without_records_or_temperature(conn):
    fill(conn, PAST[2:])                                    # dwie doby bez rekordów = dziura, nie zero
    stats = lts()
    del stats.temps[PAST[5]]                                # doba bez temperatury: liczy się do sumy, nie do stawki
    f = build(conn, stats)["forecast"]
    assert f["kwh_hdd"] == 1.0 and f["days_used"] == 18
    assert f["kwh_total"] == 190.0 + 810.0 and f["pln_total"] == 95.0 + 405.0


def test_forecast_needs_14_days(conn):
    fill(conn, PAST[:13])
    res = build(conn, lts())
    assert res["forecast"] is None and "14" in res["forecast_reason"]
    assert res["totals"]["total"]["kwh"] == 130.0


def test_forecast_fills_small_gaps_of_last_winter_with_mean_hdd(conn):
    fill(conn)
    stats = lts()
    for d in REST[:16]:                                     # 16 ze 162 dni (9,9%) bez temperatury
        del stats.temps[year_back(d)]
    assert build(conn, stats)["forecast"]["kwh_total"] == 1020.0


def test_forecast_needs_90_percent_of_last_winter(conn):
    fill(conn)
    stats = lts()
    for d in REST[:17]:
        del stats.temps[year_back(d)]
    res = build(conn, stats)
    assert res["forecast"] is None and "zeszłej zimy" in res["forecast_reason"]


def test_lts_unavailable_keeps_totals(conn):
    fill(conn)
    res = build(conn, lambda *a, **k: None)
    assert res["totals"]["total"] == {"kwh": 210.0, "pln": 105.0}
    assert res["forecast"] is None and res["compare"] is None and res["forecast_reason"]


def test_no_pump_energy_entity_skips_lts(conn):
    stats = lts()
    res = build(conn, stats, settings={**SETTINGS, "pump_energy_entity": ""})
    assert stats.calls == [] and res["forecast"] is None and res["compare"] is None
    assert "pump_energy_entity" in res["forecast_reason"]


def test_compare_counts_only_complete_pairs(conn):
    stats = lts()
    del stats.energy[PAST[0]]                               # brak licznika w tym sezonie
    stats.energy[year_back(PAST[1])] = -1.0                 # reset licznika rok temu
    del stats.temps[year_back(PAST[2])]                     # brak temperatury rok temu
    stats.energy[NOW.date()] = 99.0                         # dziś nie wchodzi
    assert build(conn, stats)["compare"] == {"days": 18, "kwh": 108.0, "prev_kwh": 144.0,
                                             "kwh_hdd": 0.6, "prev_kwh_hdd": 1.6, "pct": -25.0, "pct_hdd": -62.5,
                                             "temp_c": 4.0, "prev_temp_c": 9.0, "pred_kwh": None, "pct_model": None,
                                             "price": None, "pln": None, "prev_pln": None, "pln_hdd": None}


def test_compare_prices_both_winters_at_current_pump_price(conn):
    fill(conn)                                              # 10 kWh za 5 zł na dobę → 0,50 zł/kWh
    c = build(conn, lts())["compare"]                       # 6 kWh/dobę teraz (HDD 10), 8 rok temu (HDD 5)
    assert (c["price"], c["pln"], c["prev_pln"], c["pct"]) == (0.5, 63.0, 84.0, -25.0)
    # po pogodzie: (0,6 − 1,6) kWh/HDD × 210 HDD × 0,5 zł
    assert (c["pct_hdd"], c["pln_hdd"]) == (-62.5, -105.0)


def test_compare_model_from_last_winter_applied_to_this_winter_temperatures(conn):
    temps, energy = {}, {}
    for i, d in enumerate(PAST):
        prev = year_back(d)
        temps[prev] = 2.0 + i % 3 * 2.0                     # 2, 4, 6 °C
        energy[prev] = 20.0 - 2.0 * temps[prev]             # rok temu: kWh = 20 − 2·T
        temps[d], energy[d] = 0.0, 25.0                     # teraz model przewiduje 20 kWh na dobę
    c = build(conn, Lts(temps, energy))["compare"]
    assert (c["pred_kwh"], c["pct_model"], c["temp_c"], c["prev_temp_c"]) == (420.0, 25.0, 0.0, 4.0)


def test_compare_model_clips_predicted_day_at_zero(conn):
    temps, energy = {}, {}
    for i, d in enumerate(PAST):
        prev = year_back(d)
        temps[prev] = 2.0 + i % 3 * 2.0
        energy[prev] = 20.0 - 2.0 * temps[prev]
        temps[d], energy[d] = (30.0 if i else 0.0), 1.0     # poza pierwszą dobą prosta schodzi poniżej zera
    assert build(conn, Lts(temps, energy))["compare"]["pred_kwh"] == 20.0


def test_compare_model_is_none_when_usage_does_not_grow_with_cold(conn):
    temps, energy = {}, {}
    for i, d in enumerate(PAST):
        temps[year_back(d)] = 2.0 + i % 3 * 2.0
        energy[year_back(d)] = 5.0 + temps[year_back(d)]
        temps[d], energy[d] = 3.0, 6.0
    c = build(conn, Lts(temps, energy))["compare"]
    assert c["pred_kwh"] is None and c["pct_model"] is None and c["pct"] is not None


def test_compare_needs_14_pairs(conn):
    stats = lts()
    for d in PAST[:8]:
        del stats.energy[d]
    assert build(conn, stats)["compare"] is None


@pytest.mark.parametrize("today", [date(2028, 2, 29), date(2028, 3, 5)])
def test_leap_day_maps_to_28_february(conn, today):
    start = date(2027, 10, 15)
    past = [start + timedelta(days=i) for i in range((today - start).days)]
    rest = [today + timedelta(days=i) for i in range((date(2028, 4, 15) - today).days + 1)]
    temps = {d: 4.0 for d in past}
    temps.update({year_back(d): 9.0 for d in past + rest})
    energy = {d: 6.0 for d in past}
    energy.update({year_back(d): 8.0 for d in past})
    fill(conn, past)
    res = build(conn, Lts(temps, energy), now=datetime(today.year, today.month, today.day, 12, tzinfo=TZ))
    assert res["forecast"]["kwh_total"] == 10.0 * len(past) + 5.0 * len(rest)
    assert res["compare"]["days"] == len(past)


def test_late_log_start_is_reported_and_excluded_from_rate(conn):
    fill(conn)
    add_dhw_only_day = PAST[0]                              # CWU od 15.10, podłogówka dopiero od 17.10
    conn.execute("DELETE FROM heating_runs WHERE start < ?", (PAST[2].isoformat(),))
    start = datetime(add_dhw_only_day.year, add_dhw_only_day.month, add_dhw_only_day.day, 8, tzinfo=TZ)
    data = {"start": start.astimezone(timezone.utc).isoformat(), "end": (start + timedelta(minutes=30)).astimezone(timezone.utc).isoformat(),
            "complete": True, "kwh_total": 1.0, "cost_pln": 0.5, "zones": {"cheap": {"kwh": 1.0, "pln": 0.5, "pv_kwh": 0.0}}}
    conn.execute("INSERT INTO dhw_cycles (start, end, data) VALUES (?, ?, ?)", (data["start"], data["end"], json.dumps(data)))
    conn.commit()
    res = build(conn, lts())
    # doba 15.10 z samą CWU nie zaniża stawki: 19 dób od 17.10
    assert res["data_from"] == PAST[2].isoformat() and res["forecast"]["days_used"] == 19
    assert res["forecast"]["kwh_hdd"] == 1.0


def test_savings_field_present_and_module_error_does_not_break(conn, monkeypatch):
    from heiko_predictive_control import savings
    fill(conn)
    res = build(conn, lts())
    assert "savings" in res and res["savings"]["status"] == "brak_temperatury"
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(savings, "build", boom)
    assert build(conn, lts())["savings"] is None
