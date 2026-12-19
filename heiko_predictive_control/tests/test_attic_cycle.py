import sqlite3
from datetime import datetime, timedelta

from heiko_predictive_control import db as dbm
from heiko_predictive_control.attic import AtticState
from heiko_predictive_control.cycle import run_attic_cycle

MON = datetime(2026, 1, 12)
AC = "climate.ac_test"

SETTINGS = {
    "attic_ac_entity": AC, "attic_temp_entity": "sensor.temp",
    "attic_door_entity": "binary_sensor.door", "attic_power_entity": "sensor.power",
    "attic_window_entities": "binary_sensor.w1, binary_sensor.w2",
    "attic_pause_entity": "input_boolean.pause",
    "attic_presence_entity": "binary_sensor.presence", "attic_vacant_after_min": 60,
    "notify_service": "notify.test",
    "attic_enabled": True, "attic_active_profile": "komfort",
    "attic_comfort_target_c": 22.0, "attic_economy_target_c": 20.5,
    "attic_work_start_hour": 8, "attic_work_end_hour": 16,
    "attic_preheat_lead_min": 45, "attic_preheat_max_min": 120,
}


def at(h, m=0):
    return MON.replace(hour=h, minute=m)


class Env:
    """Atrapa HA: stany encji + rejestr wywołań usług i powiadomień."""

    def __init__(self, ac="off", ac_temp=24.0, temp=16.0, power=0.0, price=0.63,
                 windows=None, service_ok=True):
        self.states = {
            AC: {"state": ac, "attributes": {"temperature": ac_temp}},
            "binary_sensor.door": {"state": "on"},
            "binary_sensor.w1": {"state": "off"}, "binary_sensor.w2": {"state": "off"},
        }
        self.numeric = {"sensor.temp": temp, "sensor.power": power}
        self.price = price                      # cena godziny w tariff_hours (None = brak wiersza)
        for k, v in (windows or {}).items():
            self.states[k] = v
        self.service_ok = service_ok
        self.calls, self.notes = [], []

    def get_state(self, e):
        return self.states.get(e)

    def get_numeric(self, e):
        return self.numeric.get(e)

    def call_service(self, domain, service, data):
        self.calls.append((domain, service, data))
        return self.service_ok

    def notify(self, service, title, message):
        self.notes.append((service, title, message))
        return True

    def run(self, conn, settings, now, workday=True, vacation=False):
        if self.price is not None:
            conn.execute("INSERT OR REPLACE INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, "
                         "fetched_at) VALUES (?, 'G12w', 'peak', 1, 'expensive', ?, 'invoice', ?)",
                         (now.strftime("%Y-%m-%dT%H"), self.price, now.isoformat(timespec="seconds")))
            conn.commit()
        return run_attic_cycle(conn, settings, now, workday, vacation,
                               get_state=self.get_state, get_numeric=self.get_numeric,
                               call_service=self.call_service, notify=self.notify)


def make_conn():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    return conn


def test_takeover_calls_climate_service_and_persists_state():
    conn, env = make_conn(), Env(temp=16.0)
    row = env.run(conn, SETTINGS, at(6, 15))
    assert env.calls == [("climate", "set_temperature",
                          {"entity_id": AC, "temperature": 25.5, "hvac_mode": "heat"})]
    assert row["wrote"] == 1 and row["phase"] == "dogrzewanie"
    st = AtticState.from_dict(dbm.get_setting(conn, "attic_ctrl_state"))
    assert st.owned and st.last_cmd["temp"] == 25.5
    assert [n[1] for n in env.notes] == ["Heiko Predictive: AC poddasza"]


def test_disabled_control_never_calls_service_and_keeps_state():
    conn, env = make_conn(), Env(temp=16.0)
    row = env.run(conn, dict(SETTINGS, attic_enabled=False), at(6, 15))
    assert env.calls == [] and env.notes == []
    assert row["phase"] == "dry_run" and row["wrote"] == 0 and row["write_enabled"] == 0
    assert dbm.get_setting(conn, "attic_ctrl_state") is None


