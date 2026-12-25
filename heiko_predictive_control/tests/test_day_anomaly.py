from datetime import date, datetime, timedelta

import pytest

from heiko_predictive_control import day_anomaly
from heiko_predictive_control import db as dbm
from heiko_predictive_control.summaries import day_bounds
from heiko_predictive_control.floor_learn import HEATING_MAX_OUTDOOR_C

NOW = datetime(2026, 12, 19, 10, 0)          # dziś; „wczoraj” = 2026-12-18
YESTERDAY = date(2026, 12, 18)
TZ = "Europe/Warsaw"
SETTINGS = {"notify_service": "notify.family", "timezone": TZ}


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


def _fill_day(conn, day: date, temp: float, kwh: float | None, samples: int = 96):
    """Doba: `samples` próbek temperatury zewn. (co 15 min, czas UTC z granic doby lokalnej) + wiersz `energy`."""
    start, _ = day_bounds(day, TZ)
    conn.execute("INSERT OR IGNORE INTO telemetry_keys (name) VALUES ('ambient_air_temperature')")
    key = conn.execute("SELECT id FROM telemetry_keys WHERE name = 'ambient_air_temperature'").fetchone()[0]
    base = int(start.timestamp())
    conn.executemany("INSERT INTO telemetry (ts, key_id, value) VALUES (?, ?, ?)",
                     [(base + i * 900, key, temp) for i in range(samples)])
    if kwh is not None:
        conn.execute("INSERT INTO daily_summary (day, topic, data) VALUES (?, 'energy', ?)",
                     (day.isoformat(), '{"kwh": %s}' % kwh))
    conn.commit()


def _history(conn, *, days: int = 30, rate: float = 1.0, temp: float = 10.0, until: date = YESTERDAY):
    """`days` dób kończących się dzień przed `until` (`until` wykluczone), stały rate kWh/HDD."""
    hdd = HEATING_MAX_OUTDOOR_C - temp
    for i in range(1, days + 1):
        _fill_day(conn, until - timedelta(days=i), temp, rate * hdd)


def _yesterday(conn, *, factor: float, temp: float = 10.0, rate: float = 1.0):
    hdd = HEATING_MAX_OUTDOOR_C - temp
    _fill_day(conn, YESTERDAY, temp, rate * hdd * factor)


def _state(conn):
    return dbm.get_setting(conn, day_anomaly.STATE_KEY)


def test_alarm_when_yesterday_30_percent_above_model_and_notified_once():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.5)
    res = day_anomaly.check(conn, SETTINGS, NOW, notify=sink)
    assert res is not None
    assert res["day"] == "2026-12-18"
    assert round(res["kwh"], 2) == 6.0
    assert round(res["expected_kwh"], 2) == 4.0
    assert round(res["pct"]) == 50
    assert len(sink.sent) == 1
    service, title, message = sink.sent[0]
    assert service == "notify.family"
    assert "+50 %" in title and "2026-12-18" in message
    assert _state(conn) == {"last_day": "2026-12-18"}
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert len(sink.sent) == 1


def test_no_alarm_at_20_percent_and_last_day_saved():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.2)
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) == {"last_day": "2026-12-18"}


def test_vacation_skips_without_alarm_and_saves_last_day():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.5)
    settings = dict(SETTINGS, vacation_enabled=True, vacation_from="2026-12-18", vacation_to="2026-12-20")
    assert day_anomaly.check(conn, settings, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) == {"last_day": "2026-12-18"}


def test_test_write_day_skipped_and_excluded_from_baseline():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.5)
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES "
                 "('2026-12-18T12:00:00+01:00', 7, 'number.x', 1.0, 2.0, 1)")
    conn.commit()
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) == {"last_day": "2026-12-18"}
    rate, n = day_anomaly.baseline_rate(conn, YESTERDAY, TZ)
    assert n == 30 and rate == 1.0
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES "
                 "('2026-12-10T12:00:00+01:00', 7, 'number.x', 1.0, 2.0, 1)")
    conn.commit()
    rate, n = day_anomaly.baseline_rate(conn, YESTERDAY, TZ)
    assert n == 29


