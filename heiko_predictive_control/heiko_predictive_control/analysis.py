"""Analiza opisowa danych pompy i domu (D1) — funkcje czyste na statystykach LTS i streszczeniach dobowych.

Nic tu nie zapisuje do pompy. `compute_report` (jedyne I/O: statystyki HA przez WebSocket) składa raport,
z którego na checkpoincie D1 wybieramy analizatory do D2. Raport zawiera też `data_gaps` (czego brakuje)
i `ideas` (hipotezy propozycji — jeszcze nie propozycje, tylko materiał do decyzji)."""
from __future__ import annotations

import json
import logging
import statistics
import threading
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import db as dbm
from . import catalog, day_anomaly, ha_client, heating_runs, summaries, telemetry, vacation
from . import floor_model as fm
from .comfort import min_room_entities
from .floor_learn import FIT_DAYS, HEATING_MAX_OUTDOOR_C, HEATING_MONTHS, cycle_segments, load_model, season_window
from . import energy_source as es
from . import tariff_feed
from .csv_list import split_csv
from .dhw_model import _solve
from .kpi import baseline_from_stats, evening_rows, outdoor_class, zones_from_db

logger = logging.getLogger(__name__)

HEIKO_SINCE = datetime(2026, 4, 12, tzinfo=timezone.utc)      # integracja `heiko_heatpump` działa od tej daty
COP_SINCE = datetime(2026, 10, 11, 22, tzinfo=timezone.utc)   # 12.10 lokalnie: integracja 1.14.0 liczy COP z Tuo−Tui; wcześniej Tw−Tc (CWU vs grzewcza) = bezwartościowe
DEFAULT_TZ = "Europe/Warsaw"
CYCLE_GAP_MAX_H = 6       # przerwa dłuższa = przerwa w ogrzewaniu, nie takt
SHORT_RUN_MIN = 30         # bieg krótszy = „krótki” w taktowaniu
IDLE_POWER_W = 50          # pompa bezczynna: moc elektryczna poniżej tej wartości (W)
ROOM_PAIR_GAP_S = (600, 1200)  # odstęp dwóch próbek pokoju, z których liczymy nachylenie
NIGHT_HOURS = (1, 5)       # godziny lokalne stygnięcia bez zysku słonecznego
SOLAR_HOURS = (10, 14)     # godziny lokalne z możliwym zyskiem słonecznym
ROOM_MIN_N = 30            # minimum par próbek na pokój i tryb
STANDBY_MAX_GAP_H = 3      # przerwa między cyklami CWU krótsza lub równa tej = strata zasobnika (górne ograniczenie)
MIN_GAPS = 8               # minimum par krótkich przerw do wyniku strat
MIN_DELTA_K = 3.0          # minimum różnicy T zasobnika w cyklu do kWh/K
TANK_AMBIENT_C = 20.0      # przyjęta temperatura otoczenia zasobnika (do strat na K nastawy)
COND_MIN_DAYS = 14         # minimum dób z próbkami, by krzywa COP(Tc)/COP(Tuo) była wiarygodna
FLOOR_WEEK_MIN_CYCLES = 96  # minimum kompletnych cykli w bloku 7 dób
PV_SHIFT_MIN_EXPORT_KW = 0.5  # oddawanie od tej mocy = cykl z nadwyżką PV (nadpisuje `pv_shift_min_export_kw`)
PV_DAY_MIN_CYCLES = 80       # minimum kompletnych cykli, by doba liczyła się do potencjału PV
PV_MATCH_S = 450             # największy odstęp próbki sieci od cyklu (s)
BALANCE_GRID_C = (6.0, 20.0, 0.25)  # siatka punktu równowagi budynku: od, do, krok (°C)
BALANCE_MIN_SIDE_DAYS = 14   # minimum dób grzewczych i bez grzania na wniosek
BALANCE_F95 = 3.96           # kwantyl F(1, n−3) 95% do przedziału punktu równowagi
COND_VARIANTS = (          # (klucz raportu, klucz telemetrii, granice pasm siatki °C)
    ("tc", "condenser_temperature", (22, 24)),
    ("tuo", "outdoor_unit_outlet_temperature", (27, 32)),
)


def _by_start(rows, field) -> dict[int, float]:
    return {r["start"]: r[field] for r in rows or [] if r.get(field) is not None}


