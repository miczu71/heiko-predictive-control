"""Tryb urlopowy — wykonanie: zapis przez experiments._write, ręczna zmiana, bezpiecznik, restart. Bez sieci."""
import json
from datetime import datetime, timedelta

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments as ex
from heiko_predictive_control import g13_exec
from heiko_predictive_control import vacation_exec as vac
from tests.test_g13_exec import feed

SHIFT = "number.heiko_heat_pump_heating_curve_parallel_shift"
DHW = "number.heiko_heat_pump_dhw_setpoint"
AWAY = "input_boolean.away_mode"
ON = {"vacation_enabled": True, "heiko_enabled": True, "heiko_curve_shift_entity": SHIFT, "advisor_notify_service": "notify.x"}
OFF = {**ON, "vacation_enabled": False}


def at(h, m=0, day=9):
    return datetime(2026, 11, day, h, m)


class Pump:
    def __init__(self, shift=0.0, confirm=True, accept=True, dhw=None, dhw_min=25, dhw_accept=True, away="off",
                 away_ok=True):
        self.shift, self.confirm, self.accept = shift, confirm, accept
        self.away, self.away_ok, self.away_calls = away, away_ok, []
        self.dhw, self.dhw_min, self.dhw_accept = dhw, dhw_min, dhw_accept
        self.calls, self.dhw_calls, self.notes, self.sent = [], [], [], []

    def get_numeric(self, entity):
        return self.shift if entity == SHIFT else self.dhw if entity == DHW else None

    def away_call(self, domain, service, data):
        self.away_calls.append((domain, service, data["entity_id"]))
        if self.away_ok:
            self.away = "on" if service == "turn_on" else "off"
        return self.away_ok

    def get_state(self, entity):
        if entity == AWAY:
            return {"state": self.away, "attributes": {}}
        return {"state": str(self.dhw), "attributes": {"min": self.dhw_min}} if entity == DHW else None

    def writer(self, domain, service, data):
        if data["entity_id"] == DHW:
            self.dhw_calls.append(data["value"])
            if self.dhw_accept and self.confirm:
                self.dhw = data["value"]
            return self.dhw_accept
        self.calls.append(data["value"])
        if self.accept and self.confirm:
            self.shift = data["value"]
        return self.accept

    def notify(self, service, title, message):
        self.sent.append((service, message))
        if service != "notify.family":                  # start/koniec urlopu (S7) liczone osobno w `family`
            self.notes.append(message)
        return True

    @property
    def family(self):
        return [m for s, m in self.sent if s == "notify.family"]


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


def room(conn, when, value, name=None):
    conn.execute("INSERT INTO cycles (ts, loop, active_profile, write_enabled, min_room_c, min_room_name) "
                 "VALUES (?, 'heiko', 'komfort', 1, ?, ?)", (when.isoformat(timespec="seconds"), value, name))
    conn.commit()


def go(conn, pump, now, settings=ON, room_c=21.5, confirm=True, room_name=None):
    if room_c is not None:
        room(conn, now, room_c, room_name)
    if confirm:
        ex.tick(conn, settings, now, pump.get_numeric, pump.writer, pump.notify)
    return vac.run(conn, settings, now, get_numeric=pump.get_numeric, get_state=pump.get_state, writer=pump.writer,
                   notify=pump.notify, away_call=pump.away_call)


def state(conn):
    return dbm.get_setting(conn, vac.STATE_KEY) or {}


def test_state_key_and_title():
    assert vac.STATE_KEY == "vacation_state" and vac.TITLE == "Heiko: tryb urlopowy"


def test_active_and_config_defaults():
    d = datetime(2026, 11, 9).date()
    assert vac.active({"vacation_enabled": True, "heiko_enabled": True}, d)
    assert not vac.active({"heiko_enabled": True}, d) and not vac.active({"vacation_enabled": True}, d)
    cfg = vac._config({"vacation_curve_drop": None, "vacation_min_room_c": None})
    assert (cfg.drop, cfg.min_room_c) == (2, 16.0)
    cfg = vac._config({"vacation_curve_drop": 3, "vacation_min_room_c": 17})
    assert (cfg.drop, cfg.min_room_c) == (3, 17.0)


