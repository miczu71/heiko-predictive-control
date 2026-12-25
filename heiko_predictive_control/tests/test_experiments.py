"""D3a: wykonawca testów — granice, potwierdzenia, zmiana ręczna, komfort, powrót po restarcie. Bez sieci (fałszywa pompa)."""
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments as ex
import legacy_oracle as lo
from heiko_predictive_control import floor_learn as fl

SHIFT = "number.heiko_heat_pump_heating_curve_parallel_shift"
SETTINGS = {"heiko_enabled": True, "heiko_curve_switch_entity": "switch.curve", "heiko_curve_shift_entity": SHIFT,
            "heiko_room_min_c": 18.5, "advisor_notify_service": "notify.x",
            "pump_energy_entity": "sensor.energy"}
T0 = datetime(2026, 10, 7, 10, 0)          # środa


def workday(d: date) -> bool:
    return d.weekday() < 5


class Pump:
    """Fałszywa pompa: `confirm=True` — ramka od razu pokazuje zapisaną wartość."""

    def __init__(self, shift=0.0, curve="off", confirm=True, accept=True):
        self.shift, self.curve, self.confirm, self.accept = shift, curve, confirm, accept
        self.calls, self.notes = [], []

    def get_state(self, entity):
        return {"state": self.curve} if entity == "switch.curve" else None

    def get_numeric(self, entity):
        return self.shift if entity == SHIFT else None

    def writer(self, domain, service, data):
        self.calls.append((domain, service, data))
        if self.accept and self.confirm:
            self.shift = data["value"]
        return self.accept

    def notify(self, service, title, message):
        self.notes.append(message)
        return True


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


def _start(conn, pump, kind="zapis", settings=SETTINGS, now=T0):
    return ex.start(conn, settings, kind, now, pump.get_state, pump.get_numeric, workday)


def _tick(conn, pump, now, settings=SETTINGS):
    return ex.tick(conn, settings, now, pump.get_numeric, pump.writer, pump.notify)


def _test(conn):
    return conn.execute("SELECT * FROM tests ORDER BY id DESC LIMIT 1").fetchone()


def test_start_needs_master_switch(conn):
    assert _start(conn, Pump(), settings={**SETTINGS, "heiko_enabled": False}) == {
        "ok": False, "error": "zapis do pompy wyłączony (Opcje → „Sterowanie aktywne (Heiko)”)"}


def test_start_checks_curve_state_and_unknowns(conn):
    assert "wyłączonej krzywej" in _start(conn, Pump(curve="on"))["error"]
    assert "włączonej krzywej" in _start(conn, Pump(curve="off"), kind="bezwladnosc")["error"]
    assert "nie wiem" in _start(conn, Pump(curve="unavailable"))["error"]
    assert "nie mogę odczytać" in _start(conn, Pump(shift=None))["error"]
    assert _start(conn, Pump(), kind="xyz")["error"] == "nieznany test"


def test_only_one_test_at_a_time(conn):
    pump = Pump()
    assert _start(conn, pump)["ok"]
    assert _start(conn, pump)["error"] == "inny test jest w toku"


def test_start_itself_writes_nothing(conn):
    pump = Pump()
    assert _start(conn, pump)["ok"]
    assert pump.calls == [] and _test(conn)["status"] == ex.RUNNING


def test_inertia_schedule_three_workdays_skips_weekend_and_started_windows():
    now = datetime(2026, 10, 8, 7, 0)       # czwartek, okno 6–12 już trwa
    steps = lo.build_schedule("bezwladnosc", 0.0, now, workday)
    days = sorted({s["at"][:10] for s in steps})
    assert days == ["2026-10-08", "2026-10-09", "2026-10-12"]           # czw (tylko 15–21), pt, pon
    assert len(steps) == 2 * (1 + 2 + 2)
    assert [s["value"] for s in steps[:2]] == [-1.0, 0.0] and steps[0]["at"] == "2026-10-08T15:00"
    assert lo.validate(steps, 0.0) is None


def test_validate_hard_limits():
    assert "zakresem" in lo.validate([{"at": "x", "value": -5}, {"at": "y", "value": -4}], -4)
    assert "krok" in lo.validate([{"at": "x", "value": 2}, {"at": "y", "value": 0}], 0)
    assert "powrotem" in lo.validate([{"at": "x", "value": 1}], 0)
    assert lo.build_schedule("zapis", 3.0, T0, workday)[0]["value"] == 2.0     # przy +3 test idzie w dół


def test_write_test_runs_to_completion(conn):
    pump = Pump()
    _start(conn, pump)
    assert _tick(conn, pump, T0)["wrote"] == 1.0
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 1.0})]
    assert _tick(conn, pump, T0 + timedelta(minutes=5))["next"]["value"] == 0.0     # potwierdzone, czeka na krok 2
    assert _tick(conn, pump, T0 + timedelta(minutes=10))["wrote"] == 0.0
    done = _tick(conn, pump, T0 + timedelta(minutes=15))
    assert done["status"] == ex.DONE and done["result"]["writes"] == 2 and done["result"]["confirmed"] == 2
    assert pump.shift == 0.0 and _test(conn)["status"] == ex.DONE and "zakończony" in pump.notes[-1]


def test_optimistic_state_right_after_write_is_not_a_confirmation(conn):
    pump = Pump()                                          # stan HA pokazuje nową wartość od razu (jak integracja)
    _start(conn, pump)
    _tick(conn, pump, T0)
    assert _tick(conn, pump, T0 + timedelta(minutes=1))["waiting"] == "potwierdzenie zapisu"
    assert conn.execute("SELECT confirmed_at FROM pump_writes").fetchone()[0] is None
    assert "next" in _tick(conn, pump, T0 + timedelta(minutes=2))
    assert conn.execute("SELECT confirmed_at FROM pump_writes").fetchone()[0] == "2026-10-07T10:02:00"


def test_unconfirmed_write_aborts_and_restores(conn):
    pump = Pump(confirm=False)
    _start(conn, pump)
    _tick(conn, pump, T0)
    assert _tick(conn, pump, T0 + timedelta(minutes=5))["waiting"] == "potwierdzenie zapisu"
    out = _tick(conn, pump, T0 + timedelta(minutes=11))
    assert out["status"] == ex.ABORTED and "nie potwierdziła" in out["reason"]
    assert pump.calls[-1][2]["value"] == 0.0 and "Przywracam" in pump.notes[-1]
    assert conn.execute("SELECT confirmed_at FROM pump_writes WHERE new = 1").fetchone()[0] == ex.NO_CONFIRMATION


def test_manual_change_wins_without_any_write(conn):
    pump = Pump()
    _start(conn, pump)
    _tick(conn, pump, T0)
    _tick(conn, pump, T0 + timedelta(minutes=5))
    pump.shift = 3.0                                       # user zmienia na panelu
    calls = len(pump.calls)
    assert _tick(conn, pump, T0 + timedelta(minutes=8))["reason"] == "ręczna zmiana"
    assert len(pump.calls) == calls and _test(conn)["status"] == ex.ABORTED and "niczego nie nadpisuje" in pump.notes[-1]


def test_comfort_breach_aborts_and_restores(conn):
    pump = Pump(curve="on")
    _start(conn, pump, kind="bezwladnosc", now=datetime(2026, 10, 7, 5, 0))
    first = datetime(2026, 10, 7, 6, 0)
    _tick(conn, pump, first)
    assert pump.shift == -1.0
    for m in range(0, 45, 15):
        dbm.insert_cycle(conn, {"ts": (first + timedelta(minutes=m)).isoformat(), "loop": "heiko",
                                "active_profile": "ekonomia", "write_enabled": 1, "min_room_c": 18.2})
    out = _tick(conn, pump, first + timedelta(minutes=35))
    assert out["status"] == ex.ABORTED and "poniżej 18.5" in out["reason"]
    assert pump.shift == 0.0


def test_restart_during_test_restores_baseline(conn):
    pump = Pump(curve="on")
    _start(conn, pump, kind="bezwladnosc", now=datetime(2026, 10, 7, 5, 0))
    _tick(conn, pump, datetime(2026, 10, 7, 6, 0))
    out = ex.recover_on_start(conn, SETTINGS, datetime(2026, 10, 7, 7, 0), pump.writer, pump.notify)
    assert out["status"] == ex.ABORTED and _test(conn)["abort_reason"] == "restart add-onu" and pump.shift == 0.0
    assert ex.recover_on_start(conn, SETTINGS, datetime(2026, 10, 7, 7, 5), pump.writer, pump.notify) is None


def test_user_abort_before_first_write_writes_nothing(conn):
    pump = Pump()
    _start(conn, pump)
    assert ex.abort(conn, SETTINGS, T0, writer=pump.writer, notify=pump.notify)["status"] == ex.ABORTED
    assert pump.calls == [] and ex.abort(conn, SETTINGS, T0, writer=pump.writer, notify=pump.notify)["ok"] is False


def test_abort_during_pending_marks_old_write_superseded(conn):
    pump = Pump(confirm=False)
    _start(conn, pump)
    _tick(conn, pump, T0)
    ex.abort(conn, SETTINGS, T0 + timedelta(minutes=2), writer=pump.writer, notify=pump.notify)
    assert [r[0] for r in conn.execute("SELECT confirmed_at FROM pump_writes ORDER BY id")] == [ex.SUPERSEDED, None]


def test_write_refuses_entity_other_than_curve_shift(conn):
    pump = Pump()
    with pytest.raises(ValueError):                     # encja z Opcji wskazująca inny parametr pompy
        ex._write(conn, {**SETTINGS, "heiko_curve_shift_entity": "number.dhw_setpoint"}, None, 0.0, 1.0, T0, pump.writer)
    with pytest.raises(ValueError):                     # krok > 1 mimo walidacji harmonogramu
        ex._write(conn, SETTINGS, None, 0.0, 2.0, T0, pump.writer)
    assert pump.calls == []


def test_rejected_write_aborts(conn):
    pump = Pump(accept=False)
    _start(conn, pump)
    out = _tick(conn, pump, T0)
    assert out["reason"] == "HA odrzuciło zapis" and len(pump.calls) == 1        # bez próby „powrotu” do tej samej wartości


def test_overview_lists_kinds_with_blocks(conn):
    pump = Pump()
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    blocked = {k["key"]: k["blocked"] for k in data["kinds"]}
    assert blocked["zapis"] is None and "włączonej krzywej" in blocked["bezwladnosc"]
    assert data["active"] is None and data["shift"] == 0.0 and data["curve_on"] is False


def test_overview_marks_passed_kind_and_moves_it_last(conn):
    pump = Pump()
    _start(conn, pump)
    _tick(conn, pump, T0)
    ex.abort(conn, SETTINGS, T0 + timedelta(minutes=5), writer=pump.writer, notify=pump.notify)
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert [k["passed"] for k in data["kinds"]] == [None] * 5        # przerwany ≠ wykonany (E1: +ogon_ab, slot12_ab)
    _tick(conn, pump, T0 + timedelta(minutes=10))                    # H2/7: Start czeka na potwierdzenie przywrócenia
    _start(conn, pump, now=T0 + timedelta(minutes=20))
    for m in (20, 30, 35):
        _tick(conn, pump, T0 + timedelta(minutes=m))
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert [k["key"] for k in data["kinds"]] == ["bezwladnosc", "p0_ab", "ogon_ab", "slot12_ab", "zapis"]
    assert data["kinds"][4]["passed"] == {"ended": "2026-10-07T10:35:00", "confirmed": 2, "writes": 2}


def test_excitation_counts_curve_shift_steps():
    rows = [{"reduced_active": 0, "curve_shift_c": s, "water_setpoint_c": 24.0 + s, "base_curve_c": 24.0}
            for s in [0, -1, -1, 0, -1, 0, -1, 0]]
    exc = fl.excitation(rows)
    assert exc == {"transitions": 6, "mean_drop_c": 1.0, "sufficient": True}
    old = [{"reduced_active": 0, "water_setpoint_c": 24.0, "base_curve_c": 24.0, "curve_shift_c": None}] * 3  # sprzed 0.12.0
    assert fl.excitation(old)["transitions"] == 0


# ── Wynik „Bezwładność −1”: wymuszenie ≠ identyfikacja (E1) ─────────────────────────────────────────────────────
def _inertia_row(conn, status=ex.DONE, started="2026-10-01T10:00:00", ended="2026-10-04T10:00:00", sufficient=True,
                 identified=False, recheck=None):
    result = {"writes": 4, "confirmed": 4, "excitation": {"sufficient": sufficient},
              "refit": {"ok": True, "identified": identified}}
    if recheck:
        result["recheck"] = True
    conn.execute("INSERT INTO tests (kind, status, started, ended, schedule, baseline, result) "
                 "VALUES ('bezwladnosc', ?, ?, ?, '[]', 0, ?)", (status, started, ended, json.dumps(result)))
    conn.commit()


