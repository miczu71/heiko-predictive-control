"""Prognoza 24-72 h (E4): HDD jutra/tygodnia -> kWh i zł, temperatura pokoi z modelu podłogi, alert dryfu modelu."""
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import floor_learn, floor_model, forecast_view, telemetry

TZ = ZoneInfo("Europe/Warsaw")
SETTINGS = {"timezone": "Europe/Warsaw", "weather_entity": "weather.dom", "notify_service": "notify.family"}
START = date(2026, 11, 1)
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=TZ)
DAYS = [START + timedelta(days=i) for i in range(50)]
PRICE = 0.5


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


@pytest.fixture(autouse=True)
def price(monkeypatch):
    monkeypatch.setattr(forecast_view.costs, "pump_price", lambda *a, **k: PRICE)


def fill(conn, days=DAYS, rate=1.5):
    """kWh = rate · HDD, HDD = 4…14 (bez szumu, więc kWh/HDD = rate)."""
    for i, d in enumerate(days):
        hdd = 4 + (i * 7) % 11
        start = datetime(d.year, d.month, d.day, 8, tzinfo=TZ).astimezone(timezone.utc)
        kwh = rate * hdd
        row = {"start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(), "complete": True,
               "energy_kwh": kwh, "cost_pln": kwh * 0.7, "zones": {"cheap": {"kwh": kwh, "pln": kwh * 0.7, "pv_kwh": 0.0}},
               "split_complete": True}
        conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)",
                     (row["start"], row["end"], json.dumps(row)))
        for h in range(24):
            telemetry.store_sample(conn, datetime(d.year, d.month, d.day, h, tzinfo=TZ),
                                   {"ambient_air_temperature": floor_learn.HEATING_MAX_OUTDOOR_C - hdd})
    conn.commit()


def daily(*entries):
    """entries = (offset dni od dziś, temperature, templow|None)."""
    out = []
    for off, t, lo in entries:
        d = NOW.date() + timedelta(days=off)
        item = {"datetime": f"{d.isoformat()}T00:00:00+01:00", "temperature": t}
        if lo is not None:
            item["templow"] = lo
        out.append(item)
    return out


def getter(daily_list=None, hourly_list=None):
    calls = []

    def get(entity, kind="hourly"):
        calls.append((entity, kind))
        return daily_list if kind == "daily" else hourly_list
    get.calls = calls
    return get


def test_no_forecast_none(conn):
    fill(conn)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(None))
    assert res["status"] == "brak prognozy" and res["reason"] == "brak prognozy"
    assert res["tomorrow"] is None and res["week"] is None


def test_forecast_service_error(conn):
    fill(conn)

    def boom(*a, **k):
        raise RuntimeError("HA")
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=boom)
    assert res["status"] == "brak prognozy"


def test_no_weather_entity(conn):
    fill(conn)
    res = forecast_view.build(conn, {**SETTINGS, "weather_entity": ""}, NOW, get_forecast=getter(daily((1, 5.0, None))))
    assert res["status"] == "brak prognozy"


def test_out_of_season(conn):
    res = forecast_view.build(conn, SETTINGS, datetime(2026, 7, 1, 12, tzinfo=TZ), get_forecast=getter(daily((1, 5.0, None))))
    assert res["status"] == "za mało danych" and res["tomorrow"] is None


def test_too_few_days(conn):
    fill(conn, DAYS[:5])
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None))))
    assert res["status"] == "za mało danych" and "dób" in res["reason"]


def test_hdd_kwh_pln(conn):
    fill(conn)
    # jutro (8 + 4) / 2 = 6 °C → HDD 8 → 12 kWh; potem 10 °C (HDD 4 → 6 kWh) i 14 °C (HDD 0)
    fc = daily((1, 8.0, 4.0), (2, 10.0, None), (3, 14.0, None))
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(fc))
    assert res["status"] == "ok" and res["reason"] is None
    t = res["tomorrow"]
    assert t["mean_c"] == 6.0 and t["hdd"] == 8.0 and t["kwh"] == pytest.approx(12.0, abs=0.01)
    assert t["pln"] == pytest.approx(6.0, abs=0.01) and t["room_c"] is None
    w = res["week"]
    assert w["days"] == 3 and w["hdd"] == 12.0 and w["kwh"] == pytest.approx(18.0, abs=0.01)
    assert w["pln"] == pytest.approx(9.0, abs=0.01)


