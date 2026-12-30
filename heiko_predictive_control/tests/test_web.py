"""Render pulpitu i /api/live z fałszywym stanem HA — bez sieci, na przykładowym domu."""
from pathlib import Path
import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from heiko_predictive_control import catalog
from heiko_predictive_control import cop_trend, findings, forecast_view
from heiko_predictive_control.main import _options_from_env
from heiko_predictive_control import db as dbm
from heiko_predictive_control import web
from heiko_predictive_control.layout import EXAMPLE_PATH, parse
from heiko_predictive_control.live import collect, ctrl_summary, fmt_temp
from heiko_predictive_control.web import create_app

HOUSE = parse(json.loads(EXAMPLE_PATH.read_text()), "example")

ZONE = ["sensor.salon_temperature", "sensor.kuchnia_temperature", "sensor.sypialnia_temperature",
        "sensor.pokoj_1_temperature", "sensor.pokoj_2_temperature"]
SETTINGS = {
    "day_zone_temp_entities": ",".join(ZONE),
    "attic_temp_entity": "sensor.poddasze_temperature",
    "attic_door_entity": "binary_sensor.drzwi",
    "heiko_setpoint_entity": "number.setpoint",
    "heiko_curve_switch_entity": "switch.curve",
    "outdoor_temp_entity": "sensor.outdoor",
    "heiko_enabled": False, "attic_enabled": False,
    "attic_active_profile": "komfort",
    "attic_comfort_target_c": 22.0, "attic_economy_target_c": 20.5,
    "attic_work_start_hour": 8, "attic_work_end_hour": 16,
}

STATES = {r.entity: {"state": "21.5"} for r in HOUSE.rooms if r.entity}
STATES.update({
    "sensor.salon_temperature": {"state": "24.2"},
    "sensor.lazienka_temperature": {"state": "unavailable"},
    "climate.salon": {"state": "heat", "attributes": {"current_temperature": 23, "temperature": 24}},
    "climate.poddasze": {"state": "off", "attributes": {"current_temperature": 24.1, "temperature": 24}},
    "sensor.heiko_heat_pump_working_mode_2": {"state": "Standby"},
    "number.setpoint": {"state": "20"},
    "switch.curve": {"state": "off"},
    "sensor.outdoor": {"state": "13.3"},
    "binary_sensor.drzwi": {"state": "on"},
})


def get_state(entity):
    return STATES.get(entity)


def get_numeric(entity):
    data = STATES.get(entity)
    try:
        return float(data["state"]) if data else None
    except (TypeError, ValueError):
        return None


def test_collect_values():
    live = collect(SETTINGS, get_state, get_numeric, HOUSE)
    assert live["rooms"]["salon"]["text"] == "24,2°C"
    assert live["rooms"]["salon"]["cls"] == "t-warm"
    assert live["rooms"]["salon"]["zone"] is True
    assert live["rooms"]["lazienka"]["text"] == "—"       # czujnik niedostępny
    assert live["rooms"]["lazienka"]["zone"] is False
    assert live["rooms"]["poddasze"]["zone"] is False
    assert live["equipment"]["ac_salon"] == {"state": "grzanie", "on": True,
                                             "current": "23,0°C", "target": "24,0°C"}
    assert live["equipment"]["ac_poddasze"]["on"] is False
    assert live["equipment"]["pump"] == {"state": "czuwanie", "on": False}
    assert live["heiko"]["mode"] == "czuwanie"
    # collect nie czyta encji taryfy — kafel dopełnia `web.live_data` z harmonogramu pv_roi
    assert live["tariff"] == {"peak": None, "label": "brak danych taryfy", "price": "—", "note": ""}
    assert live["heiko"]["curve"] == "wyłączona"
    assert live["attic"]["door"] == "otwarte"
    # średnia tylko z pokoi stref dziennych: 24.2 + 4×21.5
    assert live["heiko"]["avg"] == fmt_temp((24.2 + 4 * 21.5) / 5)


def test_attic_temp_override_from_settings():
    settings = {**SETTINGS, "attic_temp_entity": "sensor.inny"}
    STATES["sensor.inny"] = {"state": "19.0"}
    try:
        assert collect(settings, get_state, get_numeric, HOUSE)["rooms"]["poddasze"]["text"] == "19,0°C"
    finally:
        del STATES["sensor.inny"]


def seed_hour(conn, dt, is_peak=True, gross=1.2304, zone=None, fetched_at=None):
    conn.execute("INSERT OR REPLACE INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                 "VALUES (?, 'G12w', ?, ?, 'expensive', ?, 'invoice', ?)",
                 (dt.strftime("%Y-%m-%dT%H"), zone, int(is_peak), gross,
                  (fetched_at or datetime.now()).isoformat(timespec="seconds")))
    conn.commit()


@pytest.fixture
def client(tmp_path):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    seed_hour(conn, web._local_now(SETTINGS))                      # bieżąca godzina: szczyt 1,2304 zł
    conn.close()
    app = create_app(db_path, lambda: dict(SETTINGS), lambda k, v: None,
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE)
    return app.test_client()


