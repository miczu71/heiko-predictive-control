"""Silnik doradcy (D2): migawka danych -> analizatory -> propozycje w bazie -> powiadomienie.

Odczyt z HA i zapis do własnej bazy. „Zatwierdź” zapisuje decyzję (trial=1) — do pompy trafia tylko parametr
z `WRITABLE_KEYS` (slot 52, H4), i to wyłącznie przez wstrzyknięty `apply` (web → `experiments.write_setting`
z allowlistą); sam `advisor` nie woła usług HA.

Zasady (wywiad 26.09): ta sama propozycja nie dubluje się, tylko odświeża (rolling TTL); zmiana wartości =
poprzednia „zastąpiona”; ustanie warunków = „wygasła”; jeden aktywny eksperyment naraz; powiadomienie raz na
propozycję i tylko dla wyróżnionej soczewki („żaden” = bez powiadomień); przy zatwierdzeniu ponowne liczenie
analizatorów i sprawdzenie, że parametr nadal ma wartość `from`."""
from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from statistics import mean
from typing import Callable
from zoneinfo import ZoneInfo

from . import catalog, comfort, cycle, dhw_cycles, dhw_model, experiments, floor_learn, ha_client, summaries
from . import db as dbm
from . import floor_plan as fp
from .analysis import percentile
from .analyzers import KIND_ALERT, KIND_CHANGE, KIND_TEST, Draft, Snapshot, anomalies, curve, dhw, dhw_slot, p0
from .kpi import outdoor_class
from .profiles import HeikoProfiles
from . import tariff_feed

logger = logging.getLogger(__name__)

ANALYZERS: tuple[Callable[[Snapshot], list[Draft]], ...] = (curve.analyze, dhw.analyze, dhw_slot.analyze, anomalies.analyze, p0.analyze)
STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED = "oczekuje", "zatwierdzona", "odrzucona"
STATUS_EXPIRED, STATUS_SUPERSEDED = "wygasła", "zastąpiona"
LENS_OFF = "żaden"
WRITABLE_KEYS = frozenset({"backup_start_delay"})      # jedyne parametry, które „Zatwierdź” zapisuje do pompy (H4: slot 52)
REJECT_COOLDOWN_DAYS = 7          # tyle dni po „Odrzuć” ta sama propozycja (te same from/to) nie wraca; nie dotyczy anomaly i p0
COOLDOWN_EXEMPT = frozenset({"anomaly", "p0"})        # alarmy zawsze wracają; P0 ma własne wyciszenie (P0_SNOOZE_DAYS)
WINDOW_H = 24                     # okno statystyk komfortu dla analizatora krzywej
MIN_WINDOW_SAMPLES = 24           # próbek co 15 min (6 h) — poniżej nie oceniamy komfortu
SUMMARY_DAYS = 15
PLAN_MAX_AGE_H = 3                # starszy plan nie służy do oceny skutków
DHW_PEAK_DAYS = 14
P0_OUTDOOR_DAYS = 3                # średnia temp. zewn. do oceny, czy werdykt P0 jest jeszcze aktualny
P0_SNOOZE_DAYS = 14               # tyle dni po odrzuceniu nie proponujemy testu P0 ponownie
GRID_IMPORT_W = 500                # pobór z sieci od tylu W = CWU w szczycie naprawdę kosztuje taryfę szczytową
REPLAY_DECISION_HOUR = 7          # odtworzenie zimy: „decyzja” raz na dobę o tej godzinie
REPLAY_MIN_HOURS = 20             # godzin z pełnymi danymi w oknie 24 h
REPLAY_SAMPLES = 12


def _split(raw) -> list[str]:
    return [e.strip() for e in str(raw or "").split(",") if e.strip()]


split_csv = _split


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _friendly(states_by_id: dict, entity: str) -> str:
    return ((states_by_id.get(entity) or {}).get("attributes") or {}).get("friendly_name") or entity


# ── migawka ─────────────────────────────────────────────────────────────────

