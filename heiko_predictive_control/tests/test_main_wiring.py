"""Podpięcie zadań w main.main(): raport tygodniowy i alarmy komfortu (bez zmian logiki main.py)."""
from heiko_predictive_control import comfort, main, weekly_report


class FakeScheduler:
    def __init__(self, timezone=None):
        self.jobs = []

    def add_job(self, func, trigger, *args, **kwargs):
        self.jobs.append((func, trigger, kwargs))

    def start(self):
        pass


class FakeApp:
    def run(self, **kwargs):
        pass


def _start_main(monkeypatch, tmp_path):
    scheduler = {}

    def make_scheduler(timezone=None):
        scheduler["s"] = FakeScheduler(timezone)
        return scheduler["s"]

    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(main, "BackgroundScheduler", make_scheduler)
    monkeypatch.setattr(main, "create_app", lambda **kwargs: FakeApp())
    monkeypatch.setattr(main, "MQTTPublisher", lambda **kwargs: type("P", (), {"connect": lambda self: None})())
    main.main()
    return scheduler["s"]


def _job(s, name):
    return next(j for j in s.jobs if j[0].__name__ == name)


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
