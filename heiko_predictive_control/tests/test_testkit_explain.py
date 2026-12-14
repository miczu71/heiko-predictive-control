"""Opis słowny wyniku testu A/B (`testkit/explain.py`); dane z testu 13 „Ogon grzania A/B”."""
import copy

import pytest

from heiko_predictive_control.testkit import engine, schema
from heiko_predictive_control.testkit.builtin import BUILTIN
from heiko_predictive_control.testkit.explain import PARAMS, arm_text, explain
from heiko_predictive_control.testkit.params import OVERRIDABLE, PUMP_PARAMS

OGON = BUILTIN["ogon_ab"]
A_KWH = [1.084, 1.115, 1.107, 1.149, 1.208, 0.958, 1.155]
B_KWH = [1.161, 1.116, 1.244, 1.291, 1.288, 1.279, 1.331]


def _arm(kwh, value, cost, room, low, cuts, trips, outdoor):
    return {"days": 7, "n": 7, "value": value, "outdoor_c": outdoor, "measures": {
        "kwh_hdd": {"value": value, "n": 7, "per_day": [{"day": f"d{i}", "value": v} for i, v in enumerate(kwh)]},
        "floor_cost": {"value": cost, "n": 7}, "room_day": {"value": room, "min": low, "n": 7},
        "tail_cuts": {"value": cuts, "n": 7}, "safety_trips": {"value": trips, "n": 7}}}


def _result(**verdict):
    base = {"winner": "A", "gain": 0.133, "confidence": "wysoka", "reason": "A lepszy o 0.133"}
    return {"arms": {"A": _arm(A_KWH, 1.111, 10.209, 20.1, 19.2, 2.29, 2, -0.2),
                     "B": _arm(B_KWH, 1.244, 9.323, 20.3, 18.0, 0, 0, -0.5)},
            "verdict": {**base, **verdict}}


def test_recommends_winner_with_reasons_and_conflicts():
    story = explain(OGON, _result(), {"tail_cut_enabled": False})
    assert story["headline"] == "Zalecany wariant A (odcinanie ogona włączone)."
    text = " ".join(story["paragraphs"])
    assert "o 0,133 kWh (10,7%) mniej niż B" in text
    assert "W 4 z 7 dób wariant A był lepszy" in text
    assert "Pewność wysoka" in text and "(wymagane co najmniej 5)" in text
    caveats = " ".join(story["caveats"])
    assert "koszt podłogówki na dobę wypada lepiej w B (A 10,21 zł, B 9,32 zł)" in caveats
    assert "bezpiecznikiem" in caveats and "chłodniejszy" not in caveats      # minimum gorsze było w B
    assert story["action"].startswith("Ustaw w Opcjach: odcinanie ogona włączone (teraz: odcinanie ogona wyłączone)")
    assert story["columns"]["kwh_hdd"] == "energia na stopniodzień"


def test_action_when_option_already_set():
    assert "już ustawione" in explain(OGON, _result(), {"tail_cut_enabled": True})["action"]


@pytest.mark.parametrize("verdict,expected", [
    ({"winner": None, "gain": 0.05}, "mniejsza niż próg"),
    ({"winner": None, "gain": None, "confidence": None}, "za mało danych"),
    ({"winner": None, "gain": 0}, "tak samo"),
    ({"winner": None, "gain": 0.133, "reason": "strażnik min_room_at"}, "warunku bezpieczeństwa (strażnik min_room_at)"),
])
def test_no_recommendation(verdict, expected):
    story = explain(OGON, _result(**verdict), {})
    assert expected in story["headline"] and story["action"] is None and story["caveats"] == []


def test_arm_text_without_label_and_writes():
    defn = copy.deepcopy(BUILTIN["slot12_ab"])
    for body in defn["arms"].values():
        body.pop("label")
    story = explain(defn, _result(winner="B"), {})
    assert "maks. czas pracy sprężarki na min. obrotach (min) = 60" in story["headline"]
    assert "ustaw to sam na pompie" in story["action"]


def test_no_story_without_two_arms():
    assert explain(OGON, {"writes": 1, "confirmed": 1}, {}) is None
    assert explain(BUILTIN["zapis"], {"arms": {}}, {}) is None


def test_done_message_carries_advice():
    message = engine.done_message(OGON, {"kind": "ogon_ab"}, _result(), {"tail_cut_enabled": True})
    assert "Zalecany wariant A" in message and "już ustawione" in message and message.endswith("zakładce Testy.")


def test_label_validation():
    defn = copy.deepcopy(OGON)
    assert schema.validate(defn) == []
    defn["arms"]["A"]["label"] = "x" * 81
    assert any("label" in e for e in schema.validate(defn))


def test_every_parameter_has_polish_name():
    assert set(OVERRIDABLE) | set(PUMP_PARAMS) <= set(PARAMS)


def test_low_confidence_gives_no_action():
    story = explain(OGON, _result(confidence="niska"), {})
    assert story["headline"].startswith("Bez pewnego zalecenia") and story["action"] is None


def test_symbolic_write_with_window():
    defn = {"arms": {"B": {"writes": [{"param": "curve_shift", "value": "base-1", "from": "13:00", "to": "15:00"}]}}}
    assert arm_text(defn, "B") == "przesunięcie krzywej (°C): o 1 mniej niż przed testem (w godz. 13:00–15:00)"


def test_mixed_overrides_do_not_contradict():
    defn = copy.deepcopy(OGON)
    defn["arms"]["A"]["overrides"]["tail_margin_k"] = 1.0
    action = explain(defn, _result(), {"tail_cut_enabled": True, "tail_margin_k": 2.0})["action"]
    assert action.startswith("Ustaw w Opcjach: margines") and "Nic nie musisz" not in action


def test_floor_cost_per_hdd_is_named_so():
    defn = copy.deepcopy(OGON)
    defn["measures"] = ["kwh_hdd", {"name": "floor_cost", "window": "00:00→00:00", "per": "hdd"}]
    assert explain(defn, _result(), {})["columns"]["floor_cost"] == "koszt podłogówki na stopniodzień"
