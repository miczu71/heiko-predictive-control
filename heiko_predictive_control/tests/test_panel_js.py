"""Skrypty panelu w node z atrapą DOM: błąd zapisu opcji, brak odczytu na kaflu ogona, zakres danych kosztów."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "heiko_predictive_control" / "static"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="brak node")

PRELUDE = """
const fs = require("fs"), vm = require("vm");
const els = {};
const el = id => els[id] || (els[id] = { textContent: "", innerHTML: "", className: "", value: "", dataset: {}, handlers: {},
  addEventListener(t, f) { this.handlers[t] = f; }, setAttribute() {}, querySelectorAll: () => [] });
const timers = [];
const ctx = { window: {}, console, document: { getElementById: el, querySelectorAll: () => [], addEventListener() {}, hidden: true },
  localStorage: { getItem: () => null, setItem() {} }, setInterval() {}, clearTimeout() {},
  setTimeout: f => timers.push(f) };
vm.createContext(ctx);
const run = name => vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), ctx);
const arg = JSON.parse(process.argv[2]);
const tick = () => new Promise(r => setImmediate(r));
run("app.js");
vm.runInContext("this.HPC = HPC; HPC.esc = s => String(s); HPC.text = () => {}; HPC.chart = () => {};", ctx);
"""


def node(script, arg):
    out = subprocess.run(["node", "-e", PRELUDE + script, str(STATIC), json.dumps(arg)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


OPTIONS = """
let sent = null;
ctx.fetch = async (url, opts) => { sent = JSON.parse(opts.body);
  return { ok: arg.ok, status: arg.ok ? 200 : 400, json: async () => arg.body }; };
const input = { name: "tail_delay_min" };
el("options-form").querySelectorAll = sel => sel === "input[type=number]" ? [input] : [];
ctx.FormData = class { entries() { return [["tail_delay_min", ""]]; } };
run("options.js");
(async () => {
  await el("options-form").handlers.submit({ preventDefault() {} });
  console.log(JSON.stringify({ status: el("save-status").textContent, timers: timers.length, sent }));
})();
"""


def test_options_shows_server_reason_and_keeps_it():
    out = node(OPTIONS, {"ok": False, "body": {"ok": False, "errors": ["tail_delay_min: poza zakresem"]}})
    assert out["status"] == "Błąd zapisu: tail_delay_min: poza zakresem" and out["timers"] == 0


def test_options_sends_null_for_empty_number_and_clears_success():
    out = node(OPTIONS, {"ok": True, "body": {"ok": True}})
    assert out["sent"] == {"tail_delay_min": None} and out["status"] == "Zapisano." and out["timers"] == 1


TAIL = """
ctx.HPC.getJSON = async () => arg;
run("tail_cut.js");
(async () => { await tick(); console.log(JSON.stringify(el("tail-cut-summary").innerHTML)); })();
"""


def test_tail_tile_names_missing_reading_while_watching():
    base = {"status": "watching", "status_label": "czuwa", "cuts_7d": 0, "last_cut": None}
    assert node(TAIL, {**base, "missing": ["Tc", "tryb pompy"]}).startswith("Brak odczytu: Tc, tryb pompy")
    assert node(TAIL, {**base, "missing": []}) == "Czekam na ogon."


COSTS = """
ctx.fetch = async () => ({ ok: true, json: async () => arg });
ctx.HPC.originLabel = s => s;
run("koszty.js");
(async () => { await tick(); await tick(); console.log(JSON.stringify(el("k-note").textContent)); })();
"""


def test_costs_note_shows_sources_from_for_every_component():
    part = {"kwh": 0, "pln": 0, "pv_share": None, "sources": {}, "unsplit_kwh": 0}
    totals = {k: part for k in ("floor", "dhw", "ac", "total")}
    note = node(COSTS, {"group": "day", "buckets": [], "totals": totals, "previous": None, "delta": None, "coverage": {
        "floor": {"oldest": "2026-09-01", "sources_from": "2026-09-02"},
        "dhw": {"oldest": "2026-09-03", "sources_from": "2026-09-04"},
        "ac": {"oldest": "2026-09-05", "sources_from": None}}})
    assert "pochodzenie energii podłogówki od 02.09.2026" in note
    assert "pochodzenie energii CWU od 04.09.2026" in note
    assert "klimatyzacja od 05.09.2026, bez pochodzenia energii" in note


DASHBOARD = """
ctx.fetch = async () => ({ ok: arg.ok, status: arg.ok ? 200 : 500, json: async () => arg.body });
el("hp-fuse").hidden = true; el("hp-nodata").hidden = true;
run("dashboard.js");
(async () => {
  for (let i = 0; i < 5; i++) await tick();
  console.log(JSON.stringify({ kpi: el("heiko-kpi").innerHTML,
    fuseHidden: el("hp-fuse").hidden, fuse: el("hp-fuse").textContent, nodataHidden: el("hp-nodata").hidden,
    touched: Object.keys(els) }));
})();
"""

# Strona Szczegóły: sekcje przełączane hashem i opis modelu podłogówki (przeniesiony z pulpitu).
SECTIONS = """
const panes = ["dom", "pompa", "poddasze", "model", "dane"].map(n => ({ dataset: { pane: n }, hidden: n !== "dom" }));
const links = panes.map(p => ({ dataset: { section: p.dataset.pane }, current: null,
  setAttribute(_, v) { this.current = v; }, removeAttribute() { this.current = null; } }));
