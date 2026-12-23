"""E3: katalog miar testkit (`measures`): doby wariantów, miary arm/test, `evaluate`. Bez HA (atrapy)."""
import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments as ex
from heiko_predictive_control import floor_learn as fl
from heiko_predictive_control.testkit import measures as ms
from heiko_predictive_control.testkit import params
from heiko_predictive_control.testkit.measures import ArmDay

TZ = ZoneInfo("Europe/Warsaw")
SETTINGS = {"timezone": "Europe/Warsaw", "day_zone_temp_entities": "sensor.z1,sensor.z2"}
NOW = datetime(2026, 10, 20, 12, 0)
FRI = date(2026, 10, 9)


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


def ctx(conn, test=None, day_kwh=None, settings=SETTINGS):
    return ms.Ctx(conn, settings, NOW, test, day_kwh or (lambda *a: None))


def day(d, arm="A", start="00:00", hours=24):
    s = datetime.combine(d, time.fromisoformat(start))
    return ArmDay(arm, s, s + timedelta(hours=hours))


def cycle(conn, ts, outdoor=None, min_room=None, loop="heiko", **cols):
    keys = ["ts", "loop", "active_profile", "write_enabled", "outdoor_temp_c", "min_room_c", *cols]
    vals = [ts.isoformat(), loop, "komfort", 1, outdoor, min_room, *cols.values()]
    conn.execute(f"INSERT INTO cycles ({','.join(keys)}) VALUES ({','.join('?' * len(vals))})", vals)
    conn.commit()


def run(conn, start_utc, cost, complete=True, hours=1.0):
    data = {"start": start_utc.isoformat(), "end": (start_utc + timedelta(hours=hours)).isoformat(),
            "complete": complete, "cost_pln": cost}
    conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)",
                 (start_utc.isoformat(), data["end"], json.dumps(data)))
    conn.commit()


def full_day(conn, d, outdoor, n=96, step_min=15):
    """`n` kolejnych cykli doby co `step_min` minut (pełna doba co 15 min = 96)."""
    for i in range(n):
        cycle(conn, datetime.combine(d, time()) + timedelta(minutes=step_min * i, seconds=1), outdoor=outdoor)


def energy_row(conn, d, kwh=1.0):
    conn.execute("INSERT INTO daily_summary (day, topic, data) VALUES (?, 'energy', ?)",
                 (d.isoformat(), json.dumps({"kwh": kwh})))
    conn.commit()


def local_to_utc(naive):
    from datetime import timezone
    return naive.replace(tzinfo=TZ).astimezone(timezone.utc)


# --- katalog ---

def test_catalog_keys_match_params_and_scopes():
    assert set(ms.CATALOG) == set(params.MEASURES)
    assert all(m.scope in ("arm", "test") for m in ms.CATALOG.values())
    assert {n for n, m in ms.CATALOG.items() if m.scope == "test"} == {"excitation", "inertia_refit", "writes_confirmed"}


# --- doby ---

def test_arm_days_from_steps_last_step_is_not_a_day():
    steps = [{"at": "2026-10-08T00:00", "value": 1.0, "stop": 6.0}, {"at": "2026-10-09T00:00", "value": 5.0, "stop": 5.0},
             {"at": "2026-10-10T00:00", "value": 1.0, "stop": 6.0}]
    days = ms.arm_days_from_steps(steps, lambda s: ex._fmt((s["value"], s["stop"])))
    assert [(d.arm, d.start, d.end) for d in days] == [
        ("1/6", datetime(2026, 10, 8), datetime(2026, 10, 9)), ("5/5", datetime(2026, 10, 9), datetime(2026, 10, 10))]


def test_arm_days_from_plan_friday_ends_saturday_and_skipped_days_make_no_days():
    days = ms.arm_days_from_plan({"2026-10-09": "A", "2026-10-12": "B"}, "13:00→13:00")
    assert [(d.arm, d.start, d.end) for d in days] == [
        ("A", datetime(2026, 10, 9, 13), datetime(2026, 10, 10, 13)),
        ("B", datetime(2026, 10, 12, 13), datetime(2026, 10, 13, 13))]
    assert ms.arm_days_from_plan({}, "13:00→13:00") == []


# --- kowariata, kwh_day ---

