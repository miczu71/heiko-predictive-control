"""Prognoza 24-72 h (E4) i alert „dom stygnie szybciej niż model” — WYŁĄCZNIE odczyt (baza, prognoza pogody z HA)
i powiadomienie (`notify`); żadnych zapisów do pompy.

`build`: dobowa prognoza pogody → stopniodni (HDD) jutra i najbliższych 7 dób × kWh/HDD sezonu (`season._rate`, ta
sama logika co kafel „Sezon”) → kWh i zł (cena `costs.pump_price`); `room_c` = temperatura pokoi jutro o 6:00 z
modelu podłogi (tylko gdy model jest nauczony). To SZACUNEK, nie rachunek.

`drift_check`: `cycles.model_err_c` to błąd prognozy jednego kroku (zmierzone − przewidziane, `cycle.py`), liczony od
zmierzonego stanu poprzedniego cyklu — więc SUMA błędów z ostatnich 3 h to skumulowane odchylenie rzeczywistości od
modelu (ujemna = dom stygnie szybciej, niż przewiduje model). Stan alertu `model_drift_alert` = {"active": bool}:
jedno powiadomienie na epizod, koniec epizodu = suma ≥ −próg."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import costs, day_anomaly, floor_learn, floor_model, ha_client, season, vacation
from . import db as dbm
from .day_summary import _tz
from .savings import MIN_TEMP_SAMPLES

logger = logging.getLogger(__name__)

STATE_KEY = "model_drift_alert"
DEFAULT_DRIFT_K = 1.5             # °C skumulowanego błędu modelu w oknie
DRIFT_WINDOW_H = 3
MIN_SAMPLE_SHARE = 0.8            # tyle oczekiwanych próbek z okna musi być, żeby oceniać dryf
DEFAULT_CYCLE_MIN = 15
WEEK_DAYS = 7
ROOM_HOUR = 6                     # „jutro 06:00”


def _result(status: str, reason: str | None = None, **kw) -> dict:
    return {"status": status, "reason": reason, "tomorrow": None, "week": None, **kw}


def _local(value, tz: ZoneInfo) -> datetime | None:
    """ISO z HA (ze strefą lub bez) → czas lokalny `tz` (naiwny czas traktowany jako lokalny)."""
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)


def _daily(items, tz: ZoneInfo) -> dict[date, float]:
    """Prognoza dobowa → {doba: średnia temperatura}; (temperature + templow) / 2, gdy jest templow."""
    out: dict[date, float] = {}
    for item in items or []:
        when = _local(item.get("datetime"), tz)
        try:
            hi = float(item.get("temperature"))
            lo = item.get("templow")
            mean = hi if lo is None else (hi + float(lo)) / 2
        except (TypeError, ValueError):
            continue
        if when is not None:
            out[when.date()] = mean
    return out


def _room_c(conn, settings: dict, now: datetime, tz: ZoneInfo, tomorrow: date, get_forecast) -> float | None:
    """Temperatura pokoi jutro o 6:00 z modelu podłogi; None, gdy model nienauczony albo brakuje danych."""
    model = floor_learn.load_model(conn)
    if model.rmse_c is None or model.source == floor_model.SOURCE_DEFAULT:
        return None
    row = conn.execute("SELECT indoor_temp_c, ts FROM cycles WHERE loop = 'heiko' AND indoor_temp_c IS NOT NULL "
                       "ORDER BY ts DESC LIMIT 1").fetchone()
    sp = conn.execute("SELECT COALESCE(plan_setpoint_c, water_setpoint_c) FROM cycles WHERE loop = 'heiko' "
                      "AND COALESCE(plan_setpoint_c, water_setpoint_c) IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
    if row is None or sp is None:
        return None
    seen = _same_clock(row[1], now)
    if seen is None or not (timedelta(0) <= now - seen <= timedelta(hours=1)):
        return None                      # stary odczyt pokoi — start symulacji byłby nieprawdziwy
    hourly = {}
    for item in get_forecast(settings.get("weather_entity", ""), "hourly") or []:
        when = _local(item.get("datetime"), tz)
        try:
            hourly[when.replace(minute=0, second=0, microsecond=0)] = float(item.get("temperature"))
        except (TypeError, ValueError, AttributeError):
            continue
    first = now.astimezone(tz).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    target = datetime.combine(tomorrow, datetime.min.time(), tz).replace(hour=ROOM_HOUR)
    steps = []
    t = first
    while t <= target:
        steps.append(hourly.get(t))
        t += timedelta(hours=1)
    if not steps or any(v is None for v in steps):
        return None
    temps, _ = model.simulate(float(row[0]), 0.0, steps, [float(sp[0])] * len(steps), 1.0)
    return round(temps[-1], 1)


def build(conn, settings: dict, now: datetime, get_forecast=ha_client.get_forecast) -> dict:
    """Kafel „Jutro”: HDD, kWh, zł i temperatura pokoi. Brak prognozy / poza sezonem / za mało dób → `status` ≠ "ok"."""
    tz_name, tz = _tz(settings)
    today = now.astimezone(tz).date()
    span = season._season(today)
    if span is None:
        return _result("za mało danych", "Poza sezonem grzewczym.")
    entity = settings.get("weather_entity", "")
    try:
        items = get_forecast(entity, "daily") if entity else None
    except Exception:
        logger.warning("Prognoza: usługa pogody zgłosiła błąd", exc_info=True)
        items = None
    fc = {d: t for d, t in _daily(items, tz).items() if d > today}
    tomorrow = today + timedelta(days=1)
    if tomorrow not in fc:
        return _result("brak prognozy", "brak prognozy")
    last = today - timedelta(days=1)
    report = costs.build(conn, settings, span[0], last, now, "day") if last >= span[0] else None
    if report is None:
        return _result("za mało danych", "Sezon dopiero się zaczął.")
    oldest = [date.fromisoformat(report["coverage"][n]["oldest"]) for n in ("floor", "dhw") if report["coverage"][n]["oldest"]]
    data_from = max([span[0], *oldest])
    temps: dict[date, float] = {}
    for b in report["buckets"]:
        d = date.fromisoformat(b["key"])
        mean, n = day_anomaly.day_mean_temp(conn, d, tz_name)
        if mean is not None and n >= MIN_TEMP_SAMPLES:
            temps[d] = mean
    rate, _, reason = season._rate(report["buckets"], temps, today, data_from)
    if rate is None:
        return _result("za mało danych", reason)
    price = costs.pump_price(conn, settings, now)

    def part(days: list[date]) -> dict:
        hdd = sum(season._hdd(fc[d]) for d in days)
        kwh = rate * hdd
        return {"days": len(days), "hdd": round(hdd, 1), "kwh": round(kwh, 2),
                "pln": None if price is None else round(kwh * price, 2)}

    week_days = [d for d in (tomorrow + timedelta(days=i) for i in range(WEEK_DAYS)) if d in fc]
    day = part([tomorrow])
    try:
        room = _room_c(conn, settings, now, tz, tomorrow, get_forecast)
    except Exception:
        logger.warning("Prognoza: temperatura pokoi z modelu nie powiodła się", exc_info=True)
        room = None
    tom = {"hdd": day["hdd"], "kwh": day["kwh"], "pln": day["pln"], "mean_c": round(fc[tomorrow], 1), "room_c": room}
    week = part(week_days)
    return _result("ok", None, tomorrow=tom, week={k: week[k] for k in ("days", "hdd", "kwh", "pln")})


def line(res: dict | None) -> str | None:
    """Jedna linia do raportu tygodniowego; None, gdy nie ma prognozy do pokazania."""
    w = res.get("week") if res and res.get("status") == "ok" else None
    if not w:
        return None
    pln = "" if w["pln"] is None else f", ok. {w['pln']:.0f} zł"
    return f"Prognoza na {w['days']} dób: ok. {w['kwh']:.0f} kWh{pln}."


def _threshold(settings: dict) -> float:
    try:
        return abs(float(settings.get("model_drift_k", DEFAULT_DRIFT_K)))
    except (TypeError, ValueError):
        logger.warning("Dryf modelu: nieprawidłowe model_drift_k=%r, używam %g", settings.get("model_drift_k"), DEFAULT_DRIFT_K)
        return DEFAULT_DRIFT_K


def _same_clock(value: str, now: datetime) -> datetime | None:
    """ts z bazy (naiwny czas lokalny add-onu albo ze strefą) sprowadzony do konwencji `now`."""
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if now.tzinfo is None:
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    return dt if dt.tzinfo else dt.replace(tzinfo=now.tzinfo)


def drift_check(conn, settings: dict, now: datetime, notify=ha_client.notify) -> dict | None:
    """Alert, gdy suma `model_err_c` z ostatnich 3 h < −`model_drift_k`; zwraca wynik tylko przy nowym powiadomieniu.
    Okno otwarte, urlop albo < 80% próbek → bez oceny i bez zmiany stanu epizodu."""
    since = now - timedelta(hours=DRIFT_WINDOW_H)
    tz = now.tzinfo or None
    if vacation.is_active(settings, (now.astimezone(tz) if tz else now).date()):
        return None
    opened = conn.execute("SELECT ts FROM cycles WHERE window_open = 1 ORDER BY ts DESC LIMIT 1").fetchone()
    if opened is not None:
        when = _same_clock(opened[0], now)
        if when is not None and when >= since:
            return None
    rows = conn.execute("SELECT ts, model_err_c FROM cycles WHERE loop = 'heiko' AND model_err_c IS NOT NULL "
                        "ORDER BY ts DESC LIMIT 200").fetchall()
    errs = []
    for r in rows:
        when = _same_clock(r[0], now)
        if when is not None and since <= when <= now:
            errs.append(r[1])
    try:
        interval = float(settings.get("cycle_interval_min") or DEFAULT_CYCLE_MIN)
    except (TypeError, ValueError):
        interval = DEFAULT_CYCLE_MIN
    if len(errs) < MIN_SAMPLE_SHARE * DRIFT_WINDOW_H * 60 / interval:
        return None
    total = sum(errs)
    threshold = _threshold(settings)
    active = bool((dbm.get_setting(conn, STATE_KEY) or {}).get("active"))
    if total >= -threshold:
        if active:
            dbm.set_setting(conn, STATE_KEY, {"active": False})
        return None
    if active:
        return None
    title = "Heiko: dom stygnie szybciej niż model"
    msg = (f"Przez ostatnie {DRIFT_WINDOW_H} h temperatura w domu spadła o {-total:.1f} °C więcej, niż przewiduje model "
           f"podłogówki (próg {threshold:g} °C). Sprawdź okna, wentylację i nastawy.")
    service = settings.get("notify_service", "")
    if not service:
        logger.warning("Dryf modelu: brak notify_service, bez powiadomienia (ponowię po ustawieniu usługi): %s", msg)
        return None
    if not notify(service, title, msg):
        logger.warning("Dryf modelu: powiadomienie nie wyszło, ponowię przy następnym przebiegu: %s", msg)
        return None
    dbm.set_setting(conn, STATE_KEY, {"active": True})
    logger.warning("Dryf modelu%s: %s", "" if service else " (brak notify_service, bez powiadomienia)", msg)
    return {"sum_c": round(total, 2), "samples": len(errs)}
