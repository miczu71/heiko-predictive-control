"""Szeregi czasowe do wykresów strony Statystyki — funkcje czyste na tabeli `cycles`.

Zakres 24 h oddaje każdy cykl, dłuższe (7 i 30 dni) są uśredniane do godzin, żeby wykres miał najwyżej ~720 punktów.
Wynik jest kolumnowy (`t` + serie o tej samej długości), czyli dokładnie taki, jakiego chce uPlot. Brak pomiaru to
`None`, nie 0. Podsumowanie liczy się z surowych cykli, nie ze średnich godzinowych."""
from __future__ import annotations

from datetime import datetime, timedelta
from statistics import median

from . import db as dbm
from . import kpi

RANGES_H = (24, 168, 720)
HOUR_S = 3600
AC_ON_MIN_W = 50.0                  # poniżej tej mocy klimatyzacja „nie pracuje”
ATTIC_IDLE_ROW_MIN = 60             # bezczynną pętlę B zapisujemy co tyle minut, nie co cykl


def ac_on(power_w) -> bool:
    return power_w is not None and power_w > AC_ON_MIN_W


def attic_busy(row) -> bool:
    """Klimatyzacja pracuje albo okno otwarte — tak samo rozumieją to zapis pętli B i statystyki."""
    return bool(ac_on(row["ac_power_w"]) or row["window_open"])
MODEL_OK_ERR_C = 0.5                # błąd modelu w granicach ±0,5 °C uznajemy za trafny

# seria -> (kolumna cycles, sposób łączenia w godzinę)
HEIKO = {
    "indoor_c": ("indoor_temp_c", "mean"), "min_room_c": ("min_room_c", "min"), "outdoor_c": ("outdoor_temp_c", "mean"),
    "model_err_c": ("model_err_c", "mean"), "base_curve_c": ("base_curve_c", "mean"), "water_c": ("water_temp_c", "mean"),
    "plan_komfort_c": ("setpoint_komfort", "mean"), "plan_ekonomia_c": ("setpoint_ekonomia", "mean"),
}
ATTIC = {
    "indoor_c": ("indoor_temp_c", "mean"), "setpoint_c": ("ac_cmd_setpoint", "mean"), "power_w": ("ac_power_w", "mean"),
    "window_open": ("window_open", "max"), "energy_kwh": ("attic_energy_kwh", "sum"), "cost_pln": ("attic_cost_pln", "sum"),
}
_REDUCE = {"min": min, "max": max, "sum": sum}


def _reduce(values: list, how: str, weights: list | None = None):
    """`weights` (czas trwania wierszy) liczą się tylko przy średniej."""
    pairs = [(v, 1.0 if weights is None else w)
             for v, w in zip(values, values if weights is None else weights) if v is not None]
    if not pairs:
        return None
    if how != "mean":
        return _REDUCE[how]([v for v, _ in pairs])
    total = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total if total else sum(v for v, _ in pairs) / len(pairs)


def _attic_durations(rows: list[dict], last_s: float) -> list[float]:
    """Czas trwania wiersza pętli B w sekundach = do następnego, najwyżej ATTIC_IDLE_ROW_MIN (rzadszy zapis
    bezczynności), a przy pracy AC lub otwartym oknie najwyżej 2 interwały, nie mniej niż 10 min (dłuższa luka to
    przerwa w działaniu, nie praca); ostatni wiersz = `last_s`."""
    def cap_s(r: dict) -> float:
        return max(2 * last_s, 600) if attic_busy(r) else ATTIC_IDLE_ROW_MIN * 60
    return [min(b["t"] - a["t"], cap_s(a)) for a, b in zip(rows, rows[1:])] + [last_s] if rows else []


DERIVED = ("energy_offpeak_kwh", "energy_peak_kwh", "energy_own_kwh", "cost_pln")


def _derived(row) -> dict:
    """Pola liczone z pojedynczego cyklu: energia z sieci wg taryfy, energia własna (PV + bateria) i koszt.
    Cykle sprzed 0.15.0 (bez podziału na źródła): cała energia jak z sieci, koszt = energia × cena."""
    kwh, price = row["energy_kwh"], row["price_pln_kwh"]
    peak = bool(row["tariff_peak"])
    split = row["grid_kwh"] is not None
    grid = row["grid_kwh"] if split else kwh
    cost = row["cost_pln"] if split else (None if kwh is None or price is None else kwh * price)
    return {"energy_offpeak_kwh": None if grid is None or peak else grid,
            "energy_peak_kwh": grid if grid is not None and peak else None,
            "energy_own_kwh": (row["battery_kwh"] or 0) + (row["pv_kwh"] or 0) if split else None,
            "cost_pln": cost}


