"""Korekta pogodowa zużycia z testu P0: warianty trafiają na różne doby, więc część różnicy kWh to sama pogoda."""
from __future__ import annotations

HIGH_CONF_MIN_DAYS = 6          # pewność „wysoka” tylko przy tylu dobach na każdy wariant


def p0_weather_adjust(result: dict, balance: dict | None) -> dict:
    """Dodatkowe pola do wyniku P0 (`result` i reguła wyboru wariantu bez zmian). `balance` = `report["balance"]`.

    Pogoda [kWh/dobę] = slope · (max(0, tb − T_5/5) − max(0, tb − T_1/6)); po korekcie = różnica zużycia − pogoda.
    Bez wiarygodnego punktu równowagi, temperatur albo różnicy zużycia: `adjusted: False`."""
    variants = result.get("variants") or {}
    a, b = variants.get("1/6") or {}, variants.get("5/5") or {}
    confidence = result.get("confidence")
    if confidence and a and b and min(a.get("days") or 0, b.get("days") or 0) < HIGH_CONF_MIN_DAYS:
        confidence = "niska"
    bal = balance or {}
    tb, slope, extra = bal.get("tb_c"), bal.get("slope_kwh_k"), result.get("extra_kwh_day")
    out16, out55 = a.get("outdoor_c"), b.get("outdoor_c")
    if not bal.get("reliable") or any(v is None for v in (tb, slope, extra, out16, out55)):
        return {"adjusted": False, "confidence": confidence}
    weather = slope * (max(0.0, tb - out55) - max(0.0, tb - out16))
    return {"adjusted": True, "weather_kwh_day": round(weather, 2), "extra_adj_kwh_day": round(extra - weather, 2),
            "confidence": confidence}
