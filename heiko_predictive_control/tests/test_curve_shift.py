"""Wspólny zapis przesunięcia krzywej (`curve_shift.apply`): zapis, odrzucenie przez HA i allowlistę, `curve_only`."""
import ast
import inspect
import logging
from datetime import datetime

import pytest

from heiko_predictive_control import curve_shift as cs
from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments as ex

SHIFT = "number.heiko_heat_pump_heating_curve_parallel_shift"
DHW = "number.heiko_heat_pump_dhw_setpoint"
SETTINGS = {"heiko_curve_shift_entity": SHIFT, "advisor_notify_service": "notify.x"}
NOW = datetime(2026, 11, 9, 12, 0)
KEY = "test_state"


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


def pending(conn, entity):
    return conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES (?, NULL, ?, 0, 1, 1)",
                        (NOW.isoformat(), entity)).lastrowid


def confirmed(conn, row_id):
    return conn.execute("SELECT confirmed_at FROM pump_writes WHERE id = ?", (row_id,)).fetchone()[0]


def call(conn, st, target, *, accept=True, curve_only=False, quiet=False):
    calls, notes, seen = [], [], []

    def writer(domain, service, data):
        seen.append(dbm.get_setting(conn, KEY))                # intencja w bazie przed zapisem
        calls.append(data["value"])
        return accept

    ok = cs.apply(conn, SETTINGS, st, 0.0, target, NOW, writer, lambda *a: notes.append(a) or True, quiet, key=KEY,
                  title="Tytuł", log=logging.getLogger("test_curve_shift"), log_name="Tryb X", mode_name="Tryb X",
                  curve_only=curve_only)
    return ok, calls, notes, seen


def test_accepted_write(conn):
    st = {}
    ok, calls, notes, seen = call(conn, st, -2.0)
    assert ok and calls == [-2.0] and notes == []
    assert seen == [{"intent": -2.0, "prev": 0.0}]
    row = conn.execute("SELECT id FROM pump_writes").fetchone()
    assert st == {"intent": -2.0, "prev": 0.0, "last_write_id": row["id"], "last_written": -2.0, "maybe": None}


@pytest.mark.parametrize("quiet", [False, True])
def test_ha_rejection(conn, quiet):
    st = {"intent": 1.0}
    ok, calls, notes, _ = call(conn, st, -2.0, accept=False, quiet=quiet)
    assert not ok and calls == [-2.0]
    row = conn.execute("SELECT id, ok FROM pump_writes").fetchone()
    assert row["ok"] == 0
    assert st == {"intent": 1.0, "prev": 0.0, "last_write_id": row["id"], "suspended_day": "2026-11-09", "maybe": -2.0}
    message = "Tryb X wstrzymany do jutra: HA odrzuciło zapis przesunięcia -2."
    assert notes == ([] if quiet else [("notify.x", "Tytuł", message)])


@pytest.mark.parametrize("curve_only", [False, True])
def test_allowlist_rejection(conn, curve_only, caplog):
    foreign = pending(conn, SHIFT)
    st = {"last_write_id": None, "prev": 1.0}
    ok, calls, notes, _ = call(conn, st, -9.0, curve_only=curve_only)
    assert not ok and calls == [] and len(notes) == 1
    assert st["last_write_id"] is None and st["prev"] == 1.0 and st["maybe"] == -9.0
    assert "Tryb X: zapis 0.0 → -9.0 odrzucony przez allowlistę: " in caplog.text
    assert confirmed(conn, foreign) == (ex.SUPERSEDED if curve_only else None)


@pytest.mark.parametrize("curve_only", [False, True])
def test_supersedes_only_curve_writes(conn, curve_only):
    curve, dhw = pending(conn, SHIFT), pending(conn, DHW)
    st = {}
    assert call(conn, st, -2.0, curve_only=curve_only)[0]
    assert confirmed(conn, curve) == ex.SUPERSEDED and confirmed(conn, dhw) is None
    assert confirmed(conn, st["last_write_id"]) is None


@pytest.mark.parametrize("curve_only", [False, True])
def test_write_arguments(conn, curve_only, monkeypatch):
    """Urlop: `supersede=False` i UPDATE po wzorcu sufiksu (także inna encja krzywej); G13: domyślne `supersede`."""
    seen = []
    monkeypatch.setattr(ex, "_write", lambda *a, **k: seen.append(k) or True)
    other = pending(conn, "number.inna_heating_curve_parallel_shift")
    call(conn, {}, -2.0, curve_only=curve_only)
    assert seen == [{"max_step": ex.G13_MAX_STEP, "supersede": not curve_only}]
    assert confirmed(conn, other) == (ex.SUPERSEDED if curve_only else None)


def test_state_helpers(conn):
    st = {"base": 0.0, "last_written": 1.0, "intent": 2.0, "prev": 3.0, "maybe": -1.0, "window_end": 21}
    assert cs.known(st) == (1.0, 2.0, 3.0, -1.0)
    assert cs.close(1.0, 1.04) and not cs.close(1.0, 1.1) and not cs.close(None, 1.0)
    cs.save(conn, KEY, st, dict(st))
    assert dbm.get_setting(conn, KEY) is None
    cs.clear(st)
    assert st == {"base": None, "last_written": None, "intent": None, "prev": None, "maybe": None, "window_end": 21}
    cs.save(conn, KEY, st, {})
    assert dbm.get_setting(conn, KEY) == st


def test_writes_only_through_experiments_write():
    tree = ast.parse(inspect.getsource(cs))
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "call_service" not in inspect.getsource(cs) and "_write" in names