def room_window_stats(conn, settings: dict, now: datetime, states_by_id: dict | None = None) -> dict:
    """Średnia stref i 5. percentyl najzimniejszego z pokoi wybranych do minimum — z telemetrii, ostatnie 24 h.
    Do średniej liczą się tylko próbki, w których są WSZYSTKIE strefy (zmienny skład dawałby sztuczne skoki)."""
    zones = _split(settings.get("day_zone_temp_entities"))
    selected = set(comfort.min_room_entities(settings))
    if not zones:
        return {}
    since = int((now - timedelta(hours=WINDOW_H)).timestamp())
    marks = ",".join("?" * len(zones))
    rows = conn.execute(
        f"SELECT t.ts AS ts, k.name AS name, t.value AS value FROM telemetry t JOIN telemetry_keys k ON k.id = t.key_id "
        f"WHERE t.ts >= ? AND k.name IN ({marks}) AND t.value IS NOT NULL ORDER BY t.ts", (since, *zones)).fetchall()
    by_ts: dict[int, dict[str, float]] = {}
    for r in rows:
        by_ts.setdefault(r["ts"], {})[r["name"]] = r["value"]
    avgs: list[float] = []
    coldest: list[tuple[float, str]] = []
    for vals in by_ts.values():
        if len(vals) < len(zones):
            continue
        avgs.append(mean(vals.values()))
        coldest.append(min((v, e) for e, v in vals.items() if e in selected))
    if len(avgs) < MIN_WINDOW_SAMPLES:
        return {}
    where = Counter(e for _, e in coldest).most_common(1)[0][0]
    return {"avg24_c": mean(avgs), "cold24_c": percentile(sorted(v for v, _ in coldest), 0.05),
            "coldest_name": _friendly(states_by_id or {}, where), "samples": len(avgs)}


def _series(conn, key: str, since: int) -> dict[int, float]:
    rows = conn.execute(
        "SELECT t.ts AS ts, t.value AS value FROM telemetry t JOIN telemetry_keys k ON k.id = t.key_id "
        "WHERE k.name = ? AND t.ts >= ? AND t.value IS NOT NULL", (key, since)).fetchall()
    return {r["ts"]: r["value"] for r in rows}


def dhw_peak_share(conn, now: datetime, days: int = DHW_PEAK_DAYS,
                   grid_key: str | None = None, feed: tariff_feed.TariffFeed | None = None) -> dict | None:
    """Jaka część próbek trybu pracy z CWU (co 15 min) przypada na szczyt taryfy (godzina z `feed`;
    próbka bez wiersza jest pomijana) i idzie z sieci.

    Z `grid_key` (moc licznika sieci, W: + oddawanie, − pobór) próbka w szczycie liczy się tylko przy
    poborze ≥ GRID_IMPORT_W — CWU grzane z nadwyżki PV (automatyzacja 48→58 °C, południe = szczyt 6–13)
    albo z baterii to efekt zamierzony (`pv_covered`). Próbki bez odczytu sieci są pomijane.
    `tariff`: nazwa taryfy z najnowszej próbki w szczycie (None, gdy brak)."""
    feed = feed or tariff_feed.for_settings(conn, {})
    since = int((now - timedelta(days=days)).timestamp())
    modes = _series(conn, "working_mode", since)
    grid = _series(conn, grid_key, since) if grid_key else None
    total = peak = covered = 0
    tariff, tariff_ts = None, None
    for ts, mode in modes.items():
        if int(round(mode)) not in summaries.DHW_CODES:
            continue
        if grid is not None and ts not in grid:
            continue
        local = datetime.fromtimestamp(ts)
        hour_peak = feed.is_peak(local)
        if hour_peak is None:            # brak danych taryfy: próbka wypada z udziału (nie zgadujemy)
            continue
        total += 1
        if not hour_peak:
            continue
        if tariff_ts is None or ts > tariff_ts:
            tariff, tariff_ts = feed.at(local).tariff, ts
        if grid is not None and grid[ts] > -GRID_IMPORT_W:
            covered += 1
        else:
            peak += 1
    return {"share": peak / total, "samples": total, "pv_covered": covered, "tariff": tariff} if total else None