def test_inertia_passed_on_sufficient_excitation_even_when_not_identified(conn):
    _inertia_row(conn, sufficient=True, identified=False)
    passed = lo._passed(conn, "bezwladnosc")
    assert passed is not None and passed["identified"] is False
    assert passed["ended"] == "2026-10-04T10:00:00"


def test_inertia_not_passed_without_sufficient_excitation(conn):
    _inertia_row(conn, sufficient=False, identified=True)
    assert lo._passed(conn, "bezwladnosc") is None


def test_inertia_passed_reports_identified_flag(conn):
    _inertia_row(conn, sufficient=True, identified=True)
    assert lo._passed(conn, "bezwladnosc")["identified"] is True


def test_inertia_done_recently_window_30_days(conn):
    _inertia_row(conn, ended="2026-10-07T10:00:00")
    assert ex.inertia_done_recently(conn, datetime(2026, 11, 5, 10, 0)) is True      # 29 dni
    assert ex.inertia_done_recently(conn, datetime(2026, 11, 7, 10, 0)) is False     # 31 dni


def test_inertia_done_recently_ignores_aborted_and_insufficient(conn):
    _inertia_row(conn, status=ex.ABORTED, ended="2026-10-30T10:00:00")
    _inertia_row(conn, sufficient=False, ended="2026-10-30T10:00:00")
    assert ex.inertia_done_recently(conn, datetime(2026, 11, 5, 10, 0)) is False


def test_last_inertia_start_only_within_14_days(conn):
    _inertia_row(conn, started="2026-10-27T10:00:00", ended="2026-10-30T10:00:00")
    assert ex.last_inertia_start(conn, datetime(2026, 11, 5, 10, 0)) == "2026-10-27T10:00:00"
    assert ex.last_inertia_start(conn, datetime(2026, 11, 20, 10, 0)) is None


def test_recheck_inertia_refits_on_test_window_and_is_idempotent(conn, monkeypatch):
    _inertia_row(conn, sufficient=True, identified=False)
    dbm.set_setting(conn, "floor_model_state", {"tau_h": 5.0, "identified": False})
    calls = []

    def fake_refit(c, settings, now, **kw):
        calls.append(kw)
        dbm.set_setting(c, "floor_model_state", {"tau_h": 7.0, "identified": True})
        return {"ok": True, "reason": "ok", "rmse_c": 0.1, "tau_h": 7.0, "identified": True}

    monkeypatch.setattr(fl, "refit_from_cycles", fake_refit)
    now = datetime(2026, 11, 5, 10, 0)
    assert ex.recheck_inertia(conn, SETTINGS, now) is True
    assert calls == [{"excitation_since": "2026-10-01T10:00:00"}]
    result = json.loads(_test(conn)["result"])
    assert result["refit"]["identified"] is True and result["recheck"] is True
    assert dbm.get_setting(conn, "floor_model_state_before_recheck") == {"tau_h": 5.0, "identified": False}
    assert ex.recheck_inertia(conn, SETTINGS, now) is False                   # idempotencja: drugi raz nic
    assert len(calls) == 1


def test_recheck_inertia_skips_identified_or_insufficient(conn, monkeypatch):
    monkeypatch.setattr(fl, "refit_from_cycles", lambda *a, **k: pytest.fail("nie powinno liczyć"))
    _inertia_row(conn, sufficient=True, identified=True)
    assert ex.recheck_inertia(conn, SETTINGS, datetime(2026, 11, 5)) is False
    conn.execute("DELETE FROM tests")
    _inertia_row(conn, sufficient=False, identified=False)
    assert ex.recheck_inertia(conn, SETTINGS, datetime(2026, 11, 5)) is False


# ── Test A/B pompy obiegowej P0 (p0_ab) ─────────────────────────────────────────────────────────────────────────
RUN = "number.lazienka_heiko_heat_pump_circulation_pump_p0_run_time"
STOP = "number.lazienka_heiko_heat_pump_circulation_pump_p0_stop_time"
P0_SETTINGS = {**SETTINGS, "day_zone_temp_entities": "sensor.salon,sensor.sypialnia", "timezone": "Europe/Warsaw"}
TZ = ZoneInfo("Europe/Warsaw")


@pytest.fixture(autouse=True)
def p0_states(monkeypatch):
    states = [{"entity_id": RUN, "state": "1"}, {"entity_id": STOP, "state": "6"}]
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: states)


class P0Pump(Pump):
    """Fałszywa pompa z parą P0 (praca, postój) i włączoną krzywą; `log` trzyma kolejność zapisów."""

    def __init__(self, pair=(1.0, 6.0), confirm=True, accept=True):
        super().__init__(curve="on", confirm=confirm, accept=accept)
        self.vals = {RUN: pair[0], STOP: pair[1]}
        self.log = []

    def get_numeric(self, entity):
        return self.vals.get(entity, super().get_numeric(entity))

    def writer(self, domain, service, data):
        self.calls.append((domain, service, data))
        self.log.append((data["entity_id"], data["value"]))
        if self.accept and self.confirm:
            self.vals[data["entity_id"]] = data["value"]
        return self.accept


def _d4b(conn):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('bezwladnosc', ?, ?, '[]', 0)",
                 (ex.DONE, "2026-10-01T10:00:00"))
    conn.commit()


def _p0_start(conn, pump, now=T0, settings=P0_SETTINGS):
    return ex.start(conn, settings, "p0_ab", now, pump.get_state, pump.get_numeric, workday)


def _p0_tick(conn, pump, now, settings=P0_SETTINGS):
    return ex.tick(conn, settings, now, pump.get_numeric, pump.writer, pump.notify)


def test_p0_schedule_is_six_midnight_blocks_ABABAB_and_returns_to_baseline():
    steps = lo.build_schedule("p0_ab", (1.0, 6.0), T0, workday)
    assert [s["at"] for s in steps] == [f"2026-10-{d:02d}T00:00" for d in range(8, 15)]
    assert [(s["value"], s["stop"]) for s in steps] == [(1, 6), (5, 5), (1, 6), (5, 5), (1, 6), (5, 5), (1, 6)]
    assert lo.validate(steps, (1.0, 6.0)) is None
    swapped = lo.build_schedule("p0_ab", (5.0, 5.0), T0, workday)
    assert (swapped[0]["value"], swapped[1]["value"], swapped[-1]["value"]) == (5, 1, 5)
    assert lo.build_schedule("p0_ab", (3.0, 6.0), T0, workday) == []


def test_p0_validate_rejects_other_pairs_and_missing_return():
    bad_pair = [{"at": "x", "value": 1.0, "stop": 5.0}, {"at": "y", "value": 1.0, "stop": 6.0}]
    assert "spoza dozwolonych" in lo.validate(bad_pair, (1.0, 6.0))
    assert "powrotem" in lo.validate([{"at": "x", "value": 5.0, "stop": 5.0}], (1.0, 6.0))


def test_p0_start_blocks_until_d4b_done_curve_on_and_known_pair(conn):
    pump = P0Pump()
    assert "Bezwładność" in _p0_start(conn, pump)["error"]
    _d4b(conn)
    pump.curve = "off"
    assert "włączonej krzywej" in _p0_start(conn, pump)["error"]
    pump.curve = "on"
    pump.vals[RUN] = 3.0
    assert "tylko 1/6 i 5/5" in _p0_start(conn, pump)["error"]
    pump.vals[RUN] = None
    assert "nie mogę odczytać" in _p0_start(conn, pump)["error"]
    pump.vals[RUN] = 1.0
    assert _p0_start(conn, pump)["ok"] and pump.calls == []            # Start sam nic nie zapisuje
    row = _test(conn)
    assert row["kind"] == "p0_ab" and row["baseline"] == 1.0 and len(json.loads(row["schedule"])) == 7


