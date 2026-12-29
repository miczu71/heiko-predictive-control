import inspect
import logging
from datetime import datetime, timedelta

import pytest

from heiko_predictive_control import cycle, ha_client
from heiko_predictive_control import db as dbm
from heiko_predictive_control import floor_learn
from heiko_predictive_control import floor_model as fm


def test_average_temp_skips_none():
    assert cycle.average_temp([20.0, None, 22.0]) == 21.0


def test_average_temp_all_none():
    assert cycle.average_temp([None, None]) is None


def test_mode_flags_reads_pump_working_mode_text():
    assert cycle.mode_flags("Heating") == (True, False)
    assert cycle.mode_flags("Sanitary Hot Water") == (False, True)
    assert cycle.mode_flags("Standby") == (False, False)
    assert cycle.mode_flags(None) == (False, False)
    assert cycle.mode_flags("2") == (True, False) and cycle.mode_flags("1") == (False, True)


def test_parse_forecast_converts_and_skips_bad_points():
    pts = cycle.parse_forecast([
        {"datetime": "2026-01-14T12:00:00", "temperature": 3.5},
        {"datetime": "2026-01-14T13:00:00", "temperature": None},
        {"datetime": "nonsense", "temperature": 1.0},
        {"datetime": "2026-01-14T11:00:00", "temperature": 2.0},
    ])
    assert [p[1] for p in pts] == [2.0, 3.5]                # posortowane, bez błędnych
    assert cycle.parse_forecast(None) == []


# ── run_heiko_cycle ───────────────────────────────────────────────────────

NOW = datetime(2026, 1, 14, 10, 7)                          # środa
CURVE_A = {f"number.heiko_heat_pump_curve_ambient_temp_{i}": v for i, v in enumerate([-13, -7, 0, 7, 13], 1)}
CURVE_W = {f"number.heiko_heat_pump_curve_water_temp_{i}": v for i, v in enumerate([27, 26, 25, 24, 23], 1)}
SETTINGS = {
    "day_zone_temp_entities": "sensor.z1,sensor.z2,sensor.z3", "outdoor_temp_entity": "sensor.out",
    "pump_energy_entity": "sensor.energy", "weather_entity": "weather.home",
    "heiko_enabled": False, "heiko_room_min_c": 18.5,
    "heiko_water_min_c": 20.0, "heiko_water_max_c": 32.0,
}


class World:
    def __init__(self, rooms=(20.4, 20.7, 20.6), energy=100.0, mode="Standby"):
        self.rooms = list(rooms)
        self.energy = energy
        self.mode = mode
        self.numeric = {"sensor.out": 2.0, **CURVE_A, **CURVE_W}

    def get_state(self, entity):
        if entity.startswith("sensor.z"):
            return {"state": str(self.rooms[int(entity[-1]) - 1]),
                    "attributes": {"friendly_name": f"Pokój {entity[-1]}"}}
        if entity == "sensor.heiko_heat_pump_working_mode_2":
            return {"state": self.mode, "attributes": {}}
        return None

    def get_numeric(self, entity):
        if entity == "sensor.energy":
            return self.energy
        if entity == "sensor.heiko_heat_pump_condenser_temperature":
            return 26.0
        return self.numeric.get(entity)

    def get_bool(self, entity):
        return {"binary_sensor.workday": True}.get(entity)

    def forecast(self, entity):
        return [{"datetime": (NOW + timedelta(hours=h)).isoformat(), "temperature": 2.0 - 0.1 * h}
                for h in range(48)]


def _run(conn, world, now, settings=None):
    return cycle.run_heiko_cycle(conn, settings or SETTINGS, now, get_state=world.get_state,
                                  get_numeric=world.get_numeric, get_bool=world.get_bool,
                                  get_forecast=world.forecast)


def seed_tariff(c, start, hours, fetched_at=None):
    """Harmonogram z pv_roi w `tariff_hours`: G12w (szczyt 6–13 i 15–22), `hours` godzin od `start`."""
    stamp = (fetched_at or NOW).isoformat(timespec="seconds")
    for i in range(hours):
        dt = start + timedelta(hours=i)
        peak = 6 <= dt.hour < 13 or 15 <= dt.hour < 22
        c.execute("INSERT OR REPLACE INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                  "VALUES (?, 'G12w', ?, ?, ?, ?, 'invoice', ?)",
                  (dt.strftime("%Y-%m-%dT%H"), "peak" if peak else "offpeak", int(peak),
                   "expensive" if peak else "cheap", 1.2304 if peak else 0.6306, stamp))
    c.commit()


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    seed_tariff(c, datetime(2026, 1, 13, 0), 96)
    return c


