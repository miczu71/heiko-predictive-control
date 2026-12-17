import sqlite3
from datetime import datetime, timedelta

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import dhw_eta as eta

T0 = datetime(2026, 12, 17, 5, 0)
MODEL = {"ok": True, "source": "trace", "coef": [0.9, 0.02, -0.014, 0.1], "n_cycles": 20}


def rate(outdoor, water, ah=False):
    return eta.rate_at(MODEL, outdoor, water, ah)


def synthetic_cycle(outdoor=1.0, start=35.0, target=49.0, ah_min=None, extra=0.0):
    """Cykl z dokładnie liniowego modelu: 0–5 min spadek przez mieszanie, potem grzanie aż do celu."""
    trace = [[m, start - 1.0 * m] for m in range(6)]
    x, m = trace[-1][1], 5
    while x < target:
        x += rate(outdoor, x, ah_min is not None and m >= ah_min) + extra
        m += 1
        trace.append([m, round(x, 2)])
    return {"complete": True, "trace": trace, "outdoor_c": outdoor, "ah_tick_min": ah_min, "target_c": target,
            "duration_min": m}


def points_of(cycle, upto):
    return [(float(m), t) for m, t in cycle["trace"] if m <= upto]


def test_estimate_exact_on_model_cycle():
    c = synthetic_cycle()
    est = eta.estimate_remaining(MODEL, points_of(c, 15), 49.0, 1.0, None)
    assert est == pytest.approx(c["duration_min"] - 15, abs=1.5)


def test_estimate_corrects_when_pump_is_slower_than_model():
    slow = synthetic_cycle(extra=-0.05)
    without_obs = eta.estimate_remaining(MODEL, points_of(slow, 5), 49.0, 1.0, None)   # jeszcze bez korekty z nachylenia
    with_obs = eta.estimate_remaining(MODEL, points_of(slow, 25), 49.0, 1.0, None)
    truth = slow["duration_min"]
    assert abs(25 + with_obs - truth) < abs(5 + without_obs - truth)


def test_estimate_zero_when_target_reached():
    assert eta.estimate_remaining(MODEL, [(10.0, 48.9)], 49.0, 1.0, None) == 0.0


def test_estimate_without_model_uses_observed_slope_or_none():
    pts = [(float(m), 30.0 + 0.5 * (m - 5)) for m in range(5, 15)]
    assert eta.estimate_remaining(None, pts, 49.0, 1.0, None) == pytest.approx((49.0 - pts[-1][1]) / 0.5, rel=0.05)
    assert eta.estimate_remaining(None, [(2.0, 40.0)], 49.0, 1.0, None) is None
    assert eta.estimate_remaining({"ok": False}, pts[:2], 49.0, 1.0, None) is None


def test_estimate_in_first_minutes_accounts_for_mixing_drop():
    c = synthetic_cycle(start=45.0)
    early = eta.estimate_remaining(MODEL, [(0.0, 45.0), (1.0, 44.0)], 49.0, 1.0, None)
    naive = eta.estimate_remaining(MODEL, [(5.0, 45.0)], 49.0, 1.0, None) + 4.0     # start z 45 °C bez uwzględnienia spadku
    assert early > naive                         # spodziewany spadek do ~36 °C wydłuża czas
    assert 0 < early < 300 and c["duration_min"] > 5


def test_ah_entry_raises_rate_and_shortens_estimate():
    pts = [(float(m), 38.0 + 0.4 * (m - 5)) for m in range(5, 16)]
    base = eta.estimate_remaining(MODEL, pts, 49.0, 1.0, None)
    with_ah = eta.estimate_remaining(MODEL, pts, 49.0, 1.0, 10.0)
    assert with_ah != base


def test_fit_recovers_coefficients_from_trace_cycles():
    cycles = [synthetic_cycle(outdoor=o, start=s, ah_min=a)
              for o, s, a in [(-5, 30, None), (0, 35, 25), (5, 40, None), (-2, 28, 20), (8, 42, None), (3, 33, 22),
                              (-8, 31, None), (10, 38, 15), (1, 36, None), (-3, 29, 30)]]
    model = eta.fit_trace_model(cycles)
    assert model["ok"] and model["source"] == "trace" and model["n_cycles"] == 10
    for got, want in zip(model["coef"], MODEL["coef"]):
        assert got == pytest.approx(want, abs=0.01)