def test_dashboard_renders_model_with_all_hotspots(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '<svg class="house"' in html
    for room in HOUSE.rooms:
        if room.entity:
            assert f'data-card="{room.card_key}"' in html, room.key
    for eq in HOUSE.equipment:
        assert f'data-on="{eq.key}"' in html
    for card in ("loop_heiko", "loop_attic", "ac_salon", "room-salon"):
        assert f'<section class="detail" data-card="{card}"' in html
    assert "Szczyt" in html and "1,23 PLN/kWh" in html and "24,2°C" in html
    assert 'class="temp-pill' in html                     # plakietki odnośników pokoi
    assert "Tu stoi jednostka wewnętrzna pompy ciepła." in html   # notatka pokoju z układu
    assert 'class="notice"' not in html                    # brak ostrzeżeń układu
    assert resp.headers["Cache-Control"] == "no-store"


def test_dashboard_shows_layout_warning(tmp_path):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    app = create_app(db_path, lambda: dict(SETTINGS), lambda k, v: None,
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE,
                     house_warnings=["Brak pliku układu domu /x — pokazuję przykładowy dom."])
    html = app.test_client().get("/").get_data(as_text=True)
    assert 'class="notice"' in html and "Brak pliku układu domu" in html


def test_api_latest_is_gone(client):
    assert client.get("/api/latest").status_code == 404


def test_api_live(client):
    resp = client.get("/api/live")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["rooms"]["sypialnia"]["text"] == "21,5°C"
    assert data["tariff"] == {"peak": True, "label": "Szczyt", "price": "1,23 PLN/kWh", "note": ""}
    assert data["tariff_source"] == "feed" and data["tariff_status"]["stale_since"] is None


def _live_tariff(tmp_path, settings=SETTINGS, seed=None):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    if seed:
        seed(conn)
    conn.close()
    app = create_app(db_path, lambda: dict(settings), lambda k, v: None,
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE)
    return app.test_client()


def test_api_live_stale_feed_still_shows_hour_with_note(tmp_path):
    old = datetime.now() - timedelta(hours=5)
    c = _live_tariff(tmp_path, seed=lambda conn: seed_hour(conn, web._local_now(SETTINGS), False, 0.6306, fetched_at=old))
    data = c.get("/api/live").get_json()
    assert data["tariff"]["label"] == "Poza szczytem" and data["tariff"]["price"] == "0,63 PLN/kWh"
    assert data["tariff"]["note"] == "nieaktualne od " + old.strftime("%H:%M %d.%m")
    assert data["tariff_source"] == "stale" and data["tariff_status"]["stale_since"].startswith(old.strftime("%Y-%m-%dT%H:%M"))
    html = c.get("/").get_data(as_text=True)
    assert "taryfa: dane nieaktualne od " + old.strftime("%H:%M %d.%m") in html


def test_api_live_without_tariff_row_says_no_data(tmp_path):
    c = _live_tariff(tmp_path)
    data = c.get("/api/live").get_json()
    assert data["tariff"] == {"peak": None, "label": "brak danych taryfy", "price": "—", "note": ""}
    assert data["tariff_source"] == "none"
    assert "taryfa: brak danych z pv_roi" in c.get("/").get_data(as_text=True)


def test_api_live_hour_without_row_while_feed_is_fresh_says_no_data(tmp_path):
    other = web._local_now(SETTINGS) + timedelta(hours=40)           # świeży feed, ale nie na bieżącą godzinę
    c = _live_tariff(tmp_path, seed=lambda conn: seed_hour(conn, other))
    data = c.get("/api/live").get_json()
    assert data["tariff"]["label"] == "brak danych taryfy" and data["tariff"]["price"] == "—"
    assert data["tariff_source"] == "feed"


def test_api_live_uses_timezone_from_settings(tmp_path):
    """Wiersz tylko dla godziny w Europe/Warsaw: strefa UTC (inna godzina lokalna) go nie widzi."""
    seed = lambda conn: seed_hour(conn, web._local_now({"timezone": "Europe/Warsaw"}))
    warsaw = _live_tariff(tmp_path, {**SETTINGS, "timezone": "Europe/Warsaw"}, seed).get("/api/live").get_json()
    assert warsaw["tariff"]["label"] == "Szczyt"
    utc_dir = tmp_path / "utc"
    utc_dir.mkdir()
    utc = _live_tariff(utc_dir, {**SETTINGS, "timezone": "UTC"}, seed).get("/api/live").get_json()
    assert utc["tariff"]["label"] == "brak danych taryfy"


def test_local_now_follows_timezone_setting():
    warsaw, utc = web._local_now({"timezone": "Europe/Warsaw"}), web._local_now({"timezone": "UTC"})
    assert warsaw.tzinfo is None and utc.tzinfo is None
    assert 3500 < (warsaw - utc).total_seconds() < 7300               # +1 h zimą, +2 h latem


def test_ctrl_summary_formats_controller_state():
    out = ctrl_summary(
        {"phase": "dogrzewanie", "planned_start": "2026-01-12T06:10:00",
         "ac_cmd_setpoint": 25.5, "window_open": 0},
        {"owned": True, "offset_c": 1.5}, {"pln": 1.234, "kwh": 2.5})
    assert out == {"phase": "dogrzewanie", "owned": "tak", "offset": "+1,5°C",
                   "planned_start": "06:10", "last_setpoint": "25,5°C",
                   "window": "zamknięte", "presence": "—", "today": "1,23 PLN · 2,50 kWh"}


def test_ctrl_summary_empty_is_dashes():
    out = ctrl_summary(None, None, None)
    assert out["phase"] == "—" and out["owned"] == "nie" and out["planned_start"] == "—"
    assert out["today"] == "—" and out["window"] == "—"


def test_dashboard_and_api_show_attic_controller_from_db(tmp_path):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    dbm.insert_cycle(conn, {
        "ts": "2026-01-12T06:15:00", "loop": "attic", "active_profile": "komfort",
        "write_enabled": 1, "phase": "pauza_okno", "planned_start": "2026-01-12T06:10:00",
        "ac_cmd_setpoint": 25.5, "window_open": 1, "attic_energy_kwh": 0.0, "attic_cost_pln": 0.0})
    conn.close()
    settings = {**SETTINGS, "attic_ctrl_state": {"owned": True, "offset_c": 2.0}}
    app = create_app(db_path, lambda: dict(settings), lambda k, v: None,
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE)
    api = app.test_client().get("/api/live").get_json()["attic"]
    assert api["phase"] == "pauza — otwarte okno" and api["owned"] == "tak"
    assert api["offset"] == "+2,0°C" and api["window"] == "otwarte"
    html = app.test_client().get("/").get_data(as_text=True)
    assert 'data-live="attic.phase">pauza — otwarte okno<' in html


def test_attic_offset_shows_default_when_state_never_persisted(client):
    # dry-run nie utrwala stanu sterowania; pulpit ma pokazać domyślny offset jak MQTT
    assert client.get("/api/live").get_json()["attic"]["offset"] == "+1,5°C"


def test_ctrl_summary_labels_paused_phase():
    assert ctrl_summary({"phase": "wstrzymane"}, None, None)["phase"] == "wstrzymane (urlop / pauza)"


def test_ctrl_summary_presence_text():
    assert ctrl_summary({"presence": 1, "vacant_min": 0.0}, None, None)["presence"] == "jest"
    assert ctrl_summary({"presence": 0, "vacant_min": 47.6}, None, None)["presence"] == "brak od 48 min"
    assert ctrl_summary({"presence": 0, "vacant_min": 95.0}, None, None)["presence"] == "brak od 1 h 35 min"
    assert ctrl_summary({"presence": None}, None, None)["presence"] == "—"
    assert ctrl_summary({"phase": "pusto"}, None, None)["phase"] == "pusto — nikogo na poddaszu"


def _app_with_db(tmp_path, settings, rows=()):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    for row in rows:
        dbm.insert_cycle(conn, row)
    conn.close()
    return create_app(db_path, lambda: dict(settings), lambda k, v: None,
                      get_state=get_state, get_numeric=get_numeric, house=HOUSE,
                      get_states=lambda: [{"entity_id": e, "state": d["state"]} for e, d in STATES.items()])


def test_api_plan_without_data_returns_default_model(tmp_path):
    data = _app_with_db(tmp_path, SETTINGS).test_client().get("/api/plan").get_json()
    assert data["plan"] is None and data["live_rmse_c"] is None and data["live_samples"] == 0
    assert data["model"]["source"] == "domyślny" and data["bootstrap"] is None


def test_api_plan_reports_live_model_error_and_stored_plan(tmp_path):
    rows = [{"ts": f"2026-01-12T06:{15 * i:02d}:00", "loop": "heiko", "active_profile": "ekonomia",
             "write_enabled": 0, "model_err_c": err} for i, err in enumerate([0.1, -0.1, 0.2])]
    settings = {**SETTINGS, "heiko_plan": {"horizon_h": 36, "hours": [], "blocks": []},
                "floor_model_state": {"tau_h": 6.0, "g": 0.2, "c": 0.05, "e": 0.7, "source": "faza cienia"},
                "floor_bootstrap": {"ok": True, "reason": "ok"}}
    data = _app_with_db(tmp_path, settings, rows).test_client().get("/api/plan").get_json()
    assert data["plan"]["horizon_h"] == 36 and data["model"]["tau_h"] == 6.0
    assert data["live_samples"] == 3 and data["live_rmse_c"] == pytest.approx(0.1414, abs=1e-3)
    assert data["bootstrap"]["ok"] is True


LEGACY = {"heiko_active_profile": "komfort", "heiko_economy_band_day_c": 1.5, "heiko_economy_band_night_c": 2.0}
OLD_PLAN = {"generated": "2026-01-12T06:00:00", "horizon_h": 36, "fuse_active": True, "min_room_c": 18.0,
            "min_room_name": "Pokój 1", "summary": {"komfort": {"saving_pln": 1.0, "saving_shift_pln": 0.5}},
            "blocks": [{"komfort_c": 25.0}], "hours": [{"komfort_temp": 20.0}], "uniform_shift": None}


def test_legacy_profile_settings_and_old_plan_do_not_break_pages_or_saving(tmp_path):
    client = _app_with_db(tmp_path, {**SETTINGS, **LEGACY, "heiko_plan": OLD_PLAN}).test_client()
    assert client.get("/").status_code == 200
    html = client.get("/options").get_data(as_text=True)
    assert client.get("/api/plan").get_json()["plan"]["fuse_active"] is True
    assert client.post("/api/settings", json={"heiko_room_target_c": 20.6, **LEGACY}).status_code == 200
    assert not any(name in html for name in LEGACY)


def test_dashboard_shows_running_write_test_and_pending_proposals(tmp_path):
    app = _app_with_db(tmp_path, SETTINGS)
    db_path = str(tmp_path / "t.db")
    schedule = [{"at": "2026-11-03T10:00:00", "value": 1.0}, {"at": "2026-11-03T10:10:00", "value": 0.0}]
    conn = dbm.get_conn(db_path)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, step, baseline) "
                 "VALUES ('zapis', 'w_toku', '2026-11-03T09:55:00', ?, 0, 0)", (json.dumps(schedule),))
    conn.commit()
    conn.close()
    _insert_alert(db_path)
    html = app.test_client().get("/").get_data(as_text=True)
    assert "Test zapisu (poza sezonem)" in html
    assert "następny krok 10:00 → 1" in html
    assert "propozycje Doradcy: 1" in html


def test_dashboard_survives_unreadable_test_schedule(tmp_path):
    app = _app_with_db(tmp_path, SETTINGS)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    conn.execute("INSERT INTO tests (kind, status, started, schedule, step, baseline) "
                 "VALUES ('zapis', 'w_toku', '2026-11-03T09:55:00', 'nie-json', 0, 0)")
    conn.commit()
    conn.close()
    resp = app.test_client().get("/")
    assert resp.status_code == 200
    assert "Test zapisu (poza sezonem)" in resp.get_data(as_text=True)


def test_dashboard_heiko_card_has_model_and_kpi_without_plan(tmp_path):
    html = _app_with_db(tmp_path, SETTINGS).test_client().get("/").get_data(as_text=True)
    for element_id in ("heiko-kpi", "hp-fuse", "hp-nodata"):
        assert f'id="{element_id}"' in html
    assert 'id="heiko-model"' not in html and "Model podłogówki" not in html    # przeniesione do Szczegółów
    for element_id in ("heiko-chart", "heiko-savings", "heiko-blocks"):
        assert f'id="{element_id}"' not in html
    assert "data-heiko-profile" not in html and "Plan poniżej" not in html
    assert "Add-on zmienia nastawy pompy" in html
    assert "steruje" not in html.split('data-card="loop_heiko"')[1].split("</section>")[0].replace("Grzaniem steruje pompa", "")


