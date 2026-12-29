"""Strona Wnioski (static/wnioski.js): odpowiedź na wierzchu, dowód pod „Dlaczego?”. Dane syntetyczne."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "heiko_predictive_control" / "static" / "wnioski.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="brak node")

SCRIPT = """
const fs = require("fs"), vm = require("vm");
const esc = s => String(s ?? "—").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const window = {};
const ctx = { console, window, document: { getElementById: () => null },
  HPC: { esc, base: "/ingress/x", put() {}, getJSON: () => new Promise(() => {}) } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const W = window.HPC_WNIOSKI;
console.log(JSON.stringify(new Function("W", "return " + process.argv[2])(W)));
"""


def js(expr):
    out = subprocess.run(["node", "-e", SCRIPT, str(JS), expr], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def call(fn, arg):
    return js(f"W.{fn}({json.dumps(arg)})")


def finding(**over):
    return {"id": "comfort", "question": "Czy w domu jest ciepło?", "answer": "Tak — średnio 21,0°C.",
            "level": "measured", "facts": [["Cel", "21,0°C"]], "caveat": "Liczone z godzin sezonu.",
            "action": None, "link": "/szczegoly#dom", "as_of": "2030-01-15T04:50:00", **over}


ROW = {"id": "pv", "label": "Grzanie pod panele", "verdict": "nie", "level": "likely",
       "answer": "Mało: najwyżej 3 kWh.", "caveat": "Górna granica.", "link": "/szczegoly#pompa"}
UNKNOWN_ROW = {**ROW, "id": "g13", "label": "Pod G13", "verdict": "nie wiadomo", "level": "unknown",
               "answer": "Brakuje cen stref.", "caveat": None, "link": "/koszty"}


@pytest.mark.parametrize("level, word", [("measured", "zmierzone"), ("likely", "dość pewne"),
                                         ("unknown", "nie wiadomo")])
def test_confidence_is_a_word(level, word):
    assert f">{word}</span>" in call("renderFinding", finding(level=level))


def test_no_level_has_no_marker():
    assert "w-level" not in call("renderFinding", finding(level=None))


def test_answer_on_top_proof_folded():
    html = call("renderFinding", finding())
    top, proof = html.split("<details", 1)
    assert "Czy w domu jest ciepło?" in top and "średnio 21,0°C" in top
    assert "Dlaczego?" in proof and "<dt>Cel</dt><dd>21,0°C</dd>" in proof
    assert "Liczone z godzin sezonu." in proof and "Dane z 15.01" in proof
    assert " open" not in html


def test_link_goes_through_ingress():
    html = call("renderFinding", finding())
    assert 'href="/ingress/x/szczegoly#dom"' in html and "Pełna analiza →" in html


def test_action_visible_with_named_link():
    html = call("renderFinding", finding(id="decision", level=None, action="Otwórz i zdecyduj.",
                                         link="/advisor"))
    assert "Otwórz i zdecyduj." in html.split("<details", 1)[0]
    assert "Otwórz Doradcę →" in html
    assert "Otwórz Testy →" in call("renderFinding", finding(id="decision", link="/tests"))


def test_text_is_escaped():
    html = call("renderFinding", finding(answer="<img>", facts=[["<b>", "<i>"]]))
    assert "<img>" not in html and "<b>" not in html and "&lt;img&gt;" in html


def test_no_facts_no_caveat_no_fold():
    assert "<details" not in call("renderFinding", finding(facts=[], caveat=None, as_of=None))


def test_worth_rows_verdict_visible_reasons_folded():
    f = finding(id="worth", question="Co się opłaca?", answer="Nie: Grzanie pod panele.", level=None,
                facts=[], caveat=None, rows=[ROW, UNKNOWN_ROW], link="/szczegoly#pompa")
    html = call("renderFinding", f)
    top, proof = html.split("<details", 1)
    assert "Grzanie pod panele" in top and ">Nie</strong>" in top and "dość pewne" in top
    assert "Nie: Grzanie pod panele." not in html                    # lista zastępuje zdanie zbiorcze
    assert "Mało: najwyżej 3 kWh." in proof and "Górna granica." in proof
    assert 'href="/ingress/x/koszty"' in proof


def test_unknown_row_says_it_once():
    html = call("renderRow", UNKNOWN_ROW)
    assert "Nie wiadomo</strong>" in html and "w-level" not in html


def test_render_all_and_empty():
    html = call("render", {"findings": [finding(), finding(id="cost", question="Ile?")], "generated": "x"})
    assert html.count("<article") == 2
    assert "Brak wniosków" in call("render", {"findings": []})
