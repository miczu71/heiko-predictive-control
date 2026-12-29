"""Teksty zakładki Testy (static/tests.js): odznaka „wykonany” i liczebniki harmonogramu."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

TESTS_JS = Path(__file__).resolve().parent.parent / "heiko_predictive_control" / "static" / "tests.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="brak node")

SCRIPT = """
const fs = require("fs"), vm = require("vm");
const el = new Proxy(function () {}, { get: (_, k) => k === Symbol.toPrimitive ? () => "" : el, apply: () => el, set: () => true });
const ctx = { console, document: el, location: el, setTimeout, setInterval() {}, fetch: el,
  HPC: { esc: s => String(s), put() {}, term: (_, t) => t, getJSON: () => new Promise(() => {}), base: "" } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
console.log(JSON.stringify(vm.runInContext(process.argv[2], ctx)));
"""


def js(expr):
    out = subprocess.run(["node", "-e", SCRIPT, str(TESTS_JS), expr], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.parametrize("n,expected", [(1, "1 doba"), (2, "2 doby"), (4, "4 doby"), (5, "5 dób"), (12, "12 dób"),
                                        (14, "14 dób"), (22, "22 doby")])
def test_plan_size_declines_days(n, expected):
    days = {f"2026-12-{i:02d}": "A" for i in range(1, n + 1)}
    assert js(f"planSize({json.dumps({'schedule': [], 'arms_by_day': days})})") == expected


@pytest.mark.parametrize("n,expected", [(0, "0 kroków"), (1, "1 krok"), (3, "3 kroki"), (7, "7 kroków")])
def test_plan_size_declines_steps(n, expected):
    assert js(f"planSize({json.dumps({'schedule': [{}] * n, 'arms_by_day': {}})})") == expected


@pytest.mark.parametrize("passed,expected", [
    ({"confirmed": 0, "writes": 0, "winner": "A"}, " · lepszy wariant A"),       # nakładka: bez „zapisy 0/0”
    ({"confirmed": 4, "writes": 4}, " · zapisy 4/4 potwierdzone"),
    ({"confirmed": 7, "writes": 7, "verdict": "5/5"}, " · werdykt 5/5 · zapisy 7/7 potwierdzone"),
])
def test_passed_badge(passed, expected):
    assert js(f"passedNote('x', {json.dumps(passed)})") == expected


def test_passed_badge_for_inertia_keeps_model_note():
    assert js("passedNote('bezwladnosc', {identified: false, confirmed: 2, writes: 2})") == \
        " · model niezidentyfikowany · zapisy 2/2 potwierdzone"


RENDER_SCRIPT = """
const fs = require("fs"), vm = require("vm");
const el = new Proxy(function () {}, { get: (_, k) => k === Symbol.toPrimitive ? () => "" : el, apply: () => el, set: () => true });
const out = {};
const ctx = { console, document: el, location: el, setTimeout, setInterval() {}, fetch: el,
  HPC: { esc: s => String(s), put: (id, h) => { out[id] = h; }, term: (_, t) => t, getJSON: () => new Promise(() => {}), base: "" } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
vm.runInContext(process.argv[2], ctx);
console.log(JSON.stringify(out["tests-active"]));
"""


def render_active(test):
    data = {"kinds": [{"key": "slot12_ab", "title": "Slot 12: 5 vs 60 min"}], "confirm_min": 30}
    expr = f"data = {json.dumps(data)}; renderActive({json.dumps(test)})"
    out = subprocess.run(["node", "-e", RENDER_SCRIPT, str(TESTS_JS), expr], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def active(target, **extra):
    t = {"kind": "slot12_ab", "target": target, "started": "2026-12-14T10:00:00", "baseline": 0,
         "baseline_stop": None, "expected": 0, "expected_stop": None, "pending_since": None,
         "schedule": [], "arms_by_day": {"2026-12-15": "A", "2026-12-16": "B"}, "step": 0}
    t.update(extra)
    return t


def test_overlay_active_shows_only_abort_label():
    html = render_active(active(None))
    assert "wartość wyjściowa" not in html
    assert "przywróć" not in html
    assert ">Przerwij<" in html


def test_write_active_keeps_restore_label():
    html = render_active(active(20.0, baseline=20.0, expected=18.0))
    assert "wartość wyjściowa" in html
    assert ">Przerwij i przywróć" in html


STEPS = [{"at": "2026-12-16T00:00:00", "value": 60}]


@pytest.mark.parametrize("target,expected", [("slot12", "60 min"), ("slot52", "60 min"), ("dhw", "60 °C"),
                                             ("curve", "+60°C")])
def test_schedule_steps_use_unit_of_write_target(target, expected):
    assert f"<span>{expected}</span>" in render_active(active(target, schedule=STEPS))
    k = {"schedule": STEPS, "arms_by_day": {}, "target": target}
    assert f"<span>{expected}</span>" in js(f"planDetails({json.dumps(k)})")


@pytest.mark.parametrize("result", [
    {"writes": 2, "confirmed": 2, "max_confirm_min": 2},                                    # zapis
    {"writes": 4, "confirmed": 4, "max_confirm_min": None, "excitation": {"transitions": 6, "mean_drop_c": 1}},
    {"writes": 7, "confirmed": 7, "max_confirm_min": 3, "variants": {}, "verdict": None},   # P0
])
def test_history_of_builtin_tests_shows_gap_warning(result):
    warning = "Przerwa w działaniu add-onu: 07.10 10:05–10:12"
    row = {"kind": "x", "status": "zakończony", "started": None, "ended": None, "abort_reason": None,
           "result": {**result, "warnings": [warning]}}
    expr = ("document = {querySelectorAll: () => [], querySelector: () => null}; "
            "HPC.collapsibleTable = (head, rows) => JSON.stringify(rows); "
            "HPC.put = null; "
            f"data = {json.dumps({'kinds': [], 'history': [row], 'writes': []})}; renderHistory()")
    script = RENDER_SCRIPT.replace('out["tests-active"]', 'out["tests-history"]')
    out = subprocess.run(["node", "-e", script, str(TESTS_JS), expr], capture_output=True, text=True, check=True)
    assert f"; Uwaga: {warning}" in json.loads(json.loads(out.stdout))[0][4]


CARD = {"key": "x", "title": "T", "description": "d", "measure": "m", "schedule": STEPS, "arms_by_day": {},
        "target": "dhw", "blocked": None, "passed": None, "abort_conditions": [],
        "pauses": ["Szczyt G13", "odcinanie ogona"], "pauses_until": "2026-12-16T12:00:00"}
NOTE = "Na czas testu staną: Szczyt G13, odcinanie ogona (do "


def render(expr, out_id):
    script = RENDER_SCRIPT.replace('out["tests-active"]', f'out["{out_id}"]')
    out = subprocess.run(["node", "-e", script, str(TESTS_JS), expr], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def card(**extra):
    return render(f"data = {json.dumps({'kinds': [{**CARD, **extra}]})}; renderKinds()", "tests-kinds")


def test_card_tells_what_stops():
    assert NOTE in card()
    passed = card(passed={"ended": "2026-12-01T10:00:00", "writes": 1, "confirmed": 1})
    assert NOTE in passed.split("</details></details>")[1]                        # poza zwijanymi szczegółami
    assert "staną" not in card(pauses=[], pauses_until=None)
    assert "staną" not in card(blocked="inny test jest w toku")


def test_first_start_click_repeats_what_stops():
    script = """
    const fs = require("fs"), vm = require("vm");
    const el = new Proxy(function () {}, { get: (_, k) => k === Symbol.toPrimitive ? () => "" : el, apply: () => el, set: () => true });
    const handlers = [];
    const ctx = { console, location: el, setTimeout() {}, setInterval() {}, fetch: el,
      document: { addEventListener(t, f) { if (t === "click") handlers.push(f); } },
      HPC: { esc: s => String(s), put() {}, term: (_, t) => t, getJSON: () => new Promise(() => {}), base: "" } };
    vm.createContext(ctx);
    vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
    vm.runInContext(process.argv[2], ctx);
    const status = {}, start = { dataset: { start: "x", label: "Start" }, parentElement: { querySelector: () => status } };
    handlers[0]({ target: { closest: s => s === "button[data-start]" ? start : null } })
      .then(() => console.log(JSON.stringify(status.textContent)));
    """
    out = subprocess.run(["node", "-e", script, str(TESTS_JS), f"data = {json.dumps({'kinds': [CARD]})}"],
                         capture_output=True, text=True, check=True)
    text = json.loads(out.stdout)
    assert text.startswith(NOTE) and text.endswith("). Kliknij ponownie w ciągu 8 s.")


def test_editor_preview_tells_what_stops():
    res = {"errors": [], "preview": CARD}
    expr = f"document = {{getElementById: () => ({{}})}}; renderPreview({json.dumps(res)})"
    assert NOTE in render(expr, "def-preview")


def test_p0_note_shows_weather_correction_and_its_confidence():
    r = {"verdict": "5/5", "gain_c": 0.4, "extra_kwh_day": 2.14, "confidence": "wysoka"}
    w = {"adjusted": True, "weather_kwh_day": 1.4, "extra_adj_kwh_day": 0.74, "confidence": "niska"}
    note = js(f"VERDICT_NOTE({json.dumps(r)}, {json.dumps(w)})")
    assert "+2.14 kWh/dobę, po korekcie o pogodę +0.74 kWh/dobę" in note and note.endswith("pewność niska")
    assert js(f"VERDICT_NOTE({json.dumps(r)})").endswith("+2.14 kWh/dobę), pewność wysoka")
