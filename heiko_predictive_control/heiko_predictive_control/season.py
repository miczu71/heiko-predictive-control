"""Kafel „Sezon” (H4b, `docs/PLAN_H4b.md`): kWh / zł od 15.10 z kosztów, szacunek do 15.04 ze stopniodni (pogoda
z zeszłej zimy) i porównanie zużycia pompy z rokiem wcześniej (LTS). **Tylko odczyt**: zero zapisów do pompy, HA i bazy."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Callable

from . import costs, floor_learn, ha_client
from .analysis import _balance_fit
from .day_summary import _tz

logger = logging.getLogger(__name__)

SEASON_START = (10, 15)                # (miesiąc, dzień) — obie granice włącznie
SEASON_END = (4, 15)
MIN_DAYS = 14                          # tyle pełnych dób wymaga prognoza i porównanie
MIN_TEMP_COVERAGE = 0.9                # część pozostałych dni sezonu z temperaturą z zeszłej zimy


def _season(today: date) -> tuple[date, date] | None:
    """(początek, koniec) sezonu obejmującego `today` albo None poza sezonem."""
    if (today.month, today.day) >= SEASON_START:
        year = today.year
    elif (today.month, today.day) <= SEASON_END:
        year = today.year - 1
    else:
        return None
    return date(year, *SEASON_START), date(year + 1, *SEASON_END)


def _year_back(day: date) -> date:
    """Ta sama data rok wcześniej (29.02 → 28.02)."""
    if (day.month, day.day) == (2, 29):
        return date(day.year - 1, 2, 28)
    return day.replace(year=day.year - 1)


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def _by_day(rows: list[dict], field: str, tz) -> dict[date, float]:
    """Wiersze LTS (`start` w ms UTC) → {doba lokalna: wartość pola}."""
    return {datetime.fromtimestamp(r["start"] / 1000, tz).date(): r[field] for r in rows if r.get(field) is not None}


def _hdd(mean_c: float) -> float:
    return max(0.0, floor_learn.HEATING_MAX_OUTDOOR_C - mean_c)


def _pct(now: float | None, prev: float | None) -> float | None:
    """Zmiana w % względem `prev` (dodatnia = więcej)."""
    if now is None or not prev:
        return None
    return round((now / prev - 1) * 100, 1)


def _rate(buckets: list[dict], temps: dict[date, float], today: date,
          data_from: date) -> tuple[float | None, int, str | None]:
    """(kWh na stopniodzień, liczba użytych dób, None) albo (None, n, powód). `buckets` to doby z `costs.build`."""
    past = [(date.fromisoformat(b["key"]), b["total"]) for b in buckets if b["key"] < today.isoformat()]
    # doba bez rekordów to dziura w danych, nie zerowe zużycie
    paired = [(part["kwh"], _hdd(temps[d])) for d, part in past if d >= data_from and d in temps and part["kwh"] > 0]
    if len(paired) < MIN_DAYS:
        return None, len(paired), f"Za mało pełnych dób z temperaturą i zużyciem: {len(paired)} z wymaganych {MIN_DAYS}."
    hdd_sum = sum(h for _, h in paired)
    if hdd_sum <= 0:
        return None, len(paired), "Brak stopniodni w zebranych dobach (było zbyt ciepło)."
    return sum(k for k, _ in paired) / hdd_sum, len(paired), None


def _forecast(buckets: list[dict], temps: dict[date, float], today: date, end: date,
              data_from: date) -> tuple[dict | None, str | None]:
    """(prognoza, None) albo (None, powód). `buckets` to doby z `costs.build`."""
    past = [(date.fromisoformat(b["key"]), b["total"]) for b in buckets if b["key"] < today.isoformat()]
    rate, used, reason = _rate(buckets, temps, today, data_from)
    if rate is None:
        return None, reason
    rest = _days(today, end)
    known = [_hdd(temps[d]) for d in map(_year_back, rest) if d in temps]
    if len(known) < MIN_TEMP_COVERAGE * len(rest):
        return None, "Za mało temperatur z zeszłej zimy dla pozostałej części sezonu."
    rest_kwh = rate * sum(known) / len(known) * len(rest)
    kwh = sum(part["kwh"] for _, part in past)
    pln = sum(part["pln"] for _, part in past)
    return {"kwh_total": round(kwh + rest_kwh, 3), "pln_total": round(pln + rest_kwh * pln / kwh, 2),
            "kwh_hdd": round(rate, 3), "days_used": used}, None


def _predict(energy: dict[date, float], temps: dict[date, float], pairs: list[tuple[date, date]]) -> float | None:
    """kWh, jakie przy tegorocznych temperaturach wzięłaby pompa zachowująca się jak rok temu: prosta dobowa kWh ~ T (MNK)
    z zeszłorocznych dób par. None, gdy T stałe, zużycie nie rośnie z chłodem albo suma nie jest dodatnia."""
    fit = _balance_fit([temps[p] for _, p in pairs], [energy[p] for _, p in pairs])
    if fit is None or fit[1] >= 0:
        return None
    total = sum(max(0.0, fit[0] + fit[1] * temps[d]) for d, _ in pairs)
    return total if total > 0 else None


def _compare(energy: dict[date, float], temps: dict[date, float], start: date, today: date,
             price: float | None = None) -> dict | None:
    """Pompa z licznika: doby start … wczoraj obok tych samych dat rok wcześniej; tylko kompletne pary.
    `price` (zł/kWh pompy z tego sezonu) wycenia obie zimy tak samo — zeszłoroczne ceny nie są znane."""
    pairs = []
    for day in _days(start, today - timedelta(days=1)):
        prev = _year_back(day)
        if all(d in temps and energy.get(d, -1.0) >= 0 for d in (day, prev)):
            pairs.append((day, prev))
    if len(pairs) < MIN_DAYS:
        return None
    out: dict = {"days": len(pairs)}
    raw = {}
    for prefix, days in (("", [d for d, _ in pairs]), ("prev_", [p for _, p in pairs])):
        kwh = sum(energy[d] for d in days)
        hdd = sum(_hdd(temps[d]) for d in days)
        raw[prefix] = (kwh, hdd)
        out[f"{prefix}kwh"] = round(kwh, 3)
        out[f"{prefix}kwh_hdd"] = round(kwh / hdd, 3) if hdd > 0 else None
    predicted = _predict(energy, temps, pairs)
    out.update(temp_c=round(sum(temps[d] for d, _ in pairs) / len(pairs), 1),
               prev_temp_c=round(sum(temps[p] for _, p in pairs) / len(pairs), 1),
               pred_kwh=None if predicted is None else round(predicted, 3),
               pct_model=_pct(raw[""][0], predicted))
    out.update(pct=_pct(out["kwh"], out["prev_kwh"]), pct_hdd=_pct(out["kwh_hdd"], out["prev_kwh_hdd"]),
               price=None, pln=None, prev_pln=None, pln_hdd=None)
    if price:
        out["price"] = round(price, 4)
        out["pln"], out["prev_pln"] = round(out["kwh"] * price, 2), round(out["prev_kwh"] * price, 2)
        (kwh_now, hdd_now), (kwh_prev, hdd_prev) = raw[""], raw["prev_"]
        if hdd_now > 0 and hdd_prev > 0:
            # różnica kosztu po wyrównaniu pogody: ta sama liczba stopniodni w obu zimach
            # z niezaokrąglonych sum, żeby zaokrąglone kWh/HDD nie przesuwały złotówek
            out["pln_hdd"] = round((kwh_now / hdd_now - kwh_prev / hdd_prev) * hdd_now * price, 2)
    return out


def _savings(conn, settings: dict, now: datetime) -> dict | None:
    """Rozliczenie oszczędności trybów (E3); błąd modułu nie psuje kafla — logowany, pole None."""
    from . import savings                  # import lokalny: `savings` korzysta z `season`
    try:
        return savings.build(conn, settings, now)
    except Exception:
        logger.warning("Sezon: rozliczenie oszczędności trybów nie powiodło się", exc_info=True)
        return None


def build(conn, settings: dict, now: datetime, today_fn: Callable[[], dict] | None = None,
          get_statistics=ha_client.get_statistics) -> dict:
    """Dane kafla „Sezon”; poza sezonem `{"active": False}` bez czytania bazy i LTS. `now` ze strefą."""
    _, tz = _tz(settings)
    today = now.astimezone(tz).date()
    season = _season(today)
    if season is None:
        return {"active": False}
    start, end = season
    report = costs.build(conn, settings, start, today, now, "day", today_fn=today_fn)
    out = {"active": True, "from": start.isoformat(), "to": end.isoformat(), "today": today.isoformat(),
           "totals": {n: {"kwh": report["totals"][n]["kwh"], "pln": report["totals"][n]["pln"]}
                      for n in (*costs.NAMES, "total")},
           "oldest": {n: report["coverage"][n]["oldest"] for n in costs.NAMES},
           "forecast": None, "forecast_reason": None, "compare": None, "savings": _savings(conn, settings, now)}
    # najpóźniejszy z początków dzienników: wcześniej suma nie ma któregoś składnika
    data_from = max([start, *(date.fromisoformat(d) for d in out["oldest"].values() if d)])
    out["data_from"] = data_from.isoformat() if data_from > start else None

    outdoor = floor_learn.outdoor_entity(settings)
    energy = settings.get("pump_energy_entity", "")
    if not energy:
        out["forecast_reason"] = "Brak licznika energii pompy (pump_energy_entity) w konfiguracji."
        out["source_error"] = True
        return out
    if not outdoor:
        out["forecast_reason"] = "Brak czujnika temperatury zewnętrznej w konfiguracji."
        out["source_error"] = True
        return out
    lts_start = datetime.combine(_year_back(start), datetime.min.time(), tz)
    stats = get_statistics([outdoor, energy], lts_start.isoformat(), now.isoformat(), period="day")
    if stats is None:
        out["forecast_reason"] = "Statystyki długoterminowe z HA są niedostępne."
        out["source_error"] = True
        return out
    temps = _by_day(stats.get(outdoor, []), "mean", tz)
    out["forecast"], out["forecast_reason"] = _forecast(report["buckets"], temps, today, end, data_from)
    # cena kWh pompy (podłoga + CWU; klima poddasza nie jest na liczniku pompy) z tego sezonu
    pump = [report["totals"][n] for n in ("floor", "dhw")]
    kwh_pump = sum(t["kwh"] for t in pump)
    price = sum(t["pln"] for t in pump) / kwh_pump if kwh_pump > 0 else None
    out["compare"] = _compare(_by_day(stats.get(energy, []), "change", tz), temps, start, today, price)
    return out
