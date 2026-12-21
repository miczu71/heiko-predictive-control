"""Alert błędów pompy — WYŁĄCZNIE powiadomienie dla użytkownika (`notify`), nigdy zapis do pompy.
Czyta sensor integracji (`sensor.heiko_heat_pump_error_codes`, atrybut `codes`) i zgłasza każdy kod raz na epizod;
kod, który zniknął, kończy epizod (kolejne wystąpienie = nowe powiadomienie)."""
from __future__ import annotations

import logging
from datetime import datetime

from . import db as dbm
from . import ha_client

logger = logging.getLogger(__name__)

DEFAULT_ENTITY = "sensor.heiko_heat_pump_error_codes"
_STATE_KEY = "pump_errors_state"
_UNAVAILABLE = {"unavailable", "unknown", "", None}
_warned_unreadable = False          # ostrzeżenie o braku encji/listy kodów tylko raz na ciąg nieudanych odczytów

DESCRIPTIONS_PL = {
    "P01": "Zabezpieczenia nadprądowe",
    "P02": "Zabezpieczenie sprężarki przed zanikiem faz",
    "P03": "Ochrona modułu ipm",
    "P04": "Zabezpieczenie przed powrotem oleju do sprężarki",
    "P05": "Sprężarka wyłączona z powodu zbyt wysokiego/niskiego ciśnienia",
    "P06": "Zmniejszona prędkość sprężarki z powodu zbyt wysokiego ciśnienia",
    "P07": "Ogrzewanie wstępne sprężarki",
    "P08": "Ochrona sprężarki przed wysoką temp. tłoczenia",
    "P09": "Ochrona parownika jedn. zewn. przed wysoką/niską temp.",
    "P10": "Ochrona przed wysokim/niskim napięciem",
    "P11": "Sprężarka wyłączona z powody zbyt wysokiej/niskiej temp. otoczenia",
    "P12": "Ograniczenie prędkości sprężarki wg temp. otoczenia",
    "P13": "Ochrona przed zbyt małym przepływem wody",
    "E01": "Błąd komunikacji master i slave",
    "E02": "Awaria modułu komunikacyjnego i kontrolera pcb jedn. zewn.",
    "E03": "Awaria sprężarki – błąd zasilenia (zwarcie)",
    "E04": "Sprężarka – błąd zasilenia (przeciążenie)",
    "E05": "Awaria napędu sprężarki",
    "E06": "Awaria modułu VDC – wysokie/niskie napięcie",
    "E07": "Awaria natężenia",
    "E08": "Awaria eeprom j. zewn.",
    "F01": "Awaria czujnika temp. otoczenia – zewnętrzny - Ta",
    "F02": "Awaria czujnika temp. parownika – zewnętrzny – Tp",
    "F03": "Awaria czujnika tłoczenia gazu – zewnętrzny - Td",
    "F04": "Awaria czujnika temp. ssania gazu – zewnętrzny - Ts",
    "F05": "Awaria czujnika ciśnienia parownika – Ps",
    "F06": "Awaria czujnika ciśnienia skraplacza - Pd",
    "F07": "Awaria przełącznika wys. Ciśnienia",
    "F08": "Awaria przełącznika przepływu",
    "F09": "Awaria wentylatora a",
    "F10": "Awaria wentylatora b",
    "F11": "Błąd ciśnienia ssania",
    "F12": "Błąd ciśnienia tłoczenia",
    "F13": "Awaria pokojowego czujnika temp. -Tr",
    "F14": "Awaria czujnika temp. - cwu – Tw",
    "F15": "Awaria czujnika temp. - chłodzenie/ogrzewanie – Tc",
    "F16": "Awaria czujnika temp. - zasilanie – Tuo",
    "F17": "Awaria czujnika temp. - powrotu – Tui",
    "F18": "Awaria czujnika temp. - wymiennik wewnętrzny – Tup",
    "F21": "Błąd czujnika temp. - zawór mieszający 1 – TV1",
    "F22": "Błąd czujnika temp. - zawór mieszający 2 – TV2",
    "F25": "Błąd komunikacji z wewnętrznym sterownikiem",
    "F27": "Błąd pcb eerom jedn. wewn.",
    "F28": "Błąd sygnału wew. pompy obiegowej pwm",
    "F29": "Awaria – zawór mieszający 1",
    "F30": "Awaria – zawór mieszający 2",
    "S01": "Temp. wymiennika skraplacza zbyt niska",
    "S02": "Zbyt mały przepływ wody",
    "S03": "Awaria przełącznika przepływu wody",
    "S04": "Komunikacja niekompletna / błąd komunikacji?",
    "S05": "Brak komunikacji",
    "S06": "Temp. zasilenia zbyt niska dla chłodzenia",
    "S07": "Temp. zasilenia zbyt wysoka",
    "S08": "Temp. powrotu zbyt niska",
    "S09": "Temp. zasilenia zbyt niska",
    "S10": "Przepływ wody za mały",
    "S11": "Temperatura wody jest zbyt niska w trybie chłodzenia",
    "S12": "Wygrzew jastrychu powiodło",
    "S13": "Awaria zaworu 4-drogowego",
    "S14": "Awaria zaworu 3-drogowego",
}