@pytest.fixture(autouse=True)
def no_writes(monkeypatch):
    """Pętla A w fazie cienia NIGDY nie pisze do HA — każde wywołanie usługi wywraca test."""
    def boom(*a, **k):
        raise AssertionError("pętla A wywołała usługę HA")
    monkeypatch.setattr(ha_client, "call_service", boom)
    monkeypatch.setattr(ha_client, "notify", boom)


def test_first_cycle_stores_small_plan_document_and_row(conn):
    row = _run(conn, World(), NOW)
    assert row["indoor_temp_c"] == pytest.approx(20.5667, abs=1e-3)
    assert row["base_curve_c"] == pytest.approx(24.714, abs=0.01)    # krzywa przy +2°C
    assert row["active_profile"] == cycle.HEIKO_NO_PROFILE
    assert not {"setpoint_komfort", "setpoint_ekonomia", "plan_setpoint_c"} & set(row)
    assert row["min_room_c"] == 20.4 and row["min_room_name"] == "Pokój 1"
    assert row["energy_kwh"] is None                                 # pierwszy cykl: nie ma różnicy
    plan = dbm.get_setting(conn, "heiko_plan")
    assert set(plan) == {"generated", "horizon_h", "fuse_active", "min_room_c", "min_room_name", "uniform_shift"}
    assert plan["generated"] == NOW.isoformat(timespec="seconds") and plan["horizon_h"] == 36
    assert plan["fuse_active"] is False and plan["min_room_c"] == 20.4 and plan["min_room_name"] == "Pokój 1"
    stored = dbm.latest_cycle(conn, "heiko")
    assert stored["write_enabled"] == 0 and stored["active_profile"] == cycle.HEIKO_NO_PROFILE
    assert stored["setpoint_komfort"] is None and stored["setpoint_ekonomia"] is None and stored["plan_setpoint_c"] is None


def test_cycle_uniform_shift_numbers_are_unchanged(conn):
    """Energia i temperatury z cyklu 0.39 (plan blokowy); koszt od 0.41 liczony po jednej cenie (celowa zmiana)."""
    _run(conn, World(), NOW)
    assert dbm.get_setting(conn, "heiko_plan")["uniform_shift"] == {
        "horizon_h": 36.0, "base": {"mean_temp_c": 19.92, "min_temp_c": 19.84},
        "-1": {"cost_day_delta_pln": -0.65, "energy_day_delta_kwh": -0.634, "energy_horizon_delta_kwh": -1.685,
               "end_temp_delta_c": -0.68, "mean_temp_delta_c": -0.39, "min_temp_c": 19.18},
        "+1": {"cost_day_delta_pln": 0.763, "energy_day_delta_kwh": 0.745, "energy_horizon_delta_kwh": 1.795,
               "end_temp_delta_c": 0.68, "mean_temp_delta_c": 0.39, "min_temp_c": 20.05}}


def test_second_cycle_measures_heat_and_model_error(conn):
    world = World(mode="Heating")
    _run(conn, world, NOW)
    world.energy += 0.5                                              # 0,5 kWh w 15 min
    world.rooms = [20.5, 20.8, 20.7]
    row = _run(conn, world, NOW + timedelta(minutes=15))
    assert row["energy_kwh"] == pytest.approx(0.5)
    assert row["heat_kw"] == pytest.approx(fm.measured_heat_kw(0.5, 0.25, 2.0, 26.0), rel=1e-3)
    assert row["heating_active"] == 1 and row["dhw_active"] == 0
    assert row["model_err_c"] is not None
    assert dbm.get_setting(conn, "floor_state")["qf"] > 0


def test_dhw_step_is_not_counted_as_room_heating(conn):
    world = World(mode="Standby")
    _run(conn, world, NOW)
    world.energy += 0.8
    world.mode = "Sanitary Hot Water"
    row = _run(conn, world, NOW + timedelta(minutes=15))
    assert row["energy_kwh"] == pytest.approx(0.8) and row["heat_kw"] == 0.0
    assert row["dhw_active"] == 1


def test_cold_room_activates_fuse(conn):
    _run(conn, World(rooms=(20.6, 18.0, 20.6)), NOW)
    plan = dbm.get_setting(conn, "heiko_plan")
    assert plan["fuse_active"] is True and plan["min_room_c"] == 18.0


def test_unavailable_sensor_is_left_out_of_average(conn):
    world = World()
    world.get_state = lambda e, w=world: (None if e == "sensor.z2" else World.get_state(w, e))
    row = _run(conn, world, NOW)
    assert row["indoor_temp_c"] == pytest.approx(20.5)               # (20,4 + 20,6) / 2


