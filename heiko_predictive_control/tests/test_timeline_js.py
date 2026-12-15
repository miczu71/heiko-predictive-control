"""Oś doby (static/timeline.js): po nieudanym odświeżeniu dnia nie zostają dane poprzedniego dnia."""
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

TIMELINE_JS = Path(__file__).resolve().parent.parent / "heiko_predictive_control" / "static" / "timeline.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="brak node")

PRICES = [{"h": h, "price": 0.6, "peak": False} for h in range(24)]
SEED = {"now": 10.5, "prices": PRICES, "segments": [{"from": 0, "to": 24, "price": 0.6, "peak": False}],
        "subtitle": "", "peak_hours_text": "",
        "g13_band": None, "marks": [], "next": []}

SCRIPT = """
const fs = require("fs"), vm = require("vm");
const [file, seed, events] = process.argv.slice(1);
const handlers = {}, els = {};
const mk = id => ({ id, innerHTML: "", textContent: "", hidden: false, open: false, clientWidth: 0, dataset: {},
  style: { setProperty() {} }, addEventListener() {}, setAttribute() {}, querySelectorAll: () => [],
  closest: () => null });
const seedEl = { textContent: seed };
const get = id => (id === "timeline-data" ? seedEl : (els[id] = els[id] || mk(id)));
const document = { getElementById: get, querySelectorAll: () => [], createElement: () => mk("x"),
  addEventListener(t, f) { (handlers[t] = handlers[t] || []).push(f); } };
const HPC = { esc: s => String(s), nf: v => String(v), text() {}, base: "", getJSON: () => new Promise(() => {}),
  put(id, h) { get(id).innerHTML = h; }, pct: x => String(x), sourceBar: () => "" };
const ctx = { console, document, HPC, window: { addEventListener() {} }, setInterval() {}, fetch() {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(file, "utf8"), ctx);
for (const [name, detail] of JSON.parse(events)) {
  for (const f of handlers[name] || []) f({ detail });
}
console.log(JSON.stringify(get("daychart").innerHTML));
"""


def chart_after(events, seed=SEED):
    out = subprocess.run(
        ["node", "-e", SCRIPT, str(TIMELINE_JS), json.dumps(seed), json.dumps(events)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout)


def test_failed_day_refresh_drops_previous_day_data():
    stale = {"error": "STALE-DAY", "lanes": [], "floor": {"configured": False}}
    html = chart_after([["hpc:day", stale], ["hpc:day", None]])
    assert "STALE-DAY" not in html
    assert "Nie udało się wczytać pracy pompy." in html


def test_failed_refresh_keeps_data_of_the_same_day():
    fresh = {"day": date.today().isoformat(), "error": "SAME-DAY", "lanes": [], "floor": {"configured": False}}
    html = chart_after([["hpc:day", fresh], ["hpc:day", None]])
    assert "Nie udało się wczytać pracy pompy." not in html


def test_successful_day_refresh_shows_new_data():
    html = chart_after([["hpc:day", {"error": "STALE-DAY", "lanes": []}], ["hpc:day", {"lanes": []}]])
    assert "STALE-DAY" not in html


def test_plan_row_draws_preheat_band_before_peak_band():
    band = {"from": 16, "to": 21, "info": "SZCZYT"}
    pre = {"from": 13, "to": 16, "info": "DOGRZEWANIE"}
    html = chart_after([], {**SEED, "g13_band": band, "g13_preheat": pre})
    assert 'class="band preheat"' in html and 'class="band"' in html
    assert html.index("DOGRZEWANIE") < html.index("SZCZYT")


def test_plan_row_without_preheat_key_still_renders_band():
    html = chart_after([], {**SEED, "g13_band": {"from": 16, "to": 21, "info": "SZCZYT"}})
    assert "SZCZYT" in html and "preheat" not in html
