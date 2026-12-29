"""E4: silnik testów z definicji (`testkit.engine`) + przełączony `experiments` — złote testy względem `legacy_oracle`,
testy nakładek (definicja bez `writes`), zamrożona definicja i współistnienie z G13/urlopem. Bez sieci, fałszywa pompa."""
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import legacy_oracle as lo
from heiko_predictive_control import analysis
from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments as ex
from heiko_predictive_control import tariff_feed as tf
from heiko_predictive_control.testkit import defs, engine
from heiko_predictive_control.testkit.builtin import BUILTIN
from heiko_predictive_control.testkit.schema import validate

SHIFT = "number.heiko_heat_pump_heating_curve_parallel_shift"
RUN = "number.lazienka_heiko_heat_pump_circulation_pump_p0_run_time"
STOP = "number.lazienka_heiko_heat_pump_circulation_pump_p0_stop_time"
SETTINGS = {"heiko_enabled": True, "heiko_curve_switch_entity": "switch.curve", "heiko_curve_shift_entity": SHIFT,
            "heiko_room_min_c": 18.5, "advisor_notify_service": "notify.x",
            "day_zone_temp_entities": "sensor.salon,sensor.sypialnia", "timezone": "Europe/Warsaw",
            "pump_energy_entity": "sensor.energy"}
T0 = datetime(2026, 10, 7, 10, 0)          # środa
TZ = ZoneInfo("Europe/Warsaw")

PREHEAT = {
    "key": "preheat_ab", "title": "Preheat A/B", "design": "alternate", "order": ["B", "A"],
    "arms": {"A": {"overrides": {"g13_peak_preheat_shift": 1}}, "B": {"overrides": {"g13_peak_preheat_shift": 0}}},
    "days": {"filter": "peak_day", "count": 20}, "coexist": ["g13_peak"],
    "measures": [{"name": "floor_cost", "window": "13:00→13:00", "per": "hdd"}, {"name": "min_room_at", "at": "21:00"},
                 "safety_trips", "kwh_day"],
    "verdict": {"primary": "floor_cost", "better": "lower",
                "guards": [{"measure": "min_room_at", "op": ">=", "value": 20.5}], "weather_band_c": 3, "min_n": 6},
}


def workday(d: date) -> bool:
    return d.weekday() < 5


class Pump:
    """Fałszywa pompa: przesunięcie krzywej + para P0; `strict=True` — każdy odczyt liczbowy to błąd testu."""

    def __init__(self, shift=0.0, curve="off", pair=(1.0, 6.0), strict=False, accept=True):
        self.shift, self.curve, self.vals, self.strict, self.accept = shift, curve, {RUN: pair[0], STOP: pair[1]}, strict, accept
        self.calls, self.log, self.notes = [], [], []

    def get_state(self, entity):
        return {"state": self.curve} if entity == "switch.curve" else None

    def get_numeric(self, entity):
        if self.strict:
            raise AssertionError(f"odczyt {entity} w teście bez zapisów")
        return self.shift if entity == SHIFT else self.vals.get(entity)

    def writer(self, domain, service, data):
        self.calls.append((domain, service, data))
        self.log.append((data["entity_id"], data["value"]))
        if self.accept:
            if data["entity_id"] == SHIFT:
                self.shift = data["value"]
            else:
                self.vals[data["entity_id"]] = data["value"]
        return self.accept

    def notify(self, service, title, message):
        self.notes.append(message)
        return True


@pytest.fixture(autouse=True)
def no_ha(monkeypatch):
    states = [{"entity_id": RUN, "state": "1"}, {"entity_id": STOP, "state": "6"}]
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: states)
    monkeypatch.setattr(ex, "_day_kwh", lambda c, s, d, n: None)


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    engine.seed_builtin(c)
    return c


def _start(conn, pump, key="zapis", now=T0, settings=SETTINGS):
    return ex.start(conn, settings, key, now, pump.get_state, pump.get_numeric, workday)


def _tick(conn, pump, now, settings=SETTINGS):
    return ex.tick(conn, settings, now, pump.get_numeric, pump.writer, pump.notify)


def _test(conn):
    return conn.execute("SELECT * FROM tests ORDER BY id DESC LIMIT 1").fetchone()


def _d4b(conn):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('bezwladnosc', ?, ?, '[]', 0)",
                 (ex.DONE, "2026-10-01T10:00:00"))
    conn.commit()


def _add_def(conn, defn):
    conn.execute("INSERT INTO test_defs (key, def_json, builtin, created, updated) VALUES (?, ?, 0, 'x', 'x')",
                 (defn["key"], json.dumps(defn)))
    conn.commit()


def _fill_p0(conn, steps):
    """Telemetria (rozrzut 1/6 = 1.0, 5/5 = 0.5) i temp. zewn. dla dób testu P0."""
    spreads = {"1/6": 1.0, "5/5": 0.5}
    for step in steps[:-1]:
        label = f"{step['value']:g}/{step['stop']:g}"
        day = datetime.fromisoformat(step["at"])
        for i in range(16):
            ts = int((day + timedelta(minutes=15 * i)).replace(tzinfo=TZ).timestamp())
            for name, value in (("working_mode", 0.0), ("sensor.salon", 21 + spreads[label] / 2),
                                ("sensor.sypialnia", 21 - spreads[label] / 2)):
                conn.execute("INSERT OR IGNORE INTO telemetry_keys (name) VALUES (?)", (name,))
                key = conn.execute("SELECT id FROM telemetry_keys WHERE name = ?", (name,)).fetchone()["id"]
                conn.execute("INSERT OR REPLACE INTO telemetry (ts, key_id, value) VALUES (?, ?, ?)", (ts, key, value))
        conn.execute("INSERT INTO cycles (ts, loop, active_profile, write_enabled, outdoor_temp_c) VALUES (?, 'heiko', 'ekonomia', 0, 8)",
                     ((day + timedelta(hours=12)).isoformat(timespec="seconds"), ))
    conn.commit()


# ── czyste funkcje silnika ──────────────────────────────────────────────────────────────────────────────────

def test_engine_plan_equals_legacy_for_builtins():
    feed = None
    now = datetime(2026, 10, 7, 5, 0)
    for key, base, legacy_base in (("zapis", {"curve_shift": 0.0}, 0.0), ("zapis", {"curve_shift": 3.0}, 3.0),
                                   ("bezwladnosc", {"curve_shift": 0.0}, 0.0),
                                   ("p0_ab", {"p0_run": 1.0, "p0_stop": 6.0}, (1.0, 6.0)),
                                   ("p0_ab", {"p0_run": 5.0, "p0_stop": 5.0}, (5.0, 5.0))):
        steps, arms = engine.plan(BUILTIN[key], base, now, workday, feed)
        assert steps == lo.build_schedule(key, legacy_base, now, workday, feed), (key, base)
        assert engine.validate_steps(steps, legacy_base) is None
        assert arms and all(a in BUILTIN[key]["arms"] for a in arms.values())


def test_to_steps_merges_p0_pair_and_maps_curve():
    plan_steps = [{"at": "a", "param": "p0_run", "value": 5.0}, {"at": "a", "param": "p0_stop", "value": 5.0},
                  {"at": "b", "param": "p0_run", "value": 1.0}, {"at": "b", "param": "p0_stop", "value": 6.0}]
    assert engine.to_steps(plan_steps) == [{"at": "a", "value": 5.0, "stop": 5.0}, {"at": "b", "value": 1.0, "stop": 6.0}]
    assert engine.to_steps([{"at": "a", "param": "curve_shift", "value": 1.0}]) == [{"at": "a", "value": 1.0}]


def test_validate_steps_keeps_legacy_messages():
    assert "zakresem" in engine.validate_steps([{"at": "x", "value": -5}, {"at": "y", "value": -4}], -4)
    assert "krok" in engine.validate_steps([{"at": "x", "value": 2}, {"at": "y", "value": 0}], 0)
    assert "powrotem" in engine.validate_steps([{"at": "x", "value": 1}], 0)
    bad = [{"at": "x", "value": 1.0, "stop": 5.0}, {"at": "y", "value": 1.0, "stop": 6.0}]
    assert "spoza dozwolonych" in engine.validate_steps(bad, (1.0, 6.0))
    assert "powrotem" in engine.validate_steps([{"at": "x", "value": 5.0, "stop": 5.0}], (1.0, 6.0))


def test_has_writes():
    assert engine.has_writes(BUILTIN["zapis"]) and engine.has_writes(BUILTIN["p0_ab"])
    assert not engine.has_writes(PREHEAT)


def test_end_at_overlay_only_adds_window_end_after_midnight():
    arms = {"2026-10-07": "B", "2026-10-08": "A"}
    assert engine.end_at(PREHEAT, arms) == datetime(2026, 10, 9, 13, 0)             # 13:00→13:00 przez północ
    plain = {**PREHEAT, "measures": ["safety_trips"]}
    assert engine.end_at(plain, arms) == datetime(2026, 10, 9, 0, 0)
    same_day = {**PREHEAT, "measures": [{"name": "floor_cost", "window": "06:00→22:00"}]}
    assert engine.end_at(same_day, arms) == datetime(2026, 10, 9, 0, 0)
    assert engine.end_at(PREHEAT, {}) is None


