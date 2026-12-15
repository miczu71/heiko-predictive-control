"""Kafel „CWU a szczyt G13”: starty CWU w szczycie, koszt strefy, histereza z dziennika zmian. Bez sieci."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from heiko_predictive_control import cwu_peak_view
from heiko_predictive_control import db as dbm
from tests.test_g13_exec import FRI, SAT, at, feed

TZ_OFFSET = timedelta(hours=1)          # listopad: Europe/Warsaw = UTC+1


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    for d in range(7):                   # harmonogram taryfy całego tygodnia do piątku 06.11 włącznie
        feed(c, at(12, day=FRI - timedelta(days=d)), workday=(FRI - timedelta(days=d)).weekday() < 5)
    return c


def cycle(conn, local_start, zone=None, zones=None, typ="zapotrzebowanie", water=44.0):
    start = (local_start - TZ_OFFSET).replace(tzinfo=timezone.utc)
    data = {"start": start.isoformat(), "zone": zone, "zones": zones, "type": typ, "water_start_c": water}
    conn.execute("INSERT INTO dhw_cycles (start, end, data) VALUES (?, ?, ?)",
                 (start.isoformat(), (start + timedelta(minutes=30)).isoformat(), json.dumps(data)))
    conn.commit()


def change(conn, local_ts, value):
    conn.execute("INSERT INTO param_changes (ts, key, entity_id, old, new, source) VALUES (?, 'dhw_restart_dt', 'number.x', NULL, ?, 'automatyzacja/skrypt')",
                 ((local_ts - TZ_OFFSET).replace(tzinfo=timezone.utc).isoformat(), str(value)))
    conn.commit()


def day(view, d):
    return next(x for x in view["days"] if x["date"] == d.isoformat())


def test_start_w_szczycie_i_poza(conn):
    cycle(conn, at(17, 5), "evening_peak", {"evening_peak": {"kwh": 1.5, "pln": 2.25}, "other": {"kwh": 0.5, "pln": 0.3}}, water=43.0)
    cycle(conn, at(10, 0), "other", {"other": {"kwh": 1.0, "pln": 0.6}}, typ="nadwyżka PV")
    v = cwu_peak_view.build(conn, {}, at(22))
    d = day(v, FRI)
    assert (d["cycles"], d["peak_starts"], d["peak_kwh"], d["peak_pln"], d["peak_water_start_c"], d["pv_cycles"], d["workday"]) == (2, 1, 1.5, 2.25, 43.0, 1, True)
    assert v["week"]["peak_start_days"] == 1 and v["week"]["workdays"] == 5


def test_cykl_przechodzacy_w_szczyt_liczy_energie_ale_nie_start(conn):
    cycle(conn, at(15, 40), "other", {"other": {"kwh": 0.6, "pln": 0.4}, "evening_peak": {"kwh": 0.4, "pln": 0.6}})
    d = day(cwu_peak_view.build(conn, {}, at(22)), FRI)
    assert (d["peak_starts"], d["peak_kwh"], d["peak_pln"], d["peak_water_start_c"]) == (0, 0.4, 0.6, None)


def test_doba_bez_szczytu_i_bez_danych(conn):
    feed(conn, at(12, day=SAT), workday=False)
    cycle(conn, at(9, 0, day=SAT), "other", None)
    d = day(cwu_peak_view.build(conn, {}, at(22, day=SAT)), SAT)
    assert (d["workday"], d["cycles"], d["peak_starts"], d["peak_kwh"]) == (False, 1, 0, 0.0)
    empty = cwu_peak_view.build(conn, {}, at(22, day=FRI + timedelta(days=30)))
    assert all(x["cycles"] == 0 and x["workday"] is None for x in empty["days"])
    assert empty["week"]["workdays"] == 0


def test_histereza_brak_danych(conn):
    v = cwu_peak_view.build(conn, {}, at(22))
    assert v["restart_dt"] is None and day(v, FRI)["dt_min"] is None and day(v, FRI)["dt_max"] is None


def test_histereza_zmiany_w_dobie_i_przeniesienie_przez_polnoc(conn):
    change(conn, at(21, 0, day=FRI - timedelta(days=1)), 8)
    change(conn, at(14, 30), 2)
    change(conn, at(16, 0), 15)
    v = cwu_peak_view.build(conn, {}, at(22))
    assert (day(v, FRI)["dt_min"], day(v, FRI)["dt_max"]) == (2.0, 15.0)
    prev = day(v, FRI - timedelta(days=1))
    assert (prev["dt_min"], prev["dt_max"]) == (8.0, 8.0)
    assert day(v, FRI - timedelta(days=2))["dt_min"] is None           # przed pierwszą zmianą
    assert v["restart_dt"]["value"] == 15.0 and v["restart_dt"]["label"] == "blokada szczytu"


@pytest.mark.parametrize("value,label", [(15, "blokada szczytu"), (2, "dogrzewanie"), (8, "normalnie")])
def test_etykiety_histerezy(conn, value, label):
    change(conn, at(9), value)
    assert cwu_peak_view.build(conn, {}, at(22))["restart_dt"]["label"] == label


def test_wartosc_nieliczbowa_pomijana(conn):
    change(conn, at(9), 8)
    change(conn, at(10), "unavailable")
    assert cwu_peak_view.build(conn, {}, at(22))["restart_dt"]["value"] == 8.0
