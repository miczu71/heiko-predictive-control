"""Estymata końca grzania CWU (plan `docs/PLAN_dhw_eta_0_34_0.md`) — **tylko odczyt**, żadnego zapisu do pompy.

Trzy warstwy uczenia:
1. model tempa grzania (°C/min) z przebiegów minutowych cykli (`trace`): temp. zewn., temp. wody, praca grzałki AH;
   okno 60 dni, dopasowanie co noc (`fit_trace_model`),
2. korekta w trakcie cyklu: nachylenie z ostatnich minut względem modelu (`estimate_remaining`),
3. kalibracja: każda opublikowana estymata trafia do `dhw_eta_log`; po cyklu liczymy błąd i przesunięcie
   w koszykach czasu do końca, a przesunięcie odejmujemy od kolejnych estymat (`calibration`).
Funkcje czyste + cienkie funkcje I/O na `conn` (jak `dhw_cycles`)."""
from __future__ import annotations

import logging
import statistics
from datetime import datetime, timedelta

from . import catalog, cycle, dhw_cycles, dhw_model, ha_client
from . import db as dbm
from .summaries import DHW_CODES

logger = logging.getLogger(__name__)

MODEL_KEY = "dhw_eta_model"
CALIB_KEY = "dhw_eta_calib"
TRACE_DAYS = 60                    # okno uczenia: sam podąża za sezonem
MIN_TRACE_CYCLES = 8               # mniej cykli z przebiegiem → model z odcinków sprężarki (`dhw_model`)
WINDOW_MIN = 3                     # okno liczenia tempa z przebiegu
SKIP_MIN = 5.0                     # pierwsze minuty: woda spada przez mieszanie, nie grzeje
MAX_RATE = 3.0                     # °C/min; wyżej to artefakt przebiegu
MIN_RATE = 0.05                    # podłoga tempa w całkowaniu (model nie przewiduje stania w miejscu)
REACHED_MARGIN_C = 0.2             # cel uznajemy za osiągnięty, gdy brakuje ≤ tyle
CYCLE_REACHED_TOL_C = 1.0          # cykl „doszedł do celu”, gdy ostatni odczyt w CWU (ok. minuty przed końcem) brakuje ≤ tyle
MIX_DROP_K, MIX_DROP_REF_C = 0.4, 22.0   # spadek w pierwszych 5 min ≈ 0,4·(T_start − 22), dopasowane do cykli z 12.2026
SLOPE_WINDOW_MIN = 10
SLOPE_MIN_POINTS = 4
K_CLIP = (0.5, 2.0)
BLEND_FULL_MIN = 20.0              # od tej minuty cyklu korekta z nachylenia działa w pełni
MAX_REMAINING_MIN = 300.0
BUCKETS = ((10.0, "<10"), (20.0, "10-20"), (40.0, "20-40"), (float("inf"), "40+"))
CALIB_DAYS = 30
CALIB_MIN_ROWS = 20                # koszyk z mniejszą próbą nie koryguje
CALIB_MIN_CYCLES = 5


def bucket_of(minutes: float) -> str:
    return next(name for limit, name in BUCKETS if minutes < limit)


# --- model ---------------------------------------------------------------------------------------

def _features(outdoor_c: float, water_c: float, ah: bool) -> list[float]:
    return [1.0, outdoor_c, water_c, 1.0 if ah else 0.0]


def training_points(cycles: list[dict]) -> tuple[list[tuple[list[float], float]], int]:
    """(cechy, tempo °C/min) z okien `WINDOW_MIN` przebiegu każdego pełnego cyklu + liczba użytych cykli."""
    out, used = [], 0
    for c in cycles:
        trace, outdoor = c.get("trace") or [], c.get("outdoor_c")
        if outdoor is None or not trace or not c.get("complete", True):
            continue
        ah_at, n0 = c.get("ah_tick_min"), len(out)
        for a, b in zip(trace, trace[WINDOW_MIN:]):
            span = b[0] - a[0]
            if a[0] < SKIP_MIN or span <= 0:
                continue
            rate = (b[1] - a[1]) / span
            if abs(rate) <= MAX_RATE:
                out.append((_features(outdoor, a[1], ah_at is not None and a[0] >= ah_at), rate))
        used += len(out) > n0
    return out, used


def _ols(points: list[tuple[list[float], float]]) -> list[float] | None:
    k = len(points[0][0])
    a = [[sum(p[0][i] * p[0][j] for p in points) + (1e-3 if i == j and i else 0.0) for j in range(k)] for i in range(k)]
    b = [sum(p[0][i] * p[1] for p in points) for i in range(k)]
    return dhw_model._solve(a, b)


