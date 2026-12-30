import json
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import analysis as an
from heiko_predictive_control import db as dbm
from heiko_predictive_control import floor_model as fm

TZ = ZoneInfo("Europe/Warsaw")
SETTINGS = {"heiko_room_target_c": 20.6, "heiko_comfort_band_day_c": 1.0, "heiko_comfort_band_night_c": 1.5,
            "heiko_room_min_c": 18.5, "heiko_day_start_hour": 6, "heiko_day_end_hour": 22}


def ms(y, m, d, h):
    return int(datetime(y, m, d, h, tzinfo=timezone.utc).timestamp() * 1000)


def hours(day_from=1, day_to=3, month=12):
    return [ms(2025, month, d, h) for d in range(day_from, day_to) for h in range(24)]


def test_percentile():
    assert an.percentile([], 0.5) is None
    assert an.percentile([1.0], 0.9) == 1.0
    assert an.percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5


def test_comfort_time_in_band_and_coldest_room():
    hs = hours()
    stats = {"out": [{"start": s, "mean": 0.0} for s in hs],
             "a": [{"start": s, "mean": 20.6} for s in hs],                       # zawsze w paśmie
             "b": [{"start": s, "mean": 20.6 if i % 2 else 22.5} for i, s in enumerate(hs)]}   # co druga godzina poza pasmem
    out = an.comfort(stats, ["a", "b"], "out", SETTINGS, TZ)
    assert out["hours"] == len(hs)
    assert out["rooms"]["a"]["in_band"] == 1.0 and out["rooms"]["a"]["sd"] == 0.0
    assert out["rooms"]["b"]["in_band"] == 0.5
    assert out["coldest"]["min"] == 20.6 and out["coldest"]["below_room_min_h"] == 0
    assert out["rooms"]["a"]["offset"] == 0.0 and out["rooms"]["b"]["offset"] == round(out["rooms"]["b"]["mean"] - 20.6, 2)
    assert out["average"]["in_band"] == 1.0
    assert out["average"]["mean"] == pytest.approx((20.6 + (22.5 + 20.6) / 2) / 2, abs=0.01)     # średnia z pokoi a i b


def test_comfort_minimum_uses_only_rooms_selected_in_options():
    hs = hours()
    stats = {"out": [{"start": s, "mean": 0.0} for s in hs],
             "a": [{"start": s, "mean": 21.0} for s in hs],
             "b": [{"start": s, "mean": 16.0} for s in hs]}               # rzadko używany, zimny
    everyone = an.comfort(stats, ["a", "b"], "out", SETTINGS, TZ)
    picked = an.comfort(stats, ["a", "b"], "out", {**SETTINGS, "comfort_min_entities": "a"}, TZ)
    assert everyone["coldest"]["below_room_min_h"] == len(hs) and everyone["min_rooms"] == ["a", "b"]
    assert picked["coldest"]["below_room_min_h"] == 0 and picked["min_rooms"] == ["a"]
    assert picked["average"]["mean"] == everyone["average"]["mean"]           # średnia stref bez zmian
    assert picked["rooms"]["b"]["min"] == 16.0                                # wiersz pokoju nadal w raporcie


def test_comfort_counts_hours_below_room_min_and_skips_warm_and_summer():
    hs = hours()
    stats = {"out": [{"start": s, "mean": 0.0} for s in hs],
             "a": [{"start": s, "mean": 18.0} for s in hs]}
    assert an.comfort(stats, ["a"], "out", SETTINGS, TZ)["coldest"]["below_room_min_h"] == len(hs)
    warm = {"out": [{"start": s, "mean": 20.0} for s in hs], "a": stats["a"]}      # powyżej progu grzania
    assert an.comfort(warm, ["a"], "out", SETTINGS, TZ) is None
    summer = {"out": [{"start": s, "mean": 0.0} for s in hours(month=7)], "a": [{"start": s, "mean": 20.0} for s in hours(month=7)]}
    assert an.comfort(summer, ["a"], "out", SETTINGS, TZ) is None


def test_energy_months_hdd_and_peak_share():
    hs = hours(1, 2)                                                                # 24 h grudnia 2025, wtorek
    stats = {"out": [{"start": s, "mean": 4.0} for s in hs],
             "e": [{"start": s, "change": 1.0} for s in hs]}
    zones = {}
    for st in hs:
        loc = datetime.fromtimestamp(st / 1000, tz=timezone.utc).astimezone(TZ)
        zones[loc.strftime("%Y-%m-%dT%H")] = ("evening_peak" if 6 <= loc.hour < 13 or 15 <= loc.hour < 22 else "other", 0)
    out = an.energy(stats, "out", "e", TZ, zones)
    m = out["months"]["2025-12"]
    assert m["kwh"] == 24.0 and m["hours"] == 24
    assert m["hdd"] == round((14.0 - 4.0), 1)                                         # 24 h × 10 K / 24
    assert m["kwh_per_hdd"] == 2.4
    assert 0.5 < out["peak_share"]["overall"] < 0.7                                   # 13 z 24 h to szczyt w dzień roboczy
    assert an.energy({"out": [], "e": []}, "out", "e", TZ, {}) is None


def test_pump_hours_by_class_uses_daily_max():
    day_ms = [ms(2025, 12, 1, 23) + i * 86400000 for i in range(3)]                  # lokalny początek dób 2.–4.12
    daily = {"heating": [{"start": s, "max": 9.0} for s in day_ms],
             "hot_water": [{"start": s, "max": 1.0} for s in day_ms],
             "off": [{"start": s, "max": 14.0} for s in day_ms]}
    outdoor = [{"start": ms(2025, 12, d, h), "mean": -1.0} for d in range(1, 6) for h in range(24)]
    out = an.pump_hours(daily, outdoor, TZ)
    v = out["by_class"]["0"]                                                          # −1°C → klasa 0
    assert v == {"days": 3, "heating_h": 9.0, "dhw_h": 1.0, "standby_h": 14.0}
    assert out["by_month"]["2025-12"]["days"] == 3
    impossible = {**daily, "off": [{"start": s, "max": 40.0} for s in day_ms]}        # suma > 26 h → odrzucone
    assert an.pump_hours(impossible, outdoor, TZ) is None


def test_cop_by_class_filters_nonsense():
    hs = hours(1, 2)
    stats = {"out": [{"start": s, "mean": 5.0} for s in hs],
             "cop": [{"start": hs[0], "mean": 3.0}, {"start": hs[1], "mean": 5.0},
                     {"start": hs[2], "mean": 0.0}, {"start": hs[3], "mean": 40.0}]}
    out = an.cop_by_class(stats, "cop", "out")
    assert out["6"] == {"hours": 2, "mean": 4.0, "min": 3.0, "max": 5.0}


def _report(offset=1.2, in_band=0.5, below=0):
    return {"comfort": {"room_min": 18.5, "hours": 1000, "average": {"in_band": in_band, "offset": offset},
                        "rooms": {"sensor.x_salon": {"offset": 1.4}, "sensor.x_kitchen": {"offset": -0.2}},
                        "coldest": {"below_room_min_h": below}},
            "energy": {"peak_share": {"overall": 0.41}},
            "own": {"days": 3, "avg_per_day": {"short_cycles": 5, "dhw_cycles": 4, "ah_min": 9.0, "hwtbh_min": 30.0}},
            "pump_hours": {"by_class": {"-3": {"days": 10, "heating_h": 13.3, "dhw_h": 1.3},
                                        "6": {"days": 20, "heating_h": 5.9, "dhw_h": 1.4}}}}


def test_ideas_direction_follows_sign_of_offset_not_a_fixed_direction():
    warm = " ".join(an.ideas(_report(offset=1.2)))
    assert "za ciepło" in warm and "za zimno" not in warm
    assert "salon (+1.4°C)" in warm and "lazienka" not in warm        # tylko pokoje powyżej celu o >1°C
    cold = " ".join(an.ideas(_report(offset=-1.3)))
    assert "za zimno" in cold


def test_ideas_offpeak_ceiling_and_rule_based_text():
    ideas = an.ideas(_report(below=242), offpeak_h=10)
    joined = " ".join(ideas)
    assert "Sufit przesuwania" in joined and "13 h/dobę" in joined and "10 h" in joined     # 24 − 14 h szczytu
    assert "242 godz." in joined and "41%" in joined
    assert "krótkich cykli" in joined and "cykli CWU" in joined
    assert "AH 9 min/dobę" in joined and "HBH" not in joined     # tylko niezerowe liczniki grzałek
    assert "HWTBH" not in joined and "anti-legionella" not in joined     # HWTBH: licznik sygnału (grzałki nie ma), anty-legionella poza add-onem
    assert not any("Sufit" in i for i in an.ideas({**_report(), "pump_hours": {"by_class": {"6": {"days": 20, "heating_h": 5.9}}}}, offpeak_h=10))
    assert "G12w" not in joined and "wg taryfy" in joined
    assert an.ideas({}) == []


def test_ideas_without_full_tariff_day_skip_offpeak_ceiling():
    assert not any("Sufit" in i for i in an.ideas(_report(below=242), offpeak_h=None))
    assert not any("Sufit" in i for i in an.ideas(_report(below=242)))


