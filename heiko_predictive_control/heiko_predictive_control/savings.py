"""Rozliczenie oszczędności trybów (E3, 0.38.0) — WYŁĄCZNIE odczyt bazy i telemetrii, zero zapisów do pompy.
Doby bez trybu dają regresję kWh ~ a + b·HDD (OLS); dla dób z trybem (odcinanie ogona, G13, urlop) baseline z regresji
minus rzeczywiste kWh = oszczędność (dodatnia = mniej niż bez trybu). Przedział 95% sumy: wariancja reszt dla każdej doby
+ niepewność prostej regresji wspólna dla doby zsumowanych (przedział predykcji sumy). Przedział obejmujący 0 → „brak dowodu”.
Doba testu (zapis testowy albo między startem a końcem, `day_anomaly._is_test_day`) nie wchodzi do żadnej grupy; doba z kilkoma trybami (`mieszane`)
liczy się tylko w sumie. Etykiety trybów to `tail_cut` | `g13` | `urlop`."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta

from . import costs, day_anomaly, experiments, season, vacation
from .day_summary import _tz

logger = logging.getLogger(__name__)

MIN_BASELINE_DAYS = season.MIN_DAYS         # min. dób baseline do regresji
MIN_MODE_DAYS = 3                           # min. dób z trybem do oceny
MIN_TEMP_SAMPLES = 24                       # próbek T zewn. w dobie (≥ 6 h przy próbkach co 15 min)
MODES = ("tail_cut", "g13", "urlop")
MIXED = "mieszane"
# kwantyle t-Studenta 97,5% dla df = 1…30; powyżej 1,96
_T975 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
         2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)


def _t975(df: int) -> float:
    return _T975[df - 1] if 1 <= df <= len(_T975) else 1.96 + 2.4 / df


def _write_days(conn, where: str, params: tuple = ()) -> set[date]:
    rows = conn.execute(f"SELECT DISTINCT substr(ts, 1, 10) FROM pump_writes WHERE ok = 1 AND test_id IS NULL AND {where}",
                        params).fetchall()
    days = set()
    for (d,) in rows:
        try:
            days.add(date.fromisoformat(d))
        except (TypeError, ValueError):
            logger.warning("Oszczędności: nieparsowalny ts zapisu pompy %r", d)
    return days


def _labels(conn, settings: dict, days: list[date]) -> dict[date, set[str]]:
    """{doba: zbiór etykiet trybów}; doby bez trybu mają pusty zbiór."""
    tail = _write_days(conn, "entity_id = ?", (experiments.MODE_WRITE_ID,))
    shift = _write_days(conn, "entity_id LIKE ?", ("%" + experiments.ALLOWED_ENTITY_SUFFIX,))
    out: dict[date, set[str]] = {}
    for d in days:
        labels = set()
        if d in tail:
            labels.add("tail_cut")
        if vacation.is_active(settings, d):
            labels.add("urlop")          # zapis przesunięcia na urlopie to vacation_exec — nie g13
        elif d in shift:
            labels.add("g13")
        out[d] = labels
    return out


def _ols(points: list[tuple[float, float]]) -> dict | None:
    n = len(points)
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx <= 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in points) / sxx
    a = my - b * mx
    s2 = sum((y - a - b * x) ** 2 for x, y in points) / (n - 2)
    return {"a": a, "b": b, "n": n, "mx": mx, "sxx": sxx, "s2": s2}


def _sum(fit: dict, rows: list[tuple[float, float]], price: float | None) -> dict:
    """Σ(baseline − rzeczywiste) dla `rows` = [(hdd, kwh)] z przedziałem 95%."""
    k = len(rows)
    diff = sum(fit["a"] + fit["b"] * h - kwh for h, kwh in rows)
    mh = sum(h for h, _ in rows) / k
    var = fit["s2"] * (k + k * k * (1 / fit["n"] + (mh - fit["mx"]) ** 2 / fit["sxx"]))
    half = _t975(fit["n"] - 2) * math.sqrt(var)
    lo, hi = diff - half, diff + half
    verdict = "oszczędność" if lo > 0 else ("strata" if hi < 0 else "brak dowodu")
    out = {"days": k, "kwh": round(diff, 2), "kwh_lo": round(lo, 2), "kwh_hi": round(hi, 2), "verdict": verdict,
           "pln": None, "pln_lo": None, "pln_hi": None}
    if price is not None:
        out.update(pln=round(diff * price, 2), pln_lo=round(lo * price, 2), pln_hi=round(hi * price, 2))
    return out


def _result(status: str, reason: str | None = None, **kw) -> dict:
    return {"status": status, "reason": reason, "days_baseline": 0, "days_mode": 0, "days_test": 0, "by_mode": {},
            "total": None, **kw}


def _short_reason(base: int, mode: int, test: int, no_temp: int) -> str:
    """Powód „za mało danych”: tylko to, czego brakuje, plus doby pominięte."""
    missing = []
    if base < MIN_BASELINE_DAYS:
        missing.append(f"{base} z {MIN_BASELINE_DAYS} dób bez trybu")
    if mode < MIN_MODE_DAYS:
        missing.append(f"{mode} z {MIN_MODE_DAYS} dób z trybem")
    out = f"Za mało danych: {', '.join(missing)}."
    if test:
        word = "dobę" if test == 1 else "doby" if test % 10 in (2, 3, 4) and test % 100 not in (12, 13, 14) else "dób"
        out += f" Pominięto {test} {word} testów."
    if no_temp:
        out += f" Bez temperatury zewnętrznej: {no_temp}."
    return out


def build(conn, settings: dict, now: datetime) -> dict | None:
    """Rozliczenie sezonu (od 15.10 do wczoraj). Poza sezonem None; za mało danych → `status` ≠ "ok" z powodem."""
    tz_name, tz = _tz(settings)
    today = now.astimezone(tz).date()
    span = season._season(today)
    if span is None:
        return None
    last = today - timedelta(days=1)
    report = costs.build(conn, settings, span[0], last, now, "day") if last >= span[0] else None
    if report is None:
        return _result("za_malo_danych", "Sezon dopiero się zaczął.")
    oldest = [date.fromisoformat(report["coverage"][n]["oldest"]) for n in ("floor", "dhw") if report["coverage"][n]["oldest"]]
    data_from = max([span[0], *oldest])
    usable: list[tuple[date, float]] = [
        (date.fromisoformat(b["key"]), b["floor"]["kwh"] + b["dhw"]["kwh"]) for b in report["buckets"]
        if date.fromisoformat(b["key"]) >= data_from and b["floor"]["kwh"] + b["dhw"]["kwh"] > 0]
    labels = _labels(conn, settings, [d for d, _ in usable])
    base, with_mode, no_temp, test_days = [], [], 0, 0
    for d, kwh in usable:
        if day_anomaly._is_test_day(conn, d):
            test_days += 1
            continue
        mean, n = day_anomaly.day_mean_temp(conn, d, tz_name)
        if mean is None or n < MIN_TEMP_SAMPLES:
            no_temp += 1
            continue
        row = (season._hdd(mean), kwh)
        (with_mode if labels[d] else base).append((d, row))
    out = _result("za_malo_danych", days_baseline=len(base), days_mode=len(with_mode), days_test=test_days)
    if not usable or (no_temp > test_days and not base and not with_mode):
        return _result("brak_temperatury", "Brak temperatury zewnętrznej w telemetrii dla dób z danymi.",
                       days_test=test_days)
    if len(base) < MIN_BASELINE_DAYS or len(with_mode) < MIN_MODE_DAYS:
        out["reason"] = _short_reason(len(base), len(with_mode), test_days, no_temp)
        return out
    fit = _ols([r for _, r in base])
    if fit is None:
        out["reason"] = "Za mało danych: doby bez trybu mają tę samą liczbę stopniodni."
        return out
    price = costs.pump_price(conn, settings, now)
    for mode in MODES:
        rows = [r for d, r in with_mode if labels[d] == {mode}]
        if len(rows) >= MIN_MODE_DAYS:
            out["by_mode"][mode] = _sum(fit, rows, price)
        elif rows:
            out["by_mode"][mode] = {"days": len(rows), "verdict": "za mało danych", "kwh": None, "kwh_lo": None,
                                    "kwh_hi": None, "pln": None, "pln_lo": None, "pln_hi": None}
    mixed = sum(1 for d, _ in with_mode if len(labels[d]) > 1)
    out.update(status="ok", reason=None, mixed_days=mixed, total=_sum(fit, [r for _, r in with_mode], price))
    return out


def line(res: dict | None) -> str | None:
    """Jedna linia do raportu tygodniowego; None, gdy nie ma wyniku do pokazania (poza sezonem, za mało danych)."""
    t = res.get("total") if res else None
    if not t:
        return None
    dec = lambda v: f"{v:.0f}"
    if t["verdict"] == "brak dowodu":
        return f"Tryby w sezonie: brak dowodu oszczędności (przedział 95%: {dec(t['kwh_lo'])} do {dec(t['kwh_hi'])} kWh)."
    pln = "" if t["pln"] is None else f", ok. {dec(abs(t['pln']))} zł"
    word = "oszczędność" if t["verdict"] == "oszczędność" else "strata"
    return (f"Tryby w sezonie: {word} ok. {dec(abs(t['kwh']))} kWh{pln} "
            f"(przedział 95%: {dec(t['kwh_lo'])} do {dec(t['kwh_hi'])} kWh).")