def p0_inputs(conn, now: datetime) -> tuple[dict | None, float | None, bool, bool]:
    """(ostatni werdykt testu p0_ab, średnia temp. zewn. z 3 dób, czy test p0_ab można proponować,
    czy propozycje zmiany P0 są wyciszone po odrzuceniu)."""
    row = conn.execute("SELECT result FROM tests WHERE kind = 'p0_ab' AND status = 'zakończony' ORDER BY id DESC LIMIT 1").fetchone()
    result = json.loads(row["result"]) if row and row["result"] else {}
    verdict = {k: result.get(k) for k in ("verdict", "confidence", "outdoor_c")} if result.get("verdict") else None
    outdoor = conn.execute("SELECT AVG(outdoor_temp_c) FROM cycles WHERE loop = 'heiko' AND ts >= ?",
                           (_iso(now - timedelta(days=P0_OUTDOOR_DAYS)),)).fetchone()[0]
    snoozed = {r["kind"] for r in conn.execute(
        "SELECT DISTINCT kind FROM proposals WHERE analyzer = 'p0' AND status = ? AND decided_at >= ?",
        (STATUS_REJECTED, _iso(now - timedelta(days=P0_SNOOZE_DAYS))))}
    d4b = conn.execute("SELECT 1 FROM tests WHERE kind = 'bezwladnosc' AND status = 'zakończony' LIMIT 1").fetchone()
    return verdict, outdoor, bool(d4b) and KIND_TEST not in snoozed, KIND_CHANGE in snoozed


def _plan_inputs(conn, now: datetime) -> tuple[dict | None, dict | None]:
    """(skutki jednolitego przesunięcia, oszczędność z przesuwania w czasie zł/dobę) z ostatniego planu."""
    plan = dbm.get_setting(conn, "heiko_plan") or {}
    try:
        age_h = (now - datetime.fromisoformat(plan["generated"])).total_seconds() / 3600
    except (KeyError, TypeError, ValueError):
        return None, None
    if age_h > PLAN_MAX_AGE_H:
        return None, None
    day = 24.0 / (plan.get("horizon_h") or cycle.HORIZON_H)
    shift = {lens: round(v["saving_shift_pln"] * day, 3) for lens, v in (plan.get("summary") or {}).items()
             if v.get("saving_shift_pln") is not None}
    return plan.get("uniform_shift"), shift or None


def dhw_slot_inputs(conn, settings: dict) -> dict | None:
    """Cykle CWU z 30 dni + wycena grzałki AH (jak `web.api_dhw_cycles`) dla analizatora slotu 52; błąd → None."""
    try:
        cycles = dhw_cycles.load_cycles(conn, dhw_slot.WINDOW_DAYS)
        feed = tariff_feed.for_settings(conn, settings)
        tz = ZoneInfo(settings.get("timezone") or "Europe/Warsaw")
        ah = dhw_model.summarize(cycles, dhw_model.fit_model(cycles), lambda t: feed.price(t.replace(tzinfo=None)), tz)
        return {"cycles": cycles, "ah": ah}
    except Exception:
        logger.exception("Dane slotu 52 (cykle CWU, model AH) niedostępne")
        return None


def build_snapshot(conn, settings: dict, now: datetime, states: list[dict]) -> Snapshot:
    by_id = {s.get("entity_id"): s for s in states}
    resolved = catalog.resolve_params(states)
    params: dict[str, float] = {}
    for key, eid in resolved.items():
        if catalog.BY_KEY[key].domain == "number":
            value = catalog.to_number((by_id.get(eid) or {}).get("state"))
            if value is not None:
                params[key] = value
    curve_eid = resolved.get("heating_curve")
    curve_on = ({"on": True, "off": False}.get(str((by_id.get(curve_eid) or {}).get("state", "")).lower())
                if curve_eid else None)
    stats = room_window_stats(conn, settings, now, by_id)
    uniform, time_shift = _plan_inputs(conn, now)
    p0_verdict, outdoor3d, p0_ready, p0_snoozed = p0_inputs(conn, now)
    return Snapshot(
        now=now, target_c=float(settings.get("heiko_room_target_c", 20.6)),
        room_min_c=float(settings.get("heiko_room_min_c", 18.5)),
        avg24_c=stats.get("avg24_c"), cold24_c=stats.get("cold24_c"), coldest_name=stats.get("coldest_name"),
        curve_on=curve_on, params=params, managed=frozenset(_split(settings.get("advisor_managed_keys"))),
        model_identified=floor_learn.load_model(conn).identified,
        inertia_test_done=experiments.inertia_done_recently(conn, now), uniform=uniform, time_shift=time_shift,
        test_running=conn.execute("SELECT 1 FROM tests WHERE status = 'w_toku' LIMIT 1").fetchone() is not None,
        summaries=summaries.load_summaries(conn, days=SUMMARY_DAYS), dhw_peak=dhw_peak_share(conn, now,
                                                                       grid_key=settings.get("grid_power_entity") or None,
                                                                       feed=tariff_feed.for_settings(conn, settings)),
        p0_verdict=p0_verdict, outdoor3d_c=outdoor3d, p0_test_ready=p0_ready, p0_change_snoozed=p0_snoozed,
        dhw_slot=dhw_slot_inputs(conn, settings),
        alerts_on=[(e, _friendly(by_id, e)) for e in _split(settings.get("advisor_anomaly_entities"))
                   if str((by_id.get(e) or {}).get("state", "")).lower() == "on"])


