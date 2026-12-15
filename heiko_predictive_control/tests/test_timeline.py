"""Oś doby na Pulpicie: ceny godzin z harmonogramu taryfy, okno G13, znaczniki i „co dalej”."""
import json
from datetime import datetime

import pytest

from heiko_predictive_control import experiments, db as dbm
from heiko_predictive_control import g13_exec, tail_cut, tariff_feed, timeline, web

NOW = datetime(2026, 11, 6, 10, 30)                      # piątek
ON = {"g13_peak_enabled": True, "heiko_enabled": True}


def price_of(h):
    """(strefa, szczyt, cena) — neutralny układ G13: szczyt 7–13 i 16–21."""
    if 7 <= h < 13:
        return "morning_peak", True, 0.9
    if 16 <= h < 21:
        return "evening_peak", True, 1.5
    return "other", False, 0.6


@pytest.fixture
def conn():
    c = dbm.get_conn(":memory:")
    dbm.migrate(c)
    return c


def seed(conn, rows=None, hours=range(24), day=NOW):
    for h in hours:
        zone, peak, gross = (rows or price_of)(h)
        conn.execute("INSERT OR REPLACE INTO tariff_hours (hour, tariff, zone, is_peak, level, gross, confidence, fetched_at) "
                     "VALUES (?, 'G13', ?, ?, 'x', ?, 'invoice', ?)",
                     (f"{day:%Y-%m-%d}T{h:02d}", zone, int(peak), gross, NOW.isoformat()))
    conn.commit()


def build(conn, settings=ON, now=NOW):
    return timeline.build(conn, settings, now, tariff_feed.for_settings(conn, settings), web._running_test_view)


def add_test(conn, *steps, step=0):
    conn.execute("INSERT INTO tests (kind, status, started, schedule, step, baseline) "
                 "VALUES ('zapis', 'w_toku', '2026-11-06T09:00:00', ?, ?, 0)",
                 (json.dumps([{"at": at, "value": v} for at, v in steps]), step))
    conn.commit()


def test_full_day_prices_segments_texts(conn):
    seed(conn)
    t = build(conn)
    assert t["now"] == 10.5
    assert [p["h"] for p in t["prices"]] == list(range(24))
    assert t["prices"][16] == {"h": 16, "price": 1.5, "peak": True}
    assert t["segments"] == [
        {"from": 0, "to": 7, "price": 0.6, "peak": False}, {"from": 7, "to": 13, "price": 0.9, "peak": True},
        {"from": 13, "to": 16, "price": 0.6, "peak": False}, {"from": 16, "to": 21, "price": 1.5, "peak": True},
        {"from": 21, "to": 24, "price": 0.6, "peak": False}]
    assert t["subtitle"] == "tanieje o 13:00"
    assert t["peak_hours_text"] == "Godziny szczytu: 7:00–13:00, 16:00–21:00"
    assert build(conn, now=NOW.replace(hour=14))["subtitle"] == "drożeje o 16:00"


def test_no_price_change_until_midnight(conn):
    seed(conn)
    assert build(conn, now=NOW.replace(hour=22))["subtitle"] == ""


def test_day_without_peak(conn):
    seed(conn, lambda h: ("other", False, 0.6))
    t = build(conn)
    assert t["peak_hours_text"] == "Dziś bez godzin szczytu" and t["subtitle"] == ""
    assert t["segments"] == [{"from": 0, "to": 24, "price": 0.6, "peak": False}]
    assert t["g13_band"] is None and t["marks"] == [] and t["next"] == []


def test_incomplete_day_keeps_the_rest_working(conn):
    seed(conn, hours=range(23))
    dbm.set_setting(conn, tail_cut.STATE_KEY, {"cuts": ["2026-11-06T09:15:00"]})
    t = build(conn)
    assert t["prices"] is None and t["segments"] is None
    assert t["subtitle"] == "" and t["peak_hours_text"] == ""
    assert t["g13_band"] is None and [m["kind"] for m in t["marks"]] == ["tail"]


def test_g13_band_marks_and_next(conn):
    seed(conn)
    t = build(conn)
    assert t["g13_band"] == {"from": 16, "to": 21, "info": "G13 16:00–21:00: przesunięcie krzywej −3"}
    assert t["g13_preheat"] == {"from": 13, "to": 16, "info": "G13 13:00–16:00: dogrzewanie, przesunięcie krzywej +1"}
    assert t["marks"] == [
        {"h": 13.0, "label": "+1", "info": "13:00: G13 przesunięcie krzywej +1", "kind": "g13"},
        {"h": 16.0, "label": "−3", "info": "16:00: G13 przesunięcie krzywej −3", "kind": "g13"},
        {"h": 21.0, "label": "baz.", "info": "21:00: G13 powrót do bazowego", "kind": "g13"}]
    assert t["next"] == [{"at": "13:00", "text": "G13: przesunięcie krzywej +1", "kind": "g13"},
                         {"at": "16:00", "text": "G13: przesunięcie krzywej −3", "kind": "g13"},
                         {"at": "21:00", "text": "G13: powrót do bazowego", "kind": "g13"}]
    assert [n["at"] for n in build(conn, now=NOW.replace(hour=16, minute=0))["next"]] == ["21:00"]