def test_failed_write_is_not_persisted_and_notifies_once():
    conn, env = make_conn(), Env(temp=16.0, service_ok=False)
    row = env.run(conn, SETTINGS, at(6, 15))
    assert row["wrote"] == 0
    assert dbm.get_setting(conn, "attic_ctrl_state") is None
    assert [n[1] for n in env.notes] == ["Heiko Predictive: błąd AC poddasza"]
    # następny cykl próbuje ponownie (nie zakłada, że AC już jest włączone)
    env.run(conn, SETTINGS, at(6, 20))
    assert len(env.calls) == 2


def test_open_window_from_ha_last_changed_pauses_ac():
    conn = make_conn()
    dbm.set_setting(conn, "attic_ctrl_state", AtticState(
        owned=True, owned_day="2026-01-12", mode="utrzymanie",
        last_cmd={"hvac": "heat", "temp": 23.5, "ts": at(9, 0).isoformat()}).as_dict())
    env = Env(ac="heat", ac_temp=23.5, temp=21.0, windows={
        "binary_sensor.w2": {"state": "on", "last_changed": "2026-01-12T09:50:00"}})
    row = env.run(conn, SETTINGS, at(10, 0))
    assert env.calls == [("climate", "turn_off", {"entity_id": AC})]
    assert row["phase"] == "pauza_okno" and row["window_open"] == 1


def test_pause_switch_on_blocks_takeover():
    conn, env = make_conn(), Env(temp=16.0)
    env.states["input_boolean.pause"] = {"state": "on"}
    row = env.run(conn, SETTINGS, at(8, 30))
    assert env.calls == [] and row["phase"] == "wstrzymane"


def test_pause_switch_on_turns_off_owned_ac():
    conn = make_conn()
    dbm.set_setting(conn, "attic_ctrl_state", AtticState(
        owned=True, owned_day="2026-01-12", mode="utrzymanie",
        last_cmd={"hvac": "heat", "temp": 23.5, "ts": at(9, 0).isoformat()}).as_dict())
    env = Env(ac="heat", ac_temp=23.5, temp=21.0)
    env.states["input_boolean.pause"] = {"state": "on"}
    row = env.run(conn, SETTINGS, at(10, 0))
    assert env.calls == [("climate", "turn_off", {"entity_id": AC})]
    assert row["phase"] == "wstrzymane"
    assert AtticState.from_dict(dbm.get_setting(conn, "attic_ctrl_state")).owned is False


def test_pause_switch_unavailable_or_missing_is_ignored():
    conn, env = make_conn(), Env(temp=16.0)
    env.states["input_boolean.pause"] = {"state": "unavailable"}
    env.run(conn, SETTINGS, at(8, 30))
    assert len(env.calls) == 1
    conn2, env2 = make_conn(), Env(temp=16.0)          # encji w ogóle nie ma
    env2.run(conn2, SETTINGS, at(8, 30))
    assert len(env2.calls) == 1


def test_pause_switch_off_does_not_block():
    conn, env = make_conn(), Env(temp=16.0)
    env.states["input_boolean.pause"] = {"state": "off"}
    env.run(conn, SETTINGS, at(8, 30))
    assert len(env.calls) == 1


def test_vacant_room_blocks_takeover_and_is_stored():
    conn, env = make_conn(), Env(temp=16.0)
    env.states["binary_sensor.presence"] = {"state": "off", "last_changed": "2026-01-12T08:30:00"}
    row = env.run(conn, SETTINGS, at(10, 0))                 # pusto 90 min
    assert env.calls == [] and row["phase"] == "pusto"
    assert row["presence"] == 0 and row["vacant_min"] == 90.0


def test_vacant_room_turns_off_owned_ac():
    conn = make_conn()
    dbm.set_setting(conn, "attic_ctrl_state", AtticState(
        owned=True, owned_day="2026-01-12", mode="utrzymanie",
        last_cmd={"hvac": "heat", "temp": 23.5, "ts": at(9, 0).isoformat()}).as_dict())
    env = Env(ac="heat", ac_temp=23.5, temp=22.0)
    env.states["binary_sensor.presence"] = {"state": "off", "last_changed": "2026-01-12T09:00:00"}
    row = env.run(conn, SETTINGS, at(10, 30))
    assert env.calls == [("climate", "turn_off", {"entity_id": AC})]
    assert row["phase"] == "pusto"
    assert AtticState.from_dict(dbm.get_setting(conn, "attic_ctrl_state")).owned is False


