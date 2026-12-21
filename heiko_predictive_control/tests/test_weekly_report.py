"""Raport tygodniowy (H4c, `docs/PLAN_H4c.md`): poniedziałek 8:00, znacznik w bazie, dziury w danych, LTS opcjonalne."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from heiko_predictive_control import db as dbm
from heiko_predictive_control import weekly_report

TZ = ZoneInfo("Europe/Warsaw")
OUT = "sensor.test_outdoor"
SETTINGS = {"outdoor_temp_entity": OUT, "timezone": "Europe/Warsaw", "notify_service": "notify.kacper"}
MON = date(2026, 11, 9)                      # poniedziałek tygodnia wysyłki
MON_8 = datetime(2026, 11, 9, 8, 0, tzinfo=TZ)
TITLE = "Heiko Predictive: raport tygodniowy 02.11–08.11"
CUR = [MON - timedelta(days=i) for i in range(7, 0, -1)]      # 02.11 … 08.11
PREV = [MON - timedelta(days=i) for i in range(14, 7, -1)]    # 26.10 … 01.11


@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "t.db")
    c = dbm.get_conn(path)
    dbm.migrate(c)
    c.close()
    return path


@pytest.fixture
def conn(db_path):
    return dbm.get_conn(db_path)


def row(day, **values):
    midnight = datetime(day.year, day.month, day.day, tzinfo=TZ)
    return {"start": int(midnight.timestamp() * 1000), **values}


def zones(kwh, cheap):
    """Dwie strefy: `night` (tania) i `day` (szczyt), udział taniej = `cheap`."""
    return {"night": {"kwh": kwh * cheap, "pln": 0.0, "pv_kwh": 0.0},
            "day": {"kwh": kwh * (1 - cheap), "pln": 0.0, "pv_kwh": 0.0}}


def day(kwh=0.0, pln=0.0, cheap=0.71, ac=(0.0, 0.0), zone_map=None):
    return {"kwh": kwh, "pln": pln, "zones": zone_map if zone_map is not None else zones(kwh, cheap),
            "ac": ac}


EMPTY = day()


def make_build(usage, calls=None):
    """Zamiennik `costs.build` dla dni z `usage` (doba → `day(...)`); kształt jak wynik „day”."""
    def build(conn, settings, a, b, now, group="auto", today_fn=None):
        if calls is not None:
            calls.append((a, b, group))
        buckets, zs, kwh, pln, ac_kwh, ac_pln = [], {}, 0.0, 0.0, 0.0, 0.0
        d = a
        while d <= b:
            u = usage.get(d, EMPTY)
            buckets.append({"key": d.isoformat(), "total": {"kwh": u["kwh"], "pln": u["pln"], "zones": u["zones"]},
                            "floor": {"kwh": u["kwh"], "pln": u["pln"]}, "dhw": {"kwh": 0.0, "pln": 0.0}})
            for name, z in u["zones"].items():
                acc = zs.setdefault(name, {"kwh": 0.0, "pln": 0.0, "pv_kwh": 0.0})
                acc["kwh"] += z["kwh"]
            kwh += u["kwh"]
            pln += u["pln"]
            ac_kwh += u["ac"][0]
            ac_pln += u["ac"][1]
            d += timedelta(days=1)
        return {"buckets": buckets, "coverage": {"floor": {"oldest": None}, "dhw": {"oldest": None}},
                "totals": {"total": {"kwh": kwh, "pln": pln, "zones": zs}, "ac": {"kwh": ac_kwh, "pln": ac_pln},
                           "floor": {"kwh": kwh, "pln": pln}, "dhw": {"kwh": 0.0, "pln": 0.0}}}
    return build


class Lts:
    """Statystyki dobowe temperatury zewnętrznej; `temps` = {doba: średnia}, `None` = LTS niedostępne."""

    def __init__(self, temps):
        self.temps, self.calls = temps, []

    def __call__(self, ids, start_iso, end_iso, period="hour"):
        self.calls.append((list(ids), start_iso, end_iso, period))
        if self.temps is None:
            return None
        return {OUT: [row(d, mean=t) for d, t in sorted(self.temps.items())]}


class Notify:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def __call__(self, service, title, message, data=None):
        self.calls.append((service, title, message))
        return self.ok


def full_temps(days=None):
    return {d: 9.0 for d in (days or PREV + CUR)}     # HDD = 14 − 9 = 5 na dobę


def example_usage():
    """Bieżący tydzień 85 kWh / 62 zł, poprzedni 76 kWh / 55 zł; poddasze 10 kWh/8 zł i 7 kWh/5 zł."""
    cur_kwh = [12, 12, 12, 12, 12, 12, 13]
    cur_pln = [9, 9, 9, 9, 9, 9, 8]
    prev_kwh = [11, 11, 11, 11, 11, 11, 10]
    prev_pln = [8, 8, 8, 8, 8, 8, 7]
    usage = {}
    for d, k, p in zip(CUR, cur_kwh, cur_pln):
        usage[d] = day(k, p, cheap=0.71)
    for d, k, p in zip(PREV, prev_kwh, prev_pln):
        usage[d] = day(k, p, cheap=0.68)
    usage[CUR[0]] = day(12, 9, cheap=0.71, ac=(10.0, 8.0))
    usage[PREV[0]] = day(11, 8, cheap=0.68, ac=(7.0, 5.0))
    return usage


def run(conn, now, usage, temps=None, notify=None, lts=None):
    notify = notify or Notify()
    lts = lts if lts is not None else Lts(full_temps() if temps is None else temps)
    result = weekly_report.run(conn, SETTINGS, now, notify=notify, get_statistics=lts)
    return result, notify, lts


@pytest.fixture
def build(monkeypatch):
    calls = []

    def install(usage):
        fake = make_build(usage, calls)
        monkeypatch.setattr(weekly_report.costs, "build", fake)
        return calls
    return install


def test_nothing_before_monday_8(conn, build):
    build(example_usage())
    result, notify, _ = run(conn, datetime(2026, 11, 9, 7, 59, tzinfo=TZ), {})
    assert result is None
    assert notify.calls == []


def test_sunday_evening_catches_missed_monday(conn, build):
    """Niedziela 22:00 należy do tygodnia z poniedziałkiem 02.11: brak wysyłki w poniedziałek → nadrobienie."""
    build(example_usage())
    result, notify, _ = run(conn, datetime(2026, 11, 8, 22, 0, tzinfo=TZ), {})
    assert result == "sent" and len(notify.calls) == 1
    assert dbm.get_setting(conn, "weekly_report_state") == {"week": "2026-11-02"}


def test_monday_8_sends_and_sets_marker(conn, build):
    build(example_usage())
    result, notify, _ = run(conn, MON_8, {})
    assert result == "sent"
    assert len(notify.calls) == 1
    service, title, _ = notify.calls[0]
    assert service == "notify.kacper" and title == TITLE
    assert dbm.get_setting(conn, "weekly_report_state") == {"week": "2026-11-09"}


def test_report_numbers_and_comparison(conn, build):
    build(example_usage())
    _, notify, _ = run(conn, MON_8, {})
    assert notify.calls[0][2] == (
        "Zużycie: 85 kWh, 62 zł (poprzednio 76 kWh, 55 zł)\n"
        "Na stopniodzień: 2,43 kWh (poprzednio 2,17)\n"
        "Tania strefa: 71% (poprzednio 68%)\n"
        "Poddasze: 10 kWh, 8 zł (poprzednio 7 kWh, 5 zł)")


def test_same_week_second_run_and_restart_send_nothing(conn, db_path, build):
    build(example_usage())
    run(conn, MON_8, {})
    later, notify, _ = run(conn, datetime(2026, 11, 9, 12, 0, tzinfo=TZ), {})
    assert later is None and notify.calls == []
    restarted = dbm.get_conn(db_path)
    result, notify2, _ = run(restarted, datetime(2026, 11, 10, 9, 0, tzinfo=TZ), {})
    assert result is None and notify2.calls == []


def test_wednesday_without_marker_sends(conn, build):
    build(example_usage())
    result, notify, _ = run(conn, datetime(2026, 11, 11, 10, 0, tzinfo=TZ), {})
    assert result == "sent" and len(notify.calls) == 1


def test_marker_from_previous_week_does_not_block(conn, build):
    build(example_usage())
    dbm.set_setting(conn, "weekly_report_state", {"week": "2026-11-02"})
    result, _, _ = run(conn, MON_8, {})
    assert result == "sent"


def test_outside_season_nothing_and_no_lts(conn, build):
    calls = build(example_usage())
    result, notify, lts = run(conn, datetime(2027, 4, 19, 8, 0, tzinfo=TZ), {})
    assert result is None and notify.calls == [] and lts.calls == [] and calls == []


def test_gaps_partial_days_and_no_temperature_days(conn, build):
    usage = {d: day(10, 1.0, cheap=0.71) for d in CUR[:5]}     # 02.11–06.11: 50 kWh z temperaturą
    usage[CUR[6]] = day(10, 1.0, cheap=0.71)                    # 08.11: kWh, ale bez temperatury
    build(usage)
    temps = {d: 9.0 for d in CUR[:5]}
    result, notify, _ = run(conn, MON_8, {}, temps=temps)
    assert result == "sent"
    assert notify.calls[0][2] == (
        "Zużycie: 60 kWh, 6 zł\n"
        "Na stopniodzień: 2,00 kWh\n"
        "Tania strefa: 71%\n"
        "Poddasze: 0 kWh, 0 zł\n"
        "Dane z 6/7 dób.")


def test_empty_current_week_no_send_no_marker(conn, build):
    build({})
    result, notify, _ = run(conn, MON_8, {})
    assert result is None and notify.calls == []
    assert dbm.get_setting(conn, "weekly_report_state") is None


def test_notify_failure_no_marker_then_retry(conn, build):
    build(example_usage())
    result, _, _ = run(conn, MON_8, {}, notify=Notify(ok=False))
    assert result is None
    assert dbm.get_setting(conn, "weekly_report_state") is None
    result2, notify, _ = run(conn, datetime(2026, 11, 9, 9, 0, tzinfo=TZ), {})
    assert result2 == "sent" and len(notify.calls) == 1


def test_lts_unavailable_report_without_degree_days(conn, build):
    build(example_usage())
    result, notify, _ = run(conn, MON_8, {}, lts=Lts(None))
    assert result == "sent"
    msg = notify.calls[0][2]
    assert "Na stopniodzień: brak danych" in msg
    assert msg.startswith("Zużycie: 85 kWh, 62 zł (poprzednio 76 kWh, 55 zł)")


def test_no_other_zone_skips_cheap_line(conn, build):
    usage = example_usage()
    for d in CUR:                                # bieżący tydzień tylko w strefie „all” (G11)
        usage[d] = day(12, 9, zone_map={"all": {"kwh": 12.0, "pln": 9.0, "pv_kwh": 0.0}})
    build(usage)
    _, notify, _ = run(conn, MON_8, {})
    assert "Tania strefa" not in notify.calls[0][2]


def test_comparison_with_six_days_shows_note(conn, build):
    usage = example_usage()
    usage[PREV[0]] = day()                       # 26.10 bez zużycia → porównawczy tydzień 6/7
    build(usage)
    _, notify, _ = run(conn, MON_8, {})
    msg = notify.calls[0][2]
    assert msg.endswith("Poprzedni tydzień: dane z 6/7 dób.")
    assert "(poprzednio" in msg


def test_empty_comparison_week_has_no_parentheses(conn, build):
    usage = {d: day(v, p, cheap=0.71) for d, v, p in zip(CUR, [12, 12, 12, 12, 12, 12, 13], [9] * 7)}
    build(usage)
    _, notify, _ = run(conn, MON_8, {}, temps={d: 9.0 for d in CUR})
    msg = notify.calls[0][2]
    assert "(" not in msg
    assert msg.startswith("Zużycie: 85 kWh, 63 zł\n")
    assert "Poprzedni tydzień" not in msg


def test_warm_week_zero_degree_days_is_not_missing_data(conn, build):
    build(example_usage())                                       # są temperatury, ale 20 °C → 0 stopniodni
    result, notify, _ = run(conn, MON_8, {}, temps={d: 20.0 for d in PREV + CUR})
    assert result == "sent"
    msg = notify.calls[0][2]
    assert "Na stopniodzień: bez grzania (0 stopniodni)" in msg
    assert "brak danych" not in msg


def test_savings_line_added(conn, build, monkeypatch):
    build(example_usage())
    monkeypatch.setattr(weekly_report.savings, "build", lambda *a, **k: {"total": {
        "verdict": "oszczędność", "kwh": 45.0, "kwh_lo": 20.0, "kwh_hi": 70.0, "pln": 30.0}})
    _, notify, _ = run(conn, MON_8, {})
    assert notify.calls[0][2].endswith("Tryby w sezonie: oszczędność ok. 45 kWh, ok. 30 zł (przedział 95%: 20 do 70 kWh).")


def test_savings_and_forecast_build_accept_fake_costs_shape(conn, build):
    """Atrapa `costs.build` ma kształt używany przez savings/forecast_view — bez KeyError połykanego przez except."""
    build(example_usage())
    assert weekly_report.savings.build(conn, SETTINGS, MON_8)["status"] == "brak_temperatury"
    assert weekly_report.forecast_view.build(conn, SETTINGS, MON_8)["status"] == "brak prognozy"


def test_savings_failure_does_not_block_report(conn, build, monkeypatch):
    build(example_usage())

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(weekly_report.savings, "build", boom)
    result, notify, _ = run(conn, MON_8, {})
    assert result == "sent" and "Tryby" not in notify.calls[0][2]


def test_forecast_line_added(conn, build, monkeypatch):
    build(example_usage())
    monkeypatch.setattr(weekly_report.forecast_view, "build", lambda *a, **k: {
        "status": "ok", "week": {"days": 7, "hdd": 70.0, "kwh": 105.0, "pln": 52.5}})
    _, notify, _ = run(conn, MON_8, {})
    assert notify.calls[0][2].endswith("Prognoza na 7 dób: ok. 105 kWh, ok. 52 zł.")


def test_forecast_failure_does_not_block_report(conn, build, monkeypatch):
    build(example_usage())

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(weekly_report.forecast_view, "build", boom)
    result, notify, _ = run(conn, MON_8, {})
    assert result == "sent" and "Prognoza" not in notify.calls[0][2]