def test_outdoor_covariate_mean_of_daily_means_and_none(conn):
    d1, d2 = day(date(2026, 10, 8)), day(date(2026, 10, 9))
    assert ms.outdoor_c(ctx(conn), [d1, d2]) is None
    cycle(conn, datetime(2026, 10, 8, 6), outdoor=4.0)
    cycle(conn, datetime(2026, 10, 8, 18), outdoor=6.0)
    cycle(conn, datetime(2026, 10, 9, 12), outdoor=9.0)
    cycle(conn, datetime(2026, 10, 9, 13), outdoor=99.0, loop="attic")                  # inna pętla nie liczy się
    cycle(conn, datetime(2026, 10, 10, 0), outdoor=50.0)                                 # [start, end): koniec wyłączony
    assert ms.outdoor_c(ctx(conn), [d1, d2]) == 7.0


def test_kwh_day_averages_days_with_value():
    values = {date(2026, 10, 8): 10.0, date(2026, 10, 9): 11.0, date(2026, 10, 10): None}
    seen = []

    def fake(conn, settings, d, now):
        seen.append((d, now))
        return values[d]

    out = ms.kwh_day(ms.Ctx(None, SETTINGS, NOW, None, fake), [day(d) for d in values])
    assert out == {"value": 10.5, "n": 2} and seen[0] == (date(2026, 10, 8), NOW)
    assert ms.kwh_day(ms.Ctx(None, SETTINGS, NOW, None, lambda *a: None), [day(FRI)]) == {"value": None, "n": 0}


# --- zone_spread ---

def _samples(conn, d, spread, avg=21.0, n=12):
    base = int(datetime.combine(d, time(1)).replace(tzinfo=TZ).timestamp())
    for name in ("working_mode", "sensor.z1", "sensor.z2"):
        conn.execute("INSERT OR IGNORE INTO telemetry_keys (name) VALUES (?)", (name,))
    ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM telemetry_keys")}
    for i in range(n):
        for name, v in (("working_mode", 0), ("sensor.z1", avg + spread / 2), ("sensor.z2", avg - spread / 2)):
            conn.execute("INSERT INTO telemetry (ts, key_id, value) VALUES (?, ?, ?)", (base + i * 300, ids[name], v))
    conn.commit()


def test_zone_spread_pools_days_of_variant(conn):
    _samples(conn, date(2026, 10, 8), 1.0, n=6)               # 6 próbek to za mało osobno (min. 8) — pula wariantu wystarcza
    _samples(conn, date(2026, 10, 10), 1.0, n=6)
    out = ms.zone_spread(ctx(conn), [day(date(2026, 10, 8)), day(date(2026, 10, 10))])
    assert out == {"value": 1.0, "spread_c": 1.0, "zones_avg_c": 21.0, "samples": 12, "n": 2}


def test_zone_spread_no_samples_or_no_zones(conn):
    assert ms.zone_spread(ctx(conn), [day(FRI)]) == {"value": None, "spread_c": None, "zones_avg_c": None,
                                                     "samples": 0, "n": 1}
    out = ms.zone_spread(ctx(conn, settings={"timezone": "Europe/Warsaw"}), [day(FRI)])
    assert out["value"] is None


# --- floor_cost ---

def friday_window_day():
    return ArmDay("A", datetime.combine(FRI, time(13)), datetime.combine(FRI, time(13)) + timedelta(days=1))


def test_floor_cost_friday_window_runs_into_saturday(conn):
    run(conn, local_to_utc(datetime(2026, 10, 10, 7)), 2.5)             # sobota 07:00 -> doba piątku
    run(conn, local_to_utc(datetime(2026, 10, 9, 14)), 1.25)
    run(conn, local_to_utc(datetime(2026, 10, 10, 13)), 9.0)            # sobota 13:00 -> już następna doba
    run(conn, local_to_utc(datetime(2026, 10, 9, 12)), 9.0)             # piątek 12:00 -> poprzednia doba
    out = ms.floor_cost(ctx(conn), [friday_window_day()], "13:00→13:00")
    assert out == {"value": 3.75, "n": 1, "per_day": [{"day": "2026-10-09", "value": 3.75}]}


