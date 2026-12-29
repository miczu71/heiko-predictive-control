"""Przeliczanie raportu: jedna blokada dla UI i nocnego zadania."""
import threading

import pytest

from heiko_predictive_control import analysis
from heiko_predictive_control import db as dbm

REPORT = {"created": "2026-01-14T04:50", "window": {}}


@pytest.fixture
def connect(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    conn = dbm.get_conn(path)
    dbm.migrate(conn)
    conn.close()
    monkeypatch.setitem(analysis.report_state, "running", False)
    monkeypatch.setitem(analysis.report_state, "error", None)
    return lambda: dbm.get_conn(path)


def _stored(connect):
    conn = connect()
    try:
        return analysis.load_report(conn)
    finally:
        conn.close()


def test_refresh_saves_report(connect):
    assert analysis.refresh_report(connect, lambda: {}, compute=lambda c, s, now: REPORT) is True
    assert _stored(connect) == REPORT
    assert analysis.report_state == {"running": False, "error": None}


def test_refresh_without_statistics_keeps_full_report(connect):
    full = {**REPORT, "comfort": None}
    analysis.refresh_report(connect, lambda: {}, compute=lambda c, s, now: full)
    analysis.refresh_report(connect, lambda: {}, compute=lambda c, s, now: REPORT)
    assert _stored(connect) == full and "niedostępne" in analysis.report_state["error"]


def test_second_parallel_refresh_does_not_start(connect):
    entered, release, calls = threading.Event(), threading.Event(), []

    def compute(c, s, now):
        calls.append(now)
        entered.set()
        release.wait(5)
        return REPORT

    assert analysis.refresh_report(connect, lambda: {}, compute=compute, background=True) is True
    assert analysis.report_state["running"] is True
    assert entered.wait(5)
    assert analysis.refresh_report(connect, lambda: {}, compute=compute) is False
    release.set()
    for t in threading.enumerate():
        if t.name == "report-d1":
            t.join(5)
    assert len(calls) == 1 and analysis.report_state["running"] is False


def test_failure_is_logged_and_kept_in_state_then_cleared(connect, caplog):
    def boom(c, s, now):
        raise RuntimeError("LTS niedostępne")

    assert analysis.refresh_report(connect, lambda: {}, compute=boom) is True
    assert analysis.report_state == {"running": False, "error": "LTS niedostępne"}
    assert any(r.exc_info and "Raport D1" in r.getMessage() for r in caplog.records)
    analysis.refresh_report(connect, lambda: {}, compute=lambda c, s, now: REPORT)
    assert analysis.report_state["error"] is None