def test_p0_overview_shows_card_with_own_abort_conditions_and_blocks(conn):
    pump = P0Pump()
    data = ex.overview(conn, P0_SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    card = next(k for k in data["kinds"] if k["key"] == "p0_ab")
    assert "Bezwładność" in card["blocked"] and len(card["schedule"]) == 7 and data["p0"] == [1.0, 6.0]
    assert "watchdog" not in " ".join(card["abort_conditions"]) and "45 min" not in " ".join(card["abort_conditions"])


def _run_to_second_block(conn, pump):
    _d4b(conn)
    _p0_start(conn, pump)
    assert _p0_tick(conn, pump, T0)["next"]                              # przed pierwszą północą nic się nie dzieje
    m1 = datetime(2026, 10, 8, 0, 0)
    assert "wrote" not in _p0_tick(conn, pump, m1)                       # blok A = wartość wyjściowa, bez zapisu
    return m1 + timedelta(days=1)


def test_p0_switch_writes_both_entities_in_one_moment_and_waits_for_both_confirmations(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    assert _p0_tick(conn, pump, m2)["wrote"] == 5.0
    assert pump.log == [(RUN, 5.0), (STOP, 5.0)]                          # nigdy postój < 5 min po drodze
    assert {w["ts"] for w in conn.execute("SELECT ts FROM pump_writes")} == {"2026-10-09T00:00:00"}
    assert all(w["confirmed_at"] is None for w in conn.execute("SELECT * FROM pump_writes"))   # żadnego nie superseded
    assert _p0_tick(conn, pump, m2 + timedelta(minutes=1))["waiting"] == "potwierdzenie zapisu"
    assert "next" in _p0_tick(conn, pump, m2 + timedelta(minutes=5))
    assert all(w["confirmed_at"] for w in conn.execute("SELECT * FROM pump_writes"))


def test_p0_write_refuses_foreign_entities_and_values_outside_pairs(conn):
    pump = P0Pump()
    for entity, new in ((RUN, 3.0), (STOP, 4.0), (STOP, 7.0), ("number.dhw_setpoint", 5.0), ("sensor.x_p0_run_time", 5.0)):
        with pytest.raises(ValueError):
            ex._write(conn, P0_SETTINGS, None, 1.0, new, T0, pump.writer, entity=entity)
    assert pump.calls == []
    assert ex._write(conn, P0_SETTINGS, None, 6.0, 5.0, T0, pump.writer, entity=STOP)      # dozwolone: 6 → 5


def test_p0_abort_restores_baseline_pair(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    _p0_tick(conn, pump, m2 + timedelta(minutes=5))
    pump.log.clear()
    assert ex.abort(conn, P0_SETTINGS, m2 + timedelta(minutes=6), writer=pump.writer, notify=pump.notify)["ok"]
    assert pump.log == [(RUN, 1.0), (STOP, 6.0)] and "P0 1/6" in pump.notes[-1]
    assert pump.notes[-1].startswith("Test przerwany") and _test(conn)["status"] == ex.ABORTED


def test_p0_restart_restores_baseline_pair(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    pump.log.clear()
    ex.recover_on_start(conn, P0_SETTINGS, m2 + timedelta(minutes=1), writer=pump.writer, notify=pump.notify)
    assert pump.log == [(RUN, 1.0), (STOP, 6.0)]


def test_p0_manual_change_wins_without_any_write(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    _p0_tick(conn, pump, m2 + timedelta(minutes=5))
    pump.vals[STOP] = 10.0                                                # ktoś zmienia postój ręcznie
    pump.log.clear()
    assert _p0_tick(conn, pump, m2 + timedelta(minutes=10))["reason"] == "ręczna zmiana"
    assert pump.log == [] and "P0" in pump.notes[-1] and "5/10" in pump.notes[-1]


def test_p0_unconfirmed_write_aborts_and_restores_pair(conn):
    pump = P0Pump(confirm=False)
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    pump.confirm = True
    out = _p0_tick(conn, pump, m2 + timedelta(minutes=11))
    assert out["status"] == ex.ABORTED and "nie potwierdziła" in out["reason"]
    assert pump.log[-2:] == [(RUN, 1.0), (STOP, 6.0)]


def test_p0_rejected_second_write_forces_full_restore(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    calls = {"n": 0}
    real = pump.writer

    def flaky(domain, service, data):
        calls["n"] += 1
        real(domain, service, data)
        return calls["n"] != 2                                            # drugi zapis (postój) odrzucony
    out = ex.tick(conn, P0_SETTINGS, m2, pump.get_numeric, flaky, pump.notify)
    assert out["reason"] == "HA odrzuciło zapis"
    assert pump.log[-2:] == [(RUN, 1.0), (STOP, 6.0)]                     # wymuszony powrót obu encji


# --- werdykt ---------------------------------------------------------------------------------------------------
def _fill(conn, spreads, outdoor=None, kwh=None, samples=16, insert_test=True):
    """Telemetria, energia i temp. zewn. dla 6 dób testu (start T0). `spreads` = {etykieta: (rozrzut, średnia)}."""
    steps = lo.build_schedule("p0_ab", (1.0, 6.0), T0, workday)
    if insert_test:
        conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('p0_ab', ?, ?, ?, 1.0)",
                     (ex.RUNNING, "2026-10-07T10:00:00", json.dumps(steps)))
    for step in steps[:-1]:
        label = f"{step['value']:g}/{step['stop']:g}"
        day = datetime.fromisoformat(step["at"])
        spread, avg = spreads[label]
        for i in range(samples):
            ts = int((day + timedelta(minutes=15 * i)).replace(tzinfo=TZ).timestamp())
            for name, value in (("working_mode", 0.0), ("sensor.salon", avg + spread / 2), ("sensor.sypialnia", avg - spread / 2)):
                conn.execute("INSERT OR IGNORE INTO telemetry_keys (name) VALUES (?)", (name,))
                key = conn.execute("SELECT id FROM telemetry_keys WHERE name = ?", (name,)).fetchone()["id"]
                conn.execute("INSERT OR REPLACE INTO telemetry (ts, key_id, value) VALUES (?, ?, ?)", (ts, key, value))
        if kwh:
            conn.execute("INSERT OR REPLACE INTO daily_summary (day, topic, data) VALUES (?, 'energy', ?)",
                         (day.date().isoformat(), json.dumps({"kwh": kwh[label]})))
        if outdoor:
            conn.execute("INSERT INTO cycles (ts, loop, active_profile, write_enabled, outdoor_temp_c) VALUES (?, 'heiko', 'ekonomia', 0, ?)",
                         ((day + timedelta(hours=12)).isoformat(timespec="seconds"), outdoor[label]))
    conn.commit()
    return _test(conn)


NOW_END = datetime(2026, 10, 14, 0, 5)


def test_p0_verdict_5_5_wins_with_enough_gain_and_reports_kwh_and_confidence(conn):
    test = _fill(conn, {"1/6": (1.0, 21.0), "5/5": (0.6, 21.0)}, {"1/6": 8.0, "5/5": 9.0}, {"1/6": 20.0, "5/5": 20.4})
    r = lo._result(conn, test, NOW_END, P0_SETTINGS)
    assert r["verdict"] == "5/5" and r["gain_c"] == 0.4 and r["extra_kwh_day"] == 0.4 and r["confidence"] == "wysoka"
    assert r["variants"]["1/6"]["days"] == 3 and r["variants"]["5/5"]["spread_c"] == 0.6 and r["outdoor_c"] == 8.5


def test_p0_verdict_stays_1_6_below_gain_threshold(conn):
    test = _fill(conn, {"1/6": (1.0, 21.0), "5/5": (0.8, 21.0)})
    assert lo._result(conn, test, NOW_END, P0_SETTINGS)["verdict"] == "1/6"


def test_p0_verdict_threshold_is_inclusive_despite_float_noise(conn):
    test = _fill(conn, {"1/6": (1.2, 21.0), "5/5": (0.9, 21.0)})
    assert lo._result(conn, test, NOW_END, P0_SETTINGS)["verdict"] == "5/5"


def test_p0_verdict_stays_1_6_when_zone_average_drops(conn):
    test = _fill(conn, {"1/6": (1.0, 21.0), "5/5": (0.4, 20.5)})
    assert lo._result(conn, test, NOW_END, P0_SETTINGS)["verdict"] == "1/6"


def test_p0_weather_difference_over_3c_gives_low_confidence(conn):
    test = _fill(conn, {"1/6": (1.0, 21.0), "5/5": (0.5, 21.0)}, {"1/6": 4.0, "5/5": 8.0})
    r = lo._result(conn, test, NOW_END, P0_SETTINGS)
    assert r["verdict"] == "5/5" and r["confidence"] == "niska"


def test_p0_without_enough_standby_samples_has_no_verdict_and_is_not_passed(conn):
    test = _fill(conn, {"1/6": (1.0, 21.0), "5/5": (0.5, 21.0)}, samples=2)
    r = lo._result(conn, test, NOW_END, P0_SETTINGS)
    assert r["verdict"] is None and r["confidence"] is None
    conn.execute("UPDATE tests SET status = ?, result = ? WHERE id = ?", (ex.DONE, json.dumps({**r, "writes": 0, "confirmed": 0}), test["id"]))
    assert lo._passed(conn, "p0_ab") is None


def test_p0_full_run_finishes_with_verdict_notification_and_passed_card(conn):
    pump = P0Pump()
    _d4b(conn)
    _p0_start(conn, pump)
    steps = lo.build_schedule("p0_ab", (1.0, 6.0), T0, workday)
    _fill(conn, {"1/6": (1.0, 21.0), "5/5": (0.5, 21.0)}, insert_test=False)
    now = T0
    for step in steps:
        now = datetime.fromisoformat(step["at"])
        _p0_tick(conn, pump, now)
        _p0_tick(conn, pump, now + timedelta(minutes=2))
        _p0_tick(conn, pump, now + timedelta(minutes=3))
    row = _test(conn)                                                     # wynik liczy tick po zleceniu ostatniego kroku
    assert row["status"] == ex.DONE and json.loads(row["result"])["verdict"] == "5/5"
    assert pump.vals == {RUN: 1.0, STOP: 6.0}                             # ostatni krok = powrót do wartości wyjściowej
    assert "werdykt 5/5" in pump.notes[-1] and "pewność" in pump.notes[-1]
    card = ex.overview(conn, P0_SETTINGS, now, pump.get_state, pump.get_numeric, workday)["kinds"]
    assert next(k for k in card if k["key"] == "p0_ab")["passed"]["verdict"] == "5/5"
    hist = next(h for h in ex.overview(conn, P0_SETTINGS, now, pump.get_state, pump.get_numeric, workday)["history"]
                if h["kind"] == "p0_ab")
    assert hist["expected"] == 1.0 and hist["baseline_stop"] == 6.0


def test_unknown_kind_row_does_not_break_overview(conn):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('przyszly', ?, ?, '[]', 0)",
                 (ex.DONE, "2026-10-01T10:00:00"))
    conn.commit()
    assert ex.overview(conn, P0_SETTINGS, T0, Pump().get_state, Pump().get_numeric, workday)["history"][0]["kind"] == "przyszly"


def test_p0_abort_finishes_test_even_when_p0_entities_are_unresolvable(conn, monkeypatch):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)                                              # pompa na 5/5
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: [])       # HA jeszcze się uruchamia
    out = ex.recover_on_start(conn, P0_SETTINGS, m2 + timedelta(minutes=10), writer=pump.writer, notify=pump.notify)
    assert out["status"] == ex.ABORTED and ex.running_test(conn) is None


# ── H4: zapis slotu 52 po akceptacji propozycji Doradcy ──────────────────────

SLOT52 = "number.heiko_heat_pump_backup_source_start_delay"


@pytest.mark.parametrize("old,new", [(20, 25), (60, 55), (15, 20), (30, 30)])
def test_slot52_write_accepted_within_allowlist_and_logged(conn, old, new):
    pump = Pump()
    assert ex.write_setting(conn, SLOT52, old, new, T0, pump.writer) is True
    assert pump.calls == [("number", "set_value", {"entity_id": SLOT52, "value": new})]
    row = conn.execute("SELECT * FROM pump_writes").fetchone()
    assert (row["entity_id"], row["old"], row["new"], row["ok"], row["test_id"]) == (SLOT52, old, new, 1, None)


@pytest.mark.parametrize("old,new", [(20, 30), (55, 65), (25, 22), (30, 15), (25, 0)])
def test_slot52_write_refused_outside_allowlist(conn, old, new):
    pump = Pump()
    with pytest.raises(ValueError):
        ex.write_setting(conn, SLOT52, old, new, T0, pump.writer)
    assert pump.calls == [] and conn.execute("SELECT COUNT(*) FROM pump_writes").fetchone()[0] == 0


def test_slot52_write_blocked_while_test_runs(conn):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('bezwladnosc', ?, ?, '[]', 0)",
                 (ex.RUNNING, "2026-10-07T09:00:00"))
    conn.commit()
    pump = Pump()
    with pytest.raises(RuntimeError):
        ex.write_setting(conn, SLOT52, 30, 35, T0, pump.writer)
    assert pump.calls == [] and conn.execute("SELECT COUNT(*) FROM pump_writes").fetchone()[0] == 0


def test_slot52_write_does_not_supersede_pending_write(conn):
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES (?, NULL, 'number.x', 0, 1, 1)", (T0.isoformat(timespec="seconds"),))
    conn.commit()
    ex.write_setting(conn, SLOT52, 30, 35, T0, Pump().writer)
    assert conn.execute("SELECT confirmed_at FROM pump_writes ORDER BY id").fetchone()[0] is None


def test_slot52_unconfirmed_write_notifies_in_polish_about_slot_52(conn):
    pump = Pump()
    ex.write_setting(conn, SLOT52, 30, 35, T0, pump.writer)
    out = ex.tick(conn, SETTINGS, T0 + timedelta(minutes=ex.CONFIRM_MIN + 1), lambda e: 30.0, pump.writer, pump.notify)
    assert out is None
    assert conn.execute("SELECT confirmed_at FROM pump_writes").fetchone()[0] == ex.NO_CONFIRMATION
    assert pump.notes == ["Pompa nie potwierdziła zapisu opóźnienia grzałki (slot 52) = 35 — sprawdź ręcznie."]


def test_slot52_write_is_confirmed_from_frame_without_a_test(conn):
    pump = Pump()
    ex.write_setting(conn, SLOT52, 30, 35, T0, pump.writer)
    ex.tick(conn, SETTINGS, T0 + timedelta(minutes=ex.FRAME_DELAY_MIN + 1), lambda e: 35.0, pump.writer, pump.notify)
    assert conn.execute("SELECT confirmed_at FROM pump_writes").fetchone()[0] == "2026-10-07T10:03:00" and pump.notes == []


# ── Szczyt G13 (E3): skok do ±3 tylko z jawnym max_step, blokada Startu testu ──────────────────────────────

def test_write_with_g13_max_step_allows_jump_within_range(conn):
    calls = []
    writer = lambda d, s, data: calls.append(data["value"]) or True
    assert ex.G13_MAX_STEP == 6 and ex.MAX_STEP == 1
    assert ex._write(conn, SETTINGS, None, 1.0, -3.0, T0, writer, max_step=ex.G13_MAX_STEP)
    assert ex._write(conn, SETTINGS, None, -3.0, 3.0, T0, writer, max_step=ex.G13_MAX_STEP)
    assert calls == [-3.0, 3.0]


def test_write_without_max_step_still_limited_to_one_step(conn):
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 1.0, -3.0, T0, lambda *a: True)


def test_write_with_g13_max_step_still_rejects_outside_range(conn):
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 0.0, 5.0, T0, lambda *a: True, max_step=ex.G13_MAX_STEP)
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 0.0, -5.0, T0, lambda *a: True, max_step=ex.G13_MAX_STEP)


def test_write_max_step_rejects_non_shift_entity(conn):
    entity = "number.heiko_heat_pump_circulation_pump_p0_run_time"
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 1.0, 3.0, T0, lambda *a: True, entity=entity, max_step=ex.G13_MAX_STEP)
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 1.0, 3.0, T0, lambda *a: True, entity="number.sensor_other", max_step=ex.G13_MAX_STEP)


def test_write_max_step_does_not_loosen_slot52(conn):
    entity = "number.heiko_heat_pump_backup_source_start_delay"
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 20.0, 60.0, T0, lambda *a: True, entity=entity, max_step=ex.G13_MAX_STEP)


@pytest.mark.parametrize("kind,expected", [("zapis", "nie znam okna Szczytu G13"), ("bezwladnosc", "nie znam okna Szczytu G13"),
                                           ("p0_ab", None)])
def test_plan_g13_blocks_only_curve_tests_without_known_window(kind, expected):
    settings = {**SETTINGS, "g13_peak_enabled": True}
    _, reason = ex._plan(ex.KINDS[kind], settings, T0, 0.0, kind != "zapis", None, workday, (1.0, 6.0), True)
    assert (reason is None) if expected is None else reason.startswith(expected)