def fit_trace_model(cycles: list[dict]) -> dict:
    """Model tempa = c0 + c1·zewn. + c2·woda + c3·AH. Za mało cykli z przebiegiem → współczynniki z modelu odcinków
    sprężarki (`dhw_model.fit_model`, bez składnika AH); gdy i tego brak → `ok: False`."""
    points, used = training_points(cycles)
    if used >= MIN_TRACE_CYCLES:
        coef = _ols(points)
        if coef is not None:
            return {"ok": True, "source": "trace", "coef": [round(c, 6) for c in coef],
                    "n_cycles": used, "n_points": len(points)}
    seg = dhw_model.fit_model(cycles)
    if seg.get("ok"):
        c0, c1, c2 = seg["rate"]["coef"]
        return {"ok": True, "source": "hp_segments", "coef": [c0, c1, c2, 0.0], "n_cycles": seg["n"], "n_points": seg["n"]}
    return {"ok": False, "reason": seg.get("reason", "brak danych")}


def rate_at(model: dict, outdoor_c: float, water_c: float, ah: bool) -> float:
    return max(MIN_RATE, sum(c * f for c, f in zip(model["coef"], _features(outdoor_c, water_c, ah))))


# --- estymata ------------------------------------------------------------------------------------

def _slope(points: list[tuple[float, float]]) -> float | None:
    if len(points) < SLOPE_MIN_POINTS:
        return None
    mx = statistics.fmean(p[0] for p in points)
    my = statistics.fmean(p[1] for p in points)
    den = sum((p[0] - mx) ** 2 for p in points)
    return sum((p[0] - mx) * (p[1] - my) for p in points) / den if den else None


def _integrate(rate_fn, water_c: float, target_c: float) -> float:
    t, x = 0.0, water_c
    while x < target_c - REACHED_MARGIN_C and t < MAX_REMAINING_MIN:
        x += rate_fn(x, t) * 0.5
        t += 0.5
    return t


def estimate_remaining(model: dict | None, points: list[tuple[float, float]], target_c: float,
                       outdoor_c: float | None, ah_min: float | None) -> float | None:
    """Minuty do osiągnięcia celu. `points`: (minuta cyklu, temp. wody), ostatni = teraz; `ah_min`: minuta wejścia AH.
    Bez modelu → samo obserwowane nachylenie; bez niego też → None."""
    if not points or target_c is None:
        return None
    minute, water = points[-1]
    if water >= target_c - REACHED_MARGIN_C:
        return 0.0
    def ah_at(m: float) -> bool:
        return ah_min is not None and m >= ah_min

    since = max(minute - SLOPE_WINDOW_MIN, SKIP_MIN, ah_min if ah_at(minute) else 0.0)
    window = [p for p in points if p[0] >= since]
    slope = _slope(window)
    if not (model and model.get("ok") and outdoor_c is not None):
        return None if not slope or slope <= MIN_RATE else (target_c - water) / slope
    base_min, ref_water = minute, water
    if minute < SKIP_MIN:                              # mieszanie jeszcze trwa: liczymy od oczekiwanej temp. w 5. minucie
        start = points[0][1]
        ref_water = min(water, start - max(0.0, MIX_DROP_K * (start - MIX_DROP_REF_C)))
        base_min = SKIP_MIN
    k = 1.0
    if slope and slope > MIN_RATE:
        expected = statistics.fmean(rate_at(model, outdoor_c, w, ah_at(m)) for m, w in window)
        ratio = min(max(slope / expected, K_CLIP[0]), K_CLIP[1])   # tempo modelu uśrednione po tym samym oknie
        weight = min(max((minute - SKIP_MIN) / (BLEND_FULL_MIN - SKIP_MIN), 0.0), 1.0)
        k = 1.0 + weight * (ratio - 1.0)
    remaining = _integrate(lambda x, t: k * rate_at(model, outdoor_c, x, ah_at(base_min + t)), ref_water, target_c)
    return round(remaining + (base_min - minute), 1)


# --- śledzenie cyklu -----------------------------------------------------------------------------

