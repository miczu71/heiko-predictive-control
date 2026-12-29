"""Podpięcie zadań w main.main(): raport tygodniowy i alarmy komfortu (bez zmian logiki main.py)."""
import sys
import types
from datetime import datetime, timedelta

from heiko_predictive_control import comfort, cop_trend, day_anomaly, main, pump_errors, weekly_report


class FakeScheduler:
    def __init__(self, timezone=None):
        self.jobs = []

    def add_job(self, func, trigger, *args, **kwargs):
        self.jobs.append((func, trigger, kwargs))

    def start(self):
        pass


class FakeApp:
    pass


class RecordingPublisher:
    def __init__(self):
        self.published = []

    def connect(self):
        pass

    def publish_values(self, values):
        self.published.append(values)


class SpyConn:
    """Połączenie z flagą `closed`; reszta (execute itd.) idzie do prawdziwego połączenia."""

    def __init__(self, conn):
        self._conn = conn
        self.closed = False

    def close(self):
        self.closed = True
        self._conn.close()

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _boom(*a, **k):
    raise RuntimeError("test")


def _start_main(monkeypatch, tmp_path, publisher=None):
    scheduler = {}

    def make_scheduler(timezone=None):
        scheduler["s"] = FakeScheduler(timezone)
        return scheduler["s"]

    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(main, "BackgroundScheduler", make_scheduler)
    monkeypatch.setattr(main, "create_app", lambda **kwargs: FakeApp())
    monkeypatch.setattr(main, "_serve", lambda app: None)
    monkeypatch.setattr(main, "MQTTPublisher",
                        lambda **kwargs: publisher or type("P", (), {"connect": lambda self: None})())
    main.main()
    return scheduler["s"]


def _job(s, name):
    return next(j for j in s.jobs if j[0].__name__ == name)


def _run_heiko_env(monkeypatch):
    """Cykl Heiko bez prawdziwej pompy i bez HA: alarmy pomocnicze wyciszone, cykl zwraca pusty wynik."""
    monkeypatch.setattr(main.cycle, "run_heiko_cycle", lambda *a, **k: {})
    monkeypatch.setattr(pump_errors, "check", lambda *a, **k: None)
    monkeypatch.setattr(day_anomaly, "check", lambda *a, **k: None)


