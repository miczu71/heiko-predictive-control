"""Wbudowane definicje testów jako dane (E2): `zapis`, `bezwladnosc`, `p0_ab`.

Teksty (klucz, tytuł, opis) i stałe są importowane z `experiments`, nie kopiowane. Definicje muszą przechodzić
`schema.validate` i odtwarzać harmonogramy `tests/legacy_oracle.build_schedule` (złote testy w tests/test_testkit_schedule.py).
"""
from __future__ import annotations

from .. import experiments as ex


def _span(a: int, b: int) -> str:
    return f"{a:02d}:00→{b:02d}:00"


BUILTIN: dict[str, dict] = {
    "zapis": {
        "key": "zapis",
        "title": ex.KINDS["zapis"].title,
        "description": ex.KINDS["zapis"].description,
        "requires": {"curve_on": False, "heiko_enabled": True},
        "days": {"filter": "all", "count": 1},
        "design": "single",
        "arms": {"A": {"writes": [{"param": "curve_shift", "value": "base~1",
                                   "from": "+0m", "to": f"+{ex.CONFIRM_MIN}m"}]}},
        "measures": ["writes_confirmed"],
        "verdict": {"primary": "writes_confirmed", "better": "higher"},
    },
    "bezwladnosc": {
        "key": "bezwladnosc",
        "title": ex.KINDS["bezwladnosc"].title,
        "description": ex.KINDS["bezwladnosc"].description,
        "requires": {"curve_on": True, "heiko_enabled": True},
        "days": {"filter": "workday", "count": ex.INERTIA_DAYS},
        "design": "single",
        "windows": ["zone:peak"],
        "windows_fallback": [_span(a, b) for a, b in ex.INERTIA_WINDOWS],
        "min_window_h": ex.INERTIA_MIN_WINDOW_H,
        "arms": {"A": {"writes": [{"param": "curve_shift", "value": "base-1"}]}},
        "measures": ["excitation", "inertia_refit"],
        "verdict": {"primary": "excitation", "better": "higher"},
    },
    "p0_ab": {
        "key": "p0_ab",
        "title": ex.KINDS["p0_ab"].title,
        "description": ex.KINDS["p0_ab"].description,
        "requires": {"curve_on": True, "heiko_enabled": True, "after": ["bezwladnosc"]},
        "days": {"filter": "all", "count": ex.P0_DAYS},
        "design": "alternate",
        "order": ["A", "B"],
        "arms": {
            "A": {"writes": [{"param": "p0_run", "value": "base"}, {"param": "p0_stop", "value": "base"}]},
            "B": {"writes": [{"param": "p0_run", "value": "other"}, {"param": "p0_stop", "value": "other"}]},
        },
        "measures": ["zone_spread", "kwh_day"],
        "verdict": {"primary": "zone_spread", "better": "lower", "min_gain": ex.P0_MIN_GAIN_C,
                    "weather_band_c": ex.P0_WEATHER_BAND_C, "min_n": ex.P0_DAYS // 2},
    },
    # E1: poza `ex.KINDS` — tytuł i opis wpisane tutaj (nie ma legacy-harmonogramu).
    "ogon_ab": {
        "key": "ogon_ab",
        "title": "Ogon grzania A/B",
        "description": "Na przemian: A = odcinanie ogona włączone, B = wyłączone. Miara główna: kWh na stopniodzień. "
                       "Uwaga: w dobach A add-on przełącza tryb pompy (Auto → CWU → Auto), także gdy odcinanie jest wyłączone w opcjach.",
        "requires": {"heiko_enabled": True},
        "coexist": ["g13_peak"],
        "days": {"filter": "all", "count": 14},
        "design": "alternate",
        "order": ["A", "B"],
        "arms": {"A": {"label": "odcinanie ogona włączone", "overrides": {"tail_cut_enabled": True}},
                 "B": {"label": "odcinanie ogona wyłączone", "overrides": {"tail_cut_enabled": False}}},
        "measures": ["kwh_hdd", "kwh_day", {"name": "floor_cost", "window": "00:00→00:00"}, "room_day",
                     "tail_cuts", "safety_trips"],
        "verdict": {"primary": "kwh_hdd", "better": "lower", "min_gain": 0.08, "weather_band_c": 3.0, "min_n": 5},
    },
    # Slot 12 (max czas pracy sprężarki na minimalnych obrotach): A = wartość wyjściowa (5 min), B = 60 min.
    "slot12_ab": {
        "key": "slot12_ab",
        "title": "Sprężarka na min. obrotach: 5 vs 60 min",
        "description": "Na przemian: A = maks. czas pracy sprężarki na minimalnych obrotach jak teraz (wartość wyjściowa), "
                       "B = 60 min (zmiana o północy, ostatnia doba wraca do wartości wyjściowej). Miara główna: kWh na "
                       "stopniodzień; obok komfort pokoi i liczba startów sprężarki. Uruchom, gdy nie działa inny test. "
                       "Uwaga: na czas testu odcinanie ogona jest wstrzymane (w obu wariantach), Szczyt G13 działa dalej.",
        "requires": {"heiko_enabled": True},
        "coexist": ["g13_peak"],
        "days": {"filter": "all", "count": 14},
        "design": "alternate",
        "order": ["A", "B"],
        "arms": {"A": {"label": "min. obroty jak przed testem", "writes": [{"param": "slot12", "value": "base"}]},
                 "B": {"label": "min. obroty do 60 min", "writes": [{"param": "slot12", "value": 60}]}},
        "measures": ["kwh_hdd", "kwh_day", {"name": "floor_cost", "window": "00:00→00:00"}, "room_day",
                     {"name": "min_room_at", "at": "06:00"}, "compressor_starts", "safety_trips"],
        "verdict": {"primary": "kwh_hdd", "better": "lower", "min_gain": 0.08, "weather_band_c": 3.0, "min_n": 5,
                    "guards": [{"measure": "min_room_at", "op": ">=", "value": 19.5}]},
    },
}