def test_floor_cost_skips_day_without_data_but_counts_energy_row_as_zero(conn):
    d1, d2, d3 = (day(date(2026, 10, n), start="13:00") for n in (5, 6, 7))
    run(conn, local_to_utc(datetime(2026, 10, 5, 14)), 3.0)
    energy_row(conn, d3.start.date())                                    # brak runów, ale telemetria dnia jest = koszt 0
    out = ms.floor_cost(ctx(conn), [d1, d2, d3], "13:00→13:00")
    assert out["n"] == 2 and out["value"] == 1.5
    assert [p["day"] for p in out["per_day"]] == ["2026-10-05", "2026-10-07"]
    assert ms.floor_cost(ctx(conn), [d2], "13:00→13:00") == {"value": None, "n": 0, "per_day": []}


def test_floor_cost_skips_day_with_unknown_cost_and_counts_incomplete_run(conn):
    d1, d2 = day(date(2026, 10, 5)), day(date(2026, 10, 6))
    run(conn, local_to_utc(datetime(2026, 10, 5, 14)), 1.0)
    run(conn, local_to_utc(datetime(2026, 10, 5, 15)), None)
    run(conn, local_to_utc(datetime(2026, 10, 6, 14)), 2.0, complete=False)
    out = ms.floor_cost(ctx(conn), [d1, d2], "13:00→13:00")
    assert out["n"] == 1 and out["value"] == 2.0


def test_floor_cost_per_hdd_and_rounding(conn):
    d1, d2, d3, d4 = (day(date(2026, 10, n)) for n in (5, 6, 7, 8))
    for d, out, cost in ((d1, 4.0, 10.0), (d2, 13.5, 5.0), (d3, None, 5.0), (d4, 4.0, 1.0)):
        run(conn, local_to_utc(d.start.replace(hour=14)), cost)
        if out is not None:
            cycle(conn, d.start.replace(hour=15), outdoor=out)
    res = ms.floor_cost(ctx(conn), [d1, d2, d3, d4], "13:00→13:00", per="hdd")
    # d2: hdd 0,5 < 1 -> pominięta; d3: brak temp. zewn. -> pominięta; d1: 10/10 = 1,0; d4: 1/10 = 0,1
    assert res["n"] == 2 and res["value"] == 0.55
    assert res["per_day"] == [{"day": "2026-10-05", "value": 1.0}, {"day": "2026-10-08", "value": 0.1}]
    cycle(conn, datetime(2026, 10, 8, 16), outdoor=5.0)                  # d4: średnia 4,5 -> hdd 9,5
    assert ms.floor_cost(ctx(conn), [d4], "13:00→13:00", per="hdd")["per_day"] == [{"day": "2026-10-08", "value": 0.105}]
    assert ms.floor_cost(ctx(conn), [d4], "13:00→13:00", per="hdd")["value"] == 0.105


def test_floor_cost_splits_run_across_midnight_by_time_between_alternating_arms(conn):
    d1, d2, d3 = date(2026, 10, 5), date(2026, 10, 6), date(2026, 10, 7)
    run(conn, local_to_utc(datetime(2026, 10, 4, 23)), 4.0, hours=4)     # przed testem: 3/4 kosztu w dobie d1
    run(conn, local_to_utc(datetime(2026, 10, 5, 23)), 4.0, hours=2)     # po połowie d1 / d2
    run(conn, local_to_utc(datetime(2026, 10, 6, 22)), 8.0, hours=4)     # po połowie d2 / d3
    days = ms.arm_days_from_plan({d1.isoformat(): "A", d2.isoformat(): "B", d3.isoformat(): "A"})
    a = ms.floor_cost(ctx(conn), [days[0], days[2]], "00:00→00:00")
    assert a["per_day"] == [{"day": "2026-10-05", "value": 5.0}, {"day": "2026-10-07", "value": 4.0}]
    assert a["value"] == 4.5 and a["n"] == 2
    b = ms.floor_cost(ctx(conn), [days[1]], "00:00→00:00")
    assert b == {"value": 6.0, "n": 1, "per_day": [{"day": "2026-10-06", "value": 6.0}]}


def test_floor_cost_unknown_cost_only_matters_when_run_touches_the_window(conn):
    d1, d2 = day(date(2026, 10, 6)), day(date(2026, 10, 8))
    run(conn, local_to_utc(datetime(2026, 10, 5, 23)), None, hours=2)    # wchodzi w d1 -> doba pominięta
    run(conn, local_to_utc(datetime(2026, 10, 6, 14)), 1.0)
    run(conn, local_to_utc(datetime(2026, 10, 7, 22)), None, hours=2)    # kończy się równo na początku d2
    run(conn, local_to_utc(datetime(2026, 10, 8, 14)), 2.0)
    res = ms.floor_cost(ctx(conn), [d1, d2], "00:00→00:00")
    assert res["per_day"] == [{"day": "2026-10-08", "value": 2.0}]


