"""Alarm komfortu — WYŁĄCZNIE powiadomienie dla użytkownika (`notify`), nigdy zapis do
pompy. Najzimniejszy pokój stref dziennych poniżej minimum przez ≥ 30 min → jedno
powiadomienie na epizod; epizod kończy się, gdy pokój wróci powyżej minimum + margines.

Drugi alarm (`standby_alarm`): pompa stoi w Standby (`working_mode` = 0) ≥ 3 h, pokój ≤ cel − 1,0°C,
na zewnątrz < 5°C → jedno powiadomienie na epizod; koniec, gdy pompa wyjdzie ze Standby albo pokój
wróci do cel − 0,7°C. Też tylko powiadomienie."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from . import db as dbm
from . import ha_client
from . import vacation

logger = logging.getLogger(__name__)

ALARM_MINUTES = 30
RECOVERY_MARGIN_C = 0.3
_STATE_KEY = "heiko_comfort_alarm"

STANDBY_HOURS = 3
STANDBY_ROOM_DELTA_C = 1.0
STANDBY_OUTDOOR_MAX_C = 5.0
STANDBY_MAX_GAP_MIN = 20
_STANDBY_STATE_KEY = "heiko_standby_alarm"


def _split(raw) -> list[str]:
    return [e.strip() for e in str(raw or "").split(",") if e.strip()]


def min_room_entities(settings: dict, zones: list[str] | None = None) -> list[str]:
    """Pokoje liczone do MINIMUM komfortu (bezpiecznik planera, alarm, ocena propozycji doradcy).

    Wybór usera z Opcji (`comfort_min_entities`) zawężony do stref dziennych; puste albo bez wspólnej
    części ze strefami = wszystkie strefy, żeby literówka w ustawieniu nie zostawiła bezpiecznika bez
    pokoi. Średnia stref zawsze idzie ze wszystkich `day_zone_temp_entities`."""
    zones = list(zones) if zones is not None else _split(settings.get("day_zone_temp_entities"))
    chosen = [e for e in _split(settings.get("comfort_min_entities")) if e in zones]
    return chosen or zones


def room_min(settings: dict) -> float:
    return float(settings.get("heiko_room_min_c", 18.5))


def recent_rows(conn, now: datetime):
    since = (now - timedelta(minutes=ALARM_MINUTES + 10)).isoformat()
    return conn.execute(
        "SELECT ts, min_room_c, min_room_name, reduced_active FROM cycles "
        "WHERE loop = 'heiko' AND ts >= ? ORDER BY id", (since,)).fetchall()


def sustained_cold(rows, minimum: float) -> bool:
    """Najzimniejszy pokój poniżej minimum we wszystkich cyklach z ≥ 30 min (alarm i auto-przerwanie testu)."""
    if len(rows) < 3 or any(r["min_room_c"] is None or r["min_room_c"] >= minimum for r in rows):
        return False
    span = (datetime.fromisoformat(rows[-1]["ts"]) - datetime.fromisoformat(rows[0]["ts"])).total_seconds() / 60
    return span >= ALARM_MINUTES - 1


def comfort_alarm(conn, settings: dict, now: datetime, notify=ha_client.notify) -> str | None:
    """Zwraca "alarm" (wysłano/oznaczono nowy epizod), "koniec" albo None."""
    minimum = room_min(settings)
    rows = recent_rows(conn, now)
    state = dbm.get_setting(conn, _STATE_KEY) or {"active": False}
    if not rows:
        return None
    last = rows[-1]
    if state.get("active"):
        if last["min_room_c"] is not None and last["min_room_c"] >= minimum + RECOVERY_MARGIN_C:
            dbm.set_setting(conn, _STATE_KEY, {"active": False, "ended": now.isoformat(timespec="minutes")})
            return "koniec"
        return None
    if not sustained_cold(rows, minimum):
        return None
    msg = f"{last['min_room_name'] or 'Pokój'} ma {last['min_room_c']:.1f}°C (minimum {minimum:.1f}°C) od ponad {ALARM_MINUTES} min."
    if last["reduced_active"]:
        msg += " Ograniczona nastawa jest aktywna — rozważ jej wyłączenie na panelu pompy (menu 5.1)."
    service = settings.get("notify_service", "")
    if service and not notify(service, "Heiko Predictive: pokój za zimny", msg):
        logger.warning("Alarm komfortu: powiadomienie nie wyszło, ponowię przy następnym cyklu: %s", msg)
        return None
    dbm.set_setting(conn, _STATE_KEY, {"active": True, "since": rows[0]["ts"]})
    logger.warning("Alarm komfortu%s: %s", "" if service else " (brak notify_service, bez powiadomienia)", msg)
    return "alarm"


def standby_alarm(conn, settings: dict, now: datetime, notify=ha_client.notify) -> str | None:
    """Zwraca "alarm" (nowy epizod), "koniec" albo None (brak decyzji lub bez zmian)."""
    from . import tail_cut                     # późny import: tail_cut -> experiments -> comfort
    now_ts = int(now.timestamp())
    interval = int(settings.get("cycle_interval_min") or 15)        # co tyle powstają próbki i cykle
    gap_min = max(STANDBY_MAX_GAP_MIN, interval + 5)
    samples = conn.execute(
        "SELECT t.ts AS ts, t.value AS value FROM telemetry t JOIN telemetry_keys k ON k.id = t.key_id "
        "WHERE k.name = 'working_mode' AND t.ts >= ? AND t.ts <= ? ORDER BY t.ts DESC",
        (now_ts - (STANDBY_HOURS * 60 + gap_min) * 60, now_ts)).fetchall()
    if not samples or now_ts - samples[0]["ts"] > gap_min * 60:
        return None
    cycle = dbm.latest_cycle(conn, "heiko")
    if cycle is None or now - datetime.fromisoformat(cycle["ts"]) > timedelta(minutes=max(30, interval + 10)):
        return None
    room, outdoor = cycle["min_room_c"], cycle["outdoor_temp_c"]
    if room is None or outdoor is None:
        return None
    target = float(settings.get("heiko_room_target_c", 20.6))
    state = dbm.get_setting(conn, _STANDBY_STATE_KEY) or {"active": False}
    if samples[0]["value"] != 0:
        if state.get("active"):
            dbm.set_setting(conn, _STANDBY_STATE_KEY, {"active": False, "ended": now.isoformat(timespec="minutes")})
            return "koniec"
        return None
    if state.get("active"):
        if room >= target - STANDBY_ROOM_DELTA_C + RECOVERY_MARGIN_C:
            dbm.set_setting(conn, _STANDBY_STATE_KEY, {"active": False, "ended": now.isoformat(timespec="minutes")})
            return "koniec"
        return None
    first_ts = samples[0]["ts"]
    for prev, cur in zip(samples, samples[1:]):
        if cur["value"] != 0 or prev["ts"] - cur["ts"] > gap_min * 60:
            break
        first_ts = cur["ts"]
    if now_ts - first_ts < (STANDBY_HOURS * 60 - 1) * 60:
        return None
    if room > target - STANDBY_ROOM_DELTA_C or outdoor >= STANDBY_OUTDOOR_MAX_C:
        return None
    if (not settings.get("heiko_enabled") or vacation.is_active(settings, now.date())
            or tail_cut.holding(conn)):
        return None
    name = cycle["min_room_name"] or "Pokój"
    title = "Heiko Predictive: pompa stoi, dom stygnie"
    msg = (f"Pompa stoi w Standby od ponad {STANDBY_HOURS} h, {name} ma {room:.1f}°C (cel {target:.1f}°C), "
           f"na zewnątrz {outdoor:.1f}°C. Sprawdź na panelu pompy ikonę zegara i menu 8.02/8.03.")
    if not notify(settings.get("notify_service", ""), title, msg):
        logger.warning("Alarm Standby: powiadomienie nie wyszło, ponowię przy następnym cyklu: %s", msg)
        return None
    dbm.set_setting(conn, _STANDBY_STATE_KEY, {"active": True, "since": now.isoformat(timespec="minutes")})
    logger.warning("Alarm Standby: %s", msg)
    return "alarm"