def test_enable_writes_drop_and_remembers_base(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12))
    assert pump.calls == [-2.0]
    st = state(conn)
    assert st["base"] == 0.0 and st["last_written"] == -2.0 and st["intent"] == -2.0
    go(conn, pump, at(12, 5))
    go(conn, pump, at(18))
    assert pump.calls == [-2.0]                                # działa całą dobę, bez drugiego zapisu


def test_clamped_to_minus_three(conn):
    pump = Pump(shift=-2.0)
    go(conn, pump, at(12), settings={**ON, "vacation_curve_drop": 3})
    assert pump.calls == [-3.0]


def test_disable_returns_to_base_once(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    go(conn, pump, at(13), settings=OFF)
    assert pump.calls == [-2.0, 0.0] and pump.shift == 0.0
    assert state(conn).get("base") is None
    go(conn, pump, at(14), settings=OFF)
    assert pump.calls == [-2.0, 0.0]


def test_disable_after_manual_change_does_not_overwrite(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    pump.shift = 3.0
    go(conn, pump, at(13), settings=OFF)
    assert pump.calls == [-2.0] and pump.shift == 3.0


def test_disable_with_rejected_return_retries(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12))
    pump.accept = False
    go(conn, pump, at(12, 10), settings=OFF)
    assert pump.shift == -2.0 and state(conn)["base"] == 0.0
    assert len(pump.notes) == 1 and "ponawiam" in pump.notes[0]
    go(conn, pump, at(12, 15), settings=OFF)
    assert len(pump.notes) == 1
    pump.accept = True
    go(conn, pump, at(12, 20), settings=OFF)
    assert pump.shift == 0.0 and state(conn)["base"] is None


def test_restart_in_progress_is_not_manual_change(conn):
    pump = Pump(shift=-2.0)
    dbm.set_setting(conn, vac.STATE_KEY, {"base": 0.0, "intent": -2.0, "last_written": None, "tripped": False,
                                          "cold_since": None, "suspended_day": None})
    go(conn, pump, at(12))
    assert pump.calls == [] and pump.notes == []
    assert state(conn)["suspended_day"] is None and state(conn)["base"] == 0.0


def test_rejected_write_suspends_with_maybe_and_notification(conn):
    pump = Pump(shift=0.0, accept=False)
    go(conn, pump, at(12))
    assert pump.calls == [-2.0]
    assert len(pump.notes) == 1 and "odrzuci" in pump.notes[0]
    st = state(conn)
    assert st["suspended_day"] == "2026-11-09" and st.get("last_written") is None and st["maybe"] == -2.0
    go(conn, pump, at(12, 5))
    go(conn, pump, at(15))
    assert pump.calls == [-2.0] and len(pump.notes) == 1


def test_no_confirmation_suspends_day(conn):
    pump = Pump(shift=0.0, confirm=False)
    go(conn, pump, at(12))
    assert pump.calls == [-2.0]
    go(conn, pump, at(12, 11))
    assert len(pump.notes) == 1 and "nie potwierdzi" in pump.notes[0]
    assert state(conn)["suspended_day"] == "2026-11-09"
    go(conn, pump, at(14))
    assert pump.calls == [-2.0]


def test_unconfirmed_write_waits(conn):
    pump = Pump(shift=0.0, confirm=False)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    go(conn, pump, at(12, 8))
    assert pump.calls == [-2.0] and pump.notes == []


def test_manual_change_suspends_until_tomorrow_then_resumes(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    pump.shift = 1.0
    go(conn, pump, at(12, 10))
    assert len(pump.notes) == 1 and "wstrzymany do jutra" in pump.notes[0] and "ręcznie" in pump.notes[0] and "1" in pump.notes[0]
    st = state(conn)
    assert st["suspended_day"] == "2026-11-09" and st["base"] is None
    go(conn, pump, at(20))
    assert pump.calls == [-2.0]
    go(conn, pump, at(8, day=10))                              # następny dzień: wstrzymanie wygasa, baza = 1
    assert pump.calls == [-2.0, -1.0]


def test_breaker_returns_to_base_notifies_once_and_resumes(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    for m in (10, 15, 20):
        go(conn, pump, at(12, m), room_c=15.0, room_name="Salon")
    assert pump.calls == [-2.0] and pump.notes == []
    for m in (25, 30, 35):                                     # 15 min od 12:10 → zadziałanie o 12:25, jedno powiadomienie
        go(conn, pump, at(12, m), room_c=15.0, room_name="Salon")
    assert pump.calls == [-2.0, 0.0] and len(pump.notes) == 1 and "Salon" in pump.notes[0] and "15" in pump.notes[0]
    st = state(conn)
    assert st["trips"] == ["2026-11-09"] and st["trip_room"] == {"name": "Salon", "c": 15.0}
    go(conn, pump, at(13), room_c=16.5)                        # histereza: jeszcze nie wznawia
    assert pump.calls == [-2.0, 0.0]
    go(conn, pump, at(13, 5), room_c=17.5)
    assert pump.calls == [-2.0, 0.0, -2.0] and len(pump.notes) == 1


def test_master_switch_off_blocks_writes_and_returns(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12), settings={**ON, "heiko_enabled": False})
    assert pump.calls == []
    go(conn, pump, at(12, 5))
    go(conn, pump, at(12, 10))
    assert pump.shift == -2.0
    go(conn, pump, at(12, 15), settings={**ON, "heiko_enabled": False})
    assert pump.shift == 0.0


def test_running_test_blocks_mode(conn):
    pump = Pump()
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('zapis', 'w_toku', ?, '[]', 0)",
                 (at(11).isoformat(),))
    conn.commit()
    room(conn, at(12), 21.5)
    assert vac.run(conn, ON, at(12), get_numeric=pump.get_numeric, writer=pump.writer, notify=pump.notify) is None
    assert pump.calls == [] and pump.notes == []


# ── CWU (S5) ─────────────────────────────────────────────────────────────────────────────────────────

def test_dhw_entity_and_target():
    assert vac.dhw_entity(ON) == DHW and vac.DHW_AFTER == 48
    assert vac.dhw_target({}) == 25 and vac.dhw_target({"vacation_dhw_setpoint": 30}) == 30
    assert vac.dhw_target({"vacation_dhw_setpoint": 5}) == 25 and vac.dhw_target({"vacation_dhw_setpoint": 99}) == 60


def test_enable_writes_dhw_and_sets_active(conn):
    pump = Pump(dhw=48.0)
    go(conn, pump, at(12))
    assert pump.dhw_calls == [25] and pump.calls == [-2.0]
    st = state(conn)
    assert st["dhw_active"] is True and st["dhw_before"] == 48.0 and st.get("dhw_warn") is None
    go(conn, pump, at(12, 5))
    assert pump.dhw_calls == [25]


def test_dhw_min_above_target_no_write_warns_curve_works(conn, caplog):
    pump = Pump(dhw=48.0, dhw_min=40)
    with caplog.at_level("WARNING"):
        go(conn, pump, at(12))
        go(conn, pump, at(12, 5))
    assert pump.dhw_calls == [] and pump.calls == [-2.0] and pump.notes == []
    st = state(conn)
    assert st["dhw_warn"] == "min" and not st.get("dhw_active")
    assert sum("CWU" in r.message for r in caplog.records) == 1
    pump.dhw_min = 25                                          # po aktualizacji integracji zapis rusza sam
    go(conn, pump, at(12, 10))
    assert pump.dhw_calls == [25] and state(conn)["dhw_active"] is True


def test_dhw_unknown_warns_brak(conn):
    pump = Pump(dhw=None)
    go(conn, pump, at(12))
    assert pump.dhw_calls == [] and state(conn)["dhw_warn"] == "brak" and pump.calls == [-2.0]


def test_dhw_already_target_no_write(conn):
    pump = Pump(dhw=25.0)
    go(conn, pump, at(12))
    assert pump.dhw_calls == []
    st = state(conn)
    assert st["dhw_active"] is True and st["dhw_before"] == 25.0


def test_dhw_rejected_notifies_once_retries_next_day_curve_not_suspended(conn):
    pump = Pump(dhw=48.0, dhw_accept=False)
    go(conn, pump, at(12))
    assert pump.dhw_calls == [25] and pump.calls == [-2.0]
    assert len(pump.notes) == 1 and "CWU" in pump.notes[0] and "48" in pump.notes[0]
    st = state(conn)
    assert not st.get("dhw_active") and st["dhw_fail_day"] == "2026-11-09" and not st.get("suspended_day")
    go(conn, pump, at(12, 5))
    go(conn, pump, at(18))
    assert pump.dhw_calls == [25] and len(pump.notes) == 1
    go(conn, pump, at(8, day=10))
    assert pump.dhw_calls == [25, 25] and len(pump.notes) == 2


def test_disable_restores_dhw_48_once_and_clears(conn):
    pump = Pump(dhw=48.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    go(conn, pump, at(13), settings=OFF)
    assert pump.dhw_calls == [25, 48] and pump.dhw == 48
    st = state(conn)
    assert not st.get("dhw_active") and not any(k.startswith("dhw_") and st.get(k) for k in st)
    go(conn, pump, at(14), settings=OFF)
    assert pump.dhw_calls == [25, 48]


def test_disable_dhw_rejected_retries_notify_daily(conn):
    pump = Pump(dhw=48.0)
    go(conn, pump, at(12))
    pump.dhw_accept = False
    go(conn, pump, at(13), settings=OFF)
    go(conn, pump, at(13, 5), settings=OFF)
    assert pump.dhw_calls == [25, 48, 48] and state(conn)["dhw_active"] is True
    assert sum("CWU" in n for n in pump.notes) == 1
    pump.dhw_accept = True
    go(conn, pump, at(13, 10), settings=OFF)
    assert pump.dhw == 48 and not state(conn).get("dhw_active")


def test_disable_restores_dhw_when_base_is_none(conn):
    pump = Pump(dhw=48.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    pump.shift = 1.0
    go(conn, pump, at(12, 10))                                 # ręczna zmiana → base None, krzywa wstrzymana
    assert state(conn)["base"] is None and state(conn)["dhw_active"] is True
    go(conn, pump, at(13), settings=OFF)
    assert pump.dhw_calls == [25, 48] and pump.dhw == 48


def test_master_switch_off_restores_dhw(conn):
    pump = Pump(dhw=48.0)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5), settings={**ON, "heiko_enabled": False})
    assert pump.dhw == 48


def test_restart_after_intent_does_not_rewrite(conn):
    pump = Pump(dhw=25.0)
    dbm.set_setting(conn, vac.STATE_KEY, {"dhw_intent": 25, "dhw_active": False})
    go(conn, pump, at(12))
    assert pump.dhw_calls == [] and state(conn)["dhw_active"] is True


def test_running_test_blocks_dhw(conn):
    pump = Pump(dhw=48.0)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('zapis', 'w_toku', ?, '[]', 0)",
                 (at(11).isoformat(),))
    conn.commit()
    room(conn, at(12), 21.5)
    vac.run(conn, ON, at(12), get_numeric=pump.get_numeric, get_state=pump.get_state, writer=pump.writer, notify=pump.notify)
    assert pump.dhw_calls == []
    dbm.set_setting(conn, vac.STATE_KEY, {"dhw_active": True})
    vac.run(conn, OFF, at(13), get_numeric=pump.get_numeric, get_state=pump.get_state, writer=pump.writer, notify=pump.notify)
    assert pump.dhw_calls == []