const range = { hidden: false }, shown = [];
let onHash, replaced = null;
ctx.document.querySelectorAll = sel => sel === ".subpane" ? panes : links;
ctx.document.querySelector = () => range;
ctx.document.dispatchEvent = e => shown.push(e.detail);
ctx.CustomEvent = class { constructor(type, o) { this.detail = o.detail; } };
ctx.location = { hash: arg.hash || "", replace: u => { replaced = u; } };
ctx.window.APP_BASE = "/ingress/x";
ctx.window.addEventListener = (type, fn) => { onHash = fn; };
ctx.fetch = async () => ({ ok: arg.ok !== false, status: arg.ok === false ? 500 : 200, json: async () => arg.body });
vm.runInContext("HPC.term = (k, t) => t; HPC.put = (id, m) => { document.getElementById(id).innerHTML = m; };", ctx);
run("szczegoly.js");
const state = () => ({ open: panes.filter(p => !p.hidden).map(p => p.dataset.pane), range: !range.hidden,
  current: links.filter(a => a.current).map(a => a.dataset.section) });
(async () => {
  for (let i = 0; i < 5; i++) await tick();
  const steps = [state()];
  for (const h of arg.then || []) { ctx.location.hash = h; onHash(); steps.push(state()); }
  console.log(JSON.stringify({ steps, shown, replaced, model: el("heiko-model").innerHTML }));
})();
"""
MODEL = {"source": "domyślny", "identified": False, "tau_h": 4, "c": 0.05, "g": 0.2, "e": 0.7}
PLAN_API = {"model": MODEL, "plan": None, "kpi": None, "kpi_baseline": None, "bootstrap": None, "refit": None,
            "live_rmse_c": None, "live_samples": 0, "peak_price": None}


def test_dashboard_shows_load_error():
    out = node(DASHBOARD, {"ok": False, "body": {}})
    assert "Błąd wczytywania" in out["kpi"]


def test_dashboard_shows_missing_data_note():
    out = node(DASHBOARD, {"ok": True, "body": PLAN_API})
    assert out["nodataHidden"] is False and out["fuseHidden"] is True
    assert "heiko-model" not in out["touched"]


def test_szczegoly_model_description_and_load_error():
    assert "domyślny" in node(SECTIONS, {"body": PLAN_API})["model"]
    assert "Błąd wczytywania" in node(SECTIONS, {"ok": False, "body": {}})["model"]


def test_szczegoly_sections_follow_hash_and_range_switch():
    out = node(SECTIONS, {"body": PLAN_API, "then": ["#pompa", "#model", "#nieznana", "#dane", "#poddasze"]})
    assert [(s["open"], s["current"], s["range"]) for s in out["steps"]] == [
        ([n], [n], r) for n, r in (("dom", True), ("pompa", False), ("model", True), ("dom", True), ("dane", False),
                                   ("poddasze", True))]
    assert out["shown"] == ["dom", "pompa", "model", "dom", "dane", "poddasze"] and out["replaced"] is None


def test_szczegoly_old_cwu_hash_goes_to_cwu_page():
    assert node(SECTIONS, {"body": PLAN_API, "hash": "#cwu"})["replaced"] == "/ingress/x/cwu"


def test_dashboard_fuse_warning_has_no_plan_wording():
    plan = {"fuse_active": True, "min_room_name": "Pokój 1", "min_room_c": 18.0}
    out = node(DASHBOARD, {"ok": True, "body": {**PLAN_API, "plan": plan}})
    assert out["fuseHidden"] is False and out["nodataHidden"] is True
    assert "Pokój 1" in out["fuse"] and "18,0°C" in out["fuse"] and "plan" not in out["fuse"].lower()
    assert not {"heiko-chart", "heiko-savings", "heiko-blocks"} & set(out["touched"])


SEASON = """
const tot = { kwh: 1, pln: 1 };
ctx.HPC_data = { active: true, from: "2026-10-15", to: "2027-04-15", totals: { floor: tot, dhw: tot, ac: tot, total: tot },
  forecast: null, forecast_reason: "", compare: null, savings: arg };
vm.runInContext("HPC.getJSON = async () => HPC_data;", ctx);
run("season.js");
(async () => { await tick(); console.log(JSON.stringify(el("season-body").innerHTML)); })();
"""


def season(verdict="oszczędność", days_test=0):
    total = {"verdict": verdict, "kwh": 45.0, "kwh_lo": 20.0, "kwh_hi": 70.0, "pln": 33.0}
    return node(SEASON, {"status": "ok", "total": total, "days_baseline": 40, "days_mode": 10, "days_test": days_test})


@pytest.mark.parametrize("verdict", ["oszczędność", "brak dowodu"])
def test_season_savings_gives_day_counts_and_skipped_test_days(verdict):
    assert "doby: 40 bez trybu, 10 z trybem, pominięte doby testów: 12" in season(verdict, 12)
    html = season(verdict)
    assert "doby: 40 bez trybu, 10 z trybem" in html and "pominięte" not in html


def test_polish_dates():
    got = node("console.log(JSON.stringify(arg.map(v => vm.runInContext('HPC', ctx).plDate(v))));",
               ["2026-10-15", "2026-12-30T07:31+01:00", None])
    assert got == ["15.10.2026", "30.12.2026 07:31", "—"]