def test_fit_falls_back_without_enough_traces_and_reports_reason():
    assert eta.fit_trace_model([synthetic_cycle()])["ok"] is False
    seg = [{"outdoor_c": o, "hp_water_mid_c": w, "hp_rate_c_min": 0.6 + 0.01 * o - 0.004 * w, "hp_kw": 2.0 + 0.05 * o}
           for o in (0, 5, 10, 15) for w in (35, 45, 55)]
    fb = eta.fit_trace_model(seg)
    assert fb["ok"] and fb["source"] == "hp_segments" and fb["coef"][3] == 0.0


def test_tracker_detects_start_end_and_ah_entry():
    tr = eta.Tracker()
    assert tr.update(T0, False, 40.0, 100.0) is None
    assert tr.update(T0 + timedelta(minutes=1), True, 40.0, 100.0) == "start"
    assert tr.update(T0 + timedelta(minutes=2), True, 39.0, 100.0) is None and tr.ah_min is None
    tr.update(T0 + timedelta(minutes=12), True, 41.0, 101.0)
    assert tr.ah_min == pytest.approx(11.0)
    assert tr.update(T0 + timedelta(minutes=30), False, 49.0, 101.0) == "end"
    assert tr.finish() == T0 + timedelta(minutes=1) and tr.start is None and tr.points == []


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    dbm.migrate(c)
    return c


def log_cycle(conn, start, predicted_vs_actual, reached=True):
    """predicted_vs_actual: lista (przewidziane minuty do końca, faktyczne minuty do końca)."""
    end = start + timedelta(minutes=60)
    for i, (pred, actual) in enumerate(predicted_vs_actual):
        ts = end - timedelta(minutes=actual) + timedelta(seconds=i)
        eta.log_estimate(conn, start, ts, pred)
    eta.close_cycle(conn, start, end, reached)


def test_calibration_learns_bias_and_corrects_estimates(conn):
    for d in range(6):
        log_cycle(conn, T0 - timedelta(days=d + 1), [(32.0 + i, 25.0 + i) for i in range(5)])   # zawyża o 7 min w koszyku 20–40
    calib = eta.calibrate(conn, T0)
    b = calib["buckets"]["20-40"]
    assert b["applied"] and b["bias"] == pytest.approx(7.0) and b["mae"] == pytest.approx(7.0)
    assert eta.apply_calibration(32.0, calib) == pytest.approx(25.0)
    assert eta.apply_calibration(5.0, calib) == 5.0                    # inny koszyk bez próby nie koryguje
    assert eta.apply_calibration(3.0, None) == 3.0


def test_calibration_ignores_unreached_and_small_samples(conn):
    for d in range(6):
        log_cycle(conn, T0 - timedelta(days=d + 1), [(32.0, 25.0)] * 1 + [(33.0, 26.0)] * 4, reached=False)
    assert not eta.calibrate(conn, T0)["buckets"]["20-40"]["applied"]
    log_cycle(conn, T0 - timedelta(days=9), [(32.0, 25.0)])
    assert not eta.calibrate(conn, T0)["buckets"]["20-40"]["applied"]   # za mało wierszy i cykli


def test_calibration_prunes_old_rows(conn):
    log_cycle(conn, T0 - timedelta(days=60), [(20.0, 15.0)])
    eta.calibrate(conn, T0)
    assert conn.execute("SELECT COUNT(*) FROM dhw_eta_log").fetchone()[0] == 0


class FakePublisher:
    def __init__(self):
        self.values, self.attrs = [], []

    def publish_values(self, values):
        self.values.append(values["dhw_eta_end"])

    def publish_attributes(self, slug, attrs):
        self.attrs.append(attrs)


def fake_state(mode_raw, water, target=49.0, outdoor=1.0, ah=100.0):
    table = {"mode": {"state": "x", "attributes": {"raw_value": mode_raw}}, "water": {"state": str(water)},
             "target": {"state": str(target)}, "outdoor": {"state": str(outdoor)}, "ah": {"state": str(ah)}}
    return lambda ent: table.get(ent)


ENTS = {"water": "water", "target": "target", "outdoor": "outdoor", "ah": "ah"}