def test_g13_zero_shift_label_and_off(conn):
    seed(conn)
    zero = build(conn, {**ON, "g13_peak_preheat_shift": 0})
    assert zero["marks"][0]["label"] == "0" and zero["g13_preheat"] is None     # bez podniesienia nie ma „dogrzewania”
    off = build(conn, {})
    assert off["g13_band"] is None and off["g13_preheat"] is None and off["marks"] == [] and off["next"] == []


def test_running_test_today(conn):
    seed(conn)
    add_test(conn, ("2026-11-06T14:30", 2.0))
    t = build(conn)
    mark = next(m for m in t["marks"] if m["kind"] == "test")
    assert mark == {"h": 14.5, "label": "test", "info": "14:30: test „Test zapisu (poza sezonem)” ustawi 2", "kind": "test"}
    assert [m["h"] for m in t["marks"]] == [14.5] and t["g13_band"] is None      # test ma pierwszeństwo nad G13
    assert t["next"][0] == {"at": "14:30", "text": "Test „Test zapisu (poza sezonem)”: nastawa 2", "kind": "test",
                            "iso": "2026-11-06T14:30:00"}


@pytest.mark.parametrize("at, mark_h, next_at", [
    ("2026-11-07T00:00", 24.0, "00:00"),
    ("2026-11-07T06:00", None, "07.11 06:00"),
])
def test_running_test_later_days(conn, at, mark_h, next_at):
    seed(conn)
    add_test(conn, (at, 1.0))
    t = build(conn, {})
    assert [m["h"] for m in t["marks"]] == ([] if mark_h is None else [mark_h])
    assert [n["at"] for n in t["next"]] == [next_at]


def test_tail_cuts_only_today(conn):
    seed(conn)
    dbm.set_setting(conn, tail_cut.STATE_KEY, {"cuts": ["2026-11-05T23:00:00", "2026-11-06T03:45:00"]})
    t = build(conn, {})
    assert t["marks"] == [{"h": 3.75, "label": "cięcie", "info": "03:45: odcięcie ogona grzania", "kind": "tail"}]
    assert t["next"] == []


def test_failing_parts_are_skipped_with_warning(conn, monkeypatch, caplog):
    seed(conn)
    dbm.set_setting(conn, g13_exec.STATE_KEY, {})
    dbm.set_setting(conn, tail_cut.STATE_KEY, {"cuts": ["nie-data"]})

    def boom(*a):
        raise ValueError("x")

    monkeypatch.setattr("heiko_predictive_control.g13_view.timeline_view", boom)
    t = timeline.build(conn, ON, NOW, tariff_feed.for_settings(conn, ON), boom)
    assert t["marks"] == [] and t["g13_band"] is None and t["prices"] is not None
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 3


def test_g13_hidden_while_a_test_takes_priority(conn, monkeypatch):
    seed(conn)
    monkeypatch.setattr(experiments, "g13_yield_test", lambda c: {"id": 1})
    t = build(conn)
    assert t["g13_band"] is None and not [m for m in t["marks"] if m["kind"] == "g13"]


def test_running_testkit_kind_shows_title_not_key(conn):
    seed(conn)
    conn.execute("INSERT INTO tests (kind, status, started, schedule, step, baseline) "
                 "VALUES ('slot12_ab', 'w_toku', '2026-11-06T09:00:00', ?, 0, 0)",
                 (json.dumps([{"at": "2026-11-06T14:30", "value": 5}]),))
    conn.commit()
    t = build(conn)
    assert t["next"][0]["text"] == "Test „Sprężarka na min. obrotach: 5 vs 60 min”: nastawa 5 min"


def test_g13_band_shown_in_vacation_mode(conn):
    seed(conn)
    vacation = {**ON, "vacation_enabled": True, "vacation_from": "2026-11-01", "vacation_to": "2026-11-20"}
    t = build(conn, settings=vacation)
    assert t["g13_band"] == {"from": 16, "to": 21, "info": "G13 16:00–21:00: urlop: szczyt −3"}
    assert [(m["h"], m["label"]) for m in t["marks"] if m["kind"] == "g13"] == [(16.0, "−3"), (21.0, "urlop")]
    assert t["g13_preheat"] is None                   # urlop: bez dogrzewania
