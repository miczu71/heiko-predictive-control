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


# --- E–I: cond, freq, floor, balance, pv ---
def _reg(**over):
    return {"n": 500, "mean_cop": 3.4, "pct_per_out_c": 2.1, "pct_per_water_c": -1.8, "per_water_c": -0.06,
            "reliable_water": True, "days": 20, "reliable": True, "out_range": [-3, 12], "water_range": [20, 31], **over}


def _cond(tc=None, tuo=None):
    return {"tc": {"regression": tc or _reg(), "grid": {"3": {"<22": {"n": 7, "mean": 3.9}, ">=24": {"n": 8, "mean": 2.8}}}},
            "tuo": {"regression": tuo or _reg(), "grid": {"3": {"27-32": {"n": 9, "mean": 3.1}}}}}


@pytest.mark.parametrize("fn", ["renderCond", "renderFreq", "renderTrend", "renderFloor", "renderBalance", "renderPv"])
@pytest.mark.parametrize("arg", ["null", "undefined", "{}.nothing"])
def test_new_sections_missing_key(fn, arg):
    assert "Brak danych" in js(f"A.{fn}({arg})")


def test_cond_bands_headers_and_conclusion():
    html = call("renderCond", _cond())
    assert "temperatura obiegu" in html.lower() and "temperatura zasilania" in html.lower()
    assert "3,90 (7)" in html and "2,80 (8)" in html and "3,10 (9)" in html
    assert "&lt;22" in html and "22–24" in html and "≥32" in html
    assert html.count('class="insight"') == 1                                  # tylko Tc
    assert "licznika COP" in html and "za mało danych" not in html


def test_cond_tc_positive_sign_has_no_conclusion():
    html = call("renderCond", _cond(tc=_reg(per_water_c=0.02, pct_per_water_c=0.6)))
    assert "sprzeczne z fizyką, nie używamy" in html and 'class="insight"' not in html


def test_cond_unreliable_has_badge_no_conclusion():
    html = call("renderCond", _cond(tc=_reg(reliable=False, days=5), tuo=_reg(reliable=False, days=6)))
    assert html.count("za mało danych na wniosek") == 2 and 'class="insight"' not in html
    assert "5 dób" in html and "6 dób" in html and "licznika COP" in html


def _freq(**over):
    reg = {"n": 300, "mean_cop": 3.3, "pct_per_hz": -0.5, "per_hz": -0.02, "pct_per_out_c": 2.0, "days": 20,
           "reliable": True, "hz_range": [30, 72], **over}
    return {"regression": reg, "grid": {"3": {"<50": {"n": 7, "mean": 3.7}, "50-65": {"n": 6, "mean": 3.2}}}}


def test_freq_tiles_grid_and_conclusion():
    html = call("renderFreq", _freq())
    assert "-5,0 %" in html and "3,70 (7)" in html and "≥65" in html and "30" in html and "72" in html
    assert 'class="insight"' in html and "mniej" in html


def test_freq_unreliable():
    html = call("renderFreq", _freq(reliable=False, days=4))
    assert "za mało danych na wniosek" in html and "4 dób" in html and 'class="insight"' not in html


H = {"rmse": 0.41, "persist": 0.52}


def _floor(**oos):
    out = {"h1": H, "h3": H, "h6": {"rmse": 0.61, "persist": 0.72}, "days": 30, "reliable": True, **oos}
    return {"recent": {"h1": H, "h3": H, "h6": None, "in_sample_share": 0.0}, "out_of_sample": out,
            "weekly": [{"start": "2026-11-01", "end": "2026-11-08", "in_sample": True, "h1": H, "h3": H,
                        "h6": {"rmse": 0.33, "persist": 0.44}},
                       {"start": "<b>", "end": "2026-11-15", "in_sample": False, "h1": H, "h3": H, "h6": H}]}


def test_floor_tables_and_conclusion():
    html = call("renderFloor", _floor())
    assert "0,61" in html and "0,72" in html and "0,33" in html and "2026-11-01" in html
    assert "w próbie" in html and "poza próbą" in html
    assert "&lt;b&gt;" in html and "<b>" not in html
    assert 'class="insight"' in html and "lepiej niż" in html and "nie lepiej" not in html
    worse = call("renderFloor", _floor(h6={"rmse": 0.8, "persist": 0.72}))
    assert "nie lepiej niż" in worse