def test_api_plan_returns_kpi_with_baseline(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    now = datetime.now().replace(minute=30, second=0, microsecond=0)
    monkeypatch.setattr(web, "_local_now", lambda settings: now)       # jeden zamrożony czas dla całego żądania
    rows = [{"ts": now.isoformat(), "loop": "heiko", "active_profile": "ekonomia", "write_enabled": 0,
             "energy_kwh": 3.0, "tariff_peak": 1, "outdoor_temp_c": 2.0},
            {"ts": now.isoformat(), "loop": "heiko", "active_profile": "ekonomia", "write_enabled": 0,
             "energy_kwh": 7.0, "tariff_peak": 0, "outdoor_temp_c": 2.0}]
    baseline = {"overall": 0.5, "hours": 4000, "kwh": 1800.0, "at": "2026-09-26T06:00",
                "by_class": {"3": {"share": 0.5, "hours": 500, "kwh": 200.0}}}
    rows[1]["ts"] = (now - timedelta(hours=2)).isoformat()
    app = _app_with_db(tmp_path, {**SETTINGS, "peak_baseline": baseline}, rows)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    for t, zone, gross in ((now, "evening_peak", 1.4961), (now - timedelta(hours=2), "other", 0.6257)):
        conn.execute("INSERT OR REPLACE INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                     "VALUES (?, 'G13', ?, 1, 'mid', ?, 'document', 'x')", (t.strftime("%Y-%m-%dT%H"), zone, gross))
    conn.commit()
    conn.close()
    data = app.test_client().get("/api/plan").get_json()
    assert data["peak_price"] == 1.5
    assert data["kpi"]["share"] == pytest.approx(0.3) and data["kpi"]["delta_pp"] == pytest.approx(-20.0)
    assert data["kpi_baseline"]["overall"] == 0.5 and data["kpi_baseline"]["hours"] == 4000


def test_api_plan_kpi_is_none_without_baseline_or_energy(tmp_path):
    data = _app_with_db(tmp_path, SETTINGS).test_client().get("/api/plan").get_json()
    assert data["kpi"] is None and data["kpi_baseline"] is None


def test_live_shows_pump_water_target_and_reduced_state(tmp_path):
    from heiko_predictive_control.live import reduced_label
    assert reduced_label(1, 1) == "aktywna" and reduced_label(0, 1) == "nieaktywna"
    assert reduced_label(None, 0).startswith("nieznany") and reduced_label(None, None) == "—"
    STATES["sensor.heiko_heat_pump_water_temperature_setpoint"] = {"state": "22.5"}
    row = {"ts": "2026-01-12T06:15:00", "loop": "heiko", "active_profile": "ekonomia",
           "write_enabled": 0, "reduced_active": 1, "curve_on": 1}
    live_data = _app_with_db(tmp_path, SETTINGS, [row]).test_client().get("/api/live").get_json()
    assert live_data["heiko"]["setpoint"] == "22,5°C" and live_data["heiko"]["reduced"] == "aktywna"
    STATES.pop("sensor.heiko_heat_pump_water_temperature_setpoint")


def test_live_hides_dhw_target_and_labels_hot_water_mode(tmp_path):
    STATES["sensor.heiko_heat_pump_water_temperature_setpoint"] = {"state": "48.0"}
    old = STATES["sensor.heiko_heat_pump_working_mode_2"]
    STATES["sensor.heiko_heat_pump_working_mode_2"] = {"state": "Sanitary Hot Water"}
    try:
        heiko = _app_with_db(tmp_path, SETTINGS).test_client().get("/api/live").get_json()["heiko"]
    finally:
        STATES["sensor.heiko_heat_pump_working_mode_2"] = old
        STATES.pop("sensor.heiko_heat_pump_water_temperature_setpoint")
    assert heiko["mode"] == "CWU" and heiko["setpoint"] == "— (CWU)"


# ── Doradca D1: raport / katalog / dziennik zmian (tylko odczyt) ───────────────────────────────

def _advisor_client(tmp_path, settings=None, states=None, compute=None):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    app = create_app(db_path, lambda: {**SETTINGS, **(settings or {})}, lambda k, v: None,
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE,
                     get_states=lambda: states if states is not None else [],
                     compute_report=compute or (lambda conn, settings, now: {"created": "2026-09-26T12:00", "window": {}}))
    return app.test_client(), db_path


SECTION_IDS = {                                   # sekcja /szczegoly → id, które muszą przetrwać przenosiny
    "dom": "take-comfort chart-comfort take-energy chart-energy report-comfort report-peak-note chart-peak report-peak-class "
           "report-energy an-balance an-rooms",
    "pompa": "chart-hours report-hours t-cop chart-cop report-cop an-cop an-cond an-freq an-trend an-cycling an-pv report-p0",
    "poddasze": "take-attic chart-attic attic-runs-tiles attic-runs",
    "model": "an-floor take-model chart-model term-model chart-plan term-curve replay-refresh replay-meta replay-summary "
             "replay-class replay-samples heiko-model",
    "dane": "report-meta report-refresh report-ideas an-gaps report-own changes-summary changes-list catalog heiko-history "
            "attic-history",
}
MAIN_TABS = [("", "Pulpit"), ("wnioski", "Wnioski"), ("advisor", "Doradca i testy"), ("koszty", "Koszty"),
             ("szczegoly", "Szczegóły"), ("options", "Opcje")]


def test_nav_has_six_tabs(tmp_path):
    client, _ = _advisor_client(tmp_path)
    html = client.get("/koszty").get_data(as_text=True)
    nav = html.split('<div class="nav-links">')[1].split("</div>")[0]
    assert re.findall(r'<a href="/([^"]*)"[^>]*>([^<]+)</a>', nav) == MAIN_TABS


@pytest.mark.parametrize("path,tab,current", [("/advisor", "advisor", "/advisor"), ("/tests", "advisor", "/tests"),
                                              ("/szczegoly", "szczegoly", "#dom"), ("/cwu", "szczegoly", "/cwu"),
                                              ("/ogrzewanie", "szczegoly", "/ogrzewanie")])
def test_subpages_mark_main_tab_and_submenu(tmp_path, path, tab, current):
    client, _ = _advisor_client(tmp_path)
    html = client.get(path, headers={"X-Ingress-Path": "/ingress/x"}).get_data(as_text=True)
    assert f'href="/ingress/x/{tab}" class="active"' in html
    sub = html.split('<nav class="subnav"')[1].split("</nav>")[0]
    href = current if current.startswith("#") else f"/ingress/x{current}"
    assert re.findall(r'<a href="([^"]*)"[^>]*aria-current="page"', sub) == [href]


def test_submenu_entries(tmp_path):
    client, _ = _advisor_client(tmp_path)
    labels = lambda path: re.findall(r">([^<>]+)</a>", client.get(path).get_data(as_text=True)
                                     .split('<nav class="subnav"')[1].split("</nav>")[0])
    assert labels("/advisor") == ["Doradca", "Testy"]
    assert labels("/cwu") == ["Dom", "Pompa", "Ciepła woda", "Przebiegi grzania", "Poddasze", "Model", "Dane i dziennik"]
    assert 'href="/szczegoly#pompa"' in client.get("/cwu").get_data(as_text=True)
    assert 'class="subnav"' not in client.get("/koszty").get_data(as_text=True)


def test_szczegoly_has_every_moved_id_once_in_its_section(tmp_path):
    client, _ = _advisor_client(tmp_path)
    html = client.get("/szczegoly").get_data(as_text=True)
    parts = re.split(r'<div class="subpane" id="(\w+)" data-pane="\1"', html)
    panes = dict(zip(parts[1::2], parts[2::2]))
    assert list(panes) == list(SECTION_IDS)
    for section, ids in SECTION_IDS.items():
        for element_id in ids.split():
            assert html.count(f'id="{element_id}"') == 1, element_id
            assert f'id="{element_id}"' in panes[section], element_id
    for script in ("szczegoly.js", "statistics.js", "analizy.js", "report.js"):
        assert f"static/{script}?v=" in html


@pytest.mark.parametrize("path,section", [("/statistics", ""), ("/report", ""), ("/analizy", "#pompa")])
def test_old_addresses_redirect_under_ingress(tmp_path, path, section):
    client, _ = _advisor_client(tmp_path)
    resp = client.get(path, headers={"X-Ingress-Path": "/ingress/x"})
    assert resp.status_code == 302 and resp.headers["Location"] == f"/ingress/x/szczegoly{section}"


def test_every_findings_link_hits_a_page_and_section(tmp_path):
    client, _ = _advisor_client(tmp_path)
    links = [link for _, link in [*findings.QUESTIONS.values(), *findings.ROWS.values()]]
    for link in links:
        path, _, section = link.partition("#")
        resp = client.get(path)
        assert resp.status_code == 200, link
        if section:
            assert f'id="{section}"' in resp.get_data(as_text=True), link


def test_koszty_page_and_nav(tmp_path):
    client, _ = _advisor_client(tmp_path)
    resp = client.get("/koszty")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert 'href="/koszty" class="active"' in html
    assert all(i in html for i in ("k-presets", "k-from", "k-to", "k-group", "k-kpi", "k-chart", "k-zones", "static/koszty.js"))


def test_wnioski_page_and_nav(tmp_path):
    client, _ = _advisor_client(tmp_path)
    resp = client.get("/wnioski", headers={"X-Ingress-Path": "/ingress/x"})
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    assert 'href="/ingress/x/wnioski" class="active"' in html
    assert 'id="w-list"' in html and "/ingress/x/static/wnioski.js?v=" in html


def test_cwu_page_and_nav(tmp_path):
    client, _ = _advisor_client(tmp_path)
    resp = client.get("/cwu")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert 'href="/cwu"' in html
    ids = ["cwu-tiles", "chart-runs-hour", "chart-duration", "chart-ah-value", "ah-verdict", "cwu-suggestions",
           "dhw-cycles", "dhw-pick", "dhw-trace", "dhw-trace-note", "dhw-model", "dhw-model-chart", "dhw-ah-effect", "dhw-groups",
           "an-dhw"]
    assert all(f'id="{i}"' in html for i in ids)
    assert "cwu.js" in html and "static/analizy.js?v=" in html


def test_dhw_cycles_api_returns_24_hour_levels(tmp_path):
    client, _ = _advisor_client(tmp_path)
    levels = client.get("/api/dhw_cycles").get_json()["hour_levels"]
    assert [h["hour"] for h in levels] == list(range(24))


def test_attic_runs_api_returns_runs(tmp_path):
    client, db_path = _advisor_client(tmp_path)
    assert client.get("/api/attic_runs").get_json() == {"runs": []}
    st = (datetime.now(timezone.utc) - timedelta(hours=3)).replace(microsecond=0)
    row = {"v": 1, "start": st.isoformat(), "end": (st + timedelta(minutes=30)).isoformat(), "duration_min": 30.0,
           "energy_kwh": 0.6, "cost_pln": 0.4, "complete": True}
    conn = dbm.get_conn(db_path)
    conn.execute("INSERT INTO attic_runs (start, end, data) VALUES (?, ?, ?)", (row["start"], row["end"], json.dumps(row)))
    conn.commit()
    conn.close()
    data = client.get("/api/attic_runs?days=5").get_json()
    assert data["runs"][0]["energy_kwh"] == 0.6


def test_heating_runs_api_returns_runs_and_page_renders(tmp_path):
    client, db_path = _advisor_client(tmp_path)
    assert client.get("/api/heating_runs").get_json() == {"runs": []}
    st = (datetime.now(timezone.utc) - timedelta(hours=3)).replace(microsecond=0)
    conn = dbm.get_conn(db_path)
    for t, kwh in ((st, 1.2), (st - timedelta(days=40), 9.9)):
        row = {"start": t.isoformat(), "end": (t + timedelta(minutes=30)).isoformat(), "energy_kwh": kwh, "complete": True}
        conn.execute("INSERT INTO heating_runs (start, end, data) VALUES (?, ?, ?)", (row["start"], row["end"], json.dumps(row)))
    conn.commit()
    conn.close()
    assert [r["energy_kwh"] for r in client.get("/api/heating_runs?days=5").get_json()["runs"]] == [1.2]
    assert len(client.get("/api/heating_runs?days=60").get_json()["runs"]) == 2
    page = client.get("/ogrzewanie")
    assert page.status_code == 200 and b"ogrzewanie.js" in page.data
    assert b'id="day-tile"' in client.get("/").data


def test_catalog_api_marks_automation_managed(tmp_path):
    states = [{"entity_id": "number.heiko_heat_pump_dhw_setpoint", "state": "48", "last_changed": "2026-09-26T10:00:00+00:00"}]
    client, _ = _advisor_client(tmp_path, {"advisor_managed_keys": "dhw_setpoint, backup_heater"}, states)
    data = client.get("/api/catalog").get_json()
    row = next(p for p in data["params"] if p["key"] == "dhw_setpoint")
    assert row["state"] == "48" and row["managed_by_automation"] is True and row["cls"] == "A"
    assert row["class_a_range"] == [45, 55] and row["max_step"] == 2
    assert next(p for p in data["params"] if p["key"] == "curve_shift")["state"] is None       # brak encji w HA
    assert data["found"] == 1 and data["total"] > 20


def test_changes_api_shape_and_dashboard_counter(tmp_path):
    client, db_path = _advisor_client(tmp_path)
    conn = dbm.get_conn(db_path)
    conn.execute("INSERT INTO param_changes (ts, key, entity_id, old, new, source) "
                 "VALUES ('2026-09-01T10:00:00+00:00', 'dhw_setpoint', 'e', '48', '58', 'automatyzacja/skrypt')")
    conn.commit()
    conn.close()
    data = client.get("/api/changes").get_json()
    assert data["changes"][0]["key"] == "dhw_setpoint" and data["summary"]["total"] == 1
    assert data["changes"][0]["label"] == catalog.BY_KEY["dhw_setpoint"].label
    assert data["telemetry"]["rows"] == 0 and data["telemetry"]["db_warn"] is False
    html = client.get("/").get_data(as_text=True)
    assert "Zmiany nastaw pompy" not in html and "Szac. oszczędność" not in html and "cost-savings" not in html
    assert "niczego do niej nie zapisuje" not in html
    assert "Zapisy do pompy" in html and "brak" in html


def test_report_api_refresh_runs_in_background_and_caches(tmp_path):
    import time
    client, _ = _advisor_client(tmp_path)
    first = client.get("/api/report").get_json()
    assert first["report"] is None and first["running"] is False
    client.get("/api/report?refresh=1")
    for _ in range(50):
        data = client.get("/api/report").get_json()
        if data["report"] and not data["running"]:
            break
        time.sleep(0.1)
    assert data["report"]["created"] == "2026-09-26T12:00" and data["error"] is None


def test_report_api_reports_failure_without_crashing(tmp_path):
    import time

    def boom(conn, settings, now):
        raise RuntimeError("LTS niedostępne")
    client, _ = _advisor_client(tmp_path, compute=boom)
    client.get("/api/report?refresh=1")
    for _ in range(50):
        data = client.get("/api/report").get_json()
        if not data["running"] and data["error"]:
            break
        time.sleep(0.1)
    assert data["report"] is None and "LTS niedostępne" in data["error"]


# ── Doradca D2: propozycje, decyzje w trybie próbnym, odtworzenie zimy, opcje pokoi ────────────────

def _proposal_client(tmp_path, settings=None, states=None, replay=None):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    app = create_app(db_path, lambda: {**SETTINGS, **(settings or {})}, lambda k, v: None,
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE,
                     get_states=lambda: states, replay_winter=replay or (lambda s, now, model, feed: {"created": "2026-09-26T12:00", "ok": True}))
    return app.test_client(), db_path


def _insert_alert(db_path, status="oczekuje", expires="2999-01-01T00:00:00"):
    conn = dbm.get_conn(db_path)
    conn.execute("INSERT INTO proposals (created, updated, analyzer, dedupe_key, lens, kind, reason, evidence, effects, "
                 "confidence, expires, status) VALUES ('2026-09-26T10:00:00', '2026-09-26T10:00:00', 'anomaly', 'anomaly:x', 'obie', "
                 "'alert', 'Czujnik aktywny', '{\"a\": 1}', '{}', 'wysoka', ?, ?)", (expires, status))
    conn.commit()
    conn.close()


def test_advisor_page_and_nav_render(tmp_path):
    client, _ = _proposal_client(tmp_path)
    html = client.get("/advisor").get_data(as_text=True)
    assert "Propozycje Doradcy" in html and "zmienia nastawę w pompie" in html and 'href="/advisor"' in html


def test_proposals_api_lists_pending_with_lens(tmp_path):
    client, db_path = _proposal_client(tmp_path, {"advisor_lens": "komfort"})
    _insert_alert(db_path)
    data = client.get("/api/proposals").get_json()
    assert data["lens"] == "komfort" and data["pending"][0]["reason"] == "Czujnik aktywny" and data["history"] == []


def test_decision_reject_and_approve_only_change_status(tmp_path):
    states = [{"entity_id": "binary_sensor.eev", "state": "on"}]
    client, db_path = _proposal_client(tmp_path, {"advisor_anomaly_entities": "binary_sensor.eev"}, states)
    _insert_alert(db_path)
    ok = client.post("/api/proposals/1/decision", json={"decision": "odrzucona"})
    assert ok.status_code == 200 and ok.get_json() == {"ok": True, "status": "odrzucona", "trial": True}
    again = client.post("/api/proposals/1/decision", json={"decision": "odrzucona"})
    assert again.status_code == 409 and "status" in again.get_json()["error"]
    data = client.get("/api/proposals").get_json()
    assert data["pending"] == [] and data["history"][0]["status"] == "odrzucona"


def test_approve_is_refused_without_ha_states(tmp_path):
    client, db_path = _proposal_client(tmp_path, states=None)
    _insert_alert(db_path)
    refused = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert refused.status_code == 503 and "HA" in refused.get_json()["error"]
    assert client.get("/api/proposals").get_json()["pending"]                     # propozycja nadal czeka


def test_approve_is_refused_when_conditions_changed(tmp_path):
    client, db_path = _proposal_client(tmp_path, states=[{"entity_id": "binary_sensor.eev", "state": "off"}])
    _insert_alert(db_path)
    stale = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert stale.status_code == 409 and "nieaktualna" in stale.get_json()["error"]
    assert client.get("/api/proposals").get_json()["history"][0]["status"] == "zastąpiona"


def test_approve_alert_when_condition_persists(tmp_path):
    states = [{"entity_id": "binary_sensor.eev", "state": "on", "attributes": {"friendly_name": "EEV"}}]
    client, db_path = _proposal_client(tmp_path, {"advisor_anomaly_entities": "binary_sensor.eev"}, states)
    conn = dbm.get_conn(db_path)
    from heiko_predictive_control import advisor
    from heiko_predictive_control.analyzers import Draft
    advisor.sync(conn, [Draft(analyzer="anomaly", dedupe_key="anomaly:binary_sensor.eev", lens="obie", kind="alert",
                              reason="x", confidence="wysoka", ttl_h=24)], datetime.now())
    conn.close()
    resp = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert resp.status_code == 200 and resp.get_json()["trial"] is True


def test_replay_api_refresh_runs_in_background_and_caches(tmp_path):
    import time
    client, _ = _proposal_client(tmp_path)
    assert client.get("/api/advisor/replay").get_json()["replay"] is None
    client.get("/api/advisor/replay?refresh=1")
    for _ in range(50):
        data = client.get("/api/advisor/replay").get_json()
        if data["replay"] and not data["running"]:
            break
        time.sleep(0.1)
    assert data["replay"]["created"] == "2026-09-26T12:00" and data["error"] is None


def test_replay_api_passes_tariff_feed(tmp_path):
    import time
    from heiko_predictive_control import tariff_feed
    seen = []
    client, _ = _proposal_client(tmp_path, replay=lambda s, now, model, feed: seen.append(feed) or {"created": "x", "ok": True})
    client.get("/api/advisor/replay?refresh=1")
    for _ in range(50):
        if seen:
            break
        time.sleep(0.1)
    assert len(seen) == 1 and isinstance(seen[0], tariff_feed.TariffFeed)


def test_replay_api_reports_failure_without_crashing(tmp_path):
    import time

    def boom(settings, now, model, feed):
        raise RuntimeError("LTS niedostępne")
    client, _ = _proposal_client(tmp_path, replay=boom)
    client.get("/api/advisor/replay?refresh=1")
    for _ in range(50):
        data = client.get("/api/advisor/replay").get_json()
        if not data["running"] and data["error"]:
            break
        time.sleep(0.1)
    assert data["replay"] is None and "LTS niedostępne" in data["error"]


def test_options_page_lists_zones_with_friendly_names_and_checked_state(tmp_path):
    states = [{"entity_id": z, "state": "21", "attributes": {"friendly_name": f"Pokój {i}"}} for i, z in enumerate(ZONE, 1)]
    client, _ = _proposal_client(tmp_path, {"comfort_min_entities": f"{ZONE[0]},{ZONE[1]}"}, states)
    html = client.get("/options").get_data(as_text=True)
    assert "Doradca" in html and 'name="advisor_lens"' in html
    assert f'data-room="{ZONE[0]}" checked' in html and f'data-room="{ZONE[2]}" checked' not in html
    assert "Pokój 1" in html


def test_options_page_without_selection_checks_all_zones(tmp_path):
    client, _ = _proposal_client(tmp_path, states=[])
    html = client.get("/options").get_data(as_text=True)
    assert all(f'data-room="{z}" checked' in html for z in ZONE)


def _sub(tmp_path, name):
    (tmp_path / name).mkdir()
    return tmp_path / name


def test_live_shows_reduced_setpoint_function_separately_from_inferred_active_state(tmp_path):
    eid = "switch.obszar_heiko_heat_pump_reduced_setpoint"                                 # prefiks obszaru jak w domu
    row = {"ts": "2026-01-12T06:15:00", "loop": "heiko", "active_profile": "ekonomia", "write_enabled": 0,
           "reduced_active": 0, "curve_on": 1}
    try:
        STATES[eid] = {"state": "on"}
        heiko = _app_with_db(tmp_path, SETTINGS, [row]).test_client().get("/api/live").get_json()["heiko"]
        assert heiko["reduced_enabled"] == "włączona" and heiko["reduced"] == "nieaktywna"    # funkcja włączona ≠ aktywna teraz
        STATES[eid] = {"state": "off"}
        heiko = _app_with_db(_sub(tmp_path, "b"), SETTINGS, [row]).test_client().get("/api/live").get_json()["heiko"]
        assert heiko["reduced_enabled"] == "wyłączona"
    finally:
        STATES.pop(eid, None)
    heiko = _app_with_db(_sub(tmp_path, "c"), SETTINGS).test_client().get("/api/live").get_json()["heiko"]
    assert heiko["reduced_enabled"] == "—"                                                 # starsza integracja bez slotu 77


def test_dashboard_page_renders_both_reduced_setpoint_rows(tmp_path):
    html = _app_with_db(tmp_path, SETTINGS).test_client().get("/").get_data(as_text=True)
    assert "Ograniczona nastawa — funkcja (panel)" in html and "aktywna teraz (wnioskowana)" in html


def test_humidity_on_callout_is_informational_and_optional():
    from dataclasses import replace
    from heiko_predictive_control.live import fmt_humidity
    assert fmt_humidity("54.6") == "55%" and fmt_humidity(None) == "" and fmt_humidity("x") == ""
    assert fmt_humidity("nan") == "" and fmt_humidity("inf") == "" and fmt_humidity("-inf") == ""
    room = next(r for r in HOUSE.rooms if r.entity)
    house = replace(HOUSE, rooms=tuple(replace(r, humidity_entity="sensor.hum")
                                       if r.key == room.key else r for r in HOUSE.rooms))
    num = lambda e: 54.6 if e == "sensor.hum" else get_numeric(e)  # noqa: E731
    live = collect(SETTINGS, get_state, num, house)
    assert live["rooms"][room.key]["hum"] == "55%"
    others = [k for k in live["rooms"] if k != room.key]
    assert all(live["rooms"][k]["hum"] == "" for k in others)


# ── Doradca D3a: zakładka „Testy” (zapis tylko przez experiments._write → ha_client.call_service) ────────

def _tests_client(tmp_path, monkeypatch, settings=None):
    from heiko_predictive_control import ha_client
    calls = []
    pump = {"shift": 0.0}

    def fake_call(domain, service, data):
        calls.append((domain, service, data))
        pump["shift"] = data.get("value", pump["shift"])
        return True
    monkeypatch.setattr(ha_client, "call_service", fake_call)
    monkeypatch.setattr(ha_client, "get_all_states", lambda: [])          # encje P0 niedostępne — bez sieci
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    numeric = lambda e: pump["shift"] if e == "number.heiko_heat_pump_heating_curve_parallel_shift" else get_numeric(e)
    app = create_app(db_path, lambda: {**SETTINGS, "heiko_curve_shift_entity": "number.heiko_heat_pump_heating_curve_parallel_shift", **(settings or {})},
                     lambda k, v: None, get_state=get_state, get_numeric=numeric, house=HOUSE)
    return app.test_client(), calls


def test_tests_page_and_nav(tmp_path, monkeypatch):
    client, _ = _tests_client(tmp_path, monkeypatch)
    html = client.get("/tests").get_data(as_text=True)
    assert "Dziennik zapisów do pompy" in html and "static/tests.js?v=" in html and 'href="/advisor" class="active"' in html
    assert 'href="/tests" aria-current="page"' in html


def test_tests_api_blocked_without_master_switch(tmp_path, monkeypatch):
    client, calls = _tests_client(tmp_path, monkeypatch)
    data = client.get("/api/tests").get_json()
    assert data["enabled"] is False and all("wyłączony" in k["blocked"] for k in data["kinds"])
    resp = client.post("/api/tests/zapis/start")
    assert resp.status_code == 409 and calls == []


def test_tests_start_writes_first_step_and_abort_restores(tmp_path, monkeypatch):
    client, calls = _tests_client(tmp_path, monkeypatch, {"heiko_enabled": True})
    started = client.post("/api/tests/zapis/start").get_json()
    assert started["ok"] and started["active"]["expected"] == 1.0
    assert calls == [("number", "set_value", {"entity_id": "number.heiko_heat_pump_heating_curve_parallel_shift", "value": 1.0})]
    aborted = client.post("/api/tests/abort").get_json()
    assert aborted["ok"] and aborted["active"] is None and calls[-1][2]["value"] == 0.0
    assert aborted["history"][0]["abort_reason"] == "przerwany przez użytkownika"
    assert client.post("/api/tests/abort").status_code == 409


def test_dhw_cycles_api_returns_model_and_ah_effect_with_reasons(tmp_path):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    row = {"v": 2, "start": "2026-10-12T02:00:00+00:00", "duration_min": 25.0, "ah_tick_min": 19.0, "ah_kwh": 0.3,
           "ah_pln": 0.2, "ah_min": 6.0, "outdoor_c": 10.0, "ah_rate_c_min": 0.85, "ah_total_kw": 5.4,
           "ah_seg_min": 6.0, "ah_water_mid_c": 45.0}
    conn.execute("INSERT INTO dhw_cycles (start, end, data) VALUES (?, ?, ?)",
                 (row["start"], "2026-10-12T02:25:00+00:00", json.dumps(row)))
    conn.commit()
    conn.close()
    app = create_app(db_path, lambda: dict(SETTINGS), lambda k, v: None, get_state=get_state,
                     get_numeric=get_numeric, house=HOUSE)
    data = app.test_client().get("/api/dhw_cycles?days=3650").get_json()
    assert data["model"]["ok"] is False and "za mało" in data["model"]["reason"]      # 1 cykl ≪ 8 odcinków
    assert data["ah_effect"]["cycles_with_ah"] == 1 and data["ah_effect"]["evaluated"] == 0
    assert data["ah_effect"]["skipped"][0]["reason"].startswith("za mało")


def test_shared_ui_assets_are_loaded_and_served_immutable(client):
    html = client.get("/szczegoly").get_data(as_text=True)
    for asset in ("uplot.min.css", "uplot.min.js", "glossary.js", "ui.js"):
        assert f"/static/{asset}?v=" in html
        resp = client.get(f"/static/{asset}")
        assert resp.status_code == 200
        assert "immutable" in resp.headers["Cache-Control"]


def test_dhw_cycles_api_sends_trace_only_for_newest_cycles(tmp_path):
    import json as _json
    from datetime import datetime, timedelta, timezone
    client, db_path = _proposal_client(tmp_path)
    conn = dbm.get_conn(db_path)
    for i in range(32):
        st = (datetime.now(timezone.utc) - timedelta(hours=i + 1)).isoformat()
        conn.execute("INSERT INTO dhw_cycles (start, end, data) VALUES (?, ?, ?)",
                     (st, st, _json.dumps({"start": st, "trace": [[0, 40.0]], "duration_min": 25, "ah_tick_min": None, "ah_kwh": None, "ah_pln": None})))
    conn.commit()
    cycles = client.get("/api/dhw_cycles").get_json()["cycles"]
    assert len(cycles) == 32
    assert all("trace" in c for c in cycles[:30]) and all("trace" not in c for c in cycles[30:])


# ── H4: zatwierdzenie propozycji slotu 52 zapisuje do pompy (wstrzyknięty zapis) ──────────────────

SLOT52_ENTITY = "number.heiko_heat_pump_backup_source_start_delay"


def _slot_states(value="30"):
    return [{"entity_id": SLOT52_ENTITY, "state": value}]


def _insert_slot_proposal(db_path, frm=30.0, to=35.0):
    conn = dbm.get_conn(db_path)
    conn.execute("INSERT INTO proposals (created, updated, analyzer, dedupe_key, lens, kind, param_key, from_value, to_value, "
                 "reason, evidence, effects, confidence, expires, status) VALUES ('2026-09-26T10:00:00', '2026-09-26T10:00:00', "
                 "'dhw_slot', 'dhw_slot:backup_start_delay', 'ekonomia', 'zmiana', 'backup_start_delay', ?, ?, 'x', '{}', '{}', "
                 "'niska', '2999-01-01T00:00:00', 'oczekuje')", (frm, to))
    conn.commit()
    conn.close()


def _force_draft(monkeypatch, to=35.0, frm=30.0):
    from heiko_predictive_control import advisor
    from heiko_predictive_control.analyzers import Draft
    monkeypatch.setattr(advisor, "ANALYZERS", (lambda snap: [Draft(
        analyzer="dhw_slot", dedupe_key="dhw_slot:backup_start_delay", lens="ekonomia", kind="zmiana", reason="x",
        confidence="niska", ttl_h=72, param_key="backup_start_delay", from_value=frm, to_value=to)],))


def test_approving_slot52_proposal_calls_injected_write_once(tmp_path, monkeypatch):
    from heiko_predictive_control import experiments
    calls = []
    monkeypatch.setattr(experiments, "write_setting", lambda conn, entity, old, new, now, writer=None: calls.append((entity, old, new)) or True)
    _force_draft(monkeypatch)
    client, db_path = _proposal_client(tmp_path, states=_slot_states(), settings={"heiko_enabled": True})
    _insert_slot_proposal(db_path)
    resp = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert resp.status_code == 200 and resp.get_json() == {"ok": True, "status": "zatwierdzona", "trial": False, "written": True}
    assert calls == [(SLOT52_ENTITY, 30.0, 35.0)]


def test_approving_slot52_without_entity_is_409_and_stays_pending(tmp_path, monkeypatch):
    from heiko_predictive_control import experiments
    calls = []
    monkeypatch.setattr(experiments, "write_setting", lambda *a, **k: calls.append(a) or True)
    from heiko_predictive_control import advisor
    monkeypatch.setattr(advisor, "make_revalidator", lambda *a, **k: (lambda row: (True, "")))     # sprawdzamy gałąź apply, nie rewalidację
    client, db_path = _proposal_client(tmp_path, states=[{"entity_id": "sensor.cokolwiek", "state": "1"}],
                                       settings={"heiko_enabled": True})
    _insert_slot_proposal(db_path)
    resp = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert resp.status_code == 409 and calls == [] and "slotu 52" in resp.get_json()["error"]
    assert client.get("/api/proposals").get_json()["pending"][0]["status"] == "oczekuje"


def test_slot52_write_rejected_by_ha_or_allowlist_is_409_and_stays_pending(tmp_path, monkeypatch):
    from heiko_predictive_control import experiments
    _force_draft(monkeypatch)
    client, db_path = _proposal_client(tmp_path, states=_slot_states(), settings={"heiko_enabled": True})
    _insert_slot_proposal(db_path)
    monkeypatch.setattr(experiments, "write_setting", lambda *a, **k: False)
    resp = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert resp.status_code == 409 and resp.get_json()["error"] == "HA nie przyjęło zapisu"

    def refuse(*a, **k):
        raise ValueError("poza granicami")
    monkeypatch.setattr(experiments, "write_setting", refuse)
    resp = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert resp.status_code == 409 and resp.get_json()["error"] == "zapis poza dozwolonym zakresem"
    assert client.get("/api/proposals").get_json()["pending"][0]["status"] == "oczekuje"


def test_rejecting_slot52_proposal_never_writes(tmp_path, monkeypatch):
    from heiko_predictive_control import experiments
    monkeypatch.setattr(experiments, "write_setting", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    client, db_path = _proposal_client(tmp_path, states=_slot_states())
    _insert_slot_proposal(db_path)
    assert client.post("/api/proposals/1/decision", json={"decision": "odrzucona"}).get_json()["trial"] is True


def test_approving_slot52_with_main_switch_off_never_writes(tmp_path, monkeypatch):
    from heiko_predictive_control import experiments
    calls = []
    monkeypatch.setattr(experiments, "write_setting", lambda *a, **k: calls.append(a) or True)
    _force_draft(monkeypatch)
    client, db_path = _proposal_client(tmp_path, states=_slot_states())     # SETTINGS: heiko_enabled False
    _insert_slot_proposal(db_path)
    resp = client.post("/api/proposals/1/decision", json={"decision": "zatwierdzona"})
    assert resp.status_code == 409 and calls == [] and "Sterowanie aktywne (Heiko)" in resp.get_json()["error"]
    assert client.get("/api/proposals").get_json()["pending"][0]["status"] == "oczekuje"


# ── /api/costs (K2) ──

def _costs_client(tmp_path):
    return _app_with_db(tmp_path, {"timezone": "Europe/Warsaw", "pump_energy_entity": "sensor.pump"}).test_client()


@pytest.mark.parametrize("query", [
    "from=2026-13-01&to=2026-10-02", "from=2026-10-01", "from=20261001&to=2026-10-02",
    "from=2026-10-05&to=2026-10-01", "from=2024-01-01&to=2025-03-01",
    "from=2026-10-01&to=2999-01-01", "from=2026-10-01&to=2026-10-02&group=year"])
def test_api_costs_rejects_bad_params(tmp_path, query):
    resp = _costs_client(tmp_path).get(f"/api/costs?{query}")
    assert resp.status_code == 400 and resp.get_json()["error"]


def test_api_costs_ok_shape(tmp_path):
    resp = _costs_client(tmp_path).get("/api/costs?from=2026-10-01&to=2026-10-03&group=day")
    assert resp.status_code == 200
    data = resp.get_json()
    assert {"from", "to", "group", "days", "buckets", "totals", "previous", "delta", "coverage", "generated_at"} <= set(data)
    assert data["days"] == 3 and [b["key"] for b in data["buckets"]] == ["2026-10-01", "2026-10-02", "2026-10-03"]
    assert {"floor", "dhw", "ac", "total", "in_progress", "outdoor_c", "label"} <= set(data["buckets"][0])
    assert "unsplit_kwh" in data["totals"]["total"]


def test_api_costs_400_days_allowed(tmp_path):
    from zoneinfo import ZoneInfo
    yesterday = datetime.now(ZoneInfo("Europe/Warsaw")).date() - timedelta(days=1)
    resp = _costs_client(tmp_path).get(f"/api/costs?from={yesterday - timedelta(days=399)}&to={yesterday}")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["days"] == 400 and data["group"] == "month" and data["buckets"][-1]["in_progress"] is False


# ── /api/season (H4b) ──

def _season_client(tmp_path, monkeypatch, results, today_error=None):
    """Zegar ustawiony na środek sezonu; `results` to kolejne odpowiedzi LTS (None = niedostępne)."""
    from zoneinfo import ZoneInfo
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 5, 12, 0, tzinfo=tz or ZoneInfo("Europe/Warsaw"))

    def stats(ids, start_iso, end_iso, period="hour"):
        calls.append(ids)
        return results[min(len(calls), len(results)) - 1]

    monkeypatch.setattr(web, "datetime", Clock)
    monkeypatch.setattr("heiko_predictive_control.ha_client.get_statistics", stats)
    real_today = web.day_summary.build_today               # bez HA w testach: dzisiejsza doba „udana” albo z błędem
    monkeypatch.setattr(web.day_summary, "build_today", lambda *a, **k: {**real_today(*a, **k), "error": today_error})
    settings = {"timezone": "Europe/Warsaw", "pump_energy_entity": "sensor.pump", "outdoor_temp_entity": "sensor.outdoor"}
    return _app_with_db(tmp_path, settings).test_client(), calls


def test_api_season_is_cached(tmp_path, monkeypatch):
    client, calls = _season_client(tmp_path, monkeypatch, [{}])
    resp = client.get("/api/season")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["active"] is True and data["from"] == "2026-10-15" and data["to"] == "2027-04-15"
    assert {"today", "totals", "oldest", "forecast", "forecast_reason", "compare"} <= set(data)
    assert client.get("/api/season").get_json() == data and len(calls) == 1


def test_api_season_does_not_cache_today_without_history(tmp_path, monkeypatch):
    client, calls = _season_client(tmp_path, monkeypatch, [{}], today_error="Historia z HA niedostępna")
    client.get("/api/season")
    client.get("/api/season")
    assert len(calls) == 2


def test_api_season_does_not_cache_failed_lts(tmp_path, monkeypatch):
    client, calls = _season_client(tmp_path, monkeypatch, [None, {}])
    for _ in range(3):
        assert client.get("/api/season").status_code == 200
    assert len(calls) == 2


def _forecast_client(tmp_path, monkeypatch, results):
    calls = []

    def build(conn, settings, now, **kw):
        calls.append(now)
        return results[min(len(calls), len(results)) - 1]
    monkeypatch.setattr(web.forecast_view, "build", build)
    return _app_with_db(tmp_path, {"timezone": "Europe/Warsaw"}).test_client(), calls


def test_api_forecast_cached_when_ok(tmp_path, monkeypatch):
    ok = {"status": "ok", "reason": None, "tomorrow": {"kwh": 1.0}, "week": {"days": 1}}
    client, calls = _forecast_client(tmp_path, monkeypatch, [ok])
    assert client.get("/api/forecast").get_json() == ok
    assert client.get("/api/forecast").get_json() == ok and len(calls) == 1


def test_api_forecast_not_cached_without_forecast(tmp_path, monkeypatch):
    bad = {"status": "brak prognozy", "reason": "brak prognozy", "tomorrow": None, "week": None}
    client, calls = _forecast_client(tmp_path, monkeypatch, [bad])
    for _ in range(2):
        resp = client.get("/api/forecast")
        assert resp.status_code == 200 and resp.get_json()["status"] == "brak prognozy"
    assert len(calls) == 2


def test_dashboard_has_hidden_forecast_tile(client):
    html = client.get("/").get_data(as_text=True)
    assert re.search(r'<details class="rowfold" id="forecast-tile"[^>]* hidden>', html)
    assert 'id="forecast-body"' in html and "static/forecast.js?v=" in html


def test_dashboard_has_hidden_season_tile(client):
    html = client.get("/").get_data(as_text=True)
    assert re.search(r'<details class="rowfold" id="season-tile"[^>]* hidden>', html)
    assert 'id="season-body"' in html and "static/season.js?v=" in html


def test_api_g13_and_dashboard_tile(client):
    data = client.get("/api/g13").get_json()
    assert data["status"] == "off" and data["enabled"] is False
    assert set(data) >= {"today", "week", "trips_7d", "next", "status_label"}
    assert 'id="g13-tile"' in client.get("/").get_data(as_text=True)


def test_api_cwu_peak_and_dashboard_tile(client):
    data = client.get("/api/cwu_peak").get_json()
    assert len(data["days"]) == 7 and data["restart_dt"] is None
    assert set(data["week"]) >= {"cycles", "peak_starts", "peak_start_days", "workdays"}
    html = client.get("/").get_data(as_text=True)
    assert 'id="cwu-peak-tile"' in html and "static/cwu_peak.js?v=" in html


def test_dashboard_writes_tile_without_test_says_none(client):
    html = client.get("/").get_data(as_text=True)
    assert "pompa na własnej krzywej" in html and "Szczyt G13 ·" not in html


def test_dashboard_writes_tile_shows_g13_shift(client, monkeypatch):
    monkeypatch.setattr("heiko_predictive_control.g13_view.now_view",
                        lambda *a, **k: {"phase": "szczyt do 21:00", "shift": "-4", "base": "0"})
    html = client.get("/").get_data(as_text=True)
    assert "Szczyt G13 · \u22124" in html and "przesunięcie krzywej (bazowe 0): szczyt do 21:00" in html
    assert "pompa na własnej krzywej" not in html


def test_dashboard_survives_g13_tile_failure(client, monkeypatch):
    def boom(*a, **k):
        raise ValueError("zły stan")
    monkeypatch.setattr("heiko_predictive_control.g13_view.now_view", boom)
    resp = client.get("/")
    assert resp.status_code == 200 and "pompa na własnej krzywej" in resp.get_data(as_text=True)


def test_options_page_has_g13_fields_with_defaults(client):
    html = client.get("/options").get_data(as_text=True)
    assert 'name="g13_peak_enabled"' in html and 'name="g13_peak_min_room_c"' in html
    assert 'value="20.5"' in html and 'name="g13_peak_peak_shift" value="-3"' in html


def test_tariff_from_hour_g13_zones():
    from types import SimpleNamespace
    from heiko_predictive_control.live import tariff_from_hour
    h = lambda zone, peak, gross: SimpleNamespace(zone=zone, is_peak=peak, gross=gross)
    assert tariff_from_hour(h("morning_peak", True, 0.9048)) == {"peak": True, "label": "Szczyt poranny", "price": "0,90 PLN/kWh"}
    assert tariff_from_hour(h("evening_peak", True, 1.49605))["label"] == "Szczyt popołudniowy"
    assert tariff_from_hour(h("other", False, 0.6257)) == {"peak": False, "label": "Poza szczytem", "price": "0,63 PLN/kWh"}
    assert tariff_from_hour(h(None, True, 1.0))["label"] == "Szczyt"          # G12w / brak strefy
    assert tariff_from_hour(h(None, False, 1.0))["label"] == "Poza szczytem"


def _plan_peak_price(tmp_path, rows, monkeypatch):
    from datetime import datetime
    now = datetime(2026, 1, 14, 10, 30)
    monkeypatch.setattr(web, "_local_now", lambda settings: now)       # wspólny czas lokalny, nie osobne datetime.now()
    app = _app_with_db(tmp_path, SETTINGS)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    for delta_h, zone, gross in rows:
        from datetime import timedelta
        t = now + timedelta(hours=delta_h)
        conn.execute("INSERT OR REPLACE INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                     "VALUES (?, 'G13', ?, 1, 'mid', ?, 'document', 'x')", (t.strftime("%Y-%m-%dT%H"), zone, gross))
    conn.commit()
    conn.close()
    return app.test_client().get("/api/plan").get_json()["peak_price"]


def test_api_plan_peak_price_from_current_hour_evening_row(tmp_path, monkeypatch):
    assert _plan_peak_price(tmp_path, [(0, "evening_peak", 1.4961)], monkeypatch) == 1.5


def test_api_plan_peak_price_ignores_older_evening_row(tmp_path, monkeypatch):
    assert _plan_peak_price(tmp_path, [(-1, "evening_peak", 1.4961)], monkeypatch) is None


def test_api_plan_peak_price_none_without_rows_or_other_zone(tmp_path, monkeypatch):
    assert _plan_peak_price(tmp_path, [], monkeypatch) is None


def test_api_plan_peak_price_none_for_other_zone_now(tmp_path, monkeypatch):
    assert _plan_peak_price(tmp_path, [(0, "other", 0.6)], monkeypatch) is None


def test_api_tail_cut_keys_and_dashboard_tile(client):
    data = client.get("/api/tail_cut").get_json()
    assert data["status"] == "off"
    assert set(data) >= {"status", "status_label", "margin_k", "delay_min", "hold_min", "min_room_c", "pause_min",
                         "tail_minutes", "cuts_today", "cuts_7d", "cuts_total", "last_cut", "last"}
    html = client.get("/").get_data(as_text=True)
    assert 'id="tail-cut-tile"' in html and "tail_cut.js" in html


def test_options_page_has_tail_cut_fields(client):
    html = client.get("/options").get_data(as_text=True)
    assert 'name="tail_cut_enabled"' in html
    for name in ("tail_margin_k", "tail_delay_min", "tail_min_pause_min", "tail_min_room_c", "tail_dhw_hold_min"):
        assert f'name="{name}"' in html


OPTION_DEFAULTS = {"heiko_room_target_c": 20.6, "heiko_day_start_hour": 6, "heiko_enabled": False,
                   "advisor_lens": "żaden"}


def _recording_client(tmp_path, saved, option_defaults=None):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    extra = {} if option_defaults is None else {"option_defaults": lambda: dict(option_defaults)}
    app = create_app(db_path, lambda: dict(SETTINGS), lambda k, v: saved.__setitem__(k, v),
                     get_state=get_state, get_numeric=get_numeric, house=HOUSE, **extra)
    return app.test_client()


def test_post_settings_out_of_range_is_400_and_nothing_saved(tmp_path):
    saved = {}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json={"g13_peak_peak_shift": -4, "tail_margin_k": 1.0})
    assert resp.status_code == 400 and resp.get_json()["ok"] is False and resp.get_json()["errors"]
    assert saved == {}


def test_post_settings_tail_values_in_range_saved(tmp_path):
    saved = {}
    payload = {"tail_cut_enabled": True, "tail_margin_k": 1.5, "tail_delay_min": 60, "tail_min_pause_min": 30,
               "tail_min_room_c": None, "tail_dhw_hold_min": 2}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json=payload)
    assert resp.status_code == 200
    assert saved == {k: v for k, v in payload.items() if v is not None}       # None = usunięcie wiersza


def test_post_settings_tail_margin_zero_accepted(tmp_path):
    saved = {}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json={"tail_margin_k": 0, "tail_delay_min": 120})
    assert resp.status_code == 200 and saved == {"tail_margin_k": 0, "tail_delay_min": 120}