def apply_managed(draft: Draft, managed: frozenset[str]) -> Draft:
    """Parametr prowadzony przez automatyzację HA: doradca tylko sugeruje tekstem, bez wartości do zapisu."""
    if draft.param_key in managed and draft.to_value is not None:
        draft.kind, draft.to_value = KIND_ALERT, None
        draft.reason += " (Ten parametr prowadzi automatyzacja HA — doradca tylko sugeruje.)"
    return draft


def run_analyzers(snap: Snapshot) -> list[Draft]:
    drafts: list[Draft] = []
    for analyze in ANALYZERS:
        try:
            drafts += [apply_managed(d, snap.managed) for d in analyze(snap)]
        except Exception:                                   # jeden analizator nie może położyć pozostałych
            logger.exception("Analizator %s nieudany", getattr(analyze, "__module__", analyze))
    return drafts


# ── propozycje w bazie ───────────────────────────────────────────────────────

def expire_old(conn, now: datetime) -> int:
    n = conn.execute("UPDATE proposals SET status = ?, updated = ? WHERE status = ? AND expires < ?",
                     (STATUS_EXPIRED, _iso(now), STATUS_PENDING, _iso(now))).rowcount
    conn.commit()
    return n


def sync(conn, drafts: list[Draft], now: datetime) -> list[int]:
    """Uzgadnia oczekujące propozycje ze szkicami. Zwraca identyfikatory nowych."""
    ts = _iso(now)
    pending = {(r["analyzer"], r["dedupe_key"]): r
               for r in conn.execute("SELECT * FROM proposals WHERE status = ?", (STATUS_PENDING,))}
    seen: set[tuple[str, str]] = set()
    new_ids: list[int] = []
    for d in drafts:
        key = (d.analyzer, d.dedupe_key)
        seen.add(key)
        expires = _iso(now + timedelta(hours=d.ttl_h))
        cur = pending.get(key)
        if cur is not None and cur["to_value"] == d.to_value:
            conn.execute("UPDATE proposals SET updated = ?, expires = ?, lens = ?, from_value = ?, reason = ?, evidence = ?, "
                         "effects = ?, confidence = ? WHERE id = ?",
                         (ts, expires, d.lens, d.from_value, d.reason, json.dumps(d.evidence), json.dumps(d.effects),
                          d.confidence, cur["id"]))
            continue
        if d.analyzer not in COOLDOWN_EXEMPT and conn.execute(
                "SELECT 1 FROM proposals WHERE analyzer = ? AND dedupe_key = ? AND status = ? AND decided_at >= ? "
                "AND from_value IS ? AND to_value IS ? LIMIT 1",
                (d.analyzer, d.dedupe_key, STATUS_REJECTED, _iso(now - timedelta(days=REJECT_COOLDOWN_DAYS)),
                 d.from_value, d.to_value)).fetchone():
            seen.discard(key)                               # oczekująca o innej wartości wygaśnie jak przy ustaniu warunków
            continue                                        # niedawno odrzucona, warunki bez zmian — nie wracamy do tematu
        if cur is not None:
            conn.execute("UPDATE proposals SET status = ?, updated = ? WHERE id = ?", (STATUS_SUPERSEDED, ts, cur["id"]))
        cursor = conn.execute(
            "INSERT INTO proposals (created, updated, analyzer, dedupe_key, lens, kind, param_key, from_value, to_value, "
            "reason, evidence, effects, confidence, expires, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, ts, d.analyzer, d.dedupe_key, d.lens, d.kind, d.param_key, d.from_value, d.to_value, d.reason,
             json.dumps(d.evidence), json.dumps(d.effects), d.confidence, expires, STATUS_PENDING))
        new_ids.append(cursor.lastrowid)
    for key, row in pending.items():
        if key not in seen:                                 # warunki ustały
            conn.execute("UPDATE proposals SET status = ?, updated = ? WHERE id = ?", (STATUS_EXPIRED, ts, row["id"]))
    conn.commit()
    return new_ids


