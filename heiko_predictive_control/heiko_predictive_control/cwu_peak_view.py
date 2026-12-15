"""Kafel „CWU a szczyt G13” — widok dla pulpitu, tylko odczyt: czy cykle CWU startują w szczycie wieczornym
(`evening_peak`), ile energii i kosztu w nim zużyły oraz jaka była histereza CWU (`dhw_restart_dt`) w ostatnich 7 dobach.
Histerezą steruje automatyzacja HA `cwu_poza_szczytem_g13`; add-on jej nie zapisuje, tylko pokazuje skutek."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from . import dhw_cycles, g13_peak, tariff_feed
from .summaries import day_bounds

PEAK_ZONE = g13_peak.PEAK_ZONE
WEEK_DAYS = 7
RESTART_KEY = "dhw_restart_dt"
# Wartości ΔT ustawiane przez automatyzację HA `cwu_poza_szczytem_g13` (to jedyne powielenie jej reguły):
RESTART_DT_BLOCK = 15.0        # w szczycie: start CWU dopiero po spadku o 15 K
RESTART_DT_BOOST = 2.0         # od 14:30 przed szczytem: dogrzewanie przy najmniejszym spadku
PV_TYPE = "nadwyżka PV"        # dhw_cycles._classify


def _label(value: float | None) -> str | None:
    if value is None:
        return None
    if value >= RESTART_DT_BLOCK:
        return "blokada szczytu"
    if value <= RESTART_DT_BOOST:
        return "dogrzewanie"
    return "normalnie"


def _num(raw) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _utc(ts: str) -> datetime:
    when = datetime.fromisoformat(ts)
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when.astimezone(timezone.utc)


def _changes(conn, since: datetime) -> list[tuple[datetime, float]]:
    """Zmiany histerezy CWU z `param_changes` od `since` plus ostatnia sprzed niej (wartość przenoszona), rosnąco; wiersze bez liczby pomijane."""
    out = []
    since_ts = since.astimezone(timezone.utc).isoformat()
    rows = list(conn.execute("SELECT ts, new FROM param_changes WHERE key = ? AND ts >= ?", (RESTART_KEY, since_ts)))
    rows += conn.execute("SELECT ts, new FROM param_changes WHERE key = ? AND ts < ? ORDER BY ts DESC LIMIT 1", (RESTART_KEY, since_ts))
    for row in rows:
        value = _num(row["new"])
        if value is not None:
            out.append((_utc(row["ts"]), value))
    return sorted(out)


def _dt_range(changes: list[tuple[datetime, float]], start: datetime, end: datetime) -> tuple[float | None, float | None]:
    """Min i max histerezy w [start, end): wartość obowiązująca od początku doby (ostatnia zmiana przed nią) i zmiany w dobie."""
    values = [v for t, v in changes if t < start][-1:] + [v for t, v in changes if start <= t < end]
    return (min(values), max(values)) if values else (None, None)


def _day(day: date, start: datetime, end: datetime, cycles: list[dict], changes: list[tuple[datetime, float]], feed) -> dict:
    window = g13_peak.window_from_feed(feed, day)
    peak = [c for c in cycles if c.get("zone") == PEAK_ZONE]
    kwh = pln = 0.0
    for c in cycles:
        zone = (c.get("zones") or {}).get(PEAK_ZONE)
        if zone:
            kwh += zone.get("kwh") or 0.0
            pln += zone.get("pln") or 0.0
    dt_min, dt_max = _dt_range(changes, start, end)
    return {
        "date": day.isoformat(),
        "workday": None if window is None else not window.empty,       # None = brak harmonogramu, False = brak szczytu
        "cycles": len(cycles),
        "peak_starts": len(peak),
        "peak_kwh": round(kwh, 2), "peak_pln": round(pln, 2),
        "peak_water_start_c": peak[0].get("water_start_c") if peak else None,
        "pv_cycles": sum(1 for c in cycles if c.get("type") == PV_TYPE),
        "dt_min": dt_min, "dt_max": dt_max,
    }


def build(conn, settings: dict, now: datetime) -> dict:
    today = now.date()
    tz_name = settings.get("timezone") or "Europe/Warsaw"
    first = today - timedelta(days=WEEK_DAYS - 1)
    cycles = dhw_cycles.load_range(conn, day_bounds(first, tz_name)[0], day_bounds(today, tz_name)[1])
    feed = tariff_feed.for_settings(conn, settings)
    changes = _changes(conn, day_bounds(first, tz_name)[0])
    days = []
    for i in range(WEEK_DAYS):
        day = first + timedelta(days=i)
        start, end = day_bounds(day, tz_name)
        of_day = [c for c in cycles if start <= _utc(c["start"]) < end]
        days.append(_day(day, start, end, of_day, changes, feed))
    workdays = [d for d in days if d["workday"]]
    current = changes[-1] if changes else None
    return {
        "restart_dt": None if current is None else {
            "value": current[1], "label": _label(current[1]),
            "since": current[0].isoformat()},
        "days": days,
        "week": {
            "cycles": sum(d["cycles"] for d in days), "peak_starts": sum(d["peak_starts"] for d in days),
            "peak_kwh": round(sum(d["peak_kwh"] for d in days), 2), "peak_pln": round(sum(d["peak_pln"] for d in days), 2),
            "pv_cycles": sum(d["pv_cycles"] for d in days),
            "workdays": len(workdays), "peak_start_days": sum(1 for d in workdays if d["peak_starts"]),
        },
    }