# ── S6: Away, daty, szczyt, przejęcie G13 ───────────────────────────────────────────────────────────

AWAY_ON = {**ON, "vacation_with_away": True}
PEAK = {**ON, "g13_peak_enabled": True, "vacation_curve_drop": 1}


def test_away_enter_turns_on_and_owns(conn):
    pump = Pump(away="off")
    go(conn, pump, at(12), settings=AWAY_ON)
    assert pump.away_calls == [("input_boolean", "turn_on", AWAY)] and pump.away == "on"
    assert state(conn)["away_owned"] is True
    go(conn, pump, at(12, 5), settings=AWAY_ON)
    assert len(pump.away_calls) == 1


def test_away_already_on_not_ours_no_turn_off(conn):
    pump = Pump(away="on")
    go(conn, pump, at(12), settings=AWAY_ON)
    assert pump.away_calls == [] and not state(conn).get("away_owned")
    go(conn, pump, at(13), settings={**AWAY_ON, "vacation_enabled": False})
    assert pump.away_calls == [] and pump.away == "on"


def test_away_exit_after_vacation_to_turns_off_once(conn):
    pump = Pump(away="off")
    s = {**AWAY_ON, "vacation_to": "2026-11-09"}
    go(conn, pump, at(12), settings=s)
    go(conn, pump, at(8, day=10), settings=s)
    go(conn, pump, at(8, 5, day=10), settings=s)
    assert [c[1] for c in pump.away_calls] == ["turn_on", "turn_off"] and pump.away == "off"
    assert state(conn)["away_owned"] is False