def _local(ms: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(tz)


def percentile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def _r(v, digits=2):
    return None if v is None else round(v, digits)


def clean_room_name(name: str) -> str:
    """„Termometr łazienka góra Temperature” → „łazienka góra”."""
    return name.removeprefix("Termometr ").removesuffix(" Temperature").strip() or name


def room_name(report: dict, entity: str) -> str:
    """Nazwa pokoju do zdań dla człowieka; `clean_room_name` także dla raportów zapisanych z pełnymi nazwami."""
    name = (report.get("room_names") or {}).get(entity)
    return clean_room_name(name) if name else entity.split(".")[-1].replace("_", " ")


def comfort(stats: dict, zones: list[str], outdoor: str, s: dict, tz: ZoneInfo) -> dict | None:
    """Rozkład temperatur pokoi w sezonie grzewczym (godziny z temp. zewn. poniżej progu grzania)
    i czas w paśmie komfortu (pasmo dzień/noc jak w ustawieniach)."""
    target = float(s.get("heiko_room_target_c", 20.6))
    band_day, band_night = float(s.get("heiko_comfort_band_day_c", 1.0)), float(s.get("heiko_comfort_band_night_c", 1.5))
    d0, d1 = int(s.get("heiko_day_start_hour", 6)), int(s.get("heiko_day_end_hour", 22))
    room_min = float(s.get("heiko_room_min_c", 18.5))
    selected = set(min_room_entities(s, zones))          # minimum liczy się tylko z pokoi wybranych w Opcjach
    temps = _by_start(stats.get(outdoor, []), "mean")
    rooms = {z: _by_start(stats.get(z, []), "mean") for z in zones}
    per: dict[str, list[tuple[float, bool]]] = {z: [] for z in zones}     # (temp, w paśmie)
    coldest, cold_hours, averages, last = [], 0, [], None
    below = dict.fromkeys(zones, 0)          # godziny poniżej minimum osobno dla pokoju
    for start, to in temps.items():
        local = _local(start, tz)
        if local.month not in HEATING_MONTHS or to >= HEATING_MAX_OUTDOOR_C:
            continue
        band = band_day if d0 <= local.hour < d1 else band_night
        vals = []
        for z in zones:
            t = rooms[z].get(start)
            if t is None:
                continue
            per[z].append((t, abs(t - target) <= band))
            vals.append(t)
        if len(vals) == len(zones):
            cold = min(rooms[z][start] for z in zones if z in selected)
            coldest.append(cold)
            last = local if last is None else max(last, local)
            cold_hours += cold < room_min
            for z in zones:
                below[z] += rooms[z][start] < room_min
            avg = sum(vals) / len(vals)
            averages.append((avg, abs(avg - target) <= band))
    if not coldest:
        return None
    out_rooms = {}
    for z, rows in per.items():
        if not rows:
            continue
        t = sorted(v for v, _ in rows)
        mean = sum(t) / len(t)
        out_rooms[z] = {"below_h": below[z], "hours": len(t), "mean": _r(mean), "offset": _r(mean - target), "sd": _r((sum((x - mean) ** 2 for x in t) / len(t)) ** 0.5),
                        "p5": _r(percentile(t, 0.05)), "p50": _r(percentile(t, 0.5)), "p95": _r(percentile(t, 0.95)),
                        "min": _r(t[0]), "in_band": _r(sum(1 for _, ok in rows if ok) / len(rows), 3)}
    cs = sorted(coldest)
    av = [a for a, _ in averages]
    av_mean = sum(av) / len(av)
    return {"target": target, "band_day": band_day, "band_night": band_night, "room_min": room_min,
            "hours": len(coldest), "until": _pl_date(last), "rooms": out_rooms, "min_rooms": [z for z in zones if z in selected],
            # średnia stref = wielkość, którą reguluje add-on (cel liczony na średniej, nie na pojedynczym pokoju)
            "average": {"mean": _r(av_mean), "offset": _r(av_mean - target),
                        "sd": _r((sum((x - av_mean) ** 2 for x in av) / len(av)) ** 0.5),
                        "in_band": _r(sum(1 for _, ok in averages if ok) / len(averages), 3)},
            "coldest": {"p5": _r(percentile(cs, 0.05)), "p50": _r(percentile(cs, 0.5)), "min": _r(cs[0]),
                        "below_room_min_h": int(cold_hours)}}


MIN_COMFORT_HOURS = 14 * 24      # tyle godzin grzewczych (≈14 dób), żeby oceniać komfort z bieżącego sezonu


def season_comfort(last_full: dict | None, zones: list[str], outdoor: str, s: dict, tz: ZoneInfo, now: datetime,
                   get_statistics) -> dict | None:
    """Komfort z bieżącego sezonu (od 15.10), a gdy godzin za mało albo HA ich nie oddał — z ostatniego pełnego.
    `fallback`: „short” / „missing” (czujnik bez danych, nazwy w `missing`) / „fetch” / None;
    `current`: czy to sezon jeszcze trwający."""
    full_start, full_end = season_window(now)
    start, end = (d.replace(year=d.year + 1) for d in (full_start, full_end))      # sezon po ostatnim pełnym
    fallback, missing = None, []
    if start <= now.astimezone(timezone.utc):            # sezon trwa
        end = min(now.astimezone(timezone.utc), end)
        got = get_statistics([*zones, outdoor], start.isoformat(), end.isoformat(), types=("mean",))
        running = comfort(got, zones, outdoor, s, tz) if got else None
        if running and running["hours"] >= MIN_COMFORT_HOURS:
            return {**running, "season": _season_name(start.year), "current": True, "fallback": None}
        missing = [e for e in [*zones, outdoor] if not got.get(e)] if got else []
        if missing:
            logger.warning("Raport: brak statystyk z bieżącego sezonu dla: %s", ", ".join(missing))
        fallback = "fetch" if got is None else "missing" if missing else "short"
    out = comfort(last_full, zones, outdoor, s, tz) if last_full else None
    return out and {**out, "season": _season_name(full_start.year), "current": False, "fallback": fallback, "missing": missing}


def fallback_reason(report: dict) -> str:
    """Zdanie „czemu poprzednia zima” — wspólne dla Wniosków i Raportu; puste, gdy to nie zapas."""
    c = report["comfort"]
    if c.get("fallback") == "missing":
        names = ", ".join(room_name(report, e) for e in c["missing"])
        return f"Brak danych z bieżącego sezonu z czujnika: {names} — sprawdź go. To poprzednia zima."
    return {"short": f"Za mało danych z bieżącego sezonu (potrzeba {MIN_COMFORT_HOURS // 24} dób grzewczych), więc to poprzednia zima.",
            "fetch": "Nie udało się pobrać danych z bieżącego sezonu, więc to poprzednia zima."}.get(c.get("fallback"), "")


def _season_name(year: int) -> str:
    return f"{year}/{(year + 1) % 100:02d}"


def _pl_date(day: datetime) -> str:
    return day.strftime("%d.%m.%Y")


def energy(stats: dict, outdoor: str, energy_entity: str, tz: ZoneInfo, zones: dict,
           grid: str | None = None) -> dict | None:
    """Energia pompy w sezonie: miesięcznie (kWh, stopniodni, kWh/stopniodzień), udział szczytu ogółem i wg klas temp."""
    temps = _by_start(stats.get(outdoor, []), "mean")
    kwh = _by_start(stats.get(energy_entity, []), "change")
    months: dict[str, list[float]] = {}                      # 'RRRR-MM' -> [kWh, stopniogodziny, godziny]
    for start, to in temps.items():
        e = kwh.get(start)
        if e is None or e < 0:
            continue
        local = _local(start, tz)
        if local.month not in HEATING_MONTHS:
            continue
        m = months.setdefault(local.strftime("%Y-%m"), [0.0, 0.0, 0])
        m[0] += e
        m[1] += max(0.0, HEATING_MAX_OUTDOOR_C - to)
        m[2] += 1
    if not months:
        return None
    base = baseline_from_stats(stats, outdoor, energy_entity, tz.key, grid=grid, zones=zones)
    return {"months": {k: {"kwh": _r(v[0], 1), "hdd": _r(v[1] / 24, 1), "hours": v[2],
                           "kwh_per_hdd": _r(v[0] / (v[1] / 24), 2) if v[1] > 0 else None}
                       for k, v in sorted(months.items())},
            "peak_share": base and {"overall": base["overall"], "kwh": base["kwh"], "hours": base["hours"],
                                    "by_class": base["by_class"]}}


def pump_hours(daily: dict, outdoor_hourly: list[dict], tz: ZoneInfo) -> dict | None:
    """Zimowy podział czasu pompy z dobowych liczników godzin trybu (`pompa_heating/hot_water/off`,
    zerowane o północy — dobowe maksimum = godziny w dobie). Klasy wg średniej dobowej temp. zewn."""
    def per_day(rows):
        return {_local(r["start"], tz).date(): r["max"] for r in rows or [] if r.get("max") is not None}
    heat, dhw, off = (per_day(daily.get(k)) for k in ("heating", "hot_water", "off"))
    by_day: dict[date, list[float]] = {}
    for r in outdoor_hourly:
        if r.get("mean") is not None:
            by_day.setdefault(_local(r["start"], tz).date(), []).append(r["mean"])
    classes: dict[int, list[float]] = {}                      # klasa -> [dni, grzanie h, CWU h, postój h]
    months: dict[str, list[float]] = {}
    for day, h in heat.items():
        temps = by_day.get(day)
        if not temps or len(temps) < 20 or day not in dhw or day not in off or not (0 <= h + dhw[day] + off[day] <= 26):
            continue
        cls = classes.setdefault(outdoor_class(sum(temps) / len(temps)), [0, 0.0, 0.0, 0.0])
        mon = months.setdefault(day.strftime("%Y-%m"), [0, 0.0, 0.0, 0.0])
        for acc in (cls, mon):
            acc[0] += 1
            acc[1] += h
            acc[2] += dhw[day]
            acc[3] += off[day]
    if not classes:
        return None

    def fmt(acc):
        n = acc[0]
        return {"days": n, "heating_h": _r(acc[1] / n, 1), "dhw_h": _r(acc[2] / n, 1), "standby_h": _r(acc[3] / n, 1)}
    return {"by_class": {str(c): fmt(v) for c, v in sorted(classes.items())},
            "by_month": {k: fmt(v) for k, v in sorted(months.items())}}


def cop_by_class(stats: dict, cop: str, outdoor: str) -> dict | None:
    """COP (estymowany przez integrację, tylko tryb grzania) wg klas temp. zewn., od COP_SINCE."""
    temps = _by_start(stats.get(outdoor, []), "mean")
    classes: dict[int, list[float]] = {}
    for start, c in _by_start(stats.get(cop, []), "mean").items():
        to = temps.get(start)
        if to is None or c <= 0 or c > 12:
            continue
        classes.setdefault(outdoor_class(to), []).append(c)
    if not classes:
        return None
    return {str(k): {"hours": len(v), "mean": _r(sum(v) / len(v)), "min": _r(min(v)), "max": _r(max(v))}
            for k, v in sorted(classes.items())}


def _telemetry_cop_samples(conn, t_key: str) -> list[tuple[int, float, float, float]]:
    """(ts, COP, T, T zewn.) z próbek grzania (tryb 2) z pracującą sprężarką; tylko gdy wszystkie klucze są w tym samym `ts`."""
    rows = conn.execute(
        """SELECT c.ts, c.value, w.value, o.value
           FROM telemetry c
           JOIN telemetry_keys kc ON kc.id = c.key_id AND kc.name = 'cop_estimated'
           JOIN telemetry w ON w.ts = c.ts
           JOIN telemetry_keys kw ON kw.id = w.key_id AND kw.name = ?
           JOIN telemetry o ON o.ts = c.ts
           JOIN telemetry_keys ko ON ko.id = o.key_id AND ko.name = 'ambient_air_temperature'
           JOIN telemetry f ON f.ts = c.ts
           JOIN telemetry_keys kf ON kf.id = f.key_id AND kf.name = 'compressor_frequency'
           JOIN telemetry m ON m.ts = c.ts
           JOIN telemetry_keys km ON km.id = m.key_id AND km.name = 'working_mode'
           WHERE c.value > 0 AND c.value <= 12 AND f.value > 0 AND m.value = 2 AND c.ts >= ?
           ORDER BY c.ts""", (t_key, int(COP_SINCE.timestamp()))
    ).fetchall()
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3])) for r in rows]


