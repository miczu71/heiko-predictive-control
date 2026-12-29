"""Twarda gwarancja: żaden moduł pętli A (obserwacji) nie ma ścieżki zapisu do urządzeń.
Analiza AST (nie tekstu): liczy się faktyczne użycie `call_service`, nie wzmianka w docstringu.
Miejsca z zapisem poza `ha_client`: pętla B (klimatyzacja poddasza) i — świadomie od D3a (0.12.0) — wykonawca testów
`experiments._write` (tylko `number.set_value` na przesunięciu krzywej, od 0.16.0 na parze czas pracy/postoju P0, od H4 na slocie 52)."""
import ast
import inspect

import pytest

from heiko_predictive_control import (advisor, analysis, catalog, comfort, cop_trend, curve_shift, cycle, findings, forecast_view, dhw_cycles, experiments, floor_learn,
                                       g13_exec, pump_errors, floor_model, floor_plan, kpi, live, publisher, savings, summaries, tail_cut, telemetry, web, season,
                                       weekly_report, day_extras, day_summary, timeline)
from heiko_predictive_control.analyzers import anomalies, curve, dhw, dhw_slot
import heiko_predictive_control.analyzers as analyzers_pkg
from heiko_predictive_control.testkit import compat, defs, engine, measures, overlay, params, schedule, schema, verdict

OBSERVING_MODULES = [advisor, analysis, catalog, comfort, cop_trend, forecast_view, savings, pump_errors, dhw_cycles, floor_learn, floor_model, floor_plan, kpi, live,
                     publisher, summaries, telemetry, web, analyzers_pkg, anomalies, curve, dhw, dhw_slot,
                     engine, schedule, measures, compat, verdict, schema, params, overlay, defs, season, weekly_report,
                     day_extras, day_summary, timeline, findings]
WRITE_NAMES = {"call_service"}


def _uses(tree: ast.AST, names: set[str], skip_functions: frozenset[str] = frozenset()) -> list[str]:
    found = []

    def visit(node):
        if isinstance(node, ast.FunctionDef) and node.name in skip_functions:
            return
        if isinstance(node, ast.Name) and node.id in names:
            found.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in names:
            found.append(node.attr)
        elif isinstance(node, ast.arg) and node.arg in names:
            found.append(node.arg)
        for child in ast.iter_child_nodes(node):
            visit(child)
    visit(tree)
    return found


@pytest.mark.parametrize("module", OBSERVING_MODULES, ids=lambda m: m.__name__.split(".")[-1])
def test_observing_module_has_no_service_calls(module):
    assert _uses(ast.parse(inspect.getsource(module)), WRITE_NAMES) == []


def test_cycle_module_writes_only_in_attic_loop():
    tree = ast.parse(inspect.getsource(cycle))
    assert _uses(tree, WRITE_NAMES, frozenset({"run_attic_cycle"})) == []
    assert _uses(ast.parse(inspect.getsource(cycle.run_heiko_cycle)), WRITE_NAMES | {"notify"}) == []


def test_experiments_write_only_in_one_function_with_allowlist():
    """D3a: jedyne wywołanie usługi w wykonawcy testów to `_write`; allowlista = przesunięcie krzywej przez number.set_value
    (encja sprawdzana w `_write` — inna encja w Opcjach daje wyjątek, patrz test_experiments)."""
    tree = ast.parse(inspect.getsource(experiments))
    assert _uses(tree, WRITE_NAMES, frozenset({"_write", "_write_mode"})) == []
    assert _uses(ast.parse(inspect.getsource(experiments._write)), WRITE_NAMES) != []
    assert _uses(ast.parse(inspect.getsource(experiments._write_mode)), WRITE_NAMES) != []
    assert experiments.MODE_CODES == {"dhw": 3, "auto": 4}
    assert experiments.MODE_SERVICE == ("heiko_heatpump", "set_mode")
    assert experiments.ALLOWED_ENTITY_SUFFIX == "heating_curve_parallel_shift"
    assert experiments.ALLOWED_SERVICE == ("number", "set_value")
    assert (experiments.SHIFT_MIN, experiments.SHIFT_MAX, experiments.MAX_STEP) == (-3, 3, 1)
    # 0.16.0: allowlista rozszerzona o dwie encje P0 i dwie pary praca/postój; H4: slot 52 (opóźnienie AH, 20–60, krok 5)
    assert set(experiments._WRITE_RULES) == {"heating_curve_parallel_shift", "circulation_pump_p0_run_time",
                                             "circulation_pump_p0_stop_time", "backup_source_start_delay", "dhw_setpoint",
                                             "max_compressor_run_time_at_min_speed"}
    # slot 12 (max czas sprężarki na min. obrotach): tylko test slot12_ab, 5–60 min, krok całkowity, skok 5↔60 dozwolony
    rule = experiments._WRITE_RULES["max_compressor_run_time_at_min_speed"]
    assert experiments.SLOT12_SUFFIX == "max_compressor_run_time_at_min_speed"
    assert rule(5, 60) and rule(60, 5) and rule(5, 5) and rule(5, 6)
    assert not rule(5, 4) and not rule(5, 61) and not rule(5, 0) and not rule(5, 5.5)
    # 0.23.0 (S5): nastawa CWU tylko dla trybu urlopowego, 25–60, krok całkowity
    assert (experiments.DHW_SUFFIX, experiments.DHW_MIN, experiments.DHW_MAX) == ("dhw_setpoint", 25, 60)
    assert experiments.P0_PAIRS == ((1.0, 6.0), (5.0, 5.0))