def _title_and_text(row) -> tuple[str, str]:
    label = catalog.BY_KEY[row["param_key"]].label if row["param_key"] in catalog.BY_KEY else None
    if row["kind"] == KIND_ALERT:
        return "Heiko Doradca: alert", row["reason"][:300]
    if row["kind"] == KIND_TEST:
        return "Heiko Doradca: proponowany test", row["reason"][:300]
    if label and row["to_value"] is not None:
        return "Heiko Doradca: nowa propozycja", f"{label}: z {row['from_value']:g} na {row['to_value']:g}. {row['reason']}"[:300]
    return "Heiko Doradca: nowa propozycja", row["reason"][:300]


def notify_new(conn, settings: dict, now: datetime, notify=ha_client.notify) -> int:
    """Jedno powiadomienie na propozycję, tylko dla wyróżnionej soczewki (albo „obie”). „Żaden” = cisza."""
    lens = settings.get("advisor_lens") or LENS_OFF
    service = settings.get("advisor_notify_service") or ""
    if lens == LENS_OFF or not service:
        return 0
    link = settings.get("advisor_link_path") or ""
    sent = 0
    for row in conn.execute("SELECT * FROM proposals WHERE status = ? AND notified_at IS NULL ORDER BY id",
                            (STATUS_PENDING,)).fetchall():
        if row["lens"] not in (lens, "obie"):
            continue
        title, text = _title_and_text(row)
        if notify(service, title, text, {"url": link, "clickAction": link} if link else None):
            conn.execute("UPDATE proposals SET notified_at = ? WHERE id = ?", (_iso(now), row["id"]))
            sent += 1
    conn.commit()
    return sent


def run(conn, settings: dict, now: datetime, states: list[dict],
        notify=ha_client.notify) -> dict:
    """Jeden przebieg doradcy: wygaś stare, policz analizatory, uzgodnij propozycje, powiadom."""
    expired = expire_old(conn, now)
    drafts = run_analyzers(build_snapshot(conn, settings, now, states))
    new_ids = sync(conn, drafts, now)
    sent = notify_new(conn, settings, now, notify)
    return {"expired": expired, "drafts": len(drafts), "new": len(new_ids), "notified": sent}


# ── decyzje (tryb próbny) ────────────────────────────────────────────────────

def make_revalidator(conn, settings: dict, now: datetime, states: list[dict]) -> Callable[[dict], tuple[bool, str]]:
    """Ponowne liczenie przy „Zatwierdź”: inny wynik analizatora albo inna wartość parametru = nie wykonujemy."""
    snap = build_snapshot(conn, settings, now, states)
    fresh = {(d.analyzer, d.dedupe_key): d for d in run_analyzers(snap)}

    def check(row: dict) -> tuple[bool, str]:
        d = fresh.get((row["analyzer"], row["dedupe_key"]))
        if d is None:
            return False, "warunki się zmieniły — propozycja jest nieaktualna"
        if d.to_value != row["to_value"]:
            return False, "analizator liczy teraz inną wartość — powstanie nowa propozycja"
        if row["param_key"] and row["to_value"] is not None:
            current = snap.params.get(row["param_key"])
            if current is None or current != row["from_value"]:
                return False, f"parametr ma teraz wartość {current}, a propozycja zakładała {row['from_value']}"
            from_stop = json.loads(row["evidence"]).get("from_stop")          # P0: propozycja dotyczy pary praca/postój
            if from_stop is not None and snap.params.get(p0.STOP_KEY) != from_stop:
                return False, f"czas postoju P0 to teraz {snap.params.get(p0.STOP_KEY)}, a propozycja zakładała {from_stop}"
        return True, ""
    return check


