"""Korekta pogodowa zużycia P0 (liczby syntetyczne)."""
import pytest

from heiko_predictive_control.testkit.p0_weather import p0_weather_adjust

BALANCE = {"reliable": True, "tb_c": 14.0, "slope_kwh_k": 1.75}


def _result(days=3, out16=6.0, out55=5.2, confidence="wysoka", extra=2.14):
    return {"verdict": "5/5", "confidence": confidence, "extra_kwh_day": extra,
            "variants": {"1/6": {"days": days, "outdoor_c": out16}, "5/5": {"days": days, "outdoor_c": out55}}}


def test_colder_5_5_days_are_subtracted_and_short_test_has_low_confidence():
    adj = p0_weather_adjust(_result(), BALANCE)
    assert adj == {"adjusted": True, "weather_kwh_day": 1.4, "extra_adj_kwh_day": 0.74, "confidence": "niska"}


def test_result_is_not_modified():
    result = _result()
    p0_weather_adjust(result, BALANCE)
    assert result == _result()


def test_days_above_balance_point_do_not_count():
    adj = p0_weather_adjust(_result(out16=16.0, out55=13.0), BALANCE)
    assert adj["weather_kwh_day"] == 1.75 and adj["extra_adj_kwh_day"] == 0.39


@pytest.mark.parametrize("days,confidence,expected", [(6, "wysoka", "wysoka"), (5, "wysoka", "niska"),
                                                      (6, "niska", "niska"), (6, None, None)])
def test_high_confidence_needs_six_days_per_variant(days, confidence, expected):
    assert p0_weather_adjust(_result(days=days, confidence=confidence), BALANCE)["confidence"] == expected


def test_one_short_variant_is_enough_for_low_confidence():
    result = _result(days=6)
    result["variants"]["5/5"]["days"] = 5
    assert p0_weather_adjust(result, BALANCE)["confidence"] == "niska"


@pytest.mark.parametrize("result,balance", [
    (_result(), None),
    (_result(), {**BALANCE, "reliable": False}),
    (_result(out16=None), BALANCE),
    (_result(out55=None), BALANCE),
    ({**_result(), "extra_kwh_day": None}, BALANCE),
])
def test_no_correction_without_reliable_balance_or_temperatures(result, balance):
    assert p0_weather_adjust(result, balance) == {"adjusted": False, "confidence": "niska"}


def test_result_without_variants_keeps_confidence():
    assert p0_weather_adjust({"verdict": "5/5", "confidence": "wysoka"}, BALANCE) == \
        {"adjusted": False, "confidence": "wysoka"}