def test_floor_cost_run_ended_before_window_is_not_data_for_the_day(conn):
    run(conn, local_to_utc(datetime(2026, 10, 5, 20)), 3.0)
    assert ms.floor_cost(ctx(conn), [day(date(2026, 10, 6))], "00:00→00:00")["n"] == 0


# --- min_room_at, safety_trips ---

def test_min_room_at_takes_worst_day_within_half_hour_and_ignores_null(conn):
    d1, d2, d3 = (day(date(2026, 10, n), start="13:00") for n in (5, 6, 7))
    cycle(conn, datetime(2026, 10, 5, 20, 30), min_room=21.34)
    cycle(conn, datetime(2026, 10, 5, 21, 30), min_room=20.9)
    cycle(conn, datetime(2026, 10, 5, 21, 31), min_room=10.0)                  # poza oknem
    cycle(conn, datetime(2026, 10, 5, 21, 0), min_room=None)
    cycle(conn, datetime(2026, 10, 6, 21, 0), min_room=22.0)
    cycle(conn, datetime(2026, 10, 7, 21, 0), min_room=None)                    # tylko NULL -> doba pominięta
    res = ms.min_room_at(ctx(conn), [d1, d2, d3], "21:00")
    assert res == {"value": 20.9, "n": 2, "per_day": [{"day": "2026-10-05", "value": 20.9},
                                                     {"day": "2026-10-06", "value": 22.0}]}
    assert ms.min_room_at(ctx(conn), [day(date(2026, 10, 20))], "21:00") == {"value": None, "n": 0, "per_day": []}


def test_min_room_at_first_occurrence_not_before_start(conn):
    d = day(date(2026, 10, 5), start="22:00")                                  # 21:00 wypada już po północy
    cycle(conn, datetime(2026, 10, 5, 21, 0), min_room=15.0)
    cycle(conn, datetime(2026, 10, 6, 21, 0), min_room=19.0)
    assert ms.min_room_at(ctx(conn), [d], "21:00")["value"] == 19.0


def test_safety_trips_counts_variant_days_in_state(conn):
    days = [day(date(2026, 10, n)) for n in (5, 6, 7)]
    assert ms.safety_trips(ctx(conn), days) == {"value": 0, "n": 3}              # brak stanu
    dbm.set_setting(conn, "g13_peak_state", {"trips": ["2026-10-06", "2026-10-07", "2026-09-01"]})
    assert ms.safety_trips(ctx(conn), days) == {"value": 2, "n": 3}


# --- miary testowe ---

def _test_row(conn, kind="bezwladnosc", started="2026-10-01T10:00:00"):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline) VALUES (?, 'w_toku', ?, '[]', 0)",
                 (kind, started))
    conn.commit()
    return conn.execute("SELECT * FROM tests ORDER BY id DESC LIMIT 1").fetchone()


def test_excitation_measure_wraps_floor_learn(conn):
    t = _test_row(conn)
    for i in range(8):
        cycle(conn, datetime(2026, 10, 2, i), reduced_active=i % 2, water_setpoint_c=30.0, base_curve_c=33.0,
              curve_shift_c=0.0)
    cycle(conn, datetime(2026, 9, 1), reduced_active=0, water_setpoint_c=30.0, base_curve_c=33.0, curve_shift_c=0.0)
    out = ms.CATALOG["excitation"].fn(ctx(conn, t))
    assert out["value"] is True and out["detail"] == {"transitions": 7, "mean_drop_c": 3.0}
    assert ms.CATALOG["excitation"].fn(ctx(conn, _test_row(conn, started="2026-12-01T00:00:00"))) == {
        "value": False, "detail": {"transitions": 0, "mean_drop_c": 0.0}}


