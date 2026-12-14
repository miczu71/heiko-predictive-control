import inspect
from datetime import datetime, timedelta

from heiko_predictive_control import comfort
from heiko_predictive_control import db as dbm
from heiko_predictive_control import telemetry

NOW = datetime(2026, 1, 14, 10, 0)
SETTINGS = {"heiko_room_min_c": 18.5, "notify_service": "notify.family"}


def _conn(temps, reduced=0, names=("Sypialnia",)):
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    n = len(temps)
    for i, t in enumerate(temps):
        dbm.insert_cycle(conn, {"ts": (NOW - timedelta(minutes=15 * (n - 1 - i))).isoformat(), "loop": "heiko",
                                "active_profile": "ekonomia", "write_enabled": 0, "min_room_c": t,
                                "min_room_name": names[0], "reduced_active": reduced})
    return conn


class Sink:
    def __init__(self):
        self.sent = []

    def __call__(self, service, title, message):
        self.sent.append((service, title, message))
        return True


def test_alarm_after_30_minutes_below_minimum_once_per_episode():
    conn, sink = _conn([18.0, 17.9, 17.8]), Sink()
    assert comfort.comfort_alarm(conn, SETTINGS, NOW, notify=sink) == "alarm"
    assert len(sink.sent) == 1 and "Sypialnia" in sink.sent[0][2] and "17.8" in sink.sent[0][2]
    assert comfort.comfort_alarm(conn, SETTINGS, NOW, notify=sink) is None      # ten sam epizod: cisza
    assert len(sink.sent) == 1


def test_no_alarm_when_recovering_or_too_short_or_unknown():
    sink = Sink()
    assert comfort.comfort_alarm(_conn([18.0, 19.0, 17.8]), SETTINGS, NOW, notify=sink) is None
    assert comfort.comfort_alarm(_conn([17.8, 17.8]), SETTINGS, NOW, notify=sink) is None     # 15 min
    assert comfort.comfort_alarm(_conn([None, None, None]), SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []


def test_episode_ends_only_with_margin_and_can_alarm_again():
    conn, sink = _conn([18.0, 17.9, 17.8]), Sink()
    comfort.comfort_alarm(conn, SETTINGS, NOW, notify=sink)
    dbm.insert_cycle(conn, {"ts": (NOW + timedelta(minutes=15)).isoformat(), "loop": "heiko",
                            "active_profile": "ekonomia", "write_enabled": 0, "min_room_c": 18.6})
    assert comfort.comfort_alarm(conn, SETTINGS, NOW + timedelta(minutes=15), notify=sink) is None   # 18,6 < 18,8
    dbm.insert_cycle(conn, {"ts": (NOW + timedelta(minutes=30)).isoformat(), "loop": "heiko",
                            "active_profile": "ekonomia", "write_enabled": 0, "min_room_c": 19.0})
    assert comfort.comfort_alarm(conn, SETTINGS, NOW + timedelta(minutes=30), notify=sink) == "koniec"


def test_message_suggests_disabling_reduced_setpoint_when_active():
    conn, sink = _conn([18.0, 17.9, 17.8], reduced=1), Sink()
    comfort.comfort_alarm(conn, SETTINGS, NOW, notify=sink)
    assert "ograniczona nastawa" in sink.sent[0][2].lower() and "5.1" in sink.sent[0][2]


def test_alarm_module_never_calls_pump_services():
    source = inspect.getsource(comfort)
    assert "call_service" not in source                 # tylko notify (powiadomienie dla usera)


# --- H4a: alarm „pompa stoi, dom stygnie” ---
SB_SETTINGS = {"heiko_enabled": True, "heiko_room_target_c": 20.0, "notify_service": "notify.family"}
SB_STEP = timedelta(minutes=5)


def _modes(conn, start, end, mode=0.0):
    t = start
    while t <= end:
        telemetry.store_sample(conn, t, {"working_mode": mode})
        t += SB_STEP


def _cycle(conn, when, room, outdoor=3.0, name="Sypialnia"):
    dbm.insert_cycle(conn, {"ts": when.isoformat(), "loop": "heiko", "active_profile": "ekonomia",
                            "write_enabled": 0, "min_room_c": room, "min_room_name": name,
                            "outdoor_temp_c": outdoor})


def _standby_conn(minutes=190, room=18.9, outdoor=3.0):
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    _modes(conn, NOW - timedelta(minutes=minutes), NOW)
    _cycle(conn, NOW, room, outdoor)
    return conn


def _mode2_conn():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    _modes(conn, NOW - timedelta(minutes=190), NOW - timedelta(minutes=100))
    telemetry.store_sample(conn, NOW - timedelta(minutes=95), {"working_mode": 2.0})
    _modes(conn, NOW - timedelta(minutes=90), NOW)
    _cycle(conn, NOW, 18.9)
    return conn


def _gap_conn():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    _modes(conn, NOW - timedelta(minutes=190), NOW - timedelta(minutes=60))
    _modes(conn, NOW - timedelta(minutes=30), NOW)
    _cycle(conn, NOW, 18.9)
    return conn


def _stale_conn():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    _modes(conn, NOW - timedelta(minutes=190), NOW - timedelta(minutes=30))
    _cycle(conn, NOW, 18.9)
    return conn


def test_standby_alarm_once_per_episode_with_room_and_8_02_hint():
    conn, sink = _standby_conn(), Sink()
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=sink) == "alarm"
    assert len(sink.sent) == 1
    service, title, message = sink.sent[0]
    assert service == "notify.family" and "pompa stoi" in title.lower()
    assert "Sypialnia" in message and "18.9" in message and "8.02" in message
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=sink) is None
    assert len(sink.sent) == 1


