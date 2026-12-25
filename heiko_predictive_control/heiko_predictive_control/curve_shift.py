"""Wspólne przesunięcie krzywej trybów Szczyt G13 (`g13_exec`) i urlopowego (`vacation_exec`): stan „swoich”
wartości i zapis. Sam zapis do pompy robi wyłącznie `experiments._write` (allowlista encji i zakresu ±3)."""
from __future__ import annotations

import logging
from datetime import datetime

from . import db as dbm
from . import experiments

EPS = 0.05
SHIFT_LIKE = f"%{experiments.ALLOWED_ENTITY_SUFFIX}"


def close(a, b) -> bool:
    return a is not None and b is not None and abs(a - b) < EPS


def known(st: dict) -> tuple:
    """Wartości, które tryb uznaje za „swoje”: ostatni zapis, intencja i wartość sprzed zapisu (`prev`, dopóki zapis
    nie został potwierdzony — po braku potwierdzenia pompa może mieć starą albo spóźnioną nową) i `maybe` (cel
    zapisu, który zgłosił błąd, np. timeout — pompa mogła go jednak przyjąć)."""
    return st.get("last_written"), st.get("intent"), st.get("prev"), st.get("maybe")


def save(conn, key: str, st: dict, before: dict) -> None:
    if st != before:
        dbm.set_setting(conn, key, st)


def clear(st: dict) -> None:
    st["base"] = st["last_written"] = st["intent"] = st["prev"] = st["maybe"] = None


def apply(conn, settings: dict, st: dict, current: float, target: float, now: datetime, writer, notify, quiet: bool,
          *, key: str, title: str, log: logging.Logger, log_name: str, mode_name: str, curve_only: bool) -> bool:
    """Zapis `target` przez `experiments._write`; intencja trafia do stanu PRZED zapisem (odporność na restart).

    `curve_only` (urlop): zastępujemy tylko niepotwierdzone zapisy krzywej, bo zapis CWU z tego samego ticku czeka na
    własne potwierdzenie; bez niego niepotwierdzone zapisy tej encji zastępuje samo `_write`."""
    today = now.date().isoformat()
    previous, previous_prev = st.get("intent"), st.get("prev")
    st["intent"], st["prev"] = target, current
    dbm.set_setting(conn, key, st)
    id_before = conn.execute("SELECT MAX(id) FROM pump_writes").fetchone()[0]
    if curve_only:
        conn.execute("UPDATE pump_writes SET confirmed_at = ? WHERE confirmed_at IS NULL AND entity_id LIKE ?",
                     (experiments.SUPERSEDED, SHIFT_LIKE))
    try:
        ok = experiments._write(conn, settings, None, current, target, now, writer, max_step=experiments.G13_MAX_STEP,
                                supersede=not curve_only)
    except ValueError as exc:
        log.error("%s: zapis %s → %s odrzucony przez allowlistę: %s", log_name, current, target, exc)
        ok = False
    id_after = conn.execute("SELECT MAX(id) FROM pump_writes").fetchone()[0]
    if id_after != id_before:                          # allowlista odrzuca przed INSERT-em — cudzego id nie przejmujemy
        st["last_write_id"] = id_after
    if ok:
        st["last_written"], st["maybe"] = target, None
    else:
        # wartość sprzed próby zostaje „swoja” (prev), a cel próby jest możliwy (maybe): pompa mogła go przyjąć mimo błędu
        st["intent"], st["prev"], st["suspended_day"], st["maybe"] = (
            previous, current if previous_prev is None else previous_prev, today, target)
        if not quiet:
            experiments._notify(settings, f"{mode_name} wstrzymany do jutra: HA odrzuciło zapis przesunięcia {target:g}.",
                                notify, title)
    return ok
