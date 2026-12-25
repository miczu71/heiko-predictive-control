"""SQLite: ustawienia edytowalne w UI (przeżywają restart, niezależne od
options.json Supervisora) + historia cykli (dry-run, do zakładki Statystyki
i do dostrajania współczynnika EWMA)."""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date
from typing import Any

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cycles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    loop TEXT NOT NULL,              -- 'heiko' | 'attic'
    active_profile TEXT NOT NULL,    -- attic: 'komfort' | 'ekonomia'; heiko: 'brak' (dawniej jak attic)
    tariff_peak INTEGER,             -- 0/1/NULL
    price_pln_kwh REAL,
    outdoor_temp_c REAL,
    indoor_temp_c REAL,
    setpoint_komfort REAL,
    setpoint_ekonomia REAL,
    coefficient REAL,                -- współczynnik strat cieplnych (loop='heiko')
    write_enabled INTEGER NOT NULL   -- czy pętla miała wtedy włączony zapis
);
CREATE INDEX IF NOT EXISTS idx_cycles_loop_ts ON cycles(loop, ts);

-- Doradca D1 (0.8.0): telemetria pompy co cykl. Wąska tabela (ts w sekundach UTC, klucz -> id),
-- surowe dane 2 lata, starsze zwijane do agregatu godzinowego (telemetry.apply_retention).
CREATE TABLE IF NOT EXISTS telemetry_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS telemetry (
    ts INTEGER NOT NULL,
    key_id INTEGER NOT NULL,
    value REAL,
    PRIMARY KEY (ts, key_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS telemetry_hourly (
    hour_ts INTEGER NOT NULL,
    key_id INTEGER NOT NULL,
    mean REAL, min REAL, max REAL,
    n INTEGER NOT NULL,
    PRIMARY KEY (hour_ts, key_id)
) WITHOUT ROWID;

-- Każda wykryta zmiana parametru z katalogu (dowolne źródło: panel, HA, automatyzacja) — licznik zapisów.
CREATE TABLE IF NOT EXISTS param_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,                -- czas zmiany wg HA (ISO)
    key TEXT NOT NULL,               -- klucz katalogu
    entity_id TEXT NOT NULL,
    old TEXT,
    new TEXT,
    source TEXT NOT NULL             -- 'użytkownik HA' | 'automatyzacja/skrypt' | 'nieznane'
);
CREATE INDEX IF NOT EXISTS idx_param_changes_ts ON param_changes(ts);

-- Wpisy dziennika z `old = new` sprzed 0.9.3 (przeładowania HA liczone jako zmiany) — kopia przed migracją, nie liczy się nigdzie.
CREATE TABLE IF NOT EXISTS param_changes_legacy (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    key TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    old TEXT,
    new TEXT,
    source TEXT NOT NULL
);

-- Dobowe streszczenia (summaries.py): temat -> JSON.
CREATE TABLE IF NOT EXISTS daily_summary (
    day TEXT NOT NULL,
    topic TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (day, topic)
);

-- Cykle CWU i grzałka AH (A2, dhw_cycles.py): jeden wiersz na cykl, dane jako JSON (recorder HA
-- trzyma tylko ~7 dni, więc trwały zapis pozwala zbierać cykle przed sezonem). `end` osobną kolumną
-- ułatwia zapytania zakresowe bez parsowania JSON.
CREATE TABLE IF NOT EXISTS dhw_cycles (
    start TEXT PRIMARY KEY,
    end TEXT NOT NULL,
    data TEXT NOT NULL
);

-- Estymaty końca grzania CWU (dhw_eta.py): każda opublikowana estymata + faktyczny koniec cyklu (dopisany po
-- jego zakończeniu) — z tego liczymy błąd i kalibrację. Czyszczone po CALIB_DAYS dniach.
CREATE TABLE IF NOT EXISTS dhw_eta_log (
    cycle_start TEXT NOT NULL,
    ts TEXT NOT NULL,
    predicted_end TEXT NOT NULL,
    remaining_min REAL NOT NULL,
    actual_end TEXT,
    reached INTEGER,
    PRIMARY KEY (cycle_start, ts)
);

-- Runy klimatyzacji na poddaszu (attic_runs.py): jeden wiersz na run, dane jako JSON (jak dhw_cycles).
CREATE TABLE IF NOT EXISTS attic_runs (
    start TEXT PRIMARY KEY,
    end TEXT NOT NULL,
    data TEXT NOT NULL
);

-- Runy podłogówki (heating_runs.py): jeden wiersz na run (working_mode == 2), dane jako JSON (jak attic_runs).
CREATE TABLE IF NOT EXISTS heating_runs (
    start TEXT PRIMARY KEY,
    end TEXT NOT NULL,
    data TEXT NOT NULL
);

-- Skład baterii po kroku pętli A (JSON origin→kwh/pln); ts lokalny jak `cycles.ts`.
CREATE TABLE IF NOT EXISTS battery_mix (
    ts TEXT PRIMARY KEY,
    mix TEXT NOT NULL
);

-- Ostatni policzony raport analizy (analysis.py), do pokazania bez ponownego liczenia LTS.
CREATE TABLE IF NOT EXISTS report_cache (
    name TEXT PRIMARY KEY,
    created TEXT NOT NULL,
    data TEXT NOT NULL
);

-- Doradca D2 (0.9.0): propozycje analizatorów. W D2 „zatwierdź/odrzuć” zapisuje tylko decyzję (trial=1) —
-- nic nie trafia do pompy. Ta sama para (analyzer, dedupe_key) w stanie 'oczekuje' jest aktualizowana, nie dublowana.
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    analyzer TEXT NOT NULL,          -- curve | dhw | anomaly
    dedupe_key TEXT NOT NULL,
    lens TEXT NOT NULL,              -- komfort | ekonomia | obie
    kind TEXT NOT NULL,              -- zmiana | test | alert (| eksperyment, cofnięcie — dawne, tylko w historii)
    param_key TEXT,                  -- klucz katalogu (catalog.py) albo NULL
    from_value REAL,
    to_value REAL,                   -- NULL = sam tekst (alert / parametr prowadzony przez automatyzację)
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL,          -- JSON: liczby, okno danych
    effects TEXT NOT NULL,           -- JSON: przewidywane skutki (komfort, zł/dobę, kWh)
    confidence TEXT NOT NULL,        -- niska | średnia | wysoka
    expires TEXT NOT NULL,
    status TEXT NOT NULL,            -- oczekuje | zatwierdzona | odrzucona | wygasła | zastąpiona
    decided_at TEXT,
    trial INTEGER NOT NULL DEFAULT 1,
    notified_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status, analyzer, dedupe_key);