def test_away_without_flag_no_calls(conn):
    pump = Pump(away="off")
    go(conn, pump, at(12), settings={**ON, "vacation_with_away": False})
    go(conn, pump, at(12, 5))
    assert pump.away_calls == []


def test_away_independent_of_heiko_enabled(conn):
    pump = Pump(away="off")
    go(conn, pump, at(12), settings={**AWAY_ON, "heiko_enabled": False})
    assert pump.away_calls == [("input_boolean", "turn_on", AWAY)] and pump.calls == []


def test_away_failed_call_retried(conn, caplog):
    pump = Pump(away="off", away_ok=False)
    with caplog.at_level("WARNING"):
        go(conn, pump, at(12), settings=AWAY_ON)
    assert len(pump.away_calls) == 1 and not state(conn).get("away_owned")
    assert any("away" in r.message.lower() for r in caplog.records)
    pump.away_ok = True
    go(conn, pump, at(12, 5), settings=AWAY_ON)
    assert len(pump.away_calls) == 2 and state(conn)["away_owned"] is True


def test_dates_before_in_after_window(conn):
    pump = Pump(shift=0.0, dhw=48.0)
    s = {**ON, "vacation_from": "2026-11-10", "vacation_to": "2026-11-12"}
    go(conn, pump, at(12), settings=s)
    assert pump.calls == [] and pump.dhw_calls == []
    go(conn, pump, at(12, day=10), settings=s)
    go(conn, pump, at(12, 5, day=10), settings=s)
    assert pump.calls == [-2.0] and pump.dhw_calls == [25]
    go(conn, pump, at(12, day=12), settings=s)
    assert pump.calls == [-2.0]
    go(conn, pump, at(8, day=13), settings=s)
    assert pump.calls == [-2.0, 0.0] and pump.shift == 0.0
    assert pump.dhw_calls == [25, 48]