def telemetry_cop_rows(conn, t_key: str = "water_temperature") -> list[tuple[float, float, float]]:
    """(COP, T z klucza `t_key`, T zewn.) — filtry jak w `_telemetry_cop_samples`."""
    return [r[1:] for r in _telemetry_cop_samples(conn, t_key)]


def cop_curve_cond(conn) -> dict:
    """COP wg temperatury obiegu (Tc) i zasilania (Tuo): regresja z liczbą dób (UTC) i siatka; bez próbek brak wariantu."""
    out: dict = {}
    for name, t_key, edges in COND_VARIANTS:
        samples = _telemetry_cop_samples(conn, t_key)
        if not samples:
            continue
        rows = [r[1:] for r in samples]
        reg = cop_regression(rows)
        if reg:
            reg["days"] = len({r[0] // 86400 for r in samples})
            reg["reliable"] = reg["reliable_water"] and reg["days"] >= COND_MIN_DAYS
        out[name] = {"regression": reg, "grid": cop_grid(rows, edges)}
    return out


def cop_freq(conn) -> dict | None:
    """COP wg częstotliwości sprężarki: regresja (klucze `per_hz`/`se_hz`/…) z liczbą dób (UTC) i siatka; bez próbek None."""
    samples = _telemetry_cop_samples(conn, "compressor_frequency")
    if not samples:
        return None
    rows = [r[1:] for r in samples]
    reg = cop_regression(rows)
    if reg:
        for old, new in (("per_water_c", "per_hz"), ("se_water", "se_hz"), ("t_water", "t_hz"),
                         ("pct_per_water_c", "pct_per_hz"), ("water_range", "hz_range")):
            reg[new] = reg.pop(old)
        reg["days"] = len({r[0] // 86400 for r in samples})
        reg["reliable"] = reg.pop("reliable_water") and reg["days"] >= COND_MIN_DAYS
    return {"regression": reg, "grid": cop_grid(rows, (50, 65))}


def cop_regression(rows: list[tuple[float, float, float]]) -> dict | None:
    """OLS COP = a + b·T_zewn + c·T_wody (równania normalne 3×3). `reliable_water` gdy |t(c)| ≥ 2."""
    n = len(rows)
    if n < 30:
        return None
    if len({r[1] for r in rows}) < 2 or len({r[2] for r in rows}) < 2:
        return None
    xtx = [[0.0] * 3 for _ in range(3)]
    xty = [0.0] * 3
    for cop, tw, to in rows:
        x = (1.0, to, tw)
        for i in range(3):
            xty[i] += x[i] * cop
            for j in range(3):
                xtx[i][j] += x[i] * x[j]
    beta = _solve(xtx, xty)
    inv_w = _solve(xtx, [0.0, 0.0, 1.0])                      # kolumna (XᵀX)⁻¹ dla c = T_wody
    if beta is None or inv_w is None:
        return None
    a, b, c = beta
    ssr = sum((cop - (a + b * to + c * tw)) ** 2 for cop, tw, to in rows)
    sigma2 = ssr / (n - 3)
    se_w = (max(sigma2, 0.0) * inv_w[2]) ** 0.5
    t_w = c / se_w if se_w > 0 else None
    reliable = abs(t_w) >= 2 if t_w is not None else c != 0
    mean_cop = sum(r[0] for r in rows) / n
    return {"n": n, "intercept": _r(a, 4), "per_out_c": _r(b, 4), "per_water_c": _r(c, 4),
            "se_water": _r(se_w, 4), "t_water": _r(t_w, 2), "pct_per_water_c": _r(c / mean_cop * 100, 2),
            "pct_per_out_c": _r(b / mean_cop * 100, 2), "mean_cop": _r(mean_cop, 3),
            "resid_sd": _r((ssr / (n - 3)) ** 0.5, 4), "reliable_water": bool(reliable),
            "out_range": [min(r[2] for r in rows), max(r[2] for r in rows)],
            "water_range": [min(r[1] for r in rows), max(r[1] for r in rows)]}


def cop_grid(rows: list[tuple[float, float, float]], edges: tuple[int, int] = (35, 45)) -> dict:
    """Średni COP i n: klasa T zewn. × pasmo T (poniżej, pomiędzy i od `edges` °C); komórki z n < 5 pominięte."""
    lo, hi = edges

    def band(tw):
        return f"<{lo}" if tw < lo else (f"{lo}-{hi}" if tw < hi else f">={hi}")
    cells: dict[tuple[int, str], list[float]] = {}
    for cop, tw, to in rows:
        cells.setdefault((outdoor_class(to), band(tw)), []).append(cop)
    out: dict[str, dict] = {}
    for (cls, bnd), vals in sorted(cells.items()):
        if len(vals) < 5:
            continue
        out.setdefault(str(cls), {})[bnd] = {"n": len(vals), "mean": _r(sum(vals) / len(vals), 2)}
    return out


def _floor_errors(model: fm.FloorModel, rows) -> dict:
    """RMSE prognozy modelu i „bez zmian” na horyzontach 1, 3 i 6 h; None, gdy brak prognoz."""
    segments = cycle_segments(rows)
    out: dict = {}
    for h in (1, 3, 6):
        rmse, persist = fm.horizon_errors(model, segments, 0.25, h)
        out[f"h{h}"] = None if rmse is None else {"rmse": _r(rmse, 3), "persist": _r(persist, 3)}
    return out


def _complete(row) -> bool:
    return all(row[k] is not None for k in ("indoor_temp_c", "outdoor_temp_c", "heat_kw"))


def floor_fit(conn, now: datetime) -> dict | None:
    """Trafność modelu podłogi: ostatnie 14 dób, cykle spoza okna dopasowania i bloki 7 dób wstecz od `now`."""
    model = load_model(conn)
    if not model.fitted_at:
        return None
    now = now.replace(tzinfo=None)
    fitted = datetime.fromisoformat(model.fitted_at).replace(tzinfo=None)
    rows = conn.execute("SELECT ts, indoor_temp_c, outdoor_temp_c, heat_kw FROM cycles "
                        "WHERE loop = 'heiko' ORDER BY id").fetchall()
    timed = [(datetime.fromisoformat(r["ts"]).replace(tzinfo=None), r) for r in rows]
    timed = [(t, r) for t, r in timed if t.month in HEATING_MONTHS]     # lato to nie test modelu grzania
    window_start = fitted - timedelta(days=FIT_DAYS)
    boot = dbm.get_setting(conn, "floor_bootstrap") or {}
    # bootstrap (dane zimy) zachowuje etykietę dopasowania, więc poznajemy go po chwili zapisu
    from_bootstrap = model.source == fm.SOURCE_BOOTSTRAP or bool(boot.get("ok") and boot.get("at") == model.fitted_at)

    def in_window(ts: datetime) -> bool:
        return not from_bootstrap and window_start <= ts <= fitted

    last = [(t, r) for t, r in timed if t >= now - timedelta(days=14)]
    recent = _floor_errors(model, [r for _, r in last])
    recent["in_sample_share"] = _r(sum(in_window(t) for t, _ in last) / len(last), 2) if last else None

    outside = [(t, r) for t, r in timed if not in_window(t)]
    oos = _floor_errors(model, [r for _, r in outside])
    oos["days"] = len({t.date() for t, r in outside if _complete(r)})
    oos["reliable"] = oos["days"] >= COND_MIN_DAYS and oos["h6"] is not None

    blocks: dict[int, list] = {}
    for t, r in timed:
        if t <= now:
            blocks.setdefault((now - t) // timedelta(days=7), []).append((t, r))
    weekly = []
    for k in sorted(blocks, reverse=True):
        block = blocks[k]
        if sum(_complete(r) for _, r in block) < FLOOR_WEEK_MIN_CYCLES:
            continue
        errors = _floor_errors(model, [r for _, r in block])
        if errors["h6"] is None:
            continue
        end = now - timedelta(days=7 * k)
        weekly.append({"start": (end - timedelta(days=7)).date().isoformat(), "end": end.date().isoformat(),
                       "in_sample": any(in_window(t) for t, _ in block), **errors})

    if not weekly and all(m[h] is None for m in (recent, oos) for h in ("h1", "h3", "h6")):
        return None
    return {"fitted_at": model.fitted_at, "source": model.source, "identified": model.identified, "recent": recent,
            "out_of_sample": oos, "weekly": weekly}


def _pv_days(conn, grid: list[tuple[int, float]], tz: ZoneInfo) -> dict[date, list[tuple]]:
    """Doby grzewcze z ≥ PV_DAY_MIN_CYCLES kompletnych cykli: (cykl, eksport kW z najbliższej próbki sieci)."""
    times = [t for t, _ in grid]
    days: dict[date, list[tuple]] = {}
    cycles = conn.execute("SELECT ts, heating_active, heat_kw, energy_kwh, grid_kwh, tariff_peak, price_pln_kwh, rce_pln_kwh "
                          "FROM cycles WHERE loop = 'heiko' ORDER BY id").fetchall()
    for r in evening_rows(conn, cycles, keep_unzoned=True):       # szczyt = popołudniowy, jak w KPI
        local = datetime.fromisoformat(r["ts"])
        if local.month not in HEATING_MONTHS or any(
                r[k] is None for k in ("energy_kwh", "grid_kwh", "price_pln_kwh", "rce_pln_kwh")):
            continue
        ts = (local if local.tzinfo else local.replace(tzinfo=tz)).timestamp()
        i = bisect_left(times, ts)
        near = min(grid[max(i - 1, 0):i + 1], key=lambda p: abs(p[0] - ts), default=None)
        if near is None or abs(near[0] - ts) > PV_MATCH_S:
            continue
        days.setdefault(local.date(), []).append((r, max(0.0, near[1]) / 1000))
    return {d: rows for d, rows in sorted(days.items()) if len(rows) >= PV_DAY_MIN_CYCLES}


def _mean_cop(conn) -> float | None:
    """Średni COP z próbek grzania, ograniczony do [1.5, 6.0]; bez próbek None."""
    samples = _telemetry_cop_samples(conn, "compressor_frequency")
    return min(max(sum(r[1] for r in samples) / len(samples), 1.5), 6.0) if samples else None


def _balance_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float, float] | None:
    """OLS y = a + b·x: (a, b, SSE, Sxx); None, gdy x stałe."""
    if len(set(xs)) < 2:
        return None
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    return a, b, sum((y - a - b * x) ** 2 for x, y in zip(xs, ys)), sxx


def balance_point(conn, settings: dict, now: datetime, cop: float | None = None) -> dict | None:
    """Punkt równowagi budynku z dobowych kWh pompy (ogrzewanie + CWU) = base + slope · max(0, tb − T).
    Doby z ostatnich 365 przed dzisiejszą, bez urlopu; `tb` z siatki o najmniejszym SSE. Bez danych None."""
    tz_name = settings.get("timezone") or DEFAULT_TZ
    today = now.astimezone(ZoneInfo(tz_name)).date()
    temps, kwhs = [], []
    for (iso,) in conn.execute("SELECT day FROM daily_summary WHERE topic = 'energy' AND day >= ? AND day < ? ORDER BY day",
                               ((today - timedelta(days=365)).isoformat(), today.isoformat())).fetchall():
        day = date.fromisoformat(iso)
        kwh = day_anomaly._day_kwh(conn, day)
        if kwh is None or kwh <= 0 or (settings.get("vacation_from") and vacation.is_active(settings, day)):   # bez daty od = nie wstecz
            continue
        mean, samples = day_anomaly.day_mean_temp(conn, day, tz_name)
        if mean is None or samples < day_anomaly.MIN_SAMPLES:
            continue
        temps.append(mean)
        kwhs.append(kwh)
    n = len(temps)
    if n <= 3:
        return None

    def xs_for(tb: float) -> list[float]:
        return [max(0.0, tb - t) for t in temps]

    lo, hi, step = BALANCE_GRID_C
    fits = {}
    for i in range(round((hi - lo) / step) + 1):
        tb = lo + i * step
        fit = _balance_fit(xs_for(tb), kwhs)
        if fit:
            fits[tb] = fit
    if not fits:
        return None
    tb = min(fits, key=lambda k: fits[k][2])
    base, slope, sse, sxx = fits[tb]
    limit = sse * (1 + BALANCE_F95 / (n - 3))
    inside = [k for k, f in fits.items() if f[2] <= limit]
    se = (sse / (n - 2) / sxx) ** 0.5
    t = slope / se if se > 0 else None
    heating = sum(v < tb for v in temps)
    reliable = (slope > 0 and (t is None or abs(t) >= 2)
                and min(heating, n - heating) >= BALANCE_MIN_SIDE_DAYS
                and min(inside) > lo and max(inside) < hi)
    cop = _mean_cop(conn) if cop is None else cop
    hdd = xs_for(HEATING_MAX_OUTDOOR_C)
    base14 = _balance_fit(hdd, kwhs)
    hdd_sq = sum(x * x for x in hdd)
    rate = sum(x * y for x, y in zip(hdd, kwhs)) / hdd_sq if hdd_sq else None
    sse_hdd = None if rate is None else sum((y - rate * x) ** 2 for x, y in zip(hdd, kwhs))

    def rmse(value: float | None) -> float | None:
        return None if value is None else _r((value / n) ** 0.5)

    return {"days": n, "days_heating": heating, "days_flat": n - heating, "reliable": reliable,
            "tb_c": _r(tb), "tb_range": [min(inside), max(inside)], "base_kwh": _r(base),
            "slope_kwh_k": _r(slope), "t": _r(t), "cop": _r(cop),
            "w_per_k": None if cop is None else _r(slope * cop * 1000 / 24, 0),
            "hdd_base_c": HEATING_MAX_OUTDOOR_C, "rmse": rmse(sse),
            "rmse_base14": rmse(base14[2] if base14 else None), "rmse_hdd14": rmse(sse_hdd),
            "t_range": [_r(min(temps), 1), _r(max(temps), 1)]}


def _source_price(rows: list) -> float:
    """Średnia cena cykli ważona energią z sieci; 0 bez energii."""
    kwh = sum(r["grid_kwh"] for r in rows)
    return sum(r["grid_kwh"] * r["price_pln_kwh"] for r in rows) / kwh if kwh else 0.0


def pv_shift(conn, settings: dict, tz: ZoneInfo, cop: float | None = None) -> dict | None:
    """Górna granica energii grzania z sieci do przeniesienia w obrębie doby: `surplus` = na godziny oddawania
    do sieci, `cheap` = ze szczytu taryfy na najtańszą cenę doby (bez PV). `kwh` = przeniesione. Bez dób None."""
    key = settings.get("grid_power_entity")
    days = _pv_days(conn, _telemetry_series(conn, key), tz) if key else {}
    if not days:
        return None
    min_kw = float(settings.get("pv_shift_min_export_kw", PV_SHIFT_MIN_EXPORT_KW))
    power = sorted(v for _, v in _telemetry_series(conn, "electrical_power") if v > 100)
    pmax_kw = percentile(power, 0.95) / 1000 if power else None
    cop = _mean_cop(conn) if cop is None else cop
    model = load_model(conn)
    cap = None
    if model.identified and model.g > 0 and cop is not None:
        cap = float(settings.get("heiko_comfort_band_day_c", 1.0)) / model.g / cop

    def limit(*values: float) -> float:
        return min(values) if cap is None else min(cap, *values)

    heating_grid = 0.0
    surplus = dict.fromkeys(("hours", "surplus_kwh", "shiftable_kwh", "kwh", "pln"), 0.0)
    cheap = dict.fromkeys(("shiftable_kwh", "kwh", "pln"), 0.0)
    months: dict[str, dict] = {}
    for day, rows in days.items():
        heating = [(r, e) for r, e in rows if r["heating_active"] and r["heat_kw"] != 0]      # 0 = krok przejścia CWU↔grzanie
        heating_grid += sum(r["grid_kwh"] for r, _ in heating)
        over = [(r, e) for r, e in rows if e >= min_kw]
        over_kwh = sum((e if pmax_kw is None else min(e, pmax_kw)) * 0.25 for _, e in over)

        source = [r for r, e in heating if e < min_kw]
        a_shiftable = sum(r["grid_kwh"] for r in source)
        a_kwh, a_pln = limit(a_shiftable, over_kwh), 0.0
        if over:
            rce = sum(max(r["rce_pln_kwh"], 0.0) for r, _ in over) / len(over)
            a_pln = a_kwh * (_source_price(source) - rce)
        if a_pln < 0:
            a_kwh, a_pln = 0.0, 0.0

        peak = [r for r, _ in heating if r["tariff_peak"] == 1]
        b_shiftable = sum(r["grid_kwh"] for r in peak)
        b_kwh = limit(b_shiftable)
        b_pln = b_kwh * (_source_price(peak) - min(r["price_pln_kwh"] for r, _ in rows)) if b_kwh else 0.0

        for total, part in ((surplus, {"hours": len(over) * 0.25, "surplus_kwh": over_kwh,
                                       "shiftable_kwh": a_shiftable, "kwh": a_kwh, "pln": a_pln}),
                            (cheap, {"shiftable_kwh": b_shiftable, "kwh": b_kwh, "pln": b_pln})):
            for k, v in part.items():
                total[k] += v
        m = months.setdefault(day.isoformat()[:7], {"days": 0, "surplus_kwh": 0.0, "surplus_pln": 0.0,
                                                    "cheap_kwh": 0.0, "cheap_pln": 0.0})
        m["days"] += 1
        m["surplus_kwh"] += a_kwh
        m["surplus_pln"] += a_pln
        m["cheap_kwh"] += b_kwh
        m["cheap_pln"] += b_pln

    def rounded(values: dict) -> dict:
        return {k: v if k == "days" else _r(v, 2 if k.endswith("pln") else 1) for k, v in values.items()}

    return {"days": len(days), "reliable": len(days) >= COND_MIN_DAYS and cap is not None, "min_export_kw": min_kw,
            "cap_kwh_day": _r(cap, 2), "cop": _r(cop, 2), "heating_grid_kwh": _r(heating_grid, 1),
            "surplus": rounded(surplus), "cheap": rounded(cheap),
            "months": {k: rounded(v) for k, v in months.items()}}


def _iso_utc(s: str) -> datetime:
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def cycling_by_class(runs: list[dict]) -> dict | None:
    """Takt podłogówki wg klas T zewn. z granic biegów (bez przebiegu minutowego; odszranianie to E5b)."""
    rows = sorted(((_iso_utc(r["start"]), _iso_utc(r["end"]), outdoor_class(r["outdoor_c"]), r)
                   for r in runs if r.get("outdoor_c") is not None), key=lambda x: x[0])
    by_cls: dict[int, dict] = {}
    for i, (start, end, cls, r) in enumerate(rows):
        c = by_cls.setdefault(cls, {"runs": [], "periods": [], "on": []})
        energy = r.get("energy_kwh")
        c["runs"].append(((end - start).total_seconds() / 60, energy))
        if i + 1 < len(rows):
            nxt = rows[i + 1][0]
            if 0 <= (nxt - end).total_seconds() / 3600 <= CYCLE_GAP_MAX_H:
                c["periods"].append((nxt - start).total_seconds() / 60)
                c["on"].append((end - start).total_seconds() / 60)
    out = {}
    for cls, c in sorted(by_cls.items()):
        if len(c["runs"]) < 3:
            continue
        periods, on = c["periods"], c["on"]
        total_min = sum(periods)
        kwh = [e for _, e in c["runs"] if e is not None]
        out[str(cls)] = {
            "runs": len(c["runs"]),
            "median_min": _r(statistics.median(periods)) if periods else None,
            "mean_min": _r(total_min / len(periods)) if periods else None,
            "short_share": _r(sum(d < SHORT_RUN_MIN for d, _ in c["runs"]) / len(c["runs"])),
            "gaps": len(periods),
            "starts_per_h": _r(len(periods) / (total_min / 60)) if periods else None,
            "duty": _r(sum(on) / total_min) if periods else None,
            "kwh_per_run": _r(sum(kwh) / len(kwh)) if kwh else None,
        }
    return out or None


def _telemetry_series(conn, name: str) -> list[tuple[int, float]]:
    return [(r[0], r[1]) for r in conn.execute(
        """SELECT t.ts, t.value FROM telemetry t JOIN telemetry_keys k ON k.id = t.key_id
           WHERE k.name = ? AND t.value IS NOT NULL ORDER BY t.ts""", (name,))]


def telemetry_room_samples(conn, rooms: list[str], grid_key: str | None, tz: ZoneInfo) -> dict[str, list[tuple]]:
    """Pary kolejnych próbek pokoju (600–1200 s) przy bezczynnej pompie: (K/h, godzina a, eksport kW | None).
    Eksport = max(0, moc sieci w chwili a) (+ oddawanie, − pobór) — dolne ograniczenie PV. Pokój bez klucza w bazie pominięty."""
    known = {r[0] for r in conn.execute("SELECT name FROM telemetry_keys")}
    power = dict(_telemetry_series(conn, "electrical_power")) if "electrical_power" in known else {}
    grid = dict(_telemetry_series(conn, grid_key)) if grid_key and grid_key in known else {}
    lo, hi = ROOM_PAIR_GAP_S
    out: dict[str, list[tuple]] = {}
    for room in rooms:
        if room not in known:
            continue
        series = _telemetry_series(conn, room)
        pairs: list[tuple] = []
        for (ta, va), (tb, vb) in zip(series, series[1:]):
            if not lo <= tb - ta <= hi:
                continue
            pa, pb = power.get(ta), power.get(tb)
            if pa is None or pb is None or pa >= IDLE_POWER_W or pb >= IDLE_POWER_W:
                continue
            g = grid.get(ta)
            export = None if g is None else max(0.0, g) / 1000
            pairs.append(((vb - va) / ((tb - ta) / 3600), datetime.fromtimestamp(ta, tz).hour, export))
        out[room] = pairs
    return out


def _ols1(xs: list[float], ys: list[float]) -> dict | None:
    """OLS y = a + b·x dla jednej zmiennej; SE = sqrt(σ²/Sxx), jak w cop_regression."""
    n = len(xs)
    if len(set(xs)) < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    sigma2 = sum((y - a - b * x) ** 2 for x, y in zip(xs, ys)) / (n - 2)
    se = (sigma2 / sxx) ** 0.5
    t = b / se if se > 0 else None
    reliable = abs(t) >= 2 if t is not None else b != 0
    return {"n": n, "k_h_per_kw": _r(b, 3), "se": _r(se, 3), "t": _r(t, 2), "reliable": bool(reliable)}


def room_dynamics(samples: dict[str, list[tuple]]) -> dict | None:
    """Per pokój (klucz = entity_id): `night` (mediana i średnia K/h, godz. 1–5) i `solar` (nachylenie K/h
    na kW eksportu, godz. 10–14). Top-level `rank_cooling`: pokoje z `night` od najszybciej stygnących.
    None, gdy żaden pokój nie ma danych."""
    out: dict = {}
    for room, rows in samples.items():
        night = [s for s, h, _ in rows if NIGHT_HOURS[0] <= h <= NIGHT_HOURS[1]]
        night_out = None
        if len(night) >= ROOM_MIN_N:
            night_out = {"n": len(night), "median_k_h": _r(statistics.median(night), 3),
                         "mean_k_h": _r(sum(night) / len(night), 3)}
        solar = [(e, s) for s, h, e in rows if SOLAR_HOURS[0] <= h <= SOLAR_HOURS[1] and e is not None]
        solar_out = None
        if len(solar) >= ROOM_MIN_N:
            solar_out = _ols1([e for e, _ in solar], [s for _, s in solar])
        if night_out or solar_out:
            out[room] = {"night": night_out, "solar": solar_out}
    if not out:
        return None
    out["rank_cooling"] = sorted((r for r in out if out[r]["night"]), key=lambda r: out[r]["night"]["median_k_h"])
    return out


def own_data(sums: dict[str, dict[str, dict]], changes: dict) -> dict:
    """Dane zebrane przez add-on: dobowe streszczenia (sprężarka, CWU, grzałka, P0) i licznik zmian parametrów."""
    def avg(topic, field):
        vals = [d[topic][field] for d in sums.values() if topic in d and d[topic].get(field) is not None]
        return _r(sum(vals) / len(vals), 1) if vals else None
    p0_days = [{"day": day, **(d["p0"].get("setting") or {}), **d["p0"]["standby_spread"]}
               for day, d in sorted(sums.items(), reverse=True) if "standby_spread" in d.get("p0", {})]
    return {"days": len(sums), "changes": changes, "p0_days": p0_days,
            "avg_per_day": {"compressor_starts": avg("compressor", "starts"),
                            "compressor_run_min": avg("compressor", "run_min"),
                            "short_cycles": avg("compressor", "short_cycles"),
                            "mean_run_min": avg("compressor", "mean_run_min"),
                            "dhw_cycles": avg("modes", "dhw_cycles"), "dhw_min": avg("modes", "dhw_min"),
                            "heating_min": avg("modes", "heating_min"),
                            "ah_min": avg("backup", "ah_min"), "hbh_min": avg("backup", "hbh_min"),
                            "hwtbh_min": avg("backup", "hwtbh_min"), "p0_pulses": avg("p0", "pulses"),
                            "kwh": avg("energy", "kwh"), "peak_share": avg("energy", "peak_share")}}


def ideas(report: dict, offpeak_h: int | None = None) -> list[str]:
    """Hipotezy do sprawdzenia w D2 — reguły z liczb raportu, bez udawania pewności. `offpeak_h` = godziny poza
    szczytem w pełnej dobie z taryfy (None = brak takiej doby: pomijamy „Sufit przesuwania”)."""
    out: list[str] = []
    c = report.get("comfort")
    if c:
        season = f" (sezon {c['season']})" if c.get("season") else ""
        avg = c.get("average") or {}
        if avg.get("in_band") is not None and avg["in_band"] < 0.85:
            way = "za ciepło" if avg["offset"] > 0 else "za zimno"
            out.append(f"Komfort{season}: średnia stref jest w paśmie {avg['in_band'] * 100:.0f}% czasu (średnio {avg['offset']:+.1f}°C od celu — {way}).")
        warm = sorted(((v["offset"], k) for k, v in c["rooms"].items() if v.get("offset") is not None and v["offset"] > 1.0),
                      reverse=True)
        if warm:
            names = ", ".join(f"{room_name(report, k)} ({o:+.1f}°C)" for o, k in warm[:3])
            out.append(f"Oszczędność{season}: pokoje średnio powyżej celu: {names} — obniżenie przesunięcia krzywej może dać oszczędność bez utraty komfortu w tych pokojach (do sprawdzenia eksperymentem, ±1).")
        below = c["coldest"]["below_room_min_h"]
        if below:
            out.append(f"Komfort{season}: w {below} godz. z {c['hours']} co najmniej w jednym z pilnowanych pokoi było poniżej {c['room_min']}°C — ustal, w którym i czemu (okno? drzwi?), zanim propozycje ruszą krzywą w dół.")
    e = report.get("energy") or {}
    ps = (e.get("peak_share") or {}).get("overall")
    if ps is not None and ps > 0.35:
        out.append(f"Koszt: {ps * 100:.0f}% energii pompy zimą szło w szczycie wg taryfy — przesunięcie grzania ma potencjał, ale zysk zależy od bezwładności (niezmierzonej).")
    p = report.get("pump_hours") or {}
    heavy = [(int(k), v) for k, v in (p.get("by_class") or {}).items() if offpeak_h is not None and v["days"] >= 3
             and v["heating_h"] is not None and v["heating_h"] > offpeak_h]
    if heavy:
        cold = max(k for k, _ in heavy)
        out.append(f"Sufit przesuwania: przy temp. zewn. ≤ {cold}°C grzanie zajmuje {min(v['heating_h'] for _, v in heavy):.0f}–"
                   f"{max(v['heating_h'] for _, v in heavy):.0f} h/dobę, a poza szczytem wg taryfy jest tylko {offpeak_h} h w pełnej dobie — "
                   "w największe mrozy nie da się grzać wyłącznie poza szczytem (zysk z przesuwania maleje).")
    own = report.get("own") or {}
    a = own.get("avg_per_day") or {}
    if a.get("short_cycles") is not None and a["short_cycles"] >= 3:
        out.append(f"Histereza: {a['short_cycles']:.0f} krótkich cykli sprężarki na dobę — kandydat na analizator histerezy (stop/restart).")
    if a.get("dhw_cycles") is not None and a["dhw_cycles"] >= 3:
        out.append(f"CWU: {a['dhw_cycles']:.0f} cykli CWU na dobę — sprawdź histerezę CWU i porę względem taryfy.")
    heaters = {k: a.get(f"{k}_min") for k in ("ah", "hbh")}                # HWTBH: licznik sygnału, grzałki nie ma
    if any(heaters.values()):
        txt = ", ".join(f"{k.upper()} {v:g} min/dobę" for k, v in heaters.items() if v)
        out.append(f"Grzałki (liczniki czasu pracy, średnio na dobę): {txt} — sprawdź, czy to CWU 58°C, czy mróz.")
    tc = ((report.get("cop_curve_cond") or {}).get("tc") or {}).get("regression")   # Tuo celowo pominięte: siedzi w liczniku COP
    if tc and tc["reliable"] and tc["per_water_c"] < 0:
        out.append(f"COP: każdy 1 °C niższej temperatury obiegu grzewczego (Tc) to ok. +{-tc['pct_per_water_c']:.1f}% COP — "
                   "argument za niższą krzywą (do sprawdzenia testem).")
    hz = (report.get("cop_freq") or {}).get("regression")
    if hz and hz["reliable"] and hz["per_hz"] != 0:
        way, side = ("mniej", "niską") if hz["per_hz"] < 0 else ("więcej", "wyższą")
        out.append(f"COP: przy tej samej temperaturze zewn. każde 10 Hz {way} na sprężarce to ok. "
                   f"+{abs(hz['pct_per_hz']) * 10:.1f}% COP — argument za {side} modulacją (zależność z obserwacji, do sprawdzenia testem).")
    oos = (report.get("floor_fit") or {}).get("out_of_sample")
    if oos and oos["reliable"] and oos["h6"]["rmse"] >= oos["h6"]["persist"]:
        out.append(f"Model podłogi: na {oos['days']} dobach spoza dopasowania prognoza 6 h myli się o {oos['h6']['rmse']:.2f} °C — "
                   f"nie lepiej niż „temperatura się nie zmieni” ({oos['h6']['persist']:.2f} °C); plan oparty na tym modelu traktuj ostrożnie.")
    pv = report.get("pv_shift")
    if pv and pv["reliable"] and (pv["surplus"]["pln"] > 0 or pv["cheap"]["pln"] > 0):
        a, b = pv["surplus"], pv["cheap"]
        out.append(f"PV i taryfa: na {pv['days']} dobach grzewczych najwyżej {a['kwh']:.0f} kWh (ok. {a['pln']:.2f} zł) grzania "
                   f"dało się przenieść na nadwyżkę PV, a bez PV — ze szczytu popołudniowego na tanią strefę najwyżej {b['kwh']:.0f} kWh "
                   f"(ok. {b['pln']:.2f} zł); to górne granice, nie obietnica (warianty się nie sumują).")
    bal = report.get("balance")
    if bal and bal["reliable"]:
        hi = bal["tb_range"][1]
        loss = "" if bal["w_per_k"] is None else f" (ok. {bal['w_per_k']:.0f} W/K strat)"
        line = (f"Punkt równowagi: ogrzewanie dochodzi od ok. {bal['tb_c']:.1f} °C; "
                f"każdy 1 °C chłodniej to ok. +{bal['slope_kwh_k']:.1f} kWh/dobę{loss}, "
                f"stała część (CWU i czuwanie) {bal['base_kwh']:.1f} kWh/dobę.")
        if bal["hdd_base_c"] > hi:
            line += f" Stopniodni add-onu liczone są od {bal['hdd_base_c']:g} °C, czyli powyżej tego punktu."
        out.append(line)
    return out


def _has_temps(c: dict) -> bool:
    return c.get("water_start_c") is not None and c.get("water_end_c") is not None


def dhw_standby_loss(cycles: list[dict]) -> dict | None:
    """Straty zasobnika CWU z krótkich przerw między kolejnymi cyklami (cykle rosnąco po `start`).

    Górne ograniczenie: spadek w przerwie miesza straty z poborem wody. Brak wyniku przy < MIN_GAPS parach.
    """
    hs, ks = [], []
    for a, b in zip(cycles, cycles[1:]):
        if not (a.get("complete") and b.get("complete") and _has_temps(a) and _has_temps(b)):
            continue
        h = (_iso_utc(b["start"]) - _iso_utc(a["end"])).total_seconds() / 3600
        drop = a["water_end_c"] - b["water_start_c"]
        if not 0 < h <= STANDBY_MAX_GAP_H or drop < 0:
            continue
        hs.append(h)
        ks.append(drop / h)
    per_k = [c["kwh_total"] / (c["water_end_c"] - c["water_start_c"]) for c in cycles
             if (c.get("kwh_total") or 0) > 0 and _has_temps(c)
             and c["water_end_c"] - c["water_start_c"] >= MIN_DELTA_K]
    both = [c for c in cycles if c.get("kwh_total") is not None and c.get("cost_pln") is not None]
    kwh_sum = sum(c["kwh_total"] for c in both)
    if len(ks) < MIN_GAPS or not per_k or kwh_sum <= 0:
        return None
    pln_per_kwh = sum(c["cost_pln"] for c in both) / kwh_sum
    median_k_h = statistics.median(ks)
    kwh_per_k = statistics.median(per_k)
    loss_kwh_day = median_k_h * 24 * kwh_per_k
    loss_pln_day = loss_kwh_day * pln_per_kwh
    targets = [c["target_c"] for c in cycles if c.get("target_c") is not None]
    span = statistics.median(targets) - TANK_AMBIENT_C if targets else 0
    return {"n_gaps": len(ks), "median_k_h": round(median_k_h, 4), "kwh_per_k": round(kwh_per_k, 4),
            "loss_kwh_day": round(loss_kwh_day, 4), "loss_pln_day": round(loss_pln_day, 4),
            "per_k_setpoint_pln_day": round(loss_pln_day / span, 4) if span > 0 else None,
            "upper_bound": True}


def data_gaps(report: dict, now: datetime) -> list[str]:
    gaps = [f"Czujniki Heiko (sprężarka, HBH, P0) mają dane dopiero od {_pl_date(HEIKO_SINCE)} — bez pełnej zimy.",
            f"COP liczony od {_pl_date(COP_SINCE.astimezone(ZoneInfo(DEFAULT_TZ)))} (integracja 1.14.0, ΔT na wymienniku); "
            "starszy COP pominięty jako błędny.",
            "Model podłogi jest zidentyfikowany z danych (jedna strefa, jedna zima) — przewidywane skutki zmian nastaw to wciąż przybliżenie."
            if (report.get("floor_fit") or {}).get("identified") else
            "Bezwładność domu nie jest zidentyfikowana (jedna zima, prawie jedna nastawa) — skutków zmian nastaw nie da się jeszcze przewidzieć."]
    cop = report.get("cop")
    if not cop:
        gaps.append("Brak COP w LTS dla trybu grzania (latem pompa robi głównie CWU).")
    own_days = (report.get("own") or {}).get("days", 0)
    if own_days < 14:
        gaps.append(f"Własne streszczenia dobowe add-onu: {own_days} dni — statystyki cykli będą wiarygodne po ~2 tygodniach.")
    if not report.get("energy"):
        gaps.append("Brak statystyk energii pompy / temperatury zewnętrznej w oknie sezonu.")
    reg = (report.get("cop_curve") or {}).get("regression")
    if not reg:
        gaps.append("Brak krzywej COP (T zewn. × T wody) — za mało próbek grzania z pracującą sprężarką.")
    elif not reg["reliable_water"]:
        gaps.append(f"T wody nie tłumaczy COP w danych od {_pl_date(COP_SINCE.astimezone(ZoneInfo(DEFAULT_TZ)))} — "
                    "współczynnik nieistotny statystycznie; temperatura wody to najpewniej zasobnik CWU, nie zasilanie.")
    cond = report.get("cop_curve_cond") or {}
    tc = (cond.get("tc") or {}).get("regression")
    if not tc:
        gaps.append("Brak krzywej COP(Tc) — za mało próbek grzania.")
    elif not tc["reliable"]:
        lo, hi = tc["water_range"]
        gaps.append(f"COP vs Tc: za mało danych na wniosek ({tc['days']} dób, Tc od {lo:.1f} do {hi:.1f} °C).")
    elif tc["per_water_c"] >= 0:
        gaps.append("COP vs Tc: COP rośnie z Tc — sprzeczne z fizyką, nie używamy.")
    if (cond.get("tuo") or {}).get("regression"):
        gaps.append("COP(Tuo) obciążone pozorną zależnością: Tuo wchodzi też do licznika COP.")
    hz = (report.get("cop_freq") or {}).get("regression")
    if not hz:
        gaps.append("Brak zależności COP od częstotliwości sprężarki — za mało próbek grzania.")
    elif not hz["reliable"]:
        lo, hi = hz["hz_range"]
        gaps.append(f"COP vs częstotliwość: za mało danych na wniosek ({hz['days']} dób, od {lo:.0f} do {hi:.0f} Hz).")
    floor = report.get("floor_fit")
    if not floor:
        gaps.append("Trafność modelu podłogi: brak dopasowanego modelu albo za mało cykli.")
    elif not floor["out_of_sample"]["reliable"]:
        gaps.append(f"Trafność modelu podłogi: za mało dób spoza dopasowania na wniosek ({floor['out_of_sample']['days']}).")
    pv = report.get("pv_shift")
    if not pv:
        gaps.append("Potencjał PV: za mało dób z kompletem danych o grzaniu i oddawaniu do sieci.")
    elif pv["reliable"]:
        gaps.append("Potencjał PV to górna granica: oddawanie widziane za baterią i zużyciem domu, próbka co 15 min; "
                    "pomija kolejność godzin w dobie i straty z cieplejszego domu.")
    elif pv["cap_kwh_day"] is None:
        gaps.append("Potencjał PV: bez zmierzonej pojemności podłogi (albo COP) wynik nie jest wnioskiem.")
    else:
        gaps.append(f"Potencjał PV: za mało dób na wniosek ({pv['days']}).")
    bal = report.get("balance")
    if not bal:
        gaps.append("Punkt równowagi: za mało dób z energią pompy i temperaturą.")
    elif not bal["reliable"]:
        gaps.append(f"Punkt równowagi: za mało danych na wniosek ({bal['days']} dób: {bal['days_heating']} grzewczych, "
                    f"{bal['days_flat']} bez grzania).")
    else:
        gaps.append("Punkt równowagi: z dobowych sum, bez bezwładności domu, słońca i wiatru; niepewność jest większa, "
                    "niż wynika z dopasowania (kolejne doby są do siebie podobne); T z czujnika przy jednostce zewnętrznej.")
    if not report.get("cycling"):
        gaps.append("Brak taktowania — za mało biegów podłogówki w klasach T zewn.")
    if not report.get("rooms"):
        gaps.append("Brak dynamiki pokoi — za mało nocnych próbek przy bezczynnej pompie")
    gaps.append("Zysk słoneczny liczony z eksportu do sieci to zastępnik (dolne ograniczenie PV, zużycie domu go zaniża) — wynik orientacyjny.")
    gaps.append("Odszranianie wymaga próbkowania 1 min (E5b).")
    if not report.get("dhw_loss"):
        gaps.append("Straty zasobnika: za mało krótkich przerw między cyklami CWU (potrzeba ≥ 8 par ≤ 3 h).")
    gaps.append("Straty zasobnika to górne ograniczenie: pobór wody wlicza się w spadek temperatury.")
    return gaps


def compute_report(conn, settings: dict, now: datetime, get_statistics=ha_client.get_statistics,
                   get_states=ha_client.get_all_states) -> dict:
    """Składa raport. Statystyki LTS pobierane po jednej encji (WebSocket) — kilka minut; wywoływać w tle."""
    tz = ZoneInfo(settings.get("timezone") or DEFAULT_TZ)
    zones = split_csv(settings.get("day_zone_temp_entities"))
    outdoor = settings.get("heiko_bootstrap_outdoor_entity") or settings.get("outdoor_temp_entity", "")
    energy_entity = settings.get("pump_energy_entity", "")
    start, end = season_window(now)
    report: dict = {"created": now.isoformat(timespec="minutes"),
                    "window": {"start": start.date().isoformat(), "end": end.date().isoformat()}}

    grid = es.entities(settings)["grid_import"]
    season = get_statistics(list({*zones, outdoor, energy_entity, grid} - {""}), start.isoformat(), end.isoformat())
    comfort_data = season_comfort(season, zones, outdoor, settings, tz, now, get_statistics)
    if comfort_data:
        report["comfort"] = comfort_data
    if season:
        start_local, end_local = (t.astimezone(tz).replace(tzinfo=None) for t in (start, end))
        report["energy"] = energy(season, outdoor, energy_entity, tz, zones_from_db(conn, start_local, end_local), grid)
    daily = {}
    for key, eid in (("heating", "sensor.pompa_heating"), ("hot_water", "sensor.pompa_hot_water"),
                     ("off", "sensor.pompa_off")):
        got = get_statistics([eid], start.isoformat(), end.isoformat(), period="day", types=("max",))
        daily[key] = (got or {}).get(eid)
    if season and any(daily.values()):
        report["pump_hours"] = pump_hours(daily, season.get(outdoor, []), tz)
    states = get_states() or []
    names = {s["entity_id"]: (s.get("attributes") or {}).get("friendly_name") for s in states if s.get("entity_id") in zones}
    report["room_names"] = {eid: clean_room_name(name) for eid, name in names.items() if name}
    if comfort_data:
        comfort_data["why"] = fallback_reason(report)
    cop_id = catalog.resolve_telemetry(states).get("cop_estimated")
    if cop_id and outdoor:
        got = get_statistics([cop_id, outdoor], COP_SINCE.isoformat(), now.astimezone(timezone.utc).isoformat())
        if got:
            report["cop"] = cop_by_class(got, cop_id, outdoor)
    rows = telemetry_cop_rows(conn)
    if rows:
        report["cop_curve"] = {"regression": cop_regression(rows), "grid": cop_grid(rows)}
    from . import cop_trend            # import lokalny: cop_trend importuje analysis
    cond = cop_curve_cond(conn)
    if cond:
        report["cop_curve_cond"] = cond
    freq = cop_freq(conn)
    if freq:
        report["cop_freq"] = freq
    try:
        trend = cop_trend.section(conn, settings, now)
    except Exception:
        logger.warning("Raport: sekcja trendu COP nie powiodła się", exc_info=True)
        trend = None
    if trend:
        report["cop_trend"] = trend
    fit = floor_fit(conn, now)
    if fit:
        report["floor_fit"] = fit
    mean_cop = _mean_cop(conn)
    pv = pv_shift(conn, settings, tz, mean_cop)
    if pv:
        report["pv_shift"] = pv
    balance = balance_point(conn, settings, now, mean_cop)
    if balance:
        report["balance"] = balance
    report["rooms"] = room_dynamics(telemetry_room_samples(conn, zones, settings.get("grid_power_entity") or None, tz))
    report["cycling"] = cycling_by_class(heating_runs.load_runs(conn, days=365))
    cycle_rows = conn.execute("SELECT data FROM dhw_cycles ORDER BY start").fetchall()
    report["dhw_loss"] = dhw_standby_loss([json.loads(r["data"]) for r in cycle_rows])
    report["own"] = own_data(summaries.load_summaries(conn), telemetry.changes_summary(conn, now))
    report["ideas"] = ideas(report, tariff_feed.offpeak_hours_per_day(conn))
    report["data_gaps"] = data_gaps(report, now)
    return report


def save_report(conn, report: dict) -> None:
    conn.execute("INSERT OR REPLACE INTO report_cache (name, created, data) VALUES ('d1', ?, ?)",
                 (report["created"], json.dumps(report)))
    conn.commit()


def load_report(conn) -> dict | None:
    row = conn.execute("SELECT data FROM report_cache WHERE name = 'd1'").fetchone()
    return json.loads(row["data"]) if row else None


def _keep_running_comfort(report: dict, previous: dict) -> None:
    """Chwilowy błąd pobrania nie zastępuje komfortu z bieżącego sezonu poprzednią zimą."""
    old, new = previous.get("comfort") or {}, report.get("comfort") or {}
    if new.get("fallback") != "fetch" or not old.get("current"):
        return
    if old["season"] == _season_name(int(report["window"]["start"][:4]) + 1):
        report["comfort"] = old


_report_lock = threading.Lock()
report_state: dict = {"running": False, "error": None}      # wspólny dla UI (`/api/report`) i nocnego zadania


def refresh_report(connect, get_settings, compute=None, background: bool = False) -> bool:
    """Przelicza i zapisuje raport. Jeden przebieg naraz: False, gdy inny już trwa. `connect()` daje nowe połączenie
    (otwierane w wątku liczącym), `background` = licz w osobnym wątku. Błąd trafia do logu i `report_state["error"]`."""
    if not _report_lock.acquire(blocking=False):
        return False
    report_state["running"] = True

    def run() -> None:
        try:
            conn = connect()
            try:
                report = (compute or compute_report)(conn, get_settings(), datetime.now())
                # klucz „energy” jest tylko, gdy statystyki pełnego sezonu z HA się pobrały
                previous = load_report(conn) or {}
                if "energy" not in report and "energy" in previous:
                    raise RuntimeError("Statystyki długoterminowe z HA są niedostępne — zostaje poprzedni raport.")
                _keep_running_comfort(report, previous)
                save_report(conn, report)
            finally:
                conn.close()
            report_state["error"] = None
        except Exception as exc:                                    # raport w tle nie może wywrócić serwera
            logger.exception("Raport D1 nieudany")
            report_state["error"] = str(exc)
        finally:
            report_state["running"] = False
            _report_lock.release()

    if background:
        threading.Thread(target=run, daemon=True, name="report-d1").start()
    else:
        run()
    return True