def test_presence_on_or_unavailable_does_not_block():
    for state in ("on", "unavailable", "unknown"):
        conn, env = make_conn(), Env(temp=16.0)
        env.states["binary_sensor.presence"] = {"state": state, "last_changed": "2026-01-12T07:00:00"}
        row = env.run(conn, SETTINGS, at(10, 0))
        assert len(env.calls) == 1, state
    assert row["presence"] is None                            # ostatni: unknown


def test_presence_stored_as_one_when_present():
    conn, env = make_conn(), Env(temp=22.5)
    env.states["binary_sensor.presence"] = {"state": "on", "last_changed": "2026-01-12T07:00:00"}
    row = env.run(conn, SETTINGS, at(10, 0))
    assert row["presence"] == 1 and row["vacant_min"] == 0.0


def test_unavailable_ac_no_calls():
    conn, env = make_conn(), Env(ac="unavailable", temp=16.0)
    row = env.run(conn, SETTINGS, at(7, 0))
    assert env.calls == [] and row["phase"] == "brak_ac"


def test_manual_override_notifies_and_is_persisted():
    conn = make_conn()
    dbm.set_setting(conn, "attic_ctrl_state", AtticState(
        owned=True, owned_day="2026-01-12", mode="utrzymanie",
        last_cmd={"hvac": "heat", "temp": 23.5, "ts": at(9, 0).isoformat()}).as_dict())
    env = Env(ac="heat", ac_temp=27.0, temp=21.0)
    row = env.run(conn, SETTINGS, at(9, 30))
    assert env.calls == [] and row["phase"] == "przejecie_reczne"
    assert "ręczną zmianę" in env.notes[0][2]
    st = AtticState.from_dict(dbm.get_setting(conn, "attic_ctrl_state"))
    assert st.override_date == "2026-01-12" and st.owned is False


def test_energy_and_cost_integrated_between_cycles():
    conn, env = make_conn(), Env(ac="heat", temp=22.0, power=1200.0, price=0.5)
    env.run(conn, SETTINGS, at(12, 0))
    row = env.run(conn, SETTINGS, at(12, 5))
    assert abs(row["attic_energy_kwh"] - 0.1) < 1e-9        # 1,2 kW * 5 min
    assert abs(row["attic_cost_pln"] - 0.05) < 1e-9


def test_energy_gap_is_capped_to_half_hour():
    conn, env = make_conn(), Env(ac="heat", temp=22.0, power=1000.0, price=1.0)
    env.run(conn, SETTINGS, at(1, 0))
    row = env.run(conn, SETTINGS, at(12, 0))               # add-on był wyłączony
    assert abs(row["attic_energy_kwh"] - 0.5) < 1e-9


ENERGY_SETTINGS = {**SETTINGS, "attic_energy_entity": "sensor.energy"}