def test_peak_pressure_minus_three_in_window(conn):
    pump = Pump(shift=0.0)
    feed(conn, at(12))
    go(conn, pump, at(12), settings=PEAK)
    assert pump.calls == [-1.0]
    go(conn, pump, at(17), settings=PEAK)
    assert pump.calls == [-1.0, -3.0] and state(conn)["last"]["reason"] == "urlop: szczyt"
    go(conn, pump, at(21), settings=PEAK)
    assert pump.calls == [-1.0, -3.0, -1.0]


def test_no_peak_pressure_without_g13_peak_enabled(conn):
    pump = Pump(shift=0.0)
    feed(conn, at(12))
    go(conn, pump, at(12), settings={**PEAK, "g13_peak_enabled": False})
    go(conn, pump, at(17), settings={**PEAK, "g13_peak_enabled": False})
    assert pump.calls == [-1.0]


def test_breaker_in_peak_returns_to_base(conn):
    pump = Pump(shift=0.0)
    feed(conn, at(17))
    go(conn, pump, at(17), settings=PEAK)
    assert pump.calls == [-3.0]
    for m in (10, 15, 20, 25, 30, 35):
        go(conn, pump, at(17, m), settings=PEAK, room_c=15.0)
    assert pump.calls == [-3.0, 0.0]


