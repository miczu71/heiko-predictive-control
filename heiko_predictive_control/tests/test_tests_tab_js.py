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