def test_post_settings_unknown_keys_unchanged(tmp_path):
    saved = {}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json={"some_unknown_key": "x"})
    assert resp.status_code == 200 and saved == {"some_unknown_key": "x"}


def test_post_settings_pv_roi_url_must_be_http_url(tmp_path):
    saved = {}
    client = _recording_client(tmp_path, saved)
    for bad in ("file:///etc/passwd", "ftp://host/x", "nie-adres", 5):
        assert client.post("/api/settings", json={"pv_roi_url": bad}).status_code == 400
    assert saved == {}
    ok = {"pv_roi_url": "http://29a4454d-pv-roi-tracker:8099"}
    assert client.post("/api/settings", json=ok).status_code == 200 and saved == ok


def test_post_settings_null_restores_addon_default_or_deletes_row(tmp_path):
    saved = {}
    client = _recording_client(tmp_path, saved, OPTION_DEFAULTS)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.set_setting(conn, "tail_delay_min", 60)
    resp = client.post("/api/settings", json={"heiko_room_target_c": None, "heiko_day_start_hour": None,
                                              "tail_delay_min": None, "vacation_curve_drop": None,
                                              "g13_peak_min_room_c": None})
    assert resp.status_code == 200
    assert saved == {"heiko_room_target_c": 20.6, "heiko_day_start_hour": 6}
    assert "tail_delay_min" not in dbm.get_all_settings(conn)
    conn.close()


