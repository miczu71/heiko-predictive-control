import inspect
from datetime import datetime

from heiko_predictive_control import db as dbm
from heiko_predictive_control import pump_errors

NOW = datetime(2026, 12, 19, 10, 0)
SETTINGS = {"notify_service": "notify.family"}
ENTITY = "sensor.heiko_heat_pump_error_codes"


class Sink:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, service, title, message, data=None):
        self.sent.append((service, title, message))
        return self.ok


def _conn():
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    return conn


def _state(codes, descriptions=None, state=None):
    def get_state(entity_id):
        assert entity_id == ENTITY
        return {"state": str(len(codes)) if state is None else state,
                "attributes": {"codes": codes, "descriptions": descriptions or {}}}
    return get_state


def test_no_error_no_notification():
    conn, sink = _conn(), Sink()
    assert pump_errors.check(conn, SETTINGS, NOW, get_state=_state([]), notify=sink) == []
    assert sink.sent == []


def test_new_code_one_notification_with_description():
    conn, sink = _conn(), Sink()
    gs = _state(["P01"], {"P01": "Main line current protection"})
    assert pump_errors.check(conn, SETTINGS, NOW, get_state=gs, notify=sink) == ["P01"]
    assert len(sink.sent) == 1
    service, title, msg = sink.sent[0]
    assert service == "notify.family" and title == "Heiko: błąd pompy P01"
    assert "Zabezpieczenia nadprądowe" in msg and "Main line current protection" in msg


def test_unknown_code_falls_back_to_en_description():
    conn, sink = _conn(), Sink()
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["X99"], {"X99": "Strange fault"}), notify=sink)
    assert "Strange fault" in sink.sent[0][2]


def test_same_code_not_repeated():
    conn, sink = _conn(), Sink()
    for _ in range(3):
        pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink)
    assert len(sink.sent) == 1


def test_disappear_and_return_is_new_episode():
    conn, sink = _conn(), Sink()
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink)
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state([]), notify=sink)
    assert dbm.get_setting(conn, "pump_errors_state") == {"active": []}
    assert pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink) == ["P01"]
    assert len(sink.sent) == 2


def test_two_new_codes_one_message():
    conn, sink = _conn(), Sink()
    assert pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01", "F16"]), notify=sink) == ["P01", "F16"]
    assert len(sink.sent) == 1
    assert "P01" in sink.sent[0][2] and "F16" in sink.sent[0][2]
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01", "F16", "S05"]), notify=sink)
    assert len(sink.sent) == 2 and "S05" in sink.sent[1][2] and "P01" not in sink.sent[1][2]


def test_unavailable_changes_nothing():
    conn, sink = _conn(), Sink()
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink)
    for gs in (_state([], state="unavailable"), _state([], state="unknown"), lambda e: None,
               lambda e: {"state": "1", "attributes": {}}):
        assert pump_errors.check(conn, SETTINGS, NOW, get_state=gs, notify=sink) == []
    assert dbm.get_setting(conn, "pump_errors_state") == {"active": ["P01"]}
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink)
    assert len(sink.sent) == 1


def test_notify_failure_retries_next_time():
    conn = _conn()
    assert pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=Sink(ok=False)) == []
    assert not (dbm.get_setting(conn, "pump_errors_state") or {}).get("active")
    sink = Sink()
    assert pump_errors.check(conn, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink) == ["P01"]
    assert len(sink.sent) == 1


def test_no_notify_service_marks_reported_without_sending():
    conn, sink = _conn(), Sink()
    assert pump_errors.check(conn, {}, NOW, get_state=_state(["P01"]), notify=sink) == ["P01"]
    assert sink.sent == []
    assert dbm.get_setting(conn, "pump_errors_state") == {"active": ["P01"]}


def test_restart_does_not_duplicate(tmp_path):
    path = str(tmp_path / "a.db")
    c1 = dbm.get_conn(path)
    dbm.migrate(c1)
    sink = Sink()
    pump_errors.check(c1, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink)
    c1.close()
    c2 = dbm.get_conn(path)
    pump_errors.check(c2, SETTINGS, NOW, get_state=_state(["P01"]), notify=sink)
    assert len(sink.sent) == 1


def test_custom_entity_setting():
    conn, sink = _conn(), Sink()
    seen = []

    def gs(e):
        seen.append(e)
        return {"state": "0", "attributes": {"codes": []}}
    pump_errors.check(conn, {"heiko_errors_entity": "sensor.x"}, NOW, get_state=gs, notify=sink)
    assert seen == ["sensor.x"]


def test_descriptions_table_has_60_codes():
    assert len(pump_errors.DESCRIPTIONS_PL) == 60
    assert all(v.strip() for v in pump_errors.DESCRIPTIONS_PL.values())


def test_module_never_calls_pump_services():
    assert "call_service" not in inspect.getsource(pump_errors)


def test_missing_entity_warns_once_until_read_succeeds(caplog):
    conn, sink = _conn(), Sink()
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state([]), notify=sink)     # udany odczyt zeruje flagę
    missing = lambda e: None  # noqa: E731
    no_codes = lambda e: {"state": "1", "attributes": {}}  # noqa: E731

    def run(gs, times=1):
        caplog.clear()
        for _ in range(times):
            pump_errors.check(conn, SETTINGS, NOW, get_state=gs, notify=sink)
        return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]

    [msg] = run(missing, 3)
    assert ENTITY in msg
    assert run(no_codes) == []                                                    # ten sam ciąg
    assert run(_state([])) == []
    assert len(run(no_codes, 2)) == 1                                             # po powrocie i zniknięciu


def test_unavailable_does_not_warn(caplog):
    conn = _conn()
    pump_errors.check(conn, SETTINGS, NOW, get_state=_state([]), notify=Sink())
    for state in ("unavailable", "unknown"):
        pump_errors.check(conn, SETTINGS, NOW, get_state=_state([], state=state), notify=Sink())
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


def test_current_lists_active_codes_with_pl_description():
    res = pump_errors.current(SETTINGS, get_state=_state(["P01", "X99"], {"X99": "Strange fault"}))
    assert res == {"available": True, "codes": [
        {"code": "P01", "text": "Zabezpieczenia nadprądowe"},
        {"code": "X99", "text": "Strange fault"},
    ]}


def test_current_no_codes_is_available_and_empty():
    assert pump_errors.current(SETTINGS, get_state=_state([])) == {"available": True, "codes": []}


def test_current_unavailable_state_is_not_available():
    for st in ("unavailable", "unknown"):
        assert pump_errors.current(SETTINGS, get_state=_state(["P01"], state=st)) == {"available": False, "codes": []}


def test_current_missing_entity_is_not_available():
    assert pump_errors.current(SETTINGS, get_state=lambda eid: None) == {"available": False, "codes": []}


def test_current_codes_not_a_list_is_not_available():
    gs = lambda eid: {"state": "2", "attributes": {"codes": "P01"}}
    assert pump_errors.current(SETTINGS, get_state=gs) == {"available": False, "codes": []}


def test_current_default_and_custom_entity():
    seen = []

    def gs(eid):
        seen.append(eid)
        return {"state": "0", "attributes": {"codes": []}}

    pump_errors.current({}, get_state=gs)
    pump_errors.current({"heiko_errors_entity": "sensor.custom_errors"}, get_state=gs)
    assert seen == [ENTITY, "sensor.custom_errors"]