def test_inertia_refit_measure_calls_refit_with_window(conn, monkeypatch):
    calls = []

    def fake(c, settings, now, **kw):
        calls.append((now, kw))
        return {"ok": True, "reason": "ok", "rmse_c": 0.1, "tau_h": 7.0, "identified": True, "extra": 1}

    monkeypatch.setattr(fl, "refit_from_cycles", fake)
    out = ms.CATALOG["inertia_refit"].fn(ctx(conn, _test_row(conn)))
    assert out == {"ok": True, "reason": "ok", "rmse_c": 0.1, "tau_h": 7.0, "identified": True}
    assert calls == [(NOW, {"excitation_since": "2026-10-01T10:00:00"})]


def test_writes_confirmed_counts_like_legacy(conn):
    t = _test_row(conn, kind="zapis")
    for ts, conf in (("2026-10-07T10:00:00", "2026-10-07T10:03:00"), ("2026-10-07T10:10:00", "2026-10-07T10:14:30"),
                     ("2026-10-07T10:20:00", ex.NO_CONFIRMATION), ("2026-10-07T10:30:00", ex.SUPERSEDED),
                     ("2026-10-07T10:40:00", None)):
        conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok, confirmed_at) "
                     "VALUES (?, ?, 'number.x', 0, 1, 1, ?)", (ts, t["id"], conf))
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES ('2026-10-07T11:00:00', 99, 'n', 0, 1, 1)")
    out = ms.CATALOG["writes_confirmed"].fn(ctx(conn, t))
    assert out == {"writes": 5, "confirmed": 2, "max_confirm_min": 4.5, "value": 2}


# --- evaluate ---

PREHEAT = {
    "measures": [{"name": "floor_cost", "window": "13:00→13:00", "per": "hdd"}, {"name": "min_room_at", "at": "21:00"},
                 "safety_trips", "kwh_day"],
    "verdict": {"primary": "floor_cost", "better": "lower", "guards": [{"measure": "min_room_at", "op": ">=", "value": 20.5}],
                "weather_band_c": 3, "min_n": 6},
}


def test_evaluate_preheat_ab_weekend_gives_low_confidence(conn):
    days = {"2026-10-05": "B", "2026-10-06": "A", "2026-10-09": "B"}                  # n < min_n
    plan_days = ms.arm_days_from_plan(days, "13:00→13:00")
    for iso, arm in days.items():
        d = date.fromisoformat(iso)
        run(conn, local_to_utc(datetime.combine(d, time(14))), 10.0 if arm == "B" else 20.0)
        cycle(conn, datetime.combine(d, time(15)), outdoor=4.0)
        cycle(conn, datetime.combine(d, time(21)), min_room=21.0)
    res = ms.evaluate(PREHEAT, ctx(conn, day_kwh=lambda c, s, d, n: 12.0), plan_days)
    assert set(res["arms"]) == {"A", "B"} and res["test"] == {}
    b = res["arms"]["B"]
    assert (b["days"], b["outdoor_c"], b["value"]) == (2, 4.0, 1.0)
    assert b["measures"]["floor_cost"]["n"] == 2 and b["measures"]["kwh_day"]["value"] == 12.0
    assert b["measures"]["min_room_at"]["value"] == 21.0 and b["measures"]["safety_trips"]["value"] == 0
    v = res["verdict"]
    assert (v["winner"], v["confidence"]) == ("B", "niska")


def test_evaluate_no_primary_arm_means_no_verdict(conn):
    t = _test_row(conn, kind="zapis")
    defn = {"measures": ["writes_confirmed"], "verdict": {"primary": "writes_confirmed", "better": "higher"}}
    res = ms.evaluate(defn, ctx(conn, t), [])
    assert res["verdict"] is None and res["arms"] == {} and res["test"]["writes_confirmed"]["writes"] == 0


def test_evaluate_unknown_measure_raises(conn):
    with pytest.raises(ValueError):
        ms.evaluate({"measures": ["nope"]}, ctx(conn), [])


def test_kwh_day_default_hook_skips_days_when_now_is_none():
    """E4: `Ctx.now is None` + domyślny `day_kwh` (dotykałby HA) → doba pominięta zamiast AttributeError."""
    out = ms.kwh_day(ms.Ctx(None, SETTINGS, None, None), [day(FRI)])
    assert out == {"value": None, "n": 0}


# --- E1: kwh_hdd, room_day, tail_cuts ---