def decide(conn, proposal_id: int, decision: str, now: datetime,
           revalidate: Callable[[dict], tuple[bool, str]] | None = None,
           apply: Callable[[dict], tuple[bool, str]] | None = None) -> dict:
    """Zapisuje decyzję usera. Zwykle to wyłącznie zmiana statusu (trial=1) — bez zapisu do pompy. Wyjątek: zatwierdzenie
    zmiany parametru z `WRITABLE_KEYS` z podanym `apply` (po `revalidate`) — `apply(row)` zapisuje do pompy;
    `(False, powód)` zostawia propozycję `oczekuje`, `(True, _)` daje status zatwierdzona z trial=0."""
    if decision not in (STATUS_APPROVED, STATUS_REJECTED):
        return {"ok": False, "error": "decyzja: zatwierdzona albo odrzucona"}
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "nie ma takiej propozycji"}
    if row["status"] != STATUS_PENDING:
        return {"ok": False, "error": f"propozycja ma już status „{row['status']}”"}
    if decision == STATUS_APPROVED and row["kind"] == KIND_TEST:
        return {"ok": False, "error": "to propozycja testu — uruchom go przyciskiem Start w zakładce Testy (tu możesz ją tylko odrzucić)"}
    if row["expires"] < _iso(now):
        conn.execute("UPDATE proposals SET status = ?, updated = ? WHERE id = ?", (STATUS_EXPIRED, _iso(now), proposal_id))
        conn.commit()
        return {"ok": False, "error": "propozycja wygasła"}
    if decision == STATUS_APPROVED and revalidate is not None:
        ok, why = revalidate(dict(row))
        if not ok:
            conn.execute("UPDATE proposals SET status = ?, updated = ? WHERE id = ?", (STATUS_SUPERSEDED, _iso(now), proposal_id))
            conn.commit()
            return {"ok": False, "error": why}
    if (decision == STATUS_APPROVED and apply is not None and row["kind"] == KIND_CHANGE
            and row["param_key"] in WRITABLE_KEYS and row["to_value"] is not None):
        ok, why = apply(dict(row))
        if not ok:
            return {"ok": False, "error": why}
        conn.execute("UPDATE proposals SET status = ?, decided_at = ?, updated = ?, trial = 0 WHERE id = ?",
                     (decision, _iso(now), _iso(now), proposal_id))
        conn.commit()
        return {"ok": True, "status": decision, "trial": False, "written": True}
    conn.execute("UPDATE proposals SET status = ?, decided_at = ?, updated = ?, trial = 1 WHERE id = ?",
                 (decision, _iso(now), _iso(now), proposal_id))
    conn.commit()
    return {"ok": True, "status": decision, "trial": True}


def _as_dict(row, now: datetime) -> dict:
    out = dict(row)
    out["evidence"], out["effects"] = json.loads(row["evidence"]), json.loads(row["effects"])
    out["writes"] = row["param_key"] in WRITABLE_KEYS and row["kind"] == KIND_CHANGE
    out["label"] = catalog.BY_KEY[row["param_key"]].label if row["param_key"] in catalog.BY_KEY else None
    out["unit"] = catalog.BY_KEY[row["param_key"]].unit if row["param_key"] in catalog.BY_KEY else ""
    try:
        out["remaining_h"] = round((datetime.fromisoformat(row["expires"]) - now).total_seconds() / 3600, 1)
    except ValueError:
        out["remaining_h"] = None
    return out


def list_proposals(conn, now: datetime, history_limit: int = 50) -> dict:
    pending = conn.execute("SELECT * FROM proposals WHERE status = ? ORDER BY id DESC", (STATUS_PENDING,)).fetchall()
    history = conn.execute("SELECT * FROM proposals WHERE status != ? ORDER BY id DESC LIMIT ?",
                           (STATUS_PENDING, history_limit)).fetchall()
    return {"pending": [_as_dict(r, now) for r in pending], "history": [_as_dict(r, now) for r in history]}


# ── odtworzenie zimy (analizator krzywej na LTS sezonu 2025/26) ──────────────

def _curve_values(settings: dict, get_numeric) -> tuple[list, list]:
    amb = [get_numeric(e) for e in _split(settings.get("heiko_curve_ambient_entities") or cycle._DEFAULT_CURVE_AMBIENT)]
    wat = [get_numeric(e) for e in _split(settings.get("heiko_curve_water_entities") or cycle._DEFAULT_CURVE_WATER)]
    return amb, wat