def test_seed_builtin_and_lookup(conn):
    assert [d["key"] for d in defs.list_usable(conn)] == ["zapis", "bezwladnosc", "p0_ab", "ogon_ab", "slot12_ab"]
    assert defs.usable(conn, "p0_ab") == BUILTIN["p0_ab"] and defs.usable(conn, "nie_ma") is None
    _add_def(conn, PREHEAT)
    assert [d["key"] for d in defs.list_usable(conn)] == ["zapis", "bezwladnosc", "p0_ab", "ogon_ab", "slot12_ab", "preheat_ab"]
    engine.seed_builtin(conn)
    engine.seed_builtin(conn)
    assert conn.execute("SELECT COUNT(*) FROM test_defs").fetchone()[0] == 6


def test_usable_falls_back_to_builtin_without_seed():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    assert defs.usable(c, "zapis") == BUILTIN["zapis"]


def test_corrupt_json_builtin_from_code_own_skipped_but_shown_in_panel(conn):
    _add_def(conn, PREHEAT)
    conn.execute("UPDATE test_defs SET def_json = '{' WHERE key IN ('zapis', 'preheat_ab')")
    assert defs.usable(conn, "zapis") == BUILTIN["zapis"] and defs.usable(conn, "preheat_ab") is None
    assert [d["key"] for d in defs.list_usable(conn)] == ["zapis", "bezwladnosc", "p0_ab", "ogon_ab", "slot12_ab"]
    broken = {d["key"]: d["errors"] for d in defs.list_all(conn)}
    assert broken["preheat_ab"] == broken["zapis"] == ["zapisany JSON jest uszkodzony"]


def test_backfilled_old_row_has_frozen_def_equal_builtin():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    c.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('p0_ab', ?, 'x', '[]', 1)", (ex.DONE,))
    c.execute("UPDATE tests SET def_json = NULL, def_key = NULL")
    c.commit()
    assert engine.frozen_def(_test(c)) == BUILTIN["p0_ab"]
    dbm.migrate(c)
    assert json.loads(_test(c)["def_json"]) == BUILTIN["p0_ab"]


# ── start z definicji == legacy ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,pump_kw,now,legacy_base", [
    ("zapis", {}, T0, 0.0),
    ("zapis", {"shift": 3.0}, T0, 3.0),
    ("bezwladnosc", {"curve": "on"}, datetime(2026, 10, 7, 5, 0), 0.0),
    ("p0_ab", {"curve": "on"}, T0, (1.0, 6.0)),
    ("p0_ab", {"curve": "on", "pair": (5.0, 5.0)}, T0, (5.0, 5.0)),
])
def test_start_gives_the_legacy_schedule_and_baseline(conn, key, pump_kw, now, legacy_base):
    _d4b(conn)
    pump = Pump(**pump_kw)
    assert _start(conn, pump, key, now)["ok"] and pump.calls == []
    row = _test(conn)
    feed = tf.for_settings(conn, SETTINGS)
    assert json.loads(row["schedule"]) == lo.build_schedule(key, legacy_base, now, workday, feed)
    assert row["baseline"] == (legacy_base[0] if isinstance(legacy_base, tuple) else legacy_base)
    assert row["def_key"] == key and json.loads(row["def_json"]) == BUILTIN[key] and row["status"] == ex.RUNNING
    assert json.loads(row["arms_json"]) == engine.plan(BUILTIN[key], _base(key, legacy_base), now, workday, feed)[1]


def _base(key, legacy_base):
    if isinstance(legacy_base, tuple):
        return {"p0_run": legacy_base[0], "p0_stop": legacy_base[1]}
    return {"curve_shift": legacy_base}


def test_start_blocked_matches_legacy_reasons(conn):
    assert "włączonej krzywej" in _start(conn, Pump(curve="off"), "bezwladnosc")["error"]
    assert "Bezwładność" in _start(conn, Pump(curve="on"), "p0_ab")["error"]
    assert _start(conn, Pump(), "xyz") == {"ok": False, "error": "nieznany test"}


# ── pełne przebiegi przez tick == legacy ────────────────────────────────────────────────────────────────────

def test_p0_full_run_writes_and_result_equal_legacy(conn):
    pump = Pump(curve="on")
    _d4b(conn)
    assert _start(conn, pump, "p0_ab")["ok"]
    steps = json.loads(_test(conn)["schedule"])
    _fill_p0(conn, steps)
    for step in steps:
        now = datetime.fromisoformat(step["at"])
        for minutes in (0, 2, 3):
            _tick(conn, pump, now + timedelta(minutes=minutes))
    row = _test(conn)
    assert row["status"] == ex.DONE
    assert pump.log == [(RUN, 5.0), (STOP, 5.0), (RUN, 1.0), (STOP, 6.0)] * 3
    legacy = lo._result(conn, row, datetime.fromisoformat(row["ended"]), SETTINGS)
    assert json.loads(row["result"]) == json.loads(json.dumps(legacy))
    assert json.loads(row["result"])["verdict"] == "5/5"
    # od 0.41: 3 doby na wariant to za mało na pewność „wysoka” (celowa różnica wobec legacy)
    assert "werdykt 5/5" in pump.notes[-1]
    assert pump.notes[-1] == lo._done_message(row, legacy).replace("pewność wysoka", "pewność niska")


def test_inertia_full_run_writes_and_result_equal_legacy(conn):
    pump = Pump(curve="on")
    assert _start(conn, pump, "bezwladnosc", datetime(2026, 10, 7, 5, 0))["ok"]
    steps = json.loads(_test(conn)["schedule"])
    for step in steps:
        now = datetime.fromisoformat(step["at"])
        for minutes in (0, 2, 3):
            _tick(conn, pump, now + timedelta(minutes=minutes))
    row = _test(conn)
    assert row["status"] == ex.DONE and pump.shift == 0.0
    assert [c[2]["value"] for c in pump.calls] == [s["value"] for s in steps]
    legacy = lo._result(conn, row, datetime.fromisoformat(row["ended"]), SETTINGS)
    assert json.loads(row["result"]) == json.loads(json.dumps(legacy))
    assert pump.notes[-1] == lo._done_message(row, legacy)


def test_write_test_result_and_message_equal_legacy(conn):
    pump = Pump()
    _start(conn, pump)
    for m in (0, 5, 10, 15):
        _tick(conn, pump, T0 + timedelta(minutes=m))
    row = _test(conn)
    legacy = lo._result(conn, row, datetime.fromisoformat(row["ended"]), SETTINGS)
    assert row["status"] == ex.DONE and json.loads(row["result"]) == json.loads(json.dumps(legacy))
    assert pump.notes[-1] == lo._done_message(row, legacy)


def _row(conn, kind, result, ended="2026-10-04T10:00:00"):
    conn.execute("INSERT INTO tests (kind, status, started, ended, schedule, baseline, result) "
                 "VALUES (?, ?, 'x', ?, '[]', 0, ?)", (kind, ex.DONE, ended, json.dumps(result)))
    conn.commit()


@pytest.mark.parametrize("kind,result", [
    ("zapis", {"writes": 2, "confirmed": 2}), ("zapis", {"writes": 2, "confirmed": 1}), ("zapis", {"writes": 0, "confirmed": 0}),
    ("bezwladnosc", {"writes": 4, "confirmed": 4, "excitation": {"sufficient": True}, "refit": {"identified": True}}),
    ("bezwladnosc", {"writes": 4, "confirmed": 4, "excitation": {"sufficient": True}, "refit": {"identified": False}}),
    ("bezwladnosc", {"writes": 4, "confirmed": 4, "excitation": {"sufficient": False}}),
    ("p0_ab", {"writes": 6, "confirmed": 6, "verdict": "5/5", "confidence": "wysoka"}),
    ("p0_ab", {"writes": 6, "confirmed": 6, "verdict": "1/6", "confidence": "niska"}),
    ("p0_ab", {"writes": 6, "confirmed": 6, "verdict": None, "confidence": None}),
])
def test_passed_equals_legacy(conn, kind, result):
    _row(conn, kind, result)
    assert engine.passed(conn, BUILTIN[kind]) == lo._passed(conn, kind)


@pytest.mark.parametrize("kind,extra", [
    ("zapis", {}), ("bezwladnosc", {}),
    ("p0_ab", {"verdict": None, "confidence": None}),
    ("p0_ab", {"verdict": "5/5", "gain_c": 0.6, "confidence": "wysoka", "extra_kwh_day": 0.4}),
    ("p0_ab", {"verdict": "1/6", "gain_c": -0.2, "confidence": "niska"}),
])
def test_done_message_equals_legacy(kind, extra):
    result = {"writes": 2, "confirmed": 2, **extra}
    test = {"kind": kind}
    assert engine.done_message(BUILTIN[kind], test, result) == lo._done_message(test, result)


def test_generic_definition_passed_and_message():
    defn = {**PREHEAT}
    result = {"writes": 0, "confirmed": 0, "verdict": {"winner": "B", "confidence": "wysoka"}}
    assert engine.done_message(defn, {"kind": "preheat_ab"}, result) == \
        "Test „Preheat A/B” zakończony: B (pewność wysoka). Wynik w zakładce Testy."
    none = {"verdict": {"winner": None, "confidence": "niska"}}
    assert "brak rozstrzygnięcia (pewność niska)" in engine.done_message(defn, {"kind": "preheat_ab"}, none)


# ── definicja bez `writes` (nakładka) ───────────────────────────────────────────────────────────────────────