def test_comfort_alarm_only_notifies_the_user():
    tree = ast.parse(inspect.getsource(comfort))
    assert _uses(tree, {"notify"}) != []                       # powiadomienie jest jedyną akcją na zewnątrz
    source = inspect.getsource(comfort)
    assert "climate" not in source and "number." not in source and "switch." not in source


def test_the_detector_itself_works():
    assert _uses(ast.parse("def f(call_service=None):\n    call_service('a', 'b', {})"), WRITE_NAMES)
    assert _uses(ast.parse("x = ha_client.call_service"), WRITE_NAMES)
    assert _uses(ast.parse('"""wzmianka call_service w docstringu"""'), WRITE_NAMES) == []


def test_new_advisor_modules_only_read_from_ha():
    """D1: telemetria, streszczenia i analiza używają wyłącznie odczytów z ha_client."""
    read_only = {"get_all_states", "get_history", "get_logbook", "get_statistics", "get_state", "check_workday"}
    for module in (telemetry, summaries, analysis, catalog, dhw_cycles):
        tree = ast.parse(inspect.getsource(module))
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name) and n.value.id == "ha_client"}
        assert used <= read_only, (module.__name__, used - read_only)


def test_advisor_d2_uses_only_reads_and_notify_from_ha():
    """D2: silnik doradcy czyta z HA (stany, LTS) i najwyżej powiadamia usera — bez zapisu do pompy."""
    allowed = {"get_statistics", "get_numeric_state", "notify"}
    tree = ast.parse(inspect.getsource(advisor))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id == "ha_client"}
    assert used <= allowed, used - allowed


def test_analyzers_do_not_touch_ha_at_all():
    for module in (analyzers_pkg, anomalies, curve, dhw):
        assert "ha_client" not in inspect.getsource(module), module.__name__


def test_decision_endpoint_never_calls_a_service(monkeypatch):
    """„Zatwierdź” w D2 = zmiana statusu w bazie. Każde wywołanie usługi HA wywraca test."""
    from datetime import datetime, timedelta

    from heiko_predictive_control import db as dbm
    from heiko_predictive_control import ha_client
    from heiko_predictive_control.analyzers import Draft

    def boom(*a, **k):
        raise AssertionError("decyzja doradcy wywołała usługę HA")
    monkeypatch.setattr(ha_client, "call_service", boom)
    conn = dbm.get_conn(":memory:")
    dbm.migrate(conn)
    now = datetime(2026, 1, 14, 7, 0)
    (pid,) = advisor.sync(conn, [Draft(analyzer="curve", dedupe_key="curve:curve_shift", lens="ekonomia", kind="zmiana",
                                       reason="x", confidence="niska", ttl_h=6, param_key="curve_shift",
                                       from_value=0.0, to_value=-1.0)], now)
    assert advisor.decide(conn, pid, "zatwierdzona", now + timedelta(minutes=1))["ok"]


def test_g13_exec_writes_only_through_experiments_write():
    """Szczyt G13: zapis do pompy wyłącznie przez `curve_shift.apply` → `experiments._write` (jedyne `call_service` z allowlistą)."""
    for module in (g13_exec, curve_shift):
        source = inspect.getsource(module)
        assert _uses(ast.parse(source), WRITE_NAMES) == []
        assert "call_service" not in source
    assert _uses(ast.parse(inspect.getsource(g13_exec)), {"_write"}) == []
    assert _uses(ast.parse(inspect.getsource(curve_shift)), {"_write"}) == ["_write"]
    assert _uses(ast.parse(inspect.getsource(g13_exec._apply)), {"curve_shift"}) == ["curve_shift"]


def test_tail_cut_writes_only_through_experiments_write_mode():
    """Ogon grzania: zapis trybu wyłącznie przez `experiments._write_mode` (moduł nie ma własnego `call_service`)."""
    source = inspect.getsource(tail_cut)
    assert _uses(ast.parse(source), WRITE_NAMES) == []
    assert "call_service" not in source
    assert "experiments._write_mode" in source