@pytest.mark.parametrize("key", ["heiko_enabled", "advisor_lens", "vacation_from", "pv_roi_url", "cokolwiek"])
def test_post_settings_null_for_non_numeric_key_is_400(tmp_path, key):
    saved = {}
    resp = _recording_client(tmp_path, saved, OPTION_DEFAULTS).post("/api/settings", json={key: None, "tail_margin_k": 1})
    assert resp.status_code == 400 and key in resp.get_json()["errors"][0] and saved == {}


def test_every_number_field_of_options_page_accepts_null_with_addon_options(tmp_path):
    client = _recording_client(tmp_path, {})                               # domyślne opcje add-onu z env
    names = re.findall(r'<input type="number"[^>]*?name="([^"]+)"', client.get("/options").get_data(as_text=True))
    assert len(names) > 20
    resp = client.post("/api/settings", json={name: None for name in names})
    assert resp.status_code == 200, resp.get_json()


# ── Tryb urlopowy (S7) ───────────────────────────────────────────────────────────────────────────────
def test_api_vacation_keys_and_dashboard_tile(client):
    data = client.get("/api/vacation").get_json()
    assert data["status"] == "off" and {"status_label", "enabled", "from", "to", "drop", "min_room_c", "dhw", "with_away",
                                        "peak_pressing", "summary", "dhw_warn", "trip_room", "trips_30d"} <= set(data)
    html = client.get("/").get_data(as_text=True)
    assert 'id="vacation-tile"' in html and 'id="vacation-badge"' in html and "vacation.js" in html