def test_plan_g13_no_longer_blocks_before_running_test():
    on = {**SETTINGS, "g13_peak_enabled": True}
    _, reason = ex._plan(ex.KINDS["zapis"], {**on, "heiko_enabled": False}, T0, 0.0, False, None, workday)
    assert reason.startswith("zapis do pompy wyłączony")
    _, reason = ex._plan(ex.KINDS["zapis"], on, T0, 0.0, False, object(), workday)
    assert reason == "inny test jest w toku"


def test_start_refused_when_g13_mode_enabled_without_known_window(conn):
    pump = Pump(shift=0.0, curve="off")
    res = ex.start(conn, {**SETTINGS, "g13_peak_enabled": True}, "zapis", T0, pump.get_state, pump.get_numeric, workday)
    assert res["ok"] is False and "okna Szczytu G13" in res["error"]
    assert ex.running_test(conn) is None
    assert _start(conn, pump)["ok"]                            # bez trybu start działa jak dotąd


# ── Zakres ±3 (pompa przyjmuje tylko −3…+3), zapis G13 bez testu ────────────────────────────────────────

def test_write_rejects_minus4_and_plus4_with_warning(conn, caplog):
    for old, new in ((-3.0, -4.0), (3.0, 4.0)):
        with caplog.at_level("WARNING"), pytest.raises(ValueError):
            ex._write(conn, SETTINGS, None, old, new, T0, lambda *a: True, max_step=ex.G13_MAX_STEP)
    assert sum("Odrzucony zapis" in r.message for r in caplog.records) == 2


def test_write_accepts_minus3_and_plus3(conn):
    calls = []
    writer = lambda d, s, data: calls.append(data["value"]) or True
    assert ex._write(conn, SETTINGS, None, -2.0, -3.0, T0, writer)
    assert ex._write(conn, SETTINGS, None, 2.0, 3.0, T0, writer)
    assert calls == [-3.0, 3.0]


def test_g13_unconfirmed_write_notifies_about_g13_mode(conn):
    pump = Pump()
    ex._write(conn, SETTINGS, None, 0.0, -3.0, T0, pump.writer, max_step=ex.G13_MAX_STEP)
    dbm.set_setting(conn, "g13_peak_state", {"last_write_id": 1})
    ex._confirm_writes(conn, SETTINGS, lambda e: 0.0, T0 + timedelta(minutes=ex.CONFIRM_MIN + 1), pump.notify)
    assert conn.execute("SELECT confirmed_at FROM pump_writes").fetchone()[0] == ex.NO_CONFIRMATION
    assert len(pump.notes) == 1 and "tryb Szczyt G13" in pump.notes[0]
    assert "-3" in pump.notes[0]


def _unconfirmed(conn, entity, old, new, test_id=None):
    """Niepotwierdzony zapis po upływie czasu: zwraca (tytuł, treść) jedynego powiadomienia i id wiersza."""
    row_id = conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES (?, ?, ?, ?, ?, 1)",
                          (T0.isoformat(timespec="seconds"), test_id, entity, old, new)).lastrowid
    notes = []
    ex._confirm_writes(conn, SETTINGS, lambda e: old, T0 + timedelta(minutes=ex.CONFIRM_MIN + 1),
                       lambda s, title, message: notes.append((title, message)) or True)
    assert len(notes) == 1
    return notes[0]


@pytest.mark.parametrize("key,title,mode", [
    ("vacation_state", "Heiko: tryb urlopowy", "tryb urlopowy"),
    ("g13_peak_state", "Heiko: Szczyt G13", "tryb Szczyt G13"),
    (None, "Heiko: zapis do pompy", None),
])
def test_unconfirmed_shift_without_test_names_its_source(conn, key, title, mode):
    for k in ("vacation_state", "g13_peak_state"):
        dbm.set_setting(conn, k, {"last_write_id": 1 if k == key else 99})
    got_title, message = _unconfirmed(conn, SHIFT, 0.0, -2.0)
    assert got_title == title and "przesunięcia -2" in message
    assert (mode in message) if mode else ("tryb" not in message and "tryb" not in got_title)


@pytest.mark.parametrize("kind,entity", [("slot52_ab", "number.heiko_heat_pump_backup_source_start_delay"),
                                         ("cwu_ab", "number.heiko_heat_pump_dhw_setpoint"),
                                         ("zapis", SHIFT)])
def test_unconfirmed_test_restore_is_titled_by_the_test(conn, kind, entity):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES (?, ?, ?, '[]', 0)",
                 (kind, ex.ABORTED, T0.isoformat()))
    test = conn.execute("SELECT * FROM tests").fetchone()
    title, message = _unconfirmed(conn, entity, 1, 30, test_id=test["id"])
    assert title == ex._title(test) and "Doradca" not in title and "urlop" not in title
    assert message.startswith("Pompa nie potwierdziła przywrócenia ") and "number." not in message


def test_write_mode_accepts_only_dhw_and_auto(conn):
    pump = Pump()
    calls = []
    writer = lambda d, s, data: calls.append((d, s, data)) or True     # noqa: E731
    assert ex._write_mode(conn, 4, "dhw", T0, writer)[0] is True
    assert ex._write_mode(conn, 3, "auto", T0, writer)[0] is True
    assert calls == [("heiko_heatpump", "set_mode", {"mode": "dhw"}), ("heiko_heatpump", "set_mode", {"mode": "auto"})]
    for bad in ("heating", "standby", ""):
        with pytest.raises(ValueError):
            ex._write_mode(conn, 4, bad, T0, writer)
    assert len(calls) == 2 and pump.calls == []
    rows = conn.execute("SELECT test_id, entity_id, old, new, ok FROM pump_writes ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [(None, ex.MODE_WRITE_ID, 4, 3, 1), (None, ex.MODE_WRITE_ID, 3, 4, 1)]


def test_write_mode_returns_row_id_and_ok_false(conn):
    ok, row_id = ex._write_mode(conn, 4, "dhw", T0, lambda *a: False)
    assert ok is False
    row = conn.execute("SELECT id, ok FROM pump_writes").fetchone()
    assert (row["id"], row["ok"]) == (row_id, 0)


def test_write_mode_does_not_supersede_foreign_rows(conn):
    pump = Pump()
    ex._write(conn, SETTINGS, None, 0.0, 1.0, T0, pump.writer)         # niepotwierdzony zapis przesunięcia
    ex._write_mode(conn, 4, "dhw", T0 + timedelta(minutes=1), lambda *a: True)
    assert [r[0] for r in conn.execute("SELECT confirmed_at FROM pump_writes ORDER BY id")] == [None, None]


# ── Nastawa CWU (tryb urlopowy S5) ───────────────────────────────────────────────────────────────────

DHW = "number.heiko_heat_pump_dhw_setpoint"


@pytest.mark.parametrize("old,new,ok", [(48, 25, True), (25, 48, True), (48, 16, False), (48, 60, True),
                                        (48, 24, False), (48, 61, False), (48, 20.5, False)])
def test_dhw_setpoint_allowlist(conn, old, new, ok):
    calls = []
    writer = lambda d, s, data: calls.append(data["value"]) or True     # noqa: E731
    if ok:
        assert ex._write(conn, SETTINGS, None, old, new, T0, writer, entity=DHW, supersede=False)
        assert calls == [new]
    else:
        with pytest.raises(ValueError):
            ex._write(conn, SETTINGS, None, old, new, T0, writer, entity=DHW, supersede=False)
        assert calls == []


def test_anti_legionella_setpoint_rejected(conn):
    with pytest.raises(ValueError):
        ex._write(conn, SETTINGS, None, 48, 20, T0, lambda *a: True,
                  entity="number.heiko_heat_pump_anti_legionella_setpoint", supersede=False)


def test_no_supersede_keeps_foreign_pending_write(conn):
    pump = Pump(confirm=False)
    ex._write(conn, SETTINGS, None, 0.0, 1.0, T0, pump.writer, supersede=True)
    ex._write(conn, SETTINGS, None, 48, 25, T0, pump.writer, entity=DHW, supersede=False)
    assert conn.execute("SELECT confirmed_at FROM pump_writes ORDER BY id").fetchall()[0][0] is None


def test_unconfirmed_dhw_write_notifies_about_dhw_not_p0(conn):
    pump = Pump()
    ex._write(conn, SETTINGS, None, 48, 25, T0, pump.writer, entity=DHW, supersede=False)
    ex._confirm_writes(conn, SETTINGS, lambda e: 48.0, T0 + timedelta(minutes=ex.CONFIRM_MIN + 1), pump.notify)
    assert len(pump.notes) == 1 and "CWU" in pump.notes[0] and "25" in pump.notes[0] and "P0" not in pump.notes[0]


def test_plan_blocks_start_when_vacation_active():
    for kind in ("zapis", "bezwladnosc", "p0_ab"):
        _, reason = ex._plan(ex.KINDS[kind], {**SETTINGS, "vacation_enabled": True}, T0, 0.0, kind != "zapis", None,
                             workday, (1.0, 6.0), True)
        assert reason == "wyłącz tryb urlopowy (Opcje), żeby uruchomić test"


def test_start_blocked_in_vacation_and_works_outside_dates(conn):
    pump = Pump(shift=0.0, curve="off")
    res = ex.start(conn, {**SETTINGS, "vacation_enabled": True}, "zapis", T0, pump.get_state, pump.get_numeric, workday)
    assert res["ok"] is False and "urlopowy" in res["error"] and ex.running_test(conn) is None
    outside = {**SETTINGS, "vacation_enabled": True, "vacation_from": "2026-11-01", "vacation_to": "2026-11-02"}
    assert _start(conn, pump, settings=outside)["ok"]


# ── unieważnianie niepotwierdzonych zapisów tylko dla tej samej encji ───────────────────────────────────────

P0_RUN = "number.lazienka_heiko_heat_pump_circulation_pump_p0_run_time"
P0_STOP = "number.lazienka_heiko_heat_pump_circulation_pump_p0_stop_time"


def _pending(conn, entity):
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES (?, NULL, ?, 0, 1, 1)",
                 (T0.isoformat(timespec="seconds"), entity))
    conn.commit()
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _confirmed_at(conn, row_id):
    return conn.execute("SELECT confirmed_at FROM pump_writes WHERE id = ?", (row_id,)).fetchone()[0]


def test_curve_write_supersedes_only_same_entity(conn, monkeypatch):
    p0_row, shift_row = _pending(conn, P0_RUN), _pending(conn, SHIFT)
    ex._write(conn, SETTINGS, None, 0.0, 1.0, T0, Pump().writer)
    assert _confirmed_at(conn, shift_row) == ex.SUPERSEDED                      # ta sama encja
    assert _confirmed_at(conn, p0_row) is None                                  # P0 nietknięte


def test_p0_write_does_not_supersede_curve_shift_row(conn, monkeypatch):
    states = [{"entity_id": P0_RUN, "state": "1"}, {"entity_id": P0_STOP, "state": "6"}]
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: states)
    shift_row, p0_row = _pending(conn, SHIFT), _pending(conn, P0_RUN)
    ex._write_p0(conn, SETTINGS, None, (1.0, 6.0), (5.0, 5.0), T0, Pump().writer)
    assert _confirmed_at(conn, p0_row) == ex.SUPERSEDED
    assert _confirmed_at(conn, shift_row) is None


def test_slot12_unconfirmed_write_notifies_in_polish_about_slot_12(conn):
    slot12 = "number.heiko_heat_pump_max_compressor_run_time_at_min_speed"
    pump = Pump()
    ex.write_setting(conn, slot12, 5, 60, T0, pump.writer)
    out = ex.tick(conn, SETTINGS, T0 + timedelta(minutes=ex.CONFIRM_MIN + 1), lambda e: 5.0, pump.writer, pump.notify)
    assert out is None
    assert conn.execute("SELECT confirmed_at FROM pump_writes").fetchone()[0] == ex.NO_CONFIRMATION
    assert len(pump.notes) == 1 and "slot 12" in pump.notes[0] and "60 min" in pump.notes[0]


# ── H2/1: brak odczytu sterowanej encji > 30 min od pierwszego braku przerywa test z przywróceniem ────────────
def _at(h: int, m: int = 0) -> datetime:
    return datetime(2026, 10, 7, h, m)


def _inertia_on_minus_one(conn, pump):
    """Test „Bezwładność” po potwierdzonym kroku −1 (6:05)."""
    _start(conn, pump, kind="bezwladnosc", now=_at(5))
    _tick(conn, pump, _at(6))
    assert "next" in _tick(conn, pump, _at(6, 5))