def _describe(code: str, descriptions: dict) -> str:
    pl = DESCRIPTIONS_PL.get(code)
    en = descriptions.get(code) if isinstance(descriptions, dict) else None
    if pl and en:
        return f"{pl} ({en})"
    return pl or en or "brak opisu"


def check(conn, settings: dict, now: datetime, get_state=ha_client.get_state, notify=ha_client.notify) -> list[str]:
    """Zwraca kody nowo zgłoszone w tym wywołaniu."""
    global _warned_unreadable
    entity = settings.get("heiko_errors_entity") or DEFAULT_ENTITY
    st = get_state(entity)
    if st and st.get("state") in ("unavailable", "unknown"):
        return []
    attrs = (st or {}).get("attributes") or {}
    codes = attrs.get("codes")
    if not st or st.get("state") in _UNAVAILABLE or not isinstance(codes, list):
        if not _warned_unreadable:
            logger.warning("Błędy pompy: nie można odczytać listy kodów z encji %s (brak encji albo atrybutu codes)", entity)
            _warned_unreadable = True
        return []
    _warned_unreadable = False
    codes = [str(c) for c in codes]
    saved = (dbm.get_setting(conn, _STATE_KEY) or {}).get("active") or []
    kept = [c for c in saved if c in codes]                  # zniknięte kody kończą epizod
    new = [c for c in codes if c not in saved]
    if not new:
        if kept != saved:
            dbm.set_setting(conn, _STATE_KEY, {"active": kept})
        return []
    descriptions = attrs.get("descriptions") or {}
    lines = [f"{c}: {_describe(c, descriptions)}" for c in new]
    title = f"Heiko: błąd pompy {', '.join(new)}"
    msg = "\n".join(lines)
    service = settings.get("notify_service", "")
    if service and not notify(service, title, msg):
        logger.warning("Błąd pompy: powiadomienie nie wyszło, ponowię przy następnym cyklu: %s", msg)
        dbm.set_setting(conn, _STATE_KEY, {"active": kept})
        return []
    dbm.set_setting(conn, _STATE_KEY, {"active": kept + new})
    logger.warning("Błąd pompy%s: %s", "" if service else " (brak notify_service, bez powiadomienia)", msg)
    return new


def current(settings: dict, get_state=ha_client.get_state) -> dict:
    """Aktywne kody błędów do kafla „Błędy pompy” na Pulpicie. Tylko odczyt: nie rusza stanu w bazie ani `check()`."""
    entity = settings.get("heiko_errors_entity") or DEFAULT_ENTITY
    st = get_state(entity)
    if not st or st.get("state") in _UNAVAILABLE:
        return {"available": False, "codes": []}
    attrs = st.get("attributes") or {}
    codes = attrs.get("codes")
    if not isinstance(codes, list):
        return {"available": False, "codes": []}
    descriptions = attrs.get("descriptions") or {}
    return {"available": True,
            "codes": [{"code": str(c), "text": _describe(str(c), descriptions)} for c in codes]}
