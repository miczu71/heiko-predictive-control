"""Degradacja COP tydzień do tygodnia i odszranianie — WYŁĄCZNIE odczyt telemetrii i powiadomienie (`notify`).
Indeks tygodnia = Σ COP / Σ ref(komórka): komórka = (klasa T zewn., pasmo T wody), ref = średni COP komórki z całej
historii (1,0 = typowo). Odszranianie to SZACUNEK (proxy), bo telemetria nie ma jawnego znacznika: tryb 2, sprężarka
pracuje, wentylator stoi, T zewn. < 7 °C; energia z `electrical_power` × odstęp próbek (W → kWh).
Stan alertu `cop_drop_alert` = {"active": bool}: jedno powiadomienie na epizod spadku, koniec epizodu = tydzień ≤ próg."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import analysis, costs
from . import db as dbm
from . import ha_client
from .kpi import outdoor_class

logger = logging.getLogger(__name__)

STATE_KEY = "cop_drop_alert"
DEFAULT_DROP_PCT = 15.0
MIN_DAYS = 5                      # minimum dób z próbkami w siatce, by tydzień dostał indeks
MIN_CELL_N = 5                    # komórki siatki z n < 5 pomijane (jak w `analysis.cop_grid`)
WATER_EDGES = (35, 45)            # pasma T wody jak domyślna siatka `cop_curve` (te same próbki `water_temperature`)
DEFROST_MAX_OUTDOOR_C = 7.0
EPISODE_GAP_S = 1200              # przerwa większa niż 20 min (próbki co 15 min) kończy epizod
SAMPLE_DT_S = 900                 # górny limit czasu przypisanego jednej próbce
PRICE_DAYS = 90
_KEYS = ("working_mode", "compressor_frequency", "fan_1_speed", "ambient_air_temperature", "electrical_power")


def _band(tw: float) -> str:
    lo, hi = WATER_EDGES
    return f"<{lo}" if tw < lo else (f"{lo}-{hi}" if tw < hi else f">={hi}")


def _monday(ts: int, tz: ZoneInfo) -> date:
    d = datetime.fromtimestamp(ts, tz).date()
    return d - timedelta(days=d.weekday())


def _defrost_episodes(conn, tz: ZoneInfo) -> list[tuple[date, float]]:
    """[(poniedziałek tygodnia startu epizodu, kWh epizodu)] — szacunek (proxy), patrz docstring modułu."""
    rows = conn.execute(
        """SELECT t.ts, k.name, t.value FROM telemetry t JOIN telemetry_keys k ON k.id = t.key_id
           WHERE k.name IN (%s) AND t.ts >= ? ORDER BY t.ts""" % ",".join("?" * len(_KEYS)),
        (*_KEYS, int(analysis.COP_SINCE.timestamp()))).fetchall()
    by_ts: dict[int, dict] = {}
    for ts, name, value in rows:
        by_ts.setdefault(int(ts), {})[name] = value
    stamps = [ts for ts in sorted(by_ts) if by_ts[ts].get("working_mode") is not None]
    episodes: list[tuple[date, float]] = []
    cur_start, cur_kwh, prev_ts = None, 0.0, None
    for i, ts in enumerate(stamps):
        v = by_ts[ts]
        proxy = (v.get("working_mode") == 2 and (v.get("compressor_frequency") or 0) > 0
                 and v.get("fan_1_speed") == 0 and v.get("ambient_air_temperature") is not None
                 and v["ambient_air_temperature"] < DEFROST_MAX_OUTDOOR_C)
        contiguous = prev_ts is not None and ts - prev_ts <= EPISODE_GAP_S
        if proxy and not (cur_start is not None and contiguous):
            if cur_start is not None:
                episodes.append((cur_start, cur_kwh))
            cur_start, cur_kwh = ts, 0.0
        elif not proxy and cur_start is not None:
            episodes.append((cur_start, cur_kwh))
            cur_start = None
        if proxy:
            nxt = stamps[i + 1] - ts if i + 1 < len(stamps) else SAMPLE_DT_S
            cur_kwh += (v.get("electrical_power") or 0.0) * min(nxt, SAMPLE_DT_S) / 3.6e6
        prev_ts = ts
    if cur_start is not None:
        episodes.append((cur_start, cur_kwh))
    return [(_monday(start, tz), kwh) for start, kwh in episodes]


def weekly(conn, tz: ZoneInfo, now: datetime, price: float | None = None) -> list[dict]:
    """Zakończone tygodnie ISO (lokalny `tz`): `index`, `days`, `drop_pct` vs tydzień wcześniej, `defrost` (szacunek)."""
    samples = analysis._telemetry_cop_samples(conn, "water_temperature")
    cells: dict[tuple, list[float]] = {}
    for _, cop, tw, to in samples:
        cells.setdefault((outdoor_class(to), _band(tw)), []).append(cop)
    ref = {c: sum(v) / len(v) for c, v in cells.items() if len(v) >= MIN_CELL_N}
    acc: dict[date, dict] = {}
    for ts, cop, tw, to in samples:
        r = ref.get((outdoor_class(to), _band(tw)))
        if r is None:
            continue
        w = acc.setdefault(_monday(ts, tz), {"cop": 0.0, "ref": 0.0, "days": set()})
        w["cop"] += cop
        w["ref"] += r
        w["days"].add(datetime.fromtimestamp(ts, tz).date())
    defrost: dict[date, list[float]] = {}
    for monday, kwh in _defrost_episodes(conn, tz):
        defrost.setdefault(monday, []).append(kwh)
    this_monday = now.astimezone(tz).date()
    this_monday -= timedelta(days=this_monday.weekday())
    out, index_by_week = [], {}
    for monday in sorted((set(acc) | set(defrost))):
        if monday >= this_monday:
            continue
        a = acc.get(monday)
        days = len(a["days"]) if a else 0
        index = round(a["cop"] / a["ref"], 3) if a and days >= MIN_DAYS and a["ref"] > 0 else None
        index_by_week[monday] = index
        prev = index_by_week.get(monday - timedelta(days=7))
        drop = round((prev - index) / prev * 100, 1) if index is not None and prev else None
        eps = defrost.get(monday, [])
        kwh = round(sum(eps), 3)
        iso = monday.isocalendar()
        out.append({"week": f"{iso[0]}-W{iso[1]:02d}", "from": monday.isoformat(), "index": index, "days": days,
                    "drop_pct": drop,
                    "defrost": {"episodes": len(eps), "kwh": kwh,
                                "cost_pln": round(kwh * price, 2) if price is not None else None}})
    return out


def pump_price(conn, settings: dict, now: datetime) -> float | None:
    """Średnia cena kWh pompy (podłoga + CWU) z ostatnich 90 dób — ta sama metoda co `season.py`; brak danych → None."""
    try:
        tz = ZoneInfo(settings.get("timezone") or analysis.DEFAULT_TZ)
        today = now.astimezone(tz).date()
        report = costs.build(conn, settings, today - timedelta(days=PRICE_DAYS), today - timedelta(days=1), now, "day")
        pump = [report["totals"][n] for n in ("floor", "dhw")]
        kwh = sum(t["kwh"] for t in pump)
        return sum(t["pln"] for t in pump) / kwh if kwh > 0 else None
    except Exception:
        logger.warning("COP: cena kWh pompy niedostępna, odszranianie bez kosztu", exc_info=True)
        return None


def _threshold(settings: dict) -> float:
    try:
        return float(settings.get("cop_drop_alert_pct", DEFAULT_DROP_PCT))
    except (TypeError, ValueError):
        logger.warning("COP: nieprawidłowe cop_drop_alert_pct=%r, używam %g", settings.get("cop_drop_alert_pct"), DEFAULT_DROP_PCT)
        return DEFAULT_DROP_PCT


def section(conn, settings: dict, now: datetime) -> dict | None:
    """Sekcja raportu „Analizy”; brak tygodni → None."""
    tz = ZoneInfo(settings.get("timezone") or analysis.DEFAULT_TZ)
    weeks = weekly(conn, tz, now, price=pump_price(conn, settings, now))
    if not weeks:
        return None
    return {"weeks": weeks[-12:], "threshold_pct": _threshold(settings), "proxy": True}


def check(conn, settings: dict, now: datetime, notify=ha_client.notify) -> dict | None:
    """Alert, gdy spadek ostatniego zakończonego tygodnia > próg; zwraca ten tydzień tylko przy nowym powiadomieniu."""
    tz = ZoneInfo(settings.get("timezone") or analysis.DEFAULT_TZ)
    weeks = weekly(conn, tz, now)
    last = weeks[-1] if weeks else None
    if not last or last["drop_pct"] is None:
        return None
    threshold = _threshold(settings)
    active = bool((dbm.get_setting(conn, STATE_KEY) or {}).get("active"))
    if last["drop_pct"] <= threshold:
        if active:
            dbm.set_setting(conn, STATE_KEY, {"active": False})
        return None
    if active:
        return None
    title = f"Heiko: spadek COP o {last['drop_pct']:.0f} %"
    msg = (f"Tydzień {last['week']}: indeks COP {last['index']:.2f} (1,00 = typowo), "
           f"spadek {last['drop_pct']:.1f} % wobec poprzedniego tygodnia (próg {threshold:g} %).")
    service = settings.get("notify_service", "")
    if service and not notify(service, title, msg):
        logger.warning("Spadek COP: powiadomienie nie wyszło, ponowię przy następnym przebiegu: %s", msg)
        return None
    dbm.set_setting(conn, STATE_KEY, {"active": True})
    logger.warning("Spadek COP%s: %s", "" if service else " (brak notify_service, bez powiadomienia)", msg)
    return last
