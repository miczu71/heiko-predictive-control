"""Raport tygodniowy (H4c, `docs/PLAN_H4c.md`): w poniedziałek od 8:00 jedno powiadomienie o poprzednim tygodniu
(zużycie, stopniodnie, tania strefa, poddasze) z nawiasem na tydzień wcześniej. **Tylko odczyt** pompy i HA; zapisuje
wyłącznie znacznik wysyłki w `settings` bazy."""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from . import costs, floor_learn, forecast_view, ha_client, savings, season, tariff_feed
from . import db as dbm
from .day_summary import _tz

logger = logging.getLogger(__name__)

STATE_KEY = "weekly_report_state"
SEND_HOUR = 8
NON_CHEAP_ZONES = frozenset({"all", "no_tariff"})     # nie wchodzą do mianownika udziału taniej strefy


def _kwh(v: float) -> str:
    return f"{round(v)} kWh"


def _pln(v: float) -> str:
    return f"{round(v)} zł"


def _dec(v: float) -> str:
    return f"{v:.2f}".replace(".", ",")


def _pct(v: float) -> str:
    return f"{round(v * 100)}%"


def _kwh_hdd(buckets: list[dict], temps: dict[date, float]) -> tuple[float | None, str | None]:
    """Σ kWh / Σ stopniodni po dobach z temperaturą i kWh > 0. Powód braku wyniku: `no_temp` (brak temperatur),
    `zero_hdd` (temperatury są, Σ stopniodni = 0 — ciepły tydzień), inaczej None."""
    kwh_sum = hdd_sum = 0.0
    counted = 0
    for b in buckets:
        kwh = b["total"]["kwh"]
        temp = temps.get(date.fromisoformat(b["key"]))
        if temp is None or kwh <= 0:
            continue
        counted += 1
        kwh_sum += kwh
        hdd_sum += season._hdd(temp)
    if hdd_sum > 0:
        return kwh_sum / hdd_sum, None
    return None, ("zero_hdd" if counted else "no_temp")


def _cheap(zones: dict[str, dict]) -> float | None:
    """Udział kWh stref spoza `KNOWN_PEAK_ZONES`; None bez innych stref niż `all`/`no_tariff` (G11)."""
    named = {n: z["kwh"] for n, z in zones.items() if n not in NON_CHEAP_ZONES}
    total = sum(named.values())
    if not named or total <= 0:
        return None
    return sum(k for n, k in named.items() if n not in tariff_feed.KNOWN_PEAK_ZONES) / total


def _summary(report: dict, temps: dict[date, float]) -> dict:
    tot = report["totals"]
    kwh_hdd, hdd_reason = _kwh_hdd(report["buckets"], temps)
    return {"kwh": tot["total"]["kwh"], "pln": tot["total"]["pln"],
            "ac_kwh": tot["ac"]["kwh"], "ac_pln": tot["ac"]["pln"],
            "days": sum(1 for b in report["buckets"] if b["total"]["kwh"] > 0),
            "kwh_hdd": kwh_hdd, "hdd_reason": hdd_reason,
            "cheap": _cheap(tot["total"]["zones"])}


def _hdd_text(s: dict) -> str:
    if s["kwh_hdd"] is not None:
        return f"{_dec(s['kwh_hdd'])} kWh"
    return "bez grzania (0 stopniodni)" if s.get("hdd_reason") == "zero_hdd" else "brak danych"


def _line(label: str, value: str | None, prev: str | None) -> str | None:
    if value is None:
        return None
    return f"{label}: {value}" + (f" (poprzednio {prev})" if prev is not None else "")


