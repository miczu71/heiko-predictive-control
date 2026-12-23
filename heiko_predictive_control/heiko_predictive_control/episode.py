"""Wspólna końcówka alertów epizodowych (`cop_trend.check`, `forecast_view.drift_check`): jedno powiadomienie na
epizod. Stan w bazie = {"active": bool}."""
from __future__ import annotations

import logging

from . import db as dbm


def alert(conn, state_key: str, breach: bool, title: str, msg: str, service: str, notify, label: str,
          logger: logging.Logger) -> bool:
    """True tylko przy nowym, wysłanym powiadomieniu. `breach` False kończy epizod; brak `service` albo nieudana
    wysyłka nie zapisuje stanu, więc kolejny przebieg ponowi próbę."""
    active = bool((dbm.get_setting(conn, state_key) or {}).get("active"))
    if not breach:
        if active:
            dbm.set_setting(conn, state_key, {"active": False})
        return False
    if active:
        return False
    if not service:
        logger.warning("%s: brak notify_service, bez powiadomienia (ponowię po ustawieniu usługi): %s", label, msg)
        return False
    if not notify(service, title, msg):
        logger.warning("%s: powiadomienie nie wyszło, ponowię przy następnym przebiegu: %s", label, msg)
        return False
    dbm.set_setting(conn, state_key, {"active": True})
    logger.warning("%s: %s", label, msg)
    return True