def test_missing_outdoor_skips_cycle_but_records_row(conn):
    world = World()
    world.numeric.pop("sensor.out")
    row = _run(conn, world, NOW)
    assert dbm.get_setting(conn, "heiko_plan") is None
    assert dbm.latest_cycle(conn, "heiko") is not None


def test_missing_curve_points_skip_plan(conn):
    world = World()
    for k in CURVE_A:
        world.numeric.pop(k)
    _run(conn, world, NOW)
    assert dbm.get_setting(conn, "heiko_plan") is None


def test_old_ewma_state_is_ignored_and_default_model_is_used(conn):
    """Stary k_loss z EWMA jest obalony przez dane zimowe — nie zasila nowego modelu."""
    dbm.set_setting(conn, "heiko_model_state", {"k_loss": 0.0553, "k_gain": 0.15, "samples_seen": 40})
    _run(conn, World(), NOW)
    model = floor_learn.load_model(conn)
    assert model.c == fm.DEFAULT_C and model.source == fm.SOURCE_DEFAULT


class ObservingWorld(World):
    """Świat z krzywą ON i celem wody z pompy (sensor) + przesunięciem krzywej."""
    def __init__(self, water_target, curve="on", shift=0.0, **kw):
        super().__init__(**kw)
        self.numeric["sensor.heiko_heat_pump_water_temperature_setpoint"] = water_target
        self.numeric["number.heiko_heat_pump_heating_curve_parallel_shift"] = shift
        self.curve = curve

    def get_state(self, entity):
        if entity == "switch.curve":
            return {"state": self.curve, "attributes": {}}
        return super().get_state(entity)


OBS = {**SETTINGS, "heiko_curve_switch_entity": "switch.curve"}


def test_records_water_target_and_infers_reduced_setpoint_from_curve(conn):
    # krzywa przy +2°C = 24,71; cel 21 => ograniczenie aktywne (spadek 3,7°C)
    row = _run(conn, ObservingWorld(water_target=21.0), NOW, OBS)
    assert row["water_setpoint_c"] == 21.0 and row["curve_on"] == 1 and row["reduced_active"] == 1
    stored = dbm.latest_cycle(conn, "heiko")
    assert (stored["water_setpoint_c"], stored["curve_on"], stored["reduced_active"]) == (21.0, 1, 1)


def test_no_reduction_when_target_follows_curve_and_shift_is_accounted_for(conn):
    assert _run(conn, ObservingWorld(water_target=24.7), NOW, OBS)["reduced_active"] == 0
    row = _run(conn, ObservingWorld(water_target=22.7, shift=-2.0), NOW + timedelta(minutes=15), OBS)
    assert row["reduced_active"] == 0                     # -2°C to przesunięcie krzywej, nie ograniczenie


def test_reduced_setpoint_is_unknown_while_curve_is_off(conn):
    row = _run(conn, ObservingWorld(water_target=20.0, curve="off"), NOW, OBS)
    assert row["curve_on"] == 0 and row["reduced_active"] is None      # stała nastawa != ograniczenie


def test_dhw_cycle_target_is_not_a_heating_target(conn):
    """W CWU encja celu pokazuje 48°C (cel CWU) — nie wolno tego brać za brak ograniczenia."""
    world = ObservingWorld(water_target=48.0, mode="Sanitary Hot Water")
    row = _run(conn, world, NOW, OBS)
    assert row["dhw_active"] == 1 and row["curve_on"] == 1
    assert row["water_setpoint_c"] is None and row["reduced_active"] is None


def test_infer_reduced_threshold_and_missing_inputs():
    assert cycle.infer_reduced(24.2, 24.7, 0, True) is True            # dokładnie −0,5°C
    assert cycle.infer_reduced(24.3, 24.7, 0, True) is False
    assert cycle.infer_reduced(None, 24.7, 0, True) is None
    assert cycle.infer_reduced(21.0, None, 0, True) is None
    assert cycle.infer_reduced(21.0, 24.7, None, True) is True         # brak encji przesunięcia = 0


def test_loop_a_code_contains_no_write_calls():
    """Twarda gwarancja fazy cienia: w ciele pętli A nie ma wywołań usług ani powiadomień."""
    source = inspect.getsource(cycle.run_heiko_cycle)
    assert "call_service" not in source and "notify(" not in source


