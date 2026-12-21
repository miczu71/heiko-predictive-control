"""Degradacja COP (E2 roadmapy 0.38.0): indeks tygodnia, spadek tydzień do tygodnia, alert raz na epizod, proxy odszraniania."""
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from heiko_predictive_control import cop_trend
from heiko_predictive_control import db as dbm
from heiko_predictive_control import telemetry

TZ = ZoneInfo("Europe/Warsaw")
W0 = datetime(2026, 11, 2, tzinfo=TZ)           # poniedziałek
SETTINGS = {"notify_service": "notify.family", "timezone": "Europe/Warsaw"}


class Sink:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, service, title, message, data=None):
        self.sent.append((service, title, message))
        return self.ok


def _conn():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    return conn


def _week_start(i):
    return W0 + timedelta(weeks=i)


def _fill(conn, cops, days=7, tout=5.0, water=40.0):
    """Tydzień i = cops[i]: `days` dób po 6 próbek grzania (jedna komórka siatki)."""
    for i, cop in enumerate(cops):
        for d in range(days[i] if isinstance(days, list) else days):
            for h in range(6):
                when = _week_start(i) + timedelta(days=d, hours=8 + h)
                telemetry.store_sample(conn, when, {
                    "cop_estimated": cop, "water_temperature": water, "ambient_air_temperature": tout,
                    "compressor_frequency": 40.0, "working_mode": 2.0})


def _now(week):
    """Środa tygodnia `week` — ostatni zakończony to tydzień week−1."""
    return _week_start(week) + timedelta(days=2, hours=10)


def _utc(dt):
    return dt.astimezone(timezone.utc)


def test_stable_weeks_have_index_near_one_and_no_drop():
    conn = _conn()
    _fill(conn, [3.0] * 5)
    weeks = cop_trend.weekly(conn, TZ, _now(5))
    assert len(weeks) == 5
    assert all(abs(w["index"] - 1.0) < 0.01 for w in weeks)
    assert weeks[0]["drop_pct"] is None
    assert all(abs(w["drop_pct"]) < 0.5 for w in weeks[1:])
    assert all(w["days"] == 7 for w in weeks)


def test_only_completed_weeks():
    conn = _conn()
    _fill(conn, [3.0] * 5)
    assert len(cop_trend.weekly(conn, TZ, _now(4))) == 4        # tydzień 4 jeszcze trwa


def test_drop_computed_vs_previous_week():
    conn = _conn()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.4])
    last = cop_trend.weekly(conn, TZ, _now(5))[-1]
    assert 19 < last["drop_pct"] < 21


def test_less_than_five_days_gives_no_index():
    conn = _conn()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.0], days=[7, 7, 7, 7, 4])
    weeks = cop_trend.weekly(conn, TZ, _now(5))
    assert weeks[-1]["index"] is None and weeks[-1]["drop_pct"] is None and weeks[-1]["days"] == 4
    sink = Sink()
    assert cop_trend.check(conn, SETTINGS, _now(5), notify=sink) is None
    assert sink.sent == []


def test_drop_above_threshold_notifies_once_per_episode():
    conn, sink = _conn(), Sink()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.4, 1.9])
    assert cop_trend.check(conn, SETTINGS, _now(4), notify=sink) is None      # tydzień 3 bez spadku
    assert cop_trend.check(conn, SETTINGS, _now(5), notify=sink) is not None   # tydzień 4: −20 %
    assert len(sink.sent) == 1 and sink.sent[0][0] == "notify.family"
    assert cop_trend.check(conn, SETTINGS, _now(5), notify=sink) is None       # ten sam tydzień
    assert cop_trend.check(conn, SETTINGS, _now(6), notify=sink) is None       # tydzień 5 nadal spada
    assert len(sink.sent) == 1


def test_recovery_then_new_drop_notifies_again():
    conn, sink = _conn(), Sink()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.4, 3.0, 2.0])
    cop_trend.check(conn, SETTINGS, _now(5), notify=sink)      # epizod 1
    cop_trend.check(conn, SETTINGS, _now(6), notify=sink)      # powrót, koniec epizodu
    assert len(sink.sent) == 1
    cop_trend.check(conn, SETTINGS, _now(7), notify=sink)      # nowy spadek
    assert len(sink.sent) == 2


def test_failed_notify_is_retried():
    conn = _conn()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.4])
    bad, good = Sink(ok=False), Sink()
    assert cop_trend.check(conn, SETTINGS, _now(5), notify=bad) is None
    assert len(bad.sent) == 1
    assert cop_trend.check(conn, SETTINGS, _now(5), notify=good) is not None
    assert len(good.sent) == 1


def test_threshold_from_settings():
    conn, sink = _conn(), Sink()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.4])
    cop_trend.check(conn, {**SETTINGS, "cop_drop_alert_pct": 30}, _now(5), notify=sink)
    assert sink.sent == []


def test_without_notify_service_only_logs(caplog):
    conn, sink = _conn(), Sink()
    _fill(conn, [3.0, 3.0, 3.0, 3.0, 2.4])
    with caplog.at_level(logging.WARNING):
        assert cop_trend.check(conn, {"timezone": "Europe/Warsaw"}, _now(5), notify=sink) is None
    assert sink.sent == [] and "brak notify_service" in caplog.text
    assert dbm.get_setting(conn, cop_trend.STATE_KEY) is None
    assert cop_trend.check(conn, SETTINGS, _now(5), notify=sink) is not None and len(sink.sent) == 1


def _defrost(conn, start, n, tout, power=1200.0, fan=0.0, step_min=15):
    for k in range(n):
        telemetry.store_sample(conn, start + timedelta(minutes=step_min * k), {
            "working_mode": 2.0, "compressor_frequency": 50.0, "fan_1_speed": fan,
            "ambient_air_temperature": tout, "electrical_power": power})


def test_defrost_proxy_episodes_kwh_cost():
    conn = _conn()
    _fill(conn, [3.0])
    _defrost(conn, _week_start(0) + timedelta(days=1, hours=2), 3, tout=2.0)      # 3 próbki = 1 epizod
    _defrost(conn, _week_start(0) + timedelta(days=2, hours=2), 2, tout=2.0)      # 2 próbki = drugi epizod
    w = cop_trend.weekly(conn, TZ, _now(1), price=0.8)[0]["defrost"]
    assert w["episodes"] == 2
    assert abs(w["kwh"] - 1200 * 5 * 900 / 3.6e6) < 1e-6          # 5 próbek × 15 min × 1,2 kW
    assert abs(w["cost_pln"] - w["kwh"] * 0.8) < 1e-6


def test_defrost_proxy_ignores_warm_and_fan_running():
    conn = _conn()
    _fill(conn, [3.0])
    _defrost(conn, _week_start(0) + timedelta(days=1, hours=2), 3, tout=9.0)           # Tout ≥ 7
    _defrost(conn, _week_start(0) + timedelta(days=2, hours=2), 3, tout=2.0, fan=300)  # wentylator pracuje
    w = cop_trend.weekly(conn, TZ, _now(1))[0]["defrost"]
    assert w["episodes"] == 0 and w["kwh"] == 0 and w["cost_pln"] is None


def test_no_data_returns_empty():
    conn = _conn()
    assert cop_trend.weekly(conn, TZ, _now(3)) == []
    assert cop_trend.check(conn, SETTINGS, _now(3), notify=Sink()) is None