def test_tick_publishes_each_change_and_clears_after_end(conn):
    dbm.set_setting(conn, eta.MODEL_KEY, MODEL)
    tracker, pub = eta.Tracker(), FakePublisher()
    settings = {"heiko_working_mode_entity": "mode"}
    out = eta.tick(conn, settings, T0, tracker, ENTS, pub, get_state=fake_state(0, 40.0))     # nie CWU: czyści stary retained
    assert out is None and pub.values == [None]
    eta.tick(conn, settings, T0 + timedelta(minutes=1), tracker, ENTS, pub, get_state=fake_state(0, 40.0))
    assert pub.values == [None]                                                              # bez powtórek, gdy nic się nie zmienia
    first = eta.tick(conn, settings, T0 + timedelta(minutes=2), tracker, ENTS, pub, get_state=fake_state(1, 40.0))
    assert first and len(pub.values) == 2 and pub.values[1] is not None
    eta.tick(conn, settings, T0 + timedelta(minutes=12), tracker, ENTS, pub, get_state=fake_state(1, 41.5))
    assert len(pub.values) == 3 and pub.values[2] != pub.values[1]                           # nowa godzina → nowa publikacja
    assert pub.attrs[-1]["remaining_min"] > 0
    eta.tick(conn, settings, T0 + timedelta(minutes=39), tracker, ENTS, pub, get_state=fake_state(1, 48.8))
    eta.tick(conn, settings, T0 + timedelta(minutes=40), tracker, ENTS, pub, get_state=fake_state(0, 49.0))
    assert pub.values[-1] is None
    assert conn.execute("SELECT COUNT(*) FROM dhw_eta_log WHERE actual_end IS NOT NULL AND reached = 1").fetchone()[0] >= 2


def test_tick_ignores_missing_mode_reading(conn):
    tracker, pub = eta.Tracker(), FakePublisher()
    assert eta.tick(conn, {}, T0, tracker, ENTS, pub, get_state=lambda e: None) is None
    assert pub.values == [] and tracker.start is None


def test_tracker_seeds_start_from_mode_change_after_restart():
    tr = eta.Tracker()
    real_start = T0 - timedelta(minutes=40)
    assert tr.update(T0, True, 50.0, 100.0, since=real_start) == "start"
    assert tr.start == real_start
    tr.update(T0 + timedelta(minutes=1), True, 50.3, 100.0)
    assert tr.points[-1][0] == pytest.approx(41.0)          # minuta liczona od prawdziwego startu, bez korekty mieszania


def test_tick_logs_raw_estimate_and_clears_when_estimate_disappears(conn):
    dbm.set_setting(conn, eta.MODEL_KEY, MODEL)
    dbm.set_setting(conn, eta.CALIB_KEY, {"buckets": {b: {"bias": 3.0, "n": 99, "mae": 1, "applied": True}
                                                       for _, b in eta.BUCKETS}})
    tracker, pub = eta.Tracker(), FakePublisher()
    settings = {"heiko_working_mode_entity": "mode"}
    for minute in (0, 12):
        out = eta.tick(conn, settings, T0 + timedelta(minutes=minute), tracker, ENTS, pub, get_state=fake_state(1, 38.0 + minute * 0.5))
    logged = [r[0] for r in conn.execute("SELECT remaining_min FROM dhw_eta_log ORDER BY ts")]
    assert logged[-1] == pytest.approx(out["raw"]) and out["remaining_min"] == pytest.approx(max(0, out["raw"] - 3.0), abs=0.1)
    no_target = fake_state(1, 45.0)
    eta.tick(conn, settings, T0 + timedelta(minutes=13), tracker, {**ENTS, "target": "missing"}, pub, get_state=no_target)
    assert pub.values[-1] is None and pub.attrs[-1] == {}


def test_tick_holds_last_end_when_target_reached_but_cycle_continues(conn):
    dbm.set_setting(conn, eta.MODEL_KEY, MODEL)
    tracker, pub = eta.Tracker(), FakePublisher()
    settings = {"heiko_working_mode_entity": "mode"}
    for minute, water in ((0, 40.0), (10, 44.0), (20, 48.9)):
        eta.tick(conn, settings, T0 + timedelta(minutes=minute), tracker, ENTS, pub, get_state=fake_state(1, water))
    published = [v for v in pub.values if v]
    eta.tick(conn, settings, T0 + timedelta(minutes=21), tracker, ENTS, pub, get_state=fake_state(1, 49.0))
    assert [v for v in pub.values if v] == published         # remaining 0 → bez nowej godziny „teraz”