def _message(cur: dict, prev: dict | None, savings_line: str | None = None,
             forecast_line: str | None = None) -> str:
    p = prev
    lines = [
        _line("Zużycie", f"{_kwh(cur['kwh'])}, {_pln(cur['pln'])}",
              None if p is None else f"{_kwh(p['kwh'])}, {_pln(p['pln'])}"),
        _line("Na stopniodzień", _hdd_text(cur), None if p is None or p["kwh_hdd"] is None else _dec(p["kwh_hdd"])),
        _line("Tania strefa", None if cur["cheap"] is None else _pct(cur["cheap"]),
              None if p is None or p["cheap"] is None else _pct(p["cheap"])),
        _line("Poddasze", f"{_kwh(cur['ac_kwh'])}, {_pln(cur['ac_pln'])}",
              None if p is None else f"{_kwh(p['ac_kwh'])}, {_pln(p['ac_pln'])}"),
    ]
    out = [line for line in lines if line is not None]
    if savings_line:
        out.append(savings_line)
    if forecast_line:
        out.append(forecast_line)
    if cur["days"] < 7:
        out.append(f"Dane z {cur['days']}/7 dób.")
    if p is not None and p["days"] < 7:
        out.append(f"Poprzedni tydzień: dane z {p['days']}/7 dób.")
    return "\n".join(out)


def _temps(outdoor: str, start: date, end: date, tz, get_statistics) -> dict[date, float]:
    """Średnie dobowe temperatury zewnętrznej z LTS za [start, end); pusty dict bez czujnika lub przy braku LTS."""
    if not outdoor:
        return {}
    stats = get_statistics([outdoor], datetime.combine(start, time(0), tz).isoformat(),
                           datetime.combine(end, time(0), tz).isoformat(), period="day")
    if not stats:
        return {}
    return season._by_day(stats.get(outdoor, []), "mean", tz)


def run(conn, settings: dict, now: datetime, notify=ha_client.notify,
        get_statistics=ha_client.get_statistics) -> str | None:
    """`"sent"` po udanej wysyłce; inaczej None (poza sezonem, przed 8:00, już wysłane w tym tygodniu, brak danych,
    nieudana wysyłka — wtedy bez znacznika, więc ponowienie przy następnym przebiegu)."""
    _, tz = _tz(settings)
    local = now.astimezone(tz)
    if season._season(local.date()) is None:
        return None
    this_mon = local.date() - timedelta(days=local.weekday())
    if local < datetime.combine(this_mon, time(SEND_HOUR), tz):
        return None
    if (dbm.get_setting(conn, STATE_KEY) or {}).get("week") == this_mon.isoformat():
        return None
    if not settings.get("notify_service"):
        return None                        # nie ma dokąd wysłać: bez zapytań do HA co godzinę

    cur_a, cur_b = this_mon - timedelta(days=7), this_mon - timedelta(days=1)
    prev_a, prev_b = this_mon - timedelta(days=14), this_mon - timedelta(days=8)
    outdoor = floor_learn.outdoor_entity(settings)
    temps = _temps(outdoor, prev_a, this_mon, tz, get_statistics)
    cur = _summary(costs.build(conn, settings, cur_a, cur_b, local, "day"), temps)
    if cur["days"] == 0:
        return None
    prev = _summary(costs.build(conn, settings, prev_a, prev_b, local, "day"), temps)
    if prev["days"] == 0:
        prev = None

    try:
        savings_line = savings.line(savings.build(conn, settings, local))
    except Exception:
        logger.warning("Raport tygodniowy: rozliczenie oszczędności trybów nie powiodło się", exc_info=True)
        savings_line = None

    try:
        forecast_line = forecast_view.line(forecast_view.build(conn, settings, local))
    except Exception:
        logger.warning("Raport tygodniowy: prognoza nie powiodła się", exc_info=True)
        forecast_line = None

    title = f"Heiko Predictive: raport tygodniowy {cur_a:%d.%m}–{cur_b:%d.%m}"
    if not notify(settings.get("notify_service", ""), title, _message(cur, prev, savings_line, forecast_line)):
        logger.warning("Raport tygodniowy: powiadomienie nie wyszło (notify_service=%r)", settings.get("notify_service"))
        return None
    dbm.set_setting(conn, STATE_KEY, {"week": this_mon.isoformat()})
    return "sent"