def _lose_reading(pump, lost: bool = True):
    pump.get_numeric = (lambda e: None) if lost else (lambda e: pump.shift if e == SHIFT else None)


def test_missing_reading_over_30_min_aborts_restores_and_notifies(conn):
    pump = Pump(curve="on")
    _inertia_on_minus_one(conn, pump)
    _lose_reading(pump)
    assert _tick(conn, pump, _at(6, 10))["waiting"] == "odczyt przesunięcia"
    assert _tick(conn, pump, _at(6, 40))["waiting"] == "odczyt przesunięcia"          # równo 30 min to jeszcze nie „ponad”
    out = _tick(conn, pump, _at(6, 45))
    assert out["status"] == ex.ABORTED and "brak odczytu przesunięcia" in out["reason"]
    assert pump.shift == 0.0 and "Przywracam" in pump.notes[-1]


def test_successful_reading_resets_the_missing_marker(conn):
    pump = Pump(curve="on")
    _inertia_on_minus_one(conn, pump)
    _lose_reading(pump)
    _tick(conn, pump, _at(6, 10))
    _lose_reading(pump, False)
    assert "next" in _tick(conn, pump, _at(6, 20))
    _lose_reading(pump)
    _tick(conn, pump, _at(6, 30))
    assert _tick(conn, pump, _at(6, 55))["status"] == ex.RUNNING                      # liczone od 6:30, nie od 6:10
    assert _tick(conn, pump, _at(7, 5))["status"] == ex.ABORTED


def test_missing_marker_does_not_leak_into_next_test(conn):
    pump = Pump(curve="on")
    _inertia_on_minus_one(conn, pump)
    _lose_reading(pump)
    _tick(conn, pump, _at(6, 10))
    ex.abort(conn, SETTINGS, _at(6, 11), writer=pump.writer, notify=pump.notify)
    assert dbm.get_setting(conn, ex.READ_LOST_KEY) is None


def test_missing_reading_does_not_abort_test_waiting_only_for_nightly_log(conn):
    from heiko_predictive_control.testkit import defs
    defn = {"key": "nocny_test", "title": "Nocny", "design": "single", "days": {"filter": "all", "count": 1},
            "arms": {"A": {"writes": [{"param": "curve_shift", "value": "base~1", "from": "+0m", "to": "+10m"}]}},
            "measures": [{"name": "floor_cost", "window": "00:00→00:00"}],
            "verdict": {"primary": "floor_cost", "better": "lower"}}
    assert defs.create(conn, defn, T0)[0]
    pump = Pump()
    assert _start(conn, pump, kind="nocny_test")["ok"]
    for m in (0, 5, 10, 15):
        _tick(conn, pump, T0 + timedelta(minutes=m))
    pump.get_numeric = lambda e: None
    for m in (20, 60, 120):
        assert _tick(conn, pump, T0 + timedelta(minutes=m))["waiting"] == "zapis cykli CWU"
    assert _test(conn)["status"] == ex.RUNNING
    # H2/7: restart w tym oknie, także po długiej przerwie, wznawia jak dotąd — bez nowych reguł i powiadomienia
    notes = len(pump.notes)
    assert _restart(conn, pump, T0 + timedelta(minutes=300)) is None
    assert dbm.get_setting(conn, ex.RESUME_KEY) is None
    assert _tick(conn, pump, T0 + timedelta(minutes=301))["waiting"] == "zapis cykli CWU"
    assert len(pump.notes) == notes and dbm.get_setting(conn, ex.GAPS_KEY) is None
    ex.note_boot(conn, T0 + timedelta(minutes=600))                   # `recover_on_start` pominięty
    assert _tick(conn, pump, T0 + timedelta(minutes=601))["waiting"] == "zapis cykli CWU"
    assert dbm.get_setting(conn, ex.RESUME_KEY) is None and dbm.get_setting(conn, ex.GAPS_KEY) is None
    assert len(pump.notes) == notes


# ── H2/2: nieudane przywrócenie ponawiane w kolejnych tickach (limit 60 min) ──────────────────────────────────
def _abort_with_rejected_restore(conn, pump):
    """Test przerwany o 6:10, HA odrzuca zapis powrotu — pompa zostaje na −1."""
    _inertia_on_minus_one(conn, pump)
    pump.accept = False
    assert ex.abort(conn, SETTINGS, _at(6, 10), writer=pump.writer, notify=pump.notify)["status"] == ex.ABORTED
    assert pump.shift == -1.0 and "NIE udało się" in pump.notes[-1]
    pump.accept = True
    pump.calls.clear()


def _blocked(conn, pump, now) -> str | None:
    cards = ex.overview(conn, SETTINGS, now, pump.get_state, pump.get_numeric, workday)["kinds"]
    return next(k for k in cards if k["key"] == "bezwladnosc")["blocked"]


def test_rejected_restore_is_retried_until_confirmed(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    assert "przywrócenie" in _blocked(conn, pump, _at(6, 11))
    assert "przywrócenie" in _start(conn, pump, kind="bezwladnosc", now=_at(6, 11))["error"]
    _tick(conn, pump, _at(6, 15))
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]
    _tick(conn, pump, _at(6, 16))                                      # optymistyczny stan to jeszcze nie potwierdzenie
    assert "przywrócenie" in _blocked(conn, pump, _at(6, 16))
    _tick(conn, pump, _at(6, 20))
    assert len(pump.calls) == 1 and _blocked(conn, pump, _at(6, 20)) is None


def test_restore_retried_after_restart_with_empty_ha_state_list(conn, monkeypatch):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    _p0_tick(conn, pump, m2 + timedelta(minutes=5))                    # potwierdzone 5/5, brak niepotwierdzonych
    states = ex.ha_client.get_all_states()
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: [])
    ex.recover_on_start(conn, P0_SETTINGS, m2 + timedelta(minutes=10), writer=pump.writer, notify=pump.notify)
    pump.log.clear()
    _p0_tick(conn, pump, m2 + timedelta(minutes=15))                   # encji nadal brak — czekamy
    assert pump.log == []
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: states)
    _p0_tick(conn, pump, m2 + timedelta(minutes=20))
    assert pump.log == [(RUN, 1.0), (STOP, 6.0)]
    _p0_tick(conn, pump, m2 + timedelta(minutes=25))
    _p0_tick(conn, pump, m2 + timedelta(minutes=30))
    assert len(pump.log) == 2 and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_partially_accepted_p0_restore_retries_only_the_missing_entity(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    _p0_tick(conn, pump, m2 + timedelta(minutes=5))
    real = pump.writer

    def stop_rejected(domain, service, data):
        if data["entity_id"] == STOP:
            return False
        return real(domain, service, data)
    ex.abort(conn, P0_SETTINGS, m2 + timedelta(minutes=6), writer=stop_rejected, notify=pump.notify)
    pump.log.clear()
    _p0_tick(conn, pump, m2 + timedelta(minutes=10))
    assert pump.log == [(STOP, 6.0)]


def test_pending_restore_cleared_without_write_when_value_is_already_baseline(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    pump.shift = 0.0
    _tick(conn, pump, _at(6, 15))
    assert pump.calls == [] and _blocked(conn, pump, _at(6, 15)) is None


def test_pending_restore_never_overwrites_manual_change(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    pump.shift = 2.0
    _tick(conn, pump, _at(6, 15))
    assert pump.calls == [] and pump.shift == 2.0 and "nie nadpisuję" in pump.notes[-1]
    notes = len(pump.notes)
    pump.shift = -1.0
    _tick(conn, pump, _at(6, 20))
    assert pump.calls == [] and len(pump.notes) == notes and _blocked(conn, pump, _at(6, 20)) is None


def test_pending_restore_gives_up_after_60_min(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    _lose_reading(pump)
    notes = len(pump.notes)
    _tick(conn, pump, _at(7, 10))                                      # równo 60 min — jeszcze czekamy
    assert len(pump.notes) == notes and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)
    _tick(conn, pump, _at(7, 15))
    assert len(pump.notes) == notes + 1 and "sprawdź pompę" in pump.notes[-1]
    _lose_reading(pump, False)
    _tick(conn, pump, _at(7, 20))
    assert pump.calls == [] and len(pump.notes) == notes + 1
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


@pytest.mark.parametrize("written,notified", [(-1.0, True), (0.0, False)])
def test_pending_restore_dropped_after_foreign_write_to_the_entity(conn, written, notified):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    # G13/urlop (`_write` bez testu): także wartość równa tej, której oczekiwał test (−1), nie jest już „nasza”
    ex._write(conn, SETTINGS, None, pump.shift, written, _at(6, 12), pump.writer, max_step=ex.G13_MAX_STEP)
    pump.calls.clear()
    notes = len(pump.notes)
    for m in (15, 30):
        _tick(conn, pump, _at(6, m))
    assert pump.calls == [] and pump.shift == written
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None
    assert len(pump.notes) == notes + notified
    if notified:
        assert "nie nadpisuję" in pump.notes[-1]


def test_pending_restore_survives_writes_to_other_entities(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    ex._write_mode(conn, 4, "dhw", _at(6, 12), lambda *a: True)        # ogon pisze tryb, nie przesunięcie
    ex.write_setting(conn, SLOT52, 30, 35, _at(6, 12), lambda *a: True)
    _tick(conn, pump, _at(6, 15))
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]


@pytest.mark.parametrize("target", ["curve", "p0", "dhw"])
def test_abort_conditions_mention_missing_reading(target):
    conditions = ex.P0_ABORT_CONDITIONS if target == "p0" else ex._abort_conditions(target)
    assert "brak odczytu nastawy dłużej niż 30 min — powrót i powiadomienie" in conditions


# ── H2/5a': miary energii bez licznika energii pompy ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("measure", ["kwh_day", "kwh_hdd"])
def test_start_blocked_for_energy_measure_without_pump_energy_entity(conn, measure):
    from heiko_predictive_control.testkit import defs
    defn = {"key": "energia_test", "title": "Energia", "design": "single", "days": {"filter": "all", "count": 1},
            "arms": {"A": {"writes": [{"param": "curve_shift", "value": "base~1", "from": "+0m", "to": "+10m"}]}},
            "measures": [measure], "verdict": {"primary": measure, "better": "lower"}}
    assert defs.create(conn, defn, T0)[0]
    res = _start(conn, Pump(), kind="energia_test", settings={**SETTINGS, "pump_energy_entity": ""})
    assert res["ok"] is False and "licznik" in res["error"] and "pump_energy_entity" in res["error"]
    assert _start(conn, Pump(), kind="energia_test")["ok"]


# ── H2/7: wznawianie testu z zapisami po restarcie add-onu ───────────────────────────────────────────────────────
def _restart(conn, pump, boot, settings=SETTINGS):
    """Start add-onu jak w `main`: `note_boot` przed schedulerem, chwilę później `recover_on_start`."""
    ex.note_boot(conn, boot)
    return ex.recover_on_start(conn, settings, boot + timedelta(seconds=15), pump.writer, pump.notify, pump.get_numeric)


def _resumable(conn) -> Pump:
    """Test „Bezwładność” na −1; ostatni tick (znacznik działania) o 6:05."""
    pump = Pump(curve="on")
    _inertia_on_minus_one(conn, pump)
    pump.calls.clear()
    return pump


def _next_steps(conn, *steps):
    """Podmienia kroki po pierwszym (wykonanym): `(godzina, minuta, wartość)`."""
    first = json.loads(_test(conn)["schedule"])[0]
    rest = [{"at": _at(h, m).isoformat(timespec="minutes"), "value": v} for h, m, v in steps]
    conn.execute("UPDATE tests SET schedule = ?", (json.dumps([first, *rest]),))
    conn.commit()


def _next_steps_from_start(conn, *steps):
    """Podmienia cały harmonogram: `(godzina, minuta, wartość)`."""
    rows = [{"at": _at(h, m).isoformat(timespec="minutes"), "value": v} for h, m, v in steps]
    conn.execute("UPDATE tests SET schedule = ?", (json.dumps(rows),))
    conn.commit()


def _resume_notes(pump) -> list:
    return [n for n in pump.notes if "wznowiony" in n]


def test_tick_marks_writing_test_alive_and_every_end_clears_markers(conn):
    pump = _resumable(conn)
    assert dbm.get_setting(conn, ex.ALIVE_KEY) == {"test_id": 1, "at": "2026-10-07T06:05:00"}
    ex.note_boot(conn, _at(6, 10))
    assert dbm.get_setting(conn, ex.RESUME_KEY) == {"test_id": 1, "from": "2026-10-07T06:05:00",
                                                    "boot": "2026-10-07T06:10:00"}
    ex.abort(conn, SETTINGS, _at(6, 11), writer=pump.writer, notify=pump.notify)
    assert dbm.get_setting(conn, ex.ALIVE_KEY) is None and dbm.get_setting(conn, ex.RESUME_KEY) is None


def test_resume_when_reading_equals_expected_with_one_notification(conn):
    pump = _resumable(conn)
    assert _restart(conn, pump, _at(6, 20)) is None
    assert "next" in _tick(conn, pump, _at(6, 21))
    _tick(conn, pump, _at(6, 26))
    assert pump.calls == [] and _test(conn)["status"] == ex.RUNNING
    assert _resume_notes(pump) == ["Add-on zrestartowany, test wznowiony (przerwa 15 min)"]
    assert dbm.get_setting(conn, ex.RESUME_KEY) is None
    assert dbm.get_setting(conn, ex.GAPS_KEY) == {"test_id": 1,
                                                  "gaps": [["2026-10-07T06:05:00", "2026-10-07T06:20:00"]]}


def test_gap_of_exactly_30_min_resumes(conn):
    pump = _resumable(conn)
    assert _restart(conn, pump, _at(6, 35)) is None and _test(conn)["status"] == ex.RUNNING


@pytest.mark.parametrize("boot,minutes", [((6, 36), 31), ((5, 55), -10)])
def test_long_or_negative_gap_aborts_and_restores(conn, boot, minutes):
    pump = _resumable(conn)
    out = _restart(conn, pump, _at(*boot))
    assert out["status"] == ex.ABORTED and out["reason"] == f"restart add-onu (przerwa {minutes} min)"
    assert pump.shift == 0.0 and dbm.get_setting(conn, ex.RESUME_KEY) is None


def test_marker_of_another_test_does_not_resume(conn):
    pump = _resumable(conn)
    dbm.set_setting(conn, ex.ALIVE_KEY, {"test_id": 99, "at": "2026-10-07T06:05:00"})
    out = _restart(conn, pump, _at(6, 10))
    assert out["reason"] == "restart add-onu" and pump.shift == 0.0


def test_double_restart_keeps_the_first_gap_start(conn):
    pump = _resumable(conn)
    _restart(conn, pump, _at(6, 15))
    dbm.set_setting(conn, ex.ALIVE_KEY, {"test_id": 1, "at": "2026-10-07T06:16:00"})   # tick czekający na odczyt
    assert _restart(conn, pump, _at(6, 25)) is None
    _tick(conn, pump, _at(6, 26))
    assert _resume_notes(pump) == ["Add-on zrestartowany, test wznowiony (przerwa 20 min)"]
    assert dbm.get_setting(conn, ex.GAPS_KEY)["gaps"] == [["2026-10-07T06:05:00", "2026-10-07T06:25:00"]]


def test_double_restart_over_30_min_in_total_aborts(conn):
    pump = _resumable(conn)
    assert _restart(conn, pump, _at(6, 15)) is None
    out = _restart(conn, pump, _at(6, 50))
    assert out["reason"] == "restart add-onu (przerwa 45 min)" and pump.shift == 0.0


def test_two_restarts_with_a_resume_between_collect_both_gaps(conn):
    pump = _resumable(conn)
    _restart(conn, pump, _at(6, 10))
    _tick(conn, pump, _at(6, 11))
    _restart(conn, pump, _at(6, 20))
    _tick(conn, pump, _at(6, 21))
    assert dbm.get_setting(conn, ex.GAPS_KEY)["gaps"] == [["2026-10-07T06:05:00", "2026-10-07T06:10:00"],
                                                          ["2026-10-07T06:11:00", "2026-10-07T06:20:00"]]


def test_resume_waits_without_reading_then_aborts_after_30_min(conn):
    pump = _resumable(conn)
    _lose_reading(pump)
    _restart(conn, pump, _at(6, 10))
    assert _tick(conn, pump, _at(6, 11))["waiting"] == "odczyt przesunięcia"
    assert _tick(conn, pump, _at(6, 41))["waiting"] == "odczyt przesunięcia"
    assert pump.calls == [] and _resume_notes(pump) == []
    out = _tick(conn, pump, _at(6, 42))
    assert out["status"] == ex.ABORTED and "brak odczytu" in out["reason"]
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]


def _unconfirmed_before_restart(conn, confirm: bool) -> Pump:
    pump = Pump(curve="on", confirm=confirm)
    _start(conn, pump, kind="bezwladnosc", now=_at(5))
    _tick(conn, pump, _at(6))
    _restart(conn, pump, _at(6, 1))
    return pump


def test_resume_confirms_write_from_before_the_gap(conn):
    pump = _unconfirmed_before_restart(conn, confirm=True)
    assert "next" in _tick(conn, pump, _at(6, 3))
    assert len(_resume_notes(pump)) == 1 and len(pump.calls) == 1


def test_resume_aborts_when_write_from_before_the_gap_stays_unconfirmed(conn):
    pump = _unconfirmed_before_restart(conn, confirm=False)
    assert _tick(conn, pump, _at(6, 3))["waiting"] == "potwierdzenie zapisu"
    assert _resume_notes(pump) == []
    out = _tick(conn, pump, _at(6, 11))
    assert out["status"] == ex.ABORTED and "nie potwierdziła" in out["reason"]


def test_resume_executes_the_single_missed_step_at_once(conn):
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0), (12, 0, -1.0), (15, 0, 0.0))
    _restart(conn, pump, _at(6, 25))
    assert _tick(conn, pump, _at(6, 26))["wrote"] == 0.0
    assert pump.shift == 0.0 and len(_resume_notes(pump)) == 1