G13_ON = {**SETTINGS, "g13_peak_enabled": True}


def _g13_feed(conn, window=(16, 21), days=range(6, 12)):
    """Harmonogram taryfy z `evening_peak` w `window` (godziny [start, end)) dla dób 2026-10-06..11 (okno G13 = od start−3)."""
    for d in days:
        for h in range(24):
            zone = "evening_peak" if window[0] <= h < window[1] else "other"
            conn.execute("INSERT INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                         "VALUES (?, 'G13', ?, ?, NULL, 1.0, 'wysoka', '2026-10-06T00:00:00')",
                         (f"2026-10-{d:02d}T{h:02d}", zone, int(zone == "evening_peak")))
    conn.commit()


def test_overlay_test_starts_with_g13_on_and_curve_write_in_g13_window_is_blocked(conn):
    _add_def(conn, PREHEAT)
    pump = Pump(curve="on")
    _g13_feed(conn)
    assert _start(conn, pump, "preheat_ab", settings=G13_ON)["ok"]
    ex.abort(conn, G13_ON, T0, writer=pump.writer, notify=pump.notify)
    res = _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, 14, 0), settings=G13_ON)
    assert res["ok"] is False and "13:00–21:00" in res["error"] and "Szczytu G13" in res["error"]
    assert pump.calls == []


def test_p0_test_starts_with_g13_on_without_window_check(conn):
    _d4b(conn)
    pump = Pump(curve="on")
    assert _start(conn, pump, "p0_ab", now=datetime(2026, 10, 7, 14, 0), settings=G13_ON)["ok"]     # brak feedu, w oknie


@pytest.mark.parametrize("hour,minute,ok", [(10, 0, True), (12, 55, False), (14, 0, False), (21, 30, True)])
def test_curve_write_test_vs_g13_window(conn, hour, minute, ok):
    _g13_feed(conn)
    res = _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, hour, minute), settings=G13_ON)
    assert res["ok"] is ok
    if not ok:
        assert "13:00–21:00" in res["error"]


def test_curve_write_test_blocked_when_g13_holds_shift(conn):
    _g13_feed(conn)
    now = datetime(2026, 10, 7, 21, 30)
    dbm.set_setting(conn, "g13_peak_state", {"base": 0.0})
    assert _start(conn, Pump(shift=0.0), "zapis", now=now, settings=G13_ON)["ok"]
    ex.abort(conn, G13_ON, now, writer=lambda *a: True, notify=lambda *a: True)
    res = _start(conn, Pump(shift=-3.0), "zapis", now=now, settings=G13_ON)
    assert res["ok"] is False and "trzyma teraz przesunięcie -3" in res["error"] and "bazowe 0" in res["error"]


def test_curve_write_test_blocked_without_feed(conn):
    res = _start(conn, Pump(), "zapis", settings=G13_ON)
    assert res["ok"] is False and "nie znam okna" in res["error"] and "07.10" in res["error"]


def test_curve_write_test_ignores_g13_when_mode_inactive(conn):
    assert _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, 14, 0), settings={**G13_ON, "heiko_enabled": False})["ok"] is False
    assert _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, 14, 0))["ok"]


def test_inertia_blocked_by_g13_window(conn):
    _d4b(conn)
    _g13_feed(conn)
    res = _start(conn, Pump(curve="on"), "bezwladnosc", now=datetime(2026, 10, 7, 5, 0), settings=G13_ON)
    assert res["ok"] is False and "13:00–21:00" in res["error"]


def test_g13_yield_test_only_curve_or_no_coexist(conn):
    _d4b(conn)
    pump = Pump(curve="on")
    assert _start(conn, pump, "p0_ab")["ok"]
    assert ex.g13_yield_test(conn) is not None                                  # P0 bez coexist → G13 pauzuje
    ex.abort(conn, SETTINGS, T0, writer=pump.writer, notify=pump.notify)
    _add_def(conn, {**BUILTIN["p0_ab"], "key": "p0_coexist", "coexist": ["g13_peak"]})
    assert _start(conn, pump, "p0_coexist")["ok"]
    assert ex.g13_yield_test(conn) is None                                      # P0 z coexist → G13 działa równolegle
    assert ex.writing_test(conn) is not None


def test_overlay_without_g13_coexist_is_blocked_by_g13(conn):
    _add_def(conn, {k: v for k, v in PREHEAT.items() if k not in ("coexist",)} | {"key": "preheat_no_coexist"})
    res = _start(conn, Pump(), "preheat_no_coexist", settings={**SETTINGS, "g13_peak_enabled": True})
    assert res["ok"] is False and "Szczyt G13" in res["error"]


def test_vacation_blocks_every_definition(conn):
    _add_def(conn, PREHEAT)
    settings = {**SETTINGS, "vacation_enabled": True}
    for key in ("preheat_ab", "zapis"):
        res = _start(conn, Pump(), key, settings=settings)
        assert res["ok"] is False and "urlopowy" in res["error"]


def test_overlay_test_start_state(conn):
    _add_def(conn, PREHEAT)
    pump = Pump(curve="on")
    assert _start(conn, pump, "preheat_ab")["ok"]
    row = _test(conn)
    assert json.loads(row["schedule"]) == [] and row["baseline"] == 0.0 and pump.calls == []
    arms = json.loads(row["arms_json"])
    assert len(arms) == 20 and list(arms.values()) == ["B", "A"] * 10 and next(iter(arms)) == "2026-10-07"
    assert all(workday(date.fromisoformat(d)) for d in arms)


def test_overlay_tick_never_reads_pump_nor_writes(conn):
    _add_def(conn, PREHEAT)
    pump = Pump(curve="on")
    _start(conn, pump, "preheat_ab")
    pump.strict = True
    out = _tick(conn, pump, T0 + timedelta(hours=3))
    assert out["status"] == ex.RUNNING and out["arm"] == "B"
    assert _tick(conn, pump, T0 + timedelta(days=1, hours=2))["arm"] == "A"
    assert pump.calls == [] and conn.execute("SELECT COUNT(*) FROM pump_writes").fetchone()[0] == 0


def test_arm_for_day_and_active_overlay(conn):
    _add_def(conn, PREHEAT)
    assert engine.active_overlay(conn, T0) is None                                   # brak testu
    _start(conn, Pump(curve="on"), "preheat_ab")
    assert engine.arm_for_day(_test(conn), date(2026, 10, 7)) == "B"
    assert engine.arm_for_day(_test(conn), date(2026, 10, 8)) == "A"
    assert engine.arm_for_day(_test(conn), date(2026, 10, 10)) is None               # sobota
    assert engine.active_overlay(conn, T0) == {"overrides": {"g13_peak_preheat_shift": 0}}
    assert engine.active_overlay(conn, T0 + timedelta(days=1)) == {"overrides": {"g13_peak_preheat_shift": 1}}
    assert engine.active_overlay(conn, datetime(2026, 10, 10, 12, 0)) is None         # poza dobami
    assert engine.active_overlay(conn, datetime(2026, 12, 1, 12, 0)) is None
    ex.abort(conn, SETTINGS, T0, notify=Pump().notify)
    assert engine.active_overlay(conn, T0) is None                                   # test zakończony


def test_effective_does_not_mutate_settings(conn):
    _add_def(conn, PREHEAT)
    _start(conn, Pump(curve="on"), "preheat_ab")
    settings = {"g13_peak_preheat_shift": 1, "x": 5}
    eff = engine.effective(conn, settings, T0)
    assert eff == {"g13_peak_preheat_shift": 0, "x": 5} and settings == {"g13_peak_preheat_shift": 1, "x": 5}
    assert engine.effective(conn, settings, datetime(2026, 10, 10, 12, 0)) == settings


def test_overlay_test_finishes_after_end_at_with_evaluated_result(conn):
    _add_def(conn, PREHEAT)
    pump = Pump(curve="on")
    _start(conn, pump, "preheat_ab")
    pump.strict = True
    row = _test(conn)
    end = engine.end_at(engine.frozen_def(row), json.loads(row["arms_json"]))
    assert end == datetime.fromisoformat(max(json.loads(row["arms_json"]))) + timedelta(days=1, hours=13)
    assert _tick(conn, pump, end - timedelta(minutes=1))["status"] == ex.RUNNING
    out = _tick(conn, pump, end + timedelta(hours=11, minutes=45))      # 00:45, po zapisie przebiegów (floor_cost)
    assert out["status"] == ex.DONE and _test(conn)["status"] == ex.DONE
    result = json.loads(_test(conn)["result"])
    assert result["verdict"]["winner"] is None and set(result["arms"]) == {"A", "B"} and result["writes"] == 0
    assert "Preheat A/B" in pump.notes[-1] and "zakończony" in pump.notes[-1]
    assert pump.calls == []


def test_restart_keeps_overlay_test_but_aborts_writing_test(conn):
    _add_def(conn, PREHEAT)
    pump = Pump(curve="on")
    _start(conn, pump, "preheat_ab")
    assert ex.recover_on_start(conn, SETTINGS, T0 + timedelta(hours=1), pump.writer, pump.notify) is None
    assert ex.running_test(conn)["status"] == ex.RUNNING
    ex.abort(conn, SETTINGS, T0, notify=pump.notify)
    assert _start(conn, Pump(), "zapis")["ok"]
    out = ex.recover_on_start(conn, SETTINGS, T0 + timedelta(hours=1), pump.writer, pump.notify)
    assert out["status"] == ex.ABORTED and ex.running_test(conn) is None