class Tracker:
    """Bufor przebiegu bieżącego cyklu CWU w pamięci (po restarcie add-onu startuje od zera — estymata wtedy opiera
    się na samym modelu, aż zbierze się kilka punktów)."""

    def __init__(self) -> None:
        self.start: datetime | None = None
        self.points: list[tuple[float, float]] = []
        self.ah_min: float | None = None
        self._ah_last: float | None = None
        self.published: object = "?"        # ostatnio wysłana godzina końca ("?" = jeszcze nic: pierwszy tik czyści stary retained)

    def update(self, now: datetime, in_dhw: bool, water_c: float | None, ah_counter: float | None,
               since: datetime | None = None) -> str | None:
        """'start' / 'end' przy zmianie fazy, inaczej None. `since`: prawdziwy początek trwającego cyklu (po restarcie
        add-onu w jego trakcie), żeby minuta cyklu i korekta mieszania nie liczyły się od chwili restartu."""
        event = None
        if in_dhw and self.start is None:
            self.start, self.points, self.ah_min, event = (since if since and since < now else now), [], None, "start"
        elif not in_dhw and self.start is not None:
            event = "end"
        if self.start is not None and in_dhw:
            minute = (now - self.start).total_seconds() / 60.0
            if water_c is not None and (not self.points or minute - self.points[-1][0] >= 0.5):
                self.points.append((round(minute, 2), water_c))
            if ah_counter is not None and self._ah_last is not None and ah_counter > self._ah_last and self.ah_min is None:
                self.ah_min = round(minute, 2)
        if ah_counter is not None:
            self._ah_last = ah_counter
        return event

    def finish(self) -> datetime | None:
        start, self.start, self.points, self.ah_min = self.start, None, [], None
        return start


# --- log i kalibracja ----------------------------------------------------------------------------

def log_estimate(conn, cycle_start: datetime, now: datetime, remaining_min: float) -> None:
    conn.execute("INSERT OR REPLACE INTO dhw_eta_log (cycle_start, ts, predicted_end, remaining_min) VALUES (?, ?, ?, ?)",
                 (cycle_start.isoformat(), now.isoformat(), (now + timedelta(minutes=remaining_min)).isoformat(),
                  remaining_min))
    conn.commit()


def close_cycle(conn, cycle_start: datetime, actual_end: datetime, reached: bool) -> None:
    conn.execute("UPDATE dhw_eta_log SET actual_end = ?, reached = ? WHERE cycle_start = ?",
                 (actual_end.isoformat(), int(reached), cycle_start.isoformat()))
    conn.commit()


def calibrate(conn, now: datetime) -> dict:
    """Błąd (surowa estymata − faktyczne minuty do końca) w koszykach według surowej estymaty, z cykli
    zamkniętych w ostatnich `CALIB_DAYS` dniach, które doszły do celu. Wynik zapisany w ustawieniach; starsze wiersze logu są kasowane."""
    since = (now - timedelta(days=CALIB_DAYS)).isoformat()
    rows = conn.execute("SELECT cycle_start, ts, remaining_min, actual_end FROM dhw_eta_log "
                        "WHERE actual_end IS NOT NULL AND reached = 1 AND ts >= ?", (since,)).fetchall()
    errors: dict[str, list[float]] = {name: [] for _, name in BUCKETS}
    cycles: dict[str, set] = {name: set() for _, name in BUCKETS}
    for r in rows:
        actual = (datetime.fromisoformat(r["actual_end"]) - datetime.fromisoformat(r["ts"])).total_seconds() / 60.0
        name = bucket_of(r["remaining_min"])
        errors[name].append(r["remaining_min"] - actual)
        cycles[name].add(r["cycle_start"])
    stats = {}
    for name, errs in errors.items():
        ok = len(errs) >= CALIB_MIN_ROWS and len(cycles[name]) >= CALIB_MIN_CYCLES
        stats[name] = {"n": len(errs), "cycles": len(cycles[name]),
                       "mae": round(statistics.fmean(abs(e) for e in errs), 1) if errs else None,
                       "bias": round(statistics.median(errs), 1) if ok else 0.0, "applied": ok}
    result = {"updated": now.isoformat(), "buckets": stats}
    dbm.set_setting(conn, CALIB_KEY, result)
    conn.execute("DELETE FROM dhw_eta_log WHERE ts < ?", (since,))
    conn.commit()
    return result


def apply_calibration(remaining_min: float, calib: dict | None) -> float:
    bucket = ((calib or {}).get("buckets") or {}).get(bucket_of(remaining_min)) or {}
    return max(0.0, round(remaining_min - (bucket.get("bias") or 0.0), 1))


def refit(conn, now: datetime) -> dict:
    """Nocne uczenie: model z cykli ostatnich `TRACE_DAYS` dni (zapis w ustawieniach) + kalibracja."""
    model = fit_trace_model(dhw_cycles.load_cycles(conn, days=TRACE_DAYS))
    model["updated"] = now.isoformat()
    dbm.set_setting(conn, MODEL_KEY, model)
    calibrate(conn, now)
    logger.info("Estymata CWU: model %s (cykle %s, punkty %s)", model.get("source", model.get("reason")),
                model.get("n_cycles"), model.get("n_points"))
    return model