def test_gaps_name_cop_cutoff_and_short_own_history():
    gaps = an.data_gaps({**_report(), "cop": {"9": {"mean": 3.1}}}, datetime(2026, 9, 26))
    assert any("12.04.2026" in g for g in gaps) and any("3 dni" in g for g in gaps)
    assert any("COP liczony od 12.10.2026" in g for g in gaps)


def test_compute_report_survives_missing_statistics(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    settings = {**SETTINGS, "day_zone_temp_entities": "a,b", "outdoor_temp_entity": "out", "pump_energy_entity": "e",
                "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 9, 26, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report["window"] == {"start": "2025-10-15", "end": "2026-04-15"}
    assert report["own"]["days"] == 0 and report["data_gaps"]
    an.save_report(conn, report)
    assert an.load_report(conn)["created"] == report["created"]
    conn.close()


def test_compute_report_reads_cop_only_since_new_formula(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    settings = {**SETTINGS, "outdoor_temp_entity": "out", "timezone": "Europe/Warsaw"}
    cop_id = "sensor.heiko_heat_pump_cop_estimated"
    calls = []
    an.compute_report(conn, settings, datetime(2026, 10, 13, 12, 0),
                      get_statistics=lambda ids, start, *a, **k: calls.append((ids, start)),
                      get_states=lambda: [{"entity_id": cop_id, "state": "3.1"}])
    assert ([cop_id, "out"], an.COP_SINCE.isoformat()) in calls
    conn.close()


def test_own_data_lists_p0_days_with_spread_newest_first():
    sums = {"2026-10-12": {"p0": {"pulses": 3, "setting": {"run_min": 1.0, "stop_min": 6.0},
                                  "standby_spread": {"spread_c": 1.1, "zones_avg_c": 21.4, "samples": 40}}},
            "2026-10-13": {"p0": {"pulses": 9}},                                  # bez rozrzutu — pomijamy
            "2026-10-14": {"p0": {"standby_spread": {"spread_c": 0.7, "zones_avg_c": 21.0, "samples": 30}}}}
    out = an.own_data(sums, {})["p0_days"]
    assert [d["day"] for d in out] == ["2026-10-14", "2026-10-12"]
    assert out[1] == {"day": "2026-10-12", "run_min": 1.0, "stop_min": 6.0, "spread_c": 1.1, "zones_avg_c": 21.4, "samples": 40}


COP_T = int(an.COP_SINCE.timestamp()) + 7200    # próbki COP od COP_SINCE; północ UTC (liczone są doby UTC)


def _put(conn, ts, values):
    for name, v in values.items():
        conn.execute("INSERT OR IGNORE INTO telemetry_keys (name) VALUES (?)", (name,))
        kid = conn.execute("SELECT id FROM telemetry_keys WHERE name = ?", (name,)).fetchone()[0]
        conn.execute("INSERT INTO telemetry (ts, key_id, value) VALUES (?, ?, ?)", (ts, kid, v))
    conn.commit()


def _cop_row(cop=3.0, tw=40.0, tout=0.0, freq=50.0, mode=2.0):
    return {"cop_estimated": cop, "water_temperature": tw, "ambient_air_temperature": tout,
            "compressor_frequency": freq, "working_mode": mode}


def _noise_rows(n=300, seed=1):
    """Syntetyczne próbki, w których COP zależy od T zewn., a T wody jest niezależna od COP."""
    import random
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        to = rng.uniform(-10, 15)
        tw = rng.uniform(25, 55)
        rows.append((2 + 0.1 * to + rng.gauss(0, 0.5), tw, to))
    return rows


def test_cop_regression_recovers_linear_model():                                         # (a)
    rows = []
    for i in range(60):
        to = -10 + i % 13
        tw = 30 + (i * 5) % 17
        rows.append((2 + 0.1 * to - 0.03 * tw, tw, to))
    out = an.cop_regression(rows)
    assert out["n"] == 60
    assert out["per_out_c"] == pytest.approx(0.1, abs=1e-4)
    assert out["per_water_c"] == pytest.approx(-0.03, abs=1e-4)
    assert out["intercept"] == pytest.approx(2.0, abs=1e-3)
    assert out["reliable_water"] is True
    assert out["pct_per_water_c"] == pytest.approx(-0.03 / out["mean_cop"] * 100, abs=0.01)
    assert out["out_range"] == [-10.0, 2.0] and out["water_range"] == [30.0, 46.0]


def test_cop_regression_flags_water_temperature_without_effect():                        # (b)
    out = an.cop_regression(_noise_rows())
    assert out is not None and out["reliable_water"] is False
    assert abs(out["t_water"]) < 2


def test_cop_regression_none_for_small_or_constant_samples():                            # (c)
    assert an.cop_regression(_noise_rows(n=29)) is None
    flat = [(cop, 40.0, to) for cop, _, to in _noise_rows(n=100)]
    assert an.cop_regression(flat) is None


def test_telemetry_cop_rows_applies_filters(tmp_path):                                   # (d)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    _put(conn, COP_T + 1, _cop_row())                                                           # OK
    _put(conn, COP_T + 2, _cop_row(mode=1.0))                                                 # CWU
    _put(conn, COP_T + 3, _cop_row(freq=0.0))                                                 # sprężarka stoi
    _put(conn, COP_T + 4, _cop_row(cop=13.0))                                                 # bezsensowny COP
    _put(conn, COP_T + 5, _cop_row(cop=0.0))
    _put(conn, COP_T + 6, {k: v for k, v in _cop_row().items() if k != "water_temperature"})   # brak klucza
    _put(conn, COP_T + 7, _cop_row(cop=12.0))                                                 # granica 12 włącznie
    assert an.telemetry_cop_rows(conn) == [(3.0, 40.0, 0.0), (12.0, 40.0, 0.0)]
    conn.close()


def test_cop_grid_classes_bands_and_min_cells():                                         # (e)
    cls = str(an.outdoor_class(0.0))
    rows = ([(4.0, 34.9, 0.0)] * 5 + [(3.0, 35.0, 0.0)] * 5 + [(2.0, 45.0, 0.0)] * 4)
    grid = an.cop_grid(rows)
    assert set(grid[cls]) == {"<35", "35-45"}                                           # ≥45 ma n=4 < 5
    assert grid[cls]["<35"] == {"n": 5, "mean": 4.0}
    assert grid[cls]["35-45"] == {"n": 5, "mean": 3.0}


def test_compute_report_adds_cop_curve_and_gap_when_water_unreliable(tmp_path):          # (f)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    ts = 0
    for cop, tw, to in _noise_rows(n=120):
        ts += 900
        _put(conn, COP_T + ts, {"cop_estimated": cop, "water_temperature": tw, "ambient_air_temperature": to,
                        "compressor_frequency": 50.0, "working_mode": 2.0})
    settings = {**SETTINGS, "outdoor_temp_entity": "out", "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    curve = report["cop_curve"]
    assert curve["regression"]["reliable_water"] is False and curve["grid"]
    assert any("T wody nie tłumaczy COP" in g for g in report["data_gaps"])
    conn.close()


def _run(start, end, outdoor=1.0, kwh=None):
    """Bieg podłogówki (kształt jak w heating_runs): granice ISO UTC, T zewn. na starcie."""
    run = {"start": f"2026-12-01T{start}:00+00:00", "end": f"2026-12-01T{end}:00+00:00", "outdoor_c": outdoor}
    if kwh is not None:
        run["energy_kwh"] = kwh
    return run


def test_cycling_by_class_periods_and_shares():                                          # (a)
    runs = [_run("06:00", "06:40", kwh=1.0), _run("07:10", "07:35", kwh=0.5), _run("08:10", "08:40", kwh=0.75)]
    res = an.cycling_by_class(runs)
    c = res["0"]
    assert c["runs"] == 3 and c["median_min"] == 65 and c["mean_min"] == 65
    assert c["gaps"] == 2
    assert c["starts_per_h"] == pytest.approx(120 / 130, abs=0.01)   # 2 okresy / 130 min
    assert c["duty"] == pytest.approx(65 / 130, abs=0.01)            # biegi z okresem: 40+25 min / 130 min
    assert c["short_share"] == pytest.approx(1 / 3, abs=0.01)        # bieg 25 min
    assert c["kwh_per_run"] == pytest.approx(0.75, abs=0.01)


def test_cycling_by_class_ignores_gap_over_six_hours():                                  # (b)
    runs = [_run("06:00", "06:40"), _run("07:10", "07:35"), _run("08:10", "08:40"), _run("20:00", "20:30")]
    c = an.cycling_by_class(runs)["0"]
    assert c["runs"] == 4          # bieg po przerwie liczy się w `runs`
    assert c["gaps"] == 2          # przerwa 11 h nie daje okresu
    assert c["median_min"] == 65


def test_cycling_by_class_skips_small_classes_and_runs_without_outdoor():                # (c)
    runs = [_run("06:00", "06:40"), _run("07:10", "07:35"), _run("08:10", "08:40"),
            _run("12:00", "12:30", outdoor=9.0), _run("13:00", "13:30", outdoor=9.0),
            {"start": "2026-12-02T06:00:00+00:00", "end": "2026-12-02T06:30:00+00:00", "outdoor_c": None}]
    res = an.cycling_by_class(runs)
    assert set(res) == {"0"} and res["0"]["runs"] == 3
    assert an.cycling_by_class([]) is None
    assert an.cycling_by_class([_run("06:00", "06:40"), _run("07:10", "07:35")]) is None


def test_compute_report_cycling_empty_db_gap(tmp_path):                                  # (d1)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    settings = {**SETTINGS, "outdoor_temp_entity": "out", "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert not report.get("cycling")
    assert any("Brak taktowania" in g for g in report["data_gaps"])
    assert any("E5b" in g for g in report["data_gaps"])
    conn.close()


def test_compute_report_cycling_from_saved_runs(tmp_path):                               # (d2)
    from datetime import timedelta
    import json as _json
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    base = datetime.now(timezone.utc).replace(microsecond=0, second=0) - timedelta(hours=5)
    for i in range(3):
        s = base + timedelta(hours=i)
        e = s + timedelta(minutes=30)
        conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)",
                     (s.isoformat(), e.isoformat(), _json.dumps({"start": s.isoformat(), "end": e.isoformat(),
                                                                 "outdoor_c": 1.0, "energy_kwh": 1.0})))
    conn.commit()
    settings = {**SETTINGS, "outdoor_temp_entity": "out", "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report["cycling"]["0"]["runs"] == 3 and report["cycling"]["0"]["gaps"] == 2
    conn.close()


# --- E6: dynamika pokoi (stygnięcie nocą, zysk słoneczny z eksportu) ---
ROOM = "sensor.termometr_salon_temperature"
ROOM2 = "sensor.termometr_sypialnia_temperature"
GRID = "sensor.power_meter_active_power"
T0 = int(datetime(2026, 12, 1, 0, tzinfo=timezone.utc).timestamp())   # 01:00 lokalnie


def _room_db(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "e6.db"))
    dbm.migrate(conn)
    return conn


def test_room_samples_idle_pairs_only(tmp_path):                                         # (a)
    conn = _room_db(tmp_path)
    _put(conn, T0, {ROOM: 20.0, "electrical_power": 0.0, GRID: 2000.0})
    _put(conn, T0 + 900, {ROOM: 19.9, "electrical_power": 0.0, GRID: 2000.0})          # para A–B: wchodzi
    _put(conn, T0 + 1800, {ROOM: 19.8, "electrical_power": 80.0, GRID: 2000.0})        # C busy: B–C, C–D odpadają
    _put(conn, T0 + 2700, {ROOM: 19.7, "electrical_power": 0.0, GRID: -300.0})
    _put(conn, T0 + 4500, {ROOM: 19.6, "electrical_power": 0.0, GRID: 1000.0})         # D–E: przerwa 1800 s
    _put(conn, T0 + 5100, {ROOM: 19.5, "electrical_power": 0.0, GRID: 500.0})          # E–F: 600 s, wchodzi
    out = an.telemetry_room_samples(conn, [ROOM], GRID, TZ)
    assert [(round(s, 6), h, e) for s, h, e in out[ROOM]] == [(-0.4, 1, 2.0), (-0.6, 2, 1.0)]
    # eksport tylko z dodatniej mocy sieci (ujemna = pobór → 0)
    _put(conn, T0 + 5700, {ROOM: 19.4, "electrical_power": 0.0, GRID: -400.0})          # G: pobór z sieci
    _put(conn, T0 + 6300, {ROOM: 19.3, "electrical_power": 0.0, GRID: -400.0})          # H
    out = an.telemetry_room_samples(conn, [ROOM], GRID, TZ)
    assert [e for _, _, e in out[ROOM]] == [2.0, 1.0, 0.5, 0.0]                       # max(0, moc) z próbki a
    # bez grid_key: eksport None; pokój bez klucza w bazie pominięty
    out = an.telemetry_room_samples(conn, [ROOM, "sensor.brak_temperature"], None, TZ)
    assert set(out) == {ROOM} and all(e is None for _, _, e in out[ROOM])
    conn.close()


def _syn(slopes_export, hour=12):
    return [(0.2 * e, hour, e) for e in slopes_export]


def test_room_dynamics_night_median_and_min_samples():                                   # (b1)
    res = an.room_dynamics({ROOM: [(-0.1, 2, None)] * 40})
    assert res[ROOM]["night"]["n"] == 40
    assert res[ROOM]["night"]["median_k_h"] == pytest.approx(-0.1)
    assert res[ROOM]["night"]["mean_k_h"] == pytest.approx(-0.1)
    assert res[ROOM]["solar"] is None
    assert an.room_dynamics({ROOM: [(-0.1, 2, None)] * 29}) is None                      # n < 30 → pokój pominięty


def test_room_dynamics_solar_slope_from_export():                                        # (b2)
    exports = [0.1 * i for i in range(40)]
    res = an.room_dynamics({ROOM: _syn(exports)})
    sol = res[ROOM]["solar"]
    assert sol["n"] == 40
    assert sol["k_h_per_kw"] == pytest.approx(0.2, abs=1e-3)
    assert sol["reliable"] is True
    assert res[ROOM]["night"] is None


def test_room_dynamics_constant_export_gives_no_solar():                                 # (b3)
    res = an.room_dynamics({ROOM: [(-0.1, 12, 1.0)] * 40, ROOM2: [(-0.1, 2, None)] * 40})
    assert ROOM not in res                                  # ani night, ani solar → pominięty
    assert res[ROOM2]["night"]["n"] == 40 and res[ROOM2]["solar"] is None


def test_room_dynamics_empty_room_skipped_and_all_empty_none():                          # (b4)
    res = an.room_dynamics({ROOM: [], ROOM2: [(-0.1, 2, None)] * 40})
    assert ROOM not in res and ROOM2 in res
    assert an.room_dynamics({ROOM: [], ROOM2: []}) is None
    assert an.room_dynamics({}) is None


def test_room_dynamics_rank_cooling_fastest_first():                                     # (b5)
    res = an.room_dynamics({ROOM: [(-0.1, 2, None)] * 40,
                            ROOM2: [(-0.3, 3, None)] * 40,
                            "sensor.x_temperature": [(0.5, 4, None)] * 40})
    assert res["rank_cooling"] == [ROOM2, ROOM, "sensor.x_temperature"]


def test_compute_report_rooms_none_and_gap_on_empty_db(tmp_path):                        # (c1)
    conn = _room_db(tmp_path)
    settings = {**SETTINGS, "day_zone_temp_entities": ROOM, "grid_power_entity": GRID, "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report["rooms"] is None
    assert any("Brak dynamiki pokoi" in g for g in report["data_gaps"])
    assert any("zastępnik" in g for g in report["data_gaps"])
    conn.close()


def test_compute_report_rooms_present_with_data(tmp_path):                               # (c2)
    conn = _room_db(tmp_path)
    for d in range(1, 11):
        for h in range(0, 4):                                                            # UTC 0–3 = 01–04 lokalnie
            for q in range(4):
                i = (d * 4 + h) * 4 + q
                ts = int(datetime(2026, 12, d, h, q * 15, tzinfo=timezone.utc).timestamp())
                _put(conn, ts, {ROOM: 20.0 - 0.01 * i, "electrical_power": 0.0, GRID: 1000.0})
    settings = {**SETTINGS, "day_zone_temp_entities": ROOM, "grid_power_entity": GRID, "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report["rooms"][ROOM]["night"]["n"] >= 30
    assert report["rooms"][ROOM]["night"]["median_k_h"] == pytest.approx(-0.04, abs=1e-3)
    assert report["rooms"]["rank_cooling"] == [ROOM]
    conn.close()


# --- E7 W1: straty zasobnika CWU (górne ograniczenie z przerw między cyklami) ---
DHW_T0 = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


def _chain(n=11, gap_h=2, drop_kh=0.4, kwh=1.5, cost=0.6, target=50.0):
    """n kolejnych cykli: każdy grzeje o 6 K w 1 h; między cyklami spadek drop_kh·gap_h K."""
    cycles, ws = [], 40.0
    for i in range(n):
        start = datetime.fromtimestamp(DHW_T0.timestamp() + i * (1 + gap_h) * 3600, timezone.utc)
        end = datetime.fromtimestamp(start.timestamp() + 3600, timezone.utc)
        cycles.append({"start": start.isoformat(), "end": end.isoformat(), "complete": True,
                       "water_start_c": round(ws, 2), "water_end_c": round(ws + 6, 2),
                       "kwh_total": kwh, "cost_pln": cost, "target_c": target})
        ws += 6 - drop_kh * gap_h
    return cycles


def test_dhw_standby_loss_median_and_money_per_day():                                    # (a)
    res = an.dhw_standby_loss(_chain())
    assert res["n_gaps"] == 10
    assert res["median_k_h"] == pytest.approx(0.4, abs=1e-3)
    assert res["kwh_per_k"] == pytest.approx(0.25)
    assert res["loss_kwh_day"] == pytest.approx(0.4 * 24 * 0.25, abs=1e-3)
    assert res["loss_pln_day"] == pytest.approx(0.4 * 24 * 0.25 * 0.4, abs=1e-3)
    assert res["per_k_setpoint_pln_day"] == pytest.approx(res["loss_pln_day"] / 30, abs=1e-4)
    assert res["upper_bound"] is True


def test_dhw_standby_loss_skips_gaps_over_three_hours():                                 # (b)
    assert an.dhw_standby_loss(_chain(gap_h=4)) is None                                 # 0 par krótkich przerw
    assert an.dhw_standby_loss(_chain(gap_h=3))["n_gaps"] == 10                         # 3 h włącznie


def test_dhw_standby_loss_skips_incomplete_or_without_start_temp():                     # (c)
    cyc = _chain()
    cyc[5]["complete"] = False
    assert an.dhw_standby_loss(cyc)["n_gaps"] == 8
    cyc = _chain()
    del cyc[5]["water_start_c"]
    assert an.dhw_standby_loss(cyc)["n_gaps"] == 8


def test_dhw_standby_loss_none_below_min_gaps():                                        # (d)
    cyc = _chain()
    cyc[2]["complete"] = False
    cyc[6]["complete"] = False                                                          # zostaje 6 par
    assert an.dhw_standby_loss(cyc) is None


def test_dhw_standby_loss_skips_negative_drop():                                         # (e)
    cyc = _chain()
    for c in cyc[5:]:                                                                   # B cieplejszy niż koniec A w parze (4,5)
        c["water_start_c"] = round(c["water_start_c"] + 1.8, 2)
        c["water_end_c"] = round(c["water_end_c"] + 1.8, 2)
    res = an.dhw_standby_loss(cyc)
    assert res["n_gaps"] == 9
    assert res["median_k_h"] == pytest.approx(0.4, abs=1e-3)


def _insert_cycles(conn, cycles):
    for c in cycles:
        conn.execute("INSERT OR REPLACE INTO dhw_cycles (start, end, data) VALUES (?, ?, ?)",
                     (c["start"], c["end"], json.dumps(c)))
    conn.commit()


def test_compute_report_dhw_loss_none_and_gap_on_empty_db(tmp_path):                    # (f1)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    report = an.compute_report(conn, {**SETTINGS, "timezone": "Europe/Warsaw"}, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report["dhw_loss"] is None
    assert any("za mało krótkich przerw" in g for g in report["data_gaps"])
    assert any("górne ograniczenie" in g for g in report["data_gaps"])
    conn.close()


def test_compute_report_dhw_loss_from_saved_cycles(tmp_path):                           # (f2)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    _insert_cycles(conn, _chain())
    report = an.compute_report(conn, {**SETTINGS, "timezone": "Europe/Warsaw"}, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report["dhw_loss"]["n_gaps"] == 10
    assert report["dhw_loss"]["median_k_h"] == pytest.approx(0.4, abs=1e-3)
    assert not any("za mało krótkich przerw" in g for g in report["data_gaps"])
    conn.close()


# --- A2: COP vs temperatura obiegu (Tc) i zasilania (Tuo) ---
TC, TUO = "condenser_temperature", "outdoor_unit_outlet_temperature"


def test_telemetry_cop_rows_skips_samples_before_cop_since(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    since = int(an.COP_SINCE.timestamp())
    _put(conn, since - 900, _cop_row(cop=5.0))
    _put(conn, since, _cop_row(cop=3.0))
    assert an.telemetry_cop_rows(conn) == [(3.0, 40.0, 0.0)]
    conn.close()


def test_telemetry_cop_rows_reads_other_key_and_skips_samples_without_it(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    _put(conn, COP_T + 1, {**_cop_row(tw=40.0), TC: 23.0})
    _put(conn, COP_T + 2, _cop_row(tw=41.0))                                                    # bez Tc
    _put(conn, COP_T + 3, {**_cop_row(mode=1.0), TC: 24.0})                                     # CWU
    assert an.telemetry_cop_rows(conn, TC) == [(3.0, 23.0, 0.0)]
    assert an.telemetry_cop_rows(conn, TUO) == []
    assert an.telemetry_cop_rows(conn) == [(3.0, 40.0, 0.0), (3.0, 41.0, 0.0)]
    conn.close()


def test_cop_grid_custom_edges():
    cls = str(an.outdoor_class(0.0))
    rows = [(4.0, 21.9, 0.0)] * 5 + [(3.0, 22.0, 0.0)] * 5 + [(2.0, 24.0, 0.0)] * 5
    grid = an.cop_grid(rows, edges=(22, 24))
    assert {k: v["mean"] for k, v in grid[cls].items()} == {"<22": 4.0, "22-24": 3.0, ">=24": 2.0}


def _cond_report(tmp_path, days=20, tc_slope=-0.1, tuo_slope=None, n=200):
    """Syntetyczna baza: COP liniowy w T zewn. i Tc albo (gdy `tuo_slope`) Tuo; próbki rozłożone na `days` dób UTC."""
    import random
    rng = random.Random(7)
    conn = dbm.get_conn(str(tmp_path / "cond.db"))
    dbm.migrate(conn)
    for i in range(n):
        to, tc, tuo = rng.uniform(-10, 10), rng.uniform(20, 27), rng.uniform(25, 35)
        cop = 5 + 0.05 * to + rng.gauss(0, 0.02)
        cop += tuo_slope * (tuo - 30) if tuo_slope is not None else tc_slope * (tc - 23)
        ts = (i % days) * 86400 + (i // days) * 600
        _put(conn, COP_T + ts, {"cop_estimated": cop, TC: tc, TUO: tuo, "ambient_air_temperature": to,
                        "compressor_frequency": 50.0, "working_mode": 2.0})
    report = an.compute_report(conn, {**SETTINGS, "outdoor_temp_entity": "out", "timezone": "Europe/Warsaw"},
                               datetime(2026, 12, 19, 12, 0), get_statistics=lambda *a, **k: None, get_states=lambda: [])
    conn.close()
    return report


def _tc_ideas(report):
    return [i for i in report["ideas"] if "temperatury obiegu grzewczego" in i]


def test_compute_report_reliable_tc_gives_idea(tmp_path):
    report = _cond_report(tmp_path)
    reg = report["cop_curve_cond"]["tc"]["regression"]
    assert reg["days"] == 20 and reg["reliable"] is True and reg["per_water_c"] == pytest.approx(-0.1, abs=0.01)
    assert report["cop_curve_cond"]["tc"]["grid"] and report["cop_curve_cond"]["tuo"]["regression"]
    [line] = _tc_ideas(report)
    assert f"+{-reg['pct_per_water_c']:.1f}% COP" in line and "do sprawdzenia testem" in line
    assert not any(g.startswith("COP vs Tc") or "Brak krzywej COP(Tc)" in g for g in report["data_gaps"])
    assert any("COP(Tuo) obciążone" in g for g in report["data_gaps"])


def test_compute_report_tc_under_14_days_gives_gap_not_idea(tmp_path):
    report = _cond_report(tmp_path, days=13)
    reg = report["cop_curve_cond"]["tc"]["regression"]
    assert reg["reliable_water"] is True and reg["reliable"] is False and not _tc_ideas(report)
    lo, hi = reg["water_range"]
    assert f"COP vs Tc: za mało danych na wniosek (13 dób, Tc od {lo:.1f} do {hi:.1f} °C)." in report["data_gaps"]


def test_compute_report_tc_positive_slope_gives_gap_not_idea(tmp_path):
    report = _cond_report(tmp_path, tc_slope=0.1)
    assert report["cop_curve_cond"]["tc"]["regression"]["reliable"] is True and not _tc_ideas(report)
    assert any("sprzeczne z fizyką" in g for g in report["data_gaps"])


def test_compute_report_tuo_never_reaches_advisor(tmp_path):
    report = _cond_report(tmp_path, tc_slope=0.0, tuo_slope=-0.1)
    cond = report["cop_curve_cond"]
    assert cond["tuo"]["regression"]["reliable"] is True and cond["tc"]["regression"]["reliable"] is False
    assert not _tc_ideas(report) and not any("Tuo" in i for i in report["ideas"])


def test_compute_report_without_tc_samples_names_gap(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    report = an.compute_report(conn, {**SETTINGS, "timezone": "Europe/Warsaw"}, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert "cop_curve_cond" not in report
    assert "Brak krzywej COP(Tc) — za mało próbek grzania." in report["data_gaps"]
    assert not any("COP(Tuo)" in g for g in report["data_gaps"])
    conn.close()


def _freq_db(tmp_path, days=20, slope=-0.02, n=200):
    """Syntetyczna baza: COP liniowy w T zewn. i częstotliwości sprężarki; próbki rozłożone na `days` dób UTC."""
    import random
    rng = random.Random(11)
    conn = dbm.get_conn(str(tmp_path / "freq.db"))
    dbm.migrate(conn)
    for i in range(n):
        to, hz = rng.uniform(-10, 10), rng.uniform(30, 80)
        cop = 4 + 0.05 * to + slope * (hz - 55) + rng.gauss(0, 0.02)
        _put(conn, COP_T + (i % days) * 86400 + (i // days) * 600, _cop_row(cop=cop, tout=to, freq=hz))
    return conn


def _freq_report(conn):
    report = an.compute_report(conn, {**SETTINGS, "timezone": "Europe/Warsaw"}, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    conn.close()
    return report


def _freq_ideas(report):
    return [i for i in report["ideas"] if "na sprężarce" in i]


def test_cop_freq_key_names_and_days(tmp_path):
    conn = _freq_db(tmp_path)
    out = an.cop_freq(conn)
    conn.close()
    reg = out["regression"]
    assert set(reg) == {"n", "intercept", "per_out_c", "per_hz", "se_hz", "t_hz", "pct_per_hz", "pct_per_out_c",
                        "mean_cop", "resid_sd", "out_range", "hz_range", "days", "reliable"}
    assert reg["per_hz"] == pytest.approx(-0.02, abs=0.001) and reg["days"] == 20 and reg["reliable"] is True
    assert 30 <= reg["hz_range"][0] < reg["hz_range"][1] <= 80


def test_cop_freq_grid_bands(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "bands.db"))
    dbm.migrate(conn)
    for i, hz in enumerate([49.0] * 5 + [50.0] * 5 + [65.0] * 5):
        _put(conn, COP_T + i + 1, _cop_row(freq=hz))
    out = an.cop_freq(conn)
    conn.close()
    assert out["regression"] is None                                                     # n < 30
    assert set(out["grid"][str(an.outdoor_class(0.0))]) == {"<50", "50-65", ">=65"}


def test_cop_freq_none_without_samples(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    assert an.cop_freq(conn) is None
    conn.close()


def test_compute_report_negative_freq_slope_says_less(tmp_path):
    report = _freq_report(_freq_db(tmp_path))
    reg = report["cop_freq"]["regression"]
    [line] = _freq_ideas(report)
    assert line == (f"COP: przy tej samej temperaturze zewn. każde 10 Hz mniej na sprężarce to ok. "
                    f"+{abs(reg['pct_per_hz']) * 10:.1f}% COP — argument za niską modulacją "
                    "(zależność z obserwacji, do sprawdzenia testem).")
    assert not any("częstotliwo" in g for g in report["data_gaps"])


def test_compute_report_positive_freq_slope_says_more(tmp_path):
    report = _freq_report(_freq_db(tmp_path, slope=0.02))
    reg = report["cop_freq"]["regression"]
    [line] = _freq_ideas(report)
    assert line == (f"COP: przy tej samej temperaturze zewn. każde 10 Hz więcej na sprężarce to ok. "
                    f"+{abs(reg['pct_per_hz']) * 10:.1f}% COP — argument za wyższą modulacją "
                    "(zależność z obserwacji, do sprawdzenia testem).")


def test_compute_report_freq_under_14_days_gives_gap_not_idea(tmp_path):
    report = _freq_report(_freq_db(tmp_path, days=13))
    reg = report["cop_freq"]["regression"]
    assert reg["reliable"] is False and not _freq_ideas(report)
    lo, hi = reg["hz_range"]
    assert f"COP vs częstotliwość: za mało danych na wniosek (13 dób, od {lo:.0f} do {hi:.0f} Hz)." in report["data_gaps"]


def test_compute_report_without_freq_samples_names_gap(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    report = _freq_report(conn)
    assert "cop_freq" not in report
    assert "Brak zależności COP od częstotliwości sprężarki — za mało próbek grzania." in report["data_gaps"]


# --- G: trafność modelu podłogi (floor_fit) ---
FLOOR_NOW = datetime(2026, 12, 19, 12, 0)


def _floor_db(tmp_path, days=40, fitted_ago=3, source=fm.SOURCE_SHADOW, flat=False, fitted_at=None):
    """Cykle co 15 min przez `days` dób do FLOOR_NOW; temperatura wg samego modelu (błąd ≈ 0) albo stała (`flat`)."""
    conn = dbm.get_conn(str(tmp_path / "floor.db"))
    dbm.migrate(conn)
    model = fm.FloorModel(source=source, fitted_at=fitted_at
                          or (FLOOR_NOW - timedelta(days=fitted_ago)).isoformat(timespec="minutes"))
    dbm.set_setting(conn, "floor_model_state", model.as_dict())
    n = days * 96
    tr = 18.0
    for i in range(n + 1):
        t_out = 8.0 + 6.0 * math.sin(2 * math.pi * i / 96)
        _floor_row(conn, FLOOR_NOW - timedelta(minutes=15 * (n - i)), 21.0 if flat else tr, t_out, 1.0)
        tr += 0.25 * (model.g * 1.0 - model.c * (tr - t_out))
    conn.commit()
    return conn


def _floor_row(conn, ts, indoor, outdoor, heat):
    conn.execute("INSERT INTO cycles (ts, loop, active_profile, write_enabled, indoor_temp_c, outdoor_temp_c, heat_kw) "
                 "VALUES (?, 'heiko', 'komfort', 0, ?, ?, ?)", (ts.isoformat(), indoor, outdoor, heat))


def test_floor_fit_keys_window_and_in_sample_share(tmp_path):
    conn = _floor_db(tmp_path)
    out = an.floor_fit(conn, FLOOR_NOW)
    assert set(out) == {"fitted_at", "source", "identified", "recent", "out_of_sample", "weekly"}
    assert out["fitted_at"] == "2026-12-16T12:00" and out["source"] == fm.SOURCE_SHADOW
    assert set(out["recent"]) == {"h1", "h3", "h6", "in_sample_share"}
    assert out["recent"]["in_sample_share"] == round((11 * 96 + 1) / (14 * 96 + 1), 2)   # końce okna włącznie
    for h in ("h1", "h3", "h6"):
        assert out["recent"][h]["rmse"] == pytest.approx(0.0, abs=0.01)
        assert out["recent"][h]["persist"] > out["recent"][h]["rmse"]
    oos = out["out_of_sample"]
    assert set(oos) == {"h1", "h3", "h6", "days", "reliable"}
    # poza [2.12 12:00, 16.12 12:00]: 9.11–2.12 (24 daty) i 16–19.12 (4 daty)
    assert oos["days"] == 28 and oos["reliable"] is True
    conn.close()


def test_floor_fit_weekly_seven_day_blocks_ascending(tmp_path):
    conn = _floor_db(tmp_path, days=21, fitted_ago=1)
    for i in range(50):                                                     # starszy blok z < 96 cyklami
        _floor_row(conn, FLOOR_NOW - timedelta(days=24) + timedelta(minutes=15 * i), 20.0, 5.0, 1.0)
    weekly = an.floor_fit(conn, FLOOR_NOW)["weekly"]
    assert [(w["start"], w["end"]) for w in weekly] == [
        ("2026-11-28", "2026-12-05"), ("2026-12-05", "2026-12-12"), ("2026-12-12", "2026-12-19")]
    assert [w["in_sample"] for w in weekly] == [True, True, True]
    assert all(set(w) == {"start", "end", "in_sample", "h1", "h3", "h6"} for w in weekly)
    conn.close()


def test_floor_fit_bootstrap_has_no_window(tmp_path):
    conn = _floor_db(tmp_path, source=fm.SOURCE_BOOTSTRAP)
    out = an.floor_fit(conn, FLOOR_NOW)
    assert out["recent"]["in_sample_share"] == 0.0
    assert out["out_of_sample"]["days"] == 41
    assert not any(w["in_sample"] for w in out["weekly"])
    conn.close()


def test_floor_fit_bootstrap_recognised_by_save_time(tmp_path):
    conn = _floor_db(tmp_path, source=fm.SOURCE_BALANCE)
    dbm.set_setting(conn, "floor_bootstrap", {"ok": True, "at": an.floor_fit(conn, FLOOR_NOW)["fitted_at"]})
    assert an.floor_fit(conn, FLOOR_NOW)["recent"]["in_sample_share"] == 0.0
    conn.close()


def test_floor_fit_ignores_timezones(tmp_path):
    conn = _floor_db(tmp_path, fitted_at="2026-12-16T12:00+01:00")
    assert an.floor_fit(conn, FLOOR_NOW.replace(tzinfo=TZ))["out_of_sample"]["days"] == 28
    conn.close()


def test_floor_fit_none_without_fitted_at_or_cycles(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    assert an.floor_fit(conn, FLOOR_NOW) is None                            # brak modelu
    dbm.set_setting(conn, "floor_model_state", fm.FloorModel(fitted_at="2026-12-16T12:00").as_dict())
    assert an.floor_fit(conn, FLOOR_NOW) is None                            # brak cykli
    conn.close()


def _floor_report(conn):
    report = an.compute_report(conn, {**SETTINGS, "timezone": "Europe/Warsaw"}, FLOOR_NOW,
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    conn.close()
    return report


def _floor_lines(report):
    return ([i for i in report["ideas"] if i.startswith("Model podłogi")],
            [g for g in report["data_gaps"] if g.startswith("Trafność modelu podłogi")])


def test_compute_report_floor_fit_good_model_no_lines(tmp_path):
    report = _floor_report(_floor_db(tmp_path))
    assert report["floor_fit"]["out_of_sample"]["reliable"] is True
    assert _floor_lines(report) == ([], [])


def test_compute_report_floor_fit_worse_than_persist_gives_idea(tmp_path):
    report = _floor_report(_floor_db(tmp_path, flat=True))
    h6 = report["floor_fit"]["out_of_sample"]["h6"]
    assert h6["rmse"] >= h6["persist"] == 0.0
    [line], gaps = _floor_lines(report)
    assert line == (f"Model podłogi: na 28 dobach spoza dopasowania prognoza 6 h myli się o {h6['rmse']:.2f} °C — "
                    f"nie lepiej niż „temperatura się nie zmieni” (0.00 °C); plan oparty na tym modelu traktuj ostrożnie.")
    assert not gaps


def test_compute_report_floor_fit_few_days_gives_gap_not_idea(tmp_path):
    report = _floor_report(_floor_db(tmp_path, days=20, flat=True))
    days = report["floor_fit"]["out_of_sample"]["days"]
    assert days < 14 and report["floor_fit"]["out_of_sample"]["reliable"] is False
    assert _floor_lines(report) == ([], [f"Trafność modelu podłogi: za mało dób spoza dopasowania na wniosek ({days})."])


def test_compute_report_floor_fit_missing_gives_gap(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    report = _floor_report(conn)
    assert "floor_fit" not in report
    assert _floor_lines(report) == ([], ["Trafność modelu podłogi: brak dopasowanego modelu albo za mało cykli."])


# --- H: potencjał PV dla planera (pv_shift) ---
GRID = "sensor.grid_power"
PV_SETTINGS = {**SETTINGS, "timezone": "Europe/Warsaw", "grid_power_entity": GRID}


def _pv_day(conn, day, cycles=96, export_w=2000.0, surplus_rce=0.2):
    """Doba cykli co 15 min od północy. Grzanie: 00:00–05:00 tanio (20×0,2 kWh po 0,6 zł), 06:00–08:00 w szczycie
    (8×0,5 kWh po 1,2 zł), 10:00–11:00 przy nadwyżce (4×0,1 kWh); 10:00–12:00 oddawanie `export_w`, poza tym pobór.
    Próbki sieci przesunięte o 5 min od cyklu."""
    for i in range(cycles):
        ts = day + timedelta(minutes=15 * i)
        peak, surplus = 24 <= i < 32, 40 <= i < 48
        grid_kwh = 0.2 if i < 20 else 0.5 if peak else 0.1 if 40 <= i < 44 else 0.0
        dbm.insert_cycle(conn, {"ts": ts.isoformat(), "loop": "heiko", "active_profile": "komfort", "write_enabled": 0,
                                "tariff_peak": int(peak), "price_pln_kwh": 1.2 if peak else 0.6,
                                "heating_active": int(grid_kwh > 0), "energy_kwh": grid_kwh, "grid_kwh": grid_kwh,
                                "rce_pln_kwh": surplus_rce if surplus else 0.3})
        _put(conn, int(ts.replace(tzinfo=TZ).timestamp()) + 300, {GRID: export_w if surplus else -500.0})


def _pv_db(tmp_path, days=1, **kw):
    conn = dbm.get_conn(str(tmp_path / "pv.db"))
    dbm.migrate(conn)
    conn.execute("PRAGMA synchronous=OFF")                                  # tysiące commitów syntetycznych cykli
    for d in range(days):
        _pv_day(conn, datetime(2026, 12, 1) + timedelta(days=d), **kw)
    return conn


def _pv_capacity(conn):
    """Zmierzona podłoga g = 0,25 i COP = 4 → pas 1 °C to 1 kWh elektryczna na dobę."""
    dbm.set_setting(conn, "floor_model_state", fm.FloorModel(g=0.25, identified=True).as_dict())
    for i in range(3):
        _put(conn, COP_T + 1000 + i, _cop_row(cop=4.0))


def test_pv_shift_both_variants_by_hand(tmp_path):
    conn = _pv_db(tmp_path)
    out = an.pv_shift(conn, PV_SETTINGS, TZ)
    conn.close()
    assert out == {"days": 1, "reliable": False, "min_export_kw": 0.5, "cap_kwh_day": None, "cop": None,
                   "heating_grid_kwh": 8.4,
                   "surplus": {"hours": 2.0, "surplus_kwh": 4.0, "shiftable_kwh": 8.0, "kwh": 4.0, "pln": 2.8},
                   "cheap": {"shiftable_kwh": 4.0, "kwh": 4.0, "pln": 2.4},
                   "months": {"2026-12": {"days": 1, "surplus_kwh": 4.0, "surplus_pln": 2.8,
                                          "cheap_kwh": 4.0, "cheap_pln": 2.4}}}


def test_pv_shift_capacity_limits_both_variants(tmp_path):
    conn = _pv_db(tmp_path)
    _pv_capacity(conn)
    out = an.pv_shift(conn, PV_SETTINGS, TZ)
    wider = an.pv_shift(conn, {**PV_SETTINGS, "heiko_comfort_band_day_c": 2.0}, TZ)
    dbm.set_setting(conn, "floor_model_state", fm.FloorModel(g=0.25, identified=False).as_dict())
    unmeasured = an.pv_shift(conn, PV_SETTINGS, TZ)
    conn.close()
    assert out["cap_kwh_day"] == 1.0 and out["cop"] == 4.0
    assert (out["surplus"]["kwh"], out["surplus"]["pln"]) == (1.0, 0.7)
    assert (out["cheap"]["kwh"], out["cheap"]["pln"]) == (1.0, 0.6)
    assert wider["cap_kwh_day"] == 2.0 and wider["surplus"]["kwh"] == 2.0
    assert unmeasured["cap_kwh_day"] is None and unmeasured["surplus"]["kwh"] == 4.0


def test_pv_shift_surplus_capped_by_pump_power(tmp_path):
    conn = _pv_db(tmp_path)
    for i in range(20):
        _put(conn, 5000 + i, {"electrical_power": 1000.0})
    for i in range(200):
        _put(conn, 9000 + i, {"electrical_power": 50.0})                      # bezczynność nie liczy się do percentyla
    out = an.pv_shift(conn, PV_SETTINGS, TZ)
    conn.close()
    assert out["surplus"]["surplus_kwh"] == 2.0 and out["surplus"]["kwh"] == 2.0


def test_pv_shift_export_threshold_from_settings(tmp_path):
    conn = _pv_db(tmp_path)
    out = an.pv_shift(conn, {**PV_SETTINGS, "pv_shift_min_export_kw": 3.0}, TZ)
    conn.close()
    assert out["min_export_kw"] == 3.0
    assert out["surplus"] == {"hours": 0.0, "surplus_kwh": 0.0, "shiftable_kwh": 8.4, "kwh": 0.0, "pln": 0.0}


def test_pv_shift_negative_gain_counts_as_zero(tmp_path):
    conn = _pv_db(tmp_path, surplus_rce=2.0)
    out = an.pv_shift(conn, PV_SETTINGS, TZ)
    conn.close()
    assert (out["surplus"]["kwh"], out["surplus"]["pln"]) == (0.0, 0.0)
    assert (out["cheap"]["kwh"], out["cheap"]["pln"]) == (4.0, 2.4)


def test_pv_shift_skips_incomplete_and_summer_days(tmp_path):
    conn = _pv_db(tmp_path)
    _pv_day(conn, datetime(2026, 12, 2), cycles=79)
    _pv_day(conn, datetime(2026, 7, 1))
    _pv_day(conn, datetime(2026, 12, 3))
    conn.execute("UPDATE cycles SET rce_pln_kwh = NULL WHERE ts >= '2026-12-03' AND ts < '2026-12-03T05'")   # 76 kompletnych
    out = an.pv_shift(conn, PV_SETTINGS, TZ)
    conn.close()
    assert out["days"] == 1 and out["heating_grid_kwh"] == 8.4 and list(out["months"]) == ["2026-12"]


def test_pv_shift_none_without_data(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    assert an.pv_shift(conn, PV_SETTINGS, TZ) is None                       # pusta baza
    _pv_day(conn, datetime(2026, 12, 1))
    assert an.pv_shift(conn, {**PV_SETTINGS, "grid_power_entity": ""}, TZ) is None
    assert an.pv_shift(conn, {**PV_SETTINGS, "grid_power_entity": "sensor.other"}, TZ) is None
    conn.close()


def _pv_report(conn):
    report = an.compute_report(conn, PV_SETTINGS, datetime(2026, 12, 19, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    conn.close()
    return report


def _pv_lines(report):
    return ([i for i in report["ideas"] if i.startswith("PV i taryfa")],
            [g for g in report["data_gaps"] if g.startswith("Potencjał PV")])


def test_compute_report_pv_shift_reliable_gives_idea(tmp_path):
    conn = _pv_db(tmp_path, days=14)
    _pv_capacity(conn)
    report = _pv_report(conn)
    assert report["pv_shift"]["reliable"] is True and report["pv_shift"]["days"] == 14
    assert _pv_lines(report) == (
        ["PV i taryfa: na 14 dobach grzewczych najwyżej 14 kWh (ok. 9.80 zł) grzania dało się przenieść na "
         "nadwyżkę PV, a bez PV — ze szczytu popołudniowego na tanią strefę najwyżej 14 kWh (ok. 8.40 zł); to górne granice, "
         "nie obietnica (warianty się nie sumują)."],
        ["Potencjał PV to górna granica: oddawanie widziane za baterią i zużyciem domu, próbka co 15 min; "
         "pomija kolejność godzin w dobie i straty z cieplejszego domu."])


def test_compute_report_pv_shift_without_capacity_gives_gap(tmp_path):
    report = _pv_report(_pv_db(tmp_path, days=14))
    assert report["pv_shift"]["reliable"] is False
    assert _pv_lines(report) == ([], ["Potencjał PV: bez zmierzonej pojemności podłogi (albo COP) wynik nie jest wnioskiem."])


def test_compute_report_pv_shift_few_days_gives_gap(tmp_path):
    conn = _pv_db(tmp_path, days=13)
    _pv_capacity(conn)
    assert _pv_lines(_pv_report(conn)) == ([], ["Potencjał PV: za mało dób na wniosek (13)."])


def test_compute_report_without_pv_data_gives_gap(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    report = _pv_report(conn)
    assert "pv_shift" not in report
    assert _pv_lines(report) == ([], ["Potencjał PV: za mało dób z kompletem danych o grzaniu i oddawaniu do sieci."])


# --- I: punkt równowagi budynku (balance_point) ---
BAL_NOW = datetime(2026, 12, 19, 12, 0)
BAL_SETTINGS = {**SETTINGS, "timezone": "Europe/Warsaw"}


def _bal_day(conn, back, temp, kwh, samples=96):
    """Doba `back` dni przed BAL_NOW: streszczenie energii i `samples` próbek T co 15 min od północy."""
    day = BAL_NOW.date() - timedelta(days=back)
    conn.execute("INSERT INTO daily_summary (day, topic, data) VALUES (?, 'energy', ?)",
                 (day.isoformat(), json.dumps({"kwh": kwh})))
    start = int(datetime(day.year, day.month, day.day, tzinfo=TZ).timestamp())
    conn.execute("INSERT OR IGNORE INTO telemetry_keys (name) VALUES ('ambient_air_temperature')")
    kid = conn.execute("SELECT id FROM telemetry_keys WHERE name = 'ambient_air_temperature'").fetchone()[0]
    conn.executemany("INSERT INTO telemetry (ts, key_id, value) VALUES (?, ?, ?)",
                     [(start + 900 * i, kid, temp) for i in range(samples)])
    conn.commit()


def _bal_db(tmp_path, temps=None, tb=12.25, base=8.0, slope=1.5, noise=0.0):
    conn = dbm.get_conn(str(tmp_path / "bal.db"))
    dbm.migrate(conn)
    conn.execute("PRAGMA synchronous=OFF")
    for i, t in enumerate(temps if temps is not None else [float(i % 20) for i in range(60)]):
        _bal_day(conn, i + 1, t, base + slope * max(0.0, tb - t) + noise * ((i * 7) % 5 - 2))
    return conn


def test_balance_point_recovers_known_model(tmp_path):
    conn = _bal_db(tmp_path)
    for i in range(3):
        _put(conn, COP_T + 1000 + i, _cop_row(cop=4.0))
    out = an.balance_point(conn, BAL_SETTINGS, BAL_NOW)
    conn.close()
    assert (out["tb_c"], out["base_kwh"], out["slope_kwh_k"]) == (12.25, 8.0, 1.5)
    assert out["tb_range"] == [12.25, 12.25] and out["reliable"] is True
    assert (out["days"], out["days_heating"], out["days_flat"]) == (60, 39, 21)
    assert (out["cop"], out["w_per_k"], out["hdd_base_c"]) == (4.0, 250.0, 14.0)
    assert out["rmse"] == 0.0 and out["rmse_base14"] > 0 and out["rmse_hdd14"] > out["rmse_base14"]
    assert out["t_range"] == [0.0, 19.0]


def test_balance_point_noisy_range_contains_truth_and_cop_missing(tmp_path):
    conn = _bal_db(tmp_path, noise=1.0)
    out = an.balance_point(conn, BAL_SETTINGS, BAL_NOW)
    conn.close()
    lo, hi = out["tb_range"]
    assert lo < hi and lo <= out["tb_c"] <= hi and lo <= 12.25 <= hi
    assert out["t"] > 2 and out["cop"] is None and out["w_per_k"] is None


def test_balance_point_rmse_against_base14_by_hand(tmp_path):
    conn = _bal_db(tmp_path, temps=[4.0, 9.0, 14.0, 19.0], tb=14.0, base=4.0, slope=2.0)
    out = an.balance_point(conn, BAL_SETTINGS, BAL_NOW)
    conn.close()
    # y = 24, 14, 4, 4; x = 10, 5, 0, 0 → r = 310/125 = 2,48; reszty −0,8, 1,6, 4, 4 → RMSE = sqrt(35,2/4)
    assert (out["rmse"], out["rmse_base14"], out["rmse_hdd14"]) == (0.0, 0.0, 2.97)
    assert out["reliable"] is False                                          # po 2 doby z każdej strony


def test_balance_point_skips_today_old_vacation_and_thin_days(tmp_path):
    conn = _bal_db(tmp_path)
    _bal_day(conn, 0, 0.0, 500.0)                                            # dzisiejsza
    _bal_day(conn, 366, 0.0, 500.0)                                          # starsza niż 365 dób
    _bal_day(conn, 61, 0.0, 500.0, samples=79)                               # za mało próbek
    _bal_day(conn, 62, 0.0, 0.0)                                             # bez energii
    _bal_day(conn, 70, 0.0, 500.0)                                           # urlop
    day = (BAL_NOW.date() - timedelta(days=70)).isoformat()
    out = an.balance_point(conn, {**BAL_SETTINGS, "vacation_enabled": True, "vacation_from": day,
                                  "vacation_to": day}, BAL_NOW)
    conn.close()
    assert out["days"] == 60 and (out["tb_c"], out["base_kwh"]) == (12.25, 8.0)


def test_balance_point_unreliable_with_few_warm_days_or_grid_edge(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    conn = _bal_db(tmp_path / "a", temps=[float(i % 12) for i in range(40)] + [15.0] * 13)
    out = an.balance_point(conn, BAL_SETTINGS, BAL_NOW)
    conn.close()
    assert out["days_flat"] == 13 and out["reliable"] is False
    conn = _bal_db(tmp_path / "b", temps=[float(i % 20 - 8) for i in range(60)] + [20.0] * 10, tb=6.0)
    out = an.balance_point(conn, BAL_SETTINGS, BAL_NOW)
    conn.close()
    assert out["tb_range"][0] == 6.0 and min(out["days_heating"], out["days_flat"]) >= 14
    assert out["reliable"] is False


def test_balance_point_none_without_data_or_too_few_days(tmp_path):
    conn = _bal_db(tmp_path, temps=[])
    assert an.balance_point(conn, BAL_SETTINGS, BAL_NOW) is None
    for back, t in ((1, 0.0), (2, 5.0), (3, 10.0)):
        _bal_day(conn, back, t, 30.0 - t)
    assert an.balance_point(conn, BAL_SETTINGS, BAL_NOW) is None            # n = 3
    conn.close()


def _bal_report(conn):
    report = an.compute_report(conn, BAL_SETTINGS, BAL_NOW, get_statistics=lambda *a, **k: None,
                               get_states=lambda: [])
    conn.close()
    return report


def _bal_lines(report):
    return ([i for i in report["ideas"] if i.startswith("Punkt równowagi")],
            [g for g in report["data_gaps"] if g.startswith("Punkt równowagi")])


BAL_CAVEAT = ("Punkt równowagi: z dobowych sum, bez bezwładności domu, słońca i wiatru; niepewność jest większa, "
              "niż wynika z dopasowania (kolejne doby są do siebie podobne); T z czujnika przy jednostce zewnętrznej.")


def test_compute_report_balance_reliable_gives_idea_and_caveat(tmp_path):
    conn = _bal_db(tmp_path)
    for i in range(3):
        _put(conn, COP_T + 1000 + i, _cop_row(cop=4.0))
    report = _bal_report(conn)
    assert report["balance"]["reliable"] is True
    assert _bal_lines(report) == (
        ["Punkt równowagi: ogrzewanie dochodzi od ok. 12.2 °C; każdy 1 °C chłodniej to ok. "
         "+1.5 kWh/dobę (ok. 250 W/K strat), stała część (CWU i czuwanie) 8.0 kWh/dobę. Stopniodni add-onu liczone "
         "są od 14 °C, czyli powyżej tego punktu."], [BAL_CAVEAT])


def test_compute_report_balance_without_cop_and_above_hdd_base(tmp_path):
    report = _bal_report(_bal_db(tmp_path, temps=[float(i % 24) for i in range(72)], tb=15.0))
    assert _bal_lines(report)[0] == [
        "Punkt równowagi: ogrzewanie dochodzi od ok. 15.0 °C; każdy 1 °C chłodniej to ok. "
        "+1.5 kWh/dobę, stała część (CWU i czuwanie) 8.0 kWh/dobę."]


def test_compute_report_balance_unreliable_gives_gap_not_idea(tmp_path):
    report = _bal_report(_bal_db(tmp_path, temps=[float(i % 12) for i in range(40)] + [15.0] * 13))
    assert _bal_lines(report) == (
        [], ["Punkt równowagi: za mało danych na wniosek (53 dób: 40 grzewczych, 13 bez grzania)."])


def test_compute_report_balance_without_data_gives_gap(tmp_path):
    report = _bal_report(_bal_db(tmp_path, temps=[]))
    assert "balance" not in report
    assert _bal_lines(report) == ([], ["Punkt równowagi: za mało dób z energią pompy i temperaturą."])


# --- E7: nazwy pokoi, identified, luka o bezwładności ---
def test_compute_report_room_names_only_nonempty_friendly_names(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    calls = []

    def states():
        calls.append(1)
        return [{"entity_id": "a", "attributes": {"friendly_name": "Salon"}},
                {"entity_id": "b", "attributes": {"friendly_name": ""}},
                {"entity_id": "c", "attributes": {"friendly_name": "Obca"}}]

    report = an.compute_report(conn, {**SETTINGS, "day_zone_temp_entities": "a,b,d", "timezone": "Europe/Warsaw"},
                               datetime(2026, 12, 19, 12, 0), get_statistics=lambda *a, **k: None, get_states=states)
    conn.close()
    assert report["room_names"] == {"a": "Salon"} and len(calls) == 1


def test_floor_fit_reports_identified(tmp_path):
    conn = _floor_db(tmp_path)
    assert an.floor_fit(conn, FLOOR_NOW)["identified"] is False
    dbm.set_setting(conn, "floor_model_state", {**dbm.get_setting(conn, "floor_model_state"), "identified": True})
    assert an.floor_fit(conn, FLOOR_NOW)["identified"] is True
    conn.close()


INERTIA_OLD = "Bezwładność domu nie jest zidentyfikowana"
INERTIA_NEW = ("Model podłogi jest zidentyfikowany z danych (jedna strefa, jedna zima) — przewidywane skutki zmian "
               "nastaw to wciąż przybliżenie.")


def test_gaps_inertia_sentence_follows_identified():
    now = datetime(2026, 12, 19)
    fit = {"out_of_sample": {"reliable": True}, "identified": True}
    gaps = an.data_gaps({"floor_fit": fit}, now)
    assert INERTIA_NEW in gaps and not any(g.startswith(INERTIA_OLD) for g in gaps)
    for report in ({}, {"floor_fit": {**fit, "identified": False}}):
        gaps = an.data_gaps(report, now)
        assert INERTIA_NEW not in gaps and any(g.startswith(INERTIA_OLD) for g in gaps)


def test_balance_point_vacation_without_start_keeps_history(tmp_path):
    out = an.balance_point(_bal_db(tmp_path), {"vacation_enabled": True, "vacation_from": "", "vacation_to": "2099-01-01"},
                                 BAL_NOW)
    assert out and out["days"] > 3


def test_pv_shift_skips_dhw_transition_step(tmp_path):
    conn = _pv_db(tmp_path)
    before = an.pv_shift(conn, PV_SETTINGS, TZ)["heating_grid_kwh"]
    conn.execute("UPDATE cycles SET heat_kw = 0 WHERE ts = ?", (datetime(2026, 12, 1, 6, 0).isoformat(),))
    assert an.pv_shift(conn, PV_SETTINGS, TZ)["heating_grid_kwh"] == before - 0.5


def test_compute_report_survives_cop_trend_failure(tmp_path, monkeypatch):
    from heiko_predictive_control import cop_trend

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(cop_trend, "section", boom)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    settings = {**SETTINGS, "day_zone_temp_entities": "a,b", "outdoor_temp_entity": "out", "pump_energy_entity": "e",
                "timezone": "Europe/Warsaw"}
    report = an.compute_report(conn, settings, datetime(2026, 9, 26, 12, 0),
                               get_statistics=lambda *a, **k: None, get_states=lambda: [])
    assert report.get("cop_trend") is None
    conn.close()


def test_report_peak_share_counts_only_grid_import(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "g.db"))
    dbm.migrate(conn)
    hs = hours(1, 2)
    for st in hs:
        loc = datetime.fromtimestamp(st / 1000, tz=timezone.utc).astimezone(TZ)
        zone = "evening_peak" if 16 <= loc.hour < 21 else "other"
        conn.execute("INSERT INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                     "VALUES (?, 'G13', ?, ?, NULL, 1.0, 'x', 'x')",
                     (loc.strftime("%Y-%m-%dT%H"), zone, int(zone == "evening_peak")))
    conn.commit()
    settings = {**SETTINGS, "heiko_bootstrap_outdoor_entity": "out", "pump_energy_entity": "e",
                "day_zone_temp_entities": "z"}
    from heiko_predictive_control import energy_source as es
    grid_id = es.entities(settings)["grid_import"]
    series = {"z": [{"start": s, "mean": 21.0} for s in hs],
              "out": [{"start": s, "mean": 4.0} for s in hs], "e": [{"start": s, "change": 1.0} for s in hs],
              grid_id: [{"start": s, "change": 0.0} for s in hs]}              # cała energia z PV/baterii

    def get_statistics(ids, *args, **kwargs):
        return {i: series[i] for i in ids if i in series}

    report = an.compute_report(conn, settings, datetime(2026, 9, 1, tzinfo=timezone.utc),
                               get_statistics=get_statistics, get_states=lambda: [])
    conn.close()
    assert report["energy"]["peak_share"]["overall"] == 0.0


def test_pv_shift_does_not_count_morning_peak_as_peak(tmp_path):
    conn = _pv_db(tmp_path)
    for h in range(24):
        zone = "morning_peak" if 6 <= h < 9 else "other"
        conn.execute("INSERT INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                     "VALUES (?, 'G13', ?, ?, NULL, 1.0, 'x', 'x')",
                     (f"2026-12-01T{h:02d}", zone, int(zone != "other")))
    conn.commit()
    out = an.pv_shift(conn, PV_SETTINGS, TZ)
    conn.close()
    assert out["cheap"]["shiftable_kwh"] == 0.0


# ── komfort: bieżący sezon, a bez danych poprzedni (0.41.1) ─────────────

ZONE = "sensor.termometr_biuro_temperature"


def _comfort_stats(first: datetime, hours: int, temp: float) -> dict:
    ms = [int((first + timedelta(hours=i)).timestamp() * 1000) for i in range(hours)]
    return {ZONE: [{"start": m, "mean": temp} for m in ms], "out": [{"start": m, "mean": 0.0} for m in ms]}


def _comfort_report(tmp_path, now: datetime, current, previous=None):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    settings = {**SETTINGS, "day_zone_temp_entities": ZONE, "outdoor_temp_entity": "out", "timezone": "Europe/Warsaw"}
    previous = previous or _comfort_stats(datetime(2026, 1, 1, tzinfo=timezone.utc), 500, 20.0)

    def stats(ids, start, end, **kw):
        if kw.get("period"):
            return None
        if start.startswith("2025-10-15"):
            return previous
        return current if start.startswith("2026-10-15") else None
    return an.compute_report(conn, settings, now, get_statistics=stats,
                             get_states=lambda: [{"entity_id": ZONE, "state": "20",
                                                  "attributes": {"friendly_name": "Termometr pokój A Temperature"}}])


def test_report_comfort_uses_running_season_when_enough_hours(tmp_path):
    now = datetime(2026, 12, 30, 12, 0)
    current = _comfort_stats(datetime(2026, 11, 1, tzinfo=timezone.utc), an.MIN_COMFORT_HOURS, 17.0)
    r = _comfort_report(tmp_path, now, current)
    c = r["comfort"]
    assert (c["season"], c["current"], c["fallback"], c["hours"]) == ("2026/27", True, None, an.MIN_COMFORT_HOURS)
    assert c["rooms"][ZONE]["below_h"] == an.MIN_COMFORT_HOURS
    assert r["room_names"] == {ZONE: "pokój A"}
    assert r["window"]["start"] == "2025-10-15"                       # reszta raportu bez zmian


@pytest.mark.parametrize("current,why", [
    (_comfort_stats(datetime(2026, 11, 1, tzinfo=timezone.utc), an.MIN_COMFORT_HOURS - 1, 17.0), "short"),
    ({}, "short"), (None, "fetch")])
def test_report_comfort_falls_back_to_last_full_season(tmp_path, current, why):
    c = _comfort_report(tmp_path, datetime(2026, 12, 30, 12, 0), current)["comfort"]
    assert (c["season"], c["current"], c["fallback"], c["hours"]) == ("2025/26", False, why, 500)


def test_report_comfort_between_seasons_is_the_finished_one(tmp_path):
    c = _comfort_report(tmp_path, datetime(2026, 9, 26, 12, 0), None)["comfort"]
    assert (c["season"], c["current"], c["fallback"]) == ("2025/26", False, None)


def test_report_comfort_names_a_sensor_without_data(tmp_path):
    current = _comfort_stats(datetime(2026, 11, 1, tzinfo=timezone.utc), an.MIN_COMFORT_HOURS, 17.0)
    del current[ZONE]
    c = _comfort_report(tmp_path, datetime(2026, 12, 30, 12, 0), current)["comfort"]
    assert (c["fallback"], c["missing"]) == ("missing", [ZONE])
    assert "pokój A" in c["why"]


@pytest.mark.parametrize("fallback,season,kept", [
    ("fetch", "2026/27", True), ("fetch", "2025/26", False), ("short", "2026/27", False)])
def test_failed_fetch_keeps_running_season_comfort(fallback, season, kept):
    old = {"current": True, "season": season}
    report = {"window": {"start": "2025-10-15"}, "comfort": {"fallback": fallback}}
    an._keep_running_comfort(report, {"comfort": old})
    assert (report["comfort"] is old) is kept


def test_clean_room_name():
    assert an.clean_room_name("Termometr łazienka góra Temperature") == "łazienka góra"
    assert an.clean_room_name("Salon") == "Salon"
