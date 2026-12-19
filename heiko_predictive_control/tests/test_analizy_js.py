"""Zakładka Analizy (static/analizy.js): funkcje renderujące A–D i luki danych. Dane syntetyczne."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "heiko_predictive_control" / "static" / "analizy.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="brak node")

SCRIPT = """
const fs = require("fs"), vm = require("vm");
const el = new Proxy(function () {}, { get: (_, k) => k === Symbol.toPrimitive ? () => "" : el, apply: () => el, set: () => true });
const esc = s => String(s ?? "—").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const nf = (v, d = 2) => (v === null || v === undefined || Number.isNaN(v)) ? "—" : Number(v).toFixed(d).replace(".", ",");
const insight = (t, l = "Co z tego wynika:") => `<p class="insight"><strong>${esc(l)}</strong> ${esc(t)}</p>`;
const window = {};
const ctx = { console, window, document: el, location: el, setTimeout, setInterval() {}, fetch: el,
  HPC: { esc, nf, insight, term: (_, t) => t, put() {}, getJSON: () => new Promise(() => {}), base: "" } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const A = window.HPC_ANALIZY;
console.log(JSON.stringify(new Function("A", "return " + process.argv[2])(A)));
"""


def js(expr):
    out = subprocess.run(["node", "-e", SCRIPT, str(JS), expr], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def call(fn, arg):
    return js(f"A.{fn}({json.dumps(arg)})")


COP = {"regression": {"n": 120, "mean_cop": 3.5, "pct_per_out_c": 2.5, "pct_per_water_c": -0.4, "reliable_water": True,
                      "out_range": [-3, 12], "water_range": [28, 47]},
       "grid": {"12": {"<35": {"n": 9, "mean": 4.1}}, "-3": {"35-45": {"n": 7, "mean": 2.9}}, "0": {"<35": {"n": 6, "mean": 3.4}}}}


def test_cop_unreliable_water_flagged():
    reg = {**COP["regression"], "reliable_water": False}
    assert "nieistotne" in call("renderCop", {**COP, "regression": reg})


def test_cop_reliable_water_has_no_flag():
    assert "nieistotne" not in call("renderCop", COP)


def test_cop_grid_sorted_numerically():
    html = call("renderCop", COP)
    assert html.index("−3 °C") < html.index("0 °C</th>") < html.index("12 °C")
    assert "4,10 (9)" in html and "—" in html


def test_cop_missing():
    assert "Brak danych" in call("renderCop", None)


def test_cop_grid_shown_without_regression():
    html = call("renderCop", {"regression": None, "grid": {"5": {"<35": {"n": 7, "mean": 3.5}}}})
    assert "Brak danych" in html and "3,50 (7)" in html


CYC = {"12": {"runs": 10, "median_min": 300, "short_share": 0.4, "starts_per_h": 0.2, "duty": 0.5, "kwh_per_run": 3.2},
       "-3": {"runs": 8, "median_min": 400, "short_share": 0.1, "starts_per_h": 0.15, "duty": 0.7, "kwh_per_run": 5.0}}


def test_cycling_rows_and_percent():
    html = call("renderCycling", CYC)
    assert "50 %" in html and "70 %" in html and "40 %" in html
    assert html.count("<tr") >= 3
    assert html.index("−3 °C</th>") < html.index("12 °C</th>")


def test_cycling_insight_has_only_data_numbers():
    html = call("renderCycling", CYC)
    assert "40 %" in html and "brak taktowania" not in html


def test_cycling_missing():
    assert "Brak danych" in call("renderCycling", None)


ROOMS = {"rank_cooling": ["sensor.b_pokoj", "sensor.a_pokoj"],
         "sensor.a_pokoj": {"night": {"n": 9, "median_k_h": -0.2}, "solar": {"k_h_per_kw": 0.3, "reliable": False}},
         "sensor.b_pokoj": {"night": {"n": 9, "median_k_h": -0.5}, "solar": {"k_h_per_kw": 0.4, "reliable": True}},
         "sensor.c_pokoj": {"night": None, "solar": {"k_h_per_kw": 0.1, "reliable": True}}}


def test_rooms_order_and_flags():
    html = call("renderRooms", ROOMS)
    assert html.index("b_pokoj") < html.index("a_pokoj") < html.index("c_pokoj")
    assert html.count("orientacyjne") == 1
    assert "sensor." not in html


def test_rooms_escapes_names():
    html = call("renderRooms", {"rank_cooling": ["sensor.<b>x"], "sensor.<b>x": {"night": {"median_k_h": -0.1}, "solar": None}})
    assert "&lt;b&gt;x" in html and "<b>x" not in html


def test_rooms_missing():
    assert "Brak danych" in call("renderRooms", None)


def test_dhw_null_setpoint_and_upper_bound():
    html = call("renderDhw", {"loss_kwh_day": 1.2, "loss_pln_day": 0.9, "per_k_setpoint_pln_day": None, "median_k_h": 0.3, "n_gaps": 12})
    assert "—" in html and "górne ograniczenie" in html and "12" in html


def test_dhw_missing():
    assert "Brak danych" in call("renderDhw", None)


def test_gaps_escape_html():
    html = call("renderGaps", ["a <b>x</b>"])
    assert "&lt;b&gt;" in html and "<b>" not in html
