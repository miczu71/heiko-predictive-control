"""E2E testu `ogon_ab` (definicja wbudowana, skrócona do 2 dób): start → tick co 15 min → wynik i werdykt.
Fałszywy zegar, bez sieci i HA; dane (cykle, przebiegi, energia, cięcia) wpisywane do bazy jak przez zadania add-onu."""
import copy
import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import experiments as ex
from heiko_predictive_control.testkit import engine
from heiko_predictive_control.testkit.builtin import BUILTIN

TZ = ZoneInfo("Europe/Warsaw")
SETTINGS = {"heiko_enabled": True, "advisor_notify_service": "notify.x", "timezone": "Europe/Warsaw",
            "cycle_interval_min": 15, "pump_energy_entity": "sensor.energy"}
T0 = datetime(2026, 10, 7, 10, 0)          # środa
STEP = timedelta(minutes=15)
KWH = {"A": 20.0, "B": 24.0}               # przy 4°C (HDD 10): A 2,0, B 2,4 kWh/HDD


def _forbidden(*args, **kwargs):
    raise AssertionError(f"sieć/HA/zapis do pompy w teście nakładki: {args}")


@pytest.fixture(autouse=True)
def no_ha(monkeypatch):
    for name in ("get_all_states", "get_history", "get_state", "get_numeric_state", "call_service", "notify"):
        monkeypatch.setattr(ex.ha_client, name, _forbidden)


def _run(conn, start_local: datetime, hours: float, cost: float) -> None:
    start = start_local.replace(tzinfo=TZ).astimezone(timezone.utc)
    end = start + timedelta(hours=hours)
    conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)",
                 (start.isoformat(), end.isoformat(),
                  json.dumps({"start": start.isoformat(), "end": end.isoformat(), "cost_pln": cost})))


def test_ogon_ab_two_days_start_tick_finish_with_result_and_verdict():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    engine.seed_builtin(conn)
    defn = copy.deepcopy(BUILTIN["ogon_ab"])
    defn["days"]["count"] = 2
    conn.execute("UPDATE test_defs SET def_json = ? WHERE key = 'ogon_ab'", (json.dumps(defn),))
    notes = []

    def notify(service, title, message):
        notes.append(message)
        return True

    started = ex.start(conn, SETTINGS, "ogon_ab", T0, lambda e: None, lambda e: None, lambda d: d.weekday() < 5)
    assert started["ok"], started
    arms = json.loads(ex.running_test(conn)["arms_json"])
    assert list(arms.values()) == ["A", "B"]
    first, second = (datetime.combine(datetime.fromisoformat(d).date(), time()) for d in arms)

    now, seen, out = T0, {}, None
    while now < second + timedelta(days=2):
        dbm.insert_cycle(conn, {"ts": now.isoformat(), "loop": "heiko", "active_profile": "komfort",
                                "write_enabled": 1, "outdoor_temp_c": 4.0, "min_room_c": 21.0})
        overlay = engine.active_overlay(conn, now)
        if overlay:
            seen[now.date().isoformat()] = overlay["overrides"]["tail_cut_enabled"]
        for day in (first, second):
            if now == day + timedelta(days=1, minutes=15):           # nocne streszczenie zamkniętej doby
                conn.execute("INSERT INTO daily_summary (day, topic, data) VALUES (?, 'energy', ?)",
                             (day.date().isoformat(), json.dumps({"kwh": KWH[arms[day.date().isoformat()]]})))
        if now == first + timedelta(hours=3):                        # cięcie ogona w dobie A
            conn.execute("INSERT INTO pump_writes (ts, entity_id, old, new, ok, confirmed_at) VALUES (?, ?, 4, ?, 1, ?)",
                         (now.isoformat(), ex.MODE_WRITE_ID, ex.MODE_CODES["dhw"], now.isoformat()))
        if now == second + timedelta(hours=2):                       # przebieg przez północ A/B
            _run(conn, second - timedelta(hours=1), 2.0, 4.0)
        conn.commit()
        out = ex.tick(conn, SETTINGS, now, _forbidden, _forbidden, notify)
        if out["status"] != ex.RUNNING:
            break
        now += STEP

    assert seen == {first.date().isoformat(): True, second.date().isoformat(): False}
    assert now == second + timedelta(days=1, minutes=45)             # po nocnych dziennikach (00:45)
    assert out["status"] == ex.DONE
    row = conn.execute("SELECT * FROM tests").fetchone()
    result = json.loads(row["result"])
    assert (row["status"], result["writes"]) == (ex.DONE, 0)
    a, b = result["arms"]["A"], result["arms"]["B"]
    assert (a["value"], a["n"], b["value"], b["n"]) == (2.0, 1, 2.4, 1)
    assert a["measures"]["floor_cost"]["value"] == b["measures"]["floor_cost"]["value"] == 2.0
    assert a["measures"]["floor_cost"]["measure_version"] == a["measures"]["kwh_hdd"]["measure_version"] == 2
    assert (a["measures"]["tail_cuts"]["value"], b["measures"]["tail_cuts"]["value"]) == (1, 0)
    verdict = result["verdict"]
    assert (verdict["winner"], verdict["gain"], verdict["confidence"]) == ("A", 0.4, "niska")
    assert len(notes) == 1 and "Ogon grzania A/B" in notes[0] and "zakończony: A" in notes[0]