def test_writing_test_semantics(conn):
    _add_def(conn, PREHEAT)
    assert ex.writing_test(conn) is None
    _start(conn, Pump(curve="on"), "preheat_ab")
    assert ex.running_test(conn) is not None and ex.writing_test(conn) is None
    ex.abort(conn, SETTINGS, T0, notify=Pump().notify)
    _start(conn, Pump(), "zapis")
    assert ex.writing_test(conn)["kind"] == "zapis"
    ex.abort(conn, SETTINGS, T0, notify=Pump().notify)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES ('stary', ?, 'x', '[]', 0)", (ex.RUNNING,))
    conn.commit()
    assert ex.writing_test(conn)["kind"] == "stary"                                  # brak def_json = jak legacy


def test_one_test_at_a_time_includes_overlay_tests(conn):
    _add_def(conn, PREHEAT)
    pump = Pump(curve="on")
    assert _start(conn, pump, "preheat_ab")["ok"]
    assert _start(conn, pump, "zapis")["error"] == "inny test jest w toku"


# ── zakres E4: nastawy w `writes`, zamrożona definicja ──────────────────────────────────────────────────────

SLOT = {"key": "slot_test", "title": "Slot", "design": "single", "days": {"filter": "all", "count": 1},
        "arms": {"A": {"writes": [{"param": "slot52", "value": 30}]}}}


def test_mixed_params_in_writes_are_refused_by_start(conn):
    mixed = {**SLOT, "key": "mix", "arms": {"A": {"writes": [{"param": "slot52", "value": 30}, {"param": "dhw", "value": 40}]}}}
    assert validate(mixed) == []
    _add_def(conn, mixed)
    res = _start(conn, Pump(), "mix")
    assert res["ok"] is False and "tylko jedną nastawę" in res["error"]
    assert ex.running_test(conn) is None


def test_out_of_allowlist_value_is_rejected_by_write_not_by_engine(conn):
    jump = {"key": "skok", "title": "Skok", "design": "single", "days": {"filter": "all", "count": 1},
            "arms": {"A": {"writes": [{"param": "curve_shift", "value": 2}]}}}
    _add_def(conn, jump)
    res = _start(conn, Pump(), "skok")
    assert res["ok"] is False and "większy niż" in res["error"]                      # walidacja kroków przy starcie
    pump = Pump()                                                                    # a gdyby ją ominąć, zapis odmówi
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline, def_key, def_json) VALUES "
                 "('skok', ?, ?, ?, 0, 'skok', ?)", (ex.RUNNING, T0.isoformat(),
                                                      json.dumps([{"at": T0.isoformat(), "value": 2.0}]), json.dumps(jump)))
    conn.commit()
    with pytest.raises(ValueError):
        _tick(conn, pump, T0)
    assert pump.calls == []


def test_edit_of_definition_after_start_does_not_change_running_test(conn):
    pump = Pump()
    _start(conn, pump)
    conn.execute("UPDATE test_defs SET def_json = ? WHERE key = 'zapis'",
                 (json.dumps({**BUILTIN["zapis"], "title": "Zmieniony", "measures": []}),))
    conn.commit()
    assert engine.frozen_def(_test(conn)) == BUILTIN["zapis"]
    for m in (0, 5, 10, 15):
        _tick(conn, pump, T0 + timedelta(minutes=m))
    assert _test(conn)["status"] == ex.DONE and "Test „Test zapisu (poza sezonem)” zakończony" in pump.notes[-1]


def test_overview_lists_every_definition_with_legacy_card_shape(conn):
    _add_def(conn, PREHEAT)
    pump = Pump()
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert [k["key"] for k in data["kinds"]] == ["zapis", "bezwladnosc", "p0_ab", "ogon_ab", "slot12_ab", "preheat_ab"]
    for card in data["kinds"]:
        assert {"key", "title", "description", "measure", "schedule", "blocked", "passed", "abort_conditions"} <= set(card)
    pre = data["kinds"][5]
    assert pre["schedule"] == [] and pre["measure"] and pre["abort_conditions"] == ex.OVERLAY_ABORT_CONDITIONS
    overlay_text = " ".join(pre["abort_conditions"])
    assert "nie przerywają" in overlay_text and "powrót do wartości wyjściowej" not in overlay_text
    assert data["kinds"][0]["measure"] == ex.KINDS["zapis"].measure
    assert data["kinds"][2]["abort_conditions"] == ex.P0_ABORT_CONDITIONS


# ── E7a: slot52 i dhw jako cel testu ────────────────────────────────────────────────────────────────────────

FIXTURES = os.path.join(os.path.dirname(__file__))
SLOT_ENT = "number.heiko_heat_pump_backup_source_start_delay"
DHW_ENT = "number.heiko_heat_pump_dhw_setpoint"


def _fixture(name):
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def _ent_pump(monkeypatch, slot=55.0, dhw=48.0, present=True):
    states = ([{"entity_id": SLOT_ENT, "state": "1"}, {"entity_id": DHW_ENT, "state": "1"}] if present else [])
    monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: states)
    pump = Pump(curve="off")
    pump.vals.update({SLOT_ENT: slot, DHW_ENT: dhw})
    return pump


def _single(key, param, value):
    return {"key": key, "title": key, "design": "single", "days": {"filter": "all", "count": 1},
            "arms": {"A": {"writes": [{"param": param, "value": value}]}}}


def test_writes_target_slot52_dhw_mixed_and_missing():
    assert engine.writes_target(_fixture("ah_delay_ab")) == ("slot52", None)
    assert engine.writes_target(_fixture("dhw_setpoint_ab")) == ("dhw", None)
    mixed = {"arms": {"A": {"writes": [{"param": "slot52", "value": 30}, {"param": "dhw", "value": 40}]}}}
    assert engine.writes_target(mixed)[0] is None and "tylko jedną nastawę" in engine.writes_target(mixed)[1]
    shift_dhw = {"arms": {"A": {"writes": [{"param": "curve_shift", "value": 1}]},
                          "B": {"writes": [{"param": "dhw", "value": 40}]}}}
    assert "tylko jedną nastawę" in engine.writes_target(shift_dhw)[1]
    no_write = {"arms": {"A": {"writes": [{"param": "dhw", "value": 40}]}, "B": {}}}
    assert engine.writes_target(no_write)[0] is None and "wariant bez zapisu" in engine.writes_target(no_write)[1]


def test_to_steps_and_validate_steps_for_slot52_and_dhw():
    assert engine.to_steps([{"at": "a", "param": "slot52", "value": 60.0}, {"at": "b", "param": "dhw", "value": 45.0}]) == [
        {"at": "a", "value": 60.0}, {"at": "b", "value": 45.0}]
    ok = [{"at": "a", "value": 60.0}, {"at": "b", "value": 55.0}]
    assert engine.validate_steps(ok, 55.0, "slot52") is None
    assert "poza dozwolonymi regułami nastawy slot52" in engine.validate_steps([{"at": "a", "value": 65.0}, {"at": "b", "value": 60.0}], 60.0, "slot52")
    assert "krok 55 → 45 niedozwolony" == engine.validate_steps([{"at": "a", "value": 45.0}, {"at": "b", "value": 55.0}], 55.0, "slot52")
    assert "nie kończy się powrotem" in engine.validate_steps([{"at": "a", "value": 60.0}], 55.0, "slot52")
    assert engine.validate_steps([{"at": "a", "value": 45.0}, {"at": "b", "value": 48.0}], 48.0, "dhw") is None
    assert "poza dozwolonymi regułami nastawy dhw" in engine.validate_steps([{"at": "a", "value": 14.0}, {"at": "b", "value": 17.0}], 17.0, "dhw")


@pytest.mark.parametrize("key,ent,base,other", [("ah_delay_ab", SLOT_ENT, 55.0, 60.0), ("dhw_setpoint_ab", DHW_ENT, 48.0, 45.0)])
def test_new_definition_starts_with_base_and_variant_values_and_returns_to_base(conn, monkeypatch, key, ent, base, other):
    pump = _ent_pump(monkeypatch, slot=base, dhw=base)
    _add_def(conn, _fixture(key))
    res = _start(conn, pump, key)
    assert res["ok"], res
    test = _test(conn)
    values = [s["value"] for s in json.loads(test["schedule"])]
    assert set(values) == {base, other} and values[-1] == base and test["baseline"] == base
    assert pump.calls == []


@pytest.mark.parametrize("key,ent", [("ah_delay_ab", SLOT_ENT), ("dhw_setpoint_ab", DHW_ENT)])
def test_new_definition_blocks(conn, monkeypatch, key, ent):
    _add_def(conn, _fixture(key))
    pump = _ent_pump(monkeypatch)
    assert _start(conn, pump, key, settings={**SETTINGS, "g13_peak_enabled": True})["ok"]       # G13 nie blokuje slot52/CWU
    ex.abort(conn, SETTINGS, T0, writer=pump.writer, notify=pump.notify)
    absent = _ent_pump(monkeypatch, present=False)
    assert "nie mogę odczytać" in _start(conn, absent, key)["error"]
    no_read = _ent_pump(monkeypatch)
    no_read.vals.pop(ent)
    assert "nie mogę odczytać" in _start(conn, no_read, key)["error"]
    assert ex.running_test(conn) is None