def test_min_room_comes_only_from_rooms_selected_in_options_but_average_uses_all(conn):
    world = World(rooms=(20.6, 17.0, 20.6))                           # z2 = rzadko używany, zimny
    settings = {**SETTINGS, "comfort_min_entities": "sensor.z1,sensor.z3"}
    row = _run(conn, world, NOW, settings)
    assert row["min_room_c"] == 20.6 and row["min_room_name"] in ("Pokój 1", "Pokój 3")
    assert row["indoor_temp_c"] == pytest.approx((20.6 + 17.0 + 20.6) / 3)      # średnia stref nadal ze wszystkich
    assert dbm.get_setting(conn, "heiko_plan")["fuse_active"] is False          # zimny pokój poza wyborem nie włącza bezpiecznika


def test_fuse_still_reacts_when_the_cold_room_is_selected(conn):
    _run(conn, World(rooms=(20.6, 17.0, 20.6)), NOW, {**SETTINGS, "comfort_min_entities": "sensor.z2"})
    assert dbm.get_setting(conn, "heiko_plan")["fuse_active"] is True


def test_plan_document_carries_uniform_shift_effects_for_the_advisor(conn):
    _run(conn, World(), NOW)
    uniform = dbm.get_setting(conn, "heiko_plan")["uniform_shift"]
    assert uniform["horizon_h"] == 36.0 and set(uniform) >= {"-1", "+1", "base"}
    assert uniform["-1"]["energy_day_delta_kwh"] < uniform["+1"]["energy_day_delta_kwh"]


def _counters(world, imp, chg, dis, soc_pct=40.0, rce=0.3):
    world.numeric.update({"sensor.power_meter_consumption": imp, "sensor.battery_total_charge": chg,
                          "sensor.battery_total_discharge": dis, "sensor.battery_state_of_capacity": soc_pct,
                          "sensor.batteries_rated_capacity": 5000, "sensor.current_rce_price_kwh": rce})


def test_second_cycle_splits_pump_energy_by_source_and_prices_it(conn):
    world = World(mode="Heating")
    _counters(world, imp=1000.0, chg=50.0, dis=40.0)
    _run(conn, world, NOW)
    world.energy += 0.5
    _counters(world, imp=1000.1, chg=50.0, dis=40.3)                # 0,1 z sieci, 0,3 z baterii, reszta PV
    row = _run(conn, world, NOW + timedelta(minutes=15))
    assert row["grid_kwh"] == pytest.approx(0.1)
    assert row["battery_kwh"] == pytest.approx(0.3)
    assert row["pv_kwh"] == pytest.approx(0.1)
    battery = row["battery_cost_pln_kwh"]                           # start: cena poza szczytem
    assert row["cost_pln"] == pytest.approx(0.1 * 1.2304 + 0.3 * battery + 0.1 * 0.3)
    assert row["rce_pln_kwh"] == 0.3
    assert dbm.latest_cycle(conn, "heiko")["cost_pln"] == pytest.approx(row["cost_pln"])


def test_without_meter_counters_source_columns_stay_empty(conn):
    world = World(mode="Heating")
    _run(conn, world, NOW)
    world.energy += 0.5
    row = _run(conn, world, NOW + timedelta(minutes=15))
    assert row["energy_kwh"] == pytest.approx(0.5)
    assert row.get("grid_kwh") is None and row.get("cost_pln") is None


def test_counter_reset_skips_split_for_that_step(conn):
    world = World(mode="Heating")
    _counters(world, imp=1000.0, chg=50.0, dis=40.0)
    _run(conn, world, NOW)
    world.energy += 0.5
    _counters(world, imp=3.0, chg=50.0, dis=40.0)                   # licznik sieci się wyzerował
    row = _run(conn, world, NOW + timedelta(minutes=15))
    assert row.get("grid_kwh") is None


def test_glitched_counter_reading_does_not_reach_battery_cost(conn):
    world = World(mode="Heating")
    _counters(world, imp=1000.0, chg=50.0, dis=40.0)
    _run(conn, world, NOW)
    for minutes, chg in ((15, 0.0), (30, 50.0)):                    # odczyt 0, potem z powrotem prawdziwy
        world.energy += 0.2
        _counters(world, imp=1000.0, chg=chg, dis=40.0)
        row = _run(conn, world, NOW + timedelta(minutes=minutes))
        assert row.get("grid_kwh") is None
    assert dbm.get_setting(conn, "battery_cost_pln_kwh") is None    # średnia nietknięta