def _replay_effects(settings: dict, model, amb, wat, t0: datetime, hourly: dict, tz: ZoneInfo, avg24: float,
                    out_now: float, feed) -> dict | None:
    """Skutki ±1 z planera dla doby odtwarzanej: prognoza = faktyczne temperatury zewnętrzne z LTS, stan początkowy
    domu w równowadze (Qf = c·(Tr − To)/g), krzywa = obecne punkty krzywej pompy."""
    n = int(cycle.HORIZON_H / fp.STEP_H)
    points = []
    for h in range(cycle.HORIZON_H + 1):
        moment = t0 + timedelta(hours=h)
        key = int(moment.replace(tzinfo=tz).astimezone(timezone.utc).timestamp() * 1000)
        if key in hourly:
            points.append((moment, hourly[key][2]))
    t_out = fp.outdoor_steps(points, t0, n, out_now)
    base_steps = [fp.curve_setpoint(amb, wat, t) for t in t_out]
    if any(b is None for b in base_steps):
        return None
    day_start, day_end = int(settings.get("heiko_day_start_hour", 6)), int(settings.get("heiko_day_end_hour", 22))
    prof = HeikoProfiles.from_settings(settings).komfort
    target = float(settings.get("heiko_room_target_c", 20.6))
    # Szczyt i ceny z feedu taryfy; brak wiersza w horyzoncie doby = brak skutków (doba pominięta), bez zgadywania.
    rows = [feed.at(t0 + timedelta(hours=i * fp.STEP_H)) for i in range(n)]
    offpeak_price = feed.offpeak_price(t0)
    if offpeak_price is None or any(r is None for r in rows):
        return None
    blocks = fp.build_blocks(t0, n, day_start, day_end, lambda t: (feed.is_peak(t), feed.price(t)))
    inp = fp.PlanInputs(
        model=model, tr0_c=avg24, qf0_kw=max(0.0, model.c * (avg24 - out_now) / max(model.g, 1e-3)), t_out_c=t_out,
        base_c=base_steps, blocks=blocks, bands=fp.step_bands(t0, n, target, prof.day_c, prof.night_c, day_start, day_end),
        target_c=target, water_min_c=float(settings.get("heiko_water_min_c", 20.0)),
        water_max_c=float(settings.get("heiko_water_max_c", 32.0)), offpeak_price=offpeak_price)
    return curve.uniform_effects(inp)


