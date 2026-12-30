"""Wnioski dla domownika (`findings.build`): każdy w trzech stanach (dane, za mało danych, brak raportu) i przy awarii
źródła. Dane w całości zmyślone, źródła wstrzykiwane."""
import copy
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import analysis as an
from heiko_predictive_control import findings

NOW = datetime(2026, 1, 20, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw"))
IDS = ["decision", "comfort", "cost", "house", "pump", "worth", "model"]
ROW_IDS = ["cwu", "g13", "tail", "pv", "p0"]

REPORT = {
    "created": "2026-01-19T03:00+01:00",
    "room_names": {"sensor.a": "Pokój A"},
    "comfort": {"target": 21.0, "band_day": 1.0, "room_min": 19.0, "hours": 100, "min_rooms": ["sensor.a"],
                "rooms": {"sensor.a": {"mean": 20.4}}, "average": {"mean": 21.3}, "coldest": {"min": 19.2, "below_room_min_h": 0}},
    "balance": {"reliable": True, "tb_c": 12.5, "slope_kwh_k": 1.2, "w_per_k": 150.0, "days_heating": 40, "days_flat": 30},
    "rooms": {"sensor.a": {"night": {"median_k_h": -0.125}}, "sensor.b": {"night": {"median_k_h": 0.0}},
              "sensor.c": {"night": None}, "rank_cooling": ["sensor.a", "sensor.b"]},
    "cop_curve": {"regression": {"mean_cop": 3.4, "pct_per_out_c": 2.5}},
    "cycling": {"3": {"runs": 12, "median_min": 90.0, "short_share": 0.25}},
    "floor_fit": {"out_of_sample": {"h6": {"rmse": 0.2, "persist": 0.5}, "days": 20, "reliable": True}},
    "pv_shift": {"reliable": True, "days": 30, "heating_grid_kwh": 1000.0,
                 "surplus": {"kwh": 40.0, "pln": 11.0}, "cheap": {"kwh": 20.0, "pln": 4.0}},
}
SEASON = {
    "active": True, "from": "2025-10-15", "totals": {"total": {"kwh": 1234.0, "pln": 987.0}},
    "forecast": {"kwh_total": 2500.0, "pln_total": 2000.0}, "forecast_reason": None,
    "compare": {"kwh": 800.0, "prev_kwh": 700.0, "pct": 14.3, "pct_hdd": 5.0, "pct_model": 8.1, "pred_kwh": 740.0,
                "temp_c": 1.5, "prev_temp_c": 3.0},
    "savings": {"status": "ok", "reason": None, "by_mode": {
        "g13": {"days": 10, "verdict": "oszczędność", "kwh": 30.0, "pln": 21.0},
        "tail_cut": {"days": 8, "verdict": "strata", "kwh": -12.0, "pln": -9.0}}},
}
WEEK = {"week": {"cycles": 9, "workdays": 5, "peak_starts": 0, "peak_pln": 0.0}}
P0 = {"ended": "2026-01-10T00:00", "result": {
    "verdict": "5/5", "confidence": "wysoka", "extra_kwh_day": 0.5,
    "variants": {"1/6": {"days": 7, "outdoor_c": 2.0}, "5/5": {"days": 7, "outdoor_c": 2.0}}}}


def _arms(**values):
    """values: miara -> (A, B)."""
    return {arm: {"measures": {name: {"value": v[i]} for name, v in values.items()}} for i, arm in enumerate("AB")}


def build(**over):
    data = {"report": REPORT, "season": SEASON, "kpi": {"share": 0.2}, "cwu": WEEK, "tail": None, "p0": P0,
            "pending": [], "running": None, "plan": {"plan": None, "model": {"identified": True}}, **over}

    def source(key):
        def fn(*args):
            if isinstance(data[key], Exception):
                raise data[key]
            return copy.deepcopy(data[key])
        return fn

    def last_test(conn, kind):
        return source({"ogon_ab": "tail", "p0_ab": "p0"}[kind])()

    out = findings.build(None, {}, NOW, season_build=source("season"), load_report=source("report"),
                         recent_kpi=source("kpi"), cwu_build=source("cwu"), last_test=last_test,
                         pending=source("pending"), running_test=source("running"), plan=source("plan"),
                         report_error=data.get("report_error", lambda: None))
    by_id = {f["id"]: f for f in out["findings"]}
    by_id.update({r["id"]: r for r in by_id["worth"].get("rows", [])})
    return out, by_id


def fact(finding, label):
    return dict(finding["facts"])[label]


def test_shape_and_links():
    out, f = build()
    assert [x["id"] for x in out["findings"]] == IDS and out["generated"] == "2026-01-20T12:00+01:00"
    for x in out["findings"]:
        assert set(x) - {"rows"} == {"id", "question", "answer", "level", "facts", "caveat", "action", "link", "as_of"}
    assert [r["id"] for r in f["worth"]["rows"]] == ROW_IDS
    assert all(set(r) == {"id", "label", "verdict", "level", "answer", "caveat", "link"} for r in f["worth"]["rows"])
    assert [f[i]["link"] for i in IDS] == ["/advisor", "/szczegoly#dom", "/koszty", "/szczegoly#dom",
                                           "/szczegoly#pompa", "/szczegoly#pompa", "/szczegoly#model"]
    assert [f[i]["link"] for i in ROW_IDS] == ["/cwu", "/koszty", "/tests", "/szczegoly#pompa", "/tests"]
    assert f["worth"]["level"] is None and f["decision"]["level"] is None


# ── brak raportu ─────────────────────────────────────────────────────────

def test_without_report():
    _, f = build(report=None)
    for key in ("comfort", "house", "pump", "model", "pv"):
        assert f[key]["level"] == "unknown" and f[key]["answer"] == "Raport jeszcze nie policzony", key
    assert f["pv"]["verdict"] == "nie wiadomo"
    assert fact(f["decision"], "Raport") == "Raport jeszcze nie policzony" and f["decision"]["level"] is None
    assert f["cost"]["level"] == "measured" and f["cwu"]["verdict"] == "tak" and f["tail"]["verdict"] == "nie"
    assert f["p0"]["verdict"] == "nie wiadomo" and "nie dało się porównać" in f["p0"]["answer"]


# ── decision ─────────────────────────────────────────────────────────────

def test_decision_states():
    d = build()[1]["decision"]
    assert d["answer"] == "Nie, nic nie czeka." and d["action"] is None and d["link"] == "/advisor"
    d = build(pending=[{"id": 1}, {"id": 2}], running={"kind": "zapis"})[1]["decision"]
    assert d["answer"].startswith("Tak") and "2" in d["answer"] and d["link"] == "/advisor" and d["action"]
    d = build(running={"kind": "zapis", "def_json": json.dumps({"title": "Test X"})})[1]["decision"]
    assert "trwa test" in d["answer"] and d["link"] == "/tests"


@pytest.mark.parametrize("created, stale", [("2026-01-18T13:00+01:00", False), ("2026-01-17T11:00+01:00", True)])
def test_decision_old_report(created, stale):
    d = build(report={**REPORT, "created": created})[1]["decision"]
    assert ("Raport jest sprzed 3 dni" in d["answer"]) is stale


# ── comfort ──────────────────────────────────────────────────────────────

def test_comfort_with_data_and_too_cold():
    c = build()[1]["comfort"]
    assert c["level"] == "measured" and c["answer"].startswith("Tak") and "21,3°C" in c["answer"]
    assert "żaden z pilnowanych pokoi" in c["answer"]
    assert fact(c, "Najzimniejszy pokój") == "Pokój A, średnio 20,4°C" and fact(c, "Godziny poniżej 19,0°C") == "0 z 100"
    cold = copy.deepcopy(REPORT)
    cold["comfort"]["coldest"]["below_room_min_h"] = 7
    c = build(report=cold)[1]["comfort"]
    assert c["answer"].startswith("Nie zawsze") and "7 z 100 godz." in c["answer"] and c["level"] == "measured"


def test_comfort_without_enough_data():
    c = build(report={**REPORT, "comfort": None})[1]["comfort"]
    assert c["level"] == "unknown" and "brakuje" in c["answer"]


def _cold_report(**comfort):
    rep = copy.deepcopy(REPORT)
    rep["room_names"] = {"sensor.a": "Termometr biuro Temperature"}
    rep["comfort"].update(min_rooms=["sensor.a", "sensor.b"], rooms={"sensor.a": {"mean": 20.4, "below_h": 30},
                          "sensor.b": {"mean": 20.0, "below_h": 2},
                          "sensor.poza": {"mean": 10.0, "below_h": 90}}, **comfort)
    rep["comfort"]["coldest"]["below_room_min_h"] = 31
    return rep


def test_comfort_names_running_season_and_worst_room():
    c = build(report=_cold_report(season="2025/26", current=True, fallback=None))[1]["comfort"]
    assert "W tym sezonie (od 15.10)" in c["answer"] and "Najczęściej: biuro (30 godz.)" in c["answer"]
    assert "co najmniej w jednym z pilnowanych pokoi" in c["answer"] and "cała doba" in c["answer"]


@pytest.mark.parametrize("why,words", [("short", "Za mało danych z bieżącego sezonu"),
                                       ("fetch", "Nie udało się pobrać"), (None, "zimy 2025/26")])
def test_comfort_says_it_shows_the_past_winter(why, words):
    reason = an.fallback_reason({"comfort": {"fallback": why}})
    c = build(report=_cold_report(season="2025/26", current=False, fallback=why, why=reason))[1]["comfort"]
    assert "Zimą 2025/26" in c["answer"] and words in c["caveat"]


def test_comfort_old_cached_report_without_season_name():
    c = build()[1]["comfort"]
    assert "W ostatnim pełnym sezonie" in c["answer"] and "None" not in c["answer"] + c["caveat"]


# ── cost ─────────────────────────────────────────────────────────────────

def test_cost_main_number_is_model_percent_with_weather_facts():
    c = build()[1]["cost"]
    assert c["level"] == "measured" and "1234 kWh" in c["answer"]
    assert "Po uwzględnieniu pogody pompa zużywa o 8% więcej prądu niż rok wcześniej." in c["answer"]
    assert fact(c, "Rok do roku bez korekty") == "+14,3%"
    assert fact(c, "Średnio na dworze teraz") == "1,5°C" and fact(c, "Średnio na dworze rok temu") == "3,0°C"
    assert fact(c, "Z różnicy zużycia tłumaczy pogoda") == "+40 kWh z +100 kWh"
    assert "Przyczyna różnicy nie jest znana" in c["caveat"] and "bez korekty +14,3%, z korektą +8,1%" in c["caveat"]
    assert "szacunek" in c["caveat"]


def test_cost_falls_back_to_degree_days_percent():
    season_data = copy.deepcopy(SEASON)
    season_data["compare"].update(pct_model=None, pred_kwh=None)
    c = build(season=season_data)[1]["cost"]
    assert "o 5% więcej prądu" in c["answer"] and "Z różnicy zużycia tłumaczy pogoda" not in dict(c["facts"])


@pytest.mark.parametrize("pct, text", [(-7.6, "o 8% mniej prądu niż rok wcześniej"), (0.2, "tyle samo prądu co rok wcześniej")])
def test_cost_year_on_year_wording(pct, text):
    season_data = copy.deepcopy(SEASON)
    season_data["compare"]["pct_model"] = pct
    assert text in build(season=season_data)[1]["cost"]["answer"]


def test_cost_without_compare_says_what_is_missing():
    reason = "Statystyki są niedostępne."
    c = build(season={**SEASON, "compare": None, "forecast": None, "forecast_reason": reason})[1]["cost"]
    assert c["level"] == "measured" and c["caveat"].count(reason) == 1
    assert "Brakuje porównania z zeszłym rokiem: potrzeba co najmniej 14 dób z danymi w obu latach." in c["caveat"]


def test_cost_without_usage_and_outside_season():
    c = build(season={**SEASON, "totals": {"total": {"kwh": 0, "pln": 0}}})[1]["cost"]
    assert c["level"] == "unknown" and "Brakuje danych" in c["answer"]
    _, f = build(season={"active": False})
    assert f["cost"]["level"] == "unknown" and "Poza sezonem" in f["cost"]["answer"]
    assert f["tail"]["verdict"] == "nie wiadomo" and "Poza sezonem" in f["tail"]["answer"]
    assert f["g13"]["verdict"] == "nie wiadomo" and "Poza sezonem" in f["g13"]["caveat"]


# ── house, pump, model ───────────────────────────────────────────────────

def test_house_states():
    h = build()[1]["house"]
    assert h["level"] == "likely" and "12,5°C" in h["answer"] and "1,2 kWh" in h["answer"]
    assert fact(h, "Nocą stygnie: Pokój A") == "1°C w ok. 8 godz." and fact(h, "Nocą stygnie: b") == "nie stygnie"
    assert len(h["facts"]) == 3
    h = build(report={**REPORT, "balance": {**REPORT["balance"], "reliable": False}})[1]["house"]
    assert h["level"] == "unknown" and "potrzeba co najmniej 14" in h["answer"]
    h = build(report={**REPORT, "balance": None})[1]["house"]
    assert h["level"] == "unknown" and "Brakuje" in h["answer"]


def test_pump_states():
    p = build()[1]["pump"]
    assert p["level"] == "likely" and "3,4 kWh" in p["answer"]
    assert fact(p, "Sprawność na 1°C cieplej na dworze") == "+2,5%" and fact(p, "Krótkie cykle") == "25%"
    p = build(report={**REPORT, "cop_curve": {"regression": None}})[1]["pump"]
    assert p["level"] == "unknown" and "Brakuje" in p["answer"]


@pytest.mark.parametrize("h6, reliable, level", [
    ({"rmse": 0.2, "persist": 0.5}, True, "likely"), ({"rmse": 0.5, "persist": 0.5}, True, "unknown"),
    ({"rmse": 0.2, "persist": 0.5}, False, "unknown"), (None, True, "unknown")])
def test_model_levels(h6, reliable, level):
    report = {**REPORT, "floor_fit": {"out_of_sample": {"h6": h6, "days": 20, "reliable": reliable}}}
    assert build(report=report)[1]["model"]["level"] == level


def test_model_mentions_unmeasured_inertia():
    assert build()[1]["model"]["caveat"] is None
    assert "Bezwładność" in build(plan={"plan": None, "model": {"identified": False}})[1]["model"]["caveat"]


# ── co się opłaca ────────────────────────────────────────────────────────

def test_rows_with_data():
    _, f = build()
    assert (f["cwu"]["verdict"], f["cwu"]["level"]) == ("tak", "measured")
    assert (f["g13"]["verdict"], f["g13"]["level"]) == ("nie wiadomo", "unknown")
    assert (f["tail"]["verdict"], f["tail"]["level"]) == ("nie", "likely")
    assert (f["pv"]["verdict"], f["pv"]["level"]) == ("nie", "likely") and f["pv"]["answer"].startswith("Mało")
    assert (f["p0"]["verdict"], f["p0"]["level"]) == ("nie", "likely")
    assert "Tak: " in f["worth"]["answer"] and "Nie: " in f["worth"]["answer"]


def test_cwu_states():
    r = build(cwu={"week": {**WEEK["week"], "peak_starts": 2, "peak_pln": 1.5}})[1]["cwu"]
    assert (r["verdict"], r["level"]) == ("nie", "measured") and "2 z 9" in r["answer"]
    for missing in ({"cycles": 0}, {"workdays": 0}):
        r = build(cwu={"week": {**WEEK["week"], **missing}})[1]["cwu"]
        assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown")


def _with_modes(**by_mode):
    return {**SEASON, "savings": {"status": "ok", "reason": None, "by_mode": by_mode}}


def test_savings_rows_without_enough_data():
    short = {**SEASON, "savings": {"status": "za_malo_danych", "reason": "Za mało danych: 2 z 3.", "by_mode": {}}}
    _, f = build(season=short)
    assert (f["tail"]["verdict"], f["tail"]["level"], f["tail"]["answer"]) == ("nie wiadomo", "unknown", "Za mało danych: 2 z 3.")
    assert f["g13"]["caveat"] == "Za mało danych: 2 z 3." and "kWh" not in f["g13"]["answer"]


@pytest.mark.parametrize("by_mode, days", [({}, 0), ({"tail_cut": {"days": 2, "verdict": "za mało danych", "kwh": None}}, 2)])
def test_tail_without_comparison_does_not_claim_noise(by_mode, days):
    r = build(season=_with_modes(**by_mode))[1]["tail"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown")
    assert f"jest {days} — za mało do porównania" in r["answer"] and "wahania" not in r["answer"]


def test_tail_without_proof():
    r = build(season=_with_modes(tail_cut={"days": 9, "verdict": "brak dowodu", "kwh": 1.0, "pln": 1.0}))[1]["tail"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown") and "jest 9" in r["answer"] and "wahania" in r["answer"]


@pytest.mark.parametrize("verdict, kwh, text", [
    ("oszczędność", 30.0, "Zużycie prądu o ok. 30 kWh mniejsze w 10 dobach."),
    ("strata", -12.0, "Zużycie prądu o ok. 12 kWh większe w 10 dobach."),
    ("brak dowodu", 1.0, None), ("za mało danych", None, None)])
def test_g13_is_always_unknown_and_has_no_money(verdict, kwh, text):
    r = build(season=_with_modes(g13={"days": 10, "verdict": verdict, "kwh": kwh, "pln": 21.0}))[1]["g13"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown") and "zł " not in r["answer"] and "21" not in r["answer"]
    assert r["answer"].startswith("Ile to daje w złotówkach, nie wiadomo (rozliczenie nie liczy cen stref).")
    assert (text in r["answer"]) if text else "kWh" not in r["answer"]


def test_tail_conflicting_measures_are_unknown():
    test = {"ended": "x", "result": {"arms": _arms(kwh_hdd=(2.0, 2.4), floor_cost=(9.0, 7.0))}}
    r = build(tail=test)[1]["tail"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown") and "sprzeczne" in r["answer"]


@pytest.mark.parametrize("values", [{"kwh_hdd": (2.0, 2.4), "floor_cost": (7.0, 9.0)},
                                    {"kwh_hdd": (2.0, 2.4), "floor_cost": (9.0, 8.9)}])      # różnica poniżej progu
def test_tail_agreeing_measures_leave_savings_verdict(values):
    r = build(tail={"ended": "x", "result": {"arms": _arms(**values)}})[1]["tail"]
    assert (r["verdict"], r["level"]) == ("nie", "likely")


def test_failed_report_refresh_is_said_on_top():
    d = build(report_error=lambda: "boom")[1]["decision"]
    assert "nie udało" in d["answer"] and d["link"] == "/szczegoly#dane"
    assert fact(d, "Ostatnie liczenie raportu") == "nie udało się"


def test_unreadable_report_keeps_pending_proposals():
    d = build(report=RuntimeError("zepsuty"), pending=[{"id": 1}])[1]["decision"]
    assert d["answer"].startswith("Tak") and fact(d, "Raport") == "nie udało się odczytać"


def test_cost_warns_about_late_journals_and_source_failure():
    late = build(season={**SEASON, "data_from": "2025-12-01"})[1]["cost"]
    assert "od 01.12" in late["caveat"] and "zaniżone" in late["caveat"]
    down = build(season={**SEASON, "compare": None, "forecast": None, "forecast_reason": "Statystyki są niedostępne.",
                         "source_error": True})[1]["cost"]
    assert "Statystyki są niedostępne." in down["caveat"] and "potrzeba co najmniej" not in down["caveat"]


def test_p0_uses_weather_corrected_energy():
    report = {**REPORT, "balance": {**REPORT["balance"], "slope_kwh_k": 1.0}}
    test = _p0("5/5", 0.5)
    test["result"]["variants"] = {"1/6": {"days": 7, "outdoor_c": 4.0}, "5/5": {"days": 7, "outdoor_c": 3.0}}
    r = build(report=report, p0=test)[1]["p0"]
    assert r["verdict"] == "tak" and "0,50 kWh na dobę mniej" in r["answer"]


def test_pv_states():
    big = copy.deepcopy(REPORT)
    big["pv_shift"]["surplus"]["kwh"] = 200.0
    r = build(report=big)[1]["pv"]
    assert (r["verdict"], r["level"]) == ("tak", "likely")
    for pv in (None, {**REPORT["pv_shift"], "reliable": False}):
        r = build(report={**REPORT, "pv_shift": pv})[1]["pv"]
        assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown") and "Brakuje" in r["answer"]


def _p0(winner="5/5", extra=0.5, days=7):
    test = copy.deepcopy(P0)
    test["result"].update(verdict=winner, extra_kwh_day=extra)
    for variant in test["result"]["variants"].values():
        variant["days"] = days
    return test


@pytest.mark.parametrize("winner, extra, verdict, level, temps, power", [
    ("5/5", -0.3, "tak", "likely", "równiejsze", "0,30 kWh na dobę mniej"),
    ("5/5", 0.0, "tak", "likely", "równiejsze", "tyle samo"),
    ("5/5", 0.5, "nie", "likely", "równiejsze", "0,50 kWh na dobę więcej"),
    ("1/6", 0.5, "nie", "likely", "nie były wyraźnie lepsze", "0,50 kWh na dobę więcej"),
    ("1/6", 0.0, "nie", "likely", "nie były wyraźnie lepsze", "tyle samo"),
    ("1/6", -0.3, "nie wiadomo", "unknown", "nie były wyraźnie lepsze", "0,30 kWh na dobę mniej")])
def test_p0_verdict_needs_power_not_only_temperatures(winner, extra, verdict, level, temps, power):
    r = build(p0=_p0(winner, extra))[1]["p0"]
    assert (r["verdict"], r["level"]) == (verdict, level) and temps in r["answer"] and power in r["answer"]


@pytest.mark.parametrize("report, extra", [({**REPORT, "balance": None}, 0.5), (REPORT, None)])
def test_p0_without_weather_correction_or_power_difference(report, extra):
    r = build(report=report, p0=_p0(extra=extra))[1]["p0"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown")
    assert "równiejsze" in r["answer"] and "O prądzie nie wiadomo" in r["answer"]


def test_p0_short_test_is_unknown_despite_raw_high_confidence():
    r = build(p0=_p0(extra=-0.3, days=4))[1]["p0"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown")
    assert "równiejsze" in r["answer"] and "0,30 kWh" in r["answer"] and "Pewność testu jest niska" in r["answer"]


def test_p0_missing_test():
    r = build(p0=None)[1]["p0"]
    assert (r["verdict"], r["level"]) == ("nie wiadomo", "unknown") and "Brakuje" in r["answer"]


# ── awarie źródeł ────────────────────────────────────────────────────────

@pytest.mark.parametrize("source, broken", [
    ("report", {"comfort", "house", "pump", "model", "pv"}), ("season", {"cost", "g13", "tail"}),
    ("kpi", set()), ("cwu", {"cwu"}), ("tail", {"tail"}), ("p0", {"p0"}), ("pending", {"decision"}),
    ("running", {"decision"}), ("plan", {"model"})])
def test_one_broken_source_breaks_only_its_findings(source, broken, caplog):
    _, f = build(**{source: RuntimeError("x")})
    got = {k for k, v in f.items() if v["answer"] == "Nie udało się odczytać danych."}
    assert got == broken and all(f[k]["level"] == "unknown" for k in broken)
    assert any(r.exc_info for r in caplog.records)
    if source == "kpi":
        assert fact(f["cost"], "Prąd w szczycie popołudniowym (7 dni)") == "nie udało się odczytać"


def test_unexpected_shape_breaks_only_that_finding():
    _, f = build(report={**REPORT, "comfort": {"target": 21.0}})
    assert f["comfort"]["level"] == "unknown" and f["house"]["level"] == "likely"


def test_default_sources_on_empty_database(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    out = findings.build(conn, {"timezone": "Europe/Warsaw"}, NOW)
    assert [f["id"] for f in out["findings"]] == IDS
    assert not any(f["answer"] == "Nie udało się odczytać danych."
                   for f in [*out["findings"], *out["findings"][5]["rows"]])