def test_slot52_base_60_blocks_start_and_dhw_base_17_is_rejected(conn, monkeypatch):
    _add_def(conn, _fixture("ah_delay_ab"))
    _add_def(conn, _fixture("dhw_setpoint_ab"))
    pump = _ent_pump(monkeypatch, slot=60.0, dhw=17.0)
    res = _start(conn, pump, "ah_delay_ab")
    assert res["ok"] is False and "slot52" in res["error"]
    res = _start(conn, pump, "dhw_setpoint_ab")
    assert res["ok"] is False and "dhw" in res["error"]


def _run(conn, pump, key, ent):
    """Start i przebieg testu tickami co 5 min do końca; zwraca (wpisy zapisów, ostatni tick)."""
    assert _start(conn, pump, key)["ok"]
    steps = json.loads(_test(conn)["schedule"])
    now, last = T0, None
    for step in steps:
        now = max(now, datetime.fromisoformat(step["at"]))
        last = _tick(conn, pump, now)
        now += timedelta(minutes=3)
        last = _tick(conn, pump, now)                      # potwierdzenie (ramka po ≥ 2 min)
        now += timedelta(minutes=3)
        _tick(conn, pump, now)
    return steps, last


@pytest.mark.parametrize("key,ent,base", [("ah_delay_ab", SLOT_ENT, 55.0), ("dhw_setpoint_ab", DHW_ENT, 48.0)])
def test_new_definition_full_run_writes_only_its_entity_and_returns_to_base(conn, monkeypatch, key, ent, base):
    pump = _ent_pump(monkeypatch, slot=base, dhw=base)
    _add_def(conn, _fixture(key))
    _run(conn, pump, key, ent)
    for _ in range(3):
        _tick(conn, pump, T0 + timedelta(days=30))
    assert pump.calls and {e for e, _ in pump.log} == {ent}
    assert pump.vals[ent] == base
    assert {r["entity_id"] for r in conn.execute("SELECT entity_id FROM pump_writes")} == {ent}
    assert _test(conn)["status"] in (ex.DONE, ex.ABORTED)
    assert _test(conn)["status"] == ex.DONE, _test(conn)["abort_reason"]


def test_manual_dhw_change_aborts_without_write(conn, monkeypatch):
    pump = _ent_pump(monkeypatch, dhw=48.0)
    _add_def(conn, _fixture("dhw_setpoint_ab"))
    assert _start(conn, pump, "dhw_setpoint_ab")["ok"]
    first = datetime.fromisoformat(json.loads(_test(conn)["schedule"])[0]["at"])
    pump.vals[DHW_ENT] = 50.0                                # ręczna zmiana (np. automatyzacja PV) przed krokiem
    res = _tick(conn, pump, max(T0, first))
    assert res["status"] == ex.ABORTED and "ręczna zmiana nastawy CWU" in _test(conn)["abort_reason"]
    assert pump.calls == []


@pytest.mark.parametrize("key,ent,base,changed", [("ah_delay_ab", SLOT_ENT, 55.0, 60.0), ("dhw_setpoint_ab", DHW_ENT, 48.0, 45.0)])
def test_user_abort_and_restart_return_to_base(conn, monkeypatch, key, ent, base, changed):
    for how in ("abort", "restart"):
        c = dbm.get_conn(":memory:")
        dbm.migrate(c)
        _add_def(c, _fixture(key))
        pump = _ent_pump(monkeypatch, slot=base, dhw=base)
        assert _start(c, pump, key)["ok"]
        steps = json.loads(_test(c)["schedule"])
        step = next(s for s in steps if s["value"] != base)
        now = T0
        for s in steps[:steps.index(step) + 1]:                      # kroki po kolei, aż do pierwszego wariantu ≠ baza
            now = max(now, datetime.fromisoformat(s["at"]))
            _tick(c, pump, now)
            now += timedelta(minutes=10)
            _tick(c, pump, now)
        assert pump.log and pump.vals[ent] == step["value"] == changed   # test faktycznie zapisał wariant
        now += timedelta(minutes=3)
        _tick(c, pump, now)
        now += timedelta(minutes=1)
        if how == "abort":
            assert ex.abort(c, SETTINGS, now, writer=pump.writer, notify=pump.notify)["ok"]
        else:
            assert ex.recover_on_start(c, SETTINGS, now, writer=pump.writer, notify=pump.notify)["status"] == ex.ABORTED
        assert pump.vals[ent] == base
        assert {e for e, _ in pump.log} == {ent}
        assert _test(c)["status"] == ex.ABORTED


def test_overview_shows_new_definitions_with_block_reason(conn, monkeypatch):
    pump = _ent_pump(monkeypatch)
    _add_def(conn, _fixture("ah_delay_ab"))
    data = ex.overview(conn, {**SETTINGS, "g13_peak_enabled": True}, T0, pump.get_state, pump.get_numeric, workday)
    card = next(k for k in data["kinds"] if k["key"] == "ah_delay_ab")
    assert card["blocked"] is None                                                      # G13 nie blokuje slot52/CWU
    overlay = {k: v for k, v in PREHEAT.items() if k != "coexist"} | {"key": "preheat_no_coexist"}
    _add_def(conn, overlay)
    data = ex.overview(conn, {**SETTINGS, "g13_peak_enabled": True}, T0, pump.get_state, pump.get_numeric, workday)
    assert "Szczyt G13" in next(k for k in data["kinds"] if k["key"] == "preheat_no_coexist")["blocked"]


# ── G13 × test krzywej/P0/slot52/dhw: granice okna, doby bez szczytu, stan G13, unieważnianie ─────────────────

def _g13_state(conn, value):
    from heiko_predictive_control import g13_exec
    dbm.set_setting(conn, g13_exec.STATE_KEY, value)


@pytest.mark.parametrize("hour,minute,ok", [(12, 39, True), (12, 40, True), (12, 41, False), (20, 59, False), (21, 0, True)])
def test_curve_write_test_window_boundaries_g13(conn, hour, minute, ok):
    _g13_feed(conn)
    # zapis: kroki w t0 i t0+10 min, potwierdzenie +10 min → koniec t0+20; okno od 13:00, więc ostatni start to 12:40
    res = _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, hour, minute), settings=G13_ON)
    assert res["ok"] is ok, res
    if not ok:
        assert "13:00–21:00" in res["error"]


def test_curve_write_test_starts_on_day_without_peak(conn):
    _g13_feed(conn, window=(0, 0))                                             # feed jest, żadnej godziny evening_peak
    assert _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, 14, 0), settings=G13_ON)["ok"]


def test_curve_write_test_g13_disabled_ignores_window(conn):
    _g13_feed(conn)
    off = {**SETTINGS, "g13_peak_enabled": False}
    assert _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, 14, 0), settings=off)["ok"]


def test_curve_write_test_across_midnight_needs_next_day_feed(conn):
    _g13_feed(conn, days=[7])                                                  # tylko doba startu
    res = _start(conn, Pump(), "zapis", now=datetime(2026, 10, 7, 23, 55), settings=G13_ON)
    assert res["ok"] is False and "nie znam okna" in res["error"] and "08.10" in res["error"]


@pytest.mark.parametrize("state,shift,ok", [({"base": 0.0}, 0.04, True), ({"base": 0.0}, 0.05, False),
                                            ({}, -3.0, True), ({"base": None}, -3.0, True)])
def test_curve_write_test_holds_shift_threshold(conn, state, shift, ok):
    _g13_feed(conn)
    _g13_state(conn, state)
    res = _start(conn, Pump(shift=shift), "zapis", now=datetime(2026, 10, 7, 21, 30), settings=G13_ON)
    assert res["ok"] is ok, res
    if not ok:
        assert "trzyma" in res["error"]


@pytest.mark.parametrize("target", ["p0", "slot52", "dhw"])
def test_non_curve_targets_blocked_when_g13_holds_shift_unless_coexist(conn, monkeypatch, target):
    from heiko_predictive_control import g13_exec
    if target == "p0":
        _d4b(conn)
        defn = BUILTIN["p0_ab"]
    else:
        defn = _fixture("ah_delay_ab" if target == "slot52" else "dhw_setpoint_ab")

    def attempt(key, shift, state, coexist=False):
        d = {**defn, "key": key}
        d = {**d, "coexist": ["g13_peak"]} if coexist else {k: v for k, v in d.items() if k != "coexist"}
        _add_def(conn, d)
        pump = _ent_pump(monkeypatch)
        if target == "p0":
            pump.curve = "on"
            states = [{"entity_id": RUN, "state": "1"}, {"entity_id": STOP, "state": "6"}]
            monkeypatch.setattr(ex.ha_client, "get_all_states", lambda: states)
        pump.shift = shift
        if state is not None:
            _g13_state(conn, state)
        res = _start(conn, pump, key, settings=G13_ON)
        if res["ok"]:
            ex.abort(conn, G13_ON, T0, writer=pump.writer, notify=pump.notify)
        return res

    blocked = attempt("t_held", -3.0, {"base": 0.0})
    assert blocked["ok"] is False and "Szczyt G13 trzyma" in blocked["error"]
    assert attempt("t_coexist", -3.0, {"base": 0.0}, coexist=True)["ok"]       # coexist = brak kontroli
    assert attempt("t_equal", 0.0, {"base": 0.0})["ok"]                        # shift == base
    conn.execute("DELETE FROM settings WHERE key = ?", (g13_exec.STATE_KEY,))
    conn.commit()
    assert attempt("t_nostate", -3.0, None)["ok"]                              # bez stanu