def _two_cycles(first, second, gap_min=5, power=1200.0):
    conn, env = make_conn(), Env(ac="heat", temp=22.0, power=power, price=0.5)
    env.numeric["sensor.energy"] = first
    env.run(conn, ENERGY_SETTINGS, at(12, 0))
    env.numeric["sensor.energy"] = second
    return env.run(conn, ENERGY_SETTINGS, at(12, 0).replace(minute=gap_min % 60,
                                                            hour=12 + gap_min // 60))


def test_energy_from_meter_delta():
    row = _two_cycles(0.10, 0.13)
    assert abs(row["attic_energy_kwh"] - 0.03) < 1e-9
    assert abs(row["attic_cost_pln"] - 0.015) < 1e-9


def test_energy_meter_unavailable_falls_back_to_power_integral():
    row = _two_cycles(0.10, None)
    assert abs(row["attic_energy_kwh"] - 0.1) < 1e-9


def test_energy_meter_reset_falls_back_to_power_integral():
    row = _two_cycles(0.50, 0.02)
    assert abs(row["attic_energy_kwh"] - 0.1) < 1e-9


def test_energy_meter_gap_over_30_min_falls_back_to_power_integral():
    row = _two_cycles(0.10, 0.13, gap_min=45)
    assert abs(row["attic_energy_kwh"] - 0.6) < 1e-9       # 1,2 kW * 0,5 h (limit)


def test_price_comes_from_tariff_feed():
    conn, env = make_conn(), Env(ac="heat", temp=22.0, power=1200.0, price=1.5)
    env.run(conn, SETTINGS, at(9, 0))
    row = env.run(conn, SETTINGS, at(9, 30))
    assert row["price_pln_kwh"] == 1.5 and abs(row["attic_cost_pln"] - 0.9) < 1e-9


def test_no_tariff_row_means_no_price_and_no_cost():
    conn, env = make_conn(), Env(ac="heat", temp=22.0, power=1200.0, price=None)
    env.run(conn, SETTINGS, at(9, 0))
    row = env.run(conn, SETTINGS, at(9, 30))                # nic z zegara: brak wiersza = brak ceny
    assert row["price_pln_kwh"] is None and row["attic_cost_pln"] is None
    assert row["attic_energy_kwh"] > 0                      # energia nadal liczona


def test_targets_hidden_outside_window():
    conn, env = make_conn(), Env(temp=16.0)
    row = env.run(conn, SETTINGS, at(18, 0))
    assert row["setpoint_komfort"] is None and row["phase"] == "poza_oknem"


def test_migration_adds_columns_to_0_3_0_database():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE cycles (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, loop TEXT NOT NULL,
            active_profile TEXT NOT NULL, tariff_peak INTEGER, price_pln_kwh REAL,
            outdoor_temp_c REAL, indoor_temp_c REAL, setpoint_komfort REAL,
            setpoint_ekonomia REAL, coefficient REAL,
            write_enabled INTEGER NOT NULL);
        INSERT INTO cycles (ts, loop, active_profile, write_enabled)
            VALUES ('2026-09-25T10:00:00', 'attic', 'ekonomia', 0);
    """)
    dbm.migrate(conn)
    dbm.migrate(conn)                                       # idempotentnie
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(cycles)")}
    assert {"phase", "offset_c", "wrote", "attic_cost_pln", "planned_start"} <= cols
    assert conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 1
    env = Env(temp=22.0)
    env.run(conn, SETTINGS, at(9, 0))
    assert conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 2


_SIM_COST_COLUMNS = {"baseline_cost_today_pln", "sim_cost_today_komfort_pln", "sim_cost_today_ekonomia_pln"}


def test_fresh_database_has_no_sim_cost_columns():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.migrate(conn)
    assert not {r["name"] for r in conn.execute("PRAGMA table_info(cycles)")} & _SIM_COST_COLUMNS


def test_migration_drops_sim_cost_columns():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE cycles (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, loop TEXT NOT NULL,
            active_profile TEXT NOT NULL, tariff_peak INTEGER, price_pln_kwh REAL,
            outdoor_temp_c REAL, indoor_temp_c REAL, setpoint_komfort REAL,
            setpoint_ekonomia REAL, coefficient REAL, baseline_cost_today_pln REAL,
            sim_cost_today_komfort_pln REAL, sim_cost_today_ekonomia_pln REAL,
            write_enabled INTEGER NOT NULL);
        INSERT INTO cycles (ts, loop, active_profile, setpoint_komfort, baseline_cost_today_pln,
                            sim_cost_today_komfort_pln, sim_cost_today_ekonomia_pln, write_enabled)
            VALUES ('2026-09-25T10:00:00', 'heiko', 'ekonomia', 21.5, 1.0, 2.0, 3.0, 0);
    """)
    dbm.migrate(conn)
    dbm.migrate(conn)                                       # idempotentnie
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(cycles)")}
    assert not cols & _SIM_COST_COLUMNS
    row = conn.execute("SELECT ts, loop, setpoint_komfort FROM cycles").fetchone()
    assert (row["ts"], row["loop"], row["setpoint_komfort"]) == ("2026-09-25T10:00:00", "heiko", 21.5)
    dbm.insert_cycle(conn, {"ts": "2026-09-25T10:05:00", "loop": "heiko", "active_profile": "komfort",
                            "write_enabled": 1})
    assert conn.execute("SELECT COUNT(*) FROM cycles").fetchone()[0] == 2


def test_window_end_off_of_foreign_ac_notifies_family():
    conn = make_conn()
    dbm.set_setting(conn, "attic_ctrl_state",
                    AtticState(foreign_on_day="2026-01-12").as_dict())
    env = Env(ac="heat", ac_temp=24.0, temp=21.0)
    row = env.run(conn, SETTINGS, at(16, 1))
    assert [c[1] for c in env.calls] == ["turn_off"]
    assert any("po oknie pracy" in n[2] for n in env.notes)
    st = AtticState.from_dict(dbm.get_setting(conn, "attic_ctrl_state"))
    assert st.foreign_on_day is None


# ── Rzadszy zapis bezczynnej pętli B ──────────────────────────────────────

def rows_of(conn):
    return conn.execute("SELECT * FROM cycles WHERE loop = 'attic' ORDER BY id").fetchall()


def every_5_min(env, conn, start, n, settings=SETTINGS, **kw):
    return [env.run(conn, settings, start + timedelta(minutes=5 * i), **kw) for i in range(n)]


def idle(power=10.0, **kw):
    return make_conn(), Env(temp=22.0, power=power, **kw)


def test_idle_cycles_give_one_row_per_hour():
    conn, env = idle()
    every_5_min(env, conn, at(18, 0), 12)
    assert len(rows_of(conn)) == 1
    env.run(conn, SETTINGS, at(19, 0))
    assert len(rows_of(conn)) == 2


def test_skipped_cycle_still_returns_its_own_energy():
    conn, env = idle(power=12.0)
    returned = every_5_min(env, conn, at(18, 0), 3)
    assert returned[-1]["phase"] == "poza_oknem" and abs(returned[-1]["attic_energy_kwh"] - 0.001) < 1e-9


def test_phase_change_is_written_at_once():
    conn, env = idle()
    every_5_min(env, conn, at(6, 0), 2)
    env.run(conn, SETTINGS, at(6, 10), workday=False)
    assert [r["phase"] for r in rows_of(conn)] == ["czeka", "poza_oknem"]


def test_power_open_window_and_write_are_written_at_once():
    conn, env = idle()
    env.run(conn, SETTINGS, at(18, 0))
    env.numeric["sensor.power"] = 300.0
    env.run(conn, SETTINGS, at(18, 5))
    assert len(rows_of(conn)) == 2
    env.numeric["sensor.power"] = 10.0
    env.run(conn, SETTINGS, at(18, 10))                     # pierwszy bezczynny po pracy
    assert len(rows_of(conn)) == 3
    env.run(conn, SETTINGS, at(18, 15))                     # kolejny już pominięty
    assert len(rows_of(conn)) == 3
    env.states["binary_sensor.w1"] = {"state": "on", "last_changed": "2026-01-12T18:19:00"}
    env.run(conn, SETTINGS, at(18, 20))
    assert len(rows_of(conn)) == 4
    env.states["binary_sensor.w1"] = {"state": "off"}
    env.run(conn, SETTINGS, at(18, 25))                     # pierwszy po zamknięciu okna
    assert len(rows_of(conn)) == 5
    env.run(conn, SETTINGS, at(18, 30))
    assert len(rows_of(conn)) == 5


def test_write_to_ac_is_written_at_once():
    conn = make_conn()
    dbm.set_setting(conn, "attic_ctrl_state", AtticState(foreign_on_day="2026-01-12").as_dict())
    env = Env(temp=22.0, power=10.0)
    env.run(conn, SETTINGS, at(17, 0))
    env.states[AC] = {"state": "heat", "attributes": {"temperature": 24.0}}
    dbm.set_setting(conn, "attic_ctrl_state", AtticState(foreign_on_day="2026-01-12").as_dict())
    row = env.run(conn, SETTINGS, at(17, 5))
    assert row["wrote"] == 1 and len(rows_of(conn)) == 2


def test_working_phase_is_never_skipped():
    conn, env = idle()
    every_5_min(env, conn, at(12, 0), 4)
    assert len(rows_of(conn)) == 4


def test_day_energy_and_cost_survive_skipping():
    conn, env = idle(power=24.0, price=0.5)                  # 24 W = 0,002 kWh / 5 min
    every_5_min(env, conn, at(18, 0), 20)
    pending = dbm.get_setting(conn, "attic_pending")
    totals = dbm.attic_today_totals(conn, "2026-01-12")
    assert len(rows_of(conn)) == 2 and pending["kwh"] > 0
    assert abs(totals["kwh"] - 19 * 0.002) < 1e-9          # suma dnia obejmuje cykle jeszcze bez wiersza
    assert abs(totals["pln"] - 19 * 0.001) < 1e-9


def test_pending_cost_is_kept_when_written_row_has_no_price():
    conn, env = idle(power=24.0, price=0.5)
    every_5_min(env, conn, at(6, 0), 3)
    env.price = None                                         # godzina 7 bez wiersza taryfy
    env.run(conn, SETTINGS, at(7, 0), workday=False)         # zmiana fazy -> zapis bez ceny
    last = rows_of(conn)[-1]
    assert last["price_pln_kwh"] is None
    assert abs(last["attic_cost_pln"] - 0.002) < 1e-9
    assert abs(last["attic_energy_kwh"] - (0.004 + 0.012)) < 1e-9     # 2 zaległe + 30 min bieżącego
    pending = dbm.get_setting(conn, "attic_pending")
    assert (pending["kwh"], pending["pln"]) == (0.0, 0.0)


def test_dt_after_skipped_cycles_is_one_interval():
    conn, env = idle(power=24.0)
    every_5_min(env, conn, at(18, 0), 6)
    env.numeric["sensor.power"] = 1200.0
    row = env.run(conn, SETTINGS, at(18, 30))
    saved = rows_of(conn)[-1]
    assert abs(row["attic_energy_kwh"] - 0.1) < 1e-9         # 1,2 kW * 5 min, nie 30 min
    assert abs(saved["attic_energy_kwh"] - (0.1 + 5 * 0.002)) < 1e-9


def test_dt_falls_back_to_last_row_without_setting():
    conn, env = idle(power=1200.0)
    dbm.insert_cycle(conn, {"ts": at(17, 55).isoformat(), "loop": "attic", "active_profile": "komfort",
                            "write_enabled": 0})
    row = env.run(conn, SETTINGS, at(18, 0))
    assert abs(row["attic_energy_kwh"] - 0.1) < 1e-9


def test_meter_energy_survives_skipping():
    conn, env = idle()
    for i in range(12):
        env.numeric["sensor.energy"] = 100.0 + i * 0.003
        env.run(conn, ENERGY_SETTINGS, at(18, 5 * i))
    assert len(rows_of(conn)) == 1
    assert abs(dbm.attic_today_totals(conn, "2026-01-12")["kwh"] - 11 * 0.003) < 1e-9


def test_pending_from_another_day_is_not_counted_today():
    conn = make_conn()
    dbm.set_setting(conn, "attic_pending", {"kwh": 0.4, "pln": 0.2, "ts": "2026-01-11T23:00:00"})
    assert dbm.attic_today_totals(conn, "2026-01-12") == {"kwh": 0.0, "pln": 0.0}


def test_last_cycle_before_midnight_is_written():
    conn, env = idle()
    every_5_min(env, conn, at(23, 40), 4)                      # 23:40 (wiersz), 23:45, 23:50, 23:55
    assert [r["ts"][11:16] for r in rows_of(conn)] == ["23:40", "23:55"]


def test_skipped_cycle_is_visible_as_current_state():
    conn, env = idle()
    every_5_min(env, conn, at(18, 0), 3)
    assert len(rows_of(conn)) == 1
    now = dbm.attic_now(conn)
    assert now["ts"] == at(18, 10).isoformat() and now["phase"] == rows_of(conn)[0]["phase"]