def stats(conn) -> dict:
    """Do `/api/dhw_cycles` i atrybutów sensora."""
    return {"model": dbm.get_setting(conn, MODEL_KEY), "calibration": dbm.get_setting(conn, CALIB_KEY)}


# --- krok na żywo --------------------------------------------------------------------------------

def resolve_entities(states: list[dict]) -> dict[str, str]:
    """Encje tych samych ról co w `dhw_cycles.store_cycles` (woda w zbiorniku CWU, cel CWU, zewn., licznik AH)."""
    tel, params = catalog.resolve_telemetry(states), catalog.resolve_params(states)
    roles = {"water": tel.get("water_temperature"), "target": params.get("dhw_setpoint"),
             "outdoor": tel.get("ambient_air_temperature"), "ah": tel.get("ah_working_time")}
    return {k: v for k, v in roles.items() if v}


def _number(get_state, entity: str | None) -> float | None:
    return catalog.to_number((get_state(entity) or {}).get("state")) if entity else None


def _changed_at(state: dict | None) -> datetime | None:
    """`last_changed` encji trybu pracy jako lokalny czas bez strefy (jak `now` w jobach)."""
    try:
        return datetime.fromisoformat(state["last_changed"]).astimezone().replace(tzinfo=None)
    except (TypeError, KeyError, ValueError):
        return None


def _in_dhw(state: dict | None) -> bool | None:
    """None = brak odczytu (nie ruszamy stanu śledzenia)."""
    if not state:
        return None
    try:
        return int(round(float((state.get("attributes") or {}).get("raw_value")))) in DHW_CODES
    except (TypeError, ValueError):
        return cycle.mode_flags(state.get("state"))[1]


def tick(conn, settings: dict, now: datetime, tracker: Tracker, ents: dict[str, str], publisher,
         get_state=ha_client.get_state) -> dict | None:
    """Co minutę: aktualizuje bufor cyklu, liczy estymatę, loguje i publikuje godzinę końca przy każdej zmianie."""
    mode_state = get_state(settings.get("heiko_working_mode_entity") or cycle._DEFAULT_MODE)
    in_dhw = _in_dhw(mode_state)
    if in_dhw is None:
        return None
    water, ah = _number(get_state, ents.get("water")), _number(get_state, ents.get("ah"))
    target = _number(get_state, ents.get("target"))
    event = tracker.update(now, in_dhw, water, ah, since=_changed_at(mode_state))
    if event == "end":
        reached = bool(tracker.points and target is not None and tracker.points[-1][1] >= target - CYCLE_REACHED_TOL_C)
        close_cycle(conn, tracker.finish(), now, reached)
    if tracker.start is None:
        if tracker.published is not None:
            publisher.publish_values({"dhw_eta_end": None})
            publisher.publish_attributes("dhw_eta_end", {})
            tracker.published = None
        return None
    outdoor = _number(get_state, ents.get("outdoor"))
    model = dbm.get_setting(conn, MODEL_KEY)
    raw = estimate_remaining(model, tracker.points, target, outdoor, tracker.ah_min)
    if raw is None:                                    # brak estymaty: stara godzina byłaby fałszywa — czyścimy
        if tracker.published is not None:
            publisher.publish_values({"dhw_eta_end": None})
            publisher.publish_attributes("dhw_eta_end", {})
            tracker.published = None
        return None
    log_estimate(conn, tracker.start, now, raw)        # logujemy surową estymatę: kalibracja uczy się na modelu, nie na własnej korekcie
    calib = dbm.get_setting(conn, CALIB_KEY)
    remaining = apply_calibration(raw, calib)
    end = (now + timedelta(minutes=remaining)).astimezone().replace(second=0, microsecond=0)
    held = remaining <= 0 and tracker.published is not None      # cel osiągnięty, a CWU trwa: trzymamy ostatnią godzinę
    if not held and end.isoformat() != tracker.published:
        publisher.publish_values({"dhw_eta_end": end.isoformat()})
        tracker.published = end.isoformat()
    publisher.publish_attributes("dhw_eta_end", {
        "remaining_min": round(remaining), "raw_remaining_min": round(raw), "cycle_minute": round(tracker.points[-1][0]),
        "water_c": tracker.points[-1][1], "target_c": target, "ah_active": tracker.ah_min is not None,
        "model": None if not model else {k: model.get(k) for k in ("source", "n_cycles", "updated")},
        "calibration": {b: {k: v[k] for k in ("n", "mae", "bias")} for b, v in ((calib or {}).get("buckets") or {}).items()}})
    return {"remaining_min": remaining, "raw": raw, "end": end.isoformat()}