@pytest.mark.parametrize("bad", ["uszkodzony", ["base", 0.0]])
def test_corrupt_g13_state_is_ignored(conn, bad):
    _g13_feed(conn)
    _g13_state(conn, bad)
    assert ex.read_g13_state(conn) == {}
    pump = Pump(shift=-3.0)
    data = ex.overview(conn, G13_ON, datetime(2026, 10, 7, 21, 30), pump.get_state, pump.get_numeric, workday)
    assert next(k for k in data["kinds"] if k["key"] == "zapis")["blocked"] is None
    assert _start(conn, pump, "zapis", now=datetime(2026, 10, 7, 21, 30), settings=G13_ON)["ok"]


def test_g13_yield_test_frozen_def_variants(conn):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline, def_json) VALUES ('stary', ?, ?, '[]', 0, NULL)",
                 (ex.RUNNING, "2026-10-07T10:00:00"))
    conn.commit()
    assert ex.g13_yield_test(conn) is not None                                  # brak zamrożonej definicji → G13 pauzuje
    conn.execute("UPDATE tests SET def_json = ?", (json.dumps({**BUILTIN["zapis"], "coexist": ["g13_peak"]}),))
    conn.commit()
    assert ex.g13_yield_test(conn) is not None                                  # cel curve + coexist → nadal pauzuje
    conn.execute("UPDATE tests SET def_json = ?", (json.dumps({**BUILTIN["p0_ab"], "coexist": ["g13_peak"]}),))
    conn.commit()
    assert ex.g13_yield_test(conn) is None


def test_overlay_floor_cost_waits_for_nightly_heating_runs(conn):
    defn = dict(PREHEAT, key="night_floor", measures=[{"name": "floor_cost", "window": "00:00→00:00"}],
                verdict=dict(PREHEAT["verdict"], primary="floor_cost", guards=[]))
    _add_def(conn, defn)
    pump = Pump(curve="on")
    assert _start(conn, pump, "night_floor")["ok"]
    row = _test(conn)
    end = engine.end_at(engine.frozen_def(row), json.loads(row["arms_json"]))
    assert end.hour == 0
    assert _tick(conn, pump, end + timedelta(minutes=10))["status"] == ex.RUNNING    # przed zapisem przebiegów 00:30
    assert _tick(conn, pump, end + timedelta(minutes=45))["status"] == ex.DONE


def test_overlay_dhw_cycle_waits_for_nightly_dhw_log(conn):
    defn = dict(PREHEAT, key="night_dhw", measures=["dhw_cycle"],
                verdict=dict(PREHEAT["verdict"], primary="dhw_cycle", guards=[]))
    _add_def(conn, defn)
    pump = Pump(curve="on")
    assert _start(conn, pump, "night_dhw")["ok"]
    row = _test(conn)
    end = engine.end_at(engine.frozen_def(row), json.loads(row["arms_json"]))
    assert end.hour == 0
    assert _tick(conn, pump, end + timedelta(minutes=10))["status"] == ex.RUNNING    # przed zapisem cykli 00:25
    assert _tick(conn, pump, end + timedelta(minutes=44))["status"] == ex.RUNNING
    assert _tick(conn, pump, end + timedelta(minutes=45))["status"] == ex.DONE


def test_dhw_cycle_writing_test_waits_for_last_day_log(conn, monkeypatch):
    defn = dict(_fixture("dhw_setpoint_ab"), measures=["dhw_cycle"],
                verdict=dict(_fixture("dhw_setpoint_ab")["verdict"], primary="dhw_cycle", guards=[]))
    _add_def(conn, defn)
    pump = _ent_pump(monkeypatch)
    _run(conn, pump, "dhw_setpoint_ab", DHW_ENT)
    row = _test(conn)
    assert row["status"] == ex.RUNNING and row["step"] == len(json.loads(row["schedule"]))
    end = engine.end_at(engine.frozen_def(row), json.loads(row["arms_json"]))
    base = pump.vals[DHW_ENT]
    at_0010 = end + timedelta(minutes=10)
    assert _tick(conn, pump, at_0010)["status"] == ex.RUNNING
    pump.vals[DHW_ENT] = 45.0 if base != 45.0 else 50.0                 # ręczna zmiana nastawy CWU w oknie czekania
    out = _tick(conn, pump, at_0010 + timedelta(minutes=5))
    assert out["status"] == ex.RUNNING and out["waiting"] == "zapis cykli CWU"
    calls = len(pump.calls)
    assert _tick(conn, pump, end + timedelta(minutes=45))["status"] == ex.DONE      # zmiana nadal trwa
    assert len(pump.calls) == calls                                                 # i nie jest nadpisywana


def test_overlay_floor_cost_window_past_midnight_waits_for_next_log(conn):
    _add_def(conn, dict(PREHEAT, key="noon_floor"))                      # okno 13:00→13:00
    pump = Pump(curve="on")
    assert _start(conn, pump, "noon_floor")["ok"]
    row = _test(conn)
    end = engine.end_at(engine.frozen_def(row), json.loads(row["arms_json"]))
    ready = datetime.combine(end.date() + timedelta(days=1), datetime.min.time()) + timedelta(minutes=45)
    assert end.hour == 13
    assert _tick(conn, pump, end + timedelta(minutes=5))["status"] == ex.RUNNING     # po północy brak jeszcze runów
    assert _tick(conn, pump, ready - timedelta(minutes=1))["status"] == ex.RUNNING
    assert _tick(conn, pump, ready)["status"] == ex.DONE


@pytest.mark.parametrize("confirmed,status", [(True, ex.RUNNING), (False, ex.ABORTED)])
def test_restart_while_waiting_for_dhw_log(conn, monkeypatch, confirmed, status):
    defn = dict(_fixture("dhw_setpoint_ab"), measures=["dhw_cycle"],
                verdict=dict(_fixture("dhw_setpoint_ab")["verdict"], primary="dhw_cycle", guards=[]))
    _add_def(conn, defn)
    pump = _ent_pump(monkeypatch)
    _run(conn, pump, "dhw_setpoint_ab", DHW_ENT)
    assert _test(conn)["status"] == ex.RUNNING
    if not confirmed:
        conn.execute("UPDATE pump_writes SET confirmed_at = NULL")
    end = engine.end_at(engine.frozen_def(_test(conn)), json.loads(_test(conn)["arms_json"]))
    ex.recover_on_start(conn, SETTINGS, end + timedelta(minutes=10), writer=pump.writer, notify=pump.notify)
    assert _test(conn)["status"] == status


# ── ogon_ab: plan dób w UI i ostrzeżenie o dobach A bez cięcia ──────────────────────────────────────────────

def test_overlay_test_exposes_arms_by_day_in_card_and_active(conn):
    pump = Pump()
    card = next(k for k in ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)["kinds"]
                if k["key"] == "ogon_ab")
    assert card["schedule"] == [] and len(card["arms_by_day"]) == 14
    assert _start(conn, pump, "ogon_ab")["ok"]
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert data["active"]["arms_by_day"] == json.loads(_test(conn)["arms_json"])
    assert data["history"][0]["arms_by_day"] == data["active"]["arms_by_day"]


def _tail_cut_at(conn, day):
    conn.execute("INSERT INTO pump_writes (ts, entity_id, old, new, ok, confirmed_at) VALUES (?, ?, 4, ?, 1, ?)",
                 (f"{day}T03:00:00", ex.MODE_WRITE_ID, ex.MODE_CODES["dhw"], f"{day}T03:01:00"))
    conn.commit()


def _tail_result(conn, cut_days):
    assert _start(conn, Pump(), "ogon_ab")["ok"]
    arms = json.loads(_test(conn)["arms_json"])
    a_days = sorted(d for d, arm in arms.items() if arm == "A")
    for day in a_days[:cut_days]:
        _tail_cut_at(conn, day)
    row = _test(conn)
    end = engine.end_at(engine.frozen_def(row), arms) + timedelta(days=1)
    return engine.result(conn, SETTINGS, row, end), a_days, row


def test_tail_result_warns_about_a_days_without_cut(conn):
    result, a_days, row = _tail_result(conn, cut_days=5)
    assert len(a_days) == 7
    last_two = ", ".join(date.fromisoformat(d).strftime("%d.%m") for d in a_days[5:])
    idle = [w for w in result["warnings"] if "odcięcia ogona" in w]     # fixture bez temperatur: kWh/HDD pomija wszystkie doby
    assert idle == [f"Wariant A: 2 z 7 dób bez odcięcia ogona ({last_two})"]
    message = engine.done_message(engine.frozen_def(row), row, result)
    assert f"Uwaga: {idle[0]}." in message


def test_tail_result_without_warning_when_every_a_day_cut(conn):
    result, _, row = _tail_result(conn, cut_days=7)
    assert not [w for w in result.get("warnings", []) if "odcięcia ogona" in w]
    assert "odcięcia ogona" not in engine.done_message(engine.frozen_def(row), row, result)


# ── wersja miary ─────────────────────────────────────────────────────────────────────────────────────────────

def test_new_results_carry_measure_version_for_floor_cost_and_kwh_hdd(conn):
    result, _, _ = _tail_result(conn, cut_days=7)
    for arm in result["arms"].values():
        versions = {name: m.get("measure_version") for name, m in arm["measures"].items()}
        assert versions.pop("floor_cost") == 2 and versions.pop("kwh_hdd") == 2
        assert set(versions.values()) == {None}