def test_resume_aborts_when_two_steps_were_missed(conn):
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0), (6, 15, -1.0), (12, 0, 0.0))
    _restart(conn, pump, _at(6, 25))
    out = _tick(conn, pump, _at(6, 26))
    assert out["status"] == ex.ABORTED and "przepadłe kroki harmonogramu (2)" in out["reason"]
    assert pump.shift == 0.0 and _resume_notes(pump) == []


def test_resume_never_overwrites_manual_change_even_with_missed_steps(conn):
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0), (6, 15, -1.0), (12, 0, 0.0))
    pump.shift = 2.0
    _restart(conn, pump, _at(6, 25))
    assert _tick(conn, pump, _at(6, 26))["reason"] == "ręczna zmiana"
    assert pump.calls == [] and pump.shift == 2.0 and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def _uncounted_write(conn) -> Pump:
    """Crash między zapisem −1 a licznikiem kroku."""
    pump = _resumable(conn)
    conn.execute("UPDATE tests SET step = 0")
    conn.commit()
    _restart(conn, pump, _at(6, 10))
    return pump


def test_resume_aborts_and_restores_write_without_counted_step(conn):
    pump = _uncounted_write(conn)
    out = _tick(conn, pump, _at(6, 11))
    assert out["status"] == ex.ABORTED and "restart" in out["reason"]
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]


def test_restore_of_uncounted_write_is_retried(conn):
    pump = _uncounted_write(conn)
    pump.accept = False
    _tick(conn, pump, _at(6, 11))
    pump.accept = True
    _tick(conn, pump, _at(6, 15))
    assert pump.shift == 0.0 and "nie nadpisuję" not in " ".join(pump.notes)


def test_rejected_write_left_by_crash_does_not_block_resume_forever(conn):
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0), (12, 0, -1.0), (15, 0, 0.0))
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES ('2026-10-07T06:10:00', 1, ?, -1, 0, 0)",
                 (SHIFT,))
    conn.commit()
    _restart(conn, pump, _at(6, 15))
    assert _tick(conn, pump, _at(6, 16))["wrote"] == 0.0 and pump.shift == 0.0


def _p0_on_5_5(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2)
    _p0_tick(conn, pump, m2 + timedelta(minutes=5))
    pump.log.clear()
    return pump, m2


def test_p0_resume_keeps_the_pair(conn):
    pump, m2 = _p0_on_5_5(conn)
    assert _restart(conn, pump, m2 + timedelta(minutes=15), P0_SETTINGS) is None
    assert "next" in _p0_tick(conn, pump, m2 + timedelta(minutes=16))
    assert pump.log == [] and len(_resume_notes(pump)) == 1


def test_p0_crash_between_the_two_writes_restores_the_pair(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    _p0_tick(conn, pump, m2 - timedelta(minutes=5))                    # znacznik tuż przed krokiem
    ex._write(conn, P0_SETTINGS, _test(conn)["id"], 1.0, 5.0, m2, pump.writer, entity=RUN, supersede=False)   # postój nie zdążył
    pump.log.clear()
    _restart(conn, pump, m2 + timedelta(minutes=3), P0_SETTINGS)
    out = _p0_tick(conn, pump, m2 + timedelta(minutes=4))
    assert out["status"] == ex.ABORTED and pump.vals == {RUN: 1.0, STOP: 6.0}


# ── H2/7 D: przywrócenie na niedostępną encję ─────────────────────────────────────────────────────────────────
def _abort_on_unavailable_entity(conn) -> Pump:
    """Przerwanie o 6:10: HA przyjmuje zapis powrotu, ale encja jest niedostępna i nic się nie zmienia."""
    pump = _resumable(conn)
    _lose_reading(pump)
    pump.confirm = False
    ex.abort(conn, SETTINGS, _at(6, 10), writer=pump.writer, notify=pump.notify)
    pump.confirm = True
    pump.calls.clear()
    return pump


def test_accepted_restore_on_unavailable_entity_is_retried_when_it_returns(conn):
    pump = _abort_on_unavailable_entity(conn)
    for m in (15, 25):
        _tick(conn, pump, _at(6, m))
    assert pump.calls == [] and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)
    assert "przywrócenie" in _blocked(conn, pump, _at(6, 25))
    _lose_reading(pump, False)
    _tick(conn, pump, _at(6, 30))
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})] and pump.shift == 0.0
    _tick(conn, pump, _at(6, 35))
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_accepted_restore_without_confirmation_gives_up_after_60_min(conn):
    pump = _abort_on_unavailable_entity(conn)
    _tick(conn, pump, _at(7, 15))
    assert "sprawdź pompę" in pump.notes[-1] and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None
    assert pump.calls == []


def test_confirmed_restore_leaves_later_manual_change(conn):
    pump = _resumable(conn)
    ex.abort(conn, SETTINGS, _at(6, 10), writer=pump.writer, notify=pump.notify)
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)
    pump.calls.clear()
    _tick(conn, pump, _at(6, 15))
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None
    notes = len(pump.notes)
    pump.shift = -1.0
    _tick(conn, pump, _at(6, 20))
    assert pump.calls == [] and len(pump.notes) == notes


def test_confirmed_restore_is_not_compared_again(conn):
    pump = _resumable(conn)
    ex.abort(conn, SETTINGS, _at(6, 10), writer=pump.writer, notify=pump.notify)
    conn.execute("UPDATE pump_writes SET confirmed_at = '2026-10-07T06:13:00' WHERE confirmed_at IS NULL")
    conn.commit()
    pump.calls.clear()
    pump.shift = -1.0                                   # zmiana ręczna na wartość, której używał test
    notes = len(pump.notes)
    _tick(conn, pump, _at(6, 15))
    assert pump.calls == [] and len(pump.notes) == notes
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


# ── H2/7: limit przerwy także w `tick`, gdy job `recover_on_start` został pominięty ───────────────────────────
@pytest.mark.parametrize("boot,minutes", [((6, 36), 31), ((5, 55), -10)])
def test_tick_without_recover_aborts_after_long_or_negative_gap(conn, boot, minutes):
    pump = _resumable(conn)
    ex.note_boot(conn, _at(*boot))
    out = _tick(conn, pump, _at(6, 40))
    assert out["status"] == ex.ABORTED and out["reason"] == f"restart add-onu (przerwa {minutes} min)"
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})] and _resume_notes(pump) == []


def test_tick_without_recover_resumes_after_30_min_gap(conn):
    pump = _resumable(conn)
    ex.note_boot(conn, _at(6, 35))
    assert "next" in _tick(conn, pump, _at(6, 36))
    assert pump.calls == [] and len(_resume_notes(pump)) == 1


def test_tick_without_recover_counts_double_restart_from_the_first_gap_start(conn):
    pump = _resumable(conn)
    ex.note_boot(conn, _at(6, 20))
    ex.note_boot(conn, _at(6, 50))
    assert _tick(conn, pump, _at(6, 51))["reason"] == "restart add-onu (przerwa 45 min)"
    assert pump.shift == 0.0


