"""Punkt startowy add-onu: baza, MQTT, cykl decyzyjny (APScheduler), Flask.

Pętla A (Heiko) jest nadal WYŁĄCZNIE obserwacją (od 0.6.0 plan blokowy na modelu
podłogówki) — `cycle.run_heiko_cycle` nigdy nie woła `ha_client.call_service`. Od 0.8.0 (Doradca, D1)
dochodzi telemetria pompy, dziennik zmian parametrów i dobowe streszczenia — wyłącznie odczyt; od 0.9.0 doradca
(`advisor.run`, D2) liczy propozycje do własnej bazy — też bez zapisu do pompy. Od 0.12.0 (D3a) jedynym zapisem do pompy są
kroki testów uruchomionych przez usera (`experiments.tick`, tylko przesunięcie krzywej) oraz — od 0.17.0 — slot 52 po ręcznej akceptacji propozycji Doradcy (`experiments.write_setting`). Pętla B (AC poddasza, od 0.4.0) zapisuje do
klimatyzatora w `cycle.run_attic_cycle`, tylko przy `attic_enabled`. Obie pętle
mają osobne zadania harmonogramu (A: `cycle_interval_min`, B: `attic_cycle_interval_min`)."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from . import (__version__, advisor, battery_replay, comfort, day_anomaly, pump_errors, weekly_report, attic_runs, cycle, dhw_cycles, dhw_eta, experiments, floor_learn, g13_exec, ha_client, heating_runs, kpi, layout,
               summaries, tail_cut, tariff_feed, telemetry, vacation, vacation_exec)
from . import attic as attic_mod
from . import db as dbm
from .testkit import engine
from .workday import default_is_workday
from .publisher import MQTTPublisher
from .web import create_app

logger = logging.getLogger("heiko_predictive_control")

_BOOL_KEYS = {"heiko_enabled", "attic_enabled"}
_FLOAT_KEYS = {
    "heiko_comfort_band_day_c", "heiko_comfort_band_night_c",
    "heiko_economy_band_day_c", "heiko_economy_band_night_c",
    "attic_comfort_target_c", "attic_economy_target_c",
    "heiko_room_target_c", "heiko_room_min_c", "heiko_water_min_c", "heiko_water_max_c",
}
_INT_KEYS = {
    "heiko_day_start_hour", "heiko_day_end_hour", "heiko_write_throttle_min",
    "attic_work_start_hour", "attic_work_end_hour", "attic_preheat_lead_min",
    "attic_preheat_max_min", "attic_cycle_interval_min", "attic_vacant_after_min",
    "cycle_interval_min",
}


def _env(name: str, default: str = "") -> str:
    v = os.environ.get(name, default)
    return default if v in ("", "null", "None") else v


def _env_bool(name: str, default: bool = False) -> bool:
    v = _env(name, str(default)).strip().lower()
    return v in ("true", "1", "yes", "on")


def _setup_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, _env("LOG_LEVEL", "info").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def _options_from_env() -> dict:
    """Odczytuje wszystkie opcje Supervisora z env (wystawionych przez
    run.sh) jako typy Pythona — startowy seed dla tabeli `settings`."""
    opts = {
        "day_zone_temp_entities": _env("DAY_ZONE_TEMP_ENTITIES"),
        "outdoor_temp_entity": _env("OUTDOOR_TEMP_ENTITY"),
        "weather_entity": _env("WEATHER_ENTITY"),
        "solcast_remaining_today_entity": _env("SOLCAST_REMAINING_TODAY_ENTITY"),
        "pv_roi_url": _env("PV_ROI_URL", "http://29a4454d-pv-roi-tracker:8099"),
        "tariff_schedule_entity": _env("TARIFF_SCHEDULE_ENTITY", "sensor.pv_roi_tracker_pv_tariff_zone"),
        "pump_energy_entity": _env("PUMP_ENERGY_ENTITY"),
        "ah_energy_entity": _env("AH_ENERGY_ENTITY"),
        "grid_power_entity": _env("GRID_POWER_ENTITY", "sensor.power_meter_active_power"),
        "heiko_setpoint_entity": _env("HEIKO_SETPOINT_ENTITY"),
        "heiko_curve_switch_entity": _env("HEIKO_CURVE_SWITCH_ENTITY"),
        "heiko_curve_ambient_entities": _env("HEIKO_CURVE_AMBIENT_ENTITIES"),
        "heiko_curve_water_entities": _env("HEIKO_CURVE_WATER_ENTITIES"),
        "heiko_water_temp_entity": _env("HEIKO_WATER_TEMP_ENTITY"),
        "heiko_working_mode_entity": _env("HEIKO_WORKING_MODE_ENTITY"),
        "heiko_bootstrap_outdoor_entity": _env("HEIKO_BOOTSTRAP_OUTDOOR_ENTITY"),
        "heiko_water_setpoint_entity": _env("HEIKO_WATER_SETPOINT_ENTITY"),
        "heiko_curve_shift_entity": _env("HEIKO_CURVE_SHIFT_ENTITY"),
        "heiko_active_profile": _env("HEIKO_ACTIVE_PROFILE", "ekonomia"),
        "attic_ac_entity": _env("ATTIC_AC_ENTITY"),
        "attic_temp_entity": _env("ATTIC_TEMP_ENTITY"),
        "attic_door_entity": _env("ATTIC_DOOR_ENTITY"),
        "attic_window_entities": _env("ATTIC_WINDOW_ENTITIES"),
        "attic_vacation_entity": _env("ATTIC_VACATION_ENTITY"),
        "attic_pause_entity": _env("ATTIC_PAUSE_ENTITY"),
        "attic_presence_entity": _env("ATTIC_PRESENCE_ENTITY"),
        "attic_power_entity": _env("ATTIC_POWER_ENTITY"),
        "attic_energy_entity": _env("ATTIC_ENERGY_ENTITY"),
        "attic_active_profile": _env("ATTIC_ACTIVE_PROFILE", "ekonomia"),
        "notify_service": _env("NOTIFY_SERVICE"),
        "comfort_min_entities": _env("COMFORT_MIN_ENTITIES"),
        "advisor_lens": _env("ADVISOR_LENS", "żaden"),
        "advisor_notify_service": _env("ADVISOR_NOTIFY_SERVICE"),
        "advisor_anomaly_entities": _env("ADVISOR_ANOMALY_ENTITIES"),
        "advisor_link_path": _env("ADVISOR_LINK_PATH"),
    }
    for key in _BOOL_KEYS:
        opts[key] = _env_bool(key.upper(), False)
    for key in _FLOAT_KEYS:
        try:
            opts[key] = float(_env(key.upper(), "0") or 0)
        except ValueError:
            opts[key] = 0.0
    for key in _INT_KEYS:
        try:
            opts[key] = int(_env(key.upper(), "0") or 0)
        except ValueError:
            opts[key] = 0
    return opts


def main() -> None:
    _setup_logging()
    logger.info("Heiko Predictive Control %s startuje", __version__)

    db_path = _env("DB_PATH", "/data/heiko_predictive_control.db")
    conn = dbm.get_conn(db_path)
    dbm.migrate(conn)
    dbm.seed_from_options(conn, _options_from_env())
    engine.seed_builtin(conn)
    conn.close()

    def get_settings() -> dict:
        c = dbm.get_conn(db_path)
        try:
            return dbm.get_all_settings(c)
        finally:
            c.close()

    def set_setting(key: str, value) -> None:
        c = dbm.get_conn(db_path)
        try:
            dbm.set_setting(c, key, value)
        finally:
            c.close()

    mqtt_host = _env("MQTT_HOST", "core-mosquitto")
    mqtt_port = int(_env("MQTT_PORT", "1883") or 1883)
    mqtt_user = _env("MQTT_USER")
    mqtt_password = _env("MQTT_PASSWORD")
    if not mqtt_user:
        svc = ha_client.get_mqtt_service()
        if svc:
            mqtt_host = svc.get("host") or mqtt_host
            mqtt_port = int(svc.get("port") or mqtt_port)
            mqtt_user = svc.get("username") or ""
            mqtt_password = svc.get("password") or ""
            logger.info("MQTT: dane brokera z usługi Supervisora (%s)", mqtt_host)

    mqtt_pub = MQTTPublisher(host=mqtt_host, port=mqtt_port, user=mqtt_user,
                              password=mqtt_password, version=__version__)
    mqtt_pub.connect()

    workday_cache: dict = {}

    def is_workday(d) -> bool:
        """Dzień roboczy wg integracji workday (święta), z cache — dni się nie zmieniają, a doradca pyta o ~14 dób co godzinę."""
        if d not in workday_cache:
            verdict = ha_client.check_workday(d.isoformat())
            workday_cache[d] = default_is_workday(d) if verdict is None else verdict
        return workday_cache[d]

    def run_heiko() -> None:
        c = dbm.get_conn(db_path)
        try:
            settings = dbm.get_all_settings(c)
            now = datetime.now()
            heiko = cycle.run_heiko_cycle(c, settings, now)
            plan = dbm.get_setting(c, "heiko_plan") or {}
            summary = plan.get("summary") or {}
            model = floor_learn.load_model(c)
            comfort.comfort_alarm(c, settings, now)                  # tylko powiadomienie, bez zapisu do pompy
            comfort.standby_alarm(c, settings, now)                  # j.w.: Standby ≥ 3 h, dom stygnie
            try:
                pump_errors.check(c, settings, now)                  # j.w.: tylko powiadomienie o kodach błędów pompy
            except Exception:
                logger.exception("Alert błędów pompy nie powiódł się")
            try:
                day_anomaly.check(c, settings, now)                  # j.w.: tylko powiadomienie o anomalii zużycia doby
            except Exception:
                logger.exception("Alert anomalii doby nie powiódł się")
            recent = kpi.recent_kpi(c, now, settings.get("peak_baseline"))
            mqtt_pub.publish_values({
                "heiko_write_enabled": settings.get("heiko_enabled"),
                "heiko_active_profile": heiko.get("active_profile"),
                "heiko_setpoint_komfort": heiko.get("setpoint_komfort"),
                "heiko_setpoint_ekonomia": heiko.get("setpoint_ekonomia"),
                "heiko_savings_today_komfort": (summary.get("komfort") or {}).get("saving_pln"),
                "heiko_savings_today_ekonomia": (summary.get("ekonomia") or {}).get("saving_pln"),
                "heiko_savings_shift_komfort": (summary.get("komfort") or {}).get("saving_shift_pln"),
                "heiko_savings_shift_ekonomia": (summary.get("ekonomia") or {}).get("saving_shift_pln"),
                "heiko_model_k_loss": round(model.c, 4),
                "heiko_model_k_gain": round(model.g, 4),
                "heiko_model_tau": round(model.tau_h, 2),
                "heiko_model_rmse": model.rmse_c,
                "heiko_model_source": model.source,
                "heiko_min_room": heiko.get("min_room_c"),
                "heiko_fuse": plan.get("fuse_active", False),
                "heiko_water_setpoint": heiko.get("water_setpoint_c"),
                "heiko_reduced_state": {1: "aktywna", 0: "nieaktywna"}.get(heiko.get("reduced_active"), "nieznany"),
                "heiko_peak_share": None if not recent else round(recent["share"] * 100, 1),
                "heiko_peak_share_baseline": (None if not recent or recent["baseline_share"] is None
                                              else round(recent["baseline_share"] * 100, 1)),
                "last_cycle_ts": now.astimezone().isoformat(),   # HA odrzuca timestamp bez strefy
            })
        except Exception:
            logger.exception("Cykl pętli A (Heiko) nieudany")
        finally:
            c.close()

    def bootstrap_model() -> None:
        """Jednorazowo (do skutku) dopasuj model na LTS zeszłej zimy."""
        c = dbm.get_conn(db_path)
        try:
            if dbm.get_setting(c, "floor_bootstrap") is None:
                floor_learn.bootstrap(c, dbm.get_all_settings(c), datetime.now())
        except Exception:
            logger.exception("Bootstrap modelu podłogówki nieudany")
        finally:
            c.close()

    def peak_baseline() -> None:
        """Co godzinę: baza udziału szczytu z LTS ostatniego sezonu wg stref pv_roi (ciężka praca najwyżej raz na dobę)."""
        c = dbm.get_conn(db_path)
        try:
            kpi.ensure_peak_baseline(c, dbm.get_all_settings(c), datetime.now())
        except Exception:
            logger.exception("Baza udziału szczytu nieudana")
        finally:
            c.close()

    def refit_model() -> None:
        """Dobowe dopasowanie modelu na własnych cyklach (faza cienia)."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            floor_learn.refit_from_cycles(c, dbm.get_all_settings(c), now,
                                          excitation_since=experiments.last_inertia_start(c, now))
        except Exception:
            logger.exception("Dobowe dopasowanie modelu podłogówki nieudane")
        finally:
            c.close()

    def recheck_inertia() -> None:
        """Jednorazowo po starcie: przelicz ostatni test „Bezwładność” na jego oknie (wynik sprzed naprawy E1)."""
        c = dbm.get_conn(db_path)
        try:
            if experiments.recheck_inertia(c, dbm.get_all_settings(c), datetime.now()):
                logger.info("Test „Bezwładność” przeliczony ponownie na oknie testu")
        except Exception:
            logger.exception("Ponowne przeliczenie testu Bezwładność nieudane")
        finally:
            c.close()

    def run_telemetry() -> None:
        """Próbka telemetrii pompy + dziennik zmian parametrów (tylko odczyt z HA)."""
        c = dbm.get_conn(db_path)
        try:
            telemetry.run(c, dbm.get_all_settings(c), datetime.now())
        except Exception:
            logger.exception("Telemetria pompy nieudana")
        finally:
            c.close()

    def daily_summaries() -> None:
        """Streszczenia dobowe (sprężarka, CWU, HBH, P0, energia) z historii HA — brakujące doby z ostatnich 7."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            settings = dbm.get_all_settings(c)
            states = ha_client.get_all_states() or []
            for day in summaries.missing_days(c, now):
                done = summaries.store_day(c, settings, day, states, now)
                logger.info("Streszczenie doby %s: %s", day, sorted(done) or "brak danych")
        except Exception:
            logger.exception("Streszczenia dobowe nieudane")
        finally:
            c.close()

    def battery_mix_replay() -> None:
        """Jednorazowy replay składu baterii z recordera HA (E2), przed backfillami; tylko odczyt z HA."""
        c = dbm.get_conn(db_path)
        try:
            settings = dbm.get_all_settings(c)
            feed = tariff_feed.for_settings(c, settings)
            n = battery_replay.replay(c, settings, datetime.now(), ha_client.get_history, feed)
            logger.info("Replay składu baterii: zapisano %d wierszy", n)
        except Exception:
            logger.exception("Replay składu baterii nieudany")
        finally:
            c.close()

    def dhw_cycles_backfill() -> None:
        """Dziennik cykli CWU/AH (A2) — brakujące doby z zasięgu recordera (7 dni), zapis trwały."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            if not dbm.get_setting(c, battery_replay.DONE_KEY):
                logger.warning("Cykle CWU: replay składu baterii niewykonany, pomijam (rekordy dostałyby `unknown` na stałe)")
                return
            settings = dbm.get_all_settings(c)
            states = ha_client.get_all_states() or []
            for day in dhw_cycles.missing_days(c, now):
                stored = dhw_cycles.store_cycles(c, settings, day, states, now)
                logger.info("Cykle CWU doby %s: zapisano %d", day, stored)
        except Exception:
            logger.exception("Dziennik cykli CWU nieudany")
        finally:
            c.close()

    def attic_runs_backfill() -> None:
        """Dziennik runów klimatyzacji na poddaszu (A2) — brakujące doby z zasięgu recordera (7 dni), zapis trwały."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            if not dbm.get_setting(c, battery_replay.DONE_KEY):
                logger.warning("Runy AC: replay składu baterii niewykonany, pomijam (rekordy dostałyby `unknown` na stałe)")
                return
            settings = dbm.get_all_settings(c)
            states = ha_client.get_all_states() or []
            for day in attic_runs.missing_days(c, now):
                stored = attic_runs.store_runs(c, settings, day, states)
                logger.info("Runy AC doby %s: zapisano %d", day, stored)
        except Exception:
            logger.exception("Dziennik runów AC nieudany")
        finally:
            c.close()

    def heating_runs_backfill() -> None:
        """Dziennik runów podłogówki (E2) — brakujące doby z zasięgu recordera (7 dni), zapis trwały."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            if not dbm.get_setting(c, battery_replay.DONE_KEY):
                logger.warning("Runy ogrzewania: replay składu baterii niewykonany, pomijam (rekordy dostałyby `unknown` na stałe)")
                return
            settings = dbm.get_all_settings(c)
            states = ha_client.get_all_states() or []
            if not states:
                logger.warning("Runy ogrzewania: brak stanów HA, pomijam przebieg")
                return
            for day in heating_runs.missing_days(c, now):
                try:
                    stored = heating_runs.store_runs(c, settings, day, states)
                    logger.info("Runy ogrzewania doby %s: zapisano %d", day, stored)
                except Exception:
                    logger.exception("Runy ogrzewania doby %s nieudane", day)
        except Exception:
            logger.exception("Dziennik runów ogrzewania nieudany")
        finally:
            c.close()

    def run_advisor() -> None:
        """Doradca D2: analizatory -> propozycje w bazie -> powiadomienie. Tylko odczyt z HA, zero zapisów do pompy."""
        c = dbm.get_conn(db_path)
        try:
            states = ha_client.get_all_states()
            if not states:
                logger.warning("Doradca: brak stanów HA, pomijam przebieg")
                return
            info = advisor.run(c, dbm.get_all_settings(c), datetime.now(), states)
            logger.info("Doradca: %s", info)
        except Exception:
            logger.exception("Przebieg doradcy nieudany")
        finally:
            c.close()

    def run_tests() -> None:
        """Wykonawca testów D3a: kroki harmonogramu i zabezpieczenia uruchomionego testu."""
        c = dbm.get_conn(db_path)
        try:
            info = experiments.tick(c, dbm.get_all_settings(c), datetime.now())
            if info:
                logger.info("Test: %s", info)
        except Exception:
            logger.exception("Krok testu nieudany")
        finally:
            c.close()

    def effective_settings(c, now: datetime) -> dict:
        """Ustawienia z nakładką bieżącej doby testu A/B (`overrides` z definicji) — dla jobów G13 i tail_cut."""
        settings = engine.effective(c, dbm.get_all_settings(c), now)
        if settings.get("_overlay_rejected"):
            logger.warning("Nakładka testu: pominięto nieznane opcje %s", settings["_overlay_rejected"])
        return settings

    def run_g13_peak() -> None:
        """Tryb „Szczyt G13” (domyślnie wyłączony): przesunięcie krzywej w oknach 13–21 w dni robocze."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            info = g13_exec.run(c, effective_settings(c, now), now)
            if info is not None:
                logger.info("Szczyt G13: %s", info)
        except Exception:
            logger.exception("Krok trybu Szczyt G13 nieudany")
        finally:
            c.close()

    def run_vacation() -> None:
        """Tryb urlopowy (domyślnie wyłączony): krzywa obniżona o `vacation_curve_drop` (0–3) przez całą dobę."""
        c = dbm.get_conn(db_path)
        try:
            info = vacation_exec.run(c, dbm.get_all_settings(c), datetime.now())
            if info is not None:
                logger.info("Tryb urlopowy: %s", info)
        except Exception:
            logger.exception("Krok trybu urlopowego nieudany")
        finally:
            c.close()

    def run_weekly_report() -> None:
        """Raport tygodniowy (H4c): powiadomienie w poniedziałek od 8:00, raz na tydzień; tylko odczyt i `notify`."""
        c = dbm.get_conn(db_path)
        try:
            sent = weekly_report.run(c, dbm.get_all_settings(c), datetime.now())
            if sent is not None:
                logger.info("Raport tygodniowy wysłany")
        except Exception:
            logger.exception("Raport tygodniowy nieudany")
        finally:
            c.close()

    def run_tail_cut() -> None:
        """Odcinanie „ogona” grzania (domyślnie wyłączone): przełączenie Auto → CWU → Auto, co minutę."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            info = tail_cut.run(c, effective_settings(c, now), now)
            if info is not None:
                logger.info("Ogon grzania: %s", info)
        except Exception:
            logger.exception("Krok odcinania ogona grzania nieudany")
        finally:
            c.close()

    eta_tracker = dhw_eta.Tracker()
    eta_entities: dict = {"at": None, "ents": {}}

    def run_dhw_eta() -> None:
        """Co minutę: estymata końca grzania CWU → sensor `dhw_eta_end` (tylko odczyt)."""
        c = dbm.get_conn(db_path)
        try:
            now = datetime.now()
            if eta_entities["at"] is None or now - eta_entities["at"] > timedelta(hours=1):
                states = ha_client.get_all_states()
                if states:
                    eta_entities.update(at=now, ents=dhw_eta.resolve_entities(states))   # at także przy pustym wyniku: zrzut stanów najwyżej raz na godzinę
            if eta_entities["ents"]:
                dhw_eta.tick(c, dbm.get_all_settings(c), now, eta_tracker, eta_entities["ents"], mqtt_pub)
        except Exception:
            logger.exception("Estymata końca grzania CWU nieudana")
        finally:
            c.close()

    def refit_dhw_eta() -> None:
        """Nocne uczenie modelu estymaty i kalibracja (po zapisie cykli dnia)."""
        c = dbm.get_conn(db_path)
        try:
            dhw_eta.refit(c, datetime.now())
        except Exception:
            logger.exception("Uczenie estymaty końca grzania CWU nieudane")
        finally:
            c.close()

    def recover_tail_cut() -> None:
        """Restart add-onu w trakcie odcięcia (pompa w trybie CWU) — powrót do Auto."""
        c = dbm.get_conn(db_path)
        try:
            info = tail_cut.recover_on_start(c, dbm.get_all_settings(c), datetime.now())
            if info:
                logger.warning("Ogon grzania po restarcie: %s", info)
        except Exception:
            logger.exception("Powrót z odcięcia ogona po restarcie nieudany")
        finally:
            c.close()

    def recover_tests() -> None:
        """Test „w toku” sprzed restartu add-onu: po długiej przerwie (albo bez znacznika) powrót do wartości
        wyjściowej, po krótkiej o wznowieniu decyduje `run_tests`."""
        c = dbm.get_conn(db_path)
        try:
            info = experiments.recover_on_start(c, dbm.get_all_settings(c), datetime.now())
            if info:
                logger.warning("Test sprzed restartu: %s", info)
        except Exception:
            logger.exception("Powrót testu po restarcie nieudany")
        finally:
            c.close()

    def note_boot() -> None:
        """Przed schedulerem: przerwa w działaniu testu z zapisami (pierwszy `tick` nadpisałby znacznik)."""
        c = dbm.get_conn(db_path)
        try:
            experiments.note_boot(c, datetime.now())
        except Exception:
            logger.exception("Zapis przerwy testu po restarcie nieudany")
        finally:
            c.close()

    def run_attic() -> None:
        c = dbm.get_conn(db_path)
        try:
            settings = dbm.get_all_settings(c)
            now = datetime.now()
            is_workday = ha_client.get_bool_state("binary_sensor.workday")
            vacation_entity = settings.get("attic_vacation_entity")
            on_vacation = True if vacation.is_active(settings, now.date()) else (
                ha_client.get_bool_state(vacation_entity) if vacation_entity else False)
            attic = cycle.run_attic_cycle(c, settings, now, is_workday, on_vacation)
            today = dbm.attic_today_totals(c, now.date().isoformat())
            state = attic_mod.AtticState.from_dict(dbm.get_setting(c, "attic_ctrl_state"))
            planned = attic.get("planned_start")
            mqtt_pub.publish_values({
                "attic_write_enabled": settings.get("attic_enabled"),
                "attic_active_profile": attic.get("active_profile"),
                "attic_target_komfort": attic.get("setpoint_komfort"),
                "attic_target_ekonomia": attic.get("setpoint_ekonomia"),
                "attic_phase": attic.get("phase"),
                "attic_owned": state.owned,
                "attic_offset": round(state.offset_c, 2),
                "attic_heat_rate": round(state.heat_rate_c_h, 2),
                "attic_ac_setpoint_cmd": attic.get("ac_cmd_setpoint"),
                "attic_planned_start": (datetime.fromisoformat(planned).astimezone().isoformat()
                                        if planned else None),
                "attic_energy_today": round(today["kwh"], 3),
                "attic_cost_today": round(today["pln"], 2),
                "attic_last_cycle_ts": now.astimezone().isoformat(),
            })
        except Exception:
            logger.exception("Cykl pętli B (AC poddasza) nieudany")
        finally:
            c.close()

    initial = get_settings()
    scheduler = BackgroundScheduler(timezone=_env("TZ", "Europe/Warsaw"))
    scheduler.add_job(run_heiko, "interval", minutes=initial.get("cycle_interval_min") or 15,
                       next_run_time=datetime.now(), max_instances=1, coalesce=True)
    scheduler.add_job(run_attic, "interval", minutes=initial.get("attic_cycle_interval_min") or 5,
                       next_run_time=datetime.now(), max_instances=1, coalesce=True)
    scheduler.add_job(run_telemetry, "interval", minutes=initial.get("cycle_interval_min") or 15,
                       next_run_time=datetime.now() + timedelta(seconds=10), max_instances=1, coalesce=True)
    scheduler.add_job(daily_summaries, "cron", hour=0, minute=20, max_instances=1, coalesce=True)
    scheduler.add_job(run_weekly_report, "cron", minute=0, max_instances=1, coalesce=True)
    def startup_backfills() -> None:
        """Po starcie po kolei: replay składu baterii, potem streszczenia i backfille (korzystają ze składu)."""
        for job in (battery_mix_replay, daily_summaries, dhw_cycles_backfill, attic_runs_backfill, heating_runs_backfill):
            job()

    scheduler.add_job(startup_backfills, "date", run_date=datetime.now() + timedelta(seconds=30))
    scheduler.add_job(dhw_cycles_backfill, "cron", hour=0, minute=25, max_instances=1, coalesce=True)
    scheduler.add_job(attic_runs_backfill, "cron", hour=0, minute=30, max_instances=1, coalesce=True)
    scheduler.add_job(heating_runs_backfill, "cron", hour=0, minute=30, max_instances=1, coalesce=True)
    scheduler.add_job(run_advisor, "interval", hours=1, next_run_time=datetime.now() + timedelta(seconds=120),
                       max_instances=1, coalesce=True)
    scheduler.add_job(run_advisor, "cron", hour=0, minute=30, max_instances=1, coalesce=True)   # po streszczeniach dobowych
    scheduler.add_job(recover_tests, "date", run_date=datetime.now() + timedelta(seconds=15))
    scheduler.add_job(run_tests, "interval", minutes=5, next_run_time=datetime.now() + timedelta(seconds=30),
                       max_instances=1, coalesce=True)
    scheduler.add_job(run_g13_peak, "interval", minutes=5, next_run_time=datetime.now() + timedelta(seconds=45),
                       max_instances=1, coalesce=True)
    scheduler.add_job(run_vacation, "interval", minutes=5, next_run_time=datetime.now() + timedelta(seconds=55),
                       max_instances=1, coalesce=True)
    scheduler.add_job(run_tail_cut, "interval", minutes=1, next_run_time=datetime.now() + timedelta(seconds=50),
                       max_instances=1, coalesce=True)
    scheduler.add_job(recover_tail_cut, "date", run_date=datetime.now() + timedelta(seconds=17))
    scheduler.add_job(run_dhw_eta, "interval", minutes=1, next_run_time=datetime.now() + timedelta(seconds=35),
                       max_instances=1, coalesce=True)
    scheduler.add_job(refit_dhw_eta, "cron", hour=0, minute=40, max_instances=1, coalesce=True)
    scheduler.add_job(refit_dhw_eta, "date", run_date=datetime.now() + timedelta(seconds=25))
    scheduler.add_job(refit_model, "cron", hour=4, minute=30, max_instances=1, coalesce=True)
    scheduler.add_job(bootstrap_model, "date", run_date=datetime.now() + timedelta(seconds=20))
    scheduler.add_job(recheck_inertia, "date", run_date=datetime.now() + timedelta(seconds=40))
    scheduler.add_job(peak_baseline, "interval", hours=1, next_run_time=datetime.now() + timedelta(seconds=45),
                      max_instances=1, coalesce=True)
    note_boot()
    scheduler.start()

    # Układ domu z prywatnej konfiguracji HA (repo add-onu jest publiczne).
    house, house_warnings = layout.load_house(_env("HOUSE_LAYOUT_FILE"))
    logger.info("Układ domu: %s (%d pomieszczeń)", house.source, len(house.rooms))

    app = create_app(db_path=db_path, get_settings=get_settings,
                      set_setting=set_setting, house=house, house_warnings=house_warnings, is_workday=is_workday)
    logger.info("Web UI nasłuchuje na :8101 (ingress)")
    app.run(host="0.0.0.0", port=8101, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