def test_stored_result_without_measure_version_is_shown_unchanged(conn):
    old = {"arms": {arm: {"days": 1, "outdoor_c": 4.0, "value": value, "n": 1, "measures": {
        "kwh_hdd": {"value": value, "n": 1, "per_day": [{"day": "2026-09-01", "value": value}]},
        "floor_cost": {"value": 3.0, "n": 1, "per_day": []}}} for arm, value in (("A", 2.0), ("B", 2.5))},
        "test": {}, "verdict": {"winner": "A", "gain": 0.5, "confidence": "niska", "reason": "x", "outdoor_c": 4.0}}
    conn.execute("INSERT INTO tests (kind, status, started, ended, schedule, baseline, def_key, def_json, result) "
                 "VALUES ('ogon_ab', ?, '2026-09-01T10:00:00', '2026-09-03T00:45:00', '[]', 0, 'ogon_ab', ?, ?)",
                 (ex.DONE, json.dumps(BUILTIN["ogon_ab"]), json.dumps(old)))
    conn.commit()
    pump = Pump()
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert data["history"][0]["result"] == old


# ── slot 12: max czas pracy sprężarki na minimalnych obrotach ───────────────────────────────────────────────

SLOT12_ENT = "number.heiko_heat_pump_max_compressor_run_time_at_min_speed"


def _slot12_pump(monkeypatch, value=5.0, present=True):
    monkeypatch.setattr(ex.ha_client, "get_all_states",
                        lambda: [{"entity_id": SLOT12_ENT, "state": "5"}] if present else [])
    pump = Pump(curve="off")
    pump.vals[SLOT12_ENT] = value
    return pump


def test_writes_target_slot12_and_to_steps_validate():
    from heiko_predictive_control.testkit.builtin import BUILTIN
    assert engine.writes_target(BUILTIN["slot12_ab"]) == ("slot12", None)
    mixed = {"arms": {"A": {"writes": [{"param": "slot12", "value": 5}, {"param": "dhw", "value": 40}]}}}
    assert "tylko jedną nastawę" in engine.writes_target(mixed)[1]
    assert engine.to_steps([{"at": "a", "param": "slot12", "value": 60.0}]) == [{"at": "a", "value": 60.0}]
    assert engine.validate_steps([{"at": "a", "value": 60.0}, {"at": "b", "value": 5.0}], 5.0, "slot12") is None
    assert "poza dozwolonymi regułami nastawy slot12" in engine.validate_steps(
        [{"at": "a", "value": 61.0}, {"at": "b", "value": 5.0}], 5.0, "slot12")
    assert "nie kończy się powrotem" in engine.validate_steps([{"at": "a", "value": 60.0}], 5.0, "slot12")


def test_slot12_ab_starts_with_base_and_60_and_returns_to_base(conn, monkeypatch):
    pump = _slot12_pump(monkeypatch)
    res = _start(conn, pump, "slot12_ab")
    assert res["ok"], res
    test = _test(conn)
    values = [s["value"] for s in json.loads(test["schedule"])]
    assert set(values) == {5.0, 60.0} and values[-1] == 5.0 and test["baseline"] == 5.0
    assert pump.calls == []
    assert ex.single_entity("slot12", SETTINGS) == SLOT12_ENT


def test_slot12_ab_blocked_without_entity(conn, monkeypatch):
    pump = _slot12_pump(monkeypatch, present=False)
    res = _start(conn, pump, "slot12_ab")
    assert res["ok"] is False and "slot 12" in res["error"]


def test_slot12_ab_full_run_writes_only_slot12_and_returns_to_5(conn, monkeypatch):
    pump = _slot12_pump(monkeypatch)
    _run(conn, pump, "slot12_ab", SLOT12_ENT)
    for _ in range(3):
        _tick(conn, pump, T0 + timedelta(days=30))
    assert pump.calls and {e for e, _ in pump.log} == {SLOT12_ENT}
    assert 60.0 in [v for _, v in pump.log] and pump.vals[SLOT12_ENT] == 5.0
    assert {r["entity_id"] for r in conn.execute("SELECT entity_id FROM pump_writes")} == {SLOT12_ENT}
    assert _test(conn)["status"] == ex.DONE, _test(conn)["abort_reason"]


def test_slot12_manual_change_aborts_without_write(conn, monkeypatch):
    pump = _slot12_pump(monkeypatch)
    assert _start(conn, pump, "slot12_ab")["ok"]
    first = datetime.fromisoformat(json.loads(_test(conn)["schedule"])[0]["at"])
    pump.vals[SLOT12_ENT] = 7.0                              # ręczna zmiana na panelu przed krokiem
    res = _tick(conn, pump, max(T0, first))
    assert res["status"] == ex.ABORTED and "slot 12" in _test(conn)["abort_reason"]
    assert pump.calls == []


def test_slot12_ab_start_blocked_when_base_is_already_60(conn, monkeypatch):
    pump = _slot12_pump(monkeypatch, value=60.0)             # A == B: test nie miałby kontrastu
    res = _start(conn, pump, "slot12_ab")
    assert res["ok"] is False and "60" in res["error"] and "slot 12" in res["error"]
    assert conn.execute("SELECT COUNT(*) FROM tests").fetchone()[0] == 0


def test_floor_cost_makes_writing_test_wait_for_nightly_log():
    """floor_cost (przebiegi podłogówki 00:30) czeka na nocny dziennik tak samo jak dhw_cycle (cykle CWU)."""
    from heiko_predictive_control.testkit.builtin import BUILTIN
    assert engine.needs_dhw_log(BUILTIN["slot12_ab"]) is True
    assert engine.needs_dhw_log({"measures": ["kwh_day"]}) is False
    assert engine.needs_dhw_log({"measures": ["dhw_cycle"]}) is True


# ── H2/7: przerwa w działaniu add-onu jako ostrzeżenie w wyniku ─────────────────────────────────────────────────
def test_restarted_write_test_finishes_with_gap_warning(conn):
    pump = Pump()
    _start(conn, pump)
    _tick(conn, pump, T0)
    _tick(conn, pump, T0 + timedelta(minutes=5))
    ex.note_boot(conn, T0 + timedelta(minutes=12))
    assert ex.recover_on_start(conn, SETTINGS, T0 + timedelta(minutes=12), pump.writer, pump.notify) is None
    for m in (13, 15):
        out = _tick(conn, pump, T0 + timedelta(minutes=m))
    assert out["status"] == ex.DONE
    assert json.loads(_test(conn)["result"])["warnings"] == ["Przerwa w działaniu add-onu: 07.10 10:05–10:12"]
    assert dbm.get_setting(conn, ex.ALIVE_KEY) is None and dbm.get_setting(conn, ex.RESUME_KEY) is None
    assert dbm.get_setting(conn, ex.GAPS_KEY) is None                     # wynik policzony przed sprzątaniem


def test_gap_warning_follows_other_warnings_and_ignores_other_tests(conn):
    result, _, row = _tail_result(conn, cut_days=5)
    end = datetime(2026, 11, 1, 2, 0)
    gaps = [["2026-10-08T23:50:00", "2026-10-09T00:10:00"]]
    dbm.set_setting(conn, ex.GAPS_KEY, {"test_id": row["id"] + 1, "gaps": gaps})
    assert engine.result(conn, SETTINGS, row, end)["warnings"] == result["warnings"]
    dbm.set_setting(conn, ex.GAPS_KEY, {"test_id": row["id"], "gaps": gaps})
    warnings = engine.result(conn, SETTINGS, row, end)["warnings"]
    assert warnings == [*result["warnings"], "Przerwa w działaniu add-onu: 08.10 23:50–09.10 00:10"]


@pytest.mark.parametrize("key,result", [
    ("p0_ab", {"verdict": None}),
    ("p0_ab", {"verdict": "5/5", "gain_c": 0.4, "confidence": "wysoka"}),
    ("bezwladnosc", {}),
    ("zapis", {}),
])
def test_done_message_of_builtins_carries_gap_warning(key, result):
    warning = "Przerwa w działaniu add-onu: 07.10 10:05–10:12"
    plain = engine.done_message(BUILTIN[key], {"kind": key}, result)
    assert engine.done_message(BUILTIN[key], {"kind": key}, {**result, "warnings": [warning]}) == f"{plain} Uwaga: {warning}."


def test_skipped_hdd_days_warning_per_arm_without_verdict_change():
    arms = {"B": {"measures": {"kwh_hdd": {"skipped": 1, "skipped_days": ["2026-10-14"]}}},
            "A": {"measures": {"kwh_hdd": {"skipped": 2, "skipped_days": ["2026-10-09", "2026-10-10"]}}},
            "C": {"measures": {"kwh_hdd": {"skipped": 0, "skipped_days": []}}}}
    assert engine._skipped_hdd_warnings(arms) == [
        "Wariant A: pominięto 2 dób w kWh/HDD (09.10, 10.10; za ciepło albo za mało danych o temperaturze)",
        "Wariant B: pominięto 1 dób w kWh/HDD (14.10; za ciepło albo za mało danych o temperaturze)"]
    assert engine._skipped_hdd_warnings({"A": {"measures": {}}}) == []