def _write(conn, ts, new=3, ok=1, confirmed="auto", entity=None):
    conf = {"auto": ts + timedelta(minutes=2), "none": None}.get(confirmed, confirmed)
    conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok, confirmed_at) "
                 "VALUES (?, NULL, ?, 4, ?, ?, ?)",
                 (ts.isoformat(), entity or ex.MODE_WRITE_ID, new, ok,
                  conf.isoformat() if isinstance(conf, datetime) else conf))
    conn.commit()


def test_kwh_hdd_is_sum_of_kwh_over_sum_of_heating_degree_days(conn):
    full_day(conn, FRI, 4.0)                                 # HDD = 14 - 4 = 10
    full_day(conn, FRI + timedelta(days=1), 12.0)            # HDD = 2
    kwh = {FRI: 20.0, FRI + timedelta(days=1): 3.0}
    c = ctx(conn, day_kwh=lambda _c, _s, d, _n: kwh.get(d))
    out = ms.kwh_hdd(c, [day(FRI), day(FRI + timedelta(days=1))])
    assert out["n"] == 2
    assert out["value"] == 1.917                             # 23 / 12, nie średnia ilorazów (1,75)
    assert out["per_day"] == [{"day": "2026-10-09", "value": 2.0}, {"day": "2026-10-10", "value": 1.5}]


def test_kwh_hdd_skips_days_with_hdd_below_one_or_unknown(conn):
    full_day(conn, FRI, 13.5)                                # HDD 0,5 → pominięta
    c = ctx(conn, day_kwh=lambda *a: 5.0)                   # doba 10.10 bez cykli → HDD None → pominięta
    out = ms.kwh_hdd(c, [day(FRI), day(FRI + timedelta(days=1))])
    assert out == {"value": None, "n": 0, "per_day": [], "skipped": 2, "skipped_days": ["2026-10-09", "2026-10-10"]}


@pytest.mark.parametrize("n,counted", [(87, 1), (86, 0)])   # 90% z 96 cykli co 15 min = 86,4
def test_kwh_hdd_needs_90_percent_outdoor_coverage(conn, n, counted):
    full_day(conn, FRI, 4.0, n=n)
    for i in range(n, 96):                                   # cykl bez temp. zewn. nie jest próbką
        cycle(conn, datetime.combine(FRI, time()) + timedelta(minutes=15 * i))
    assert ms.kwh_hdd(ctx(conn, day_kwh=lambda *a: 10.0), [day(FRI)])["n"] == counted


def test_kwh_hdd_extra_cycles_do_not_fill_the_gap(conn):
    full_day(conn, FRI, 4.0, n=48)                           # pół doby
    for i in range(48):                                      # np. seria restartów: dodatkowe cykle w tych samych slotach
        cycle(conn, datetime.combine(FRI, time()) + timedelta(minutes=15 * i, seconds=90), outdoor=4.0)
    assert ms.kwh_hdd(ctx(conn, day_kwh=lambda *a: 10.0), [day(FRI)])["n"] == 0


def test_kwh_hdd_default_hook_without_now_gives_no_value(conn):
    cycle(conn, datetime(2026, 10, 9, 12), outdoor=4.0)
    c = ms.Ctx(conn, SETTINGS, None, None, None)
    assert ms.kwh_hdd(c, [day(FRI)])["value"] is None


def test_room_day_mean_of_daily_means_and_worst_minimum(conn):
    cycle(conn, datetime(2026, 10, 9, 6), min_room=20.0)
    cycle(conn, datetime(2026, 10, 9, 12), min_room=22.0)
    cycle(conn, datetime(2026, 10, 10, 6), min_room=19.0)
    cycle(conn, datetime(2026, 10, 10, 12), min_room=23.0)
    cycle(conn, datetime(2026, 10, 11, 12), min_room=None)  # brak danych → doba pominięta
    out = ms.room_day(ctx(conn), [day(FRI), day(FRI + timedelta(days=1)), day(FRI + timedelta(days=2))])
    assert out["n"] == 2
    assert out["value"] == 21.0
    assert out["min"] == 19.0
    assert out["per_day"][0] == {"day": "2026-10-09", "mean": 21.0, "min": 20.0, "value": 21.0}
    assert out["per_day"][1] == {"day": "2026-10-10", "mean": 21.0, "min": 19.0, "value": 21.0}


def test_room_day_uses_heiko_loop_only(conn):
    cycle(conn, datetime(2026, 10, 9, 12), min_room=10.0, loop="attic")
    assert ms.room_day(ctx(conn), [day(FRI)])["n"] == 0