def test_past_and_today_entries_ignored(conn):
    fill(conn)
    fc = daily((-1, 0.0, None), (0, 0.0, None), (1, 6.0, None))
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(fc))
    assert res["week"]["days"] == 1 and res["tomorrow"]["mean_c"] == 6.0


def test_no_tomorrow_in_forecast(conn):
    fill(conn)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((0, 6.0, None))))
    assert res["status"] == "brak prognozy"


def _model(conn, rmse=0.3, source="uczony"):
    dbm.set_setting(conn, "floor_model_state", {**floor_model.FloorModel().as_dict(), "rmse_c": rmse, "source": source})


def _cycle(conn, ts, **kw):
    dbm.insert_cycle(conn, {"ts": ts.isoformat(), "loop": "heiko", "active_profile": "komfort", "write_enabled": 0, **kw})


def _hourly(temp=0.0, hours=48):
    first = NOW.replace(minute=0) + timedelta(hours=1)
    return [{"datetime": (first + timedelta(hours=i)).isoformat(), "temperature": temp} for i in range(hours)]


def test_room_c_none_with_default_model(conn):
    fill(conn)
    _cycle(conn, NOW - timedelta(minutes=10), indoor_temp_c=21.0, water_setpoint_c=30.0)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), _hourly()))
    assert res["tomorrow"]["room_c"] is None


def test_room_c_none_when_model_not_accepted(conn):
    fill(conn)
    _model(conn, rmse=None)
    _cycle(conn, NOW - timedelta(minutes=10), indoor_temp_c=21.0, water_setpoint_c=30.0)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), _hourly()))
    assert res["tomorrow"]["room_c"] is None


def test_room_c_from_model(conn):
    fill(conn)
    _model(conn)
    _cycle(conn, NOW - timedelta(minutes=10), indoor_temp_c=21.0, water_setpoint_c=30.0)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), _hourly(0.0)))
    # 13:00 dziś … 06:00 jutro = 18 kroków godzinnych
    expected, _ = floor_model.FloorModel.from_dict(dbm.get_setting(conn, "floor_model_state")).simulate(
        21.0, 0.0, [0.0] * 18, [30.0] * 18, 1.0)
    assert res["tomorrow"]["room_c"] == pytest.approx(expected[-1], abs=0.06)


def test_room_c_ignores_old_plan_setpoint(conn):
    fill(conn)
    _model(conn)
    _cycle(conn, NOW - timedelta(minutes=10), indoor_temp_c=21.0, plan_setpoint_c=20.0, water_setpoint_c=30.0)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), _hourly(0.0)))
    expected, _ = floor_model.FloorModel.from_dict(dbm.get_setting(conn, "floor_model_state")).simulate(
        21.0, 0.0, [0.0] * 18, [30.0] * 18, 1.0)
    assert res["tomorrow"]["room_c"] == pytest.approx(expected[-1], abs=0.06)


def test_room_c_none_without_hourly_forecast(conn):
    fill(conn)
    _model(conn)
    _cycle(conn, NOW - timedelta(minutes=10), indoor_temp_c=21.0, water_setpoint_c=30.0)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), None))
    assert res["status"] == "ok" and res["tomorrow"]["room_c"] is None


def test_room_c_none_with_stale_indoor_reading(conn):
    fill(conn)
    _model(conn)
    _cycle(conn, NOW - timedelta(hours=2), indoor_temp_c=21.0, water_setpoint_c=30.0)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), _hourly(0.0)))
    assert res["tomorrow"]["room_c"] is None


def test_room_c_none_without_cycle(conn):
    fill(conn)
    _model(conn)
    res = forecast_view.build(conn, SETTINGS, NOW, get_forecast=getter(daily((1, 5.0, None)), _hourly()))
    assert res["tomorrow"]["room_c"] is None


def test_line(conn):
    assert forecast_view.line(None) is None
    assert forecast_view.line({"status": "brak prognozy"}) is None
    res = {"status": "ok", "week": {"days": 7, "hdd": 70.0, "kwh": 105.0, "pln": 52.5}}
    assert forecast_view.line(res) == "Prognoza na 7 dób: ok. 105 kWh, ok. 52 zł."


# ── alert dryfu modelu ──

class Sink:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, service, title, message, data=None):
        self.sent.append((service, title, message))
        return self.ok


def _errs(conn, err, n=12, window_open=None, loop="heiko", end=NOW):
    """n próbek co 15 min kończących się na `end`, każda z błędem `err`."""
    for i in range(n):
        _cycle_loop(conn, end - timedelta(minutes=15 * i), loop, model_err_c=err, window_open=window_open)