# ── 0.39 E2/6: test ogona bez żadnego cięcia ────────────────────────────────────────────────────────────────

def _tail_result_with_temps(conn, cut_days):
    """Jak `_tail_result`, ale z temperaturami i energią, żeby werdykt kWh/HDD w ogóle był do policzenia."""
    assert _start(conn, Pump(), "ogon_ab")["ok"]
    arms = json.loads(_test(conn)["arms_json"])
    for iso, arm in arms.items():
        for i in range(96):
            conn.execute("INSERT INTO cycles (ts, loop, active_profile, write_enabled, outdoor_temp_c) "
                         "VALUES (?, 'heiko', 'ekonomia', 0, 4)",
                         ((datetime.fromisoformat(iso) + timedelta(minutes=15 * i)).isoformat(),))
        conn.execute("INSERT INTO daily_summary (day, topic, data) VALUES (?, 'energy', ?)",
                     (iso, json.dumps({"kwh": 10.0 if arm == "A" else 20.0})))
    for day in sorted(d for d, arm in arms.items() if arm == "A")[:cut_days]:
        _tail_cut_at(conn, day)
    row = _test(conn)
    end = engine.end_at(engine.frozen_def(row), arms) + timedelta(days=1)
    return engine.result(conn, SETTINGS, row, end)


def test_tail_result_without_any_cut_has_no_verdict(conn, monkeypatch):
    monkeypatch.setattr(ex, "_day_kwh", lambda c, s, d, n: {r["day"]: json.loads(r["data"])["kwh"] for r in c.execute(
        "SELECT day, data FROM daily_summary")}.get(d.isoformat()))
    result = _tail_result_with_temps(conn, cut_days=0)
    verdict = result["verdict"]
    assert (verdict["winner"], verdict["confidence"]) == (None, None)
    assert verdict["reason"] == "w żadnej dobie wariantu A nie odcięto ogona"
    assert any("7 z 7 dób bez odcięcia ogona" in w for w in result["warnings"])
    story = engine.explain(engine.frozen_def(_test(conn)), result, {})
    assert story["headline"].startswith("Bez zalecenia: w żadnej dobie wariantu A nie odcięto ogona.")


@pytest.mark.parametrize("a_cuts,b_cuts,dropped", [(2, 0, None), (0, 0, "A")])
def test_tail_without_cut_when_both_arms_cut(a_cuts, b_cuts, dropped):
    """Dwa warianty z włączonym odcinaniem (np. różne opóźnienie): jeden bez cięć to nadal porównanie."""
    defn = {"arms": {a: {"overrides": {"tail_cut_enabled": True}} for a in "AB"}}
    arms = {a: {"measures": {"tail_cuts": {"per_day": [{"day": "2026-12-01", "value": n}]}}}
            for a, n in (("A", a_cuts), ("B", b_cuts))}
    assert engine._arm_without_cut(defn, arms) == dropped


def test_tail_result_with_some_cuts_keeps_verdict(conn, monkeypatch):
    monkeypatch.setattr(ex, "_day_kwh", lambda c, s, d, n: {r["day"]: json.loads(r["data"])["kwh"] for r in c.execute(
        "SELECT day, data FROM daily_summary")}.get(d.isoformat()))
    assert _tail_result_with_temps(conn, cut_days=1)["verdict"]["winner"] == "A"


# ── 0.39 E2/17: uszkodzona definicja trwającego testu ───────────────────────────────────────────────────────

BROKEN = ["{nie json", "[1, 2]"]


def _corrupt(conn, raw):
    conn.execute("UPDATE tests SET def_json = ? WHERE id = ?", (raw, _test(conn)["id"]))
    conn.commit()


def _started_and_written(conn, key="zapis"):
    pump = Pump()
    assert _start(conn, pump, key)["ok"]
    assert _tick(conn, pump, T0)["wrote"] == 1.0
    return pump


@pytest.mark.parametrize("raw", BROKEN)
def test_frozen_def_of_broken_json_falls_back_to_legacy(conn, raw):
    _started_and_written(conn)
    _corrupt(conn, raw)
    assert engine.frozen_def(_test(conn)) == {**BUILTIN["zapis"], "corrupt": True}


def _check_restored(conn, pump):
    test = _test(conn)
    assert test["status"] == ex.ABORTED
    defn = json.loads(test["def_json"])
    assert engine.writes_target(defn) == ("curve", None)
    assert pump.shift == 0.0 and len(pump.calls) == 2 and len(pump.notes) == 1
    for minute in (12, 20, 90):
        _tick(conn, pump, T0 + timedelta(minutes=minute))
    assert len(pump.notes) == 1 and len(pump.calls) == 2
    assert dbm.get_setting(conn, ex.PENDING_RESTORE_KEY) is None


@pytest.mark.parametrize("raw", BROKEN)
def test_tick_aborts_and_restores_test_with_broken_definition(conn, raw):
    pump = _started_and_written(conn)
    _corrupt(conn, raw)
    _tick(conn, pump, T0 + timedelta(minutes=5))
    _check_restored(conn, pump)


def test_abort_button_restores_test_with_broken_definition(conn):
    pump = _started_and_written(conn)
    _corrupt(conn, BROKEN[0])
    assert ex.abort(conn, SETTINGS, T0 + timedelta(minutes=5), writer=pump.writer, notify=pump.notify,
                    get_numeric=pump.get_numeric)["ok"]
    _check_restored(conn, pump)


def test_recover_on_start_restores_test_with_broken_definition(conn):
    pump = _started_and_written(conn)
    _corrupt(conn, BROKEN[0])
    boot = T0 + timedelta(minutes=8)
    ex.note_boot(conn, boot)
    assert ex.recover_on_start(conn, SETTINGS, boot, pump.writer, pump.notify, pump.get_numeric)["status"] == ex.ABORTED
    _check_restored(conn, pump)


def test_broken_definition_does_not_overwrite_manual_change(conn):
    pump = _started_and_written(conn)
    _corrupt(conn, BROKEN[0])
    pump.shift = -2.0
    _tick(conn, pump, T0 + timedelta(minutes=5))
    assert _test(conn)["status"] == ex.ABORTED and "ręczna" in _test(conn)["abort_reason"]
    assert pump.shift == -2.0 and len(pump.calls) == 1 and len(pump.notes) == 1


def test_broken_definition_without_writes_just_ends(conn):
    pump = Pump()
    assert _start(conn, pump)["ok"]
    _corrupt(conn, BROKEN[0])
    _tick(conn, pump, T0)
    assert _test(conn)["status"] == ex.ABORTED and pump.calls == [] and len(pump.notes) == 1
    _tick(conn, pump, T0 + timedelta(minutes=5))
    assert len(pump.notes) == 1


def test_broken_p0_definition_restores_both_parameters(conn):
    pump = Pump(curve="on")
    _d4b(conn)
    assert _start(conn, pump, "p0_ab")["ok"]
    for step in json.loads(_test(conn)["schedule"]):
        at = datetime.fromisoformat(step["at"]) + timedelta(minutes=1)
        _tick(conn, pump, at)
        if pump.calls:
            break
    _corrupt(conn, BROKEN[1])
    _tick(conn, pump, at + timedelta(minutes=5))
    defn = json.loads(_test(conn)["def_json"])
    assert {w["param"] for w in defn["arms"]["A"]["writes"]} == {"p0_run", "p0_stop"}
    assert _test(conn)["status"] == ex.ABORTED and (pump.vals[RUN], pump.vals[STOP]) == (1.0, 6.0)


@pytest.mark.parametrize("raw", BROKEN)
def test_broken_definition_does_not_break_g13_tail_or_panel(conn, raw):
    pump = _started_and_written(conn)
    _corrupt(conn, raw)
    assert ex.writing_test(conn)["id"] == _test(conn)["id"]
    assert ex.g13_yield_test(conn)["id"] == _test(conn)["id"]
    assert engine.active_overlay(conn, T0) is None
    data = ex.overview(conn, SETTINGS, T0, pump.get_state, pump.get_numeric, workday)
    assert data["active"]["target"] is not None and data["history"]


P0_WEATHER_RESULT = {"verdict": "5/5", "gain_c": 0.4, "confidence": "wysoka", "extra_kwh_day": 2.14,
                     "variants": {"1/6": {"days": 3, "outdoor_c": 6.0}, "5/5": {"days": 3, "outdoor_c": 5.2}}}
BALANCE = {"reliable": True, "tb_c": 14.0, "slope_kwh_k": 1.75}


def test_p0_done_message_carries_weather_correction():
    message = engine.done_message(BUILTIN["p0_ab"], {"kind": "p0_ab"}, P0_WEATHER_RESULT, balance=BALANCE)
    assert "koszt +2.14 kWh/dobę, po korekcie o pogodę +0.74 kWh/dobę" in message and "pewność niska" in message


def test_p0_history_carries_weather_adjust_from_report(conn):
    analysis.save_report(conn, {"created": "2026-10-04T04:50", "balance": BALANCE})
    _row(conn, "p0_ab", P0_WEATHER_RESULT)
    data = ex.overview(conn, SETTINGS, T0, Pump().get_state, Pump().get_numeric, lambda d: True)
    assert data["history"][0]["weather_adjust"] == \
        {"adjusted": True, "weather_kwh_day": 1.4, "extra_adj_kwh_day": 0.74, "confidence": "niska"}
    assert data["history"][0]["result"] == P0_WEATHER_RESULT