def test_tail_cuts_counts_confirmed_dhw_mode_writes_per_day(conn):
    t = datetime(2026, 10, 9, 10)
    _write(conn, t)                                                  # liczy się
    _write(conn, t + timedelta(hours=1))                             # liczy się
    _write(conn, t + timedelta(hours=2), confirmed=ex.NO_CONFIRMATION)
    _write(conn, t + timedelta(hours=3), confirmed=ex.SUPERSEDED)
    _write(conn, t + timedelta(hours=4), confirmed=None)
    _write(conn, t + timedelta(hours=5), new=4)                      # tryb auto, nie cięcie
    _write(conn, t + timedelta(hours=6), ok=0)                       # HA odrzuciło
    _write(conn, t + timedelta(hours=7), entity="heiko_heatpump.other")
    out = ms.tail_cuts(ctx(conn), [day(FRI), day(FRI + timedelta(days=1))])
    assert out["n"] == 2
    assert out["per_day"] == [{"day": "2026-10-09", "value": 2}, {"day": "2026-10-10", "value": 0}]
    assert out["value"] == 1.0


def test_tail_cuts_day_not_yet_started_is_not_counted(conn):
    future = date(2026, 10, 25)
    out = ms.tail_cuts(ctx(conn), [day(future)])
    assert out["n"] == 0 and out["value"] is None


def test_arm_measures_registered_and_described():
    from heiko_predictive_control.testkit.engine import MEASURE_TEXT

    for name in ("kwh_hdd", "room_day", "tail_cuts", "compressor_starts"):
        assert ms.CATALOG[name].scope == "arm"
        assert MEASURE_TEXT.get(name)


# --- miara dhw_cycle ---

def dhw_row(conn, start_local, **fields):
    end = start_local + timedelta(minutes=25)
    data = {"complete": True, "type": "zapotrzebowanie", "start": local_to_utc(start_local).isoformat(), **fields}
    conn.execute("INSERT INTO dhw_cycles (start, end, data) VALUES (?, ?, ?)",
                 (local_to_utc(start_local).isoformat(), local_to_utc(end).isoformat(), json.dumps(data)))
    conn.commit()


def test_dhw_cycle_means_per_day_then_mean_of_days(conn):
    d1, d2 = date(2026, 10, 5), date(2026, 10, 6)
    dhw_row(conn, datetime.combine(d1, time(6, 0)), kwh_total=1.0, ah_kwh=0.4)
    dhw_row(conn, datetime.combine(d1, time(8, 2)), kwh_total=2.0, ah_kwh=0.6)
    dhw_row(conn, datetime.combine(d1, time(6, 1)), type="nadwyżka PV", kwh_total=9.0)
    dhw_row(conn, datetime.combine(d1, time(6, 2)), complete=False, kwh_total=9.0)
    dhw_row(conn, datetime.combine(d2, time(6, 3)), kwh_total=0.8)
    out = ms.dhw_cycle(ctx(conn), [day(d1), day(d2)])
    assert out["n"] == 2
    assert out["per_day"][0]["day"] == "2026-10-05" and out["per_day"][0]["value"] == 1.5
    assert out["per_day"][1]["value"] == 0.8
    assert out["value"] == pytest.approx(1.15) and out["kwh_total"] == out["value"]


@pytest.mark.parametrize("start,counted", [
    (time(3, 59), True), (time(4, 0), True), (time(6, 2, 50), True), (time(8, 5), True),
    (time(5, 58), False), (time(6, 5, 1), False), (time(7, 0), False), (time(18, 0), False)])
def test_dhw_cycle_counts_only_morning_schedule_starts(conn, start, counted):
    d = date(2026, 10, 5)
    dhw_row(conn, datetime.combine(d, start), kwh_total=1.0)
    assert ms.dhw_cycle(ctx(conn), [day(d)])["n"] == int(counted)


def test_dhw_cycle_day_boundary_is_local_time(conn):
    d = date(2026, 10, 6)
    dhw_row(conn, datetime.combine(d, time(4, 0)), kwh_total=0.5)
    assert ms.dhw_cycle(ctx(conn), [day(d, start="03:00")])["value"] == 0.5      # w UTC cykl o 02:00
    assert ms.dhw_cycle(ctx(conn), [day(date(2026, 10, 5))])["value"] is None