def test_options_page_has_vacation_fields(client):
    html = client.get("/options").get_data(as_text=True)
    for name in ("vacation_enabled", "vacation_from", "vacation_to", "vacation_curve_drop", "vacation_min_room_c",
                 "vacation_dhw_setpoint", "vacation_with_away"):
        assert f'name="{name}"' in html


@pytest.mark.parametrize("payload", [
    {"vacation_curve_drop": -1}, {"vacation_curve_drop": 4}, {"vacation_curve_drop": 1.5},
    {"vacation_dhw_setpoint": 24}, {"vacation_dhw_setpoint": 61}, {"vacation_dhw_setpoint": 20.5},
    {"vacation_min_room_c": 9}, {"vacation_min_room_c": 26},
    {"vacation_from": "15.11.2026"}, {"vacation_to": "jutro"}, {"vacation_from": 5},
    {"vacation_from": "2026-11-20", "vacation_to": "2026-11-10"},
])
def test_post_settings_vacation_invalid_is_400(tmp_path, payload):
    saved = {}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json=payload)
    assert resp.status_code == 400 and resp.get_json()["errors"] and saved == {}


@pytest.mark.parametrize("payload", [
    {"vacation_curve_drop": 0, "vacation_dhw_setpoint": 25, "vacation_min_room_c": 10},
    {"vacation_curve_drop": 3, "vacation_dhw_setpoint": 60, "vacation_min_room_c": 25},
    {"vacation_from": "2026-11-10", "vacation_to": "2026-11-10"},
    {"vacation_from": "", "vacation_to": ""}, {"vacation_from": "2026-11-10", "vacation_to": ""},
])
def test_post_settings_vacation_valid_saved(tmp_path, payload):
    saved = {}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json=payload)
    assert resp.status_code == 200 and saved == payload


