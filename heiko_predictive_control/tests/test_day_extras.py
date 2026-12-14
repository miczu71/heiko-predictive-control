"""Dane dodatkowe osi doby: temperatury godzinowe, produkcja PV i prognoza (`/api/day_extras`)."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import day_extras
from heiko_predictive_control import db as dbm
from heiko_predictive_control.layout import EXAMPLE_PATH, parse
from heiko_predictive_control.web import create_app

TZ = ZoneInfo("Europe/Warsaw")
HOUSE = parse(json.loads(EXAMPLE_PATH.read_text()), "example")
ROOM_A, ROOM_B = "sensor.salon_temperature", "sensor.test_room_b"
OUT, PV, FC = "sensor.test_outdoor", "sensor.test_pv_energy", "sensor.test_pv_forecast"
SETTINGS = {"outdoor_temp_entity": OUT, "day_zone_temp_entities": f"{ROOM_A},{ROOM_B}",
            "pv_energy_entity": PV, "pv_forecast_entity": FC, "timezone": "Europe/Warsaw"}


def at(h, m=0, d=6):
    return datetime(2026, 11, d, h, m, tzinfo=TZ)


def utc(h, m=0):
    return at(h, m).astimezone(timezone.utc)


NOW = at(2, 30)
HISTORY = {
    OUT: [(utc(0), "2.0"), (utc(0, 45), "6.0"), (utc(1), "unavailable"), (utc(1, 30), "4.0")],
    ROOM_A: [(utc(0), "22.0"), (utc(1), "21.0")],
    ROOM_B: [(utc(0), "21.0"), (utc(1), "23.0"), (utc(2, 15), "19.5")],
}
STATES = {
    ROOM_B: {"state": "19.5", "attributes": {"friendly_name": "Pokój testowy"}},
    FC: {"state": "5", "attributes": {"detailedHourly": [
        {"period_start": at(9).isoformat(), "pv_estimate": 0.5},
        {"period_start": at(10).isoformat(), "pv_estimate": 1.25},
        {"period_start": at(9, d=7).isoformat(), "pv_estimate": 9.0}]}},
}


def history(entities, start, end):
    return {e: HISTORY.get(e, []) for e in entities}


def statistics(ids, start_iso, end_iso, period="hour", types=()):
    assert (ids, period, types) == ([PV], "hour", ("change",))
    assert start_iso == at(0).isoformat()
    return {PV: [{"start": at(0).timestamp() * 1000, "change": 0.0}, {"start": at(1).timestamp() * 1000, "change": 0.4321},
                 {"start": at(2).timestamp() * 1000, "change": None}]}


def build(settings=SETTINGS, now=NOW, get_state=STATES.get, get_history=history, get_statistics=statistics):
    return day_extras.build(settings, HOUSE, now, get_state, get_history, get_statistics)


def test_full_day():
    data, ok = build()
    assert ok is True and data["unavailable"] == [] and data["now"] == 2.5
    t = data["temps"]
    # 00: 45 min × 2 + 15 min × 6; 01: tylko 30 min numeryczne; 02: przeżyte pół godziny
    assert t["outdoor"] == [[0.5, 3.0], [1.5, 4.0], [2.25, 4.0]]
    assert t["room"] == [[0.5, 21.0], [1.5, 21.0], [2.25, 21.0]]
    assert t["room_name"] == "Pokój testowy" and t["min_room_c"] == 20.5
    assert data["pv"] == {"actual": [[0, 0.0], [1, 0.432]], "forecast": [[9, 0.5], [10, 1.25]]}


def test_coldest_room_name_from_house_and_min_from_settings():
    hist = {ROOM_A: [(utc(0), "18.0")], ROOM_B: [(utc(0), "21.0")], OUT: HISTORY[OUT]}
    data, _ = build({**SETTINGS, "g13_peak_min_room_c": 21.0},
                    get_history=lambda e, s, t: {x: hist.get(x, []) for x in e})
    assert data["temps"]["room_name"] == "Salon" and data["temps"]["min_room_c"] == 21.0
    assert data["temps"]["room"][0] == [0.5, 18.0]


def test_room_name_falls_back_to_entity_id():
    data, _ = build(get_state=lambda e: STATES[FC] if e == FC else None)
    assert data["temps"]["room_name"] == ROOM_B


def test_no_pv_entity_means_no_pv_section():
    data, ok = build({**SETTINGS, "pv_energy_entity": ""}, get_statistics=None)
    assert data["pv"] is None and data["unavailable"] == [] and ok is True


def test_missing_forecast_entity_or_attribute():
    for state in (None, {"state": "1", "attributes": {}}):
        data, _ = build(get_state=lambda e: state)
        assert data["pv"]["forecast"] is None and data["pv"]["actual"]
        assert data["unavailable"] == ["prognoza PV"]


def test_absent_forecast_entity_is_complete_but_ha_error_is_not():
    for missing in (True, False):
        _, ok = day_extras.build(SETTINGS, HOUSE, NOW, lambda e: None if e == FC else STATES.get(e), history,
                                 statistics, is_missing=lambda e: missing)
        assert ok is missing


def test_default_forecast_entity():
    asked = []

    def get_state(e):
        asked.append(e)

    build({**SETTINGS, "pv_forecast_entity": ""}, get_state=get_state)
    assert "sensor.solcast_pv_forecast_forecast_today" in asked


def test_statistics_unavailable():
    data, ok = build(get_statistics=lambda *a, **k: None)
    assert ok is False and data["pv"]["actual"] == [] and data["unavailable"] == ["PV"]


def test_history_unavailable_or_raising():
    def boom(*a, **k):
        raise RuntimeError("x")

    for get_history in (lambda *a: None, boom):
        data, ok = build(get_history=get_history, get_statistics=boom)
        assert ok is False
        assert data["temps"] == {"outdoor": [], "room": [], "room_name": None, "min_room_c": 20.5}
        assert data["unavailable"] == ["temperatury", "PV"]


def _client(tmp_path, monkeypatch, histories, saved=None):
    from heiko_predictive_control import web
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 6, 2, 30, tzinfo=tz or TZ)

    def get_history(entities, start, end):
        calls.append(entities)
        result = histories[min(len(calls), len(histories)) - 1]
        return None if result is None else {e: result.get(e, []) for e in entities}

    monkeypatch.setattr(web, "datetime", Clock)
    monkeypatch.setattr("heiko_predictive_control.ha_client.get_history", get_history)
    monkeypatch.setattr("heiko_predictive_control.ha_client.get_statistics", statistics)
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    app = create_app(db_path, lambda: dict(SETTINGS), (saved if saved is not None else {}).__setitem__,
                     get_state=STATES.get, get_numeric=lambda e: None, house=HOUSE)
    return app.test_client(), calls


def test_api_day_extras_is_cached(tmp_path, monkeypatch):
    client, calls = _client(tmp_path, monkeypatch, [HISTORY])
    resp = client.get("/api/day_extras")
    assert resp.status_code == 200
    data = resp.get_json()
    assert set(data) == {"now", "temps", "pv", "unavailable"}
    assert client.get("/api/day_extras").get_json() == data and len(calls) == 1


def test_api_day_extras_does_not_cache_ha_errors(tmp_path, monkeypatch):
    client, calls = _client(tmp_path, monkeypatch, [None, HISTORY])
    assert client.get("/api/day_extras").get_json()["unavailable"] == ["temperatury"]
    for _ in range(2):
        assert client.get("/api/day_extras").get_json()["unavailable"] == []
    assert len(calls) == 2


def test_pv_entities_can_be_saved_in_settings(tmp_path, monkeypatch):
    saved = {}
    client, _ = _client(tmp_path, monkeypatch, [HISTORY], saved)
    resp = client.post("/api/settings", json={"pv_energy_entity": PV, "pv_forecast_entity": FC})
    assert resp.status_code == 200
    assert saved == {"pv_energy_entity": PV, "pv_forecast_entity": FC}