def test_dhw_cycle_no_cycles_gives_none(conn):
    out = ms.dhw_cycle(ctx(conn), [day(date(2026, 10, 5))])
    assert out["value"] is None and out["n"] == 0 and out["per_day"] == []


def test_dhw_cycle_null_field_is_skipped_per_field(conn):
    d = date(2026, 10, 5)
    dhw_row(conn, datetime.combine(d, time(6, 0)), kwh_total=1.0, ah_kwh=0.4)
    dhw_row(conn, datetime.combine(d, time(8, 2)), kwh_total=2.0, ah_kwh=None)
    out = ms.dhw_cycle(ctx(conn), [day(d)])
    assert out["value"] == 1.5 and out["ah_kwh"] == 0.4


def test_dhw_cycle_day_without_energy_is_not_counted(conn):
    d = date(2026, 10, 5)
    dhw_row(conn, datetime.combine(d, time(4, 0)), kwh_total=None, duration_min=20.0)
    out = ms.dhw_cycle(ctx(conn), [day(d)])
    assert out["n"] == 0 and out["value"] is None and out["per_day"] == []


# --- miara compressor_starts (z daily_summary, temat compressor) ---

def _comp(conn, d, **data):
    conn.execute("INSERT OR REPLACE INTO daily_summary (day, topic, data) VALUES (?, 'compressor', ?)",
                 (d.isoformat(), json.dumps(data)))
    conn.commit()


def test_compressor_starts_mean_per_day_and_mean_run_from_daily_summary(conn):
    _comp(conn, FRI, starts=8, mean_run_min=70.0, short_cycles=1)
    _comp(conn, FRI + timedelta(days=1), starts=6, mean_run_min=100.0, short_cycles=0)
    out = ms.compressor_starts(ctx(conn), [day(FRI), day(FRI + timedelta(days=1)), day(FRI + timedelta(days=2))])
    assert out["n"] == 2 and out["value"] == 7.0                       # doba bez streszczenia pominięta
    assert out["mean_run_min"] == 82.9                       # ważona startami: (8·70 + 6·100) / 14
    assert out["per_day"][0] == {"day": "2026-10-09", "value": 8, "mean_run_min": 70.0}


def test_compressor_starts_without_data_is_none(conn):
    out = ms.compressor_starts(ctx(conn), [day(FRI)])
    assert out == {"value": None, "mean_run_min": None, "n": 0, "per_day": []}


def test_kwh_hdd_reports_started_days_it_skipped(conn):
    full_day(conn, FRI, 13.5)                                # HDD 0,5 → pominięta
    c = ctx(conn, day_kwh=lambda *a: 5.0)                   # doba 10.10 bez cykli → HDD None → pominięta
    out = ms.kwh_hdd(c, [day(FRI), day(FRI + timedelta(days=1)), day(date(2026, 10, 21))])  # 21.10 jeszcze się nie zaczęła
    assert out["skipped"] == 2
    assert out["skipped_days"] == ["2026-10-09", "2026-10-10"]


def test_kwh_hdd_no_skipped_days_when_all_counted(conn):
    full_day(conn, FRI, 4.0)
    out = ms.kwh_hdd(ctx(conn, day_kwh=lambda *a: 10.0), [day(FRI)])
    assert (out["n"], out["skipped"], out["skipped_days"]) == (1, 0, [])


# ── 0.39 E2/7: pokrycie temp. zewn. z odstępów danych doby ──────────────────────────────────────────────────

@pytest.mark.parametrize("n,step_min,option,counted", [
    (96, 15, 30, 1),        # opcja zmieniona po fakcie na rzadszą: dane co 15 min nadal pełne
    (48, 30, 15, 1),        # i odwrotnie
    (8, 180, 15, 0),        # rzadkie dane: krok nie większy niż 60 min
    (1, 15, 15, 0),         # mniej niż 2 cykle
])
def test_kwh_hdd_coverage_uses_cycle_spacing_of_the_day(conn, n, step_min, option, counted):
    full_day(conn, FRI, 4.0, n=n, step_min=step_min)
    settings = {**SETTINGS, "cycle_interval_min": option}
    assert ms.kwh_hdd(ctx(conn, day_kwh=lambda *a: 10.0, settings=settings), [day(FRI)])["n"] == counted