@pytest.mark.parametrize("settings, label", [
    ({"heiko_enabled": True, "vacation_enabled": True}, "włączone: tryb urlopowy"),
    ({"heiko_enabled": True, "tail_cut_enabled": True}, "włączone: odcinanie ogona grzania"),
    ({"heiko_enabled": False, "tail_cut_enabled": True}, "pompa na własnej krzywej"),
])
def test_dashboard_writes_tile_names_other_writing_modes(tmp_path, settings, label):
    client, _ = _proposal_client(tmp_path, settings)
    assert label in client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("enabled, status", [(True, "steruje"), (False, "tylko obserwacja")])
def test_pump_card_status_follows_main_switch(tmp_path, enabled, status):
    client, _ = _proposal_client(tmp_path, {"heiko_enabled": enabled})
    html = client.get("/").get_data(as_text=True)
    card = html[html.index('data-card="loop_heiko"'):]
    assert re.search(r'<span class="status[^"]*">([^<]+)</span>', card).group(1) == status


def test_api_live_and_dashboard_carry_timeline(tmp_path):
    today = web._local_now(SETTINGS)

    def seed(conn):
        for h in range(24):
            seed_hour(conn, today.replace(hour=h), 7 <= h < 13, 0.9 if 7 <= h < 13 else 0.6)

    c = _live_tariff(tmp_path, seed=seed)
    t = c.get("/api/live").get_json()["timeline"]
    assert set(t) == {"now", "prices", "segments", "subtitle", "peak_hours_text", "g13_band", "g13_preheat", "marks", "next"}
    assert len(t["prices"]) == 24 and t["peak_hours_text"] == "Godziny szczytu: 7:00–13:00"
    assert c.get("/").status_code == 200


