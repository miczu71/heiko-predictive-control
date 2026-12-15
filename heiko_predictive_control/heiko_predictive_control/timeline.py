"""Oś doby na Pulpicie: ceny godzin z harmonogramu taryfy (`TariffFeed.at`, nic na sztywno), okno Szczytu G13,
znaczniki dzisiejszych zmian (G13, test, odcięcia ogona) i lista tego, co dalej. **Tylko odczyt**."""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from . import db as dbm
from . import g13_view, tail_cut

logger = logging.getLogger(__name__)


def _frac(t: datetime) -> float:
    return round(t.hour + t.minute / 60 + t.second / 3600, 4)


def _prices(feed, now: datetime) -> list[dict] | None:
    """24 godziny doby lokalnej albo None, gdy harmonogram nie ma którejkolwiek z nich."""
    out = []
    for h in range(24):
        row = feed.at(datetime.combine(now.date(), time(h)))
        if row is None:
            return None
        out.append({"h": h, "price": row.gross, "peak": row.is_peak})
    return out


def _segments(prices: list[dict]) -> list[dict]:
    out: list[dict] = []
    for p in prices:
        if out and (out[-1]["price"], out[-1]["peak"]) == (p["price"], p["peak"]):
            out[-1]["to"] = p["h"] + 1
        else:
            out.append({"from": p["h"], "to": p["h"] + 1, "price": p["price"], "peak": p["peak"]})
    return out


def _subtitle(prices: list[dict], hour: int) -> str:
    """Pierwsza zmiana ceny po bieżącej godzinie (do północy)."""
    current = prices[hour]["price"]
    for p in prices[hour + 1:]:
        if p["price"] != current:
            return f"{'tanieje' if p['price'] < current else 'drożeje'} o {p['h']:02d}:00"
    return ""


def _peak_text(prices: list[dict]) -> str:
    spans: list[list[int]] = []
    for p in prices:
        if not p["peak"]:
            continue
        if spans and spans[-1][1] == p["h"]:
            spans[-1][1] += 1
        else:
            spans.append([p["h"], p["h"] + 1])
    if not spans:
        return "Dziś bez godzin szczytu"
    return "Godziny szczytu: " + ", ".join(f"{a}:00–{b}:00" for a, b in spans)


def _g13(conn, settings: dict, now: datetime):
    view = g13_view.timeline_view(conn, settings, now)
    if view is None:
        return None, None, [], []
    midnight = datetime.combine(now.date(), time())
    upcoming = [(midnight + timedelta(hours=n["h"]), f"{n['h']:02d}:00", n["text"], "g13") for n in view["next"]]
    return view["band"], view["preheat"], view["marks"], upcoming


def _test(conn, now: datetime, test_view):
    """Następny krok trwającego testu: znacznik, gdy wypada dziś (albo o północy kończącej dobę), i wpis „co dalej”."""
    test = test_view(conn)
    if not test or not test.get("next_iso"):
        return [], []
    at = datetime.fromisoformat(test["next_iso"])
    today = at.date() == now.date()
    midnight = at == datetime.combine(now.date() + timedelta(days=1), time())
    marks = []
    if today or midnight:
        marks = [{"h": 24.0 if midnight else _frac(at), "label": "test", "kind": "test",
                  "info": f"{at:%H:%M}: test „{test['title']}” ustawi {test['next_value']}"}]
    label = f"{at:%H:%M}" if today or midnight else f"{at:%d.%m %H:%M}"
    return marks, [(at, label, f"Test „{test['title']}”: nastawa {test['next_value']}", "test")]


def _tail(conn, now: datetime) -> list[dict]:
    """Dzisiejsze odcięcia ogona grzania; przyszłych nie zgadujemy."""
    cuts = (dbm.get_setting(conn, tail_cut.STATE_KEY) or {}).get("cuts") or []
    return [{"h": _frac(t), "label": "cięcie", "info": f"{t:%H:%M}: odcięcie ogona grzania", "kind": "tail"}
            for t in map(datetime.fromisoformat, cuts) if t.date() == now.date()]


def build(conn, settings: dict, now: datetime, feed, test_view) -> dict:
    """`now` = czas lokalny bez strefy; `test_view(conn)` = widok trwającego testu (`web._running_test_view`).
    Błąd w części G13, testu albo ogona pomija tylko tę część."""
    prices = _prices(feed, now)
    out: dict = {"now": _frac(now), "prices": prices,
                 "segments": None if prices is None else _segments(prices),
                 "subtitle": "" if prices is None else _subtitle(prices, now.hour),
                 "peak_hours_text": "" if prices is None else _peak_text(prices),
                 "g13_band": None, "g13_preheat": None, "marks": [], "next": []}
    upcoming: list[tuple[datetime, str, str, str]] = []
    try:
        band, preheat, marks, steps = _g13(conn, settings, now)
        out["g13_band"] = band
        out["g13_preheat"] = preheat
        out["marks"] += marks
        upcoming += steps
    except Exception:
        logger.warning("oś doby: pomijam Szczyt G13", exc_info=True)
    try:
        marks, steps = _test(conn, now, test_view)
        out["marks"] += marks
        upcoming += steps
    except Exception:
        logger.warning("oś doby: pomijam test w toku", exc_info=True)
    try:
        out["marks"] += _tail(conn, now)
    except Exception:
        logger.warning("oś doby: pomijam odcięcia ogona", exc_info=True)
    out["marks"].sort(key=lambda m: m["h"])
    out["next"] = [{"at": label, "text": text, "kind": kind, **({"iso": at.isoformat()} if kind == "test" else {})}
                   for at, label, text, kind in sorted(upcoming) if at > now]
    return out