def test_missing_pump_reading_keeps_all_deltas_on_the_same_interval(conn):
    world = World(mode="Heating")
    _counters(world, imp=1000.0, chg=50.0, dis=40.0)
    _run(conn, world, NOW)
    world.energy, world_energy = None, world.energy                 # licznik pompy niedostępny
    _counters(world, imp=1000.5, chg=50.0, dis=40.0)
    _run(conn, world, NOW + timedelta(minutes=15))
    world.energy = world_energy + 1.0
    _counters(world, imp=1000.6, chg=50.0, dis=40.0)
    row = _run(conn, world, NOW + timedelta(minutes=30))
    # pompa (1,0) i sieć (0,6) liczone z tego samego przedziału 0–30 min — inaczej sieć miałaby tylko 0,1
    assert row["energy_kwh"] == pytest.approx(1.0)
    assert row["grid_kwh"] == pytest.approx(0.6) and row["pv_kwh"] == pytest.approx(0.4)


def test_source_step_writes_battery_mix_row_and_setting(conn):
    world = World(mode="Heating")
    _counters(world, imp=1000.0, chg=50.0, dis=40.0)
    _run(conn, world, NOW)
    world.energy += 0.5
    _counters(world, imp=1000.1, chg=50.0, dis=40.3)
    _run(conn, world, NOW + timedelta(minutes=15))
    ts = (NOW + timedelta(minutes=15)).isoformat()
    rows = dbm.load_battery_mix(conn, ts, ts)
    assert [t for t, _ in rows] == [ts]
    assert dbm.get_setting(conn, "battery_mix") == rows[0][1]


def test_first_cycle_without_counter_history_writes_no_battery_mix_row(conn):
    world = World(mode="Heating")
    _counters(world, imp=1000.0, chg=50.0, dis=40.0)
    _run(conn, world, NOW)
    assert conn.execute("SELECT COUNT(*) FROM battery_mix").fetchone()[0] == 0
    assert dbm.get_setting(conn, "battery_mix") is None


def test_no_tariff_row_for_now_skips_cycle_but_records_row(conn, caplog):
    conn.execute("DELETE FROM tariff_hours")
    conn.commit()
    with caplog.at_level(logging.WARNING):
        row = _run(conn, World(), NOW)
    assert row["tariff_peak"] is None and row["price_pln_kwh"] is None
    assert dbm.get_setting(conn, "heiko_plan") is None
    assert dbm.latest_cycle(conn, "heiko") is not None
    assert "brak danych taryfy" in caplog.text


def test_tariff_not_covering_horizon_skips_plan_with_warning(conn, caplog):
    conn.execute("DELETE FROM tariff_hours WHERE hour >= '2026-01-14T20'")        # teraz 10:07, horyzont 36 h
    conn.commit()
    with caplog.at_level(logging.WARNING):
        row = _run(conn, World(), NOW)
    assert row["tariff_peak"] == 1 and row["price_pln_kwh"] == 1.2304            # bieżąca godzina jest
    assert dbm.get_setting(conn, "heiko_plan") is None
    assert "taryfa nie obejmuje horyzontu" in caplog.text
    assert dbm.latest_cycle(conn, "heiko") is not None


def test_stale_feed_still_drives_the_cycle(conn):
    """Nieaktualny harmonogram dalej obowiązuje (decyzja T0-1): źródło informuje tylko UI."""
    conn.execute("UPDATE tariff_hours SET fetched_at = ?", ((NOW - timedelta(hours=10)).isoformat(timespec="seconds"),))
    conn.commit()
    row = _run(conn, World(), NOW)
    assert row["tariff_peak"] == 1 and dbm.get_setting(conn, "heiko_plan") is not None


def test_cycle_has_no_clock_tariff_guess_or_removed_options():
    src = inspect.getsource(cycle)
    for token in ("fallback_hour", "fallback_prices", "price_for", "tariff_state_entity", "tariff_price_entity",
                  "workday_resolver", "check_workday"):
        assert token not in src


@pytest.mark.parametrize("empty, late_s", [(1, 0), (1, 5), (3, 5)])     # odstęp harmonogramu bywa o sekundy dłuższy
def test_power_after_empty_cycle_uses_time_of_last_energy_reading(conn, empty, late_s):
    world = World(energy=100.0, mode="Heating")
    _run(conn, world, NOW)
    broken = World(energy=100.5, mode="Heating")
    broken.numeric["sensor.out"] = None                               # pusty cykl: brak temperatury zewnętrznej
    for i in range(1, empty + 1):
        _run(conn, broken, NOW + timedelta(minutes=15 * i))
    world.energy = 101.0
    step = timedelta(minutes=15 * (empty + 1), seconds=late_s)
    row = _run(conn, world, NOW + step)
    assert row["energy_kwh"] == pytest.approx(1.0)
    expected = fm.measured_heat_kw(1.0, step.total_seconds() / 3600, 2.0, 26.0)
    assert row["heat_kw"] == pytest.approx(expected)