def _heiko_summary(rows: list[dict], step_h: float, meta: dict) -> dict:
    kwh = sum(r["energy_kwh"] for r in rows if r["energy_kwh"] is not None)
    parts = [_derived(r) for r in rows]
    peak = sum(p["energy_peak_kwh"] or 0 for p in parts)
    errs = [abs(r["model_err_c"]) for r in rows if r["model_err_c"] is not None]
    rooms = [r["min_room_c"] for r in rows if r["min_room_c"] is not None]
    indoor = [r["indoor_temp_c"] for r in rows if r["indoor_temp_c"] is not None]
    room_min = meta.get("room_min_c")
    return {
        "avg_indoor_c": round(sum(indoor) / len(indoor), 2) if indoor else None,
        "coldest_room_c": round(min(rooms), 2) if rooms else None,
        "hours_below_min": None if room_min is None or not rooms else round(sum(1 for v in rooms if v < room_min) * step_h, 2),
        "energy_kwh": round(kwh, 2),
        "cost_pln": round(sum(p["cost_pln"] or 0 for p in parts), 2),
        "own_kwh": round(sum(p["energy_own_kwh"] or 0 for p in parts), 2),
        "peak_share": round(peak / kwh, 3) if kwh > 0 else None,
        "model_mean_abs_err_c": round(sum(errs) / len(errs), 3) if errs else None,
        "model_within_half_deg_pct": round(100 * sum(1 for e in errs if e <= MODEL_OK_ERR_C) / len(errs)) if errs else None,
    }


def _attic_summary(rows: list[dict]) -> dict:
    """Wiersze niosą `dur_s` z `_attic_durations` — średnia i godziny ważone czasem, nie liczbą wierszy."""
    indoor = _reduce([r["indoor_temp_c"] for r in rows], "mean", [r["dur_s"] for r in rows])
    return {
        "avg_indoor_c": None if indoor is None else round(indoor, 2),
        "energy_kwh": round(sum(r["attic_energy_kwh"] or 0 for r in rows), 3),
        "cost_pln": round(sum(r["attic_cost_pln"] or 0 for r in rows), 2),
        "ac_on_h": round(sum(r["dur_s"] for r in rows if ac_on(r["ac_power_w"])) / 3600, 2),
        "window_open_h": round(sum(r["dur_s"] for r in rows if r["window_open"]) / 3600, 2),
        "writes": sum(1 for r in rows if r["wrote"]),
    }


def build(conn, loop: str, hours: int, now: datetime, meta: dict | None = None) -> dict:
    if loop not in ("heiko", "attic"):
        raise ValueError(f"nieznana pętla: {loop}")
    if hours not in RANGES_H:
        raise ValueError(f"zakres w godzinach: {RANGES_H}")
    meta = meta or {}
    since = (now - timedelta(hours=hours)).isoformat()
    rows = []
    for r in conn.execute("SELECT * FROM cycles WHERE loop = ? AND ts >= ? ORDER BY ts", (loop, since)):
        d = dict(r)
        d["t"] = datetime.fromisoformat(d["ts"]).timestamp()
        rows.append(d)
    if loop == "heiko":
        rows = kpi._evening_rows(conn, rows, keep_unzoned=True)    # szczyt = popołudniowy, jak w KPI
    if loop == "attic":
        last_s = float(dbm.get_setting(conn, "attic_cycle_interval_min") or 5) * 60
        for d, dur in zip(rows, _attic_durations(rows, last_s)):
            d["dur_s"] = dur
    spec = HEIKO if loop == "heiko" else ATTIC
    bucket_s = 0 if hours <= 24 else HOUR_S
    groups: dict[float, list[dict]] = {}
    for d in rows:
        groups.setdefault(int(d["t"] // bucket_s * bucket_s) if bucket_s else d["t"], []).append(d)
    names = list(spec) + (list(DERIVED) if loop == "heiko" else [])
    series: dict[str, list] = {n: [] for n in names}
    for members in groups.values():
        for name, (col, how) in spec.items():
            weights = [m["dur_s"] for m in members] if loop == "attic" else None
            series[name].append(_reduce([m[col] for m in members], how, weights))
        if loop == "heiko":
            parts = [_derived(m) for m in members]
            for name in DERIVED:
                series[name].append(_reduce([p[name] for p in parts], "sum"))
    diffs = [b["t"] - a["t"] for a, b in zip(rows, rows[1:]) if 0 < b["t"] - a["t"] <= HOUR_S]
    step_min = round(median(diffs) / 60, 1) if diffs else None
    step_h = (step_min or 0) / 60
    summary = None
    if rows:
        summary = _heiko_summary(rows, step_h, meta) if loop == "heiko" else _attic_summary(rows)
    return {"loop": loop, "hours": hours, "bucket_s": bucket_s, "step_min": step_min, "meta": meta,
            "t": list(groups), "series": series, "summary": summary}