def test_floor_unreliable():
    html = call("renderFloor", _floor(reliable=False, days=6))
    assert "za mało danych na wniosek" in html and 'class="insight"' not in html and "6 dób" in html


def _bal(**over):
    return {"days": 100, "days_heating": 70, "days_flat": 30, "reliable": True, "tb_c": 12.25, "tb_range": [7.75, 17.5],
            "base_kwh": 8.0, "slope_kwh_k": 1.5, "w_per_k": 250.0, "hdd_base_c": 14.0, "rmse": 1.1,
            "rmse_base14": 1.4, "rmse_hdd14": 2.3, **over}


def test_balance_tiles_table_without_range():
    html = call("renderBalance", _bal())
    assert "ok. 12,3 °C" in html or "ok. 12,2 °C" in html
    assert "250" in html and "1,10" in html and "1,40" in html and "2,30" in html
    assert "7,75" not in html and "7,8" not in html and "17,5" not in html
    assert "niepewność" in html.lower() and 'class="insight"' in html
    assert "—" in call("renderBalance", _bal(w_per_k=None))


def test_balance_unreliable():
    html = call("renderBalance", _bal(reliable=False, days=20, days_heating=15, days_flat=5))
    assert "za mało danych na wniosek" in html and 'class="insight"' not in html and "5 bez grzania" in html


def _pv(**over):
    return {"days": 30, "reliable": True, "min_export_kw": 0.5, "cap_kwh_day": 6.0,
            "surplus": {"kwh": 12.3, "pln": 4.56, "hours": 40}, "cheap": {"kwh": 7.8, "pln": 2.34},
            "months": {"2026-11": {"days": 30, "surplus_kwh": 12.3, "surplus_pln": 4.56, "cheap_kwh": 7.8, "cheap_pln": 2.34}}, **over}


def test_pv_tables_and_conclusion():
    html = call("renderPv", _pv())
    assert "Na nadwyżkę PV" in html and "Ze szczytu popołudniowego na tanią strefę" in html and "2026-11" in html
    assert "12,3" in html and "4,56" in html and "0,5" in html and "nie sumują" in html
    assert 'class="insight"' in html


def test_pv_unreliable():
    html = call("renderPv", _pv(reliable=False, days=3))
    assert "za mało danych na wniosek" in html and 'class="insight"' not in html and "3 dób" in html
    no_cap = call("renderPv", _pv(reliable=False, cap_kwh_day=None))
    assert "pojemności podłogi" in no_cap


def test_negative_zero_has_no_minus():
    html = call("renderCop", {**COP, "regression": {**COP["regression"], "pct_per_water_c": -0.04}})
    assert "-0,0" not in html and "0,0 %" in html
    assert "-0,0" not in call("renderBalance", _bal(slope_kwh_k=-0.001, base_kwh=-0.0001, rmse=-0.001))


def test_rooms_friendly_names():
    html = js("A.renderRooms(" + json.dumps(ROOMS) + ", " + json.dumps({"sensor.a_pokoj": "Salon <i>"}) + ")")
    assert "Salon &lt;i&gt;" in html and "a_pokoj" not in html and "b_pokoj" in html


def _week(i, index, drop, days=7, eps=1, kwh=0.4, cost=0.3):
    return {"week": f"2026-W{40 + i}", "from": "2026-11-02", "index": index, "days": days, "drop_pct": drop,
            "defrost": {"episodes": eps, "kwh": kwh, "cost_pln": cost}}


def test_trend_table_verdict_and_proxy_note():
    rep = {"weeks": [_week(0, 1.02, None), _week(1, 0.80, 21.6)], "threshold_pct": 15, "proxy": True}
    html = call("renderTrend", rep)
    assert "2026-W41" in html and "0,80" in html and "21,6" in html and "0,30" in html
    assert "szacunek" in html and 'class="insight"' in html and "spadek" in html


def test_trend_no_drop_verdict_and_missing_index():
    rep = {"weeks": [_week(0, None, None, days=3, cost=None), _week(1, 1.0, 1.2)], "threshold_pct": 15, "proxy": True}
    html = call("renderTrend", rep)
    assert "<td>3</td>" in html and "poniżej progu" in html and "—" in html


def test_trend_only_unrated_weeks_says_too_few():
    rep = {"weeks": [_week(0, None, None, days=2, cost=None)], "threshold_pct": 15, "proxy": True}
    assert "za mało danych" in call("renderTrend", rep)
