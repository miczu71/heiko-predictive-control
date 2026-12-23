"""Dane dodatkowe osi doby (`/api/day_extras`, tylko dziś): średnie godzinowe temperatury na zewnątrz i najzimniejszego
pokoju (recorder HA), produkcja PV ze statystyk i prognoza godzinowa. **Tylko odczyt**: zero zapisów do pompy i HA."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timezone

from . import comfort
from . import db as dbm

logger = logging.getLogger(__name__)

CACHE_TTL_S = 300
PV_FORECAST_DEFAULT = "sensor.solcast_pv_forecast_forecast_today"


def _points(rows) -> list[tuple[datetime, float | None]]:
    """Stany z recordera -> (czas, liczba); stan nienumeryczny = None (ten czas nie wchodzi do średniej)."""
    out = []
    for t, state in rows:
        try:
            v = float(state)
        except (TypeError, ValueError):
            v = None
        out.append((t, v if v is None or math.isfinite(v) else None))
    return sorted(out, key=lambda p: p[0])


def _hourly(points, day: date, now: datetime) -> dict[int, tuple[float, float]]:
    """{godzina lokalna: (h środka, średnia ważona czasem)}; w bieżącej godzinie liczy się przeżyta część."""
    tz = now.tzinfo
    now_utc = now.astimezone(timezone.utc)
    bounds = [datetime.combine(day, time(h), tz).astimezone(timezone.utc) for h in range(24)]
    out = {}
    for h, a in enumerate(bounds):
        b = min(bounds[h + 1], now_utc) if h < 23 else now_utc
        if b <= a:
            continue
        total = weight = 0.0
        for i, (t, v) in enumerate(points):
            until = points[i + 1][0] if i + 1 < len(points) else now_utc
            seconds = (min(until, b) - max(t, a)).total_seconds()
            if v is not None and seconds > 0:
                total += v * seconds
                weight += seconds
        if weight > 0:
            out[h] = (round(h + min(0.5, (b - a).total_seconds() / 7200), 4), total / weight)
    return out


def _room_name(entity: str, house, get_state) -> str:
    for room in house.rooms:
        if room.entity == entity:
            return room.label
    attrs = (get_state(entity) or {}).get("attributes") or {}
    return attrs.get("friendly_name") or entity


def _temps(settings: dict, house, now: datetime, get_state, get_history) -> tuple[dict, bool]:
    out = {"outdoor": [], "room": [], "room_name": None,
           "min_room_c": dbm.settings_float(settings, "g13_peak_min_room_c", 20.5)}
    outdoor = settings.get("outdoor_temp_entity") or ""
    rooms = comfort.min_room_entities(settings)
    entities = [e for e in (outdoor, *rooms) if e]
    if not entities:
        return out, True
    day = now.date()
    try:
        hist = get_history(entities, datetime.combine(day, time(), now.tzinfo).isoformat(), now.isoformat())
        if hist is None:
            return out, False
        out["outdoor"] = [[h, round(v, 2)] for h, v in _hourly(_points(hist.get(outdoor, [])), day, now).values()]
        coldest: dict[int, tuple[float, float]] = {}
        last: dict[str, float] = {}
        for entity in rooms:
            points = _points(hist.get(entity, []))
            values = [v for _, v in points if v is not None]
            if values:
                last[entity] = values[-1]
            for h, (mid, v) in _hourly(points, day, now).items():
                if h not in coldest or v < coldest[h][1]:
                    coldest[h] = (mid, v)
        out["room"] = [[mid, round(v, 2)] for _, (mid, v) in sorted(coldest.items())]
        if last:
            out["room_name"] = _room_name(min(last, key=last.get), house, get_state)
    except Exception:
        logger.warning("oś doby: temperatury niedostępne", exc_info=True)
        return out, False
    return out, True


def _actual(entity: str, now: datetime, get_statistics) -> tuple[list, bool]:
    try:
        start = datetime.combine(now.date(), time(), now.tzinfo)
        stats = get_statistics([entity], start.isoformat(), now.isoformat(), period="hour", types=("change",))
        if stats is None:
            return [], False
        out = []
        for row in stats.get(entity, []):
            t = datetime.fromtimestamp(row["start"] / 1000, now.tzinfo)
            if t.date() == now.date() and row.get("change") is not None:
                out.append([t.hour, round(row["change"], 3)])
    except Exception:
        logger.warning("oś doby: statystyki PV niedostępne", exc_info=True)
        return [], False
    return out, True


def _forecast(entity: str, now: datetime, get_state, is_missing) -> tuple[list | None, bool]:
    """Dzisiejsze godziny z atrybutu `detailedHourly`. Brak stanu to błąd (bez cache), chyba że `is_missing`
    potwierdzi, że encji po prostu nie ma."""
    try:
        state = get_state(entity)
        if state is None:
            return None, is_missing(entity)
        out = []
        for item in (state.get("attributes") or {}).get("detailedHourly") or []:
            t = datetime.fromisoformat(str(item["period_start"]))
            t = t.astimezone(now.tzinfo) if t.tzinfo else t
            if t.date() == now.date():
                out.append([t.hour, round(float(item["pv_estimate"]), 3)])
    except Exception:
        logger.warning("oś doby: prognoza PV nieczytelna", exc_info=True)
        return None, False
    return out or None, True


def build(settings: dict, house, now: datetime, get_state, get_history, get_statistics,
          is_missing=lambda entity: False) -> tuple[dict, bool]:
    """(dane, komplet). `now` ze strefą z ustawień; komplet = False po błędzie HA (nie cache'uj). Brak danych to pusta
    seria / None i etykieta w `unavailable`."""
    temps, complete = _temps(settings, house, now, get_state, get_history)
    unavailable = [] if temps["outdoor"] and temps["room"] else ["temperatury"]
    pv = None
    entity = settings.get("pv_energy_entity") or ""
    if entity:
        actual, ok_actual = _actual(entity, now, get_statistics)
        forecast, ok_forecast = _forecast(settings.get("pv_forecast_entity") or PV_FORECAST_DEFAULT, now, get_state,
                                          is_missing)
        complete = complete and ok_actual and ok_forecast
        pv = {"actual": actual, "forecast": forecast}
        if not actual:
            unavailable.append("PV")
        if forecast is None:
            unavailable.append("prognoza PV")
    return {"now": round(now.hour + now.minute / 60 + now.second / 3600, 4), "temps": temps, "pv": pv,
            "unavailable": unavailable}, complete