def test_weekly_report_job_is_cron_hourly(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    _, trigger, kwargs = _job(s, "run_weekly_report")
    assert trigger == "cron" and kwargs.get("minute") == 0 and kwargs.get("coalesce") is True


def test_weekly_report_job_calls_weekly_report_run(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(weekly_report, "run", lambda *a, **k: calls.append(a) or None)
    _job(s, "run_weekly_report")[0]()
    assert len(calls) == 1


def test_run_heiko_job_calls_both_comfort_alarms(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    seen = []
    monkeypatch.setattr(comfort, "comfort_alarm", lambda *a, **k: seen.append("comfort"))
    monkeypatch.setattr(comfort, "standby_alarm", lambda *a, **k: seen.append("standby"))
    monkeypatch.setattr(main.cycle, "run_heiko_cycle", lambda *a, **k: None)
    _job(s, "run_heiko")[0]()
    assert seen == ["comfort", "standby"]


def test_note_boot_runs_before_scheduler_start(monkeypatch, tmp_path):
    order = []
    monkeypatch.setattr(main.experiments, "note_boot", lambda *a, **k: order.append("note_boot"))
    monkeypatch.setattr(FakeScheduler, "start", lambda self: order.append("start"))
    _start_main(monkeypatch, tmp_path)
    assert order == ["note_boot", "start"]


def test_publish_still_runs_when_comfort_alarm_raises(monkeypatch, tmp_path):
    pub = RecordingPublisher()
    s = _start_main(monkeypatch, tmp_path, publisher=pub)
    _run_heiko_env(monkeypatch)
    monkeypatch.setattr(comfort, "comfort_alarm", _boom)
    monkeypatch.setattr(comfort, "standby_alarm", lambda *a, **k: None)
    _job(s, "run_heiko")[0]()
    assert len(pub.published) == 1


def test_publish_still_runs_when_standby_alarm_raises(monkeypatch, tmp_path):
    pub = RecordingPublisher()
    s = _start_main(monkeypatch, tmp_path, publisher=pub)
    _run_heiko_env(monkeypatch)
    monkeypatch.setattr(comfort, "comfort_alarm", lambda *a, **k: None)
    monkeypatch.setattr(comfort, "standby_alarm", _boom)
    _job(s, "run_heiko")[0]()
    assert len(pub.published) == 1


def test_db_job_closes_connection_and_does_not_raise(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    real_get_conn = main.dbm.get_conn
    spies = []

    def spy_get_conn(path):
        spy = SpyConn(real_get_conn(path))
        spies.append(spy)
        return spy

    monkeypatch.setattr(main.dbm, "get_conn", spy_get_conn)
    monkeypatch.setattr(weekly_report, "run", _boom)
    _job(s, "run_weekly_report")[0]()   # wyjątek zalogowany, nie wychodzi z zadania
    assert len(spies) == 1 and spies[0].closed


def test_serve_binds_ingress_port_with_body_limit(monkeypatch):
    calls = []
    fake = types.ModuleType("waitress")
    fake.serve = lambda app, **kwargs: calls.append(kwargs)
    monkeypatch.setitem(sys.modules, "waitress", fake)
    main._serve(object())
    assert calls == [{"host": "0.0.0.0", "port": 8101, "threads": 8, "max_request_body_size": 1024 * 1024}]


def test_every_job_runs_without_programming_errors(monkeypatch, tmp_path, caplog):
    for name in ("get_bool_state", "get_state", "get_numeric", "check_workday"):
        if hasattr(main.ha_client, name):
            monkeypatch.setattr(main.ha_client, name, lambda *a, **k: None)
    publisher = type("P", (), {"connect": lambda self: None, "publish_values": lambda self, v: None})()
    scheduler = _start_main(monkeypatch, tmp_path, publisher=publisher)
    for func, _, _ in scheduler.jobs:
        func()
    bad = [r for r in caplog.records
           if r.exc_info and issubclass(r.exc_info[0], (NameError, TypeError, AttributeError, UnboundLocalError))]
    assert not bad, [r.getMessage() for r in bad]


def test_cop_trend_job_is_daily_cron_and_calls_check(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    _, trigger, kwargs = _job(s, "run_cop_trend")
    assert trigger == "cron" and kwargs.get("hour") == 1 and kwargs.get("coalesce") is True
    calls = []
    monkeypatch.setattr(cop_trend, "check", lambda *a, **k: calls.append(a) or None)
    _job(s, "run_cop_trend")[0]()
    assert len(calls) == 1


def test_model_drift_job_is_hourly_cron_and_calls_check(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    _, trigger, kwargs = _job(s, "run_model_drift")
    assert trigger == "cron" and kwargs.get("minute") == 20 and "hour" not in kwargs and kwargs.get("coalesce") is True
    calls = []
    monkeypatch.setattr(main.forecast_view, "drift_check", lambda *a, **k: calls.append(a) or None)
    _job(s, "run_model_drift")[0]()
    assert len(calls) == 1


def test_advisor_has_single_job_hourly_at_half_past_with_first_run_after_start(monkeypatch, tmp_path):
    before = datetime.now()
    s = _start_main(monkeypatch, tmp_path)
    jobs = [j for j in s.jobs if j[0].__name__ == "run_advisor"]
    assert len(jobs) == 1                                   # jeden termin, więc bez nakładających się przebiegów
    _, trigger, kwargs = jobs[0]
    assert trigger == "cron" and kwargs.get("minute") == 30 and "hour" not in kwargs
    assert kwargs.get("coalesce") is True and kwargs.get("max_instances") == 1
    assert timedelta(seconds=120) <= kwargs["next_run_time"] - before <= timedelta(seconds=150)


def test_report_job_is_nightly_cron_after_refit_and_calls_refresh(monkeypatch, tmp_path):
    s = _start_main(monkeypatch, tmp_path)
    _, trigger, kwargs = _job(s, "run_report")
    assert trigger == "cron" and kwargs.get("hour") == 4 and kwargs.get("minute") == 50
    assert kwargs.get("coalesce") is True and kwargs.get("max_instances") == 1
    calls = []
    monkeypatch.setattr(main.analysis, "refresh_report", lambda *a, **k: calls.append(a) or True)
    _job(s, "run_report")[0]()
    assert len(calls) == 1