def test_takeover_of_g13_base_on_entry_and_state_cleared(conn):
    pump = Pump(shift=-3.0)
    feed(conn, at(17))
    dbm.set_setting(conn, g13_exec.STATE_KEY, {"base": 0.0, "last_written": -3.0, "window_end": 21, "day": "2026-11-09"})
    go(conn, pump, at(17), settings=PEAK)
    assert state(conn)["base"] == 0.0 and pump.calls == []
    g = dbm.get_setting(conn, g13_exec.STATE_KEY)
    assert g["base"] is None and g["last_written"] is None and g["last"]["reason"] == "urlop"
    go(conn, pump, at(18), settings={**PEAK, "vacation_enabled": False})
    assert pump.calls == [0.0] and pump.shift == 0.0


def test_no_takeover_when_current_not_g13s(conn):
    pump = Pump(shift=1.0)
    dbm.set_setting(conn, g13_exec.STATE_KEY, {"base": 0.0, "last_written": -3.0})
    go(conn, pump, at(12))
    assert state(conn)["base"] == 1.0


# ── Powiadomienia start/koniec (S7) ──────────────────────────────────────────────────────────────────
WINDOW = {**ON, "vacation_to": "2026-11-15"}


def test_start_announced_once_to_family(conn):
    pump = Pump(shift=0.0, dhw=48)
    go(conn, pump, at(12), settings=WINDOW)
    assert pump.family == ["Tryb urlopowy włączony do 15.11: krzywa −2, CWU 25."]
    assert [s for s, _ in pump.sent] == ["notify.family"]
    assert state(conn)["announced"] == "2026-11-09"
    go(conn, pump, at(12, 5), settings=WINDOW)
    assert len(pump.family) == 1


def test_start_without_end_date(conn):
    pump = Pump(shift=0.0, dhw=48)
    go(conn, pump, at(12))
    assert pump.family == ["Tryb urlopowy włączony: krzywa −2, CWU 25."]


def test_end_after_vacation_to_announced_once(conn):
    pump = Pump(shift=0.0, dhw=48)
    go(conn, pump, at(12), settings=WINDOW)
    go(conn, pump, at(12, 5), settings=WINDOW)
    go(conn, pump, at(8, day=16), settings=WINDOW)
    assert pump.family[-1] == "Tryb urlopowy zakończony." and len(pump.family) == 2
    assert "announced" not in state(conn)
    go(conn, pump, at(9, day=16), settings=WINDOW)
    assert len(pump.family) == 2


def test_end_when_disabled_in_settings(conn):
    pump = Pump(shift=0.0, dhw=48)
    go(conn, pump, at(12))
    go(conn, pump, at(13), settings=OFF)
    assert pump.family[-1] == "Tryb urlopowy zakończony." and len(pump.family) == 2


def test_no_end_notice_without_announcement(conn):
    pump = Pump(shift=0.0)
    go(conn, pump, at(12), settings=OFF)
    assert pump.sent == []


def test_master_switch_off_is_not_end_of_vacation(conn):
    pump = Pump(shift=0.0, dhw=48)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    go(conn, pump, at(12, 10), settings={**ON, "heiko_enabled": False})
    assert len(pump.family) == 1 and state(conn)["announced"] == "2026-11-09"
    go(conn, pump, at(12, 15))
    assert len(pump.family) == 1