def test_tick_after_long_gap_never_overwrites_manual_change(conn):
    pump = _resumable(conn)
    pump.shift = 2.0
    ex.note_boot(conn, _at(7))
    assert _tick(conn, pump, _at(7, 1))["reason"] == "ręczna zmiana"
    assert pump.calls == [] and pump.shift == 2.0 and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_tick_after_long_gap_without_reading_restores_at_once(conn):
    pump = _resumable(conn)
    _lose_reading(pump)
    ex.note_boot(conn, _at(7))
    assert _tick(conn, pump, _at(7, 1))["reason"] == "restart add-onu (przerwa 55 min)"
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)


def test_tick_after_long_gap_restores_write_without_counted_step(conn):
    pump = _resumable(conn)
    conn.execute("UPDATE tests SET step = 0")
    conn.commit()
    ex.note_boot(conn, _at(7))
    assert _tick(conn, pump, _at(7, 1))["reason"] == "restart add-onu (przerwa 55 min)"
    assert pump.shift == 0.0


def test_tick_after_long_gap_reports_restart_for_unconfirmed_write(conn):
    pump = Pump(curve="on", confirm=False)
    _start(conn, pump, kind="bezwladnosc", now=_at(5))
    _tick(conn, pump, _at(6))
    ex.note_boot(conn, _at(7))
    assert _tick(conn, pump, _at(7, 1))["reason"] == "restart add-onu (przerwa 60 min)"
    assert pump.calls[-1][2]["value"] == 0.0


@pytest.mark.parametrize("conditions", [ex.ABORT_CONDITIONS, ex.P0_ABORT_CONDITIONS, ex._abort_conditions("dhw")])
def test_abort_conditions_describe_restart_truthfully(conditions):
    text = [c for c in conditions if "restart" in c]
    assert text == ["restart add-onu z przerwą ponad 30 min albo z przepadłymi ≥ 2 krokami harmonogramu — powrót do "
                    "wartości wyjściowej"]


def _return_write_not_applied(conn) -> Pump:
    """Zapis powrotny −1 → 0 (krok zaliczony) nie wszedł do pompy przed restartem."""
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0), (12, 0, -1.0), (15, 0, 0.0))
    pump.confirm = False
    _tick(conn, pump, _at(6, 10))
    pump.confirm = True
    pump.calls.clear()
    ex.note_boot(conn, _at(7))
    return pump


def test_tick_after_long_gap_restores_value_left_by_own_unapplied_write(conn):
    pump = _return_write_not_applied(conn)
    assert _tick(conn, pump, _at(7, 1))["reason"] == "restart add-onu (przerwa 50 min)"
    assert pump.shift == 0.0


def test_tick_after_long_gap_keeps_foreign_value_despite_unconfirmed_write(conn):
    pump = _return_write_not_applied(conn)
    pump.shift = 2.0
    assert _tick(conn, pump, _at(7, 1))["reason"] == "ręczna zmiana"
    assert pump.calls == [] and pump.shift == 2.0


# ── H2/7: zapis przyjęty, ale niezaliczony (crash przed licznikiem kroku) — przerwanie bez odczytu z pompy ─────
def _uncount_step(conn):
    conn.execute("UPDATE tests SET step = step - 1 WHERE status = ?", (ex.RUNNING,))
    conn.commit()


@pytest.mark.parametrize("boot", [(7, 0), None])                      # długa przerwa / brak znacznika
def test_recover_restores_uncounted_first_step(conn, boot):
    pump = _resumable(conn)
    _uncount_step(conn)
    if boot:
        ex.note_boot(conn, _at(*boot))
    out = ex.recover_on_start(conn, SETTINGS, _at(7, 1), pump.writer, pump.notify)
    assert out["status"] == ex.ABORTED and pump.shift == 0.0
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]
    assert "Przywracam" in pump.notes[-1] and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)


@pytest.mark.parametrize("boot", [timedelta(minutes=50), None])
def test_recover_restores_uncounted_p0_step(conn, boot):
    pump, m2 = _p0_on_5_5(conn)
    _uncount_step(conn)
    if boot:
        ex.note_boot(conn, m2 + boot)
    ex.recover_on_start(conn, P0_SETTINGS, m2 + timedelta(minutes=51), writer=pump.writer, notify=pump.notify)
    assert pump.vals == {RUN: 1.0, STOP: 6.0} and "Przywracam" in pump.notes[-1]


def test_recover_restores_p0_pair_after_partly_rejected_write(conn):
    pump = P0Pump()
    m2 = _run_to_second_block(conn, pump)
    test_id = _test(conn)["id"]
    ex._write(conn, P0_SETTINGS, test_id, 1.0, 5.0, m2, pump.writer, entity=RUN, supersede=False)
    ex._write(conn, P0_SETTINGS, test_id, 6.0, 5.0, m2, lambda *a: False, entity=STOP, supersede=False)
    ex.recover_on_start(conn, P0_SETTINGS, m2 + timedelta(minutes=50), writer=pump.writer, notify=pump.notify)
    assert pump.vals == {RUN: 1.0, STOP: 6.0} and "Przywracam" in pump.notes[-1]


@pytest.mark.parametrize("ticked", [False, True])                     # przed pierwszym krokiem / po kroku powrotnym
def test_recover_without_uncounted_write_leaves_manual_change_at_baseline(conn, ticked):
    pump = Pump(curve="on")
    _start(conn, pump, kind="bezwladnosc", now=_at(5))
    if ticked:
        _next_steps_from_start(conn, (6, 0, -1.0), (6, 5, 0.0), (12, 0, -1.0), (15, 0, 0.0))
        for at in (_at(6), _at(6, 5), _at(6, 8)):
            _tick(conn, pump, at)
    pump.calls.clear()
    pump.shift = 2.0
    out = ex.recover_on_start(conn, SETTINGS, _at(8), pump.writer, pump.notify)
    assert out["status"] == ex.ABORTED and pump.calls == [] and pump.shift == 2.0


def _uncounted_return_step_not_applied(conn) -> Pump:
    """Zapis powrotny −1 → 0 przyjęty, niezaliczony i niewykonany przez pompę (encja niedostępna)."""
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0), (12, 0, -1.0), (15, 0, 0.0))
    pump.confirm = False
    _tick(conn, pump, _at(6, 10))
    _uncount_step(conn)
    pump.calls.clear()
    return pump


def test_restore_after_uncounted_return_step_is_retried_until_applied(conn):
    pump = _uncounted_return_step_not_applied(conn)
    ex.recover_on_start(conn, SETTINGS, _at(7), pump.writer, pump.notify)   # nadal nie wchodzi
    pump.confirm = True
    _tick(conn, pump, _at(7, 15))
    assert pump.shift == 0.0 and "nie nadpisuję" not in " ".join(pump.notes)


def test_p0_restore_after_partly_uncounted_return_step_is_retried(conn):
    pump, m2 = _p0_on_5_5(conn)
    m3 = m2 + timedelta(days=1)
    ex._write(conn, P0_SETTINGS, _test(conn)["id"], 5.0, 1.0, m3, pump.writer, entity=RUN, supersede=False)
    ex.recover_on_start(conn, P0_SETTINGS, m3 + timedelta(minutes=50), writer=lambda *a: False, notify=pump.notify)
    _p0_tick(conn, pump, m3 + timedelta(minutes=65))
    assert pump.vals == {RUN: 1.0, STOP: 6.0} and "nie nadpisuję" not in " ".join(pump.notes)


def test_lost_reading_after_restart_restores_uncounted_first_step(conn):
    pump = _resumable(conn)
    _uncount_step(conn)
    _restart(conn, pump, _at(6, 10))
    conn.execute("UPDATE pump_writes SET confirmed_at = '2026-10-07T06:05:00'")
    conn.commit()
    _lose_reading(pump)
    _tick(conn, pump, _at(6, 11))
    assert _tick(conn, pump, _at(6, 45))["status"] == ex.ABORTED
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]


# ── Poprawki z przeglądów H2 (F1–F9) ─────────────────────────────────────────────────────────────────────────
DISABLED = {**SETTINGS, "heiko_enabled": False}


def test_resume_with_control_disabled_aborts_and_restores(conn):
    pump = _resumable(conn)
    _restart(conn, pump, _at(6, 8), DISABLED)
    out = _tick(conn, pump, _at(6, 10), DISABLED)
    assert out == {"ok": True, "status": ex.ABORTED, "reason": "restart add-onu przy wyłączonym sterowaniu"}
    assert pump.shift == 0.0 and _resume_notes(pump) == []


def test_resume_with_control_disabled_never_overwrites_manual_change(conn):
    pump = _resumable(conn)
    pump.shift = 2.0
    _restart(conn, pump, _at(6, 8), DISABLED)
    assert _tick(conn, pump, _at(6, 10), DISABLED)["reason"] == "ręczna zmiana"
    assert pump.calls == [] and pump.shift == 2.0


def test_disabling_control_without_restart_does_not_abort(conn):
    pump = _resumable(conn)
    assert _tick(conn, pump, _at(6, 10), DISABLED)["status"] == ex.RUNNING


DHW = "number.heiko_heat_pump_dhw_setpoint"


def test_retry_restores_value_left_by_earlier_unapplied_write(conn, monkeypatch):
    """CWU: wyjściowa 47, 47→45 weszło, 45→50 nie, powrót 50→47 też nie — pompa ma 45, to nadal wartość testu."""
    with open(os.path.join(os.path.dirname(__file__), "dhw_setpoint_ab.json"), encoding="utf-8") as f:
        defn = json.load(f)
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: [{"entity_id": DHW, "state": "1"}])
    schedule = [{"at": _at(h).isoformat(timespec="minutes"), "value": v} for h, v in ((4, 45.0), (5, 50.0), (12, 47.0))]
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline, step, def_key, def_json) "
                 "VALUES (?, ?, ?, ?, 47, 2, ?, ?)",
                 (defn["key"], ex.RUNNING, _at(3).isoformat(), json.dumps(schedule), defn["key"], json.dumps(defn)))
    for hour, old, new, confirmed in ((4, 47, 45, _at(4, 5).isoformat()), (5, 45, 50, ex.NO_CONFIRMATION)):
        conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok, confirmed_at) VALUES (?, 1, ?, ?, ?, 1, ?)",
                     (_at(hour).isoformat(), DHW, old, new, confirmed))
    conn.commit()
    writes = []

    def writer(domain, service, data):
        writes.append(data["value"])
        return True

    def tick(now):
        ex.tick(conn, SETTINGS, now, lambda e: 45.0 if e == DHW else None, writer, lambda *a: True)

    ex.abort(conn, SETTINGS, _at(6), writer=writer, notify=lambda *a: True)
    tick(_at(6, 15))
    assert writes == [47, 47] and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)


