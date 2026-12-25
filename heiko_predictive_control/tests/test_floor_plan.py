from datetime import datetime, timedelta

import pytest

from heiko_predictive_control import floor_plan as fp
from heiko_predictive_control.analyzers import curve
from heiko_predictive_control.floor_model import FloorModel

WED_3AM = datetime(2026, 1, 14, 3, 0)     # środa


def _price(t):
    """Jak harmonogram G12w z pv_roi: szczyt 6–13 i 15–22 (dzień roboczy)."""
    return 1.2304 if (6 <= t.hour < 13 or 15 <= t.hour < 22) else 0.6306


def _prices(t0, n):
    return [_price(t0 + timedelta(hours=i * fp.STEP_H)) for i in range(n)]


def test_curve_interpolates_clamps_and_needs_two_points():
    amb = [-13, -7, 0, 7, 13]
    wat = [27, 26, 25, 24, 23]
    assert fp.curve_setpoint(amb, wat, -20) == 27
    assert fp.curve_setpoint(amb, wat, 20) == 23
    assert fp.curve_setpoint(amb, wat, 3.5) == 24.5
    assert fp.curve_setpoint(amb, wat, 0) == 25
    assert fp.curve_setpoint([0, None], [25, 24], 3) is None


def test_curve_sorts_unordered_points():
    assert fp.curve_setpoint([13, -13, 0], [23, 27, 25], -6.5) == 26.0


def test_outdoor_steps_interpolates_and_holds_ends():
    pts = [(WED_3AM, 0.0), (WED_3AM + timedelta(hours=2), 4.0)]
    out = fp.outdoor_steps(pts, WED_3AM - timedelta(hours=1), 16, fallback_c=9.9)
    assert out[0] == 0.0                                     # przed prognozą: pierwsza wartość
    assert out[4 + 4] == 2.0                                 # 04:00, w połowie
    assert out[-1] == 4.0                                    # po prognozie: ostatnia wartość
    assert fp.outdoor_steps([], WED_3AM, 3, fallback_c=7.0) == [7.0, 7.0, 7.0]


def _inputs(t0=WED_3AM, t_out=0.0):
    model = FloorModel(tau_h=4.0, g=0.28, c=0.055, e=0.5)
    n = int(36 / fp.STEP_H)
    tr0 = 20.6
    q_ss = model.c * (tr0 - t_out) / model.g               # stan ustalony pod natywną krzywą
    base = tr0 + q_ss / model.e
    return fp.PlanInputs(model=model, tr0_c=tr0, qf0_kw=q_ss, t_out_c=[t_out] * n, base_c=[base] * n,
                         prices_pln_kwh=_prices(t0, n), offpeak_price=0.6306)


def test_baseline_at_steady_state_holds_temperature():
    inp = _inputs()
    res = fp.baseline(inp)
    assert max(abs(t - 20.6) for t in res.temps_c) < 0.05
    assert res.cost_pln == sum(e * p for e, p in zip(res.energy_kwh, inp.prices_pln_kwh))


def test_water_setpoint_respects_absolute_limits():
    inp = _inputs()
    inp.water_max_c = 25.0
    assert max(fp.evaluate(inp, 3.0).setpoints_c) == 25.0
    assert min(fp.evaluate(inp, -30.0).setpoints_c) == 20.0


# Wartości zebrane z planera 0.39 (bloki taryfy) przed usunięciem optymalizatora — `uniform_effects` ma liczyć to samo.
REFERENCE = {
    32.0: {"horizon_h": 36.0, "base": {"mean_temp_c": 18.32, "min_temp_c": 17.55},
           "-1": {"cost_day_delta_pln": -1.109, "energy_day_delta_kwh": -1.031, "energy_horizon_delta_kwh": -1.349,
                  "end_temp_delta_c": -0.72, "mean_temp_delta_c": -0.6, "min_temp_c": 16.84},
           "+1": {"cost_day_delta_pln": 1.222, "energy_day_delta_kwh": 1.139, "energy_horizon_delta_kwh": 1.457,
                  "end_temp_delta_c": 0.72, "mean_temp_delta_c": 0.6, "min_temp_c": 18.25}},
    25.0: {"horizon_h": 36.0, "base": {"mean_temp_c": 18.22, "min_temp_c": 17.3},
           "-1": {"cost_day_delta_pln": -0.934, "energy_day_delta_kwh": -0.839, "energy_horizon_delta_kwh": -1.162,
                  "end_temp_delta_c": -0.73, "mean_temp_delta_c": -0.49, "min_temp_c": 16.84},
           "+1": {"cost_day_delta_pln": 0.143, "energy_day_delta_kwh": 0.118, "energy_horizon_delta_kwh": 0.232,
                  "end_temp_delta_c": 0.26, "mean_temp_delta_c": 0.04, "min_temp_c": 17.3}},
}


@pytest.mark.parametrize("water_max", [32.0, 25.0])
def test_uniform_effects_numbers_are_unchanged(water_max):
    n = int(36 / fp.STEP_H)
    t_out = [-4.0 + 8.0 * i / n for i in range(n)]
    base = [fp.curve_setpoint([-13, -7, 0, 7, 13], [27, 26, 25, 24, 23], t) for t in t_out]
    inp = fp.PlanInputs(model=FloorModel(tau_h=4.0, g=0.28, c=0.055, e=0.5), tr0_c=20.9, qf0_kw=3.5, t_out_c=t_out,
                        base_c=base, prices_pln_kwh=_prices(WED_3AM, n), offpeak_price=0.6306, water_max_c=water_max)
    assert curve.uniform_effects(inp) == REFERENCE[water_max]