def _cycle_loop(conn, ts, loop, **kw):
    dbm.insert_cycle(conn, {"ts": ts.isoformat(), "loop": loop, "active_profile": "komfort", "write_enabled": 0, **kw})


def test_drift_alert_once_per_episode(conn):
    _errs(conn, -0.2)                                   # Σ = −2,4 < −1,5
    sink = Sink()
    first = forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink)
    assert first is not None and first["sum_c"] == pytest.approx(-2.4)
    later = NOW + timedelta(hours=1)
    _errs(conn, -0.2, end=later)                        # świeże próbki: bez dedupe alert poszedłby drugi raz
    assert forecast_view.drift_check(conn, SETTINGS, later, notify=sink) is None
    assert len(sink.sent) == 1 and sink.sent[0][0] == "notify.family"
    assert "stygnie szybciej niż model" in sink.sent[0][1]


def test_drift_below_threshold_ends_episode(conn):
    _errs(conn, -0.2)
    sink = Sink()
    forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink)
    later = NOW + timedelta(hours=4)
    _errs(conn, 0.0, end=later)
    assert forecast_view.drift_check(conn, SETTINGS, later, notify=sink) is None
    assert dbm.get_setting(conn, forecast_view.STATE_KEY) == {"active": False}
    much_later = NOW + timedelta(hours=8)
    _errs(conn, -0.2, end=much_later)
    assert forecast_view.drift_check(conn, SETTINGS, much_later, notify=sink) is not None
    assert len(sink.sent) == 2


def test_drift_no_alert_when_small(conn):
    _errs(conn, -0.1)                                   # Σ = −1,2
    sink = Sink()
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is None and not sink.sent


def test_drift_no_alert_when_warming_faster(conn):
    _errs(conn, 0.5)
    sink = Sink()
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is None and not sink.sent


def test_drift_custom_threshold(conn):
    _errs(conn, -0.1)
    sink = Sink()
    assert forecast_view.drift_check(conn, {**SETTINGS, "model_drift_k": 1.0}, NOW, notify=sink) is not None


def test_drift_no_alert_with_open_window(conn):
    _errs(conn, -0.2)
    _cycle_loop(conn, NOW - timedelta(minutes=50), "attic", window_open=1)
    sink = Sink()
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is None and not sink.sent


def test_drift_no_alert_on_vacation(conn):
    _errs(conn, -0.2)
    settings = {**SETTINGS, "vacation_enabled": True, "vacation_from": "2026-12-20", "vacation_to": "2026-12-28"}
    sink = Sink()
    assert forecast_view.drift_check(conn, settings, NOW, notify=sink) is None and not sink.sent


def test_drift_no_alert_with_too_few_samples(conn):
    _errs(conn, -0.5, n=8)                              # 8 z 12 oczekiwanych = 67% < 80%
    sink = Sink()
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is None and not sink.sent


def test_drift_ignores_samples_older_than_3h(conn):
    _errs(conn, -0.2, n=12, end=NOW - timedelta(hours=3, minutes=1))
    sink = Sink()
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is None and not sink.sent


def test_drift_notify_false_retries(conn):
    _errs(conn, -0.2)
    sink = Sink(ok=False)
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is None
    sink.ok = True
    assert forecast_view.drift_check(conn, SETTINGS, NOW + timedelta(minutes=15), notify=sink) is not None
    assert len(sink.sent) == 2


def test_drift_without_notify_service_only_logs(conn, caplog):
    _errs(conn, -0.2)
    sink = Sink()
    with caplog.at_level("WARNING"):
        res = forecast_view.drift_check(conn, {**SETTINGS, "notify_service": ""}, NOW, notify=sink)
    assert res is None and not sink.sent and "brak notify_service" in caplog.text
    assert dbm.get_setting(conn, forecast_view.STATE_KEY) is None            # stan nietknięty
    assert forecast_view.drift_check(conn, SETTINGS, NOW, notify=sink) is not None   # po ustawieniu usługi dojdzie
    assert len(sink.sent) == 1


def test_drift_naive_now(conn):
    """main.py woła z `datetime.now()` bez strefy; ts cykli to naiwny czas lokalny."""
    naive = NOW.replace(tzinfo=None)
    for i in range(12):
        _cycle(conn, naive - timedelta(minutes=15 * i), model_err_c=-0.2)
    sink = Sink()
    assert forecast_view.drift_check(conn, SETTINGS, naive, notify=sink) is not None