def test_api_live_timeline_without_tariff(tmp_path):
    t = _live_tariff(tmp_path).get("/api/live").get_json()["timeline"]
    assert t["prices"] is None and t["segments"] is None and t["subtitle"] == ""


def test_running_test_view_has_full_next_time(tmp_path):
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    dbm.migrate(conn)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, step, baseline) "
                 "VALUES ('zapis', 'w_toku', '2026-11-03T09:55:00', ?, 0, 0)",
                 (json.dumps([{"at": "2026-11-03T10:00:00", "value": 1.0}]),))
    view = web._running_test_view(conn)
    assert view["next_iso"] == "2026-11-03T10:00:00" and view["next_at"] == "10:00"


def test_dashboard_has_axis_containers_and_rows(client):
    html = client.get("/").get_data(as_text=True)
    for element_id in ("daychart", "axis-info", "extras", "extras-chart", "next-list", "timeline-data",
                       "pump-cost", "pump-cost-sub", "day-tile", "day-short", "season-short",
                       "g13-short", "tail-cut-short", "vacation-short"):
        assert f'id="{element_id}"' in html, element_id
    assert re.search(r'id="axis-info" aria-live="polite"', html)
    assert html.index("static/timeline.js?v=") < html.index("static/day.js?v=")
    assert 'class="stat-strip"' not in html and "mode-strip" not in html and "day-tile\"" in html
    seed = json.loads(html.split('id="timeline-data">')[1].split("</script>")[0])
    assert set(seed) >= {"now", "prices", "segments", "marks", "next", "peak_hours_text"}
    assert f'aria-label="{seed["peak_hours_text"]}"' in html
    assert client.get("/static/timeline.js").status_code == 200


def test_options_page_has_pv_fields(client):
    html = client.get("/options").get_data(as_text=True)
    assert 'name="pv_energy_entity" value=""' in html
    assert re.search(r'name="pv_forecast_entity"\s+value="sensor.solcast_pv_forecast_forecast_today"', html)


@pytest.mark.parametrize("writes,value,expected", [("slot12", 60, "60 min"), ("slot52", 30, "30 min"),
                                                   ("dhw", 45, "45 °C")])
def test_dashboard_next_step_shows_unit_of_write_target(tmp_path, writes, value, expected):
    app = _app_with_db(tmp_path, SETTINGS)
    conn = dbm.get_conn(str(tmp_path / "t.db"))
    conn.execute("INSERT INTO tests (kind, status, started, schedule, step, baseline, def_key, def_json) "
                 "VALUES ('x', 'w_toku', '2026-11-03T09:55:00', ?, 0, 0, 'x', ?)",
                 (json.dumps([{"at": "2026-11-03T10:00:00", "value": value}]),
                  json.dumps({"key": "x", "title": "X", "arms": {a: {"writes": [{"param": writes}]} for a in "AB"}})))
    conn.commit()
    conn.close()
    assert f"następny krok 10:00 → {expected}<" in app.test_client().get("/").get_data(as_text=True)


# ── /api/pump_errors (kafel „Błędy pompy”, tylko odczyt) ──

def test_api_pump_errors_reads_live_state_without_cache(tmp_path):
    db_path = str(tmp_path / "t.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    conn.close()
    states = {"sensor.heiko_heat_pump_error_codes": {"state": "1", "attributes": {"codes": ["P01"], "descriptions": {}}}}
    app = create_app(db_path, lambda: dict(SETTINGS), lambda k, v: None,
                     get_state=lambda eid: states.get(eid), get_numeric=get_numeric, house=HOUSE)
    client = app.test_client()
    assert client.get("/api/pump_errors").get_json() == {
        "available": True, "codes": [{"code": "P01", "text": "Zabezpieczenia nadprądowe"}]}
    states["sensor.heiko_heat_pump_error_codes"] = {"state": "unavailable", "attributes": {}}
    assert client.get("/api/pump_errors").get_json() == {"available": False, "codes": []}


def test_dashboard_has_visible_errors_tile(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="errors-tile"' in html and not re.search(r'id="errors-tile"[^>]* hidden', html)
    assert 'id="errors-body"' in html and "static/pump_errors.js?v=" in html


# ── Progi alertów COP i dryfu modelu w opcjach add-onu ───────────────────────────────────────────────
@pytest.mark.parametrize("key, env, default", [("cop_drop_alert_pct", "COP_DROP_ALERT_PCT", cop_trend.DEFAULT_DROP_PCT),
                                               ("model_drift_k", "MODEL_DRIFT_K", forecast_view.DEFAULT_DRIFT_K)])
def test_alert_thresholds_seeded_as_numbers_and_null_restores_default(tmp_path, monkeypatch, key, env, default):
    for raw in (None, "", "null", "x"):
        if raw is None:
            monkeypatch.delenv(env, raising=False)
        else:
            monkeypatch.setenv(env, raw)
        assert _options_from_env()[key] == default
    monkeypatch.setenv(env, "2.5")
    assert _options_from_env()[key] == 2.5
    monkeypatch.delenv(env)
    saved = {}
    resp = _recording_client(tmp_path, saved).post("/api/settings", json={key: None})
    assert resp.status_code == 200 and saved == {key: default}


@pytest.mark.parametrize("payload", [
    {"heiko_day_start_hour": 25}, {"heiko_day_end_hour": -1}, {"attic_work_start_hour": 8.5},
    {"attic_work_end_hour": 24}, {"attic_vacant_after_min": -5}, {"heiko_room_min_c": 200},
    {"heiko_water_min_c": 35, "heiko_water_max_c": 30}, {"cycle_interval_min": 30},
])
def test_settings_api_rejects_out_of_range_hours_and_thresholds(tmp_path, payload):
    res = _app_with_db(tmp_path, SETTINGS).test_client().post("/api/settings", json=payload)
    assert res.status_code == 400, res.get_json()


@pytest.mark.parametrize("payload", [
    {"heiko_water_min_c": 35, "heiko_water_max_c": None}, {"heiko_water_min_c": None, "heiko_water_max_c": 18}])
def test_settings_api_compares_water_limits_with_the_default_behind_a_cleared_field(tmp_path, payload):
    saved, defaults = {}, {"heiko_water_min_c": 20.0, "heiko_water_max_c": 32.0}
    res = _recording_client(tmp_path, saved, defaults).post("/api/settings", json=payload)
    assert res.status_code == 400 and saved == {}, res.get_json()


def test_settings_api_accepts_default_values_of_the_addon(tmp_path):
    import re
    text = (Path(__file__).resolve().parent.parent / "config.yaml").read_text()
    options = text.split("\noptions:\n")[1].split("\nschema:\n")[0]
    defaults = {k: float(v) for k, v in re.findall(r"^  (\w+): (-?[\d.]+)$", options, re.M)}
    res = _app_with_db(tmp_path, SETTINGS).test_client().post("/api/settings", json=defaults)
    assert res.status_code == 200, res.get_json()


def test_config_schema_limits_cycle_interval():
    text = (Path(__file__).resolve().parent.parent / "config.yaml").read_text()
    assert "cycle_interval_min: int(10,20)\n" in text.split("\nschema:\n")[1]


# ── /api/findings ──

def test_api_findings_shares_season_cache(tmp_path, monkeypatch):
    client, calls = _season_client(tmp_path, monkeypatch, [{}])
    resp = client.get("/api/findings")
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    data = resp.get_json()
    assert data["generated"] == "2026-11-05T12:00+01:00"
    assert [f["id"] for f in data["findings"]] == ["decision", "comfort", "cost", "house", "pump", "worth", "model"]
    assert not any(f["answer"] == "Nie udało się odczytać danych." for f in data["findings"])
    assert client.get("/api/season").status_code == 200 and len(calls) == 1