def test_breaker_notifies_kacper(conn):
    pump = Pump(shift=0.0, dhw=48)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))
    for m in (10, 15, 20, 25, 30):
        go(conn, pump, at(12, m), room_c=15.0, room_name="Salon")
    assert [s for s, m in pump.sent if "Salon" in m] == ["notify.kacper"]


def test_running_test_does_not_announce_start(conn):
    pump = Pump(shift=0.0, dhw=48)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('zapis', 'w_toku', ?, '[]', 0)",
                 (at(11).isoformat(),))
    conn.commit()
    room(conn, at(12), 21.5)
    vac.run(conn, ON, at(12), get_numeric=pump.get_numeric, get_state=pump.get_state, writer=pump.writer,
            notify=pump.notify, away_call=pump.away_call)
    assert pump.sent == [] and "announced" not in state(conn)


def test_dhw_write_not_superseded_by_curve_write_same_tick(conn):
    pump = Pump(dhw=48.0)
    go(conn, pump, at(12), confirm=False)
    rows = conn.execute("SELECT entity_id, confirmed_at FROM pump_writes ORDER BY id").fetchall()
    dhw_rows = [r for r in rows if r["entity_id"] == DHW]
    assert len(dhw_rows) == 1 and dhw_rows[0]["confirmed_at"] is None


def test_rejected_by_allowlist_does_not_take_foreign_write_id(conn):
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES ('x', NULL, 'number.x_dhw', 1, 2, 1)")
    conn.commit()
    foreign = conn.execute("SELECT MAX(id) FROM pump_writes").fetchone()[0]
    pump = Pump(dhw=48.0)
    st = {"base": 99.0}
    vac._apply(conn, ON, st, 0.0, 99.0, at(12), pump.writer, pump.notify, quiet=True)
    assert st.get("last_write_id") != foreign


# ── niedokończone przywrócenie po teście: tryb czeka jak przy trwającym teście ───────────────────────────────
def _pending_restore(conn, kind, defn=None):
    """Przerwany test z niepotwierdzonym przywróceniem (sam znacznik i wiersz testu)."""
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline, def_json) "
                 "VALUES (?, 'przerwany', ?, '[]', 0, ?)", (kind, at(10).isoformat(), json.dumps(defn) if defn else None))
    dbm.set_setting(conn, ex.PENDING_RESTORE_KEY, {"test_id": 1, "since": at(11).isoformat(), "after_id": 0})


DHW_DEF = {"key": "d", "arms": {"A": {"writes": [{"param": "dhw", "value": 45}]}}}


def test_pending_curve_restore_holds_vacation_curve_until_baseline_is_back(conn):
    pump = Pump(shift=-1.0, accept=False)
    schedule = json.dumps([{"at": at(10).isoformat(), "value": -1.0}, {"at": at(23).isoformat(), "value": 0.0}])
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline, step) VALUES ('bezwladnosc', 'w_toku', ?, ?, 0, 1)",
                 (at(9).isoformat(), schedule))
    ex.abort(conn, ON, at(11), writer=pump.writer, notify=pump.notify)
    pump.accept = True
    pump.calls.clear()
    go(conn, pump, at(12), confirm=False)
    assert pump.calls == [] and "base" not in state(conn)
    go(conn, pump, at(12, 5))                          # tick przywraca bazową
    go(conn, pump, at(12, 10))                         # potwierdzone — urlop rusza od bazowej testu
    assert pump.calls == [0.0, -2.0] and state(conn)["base"] == 0.0
    go(conn, pump, at(12, 20), settings=OFF)
    assert pump.shift == 0.0


def test_pending_curve_restore_keeps_vacation_return_state(conn):
    pump = Pump(shift=-1.0)
    _pending_restore(conn, "bezwladnosc")
    saved = {"base": 0.0, "last_written": -1.0}
    dbm.set_setting(conn, vac.STATE_KEY, saved)
    assert go(conn, pump, at(12), settings=OFF, confirm=False) is None
    assert pump.calls == [] and state(conn) == saved


