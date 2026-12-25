"""Anomalia zużycia doby — WYŁĄCZNIE powiadomienie (`notify`), nigdy zapis do pompy.
Model: kWh doby / HDD (HDD = max(0, HEATING_MAX_OUTDOOR_C − średnia T zewn. doby)); stawka = mediana z ostatnich
30 dób przed oceną (bez dób z testem zapisu). Alarm, gdy wczorajsze zużycie przekracza model o `day_anomaly_pct` %.
Stan `day_anomaly_state` = {"last_day": "YYYY-MM-DD"}: każda doba oceniana raz (brak zapisu = próba przy kolejnym cyklu)."""
from __future__ import annotations

import json
import logging
import statistics
from datetime import date, datetime, timedelta

from . import db as dbm
from . import ha_client, vacation
from .floor_learn import HEATING_MAX_OUTDOOR_C
from .summaries import day_bounds

logger = logging.getLogger(__name__)

STATE_KEY = "day_anomaly_state"
RETRY_KEY = "day_anomaly_retry"
RETRY_S = 3600
AMBIENT_KEY = "ambient_air_temperature"
MIN_HOUR = 6                 # przed 06:00 doba w daily_summary/telemetrii jeszcze niekompletna
MIN_HDD = 3.0
MIN_SAMPLES = 80
BASELINE_DAYS = 30
MIN_BASELINE = 14
ANOMALY_PCT = 30.0


def _is_test_day(conn, day: date) -> bool:
    """Doba z zapisem testowym do pompy albo leżąca między startem a końcem testu (w toku: bez końca)."""
    iso = day.isoformat()
    if conn.execute("SELECT 1 FROM pump_writes WHERE test_id IS NOT NULL AND substr(ts, 1, 10) = ? LIMIT 1",
                    (iso,)).fetchone():
        return True
    return conn.execute("SELECT 1 FROM tests WHERE substr(started, 1, 10) <= ? "
                        "AND ? <= substr(COALESCE(ended, '9999'), 1, 10) LIMIT 1", (iso, iso)).fetchone() is not None


def day_mean_temp(conn, day: date, tz: str) -> tuple[float | None, int]:
    """(średnia T zewn. doby lokalnej, liczba próbek) z telemetrii (ts = sekundy UTC)."""
    start, end = day_bounds(day, tz)
    row = conn.execute(
        """SELECT AVG(t.value), COUNT(t.value)
           FROM telemetry t JOIN telemetry_keys k ON k.id = t.key_id AND k.name = ?
           WHERE t.ts >= ? AND t.ts < ? AND t.value IS NOT NULL""",
        (AMBIENT_KEY, int(start.timestamp()), int(end.timestamp()))).fetchone()
    n = row[1] or 0
    return (row[0] if n else None), n


def _day_kwh(conn, day: date) -> float | None:
    row = conn.execute("SELECT data FROM daily_summary WHERE day = ? AND topic = 'energy'", (day.isoformat(),)).fetchone()
    if row is None:
        return None
    try:
        kwh = json.loads(row[0]).get("kwh")
    except (TypeError, ValueError, AttributeError):
        return None
    return float(kwh) if isinstance(kwh, (int, float)) else None


def _day_profile(conn, day: date, tz: str) -> dict | None:
    """Doba nadająca się do modelu: kWh > 0, ≥ MIN_SAMPLES próbek, HDD ≥ MIN_HDD, bez testu zapisu."""
    kwh = _day_kwh(conn, day)
    if kwh is None or kwh <= 0 or _is_test_day(conn, day):
        return None
    mean, n = day_mean_temp(conn, day, tz)
    if mean is None or n < MIN_SAMPLES:
        return None
    hdd = max(0.0, HEATING_MAX_OUTDOOR_C - mean)
    if hdd < MIN_HDD:
        return None
    return {"kwh": kwh, "hdd": hdd, "mean": mean, "n": n}


def baseline_rate(conn, day: date, tz: str, days: int = BASELINE_DAYS) -> tuple[float | None, int]:
    """(mediana kWh/HDD z `days` dób kalendarzowych przed `day`, liczba użytych dób)."""
    rates = []
    for i in range(1, days + 1):
        p = _day_profile(conn, day - timedelta(days=i), tz)
        if p is not None:
            rates.append(p["kwh"] / p["hdd"])
    if not rates:
        return None, 0
    return statistics.median(rates), len(rates)


def _save(conn, day: date) -> None:
    dbm.set_setting(conn, STATE_KEY, {"last_day": day.isoformat()})


def _retry_later(conn, day: date, now: datetime) -> None:
    """Ponowna ocena nie częściej niż co godzinę (baza 30 dób to ~150 zapytań); osobny klucz, `last_day` bez zmian."""
    dbm.set_setting(conn, RETRY_KEY, {"day": day.isoformat(), "at": now.timestamp() + RETRY_S})


def check(conn, settings: dict, now: datetime, notify=ha_client.notify) -> dict | None:
    """Ocena wczorajszej doby. Zwraca {"day", "kwh", "expected_kwh", "pct"} przy alarmie, w przeciwnym razie None."""
    try:
        pct = float(settings.get("day_anomaly_pct", ANOMALY_PCT))
    except (TypeError, ValueError):
        logger.warning("Anomalia doby: nieprawidłowe day_anomaly_pct=%r, używam %g", settings.get("day_anomaly_pct"), ANOMALY_PCT)
        pct = ANOMALY_PCT
    if pct <= 0 or now.hour < MIN_HOUR:
        return None
    day = now.date() - timedelta(days=1)
    if (dbm.get_setting(conn, STATE_KEY) or {}).get("last_day") == day.isoformat():
        return None
    tz = settings.get("timezone") or "Europe/Warsaw"
    if vacation.is_active(settings, day) or vacation.is_active(settings, now.date()) or _is_test_day(conn, day):
        _save(conn, day)
        return None
    profile = _day_profile(conn, day, tz)
    if profile is None:
        logger.info("Anomalia doby %s: pominięta (brak kWh/próbek temperatury, HDD < %g albo doba testowa)", day, MIN_HDD)
        _save(conn, day)
        return None
    kwh, hdd, mean = profile["kwh"], profile["hdd"], profile["mean"]
    retry = dbm.get_setting(conn, RETRY_KEY) or {}
    if retry.get("day") == day.isoformat() and now.timestamp() < retry.get("at", 0):
        return None
    rate, nb = baseline_rate(conn, day, tz)
    if rate is None or nb < MIN_BASELINE:
        logger.info("Anomalia doby %s: za mało dób bazy (%d), kolejna próba za godzinę", day, nb)
        _retry_later(conn, day, now)
        return None
    expected = rate * hdd
    over = (kwh / expected - 1.0) * 100.0
    if over <= pct:
        _save(conn, day)
        return None
    title = f"Heiko: zużycie doby +{round(over)} % ponad model"
    msg = f"Doba {day.isoformat()}: {kwh:.1f} kWh, model {expected:.1f} kWh, średnia T zewn. {mean:.1f} °C"
    service = settings.get("notify_service", "")
    if service and not notify(service, title, msg):
        logger.warning("Anomalia doby: powiadomienie nie wyszło, ponowię za godzinę: %s", msg)
        _retry_later(conn, day, now)
        return None
    _save(conn, day)
    logger.warning("Anomalia doby%s: %s", "" if service else " (brak notify_service, bez powiadomienia)", msg)
    return {"day": day.isoformat(), "kwh": kwh, "expected_kwh": expected, "pct": over}