def test_restore_attempted_once_when_limit_passed_without_any_retry(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    _tick(conn, pump, _at(8))                                          # add-on/HA leżał ponad 60 min
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]
    _tick(conn, pump, _at(8, 5))
    assert pump.shift == 0.0 and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_restore_gives_up_after_the_single_late_attempt(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    pump.accept = False
    for m in (0, 5, 10):
        _tick(conn, pump, _at(8, m))
    assert len(pump.calls) == 1 and "Nie udało się przywrócić" in pump.notes[-1]
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def _undeliverable(pump):
    """Powiadomienia nie wychodzą; zwraca listę prób."""
    tried = []

    def notify(service, title, message):
        tried.append(message)
        return False
    pump.notify = notify
    return tried


@pytest.mark.parametrize("first", [None, 2.0])          # brak odczytu do limitu albo ręczna zmiana
def test_undelivered_final_message_is_repeated_and_nothing_is_written(conn, first):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    delivered = pump.notify
    tried = _undeliverable(pump)
    pump.get_numeric = lambda e: first
    _tick(conn, pump, _at(7, 15))
    _lose_reading(pump, False)
    pump.shift = -1.0                                                   # wartość testu wraca — po werdykcie bez zapisu
    _tick(conn, pump, _at(7, 20))
    assert pump.calls == [] and len(tried) == 2 and tried[0] == tried[1]
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)
    pump.notify = delivered
    _tick(conn, pump, _at(7, 25))
    assert pump.calls == [] and pump.notes[-1] == tried[0]
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_undeliverable_final_message_does_not_block_forever(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    tried = _undeliverable(pump)
    pump.get_numeric = lambda e: 2.0            # obca wartość — werdykt „nie przywracam”
    _tick(conn, pump, _at(7, 15))
    _tick(conn, pump, _at(9, 14))
    assert ex.restore_pending(conn, "curve")
    _tick(conn, pump, _at(9, 15))
    assert not ex.restore_pending(conn, "curve") and len(tried) == 3 and pump.calls == []


def test_undelivered_foreign_write_message_is_repeated(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    ex._write(conn, SETTINGS, None, pump.shift, -2.0, _at(6, 12), pump.writer, max_step=ex.G13_MAX_STEP)
    _undeliverable(pump)
    _tick(conn, pump, _at(6, 30))
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY)


def test_missing_notify_service_counts_as_handled(conn):
    pump = Pump(curve="on")
    _abort_with_rejected_restore(conn, pump)
    _undeliverable(pump)
    pump.shift = 2.0
    _tick(conn, pump, _at(6, 15), {**SETTINGS, "advisor_notify_service": ""})
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_unconfirmed_restore_attempts_send_only_the_final_message(conn):
    pump = _resumable(conn)
    pump.confirm = False
    ex.abort(conn, SETTINGS, _at(6, 10), writer=pump.writer, notify=pump.notify)
    notes = len(pump.notes)
    for minutes in range(5, 100, 5):
        _tick(conn, pump, _at(6, 10) + timedelta(minutes=minutes))
    assert len(pump.calls) > 2                                          # zapis powrotu i ponowienia
    assert len(pump.notes) == notes + 1 and "Nie udało się przywrócić" in pump.notes[-1]
    assert conn.execute("SELECT 1 FROM pump_writes WHERE confirmed_at = ?", (ex.NO_CONFIRMATION,)).fetchone()
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


def test_restart_before_first_tick_keeps_the_test(conn):
    pump = Pump(curve="on")
    _start(conn, pump, kind="bezwladnosc", now=_at(5))
    assert _restart(conn, pump, _at(5, 3)) is None
    assert _test(conn)["status"] == ex.RUNNING


def test_boot_clears_missing_reading_marker(conn):
    pump = _resumable(conn)
    _lose_reading(pump)
    _tick(conn, pump, _at(6, 10))
    _restart(conn, pump, _at(6, 20))
    assert _tick(conn, pump, _at(6, 45))["status"] == ex.RUNNING


# ── E3: restart po długiej przerwie czyta pompę; crash po zapisie kroku powrotnego ───────────────────────────────

def test_long_gap_with_manual_change_aborts_manually_without_write(conn):
    pump = _resumable(conn)
    pump.shift = 2.0                                                  # ręczna zmiana w przerwie
    out = _restart(conn, pump, _at(6, 40))
    assert out["status"] == ex.ABORTED and out["reason"] == "ręczna zmiana"
    assert pump.calls == [] and pump.shift == 2.0 and dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None
    assert _test(conn)["status"] == ex.ABORTED


def test_missing_resume_marker_with_manual_change_aborts_without_write(conn):
    pump = _resumable(conn)
    dbm.set_setting(conn, ex.ALIVE_KEY, {"test_id": 99, "at": "2026-10-07T06:05:00"})
    pump.shift = 2.0
    out = _restart(conn, pump, _at(6, 10))
    assert out["reason"] == "ręczna zmiana" and pump.calls == [] and pump.shift == 2.0


def test_long_gap_with_pump_on_test_value_restores_baseline(conn):
    pump = _resumable(conn)                                           # pompa na −1 = wartość testu
    out = _restart(conn, pump, _at(6, 40))
    assert out["status"] == ex.ABORTED and "przerwa 35 min" in out["reason"]
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})] and pump.shift == 0.0


def test_long_gap_with_unreadable_pump_restores_baseline_as_before(conn):
    pump = _resumable(conn)
    _lose_reading(pump)
    out = _restart(conn, pump, _at(6, 40))
    assert out["status"] == ex.ABORTED and "restart" in out["reason"]
    assert pump.calls == [("number", "set_value", {"entity_id": SHIFT, "value": 0.0})]


def test_p0_long_gap_with_manual_change_aborts_without_write(conn):
    pump, m2 = _p0_on_5_5(conn)
    ex.note_boot(conn, m2 + timedelta(minutes=60))
    pump.vals[RUN] = 3.0                                              # ręczna zmiana jednej encji
    out = ex.recover_on_start(conn, P0_SETTINGS, m2 + timedelta(minutes=61), pump.writer, pump.notify, pump.get_numeric)
    assert out["status"] == ex.ABORTED and out["reason"] == "ręczna zmiana"
    assert pump.log == [] and pump.vals[RUN] == 3.0


def _crash_after_return_write(conn, last_step_value=0.0) -> Pump:
    """Ostatni krok harmonogramu (powrót do 0) zapisany, crash przed licznikiem kroku."""
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, last_step_value))
    assert _tick(conn, pump, _at(6, 10))["wrote"] == last_step_value
    conn.execute("UPDATE tests SET step = 1")
    conn.commit()
    pump.calls.clear()
    return pump


def test_crash_after_return_write_completes_test_with_result(conn):
    pump = _crash_after_return_write(conn)
    assert _restart(conn, pump, _at(6, 15)) is None
    out = _tick(conn, pump, _at(6, 16))
    assert out["status"] == ex.DONE and out["result"] is not None
    assert pump.calls == [] and pump.shift == 0.0 and _test(conn)["status"] == ex.DONE and _test(conn)["step"] == 2


def test_crash_before_return_write_resumes_as_before(conn):
    pump = _resumable(conn)
    _next_steps(conn, (6, 10, 0.0))
    _restart(conn, pump, _at(6, 8))
    out = _tick(conn, pump, _at(6, 9))                                # pompa nadal na −1, krok powrotny jeszcze przed nami
    assert out["status"] == ex.RUNNING and pump.calls == []
    assert _tick(conn, pump, _at(6, 10))["wrote"] == 0.0


def test_crash_after_return_write_with_long_gap_still_completes_with_result(conn):
    pump = _crash_after_return_write(conn)
    assert _restart(conn, pump, _at(6, 50)) is None                  # przerwa 40 min
    out = _tick(conn, pump, _at(6, 51))
    assert out["status"] == ex.DONE and out["result"] is not None
    assert pump.calls == [] and _test(conn)["step"] == 2
    assert any("Przerwa w działaniu add-onu: 07.10 06:10–06:50" in w for w in out["result"]["warnings"])


def test_long_gap_with_unconfirmed_earlier_write_is_not_a_manual_change(conn):
    pump = _unconfirmed_before_restart(conn, confirm=False)           # zapis −1 niepotwierdzony, pompa nadal na 0
    out = _restart(conn, pump, _at(6, 50))
    assert out["status"] == ex.ABORTED and out["reason"].startswith("restart add-onu")
    assert pump.shift == 0.0


# ── 0.39 E2/5: wiersz dziennika przed wywołaniem HA ─────────────────────────────────────────────────────────

class Crash(BaseException):
    """Awaria procesu w trakcie zapisu — celowo spoza `Exception`."""


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM pump_writes ORDER BY id")]


def test_write_row_is_committed_before_ha_is_called(conn):
    seen = []

    def writer(*a):
        seen.append((conn.in_transaction, [(r["ok"], r["confirmed_at"]) for r in _rows(conn)]))
        return True

    ex._write(conn, SETTINGS, None, 0.0, 1.0, T0, writer)
    ex._write_mode(conn, 4, "dhw", T0, writer)
    assert seen == [(False, [(1, None)]), (False, [(1, None), (1, None)])]


@pytest.mark.parametrize("write", [lambda c, w: ex._write(c, SETTINGS, None, 0.0, 1.0, T0, w),
                                   lambda c, w: ex._write_mode(c, 4, "dhw", T0, w)[0]])
def test_refused_or_raising_write_is_logged_as_not_ok(conn, write):
    assert write(conn, lambda *a: False) is False

    def boom(*a):
        raise RuntimeError("HA padło")

    with pytest.raises(RuntimeError):
        write(conn, boom)
    assert [r["ok"] for r in _rows(conn)] == [0, 0]


def test_write_supersedes_only_older_rows_of_the_same_entity(conn):
    ex._write(conn, SETTINGS, None, 0.0, 1.0, T0, lambda *a: True)
    ex._write(conn, SETTINGS, None, 1.0, 0.0, T0, lambda *a: True)
    assert [r["confirmed_at"] for r in _rows(conn)] == [ex.SUPERSEDED, None]


def test_unconfirmed_mode_row_expires_without_ha_read_or_notification(conn):
    ex._write_mode(conn, 4, "dhw", T0, lambda *a: True)
    reads, pump = [], Pump()

    def get_numeric(entity):
        reads.append(entity)
        return None

    ex.tick(conn, SETTINGS, T0 + timedelta(minutes=5), get_numeric, pump.writer, pump.notify)
    assert _rows(conn)[0]["confirmed_at"] is None
    ex.tick(conn, SETTINGS, T0 + timedelta(minutes=11), get_numeric, pump.writer, pump.notify)
    assert _rows(conn)[0]["confirmed_at"] == ex.NO_CONFIRMATION
    assert reads == [] and pump.notes == []


@pytest.mark.parametrize("crash_on", [1, 2], ids=["pierwszy_zapis", "drugi_zapis"])
@pytest.mark.parametrize("accepted", [True, False], ids=["pompa_przyjela", "pompa_nie_przyjela"])
@pytest.mark.parametrize("gap", [5, 45], ids=["krotka_przerwa", "dluga_przerwa"])
def test_crash_during_p0_ab_write_ends_with_baseline_not_manual_change(conn, accepted, gap, crash_on):
    pump = P0Pump()
    _d4b(conn)
    assert _p0_start(conn, pump)["ok"]
    schedule = json.loads(_test(conn)["schedule"])
    for i, step in enumerate(schedule):                              # do pierwszego kroku, który coś zmienia
        at = datetime.fromisoformat(step["at"]) + timedelta(minutes=1)
        if (step["value"], step["stop"]) != (pump.vals[RUN], pump.vals[STOP]):
            break
        _p0_tick(conn, pump, at)

    calls = []

    def crash(domain, service, data):                               # awaria na pierwszym albo drugim zapisie pary
        calls.append(data)
        if len(calls) < crash_on or accepted:
            pump.writer(domain, service, data)
        if len(calls) == crash_on:
            raise Crash()
        return True

    with pytest.raises(Crash):
        ex.tick(conn, P0_SETTINGS, at, pump.get_numeric, crash, pump.notify)
    boot = at + timedelta(minutes=gap)
    ex.note_boot(conn, boot)
    ex.recover_on_start(conn, P0_SETTINGS, boot, pump.writer, pump.notify, pump.get_numeric)
    for minute in range(0, 40, 5):
        _p0_tick(conn, pump, boot + timedelta(minutes=minute))
    test = _test(conn)
    assert test["status"] == ex.ABORTED and "ręczna" not in test["abort_reason"], test["abort_reason"]
    assert (pump.vals[RUN], pump.vals[STOP]) == (1.0, 6.0)


# ── E3: które tryby staną na czas testu ────────────────────────────────────────────────────────────────────
BOTH_MODES = {**SETTINGS, "g13_peak_enabled": True, "tail_cut_enabled": True}


def _writes_def(param, coexist=None):
    return {"arms": {"A": {"writes": [{"param": param, "value": "base"}]}}, **({"coexist": coexist} if coexist else {})}


@pytest.mark.parametrize("defn,settings,expected", [
    (_writes_def("dhw"), BOTH_MODES, ["Szczyt G13", "odcinanie ogona"]),
    (_writes_def("dhw", ["g13_peak"]), BOTH_MODES, ["odcinanie ogona"]),
    (_writes_def("curve_shift", ["g13_peak"]), BOTH_MODES, ["Szczyt G13", "odcinanie ogona"]),   # krzywa: bez opt-in
    (_writes_def("dhw"), SETTINGS, []),                                                          # tryby wyłączone
    (_writes_def("dhw"), {**BOTH_MODES, "heiko_enabled": False}, []),
    ({"arms": {"A": {"overrides": {"g13_peak_preheat_shift": 1}}}}, BOTH_MODES, []),             # sama nakładka
])
def test_paused_modes(defn, settings, expected):
    assert ex.paused_modes(defn, settings) == expected


def test_overview_tells_what_stops_and_until_when(conn):
    pump = Pump(shift=0.0, curve="off")
    data = ex.overview(conn, {**SETTINGS, "tail_cut_enabled": True}, T0, pump.get_state, pump.get_numeric, workday)
    card = next(k for k in data["kinds"] if k["key"] == "zapis")
    assert card["pauses"] == ["odcinanie ogona"] and card["pauses_until"] == card["schedule"][-1]["at"]
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert all(k["pauses"] == [] and k["pauses_until"] is None for k in data["kinds"])