def test_no_standby_alarm_when_conditions_not_met():
    urlop = {**SB_SETTINGS, "vacation_enabled": True, "vacation_from": "2026-01-01", "vacation_to": "2026-01-31"}
    checks = [
        ("krotki postoj 2h45", _standby_conn(minutes=165), SB_SETTINGS),
        ("tryb 2 w srodku okna", _mode2_conn(), SB_SETTINGS),
        ("przerwa > 20 min", _gap_conn(), SB_SETTINGS),
        ("stara probka", _stale_conn(), SB_SETTINGS),
        ("pokoj cel - 0,9", _standby_conn(room=19.1), SB_SETTINGS),
        ("na zewnatrz 5,0", _standby_conn(outdoor=5.0), SB_SETTINGS),
        ("urlop", _standby_conn(), urlop),
        ("heiko_enabled False", _standby_conn(), {**SB_SETTINGS, "heiko_enabled": False}),
    ]
    for label, conn, settings in checks:
        sink = Sink()
        assert comfort.standby_alarm(conn, settings, NOW, notify=sink) is None, label
        assert sink.sent == [], label
    conn, sink = _standby_conn(), Sink()
    dbm.set_setting(conn, "tail_cut_state", {"forced": True})
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=sink) is None
    assert sink.sent == []


def test_standby_episode_ends_when_pump_leaves_standby_and_alarm_again_later():
    conn, sink = _standby_conn(), Sink()
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=sink) == "alarm"
    t1 = NOW + timedelta(minutes=5)
    telemetry.store_sample(conn, t1, {"working_mode": 2.0})
    _cycle(conn, t1, 18.9)
    assert comfort.standby_alarm(conn, SB_SETTINGS, t1, notify=sink) == "koniec"
    t2 = t1 + timedelta(minutes=190)  # nowy postój od zera: znów ≥ 3 h w Standby
    _modes(conn, t1 + SB_STEP, t2)
    _cycle(conn, t2, 18.9)
    assert comfort.standby_alarm(conn, SB_SETTINGS, t2, notify=sink) == "alarm"
    assert len(sink.sent) == 2


def test_standby_episode_ends_when_room_warms_to_target_minus_0_7():
    conn, sink = _standby_conn(), Sink()
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=sink) == "alarm"
    t1 = NOW + timedelta(minutes=5)
    telemetry.store_sample(conn, t1, {"working_mode": 0.0})
    _cycle(conn, t1, 19.5)
    assert comfort.standby_alarm(conn, SB_SETTINGS, t1, notify=sink) == "koniec"
    assert len(sink.sent) == 1


def test_standby_episode_ends_even_when_new_alarm_is_suppressed():
    from heiko_predictive_control import comfort as cf
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    dbm.set_setting(conn, "heiko_standby_alarm", {"active": True})
    dbm.set_setting(conn, "tail_cut_state", {"forced": True})
    telemetry.store_sample(conn, NOW, {"working_mode": 2.0})
    dbm.insert_cycle(conn, {"ts": NOW.isoformat(), "loop": "heiko", "active_profile": "ekonomia",
                            "write_enabled": 0, "min_room_c": 19.0, "outdoor_temp_c": 0.0})
    settings = {"heiko_enabled": False, "vacation_enabled": True}
    assert cf.standby_alarm(conn, settings, NOW, notify=Sink()) == "koniec"


def test_standby_alarm_retries_when_notification_fails():
    conn = _standby_conn()
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=lambda *a: False) is None
    sink = Sink()
    assert comfort.standby_alarm(conn, SB_SETTINGS, NOW, notify=sink) == "alarm" and len(sink.sent) == 1


def test_standby_alarm_with_30_min_interval():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    for minutes in range(210, 0, -30):
        telemetry.store_sample(conn, NOW - timedelta(minutes=minutes), {"working_mode": 0.0})
    _cycle(conn, NOW - timedelta(minutes=30), 18.9)
    settings = {**SB_SETTINGS, "cycle_interval_min": 30}
    assert comfort.standby_alarm(conn, settings, NOW, notify=Sink()) == "alarm"


def test_failed_notify_is_retried_next_cycle():
    class FailSink(Sink):
        def __call__(self, service, title, message):
            self.sent.append((service, title, message))
            return False

    conn = _conn([18.0, 17.9, 17.8])
    assert comfort.comfort_alarm(conn, SETTINGS, NOW, notify=FailSink()) is None     # nie wyszło: epizod niezaznaczony
    sink = Sink()
    assert comfort.comfort_alarm(conn, SETTINGS, NOW, notify=sink) == "alarm"       # ponowienie w następnym przebiegu
    assert len(sink.sent) == 1
    assert comfort.comfort_alarm(conn, SETTINGS, NOW, notify=sink) is None          # po sukcesie cisza
    assert len(sink.sent) == 1


def test_alarm_without_notify_service_marks_episode_and_logs_once(caplog):
    conn, sink, settings = _conn([17.8, 17.8, 17.8]), Sink(), {**SETTINGS, "notify_service": ""}
    assert comfort.comfort_alarm(conn, settings, NOW, notify=sink) == "alarm"
    assert comfort.comfort_alarm(conn, settings, NOW, notify=sink) is None
    assert sink.sent == [] and len([r for r in caplog.records if "Alarm komfortu" in r.getMessage()]) == 1
