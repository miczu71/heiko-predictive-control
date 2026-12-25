"""Model podłogówki na osi czasu pętli A (funkcje czyste, bez I/O).

Horyzont ~36 h w krokach 15 min: nastawa wody = **równoważnik krzywej grzewczej** (interpolacja 5 punktów krzywej
przy prognozowanej temperaturze zewnętrznej) przesunięta o δ, symulacja temperatury pokoi i energii pompy
oraz koszt energii wg cen taryfy. Baseline = δ 0, czyli natywna krzywa; skutki przesunięcia liczy
`analyzers.curve.uniform_effects` tym samym modelem."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from .floor_model import FloorModel

STEP_H = 0.25


# ── krzywa grzewcza ──────────────────────────────────────────────────────

def curve_setpoint(ambient_c: Sequence[float | None], water_c: Sequence[float | None],
                   t_out_c: float) -> float | None:
    """Interpolacja liniowa punktów krzywej (poza zakresem: wartość skrajna).
    None gdy mniej niż 2 poprawne punkty."""
    pts = sorted((a, w) for a, w in zip(ambient_c, water_c) if a is not None and w is not None)
    if len(pts) < 2:
        return None
    if t_out_c <= pts[0][0]:
        return pts[0][1]
    if t_out_c >= pts[-1][0]:
        return pts[-1][1]
    for (a0, w0), (a1, w1) in zip(pts, pts[1:]):
        if a0 <= t_out_c <= a1:
            return w0 if a1 == a0 else w0 + (w1 - w0) * (t_out_c - a0) / (a1 - a0)
    return None


# ── oś czasu i bloki ─────────────────────────────────────────────────────

def floor_to_step(now: datetime, step_min: int = 15) -> datetime:
    return now.replace(minute=now.minute - now.minute % step_min, second=0, microsecond=0)


def outdoor_steps(points: list[tuple[datetime, float]], t0: datetime, n_steps: int,
                  fallback_c: float, step_h: float = STEP_H) -> list[float]:
    """Prognoza godzinowa -> temperatura zewnętrzna w każdym kroku (interpolacja
    liniowa, poza zakresem wartość skrajna; brak prognozy = stała `fallback_c`)."""
    pts = sorted(points)
    if not pts:
        return [fallback_c] * n_steps
    out = []
    for i in range(n_steps):
        t = t0 + timedelta(hours=i * step_h)
        if t <= pts[0][0]:
            out.append(pts[0][1])
        elif t >= pts[-1][0]:
            out.append(pts[-1][1])
        else:
            for (ta, va), (tb, vb) in zip(pts, pts[1:]):
                if ta <= t <= tb:
                    span = (tb - ta).total_seconds()
                    out.append(va if span == 0 else va + (vb - va) * (t - ta).total_seconds() / span)
                    break
    return out


# ── symulacja ────────────────────────────────────────────────────────────

@dataclass
class PlanInputs:
    model: FloorModel
    tr0_c: float
    qf0_kw: float
    t_out_c: list[float]
    base_c: list[float]                  # równoważnik krzywej w każdym kroku
    prices_pln_kwh: list[float]          # cena energii w każdym kroku (feed taryfy)
    offpeak_price: float                 # cena „poza szczytem” (zł/kWh) — z feedu taryfy, bez wartości domyślnej
    water_min_c: float = 20.0
    water_max_c: float = 32.0
    step_h: float = STEP_H


@dataclass
class PlanResult:
    setpoints_c: list[float]             # nastawa w każdym kroku
    temps_c: list[float]                 # przewidywana średnia pokoi po każdym kroku
    energy_kwh: list[float]
    cost_pln: float                      # koszt energii w horyzoncie


def evaluate(inp: PlanInputs, delta: float) -> PlanResult:
    setpoints = [min(max(b + delta, inp.water_min_c), inp.water_max_c) for b in inp.base_c]
    temps, energy = inp.model.simulate(inp.tr0_c, inp.qf0_kw, inp.t_out_c, setpoints, inp.step_h)
    cost = sum(e * p for e, p in zip(energy, inp.prices_pln_kwh))
    return PlanResult(setpoints_c=setpoints, temps_c=temps, energy_kwh=energy, cost_pln=cost)


def baseline(inp: PlanInputs) -> PlanResult:
    return evaluate(inp, 0.0)


def mean_temp(res: PlanResult) -> float:
    return sum(res.temps_c) / len(res.temps_c)
