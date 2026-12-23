"""Katalog miar testów (E3): doby wariantów, kontekst, miary `arm`/`test` i `evaluate`.

Czysty odczyt bazy (poza `inertia_refit` — ma skutek uboczny jak legacy `experiments._result`). Bez HA i sieci:
kWh doby wstrzykiwane przez `Ctx.day_kwh`. Stałe i legacy-funkcje importowane z `experiments` / `floor_learn`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from statistics import mean, median
from typing import Callable
from zoneinfo import ZoneInfo

from .. import db as dbm
from .. import experiments as ex
from .. import dhw_cycles, floor_learn, heating_runs, summaries
from .verdict import decide

RUN_LOOKBACK = timedelta(hours=24)      # tak daleko przed oknem doby szukamy biegu grzania, który w nie wchodzi
MIN_OUTDOOR_COVERAGE = 0.9              # `kwh_hdd`: część cykli doby z temp. zewnętrzną, poniżej której doba odpada

_WINDOW_RE = re.compile(r"(\d{2}):(\d{2})\s*(?:→|-)\s*(\d{2}):(\d{2})")   # ta sama gramatyka co schema.WINDOW_RE


@dataclass(frozen=True)
class ArmDay:
    """Doba wariantu: lokalne, naiwne czasy strefy `settings["timezone"]`, przedział [start, end)."""
    arm: str
    start: datetime
    end: datetime


@dataclass
class Ctx:
    conn: object
    settings: dict
    now: datetime | None
    test: object = None
    day_kwh: Callable | None = None

    def __post_init__(self):
        self.default_day_kwh = self.day_kwh is None
        if self.day_kwh is None:
            self.day_kwh = lambda *a: ex._day_kwh(*a)        # późne wiązanie (podmiana w testach)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.settings.get("timezone") or "Europe/Warsaw")


@dataclass(frozen=True)
class Measure:
    scope: str                                # "arm" | "test"
    fn: Callable


def _window(day: date, window: str) -> tuple[datetime, datetime]:
    """Okno `HH:MM→HH:MM` od dnia `day`; koniec nie późniejszy niż początek = następny dzień (13:00→13:00 = doba)."""
    m = _WINDOW_RE.fullmatch(window)
    if not m:
        raise ValueError(f"okno {window!r}")
    h1, m1, h2, m2 = (int(g) for g in m.groups())
    start = datetime.combine(day, time(h1, m1))
    end = datetime.combine(day, time(h2, m2))
    return start, end if end > start else end + timedelta(days=1)


def arm_days_from_steps(steps: list[dict], label: Callable[[dict], str]) -> list[ArmDay]:
    """Doba = od kroku do następnego (ostatni krok to powrót do bazy, nie doba)."""
    return [ArmDay(label(cur), datetime.fromisoformat(cur["at"]), datetime.fromisoformat(nxt["at"]))
            for cur, nxt in zip(steps, steps[1:])]


def arm_days_from_plan(arms_by_day: dict[str, str], window: str = "00:00→00:00") -> list[ArmDay]:
    """Doba wariantu = okno od `HH:MM` dnia do `HH:MM` następnego dnia (weekend nie skraca doby)."""
    return [ArmDay(arm, *_window(date.fromisoformat(iso), window)) for iso, arm in arms_by_day.items()]


def _avg_outdoor(conn, start: datetime, end: datetime) -> float | None:
    return conn.execute("SELECT AVG(outdoor_temp_c) FROM cycles WHERE loop = 'heiko' AND ts >= ? AND ts < ?",
                        (start.isoformat(), end.isoformat())).fetchone()[0]


def _hdd(conn, start: datetime, end: datetime) -> float | None:
    """Stopniodzień grzania okna; None, gdy brak temp. zewnętrznej."""
    out = _avg_outdoor(conn, start, end)
    return None if out is None else max(0.0, floor_learn.HEATING_MAX_OUTDOOR_C - out)


def _outdoor_coverage(ctx: Ctx, start: datetime, end: datetime) -> float:
    """Jaka część okresów cyklu pętli A w oknie ma próbkę temp. zewn. Długość okresu to mediana odstępów wszystkich
    cykli heiko w oknie (1–60 min), a nie bieżące `cycle_interval_min`, które mogło się zmienić od tamtej doby; mniej
    niż 2 cykle → 0. Liczone są okresy, nie wiersze: dodatkowe cykle (np. po restarcie) nie zakrywają luki."""
    rows = ctx.conn.execute("SELECT ts, outdoor_temp_c FROM cycles WHERE loop = 'heiko' AND ts >= ? AND ts < ? "
                            "ORDER BY ts", (start.isoformat(), end.isoformat())).fetchall()
    if len(rows) < 2:
        return 0.0
    times = [datetime.fromisoformat(r[0]) for r in rows]
    spacing = median(b - a for a, b in zip(times, times[1:]))
    step = min(max(spacing, timedelta(minutes=1)), timedelta(minutes=60))
    return len({(t - start) // step for t, r in zip(times, rows) if r[1] is not None}) / ((end - start) / step)


def outdoor_c(ctx: Ctx, days: list[ArmDay]) -> float | None:
    """Kowariata: średnia z dobowych średnich temp. zewn. (nie miara)."""
    temps = [t for t in (_avg_outdoor(ctx.conn, d.start, d.end) for d in days) if t is not None]
    return round(mean(temps), 1) if temps else None


def _to_utc(naive: datetime, tz: ZoneInfo) -> datetime:
    return naive.replace(tzinfo=tz).astimezone(timezone.utc)


# --- miary `arm` ---

def kwh_day(ctx: Ctx, days: list[ArmDay]) -> dict:
    if ctx.now is None and ctx.default_day_kwh:           # domyślny hook dotyka HA i wymaga `now` — doby pomijamy
        return {"value": None, "n": 0}
    values = [v for v in (ctx.day_kwh(ctx.conn, ctx.settings, d.start.date(), ctx.now) for d in days) if v is not None]
    return {"value": round(mean(values), 2) if values else None, "n": len(values)}


def zone_spread(ctx: Ctx, days: list[ArmDay]) -> dict:
    """Pula próbek wariantu (jak legacy `_p0_result`): rozrzut stref w standby."""
    mode: dict = {}
    zones: dict = {}
    n_zones = 0
    for d in days:
        samples = summaries.zone_samples(ctx.conn, ctx.settings, int(d.start.replace(tzinfo=ctx.tz).timestamp()),
                                         int(d.end.replace(tzinfo=ctx.tz).timestamp()))
        if samples:
            mode.update(samples[0])
            zones.update(samples[1])
            n_zones = samples[2]
    spread = summaries.standby_spread(mode, zones, n_zones) if n_zones else None
    return {"value": spread and spread["spread_c"], "spread_c": spread and spread["spread_c"],
            "zones_avg_c": spread and spread["zones_avg_c"], "samples": spread["samples"] if spread else 0,
            "n": len(days)}


def _has_energy_row(conn, day: date) -> bool:
    return conn.execute("SELECT 1 FROM daily_summary WHERE day = ? AND topic = 'energy'",
                        (day.isoformat(),)).fetchone() is not None


def _window_runs(conn, start_utc: datetime, end_utc: datetime) -> list[tuple[dict, float]]:
    """(bieg, część jego czasu w oknie) dla biegów grzania wchodzących w okno; także zaczętych przed oknem."""
    out = []
    for r in heating_runs.load_range(conn, start_utc - RUN_LOOKBACK, end_utc):
        start, end = datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])
        if end > start:
            share = (min(end, end_utc) - max(start, start_utc)) / (end - start)
        else:
            share = 1.0 if start >= start_utc else 0.0
        if share > 0:
            out.append((r, share))
    return out


def floor_cost(ctx: Ctx, days: list[ArmDay], window: str, per: str | None = None) -> dict:
    per_day = []
    for d in days:
        start, end = _window(d.start.date(), window)
        runs = _window_runs(ctx.conn, _to_utc(start, ctx.tz), _to_utc(end, ctx.tz))
        if any(r.get("cost_pln") is None for r, _ in runs):              # koszt nieznany to nie zero
            continue
        if not runs and not _has_energy_row(ctx.conn, d.start.date()):
            continue
        cost = sum(r["cost_pln"] * share for r, share in runs)
        if per == "hdd":
            hdd = _hdd(ctx.conn, start, end)
            if hdd is None or hdd < 1.0:
                continue
            cost /= hdd
        per_day.append({"day": d.start.date().isoformat(), "value": round(cost, 3), "_raw": cost})
    value = round(mean(p["_raw"] for p in per_day), 3) if per_day else None
    return {"value": value, "n": len(per_day), "per_day": [{"day": p["day"], "value": p["value"]} for p in per_day]}


def min_room_at(ctx: Ctx, days: list[ArmDay], at: str) -> dict:
    per_day = []
    for d in days:
        t = datetime.combine(d.start.date(), time(*(int(x) for x in at.split(":"))))
        if t < d.start:
            t += timedelta(days=1)
        low = ctx.conn.execute("SELECT MIN(min_room_c) FROM cycles WHERE loop = 'heiko' AND ts >= ? AND ts <= ?",
                               ((t - timedelta(minutes=30)).isoformat(), (t + timedelta(minutes=30)).isoformat())
                               ).fetchone()[0]
        if low is not None:
            per_day.append({"day": d.start.date().isoformat(), "value": round(low, 1)})
    value = round(min(low["value"] for low in per_day), 1) if per_day else None   # najgorszy dzień
    return {"value": value, "n": len(per_day), "per_day": per_day}


def safety_trips(ctx: Ctx, days: list[ArmDay]) -> dict:
    trips = set((dbm.get_setting(ctx.conn, "g13_peak_state") or {}).get("trips") or [])
    count = sum(1 for d in days if d.start.date().isoformat() in trips)
    return {"value": count, "n": len(days)}


def kwh_hdd(ctx: Ctx, days: list[ArmDay]) -> dict:
    """Energia pompy na stopniodzień — miara główna „Ogona”: suma kWh / suma HDD wariantu (`per_day` = ilorazy dobowe,
    do wglądu). Pomijane doby z HDD < 1 i z pokryciem temp. zewnętrznej poniżej `MIN_OUTDOOR_COVERAGE`."""
    if ctx.now is None and ctx.default_day_kwh:           # domyślny hook dotyka HA i wymaga `now` — doby pomijamy
        return {"value": None, "n": 0, "per_day": []}
    per_day, skipped = [], []
    total_kwh = total_hdd = 0.0
    for d in days:
        kwh = ctx.day_kwh(ctx.conn, ctx.settings, d.start.date(), ctx.now)
        hdd = _hdd(ctx.conn, d.start, d.end)
        if kwh is None or hdd is None or hdd < 1.0 or _outdoor_coverage(ctx, d.start, d.end) < MIN_OUTDOOR_COVERAGE:
            if ctx.now is None or d.start <= ctx.now:          # doba, która już się zaczęła, a nie weszła do miary
                skipped.append(d.start.date().isoformat())
            continue
        total_kwh += kwh
        total_hdd += hdd
        per_day.append({"day": d.start.date().isoformat(), "value": round(kwh / hdd, 3)})
    value = round(total_kwh / total_hdd, 3) if per_day else None
    return {"value": value, "n": len(per_day), "per_day": per_day, "skipped": len(skipped), "skipped_days": skipped}


def room_day(ctx: Ctx, days: list[ArmDay]) -> dict:
    """Komfort z całej doby: średnia dobowych średnich i najniższe minimum pokoju (`cycles.min_room_c`, pętla heiko)."""
    per_day = []
    for d in days:
        mean_c, min_c = ctx.conn.execute(
            "SELECT AVG(min_room_c), MIN(min_room_c) FROM cycles WHERE loop = 'heiko' AND min_room_c IS NOT NULL "
            "AND ts >= ? AND ts < ?", (d.start.isoformat(), d.end.isoformat())).fetchone()
        if mean_c is None:
            continue
        per_day.append({"day": d.start.date().isoformat(), "mean": round(mean_c, 1), "min": round(min_c, 1),
                        "value": round(mean_c, 1)})
    value = round(mean(p["mean"] for p in per_day), 1) if per_day else None
    low = min(p["min"] for p in per_day) if per_day else None
    return {"value": value, "min": low, "n": len(per_day), "per_day": per_day}


def tail_cuts(ctx: Ctx, days: list[ArmDay]) -> dict:
    """Odcięcia ogona na dobę: potwierdzone zapisy trybu `dhw` (cięcie) w oknie doby.

    `pump_writes.ts` i `cycles.ts` to naiwny czas lokalny (`datetime.now()`; run.sh ustawia TZ z opcji timezone),
    więc porównuje się je z naiwnymi granicami doby bez `_to_utc`. Doby, które jeszcze się nie zaczęły, pomijane.
    """
    per_day = []
    for d in days:
        if ctx.now is not None and d.start > ctx.now:
            continue
        cuts = ctx.conn.execute(
            "SELECT COUNT(*) FROM pump_writes WHERE entity_id = ? AND new = ? AND ok = 1 AND confirmed_at IS NOT NULL "
            "AND confirmed_at NOT IN (?, ?) AND ts >= ? AND ts < ?",
            (ex.MODE_WRITE_ID, ex.MODE_CODES["dhw"], ex.NO_CONFIRMATION, ex.SUPERSEDED,
             d.start.isoformat(), d.end.isoformat())).fetchone()[0]
        per_day.append({"day": d.start.date().isoformat(), "value": cuts})
    value = round(mean(p["value"] for p in per_day), 2) if per_day else None
    return {"value": value, "n": len(per_day), "per_day": per_day}


def compressor_starts(ctx: Ctx, days: list[ArmDay]) -> dict:
    """Starty sprężarki na dobę i średni czas biegu: gotowe streszczenie dobowe (`daily_summary`, temat `compressor`,
    liczone w `summaries.summarize_day`). Doby bez streszczenia pomijane."""
    per_day = []
    for d in days:
        day = d.start.date().isoformat()
        row = ctx.conn.execute("SELECT data FROM daily_summary WHERE day = ? AND topic = 'compressor'", (day,)).fetchone()
        data = json.loads(row["data"]) if row else {}
        if data.get("starts") is not None:
            per_day.append({"day": day, "value": data["starts"], "mean_run_min": data.get("mean_run_min")})
    runs = [(p["mean_run_min"], p["value"]) for p in per_day if p["mean_run_min"] is not None]
    run_starts = sum(n for _, n in runs)                   # średnia ważona liczbą startów: doba z 9 biegami waży więcej niż z 1
    return {"value": round(mean(p["value"] for p in per_day), 2) if per_day else None,
            "mean_run_min": round(sum(m * n for m, n in runs) / run_starts, 1) if run_starts else None,
            "n": len(per_day), "per_day": per_day}


# Pole cyklu CWU → liczba miejsc po przecinku; `kwh_total` jest wartością miary.
_DHW_FIELDS = {"kwh_total": 3, "duration_min": 1, "ah_kwh": 3, "ah_min": 1, "cost_pln": 2}


def _mean_known(values: list) -> float | None:
    known = [v for v in values if v is not None]
    return mean(known) if known else None


# Poranne grzanie z harmonogramu panelu: start do 5 min po pełnej godzinie (zegar panelu spóźnia się o 1–3 min).
# Własne kryterium zamiast typu „zegar” (`dhw_cycles`, 04/08 ±60 s), który nie widzi dzisiejszych startów 06:0x.
_DHW_HOURS = (4, 6, 8)
_DHW_EARLY, _DHW_LATE = timedelta(minutes=1), timedelta(minutes=5)
_DHW_TYPES = ("zegar", "zapotrzebowanie")      # bez kąpieli, PV i innych zmian celu


def _morning_cycle(cycle: dict, tz: ZoneInfo) -> bool:
    if not cycle.get("complete") or cycle.get("type") not in _DHW_TYPES:
        return False
    local = datetime.fromisoformat(cycle["start"]).astimezone(tz)
    return any(-_DHW_EARLY <= local - local.replace(hour=h, minute=0, second=0, microsecond=0) <= _DHW_LATE
               for h in _DHW_HOURS)


def dhw_cycle(ctx: Ctx, days: list[ArmDay]) -> dict:
    """Poranny cykl CWU z harmonogramu panelu: per doba średnie z pasujących cykli, wariant = średnia dób.
    `dhw_cycles.start` to UTC, doby wariantu są lokalne. Doba bez cyklu z energią pomijana."""
    per_day = []
    for d in days:
        cycles = [c for c in dhw_cycles.load_range(ctx.conn, _to_utc(d.start, ctx.tz), _to_utc(d.end, ctx.tz))
                  if _morning_cycle(c, ctx.tz)]
        means = {k: _mean_known([c.get(k) for c in cycles]) for k in _DHW_FIELDS}
        if means["kwh_total"] is not None:
            per_day.append({"day": d.start.date().isoformat(), **means})

    def rounded(source: dict) -> dict:
        return {k: None if source[k] is None else round(source[k], digits) for k, digits in _DHW_FIELDS.items()}

    total = rounded({k: _mean_known([p[k] for p in per_day]) for k in _DHW_FIELDS})
    rows = [(p["day"], rounded(p)) for p in per_day]
    return {"value": total["kwh_total"], **total, "n": len(per_day),
            "per_day": [{"day": day, "value": r["kwh_total"], **r} for day, r in rows]}


# --- miary `test` ---

def excitation(ctx: Ctx) -> dict:
    rows = ctx.conn.execute("SELECT reduced_active, water_setpoint_c, base_curve_c, curve_shift_c FROM cycles "
                            "WHERE loop = 'heiko' AND ts >= ? ORDER BY id", (ctx.test["started"],)).fetchall()
    result = floor_learn.excitation(rows)
    return {"value": result["sufficient"], "detail": {k: v for k, v in result.items() if k != "sufficient"}}


def inertia_refit(ctx: Ctx) -> dict:
    """UWAGA: skutek uboczny (zapis `floor_model_state`), jak legacy `_result`. Nie wołać w podglądzie."""
    refit = floor_learn.refit_from_cycles(ctx.conn, ctx.settings, ctx.now, excitation_since=ctx.test["started"])
    return {k: refit.get(k) for k in ("ok", "reason", "rmse_c", "tau_h", "identified")}


def writes_confirmed(ctx: Ctx) -> dict:
    writes = ctx.conn.execute("SELECT ts, confirmed_at FROM pump_writes WHERE test_id = ?", (ctx.test["id"],)).fetchall()
    delays = [(datetime.fromisoformat(w["confirmed_at"]) - datetime.fromisoformat(w["ts"])).total_seconds() / 60
              for w in writes if w["confirmed_at"] not in (None, ex.NO_CONFIRMATION, ex.SUPERSEDED)]
    return {"writes": len(writes), "confirmed": len(delays),
            "max_confirm_min": round(max(delays), 1) if delays else None, "value": len(delays)}


CATALOG: dict[str, Measure] = {
    "kwh_day": Measure("arm", kwh_day),
    "zone_spread": Measure("arm", zone_spread),
    "floor_cost": Measure("arm", floor_cost),
    "min_room_at": Measure("arm", min_room_at),
    "safety_trips": Measure("arm", safety_trips),
    "kwh_hdd": Measure("arm", kwh_hdd),
    "room_day": Measure("arm", room_day),
    "tail_cuts": Measure("arm", tail_cuts),
    "compressor_starts": Measure("arm", compressor_starts),
    "dhw_cycle": Measure("arm", dhw_cycle),
    "excitation": Measure("test", excitation),
    "inertia_refit": Measure("test", inertia_refit),
    "writes_confirmed": Measure("test", writes_confirmed),
}


def _spec(entry) -> tuple[str, dict]:
    if isinstance(entry, str):
        return entry, {}
    return entry["name"], {k: v for k, v in entry.items() if k != "name"}


def evaluate(defn: dict, ctx: Ctx, arm_days: list[ArmDay]) -> dict:
    """Wyniki miar per wariant (`arm`) i dla testu (`test`) + werdykt (None, gdy miara główna jest `test`)."""
    specs = [_spec(e) for e in defn.get("measures") or []]
    for name, _ in specs:
        if name not in CATALOG:
            raise ValueError(f"nieznana miara {name!r}")
    primary = (defn.get("verdict") or {}).get("primary")
    by_arm: dict[str, list[ArmDay]] = {}
    for d in arm_days:
        by_arm.setdefault(d.arm, []).append(d)
    arms = {}
    for arm, days in by_arm.items():
        results = {name: CATALOG[name].fn(ctx, days, **params) for name, params in specs
                   if CATALOG[name].scope == "arm"}
        main = results.get(primary) or {}
        arms[arm] = {"days": len(days), "outdoor_c": outdoor_c(ctx, days), "measures": results,
                     "value": main.get("value"), "n": main.get("n", 0)}
    test = {name: CATALOG[name].fn(ctx, **params) for name, params in specs if CATALOG[name].scope == "test"}
    primary_arm = primary in CATALOG and CATALOG[primary].scope == "arm"
    verdict = decide(defn["verdict"], arms) if defn.get("verdict") and primary_arm else None
    return {"arms": arms, "test": test, "verdict": verdict}