def test_pending_dhw_restore_holds_dhw_but_not_the_curve(conn):
    pump = Pump(dhw=45.0)
    _pending_restore(conn, "d", DHW_DEF)
    go(conn, pump, at(12), confirm=False)
    assert pump.dhw_calls == [] and "dhw_active" not in state(conn) and pump.calls == [-2.0]
    dbm.set_setting(conn, vac.STATE_KEY, {"dhw_active": True})
    go(conn, pump, at(13), settings=OFF, confirm=False)
    assert pump.dhw_calls == [] and state(conn)["dhw_active"] is True


# ── przywracanie nastawy CWU w trakcie urlopu (najwyżej raz na dobę) ───────────────────────────────

def _entered(conn, pump):
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5))                          # zapis startowy potwierdzony
    assert pump.dhw_calls == [25]


def test_dhw_changed_during_vacation_restored_once_a_day(conn):
    pump = Pump(dhw=48.0)
    _entered(conn, pump)
    pump.dhw = 45.0
    go(conn, pump, at(13))
    assert pump.dhw_calls == [25, 25] and pump.dhw == 25
    assert len(pump.notes) == 1 and "CWU" in pump.notes[0] and "45" in pump.notes[0]
    assert state(conn)["dhw_fix_day"] == "2026-11-09"
    go(conn, pump, at(13, 5))
    pump.dhw = 50.0
    go(conn, pump, at(18))
    assert pump.dhw_calls == [25, 25] and len(pump.notes) == 1
    go(conn, pump, at(8, day=10))
    assert pump.dhw_calls == [25, 25, 25]


def test_dhw_restore_rejected_consumes_day(conn):
    pump = Pump(dhw=48.0)
    _entered(conn, pump)
    pump.dhw, pump.dhw_accept = 45.0, False
    go(conn, pump, at(13))
    go(conn, pump, at(13, 5))
    assert pump.dhw_calls == [25, 25] and len(pump.notes) == 1 and "odrzuci" in pump.notes[0]
    assert state(conn)["dhw_active"] is True and not state(conn).get("suspended_day")


def test_dhw_restore_day_saved_before_write(conn):
    pump = Pump(dhw=48.0)
    _entered(conn, pump)
    pump.dhw = 45.0
    seen = []

    def writer(domain, service, data):
        seen.append(state(conn).get("dhw_fix_day"))
        return pump.writer(domain, service, data)

    room(conn, at(13), 21.5)
    vac.run(conn, ON, at(13), get_numeric=pump.get_numeric, get_state=pump.get_state, writer=writer, notify=pump.notify,
            away_call=pump.away_call)
    assert seen == ["2026-11-09"]


def test_dhw_restore_waits_for_pending_confirmation(conn):
    pump = Pump(dhw=48.0, confirm=False)
    go(conn, pump, at(12))
    go(conn, pump, at(12, 5), confirm=False)
    assert pump.dhw_calls == [25]


@pytest.mark.parametrize("block", ["test", "restore_pending"])
def test_dhw_restore_blocked_by_test(conn, block):
    pump = Pump(dhw=45.0)
    dbm.set_setting(conn, vac.STATE_KEY, {"dhw_active": True, "announced": "2026-11-09"})
    if block == "test":
        conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('zapis', 'w_toku', ?, '[]', 0)",
                     (at(11).isoformat(),))
        conn.commit()
    else:
        _pending_restore(conn, "d", DHW_DEF)
    go(conn, pump, at(12), confirm=False)
    assert pump.dhw_calls == [] and "dhw_fix_day" not in state(conn)


def test_dhw_restore_day_cleared_after_vacation(conn):
    pump = Pump(dhw=48.0)
    _entered(conn, pump)
    pump.dhw = 45.0
    go(conn, pump, at(13))
    go(conn, pump, at(14), settings=OFF)
    assert pump.dhw == 48 and "dhw_fix_day" not in state(conn)