def replay_winter(settings: dict, now: datetime, model, feed, get_statistics=ha_client.get_statistics,
                  get_numeric=ha_client.get_numeric_state) -> dict:
    """Co analizator krzywej zaproponowałby w zeszłym sezonie grzewczym, gdyby krzywa była wtedy włączona:
    raz na dobę o 7:00, na statystykach z poprzednich 24 h. Skutki (zł, kWh) z planera przy modelu bez
    zidentyfikowanej bezwładności — rząd wielkości, nie prognoza."""
    tz = ZoneInfo(settings.get("timezone") or "Europe/Warsaw")
    zones = _split(settings.get("day_zone_temp_entities"))
    selected = set(comfort.min_room_entities(settings))
    outdoor = settings.get("heiko_bootstrap_outdoor_entity") or settings.get("outdoor_temp_entity", "")
    start, end = floor_learn.season_window(now)
    result: dict = {"created": now.isoformat(timespec="minutes"), "ok": False,
                    "window": {"start": start.date().isoformat(), "end": end.date().isoformat()}}
    stats = get_statistics(zones + [outdoor], start.isoformat(), end.isoformat()) if zones and outdoor else None
    if not stats:
        result["error"] = "brak statystyk LTS (WebSocket HA niedostępny albo brak encji)"
        return result

    def by_start(entity: str) -> dict[int, float]:
        return {r["start"]: r["mean"] for r in stats.get(entity, []) if r.get("mean") is not None}
    rooms = {z: by_start(z) for z in zones}
    outdoor_by = by_start(outdoor)
    hourly: dict[int, tuple[float, float, float]] = {}              # start_ms -> (średnia stref, najzimniejszy wybrany, zewn.)
    for key, to in outdoor_by.items():
        vals = {z: rooms[z].get(key) for z in zones}
        if all(v is not None for v in vals.values()):
            hourly[key] = (mean(vals.values()), min(vals[z] for z in zones if z in selected), to)

    amb, wat = _curve_values(settings, get_numeric)
    target = float(settings.get("heiko_room_target_c", 20.6))
    room_min = float(settings.get("heiko_room_min_c", 18.5))
    by_class: dict[int, dict[str, int]] = {}
    totals = {"down": [0, 0.0, 0.0, 0], "up": [0, 0.0, 0.0, 0]}     # dni, Σ Δ zł/dobę, Σ Δ kWh/dobę, dni ze skutkiem
    samples: list[dict] = []
    evaluated = 0
    day = start.astimezone(tz).date() + timedelta(days=1)
    while day <= end.astimezone(tz).date():
        t0 = datetime(day.year, day.month, day.day, REPLAY_DECISION_HOUR)
        window = [hourly[k] for h in range(WINDOW_H, 0, -1)
                  if (k := int((t0 - timedelta(hours=h)).replace(tzinfo=tz).astimezone(timezone.utc).timestamp() * 1000)) in hourly]
        day += timedelta(days=1)
        if len(window) < REPLAY_MIN_HOURS:
            continue
        out_mean = mean(r[2] for r in window)
        if out_mean >= floor_learn.HEATING_MAX_OUTDOOR_C:
            continue                                                # dzień bez grzania — reguła zapasu nie ma sensu
        evaluated += 1
        avg24, cold24 = mean(r[0] for r in window), percentile(sorted(r[1] for r in window), 0.05)
        uniform = _replay_effects(settings, model, amb, wat, t0, hourly, tz, avg24, window[-1][2], feed)
        snap = Snapshot(now=t0, target_c=target, room_min_c=room_min, avg24_c=avg24, cold24_c=cold24, curve_on=True,
                        params={curve.KEY: 0.0}, uniform=uniform,
                        model_identified=True)                      # odtworzenie liczy skutek zmiany −1, nie propozycję testu
        for d in curve.analyze(snap):
            side = "down" if d.to_value < d.from_value else "up"
            cls = by_class.setdefault(outdoor_class(out_mean), {"days": 0, "down": 0, "up": 0})
            cls[side] += 1
            totals[side][0] += 1
            eff = d.effects
            if eff.get("cost_day_delta_pln") is not None:
                totals[side][1] += eff["cost_day_delta_pln"]
                totals[side][2] += eff.get("energy_day_delta_kwh") or 0.0
                totals[side][3] += 1
            samples.append({"day": t0.date().isoformat(), "side": side, "avg24_c": round(avg24, 2),
                            "cold24_c": round(cold24, 2), "outdoor_c": round(out_mean, 1), "effects": eff})
        by_class.setdefault(outdoor_class(out_mean), {"days": 0, "down": 0, "up": 0})["days"] += 1

    def side(key: str) -> dict:
        n, cost, kwh, with_effects = totals[key]                    # brak skutku (np. brak punktów krzywej) = None, nie 0
        return {"days": n, "share": round(n / evaluated, 3) if evaluated else None, "days_with_effects": with_effects,
                "cost_delta_pln_season": round(cost, 1) if with_effects else None,
                "energy_delta_kwh_season": round(kwh, 1) if with_effects else None,
                "cost_delta_pln_day": round(cost / with_effects, 3) if with_effects else None,
                "energy_delta_kwh_day": round(kwh / with_effects, 3) if with_effects else None}
    result.update({
        "ok": True, "days_evaluated": evaluated, "decision_hour": REPLAY_DECISION_HOUR,
        "down": side("down"), "up": side("up"),
        "by_class": {str(k): v for k, v in sorted(by_class.items())}, "samples": samples[-REPLAY_SAMPLES:],
        "model": {"identified": model.identified, "source": model.source},
        "caveat": ("Skutki z planera (po wycenie ciepła zabranego z domu na końcu doby) przy modelu bez zidentyfikowanej "
                   "bezwładności to rząd wielkości, nie prognoza. "
                 "Reguła decyzyjna (zapas komfortu z 24 h) jest sprawdzana na faktycznych danych, skutków nie da się "
                 "zweryfikować bez eksperymentu w sezonie."),
        "thresholds": {"down_avg_margin_c": curve.DOWN_AVG_MARGIN_C, "down_min_margin_c": curve.DOWN_MIN_MARGIN_C,
                       "up_avg_margin_c": curve.UP_AVG_MARGIN_C, "up_min_margin_c": curve.UP_MIN_MARGIN_C,
                       "target_c": target, "room_min_c": room_min},
    })
    return result


def save_replay(conn, replay: dict) -> None:
    conn.execute("INSERT OR REPLACE INTO report_cache (name, created, data) VALUES ('replay', ?, ?)",
                 (replay["created"], json.dumps(replay)))
    conn.commit()


def load_replay(conn) -> dict | None:
    row = conn.execute("SELECT data FROM report_cache WHERE name = 'replay'").fetchone()
    return json.loads(row["data"]) if row else None