def test_open_test_covering_day_excluded_from_baseline():
    conn = _conn()
    _history(conn)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) "
                 "VALUES ('slot', 'w_toku', '2026-12-10T08:00:00+01:00', '[]', 1.0)")
    conn.commit()
    _, n = day_anomaly.baseline_rate(conn, YESTERDAY, TZ)
    assert n == 22                     # doby 10.–17.12 (8 dób) objęte testem w toku — wyłączone z bazy (30 − 8)


def test_too_few_baseline_days_returns_none_without_saving_state():
    conn, sink = _conn(), Sink()
    _history(conn, days=10)
    _yesterday(conn, factor=1.5)
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) is None


def test_hdd_below_3_no_alarm_and_last_day_saved():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.5, temp=12.0)            # HDD = 2
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) == {"last_day": "2026-12-18"}


def test_notify_failure_does_not_save_last_day():
    conn, sink = _conn(), Sink(ok=False)
    _history(conn)
    _yesterday(conn, factor=1.5)
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert len(sink.sent) == 1
    assert _state(conn) is None
    sink.ok = True
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None and len(sink.sent) == 1   # throttling: raz na godzinę
    res = day_anomaly.check(conn, SETTINGS, NOW + timedelta(minutes=61), notify=sink)
    assert res is not None and len(sink.sent) == 2


def test_before_6am_returns_none_and_writes_nothing():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.5)
    early = datetime(2026, 12, 19, 5, 59)
    assert day_anomaly.check(conn, SETTINGS, early, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) is None


def test_threshold_from_settings_changes_alarm():
    conn, sink = _conn(), Sink()
    _history(conn)
    _yesterday(conn, factor=1.2)
    assert day_anomaly.check(conn, dict(SETTINGS, day_anomaly_pct=15), NOW, notify=sink) is not None
    assert len(sink.sent) == 1
    conn2, sink2 = _conn(), Sink()
    _history(conn2)
    _yesterday(conn2, factor=1.2)
    assert day_anomaly.check(conn2, dict(SETTINGS, day_anomaly_pct=50), NOW, notify=sink2) is None
    assert sink2.sent == []


def test_threshold_zero_or_negative_disables_without_state_write():
    for pct in (0, -5):
        conn, sink = _conn(), Sink()
        _history(conn)
        _yesterday(conn, factor=1.5)
        assert day_anomaly.check(conn, dict(SETTINGS, day_anomaly_pct=pct), NOW, notify=sink) is None
        assert sink.sent == []
        assert _state(conn) is None


def test_day_mean_temp_and_sample_count():
    conn = _conn()
    _fill_day(conn, YESTERDAY, 8.0, 2.0, samples=90)
    mean, n = day_anomaly.day_mean_temp(conn, YESTERDAY, TZ)
    assert n == 90 and round(mean, 6) == 8.0


def test_no_energy_row_skips_and_saves_last_day():
    conn, sink = _conn(), Sink()
    _history(conn)
    _fill_day(conn, YESTERDAY, 10.0, None)
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) == {"last_day": "2026-12-18"}


def test_fewer_than_80_samples_skips_and_saves_last_day():
    conn, sink = _conn(), Sink()
    _history(conn)
    _fill_day(conn, YESTERDAY, 10.0, 6.0, samples=79)
    assert day_anomaly.check(conn, SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []
    assert _state(conn) == {"last_day": "2026-12-18"}



@pytest.mark.parametrize("status", ["zakończony", "przerwany"])
def test_every_day_between_start_and_end_of_a_finished_test_is_a_test_day(status):
    conn = _conn()
    conn.execute("INSERT INTO tests (kind, status, started, ended, schedule, baseline) VALUES ('x', ?, ?, ?, '[]', 0)",
                 (status, "2026-12-10T22:00:00", "2026-12-14T01:00:00"))
    got = [day_anomaly._is_test_day(conn, date(2026, 12, d)) for d in (9, 10, 12, 14, 15)]
    assert got == [False, True, True, True, False]