-- Doradca D3a (0.12.0): testy uruchamiane przez usera (experiments.py). Wiersz powstaje przy Starcie; harmonogram
-- zamrożony w JSON [{at, value}], `step` = indeks następnego kroku (wartość oczekiwana = krok `step − 1`); potwierdzenia
-- zapisów są tylko w `pump_writes`.
CREATE TABLE IF NOT EXISTS tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,            -- w_toku | zakończony | przerwany
    started TEXT NOT NULL,
    ended TEXT,
    schedule TEXT NOT NULL,
    step INTEGER NOT NULL DEFAULT 0,
    baseline REAL NOT NULL,          -- wartość wyjściowa (powrót przy końcu i przerwaniu)
    result TEXT,
    abort_reason TEXT
);

-- Dziennik zapisów add-onu do pompy. `confirmed_at` = czas odczytu zgodnej wartości z ramki albo „brak potwierdzenia”.
CREATE TABLE IF NOT EXISTS pump_writes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    test_id INTEGER,
    entity_id TEXT NOT NULL,
    old REAL,
    new REAL NOT NULL,
    ok INTEGER NOT NULL,             -- HA przyjęło wywołanie usługi
    confirmed_at TEXT
);

-- 0.17.0: harmonogram taryfy z pv_roi (godzina lokalna 'YYYY-MM-DDTHH'); zostają też godziny przeszłe.
CREATE TABLE IF NOT EXISTS tariff_hours (
    hour TEXT PRIMARY KEY,
    tariff TEXT,
    zone TEXT,
    is_peak INTEGER NOT NULL,
    level TEXT,
    gross REAL NOT NULL,
    confidence TEXT,
    fetched_at TEXT NOT NULL
);
"""


def get_conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Kolumny dodane po 0.3.0 (pętla B steruje AC). Dokładane do istniejącej tabeli
# `cycles` bez utraty historii — SQLite nie ma `ADD COLUMN IF NOT EXISTS`.
_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("phase", "TEXT"),                # faza pętli B (patrz attic.py)
    ("ac_cmd_setpoint", "REAL"),      # ostatnia nastawa zlecona AC
    ("offset_c", "REAL"),             # uczony offset nastawy względem celu
    ("ac_power_w", "REAL"),
    ("window_open", "INTEGER"),
    ("door_open", "INTEGER"),
    ("wrote", "INTEGER"),             # czy w tym cyklu zapisano do AC
    ("attic_energy_kwh", "REAL"),     # energia AC w cyklu (całkowanie mocy)
    ("attic_cost_pln", "REAL"),       # koszt tej energii wg bieżącej ceny
    ("planned_start", "TEXT"),        # planowany start dogrzewania (ISO)
    ("presence", "INTEGER"),          # czujnik obecności: 1 jest / 0 brak / NULL nieznane
    ("vacant_min", "REAL"),           # minuty pustki liczone od początku okna pracy
    # Pętla A (0.6.0) — dane fazy cienia: z nich uczy się model podłogówki.
    ("water_temp_c", "REAL"),         # temperatura wody grzewczej (skraplacz)
    ("heating_active", "INTEGER"),    # pompa w trybie grzania (0/1/NULL)
    ("dhw_active", "INTEGER"),        # pompa robi CWU w tym kroku (0/1/NULL)
    ("energy_kwh", "REAL"),           # energia pompy w kroku wg licznika
    ("heat_kw", "REAL"),              # moc cieplna do domu (COP × moc), 0 poza grzaniem
    ("base_curve_c", "REAL"),         # równoważnik krzywej grzewczej teraz
    ("plan_setpoint_c", "REAL"),      # nastawa z planu aktywnego profilu (blok bieżący)
    ("model_err_c", "REAL"),          # błąd prognozy 1 kroku: zmierzone − przewidziane
    ("min_room_c", "REAL"),           # najzimniejszy pokój w strefach dziennych
    ("min_room_name", "TEXT"),
    # 0.7.0 — obserwacja natywnego mechanizmu (krzywa + ograniczona nastawa w pompie).
    ("water_setpoint_c", "REAL"),     # aktualny cel wody wg pompy (krzywa + przesunięcie + ograniczenie)
    ("curve_on", "INTEGER"),          # krzywa grzewcza włączona (0/1/NULL)
    ("reduced_active", "INTEGER"),    # wnioskowane: cel wody poniżej krzywej (0/1/NULL = nie wiadomo)
    ("curve_shift_c", "REAL"),        # 0.12.0 — przesunięcie krzywej (HC Parallel); skoki = wymuszenie do uczenia
    # 0.15.0 — skąd przyszła energia pompy w kroku (energy_source) i jej realny koszt.
    ("grid_kwh", "REAL"),             # z sieci (po cenie taryfy)
    ("battery_kwh", "REAL"),          # z baterii (po średnim koszcie energii w baterii)
    ("pv_kwh", "REAL"),               # z nadwyżki PV (po RCE)
    ("cost_pln", "REAL"),             # koszt kroku wg źródeł; NULL = brak liczników, wycena zegarowa
    ("rce_pln_kwh", "REAL"),
    ("battery_cost_pln_kwh", "REAL"), # średni koszt energii w baterii na początku kroku
    ("grid_import_kwh", "REAL"),      # pobór z sieci całego domu w kroku (KPI liczy szczyt godzinowo, jak baza z LTS)
)


_DROPPED_CYCLE_COLUMNS = ("baseline_cost_today_pln", "sim_cost_today_komfort_pln", "sim_cost_today_ekonomia_pln")


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(cycles)")}
    for name, decl in _ADDED_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE cycles ADD COLUMN {name} {decl}")
    # 0.20.3: kolumny symulowanego kosztu nie mają odbiorcy — jednokierunkowe usunięcie (idempotentne).
    for name in _DROPPED_CYCLE_COLUMNS:
        if name in existing:
            conn.execute(f"ALTER TABLE cycles DROP COLUMN {name}")
    # Streszczenia dobowe: 0.8.3 zmieniło jednostki backup (godziny -> minuty), 0.8.4 poprawiło doby bez zmiany licznika.
    # Przy podniesieniu wersji schematu stare streszczenia są kasowane, a backfill (ostatnie 7 dób) je odtwarza.
    row = conn.execute("SELECT value FROM settings WHERE key = 'summary_schema'").fetchone()
    if row is None or row["value"] != "3":
        conn.execute("DELETE FROM daily_summary")
        conn.execute("INSERT INTO settings (key, value) VALUES ('summary_schema', '3') "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
    _migrate_catalog_0_9_3(conn)
    _migrate_g13_range_0_22(conn)
    _migrate_g13_preheat_trip_0_22_4(conn)
    _migrate_testdefs_0_24(conn)
    # 0.14.0: „eksperyment” Doradcy zastąpiła propozycja testu — oczekujące stare znikają, historia zostaje.
    conn.execute("UPDATE proposals SET status = 'wygasła' WHERE kind = 'eksperyment' AND status = 'oczekuje'")
    conn.commit()


_TEST_DEFS_DDL = """
CREATE TABLE IF NOT EXISTS test_defs (
    key TEXT PRIMARY KEY,
    def_json TEXT NOT NULL,
    builtin INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL,
    updated TEXT NOT NULL
)
"""
_TESTS_ADDED_COLUMNS = ("def_key", "def_json", "arms_json")


def _migrate_testdefs_0_24(conn: sqlite3.Connection) -> None:
    """Definicje testów (E4): tabela `test_defs`, kolumny `tests.def_key/def_json/arms_json`, backfill starych wierszy
    wbudowaną definicją swojego `kind`. Idempotentna i addytywna (stara wersja nowe kolumny ignoruje)."""
    conn.execute(_TEST_DEFS_DDL)
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(tests)")}
    for name in _TESTS_ADDED_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE tests ADD COLUMN {name} TEXT")
    from .testkit.builtin import BUILTIN                 # późny import: testkit.* importuje experiments, a ten db
    for kind, defn in BUILTIN.items():
        conn.execute("UPDATE tests SET def_key = ?, def_json = ? WHERE kind = ? AND def_json IS NULL",
                     (kind, json.dumps(defn), kind))
    conn.commit()


# Klucze katalogu usunięte w 0.9.3 (anty-legionella poza add-onem) albo przepięte na inną encję (`backup_heater`:
# alias switch → select slotu 50). Ich „ostatnio widziany stan” nie ma sensu dla nowej encji.
_DROPPED_KEYS = ("anti_leg_program", "anti_leg_setpoint", "anti_leg_duration", "anti_leg_finish")
_REPOINTED_KEYS = ("backup_heater",)


def _migrate_catalog_0_9_3(conn: sqlite3.Connection) -> None:
    if get_setting(conn, "catalog_schema") == 2:
        return
    managed = get_setting(conn, "advisor_managed_keys")
    if isinstance(managed, str):
        kept = [k.strip() for k in managed.split(",") if k.strip() and k.strip() not in _DROPPED_KEYS]
        set_setting(conn, "advisor_managed_keys", ",".join(kept))
    seen = get_setting(conn, "catalog_last_seen")
    if isinstance(seen, dict):
        set_setting(conn, "catalog_last_seen",
                    {k: v for k, v in seen.items() if k not in _DROPPED_KEYS + _REPOINTED_KEYS})
    set_setting(conn, "catalog_schema", 2)


def seed_from_options(conn: sqlite3.Connection, options: dict[str, Any]) -> None:
    """Zasila `settings` z options.json TYLKO dla kluczy, które jeszcze nie
    istnieją w bazie — kolejne starty add-onu nie nadpisują tego, co user
    zmienił w UI (ten sam wzorzec co fuel_tracker/settingsm.seed_from_options)."""
    cur = conn.cursor()
    for key, value in options.items():
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )
    conn.commit()


def _migrate_g13_range_0_22(conn: sqlite3.Connection) -> None:
    """0.22: pompa przyjmuje przesunięcie krzywej tylko −3…+3 — zapisane opcje G13 poza zakresem są obcinane."""
    if get_setting(conn, "g13_range_schema") == 1:
        return
    for key in ("g13_peak_peak_shift", "g13_peak_preheat_shift"):
        value = get_setting(conn, key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not -3 <= value <= 3:
            clipped = max(-3, min(3, value))
            logger.warning("Opcja %s = %s poza zakresem −3…3, zapisano %s", key, value, clipped)
            set_setting(conn, key, clipped)
    set_setting(conn, "g13_range_schema", 1)


def _migrate_g13_preheat_trip_0_22_4(conn: sqlite3.Connection, today: date | None = None) -> None:
    """0.22.4: bezpiecznik G13 działa dopiero od szczytu — zadziałanie z dzisiejszego dogrzewania (stara logika) nie
    blokuje już trybu do północy. Jednorazowo czyści dzisiejszy stan bezpiecznika; wcześniejsze doby zeruje nowa doba."""
    if get_setting(conn, "g13_preheat_trip_schema") == 1:
        return
    st = get_setting(conn, "g13_peak_state")
    today_s = (today or date.today()).isoformat()
    if isinstance(st, dict) and st.get("tripped") and st.get("day") == today_s:
        st.update(tripped=False, cold_since=None, trips=[d for d in st.get("trips") or [] if d != today_s])
        st.pop("trip_room", None)
        set_setting(conn, "g13_peak_state", st)
        logger.warning("Szczyt G13: wyczyszczono dzisiejsze zadziałanie bezpiecznika (0.22.4)")
    set_setting(conn, "g13_preheat_trip_schema", 1)


def get_setting(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return row["value"]


def get_all_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in conn.execute("SELECT key, value FROM settings"):
        try:
            out[row["key"]] = json.loads(row["value"])
        except (TypeError, ValueError):
            out[row["key"]] = row["value"]
    return out


def settings_float(settings: dict, key: str, default: float) -> float:
    """Opcja liczbowa; brak albo `None` (po wyczyszczeniu pola w Opcjach) = wartość domyślna."""
    value = settings.get(key)
    return default if value is None else float(value)


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value)),
    )
    conn.commit()


def delete_setting(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    conn.commit()


def insert_cycle(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    cols = ("ts", "loop", "active_profile", "tariff_peak", "price_pln_kwh",
            "outdoor_temp_c", "indoor_temp_c", "setpoint_komfort",
            "setpoint_ekonomia", "coefficient",
            "write_enabled", *(name for name, _ in _ADDED_COLUMNS))
    placeholders = ", ".join("?" for _ in cols)
    conn.execute(
        f"INSERT INTO cycles ({', '.join(cols)}) VALUES ({placeholders})",
        tuple(row.get(c) for c in cols),
    )
    conn.commit()


def insert_battery_mix(conn: sqlite3.Connection, ts: str, mix: dict[str, Any]) -> None:
    conn.execute("INSERT OR REPLACE INTO battery_mix (ts, mix) VALUES (?, ?)", (ts, json.dumps(mix)))
    conn.commit()


def load_battery_mix(conn: sqlite3.Connection, start_iso: str, end_iso: str) -> list[tuple[str, dict]]:
    """Skład baterii z `battery_mix` w [start_iso, end_iso] (czas lokalny jak `cycles.ts`), rosnąco."""
    rows = conn.execute("SELECT ts, mix FROM battery_mix WHERE ts >= ? AND ts <= ? ORDER BY ts",
                        (start_iso, end_iso)).fetchall()
    return [(r["ts"], json.loads(r["mix"])) for r in rows]


def latest_cycle(conn: sqlite3.Connection, loop: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM cycles WHERE loop = ? ORDER BY id DESC LIMIT 1",
        (loop,),
    ).fetchone()


def recent_cycles(conn: sqlite3.Connection, loop: str, limit: int = 200) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM cycles WHERE loop = ? ORDER BY id DESC LIMIT ?",
        (loop, limit),
    ).fetchall()


def attic_now(conn: sqlite3.Connection):
    """Bieżący stan pętli B: wynik ostatniego cyklu (także niezapisanego jako wiersz), inaczej ostatni wiersz."""
    row = latest_cycle(conn, "attic")
    last = get_setting(conn, "attic_last_result")
    if last and (row is None or last["ts"] >= row["ts"]):
        return {**dict.fromkeys(row.keys() if row else ()), **last}
    return row


def attic_today_totals(conn: sqlite3.Connection, day_prefix: str) -> dict[str, float]:
    """Energia (kWh) i koszt (PLN) AC poddasza od północy — suma przyrostów cykli."""
    row = conn.execute(
        "SELECT COALESCE(SUM(attic_energy_kwh), 0) AS kwh, "
        "COALESCE(SUM(attic_cost_pln), 0) AS pln "
        "FROM cycles WHERE loop = 'attic' AND ts LIKE ?", (f"{day_prefix}%",)).fetchone()
    pending = get_setting(conn, "attic_pending") or {}          # cykle jeszcze niezapisane jako wiersz
    if not str(pending.get("ts", "")).startswith(day_prefix):
        pending = {}
    return {"kwh": float(row["kwh"]) + pending.get("kwh", 0.0), "pln": float(row["pln"]) + pending.get("pln", 0.0)}


def load_json_range(conn, table: str, start_utc, end_utc) -> list[dict]:
    """Rekordy JSON (`data`) z `table` ze `start` w [start_utc, end_utc) (UTC ISO), rosnąco. Tylko odczyt;
    `table` to stała modułu wywołującego."""
    rows = conn.execute(f"SELECT data FROM {table} WHERE start >= ? AND start < ? ORDER BY start",
                        (start_utc.isoformat(), end_utc.isoformat())).fetchall()
    return [json.loads(r["data"]) for r in rows]
