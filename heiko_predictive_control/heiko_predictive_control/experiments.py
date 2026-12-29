"""Doradca D3a (0.12.0): testy uruchamiane przez usera — JEDYNY moduł pętli Heiko z zapisem do pompy.

Start testu = zgoda usera na cały, z góry pokazany harmonogram; potem add-on sam wykonuje kroki (`tick` co 5 min).
Twarde granice: zapis wyłącznie `number.set_value` na przesunięciu krzywej (zakres ±3, krok ≤ 1) albo — od 0.16.0 —
na parze czas pracy/postoju pompy obiegowej P0 (tylko pary 1/6 i 5/5) albo — H4, poza testami, `write_setting` po akceptacji
propozycji Doradcy — na opóźnieniu grzałki AH (slot 52: 20–60 min, wielokrotność 5, krok ≤ 5), jeden test naraz, główny wyłącznik `heiko_enabled`. Zabezpieczenia: potwierdzenie zapisu z ramki pompy (10 min), ręczna zmiana wygrywa
(test przerwany, nic nie nadpisujemy), komfort (najzimniejszy pokój < minimum > 30 min → powrót), restart add-onu
w trakcie testu: po przerwie ≤ 30 min test jest wznawiany, jeśli pompa pokazuje oczekiwaną wartość (`note_boot`,
`recover_on_start`, `tick`), a po dłuższej — powrót do wartości wyjściowej. Niezależny watchdog jest w HA (heartbeat > 45 min → przesunięcie 0) tylko dla przesunięcia krzywej — zawieszone 5/5
to ok. 15 W, bez ryzyka. Od 0.22.0 `_write_mode` wywołuje też usługę `heiko_heatpump.set_mode` (tylko `dhw`/`auto`) dla `tail_cut`."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from . import catalog, comfort, db as dbm, floor_learn, g13_peak, ha_client, live, summaries, tariff_feed, vacation
from .cycle import curve_shift_entity
from .testkit.p0_weather import HIGH_CONF_MIN_DAYS

logger = logging.getLogger(__name__)

ALLOWED_ENTITY_SUFFIX = "heating_curve_parallel_shift"      # zapis tylko na encję przesunięcia krzywej (sprawdzane w _write)
ALLOWED_SERVICE = ("number", "set_value")
DHW_SUFFIX = "dhw_setpoint"                  # nastawa CWU (tryb urlopowy); NIE łapie anti_legionella_setpoint (endswith)
DHW_MIN, DHW_MAX = 25, 60
SHIFT_MIN, SHIFT_MAX, MAX_STEP = -3, 3, 1
G13_MAX_STEP = 2 * SHIFT_MAX               # tryb Szczyt G13: skok w całym zakresie ±3 (tylko przesunięcie krzywej, przez `_write`)
# Pompa obiegowa P0 (test p0_ab): zapis tylko na dwóch encjach i tylko wartości z dwóch dozwolonych par (praca, postój).
# Wartości pojedynczych zapisów (1/5 i 5/6) wynikają z par, więc kolejność zapisu nigdy nie daje postoju < 5 min.
P0_PAIRS = ((1.0, 6.0), (5.0, 5.0))
P0_RUN_SUFFIX, P0_STOP_SUFFIX = "circulation_pump_p0_run_time", "circulation_pump_p0_stop_time"
P0_DAYS = 6                                # A B A B A B, zmiana o północy
P0_MIN_GAIN_C = 0.3                        # 5/5 wygrywa, gdy średni rozrzut stref w standby jest niższy o tyle
P0_AVG_TOLERANCE_C = 0.1                   # „średnia stref nie spada” z tolerancją szumu pomiaru
P0_WEATHER_BAND_C = 3.0                    # różnica średniej temp. zewn. wariantów, powyżej której pewność jest niska
MODE_SERVICE = ("heiko_heatpump", "set_mode")   # tail_cut: tryb pracy pompy (zapis tylko przez `_write_mode`)
MODE_CODES = {"dhw": 3, "auto": 4}                # dozwolone tryby → kod `raw_value` sensora mode_setting
MODE_WRITE_ID = "heiko_heatpump.set_mode"         # `pump_writes.entity_id` zapisów trybu
SLOT52_SUFFIX = "backup_source_start_delay"   # H4: opóźnienie grzałki AH (slot 52), zapis tylko po akceptacji propozycji w Doradcy
SLOT12_B = 60                              # wariant B testu slot12_ab (górna granica zakresu pompy 5–60 min)
SLOT12_SUFFIX = "max_compressor_run_time_at_min_speed"   # slot 12: max czas pracy sprężarki na min. obrotach (min), tylko test slot12_ab
CONFIRM_MIN = 10
READ_LOST_MIN = 30                          # brak odczytu sterowanej encji dłużej — przerwanie testu z przywróceniem
READ_LOST_KEY = "test_read_lost"            # `settings`: {test_id, since} — pierwszy brak odczytu (przeżywa restart)
RESTORE_RETRY_MIN = 60                      # limit ponawiania niepotwierdzonego przywrócenia
FINAL_NOTIFY_MIN = 120                     # tyle ponawiamy niedostarczony komunikat końcowy o przywracaniu
PENDING_RESTORE_KEY = "test_pending_restore"    # `settings`: {test_id, since, after_id} — przywrócenie pilnowane w `tick`
RESTART_MAX_GAP_MIN = 30                    # dłuższa przerwa w działaniu add-onu — bez wznawiania testu z zapisami
ALIVE_KEY = "test_alive"                    # `settings`: {test_id, at} — ostatni `tick` testu z zapisami
RESUME_KEY = "test_resume"                  # `settings`: {test_id, from, boot} — restart do zweryfikowania w `tick`
GAPS_KEY = "test_gaps"                      # `settings`: {test_id, gaps: [[od, do]]} — przerwy wznowionego testu (do wyniku)
# Integracja heiko_heatpump po `set_value` od razu pokazuje nową wartość (optymistycznie), a odczyt z ramki pompy
# (`Curve_Parallel`, odpytanie co 60 s) zastępuje ją dopiero później — wcześniejsza zgodność nic nie potwierdza.
FRAME_DELAY_MIN = 2
NO_CONFIRMATION = "brak potwierdzenia"
CORRUPT_DEF = "uszkodzona definicja testu"
SUPERSEDED = "zastąpiony"                  # niepotwierdzony zapis, po którym przyszedł następny (np. powrót po przerwaniu)
RUNNING, DONE, ABORTED = "w_toku", "zakończony", "przerwany"

INERTIA_WINDOWS = ((6, 12), (15, 21))     # domyślne godziny −1 w dobie roboczej (skok 6 h, powrót 3 h / 9 h) — gdy feed nie zna doby
INERTIA_MIN_WINDOW_H = 2                  # okno z feedu: odcinek drogich godzin [s, e) -> skok o s, powrót o e−1, min. tyle godzin
INERTIA_DAYS = 3

RESTART_CONDITION = (f"restart add-onu z przerwą ponad {RESTART_MAX_GAP_MIN} min albo z przepadłymi ≥ 2 krokami "
                     "harmonogramu — powrót do wartości wyjściowej")

ABORT_CONDITIONS = (
    "przycisk „Przerwij” — powrót do wartości wyjściowej",
    "najzimniejszy pokój poniżej minimum komfortu dłużej niż 30 min — powrót i powiadomienie",
    f"pompa nie potwierdzi zapisu w {CONFIRM_MIN} min — powrót i powiadomienie",
    f"brak odczytu nastawy dłużej niż {READ_LOST_MIN} min — powrót i powiadomienie",
    "ręczna zmiana przesunięcia (panel, HA) — test przerwany, add-on niczego nie nadpisuje",
    RESTART_CONDITION,
    "add-on nie melduje się > 45 min — automatyzacja w HA ustawia przesunięcie 0",
)

P0_ABORT_CONDITIONS = (
    "przycisk „Przerwij” — powrót do wartości wyjściowej",
    "najzimniejszy pokój poniżej minimum komfortu dłużej niż 30 min — powrót i powiadomienie",
    f"pompa nie potwierdzi zapisu w {CONFIRM_MIN} min — powrót i powiadomienie",
    f"brak odczytu nastawy dłużej niż {READ_LOST_MIN} min — powrót i powiadomienie",
    "ręczna zmiana czasu pracy lub postoju P0 (panel, HA) — test przerwany, add-on niczego nie nadpisuje",
    RESTART_CONDITION,
)

OVERLAY_ABORT_CONDITIONS = (                       # test bez `writes`: kończy go tylko to (`_tick_overlay`)
    "przycisk „Przerwij” — test się kończy, wracają ustawienia z Opcji",
    "błąd obliczenia wyniku na koniec — test oznaczony jako przerwany",
    "zimny pokój, ręczna zmiana nastaw i restart add-onu nie przerywają testu; zabezpieczenia włączonych trybów "
    "działają jak zwykle",
)

SINGLE_TARGETS = {"slot52": "backup_start_delay", "dhw": "dhw_setpoint",
                  "slot12": "low_freq_run_duration"}                          # cel testu → klucz katalogu encji
TARGET_SUFFIXES = {"curve": (ALLOWED_ENTITY_SUFFIX,), "p0": (P0_RUN_SUFFIX, P0_STOP_SUFFIX), "slot52": (SLOT52_SUFFIX,),
                   "dhw": (DHW_SUFFIX,), "slot12": (SLOT12_SUFFIX,)}          # cel → sufiksy encji, do których pisze
TARGET_PARAM = {"curve": "curve_shift", "slot52": "slot52", "dhw": "dhw", "slot12": "slot12"}   # cel → nazwa nastawy w `PUMP_PARAMS`
TARGET_WHAT = {"curve": "przesunięcia", "p0": "nastawy P0", "slot52": "opóźnienia AH (slot 52)", "dhw": "nastawy CWU",
               "slot12": "maks. czasu sprężarki na min. obrotach (slot 12)"}
TARGET_WHAT_ACC = {"curve": "przesunięcie", "p0": "nastawę P0", "slot52": "opóźnienie AH (slot 52)", "dhw": "nastawę CWU",
                   "slot12": "maks. czas sprężarki na min. obrotach (slot 12)"}
TARGET_UNIT = {"slot12": " min", "slot52": " min", "dhw": " °C"}      # jednostka nastawy w tekstach

_lock = threading.Lock()                   # tick z harmonogramu i przyciski z UI nie mogą się przeplatać


@dataclass(frozen=True)
class Kind:
    key: str
    title: str
    curve_on: bool                         # wymagany stan krzywej grzewczej
    description: str
    measure: str
    target: str = "curve"                  # co zapisuje test: "curve" (przesunięcie krzywej) albo "p0" (para praca/postój)


KINDS = {k.key: k for k in (
    Kind("zapis", "Test zapisu (poza sezonem)", False,
         "Przesunięcie krzywej +1 na 10 min i powrót. Przy wyłączonej krzywej nie zmienia grzania — sprawdza tylko, "
         "czy zapis z HA dociera do pompy.",
         f"oba zapisy potwierdzone z ramki pompy w ≤ {CONFIRM_MIN} min"),
    Kind("bezwladnosc", "Bezwładność −1", True,
         f"Przesunięcie krzywej −1 w oknach {', '.join(f'{a}–{b}' for a, b in INERTIA_WINDOWS)} przez "
         f"{INERTIA_DAYS} doby robocze, poza oknami powrót. Uczy model, jak szybko dom stygnie i się nagrzewa.",
         f"≥ {floor_learn.EXCITATION_MIN_TRANSITIONS} przejść i średni spadek celu wody ≥ "
         f"{floor_learn.EXCITATION_MIN_DROP_C:g}°C; potem dopasowanie modelu (zidentyfikowany: RMSE ≤ 0,5°C)"),
    Kind("p0_ab", "Pompa obiegowa P0: 1/6 vs 5/5", True,
         f"{P0_DAYS} doby na przemian: czas pracy/postoju P0 1/6 i 5/5 (zmiana o północy, ostatnia doba wraca do wartości "
         "wyjściowej). Mierzy, czy 5/5 wyrównuje temperatury pokoi i ile kosztuje. Zapisuje tylko te dwie pary; "
         "start dopiero po teście „Bezwładność −1”.",
         f"werdykt: 5/5 wygrywa, gdy średni rozrzut stref w standby jest niższy o ≥ {P0_MIN_GAIN_C:g}°C, a średnia stref nie "
         f"spada; wynik z kWh/dobę i pewnością (niska, gdy średnia temp. zewn. wariantów różni się > {P0_WEATHER_BAND_C:g}°C albo dób na wariant jest "
         f"mniej niż {HIGH_CONF_MIN_DAYS} — ten test daje {P0_DAYS // 2})",
         target="p0"),
)}


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _fmt(value) -> str:
    """Wartość nastawy do komunikatów: przesunięcie „1” albo para P0 „5/5”."""
    return "/".join(f"{v:g}" for v in value) if isinstance(value, tuple) else f"{value:g}"


def _definition(kind) -> dict:
    """Definicja testu: słownik albo dawny `Kind` (→ wbudowana definicja tego samego klucza)."""
    if isinstance(kind, Kind):
        from .testkit.builtin import BUILTIN            # późny import: testkit.* importuje ten moduł
        return BUILTIN[kind.key]
    return kind


def _after_missing(conn, defn: dict) -> str | None:
    """Tytuł pierwszego testu z `requires.after`, który nie ma zakończonego przebiegu (None = wszystkie są)."""
    from .testkit import defs
    for key in (defn.get("requires") or {}).get("after") or []:
        if conn.execute("SELECT 1 FROM tests WHERE kind = ? AND status = ? LIMIT 1", (key, DONE)).fetchone() is None:
            return (defs.usable(conn, key) or {}).get("title") or key
    return None


def _plan_def(defn: dict, settings: dict, now: datetime, shift: float | None, curve_on: bool | None, running,
              is_workday, p0: tuple | None = None, after_missing: str | None = None, feed=None,
              single: float | None = None, g13_state: dict | None = None, restore_pending: bool = False):
    """Harmonogram (format `tests.schedule`), doby wariantów i ewentualna blokada Startu — to samo dla podglądu w UI
    i dla samego Startu. `g13_state` = stan trybu Szczyt G13 (tylko dla testu krzywej: trzymane przesunięcie)."""
    from .testkit import engine, schema
    errors = schema.validate(defn)
    if errors:
        return [], {}, f"definicja testu niepoprawna: {errors[0]}"
    target, target_error = engine.writes_target(defn)
    if target_error:
        return [], {}, target_error
    req = defn.get("requires") or {}
    writes = engine.has_writes(defn)
    if req.get("heiko_enabled", True) and not settings.get("heiko_enabled"):
        reason = "zapis do pompy wyłączony (Opcje → „Sterowanie aktywne (Heiko)”)"
    elif settings.get("g13_peak_enabled") and not writes and "g13_peak" not in (defn.get("coexist") or []):
        reason = "wyłącz tryb Szczyt G13 (Opcje), żeby uruchomić test"
    elif vacation.is_active(settings, now.date()):
        reason = "wyłącz tryb urlopowy (Opcje), żeby uruchomić test"
    elif running is not None:
        reason = "inny test jest w toku"
    elif restore_pending:
        reason = "trwa przywrócenie wartości wyjściowej po poprzednim teście — poczekaj na jego zakończenie"
    elif target == "p0" and p0 is None:
        reason = "nie mogę odczytać czasu pracy i postoju pompy obiegowej P0"
    elif target == "curve" and shift is None:
        reason = "nie mogę odczytać przesunięcia krzywej"
    elif target in SINGLE_TARGETS and single is None:
        reason = f"nie mogę odczytać {TARGET_WHAT[target]}"
    elif target == "slot12" and single >= SLOT12_B:
        reason = f"{TARGET_WHAT[target].capitalize()} już wynosi {_fmt(single)} min — test porównuje wartość wyjściową z {SLOT12_B} min"
    elif req.get("curve_on") is not None and curve_on is None:
        reason = "nie wiem, czy krzywa grzewcza jest włączona (encja przełącznika w Opcjach)"
    elif req.get("curve_on") is not None and curve_on != req["curve_on"]:
        reason = f"wymaga {'włączonej' if req['curve_on'] else 'wyłączonej'} krzywej grzewczej"
    elif after_missing:
        reason = f"najpierw zakończ test „{after_missing}”"
    elif target == "p0" and p0 not in P0_PAIRS:
        reason = f"P0 ma teraz {_fmt(p0)} — test porównuje tylko {' i '.join(_fmt(p) for p in P0_PAIRS)}"
    elif not settings.get("pump_energy_entity") and engine._measure_names(defn) & {"kwh_day", "kwh_hdd"}:
        reason = "test mierzy zużycie energii — ustaw licznik energii pompy (Opcje → pump_energy_entity)"
    else:
        reason = None
    if target == "p0":
        base, legacy_base = {"p0_run": (p0 or P0_PAIRS[0])[0], "p0_stop": (p0 or P0_PAIRS[0])[1]}, p0 or P0_PAIRS[0]
    elif target in SINGLE_TARGETS:
        legacy_base = single if single is not None else 0.0
        base = {TARGET_PARAM[target]: legacy_base}
    else:
        legacy_base = shift if shift is not None else 0.0
        base = {"curve_shift": legacy_base} if target == "curve" else {}
    steps, arms = engine.plan(defn, base, now, is_workday, feed)
    if reason is None and target is not None:
        reason = engine.validate_steps(steps, legacy_base, TARGET_PARAM.get(target, "curve_shift"))
    if reason is None and target == "curve" and steps:
        reason = _g13_curve_conflict(steps, settings, shift, feed, g13_state or {})
    elif reason is None and writes and "g13_peak" not in (defn.get("coexist") or []):
        reason = _g13_holds_shift(settings, shift, g13_state or {})          # test wstrzyma G13 bez powrotu do bazowego
    if reason is None and not arms:
        reason = "w najbliższym czasie nie ma doby, w której test mógłby ruszyć"
    return steps, arms, reason


def _g13_holds_shift(settings: dict, shift: float | None, g13_state: dict) -> str | None:
    """Blokada Startu, gdy włączony tryb Szczyt G13 trzyma przesunięcie różne od bazowego: test z zapisem wstrzymuje
    tryb (`g13_yield_test`), który nie wróciłby wtedy do bazowego przez cały czas testu."""
    from . import g13_exec                              # późny import: g13_exec importuje ten moduł
    base = g13_state.get("base")
    if g13_exec.active(settings) and base is not None and shift is not None and abs(shift - base) >= 0.05:
        return (f"Szczyt G13 trzyma teraz przesunięcie {shift:g} (bazowe {base:g}) — poczekaj na powrót albo wyłącz "
                "tryb (Opcje)")
    return None


def _g13_curve_conflict(steps: list[dict], settings: dict, shift: float | None, feed, g13_state: dict) -> str | None:
    """Test krzywej przy włączonym trybie Szczyt G13: blokada, gdy G13 trzyma przesunięcie różne od bazowego albo test
    zachodzi na okno G13 `[preheat_from:00, end:00)` (dwóch pisarzy krzywej). Inne cele nie piszą krzywej."""
    from . import g13_exec                              # późny import: g13_exec importuje ten moduł
    if not g13_exec.active(settings):
        return None
    if held := _g13_holds_shift(settings, shift, g13_state):
        return held
    first = datetime.fromisoformat(steps[0]["at"])
    last = datetime.fromisoformat(steps[-1]["at"]) + timedelta(minutes=CONFIRM_MIN)
    for offset in range((last.date() - first.date()).days + 1):
        day = first.date() + timedelta(days=offset)
        window = g13_peak.window_from_feed(feed, day) if feed is not None else None
        if window is None:
            return f"nie znam okna Szczytu G13 na {day:%d.%m} (brak harmonogramu taryfy) — wyłącz tryb (Opcje)"
        if window.empty:
            continue
        midnight = datetime.combine(day, time())
        if first < midnight + timedelta(hours=window.end) and last > midnight + timedelta(hours=window.preheat_from):
            return (f"test zachodzi na okno Szczytu G13 ({window.preheat_from:02d}:00–{window.end:02d}:00) — "
                    "uruchom go poza oknem albo wyłącz tryb (Opcje)")
    return None


def _plan(kind, settings: dict, now: datetime, shift: float | None, curve_on: bool | None, running,
          is_workday, p0: tuple | None = None, d4b_done: bool = True, feed=None) -> tuple[list[dict], str | None]:
    """Skrót dla `_plan_def`: (harmonogram, blokada). `kind` = definicja albo `Kind`; `d4b_done=False` = nie spełniono
    `requires.after`."""
    defn = _definition(kind)
    missing = None if d4b_done else ((defn.get("requires") or {}).get("after") or ["inny test"])[0]
    steps, _, reason = _plan_def(defn, settings, now, shift, curve_on, running, is_workday, p0, missing, feed)
    return steps, reason


def _read(settings: dict, get_state, get_numeric) -> tuple[float | None, bool | None]:
    curve = (get_state(settings.get("heiko_curve_switch_entity") or "") or {}).get("state")
    return get_numeric(curve_shift_entity(settings)), live._as_bool(curve)


def single_entity(target: str | None, settings: dict) -> str | None:
    """Encja jedynej nastawy testu: przesunięcie krzywej (z Opcji) albo slot52/dhw rozwiązane z listy stanów HA po
    sufiksie z katalogu (None, gdy encji nie ma)."""
    if target == "curve":
        return curve_shift_entity(settings)
    key = SINGLE_TARGETS.get(target)
    return catalog.resolve_params(ha_client.get_all_states() or []).get(key) if key else None


def _read_single(target: str | None, settings: dict, get_numeric) -> float | None:
    entity = single_entity(target, settings)
    return get_numeric(entity) if entity else None


def p0_entities(settings: dict) -> tuple[str, str] | None:
    """(czas pracy, czas postoju) P0 rozwiązane z listy stanów HA po sufiksie z katalogu (prefiks obszaru bywa różny)."""
    ids = catalog.resolve_params(ha_client.get_all_states() or [])
    run, stop = ids.get("p0_run_time"), ids.get("p0_stop_time")
    return (run, stop) if run and stop else None


def _read_p0(settings: dict, get_numeric) -> tuple[float, float] | None:
    entities = p0_entities(settings)
    pair = tuple(get_numeric(e) for e in entities) if entities else None
    return pair if pair and None not in pair else None


def running_test(conn):
    return conn.execute("SELECT * FROM tests WHERE status = ? ORDER BY id DESC LIMIT 1", (RUNNING,)).fetchone()


def writing_test(conn):
    """Test w toku, który zapisuje do pompy (jego zamrożona definicja ma `writes`; brak `def_json` = stary wiersz, tak).
    Test samych nakładek nie wyłącza G13/tail_cut/urlopu i restart add-onu go nie dotyczy. Tryb Szczyt G13 pyta
    o `g13_yield_test` (opt-in `coexist` dla zapisów innych niż krzywa); tail_cut i urlop — o to."""
    from .testkit import engine
    test = running_test(conn)
    if test is None or test["def_json"] is None:
        return test
    defn = engine.frozen_def(test)
    return test if defn.get("corrupt") or engine.has_writes(defn) else None   # uszkodzona: jak test z zapisem


def restore_pending(conn, target: str) -> bool:
    """Trwa przywracanie po teście o celu `target` — tryby piszące tę nastawę czekają jak przy teście w toku."""
    pending = dbm.get_setting(conn, PENDING_RESTORE_KEY)
    if not pending:
        return False
    test = conn.execute("SELECT * FROM tests WHERE id = ?", (pending["test_id"],)).fetchone()
    return test is not None and _target(test) == target


def read_g13_state(conn) -> dict:
    """Stan trybu Szczyt G13 z bazy (`{}` = brak albo uszkodzony — wtedy ostrzeżenie w logu)."""
    from . import g13_exec                              # późny import: g13_exec importuje ten moduł
    state = dbm.get_setting(conn, g13_exec.STATE_KEY)
    if state and not isinstance(state, dict):
        logger.warning("stan trybu Szczyt G13 (%s) jest uszkodzony — pomijam go przy sprawdzaniu Startu testu",
                       g13_exec.STATE_KEY)
        return {}
    return state or {}


def g13_yield_test(conn):
    """Test, na czas którego tryb Szczyt G13 pauzuje: `writing_test`, chyba że to test z zapisem innym niż przesunięcie
    krzywej i definicją z `coexist: ["g13_peak"]` (opt-in — G13 działa równolegle, nie piszą tej samej nastawy)."""
    from .testkit import engine
    test = writing_test(conn)
    if test is None or test["def_json"] is None:
        return test
    return test if _holds_g13(engine.frozen_def(test)) else None


def def_title(test) -> str:
    """Tytuł testu z zamrożonej definicji; bez niego tytuł wbudowanego albo klucz (powiadomienia: `_title`)."""
    from .testkit import engine
    kind = KINDS.get(test["kind"])
    return engine.frozen_def(test).get("title") or (kind.title if kind else test["kind"])


def _holds_g13(defn: dict) -> bool:
    """Czy test z zapisem o tej definicji wstrzymuje Szczyt G13 (opis w `g13_yield_test`)."""
    from .testkit import engine
    return (bool(defn.get("corrupt")) or engine.writes_target(defn)[0] not in ("p0", *SINGLE_TARGETS)
            or "g13_peak" not in (defn.get("coexist") or []))


def paused_modes(defn: dict, settings: dict) -> list[str]:
    """Włączone tryby, które staną na czas testu o tej definicji; test bez zapisów nie zatrzymuje niczego."""
    from . import g13_exec, tail_cut                    # późny import: oba importują ten moduł
    from .testkit import engine
    if not engine.has_writes(defn):
        return []
    modes = ["Szczyt G13"] if g13_exec.active(settings) and _holds_g13(defn) else []
    return modes + (["odcinanie ogona"] if tail_cut.active(settings) else [])


def plan_end(defn: dict, schedule: list[dict], arms: dict[str, str]) -> str | None:
    """Koniec testu: ostatni krok planu, a bez zapisów — `engine.end_at`."""
    from .testkit import engine
    if schedule:
        return schedule[-1]["at"]
    end = engine.end_at(defn, arms)
    return None if end is None else end.isoformat(timespec="seconds")


def pause_info(defn: dict, settings: dict, schedule: list[dict], arms: dict[str, str]) -> dict:
    """Pola `pauses` i `pauses_until` karty testu i podglądu definicji."""
    pauses = paused_modes(defn, settings)
    return {"pauses": pauses, "pauses_until": plan_end(defn, schedule, arms) if pauses else None}


def _step_value(step: dict):
    """Wartość kroku harmonogramu; dla P0 para (praca, postój)."""
    return (step["value"], step["stop"]) if "stop" in step else step["value"]


def _expected(test):
    """Ostatnia wartość zlecona przez test (krok wykonany = zapisany albo już zgodny); dla P0 para (praca, postój)."""
    schedule = json.loads(test["schedule"])
    step = schedule[test["step"] - 1] if test["step"] else None
    if schedule and "stop" in schedule[-1]:
        return (step["value"], step["stop"]) if step else (test["baseline"], schedule[-1]["stop"])
    return step["value"] if step else test["baseline"]


def _last_writes(conn, test) -> list:
    """Zapisy ostatniego kroku (dla P0 dwa — z tą samą chwilą)."""
    return conn.execute("SELECT * FROM pump_writes WHERE test_id = ? AND ts = (SELECT ts FROM pump_writes "
                        "WHERE test_id = ? ORDER BY id DESC LIMIT 1) ORDER BY id", (test["id"], test["id"])).fetchall()


def _as_dict(conn, row) -> dict:
    d = dict(row)
    d["schedule"] = json.loads(d["schedule"])
    d["arms_by_day"] = json.loads(d.get("arms_json") or "{}")     # test z nakładką nie ma kroków, tylko doby wariantów
    d["result"] = json.loads(d["result"]) if d["result"] else None
    d["expected"] = _expected(row)
    d["target"] = _target(row)                         # curve | p0 | slot52 | dhw | None — jednostka wartości w UI
    if isinstance(d["expected"], tuple):               # P0: osobno wartość i postój, żeby UI pokazał „5/5”
        d["expected"], d["expected_stop"] = d["expected"]
        d["baseline_stop"] = d["schedule"][-1]["stop"]
    pending = [w["ts"] for w in _last_writes(conn, row) if w["confirmed_at"] is None] if row["status"] == RUNNING else []
    d["pending_since"] = pending[0] if pending else None
    return d


def _inertia_tests(conn):
    """Zakończone testy „Bezwładność” od najnowszego, z rozpakowanym wynikiem."""
    for row in conn.execute("SELECT id, started, ended, result FROM tests WHERE kind = 'bezwladnosc' AND status = ? "
                            "ORDER BY id DESC", (DONE,)):
        yield row, json.loads(row["result"] or "{}")


def last_inertia_start(conn, now: datetime, days: int = 14) -> str | None:
    """`started` ostatniego zakończonego testu „Bezwładność”, jeśli skończył się w ostatnich `days` dniach."""
    for row, _ in _inertia_tests(conn):
        if row["ended"] and datetime.fromisoformat(row["ended"]) >= now - timedelta(days=days):
            return row["started"]
        return None
    return None


def inertia_done_recently(conn, now: datetime, days: int = 30) -> bool:
    """Czy w ostatnich `days` dniach skończył się test „Bezwładność” z dostatecznym wymuszeniem."""
    return any((r.get("excitation") or {}).get("sufficient") and row["ended"]
               and datetime.fromisoformat(row["ended"]) >= now - timedelta(days=days)
               for row, r in _inertia_tests(conn))


def recheck_inertia(conn, settings: dict, now: datetime) -> bool:
    """Jednorazowe przeliczenie ostatniego testu „Bezwładność” na jego oknie (naprawa wyniku sprzed E1):
    wymuszenie wystarczyło, a identyfikacji nie było i nie sprawdzano jej ponownie. Idempotentne (`result.recheck`)."""
    for row, r in _inertia_tests(conn):
        if (not (r.get("excitation") or {}).get("sufficient") or (r.get("refit") or {}).get("identified")
                or r.get("recheck")):
            return False
        previous = dbm.get_setting(conn, "floor_model_state")
        if previous is not None:
            dbm.set_setting(conn, "floor_model_state_before_recheck", previous)
        refit = floor_learn.refit_from_cycles(conn, settings, now, excitation_since=row["started"])
        r["refit"] = {k: refit.get(k) for k in ("ok", "reason", "rmse_c", "tau_h", "identified")}
        r["recheck"] = bool(refit.get("ok"))               # nieudany refit (brak danych) ponawiamy przy następnym starcie
        conn.execute("UPDATE tests SET result = ? WHERE id = ?", (json.dumps(r), row["id"]))
        conn.commit()
        return r["recheck"]
    return False


def _abort_conditions(target: str | None) -> tuple:
    """Warunki przerwania w karcie: dla slot52/dhw z nazwą nastawy, bez watchdoga krzywej (działa tylko dla przesunięcia)."""
    if target not in SINGLE_TARGETS:
        return ABORT_CONDITIONS
    return tuple(c.replace("ręczna zmiana przesunięcia", f"ręczna zmiana {TARGET_WHAT[target]}")
                 for c in ABORT_CONDITIONS if "automatyzacja w HA ustawia przesunięcie 0" not in c)


def _balance(conn) -> dict | None:
    """Punkt równowagi z ostatniego raportu (przeliczanego co noc)."""
    from . import analysis
    return (analysis.load_report(conn) or {}).get("balance")


def last_done(conn, kind: str) -> dict | None:
    """Ostatni zakończony test danego rodzaju — wspólny dla Doradcy i Wniosków."""
    row = conn.execute("SELECT ended, result FROM tests WHERE kind = ? AND status = ? ORDER BY id DESC LIMIT 1",
                       (kind, DONE)).fetchone()
    return None if row is None else {"ended": row["ended"], "result": json.loads(row["result"] or "{}")}


def _history_row(conn, settings: dict, row, balance: dict | None) -> dict:
    """Wiersz historii z opisem słownym wyniku (liczonym przy odczycie, więc także dla starych testów)."""
    from .testkit import engine
    from .testkit.p0_weather import p0_weather_adjust
    out = _as_dict(conn, row)
    if (out.get("result") or {}).get("variants"):      # test P0: korekta pogodowa obok zapisanego wyniku
        out["weather_adjust"] = p0_weather_adjust(out["result"], balance)
    try:
        out["explanation"] = engine.explain(engine.frozen_def(row), out.get("result") or {}, settings)
    except Exception:                                  # nietypowy stary wynik nie może wyłożyć zakładki
        logger.exception("Test #%s: nie udało się opisać wyniku", row["id"])
        out["explanation"] = None
    return out


def overview(conn, settings: dict, now: datetime, get_state, get_numeric, is_workday) -> dict:
    """Dane zakładki „Testy”: definicje testów z podglądem harmonogramu i blokadą, test w toku, historia, dziennik zapisów."""
    from .testkit import defs, engine
    shift, curve_on = _read(settings, get_state, get_numeric)
    p0 = _read_p0(settings, get_numeric)
    running = running_test(conn)
    feed = tariff_feed.for_settings(conn, settings)
    g13_state = read_g13_state(conn)
    kinds = []
    for defn in defs.list_usable(conn):
        target = engine.writes_target(defn)[0]
        single = _read_single(target, settings, get_numeric) if target in SINGLE_TARGETS else None
        schedule, arms, blocked = _plan_def(defn, settings, now, shift, curve_on, running, is_workday, p0,
                                         _after_missing(conn, defn), feed, single, g13_state,
                                         bool(dbm.get_setting(conn, PENDING_RESTORE_KEY)))
        key = defn.get("key")
        kind = KINDS.get(key)
        conditions = (OVERLAY_ABORT_CONDITIONS if not engine.has_writes(defn)   # `target` None to też błędne `writes`
                      else P0_ABORT_CONDITIONS if target == "p0" else _abort_conditions(target))
        kinds.append({"key": key, "title": defn.get("title"), "description": defn.get("description", ""),
                      "measure": kind.measure if kind else engine.describe_measure(defn),
                      "target": target, "schedule": schedule, "arms_by_day": arms, "blocked": blocked,
                      "passed": engine.passed(conn, defn), **pause_info(defn, settings, schedule, arms),
                      "abort_conditions": conditions})
    kinds.sort(key=lambda k: k["passed"] is not None)          # wykonane na koniec (sortowanie stabilne)
    history = conn.execute("SELECT * FROM tests ORDER BY id DESC LIMIT 20").fetchall()
    writes = conn.execute("SELECT * FROM pump_writes ORDER BY id DESC LIMIT 30").fetchall()
    balance = _balance(conn)
    return {"enabled": bool(settings.get("heiko_enabled")), "shift": shift, "curve_on": curve_on,
            "p0": list(p0) if p0 else None,
            "entity": curve_shift_entity(settings), "kinds": kinds, "abort_conditions": ABORT_CONDITIONS,
            "confirm_min": CONFIRM_MIN, "active": _as_dict(conn, running) if running else None,
            "history": [_history_row(conn, settings, r, balance) for r in history], "writes": [dict(r) for r in writes]}


def start(conn, settings: dict, kind_key: str, now: datetime, get_state, get_numeric, is_workday) -> dict:
    """Start = zgoda na cały harmonogram. Sam nic nie zapisuje — pierwszy krok wykonuje `tick`."""
    from .testkit import defs, engine
    defn = defs.usable(conn, kind_key)
    if defn is None:
        return {"ok": False, "error": "nieznany test"}
    shift, curve_on = _read(settings, get_state, get_numeric)
    target = engine.writes_target(defn)[0]
    p0 = _read_p0(settings, get_numeric) if target == "p0" else None
    single = _read_single(target, settings, get_numeric) if target in SINGLE_TARGETS else None
    with _lock:
        schedule, arms, reason = _plan_def(defn, settings, now, shift, curve_on, running_test(conn), is_workday, p0,
                                           _after_missing(conn, defn), tariff_feed.for_settings(conn, settings), single,
                                           read_g13_state(conn), bool(dbm.get_setting(conn, PENDING_RESTORE_KEY)))
        if reason:
            return {"ok": False, "error": reason}
        baseline = p0 if p0 else (single if target in SINGLE_TARGETS else (shift if target == "curve" else 0.0))
        cur = conn.execute("INSERT INTO tests (kind, status, started, schedule, baseline, def_key, def_json, arms_json) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (kind_key, RUNNING, _iso(now), json.dumps(schedule), baseline[0] if p0 else baseline, kind_key,
                            json.dumps(defn), json.dumps(arms)))
        conn.commit()
        if engine.has_writes(defn):                     # restart przed pierwszym `tick` nie może przerwać testu
            dbm.set_setting(conn, ALIVE_KEY, {"test_id": cur.lastrowid, "at": _iso(now)})
        logger.info("Test %s (#%d) uruchomiony, wartość wyjściowa %s, %d kroków, %d dób", kind_key, cur.lastrowid,
                    _fmt(baseline), len(schedule), len(arms))
        return {"ok": True, "id": cur.lastrowid}


def _curve_ok(old, new) -> bool:
    return SHIFT_MIN <= new <= SHIFT_MAX and abs(new - old) <= MAX_STEP


# Allowlista zapisu: sufiks encji → dopuszczalna zmiana (stary, nowy). Wszystko inne kończy się wyjątkiem.
_WRITE_RULES = {
    ALLOWED_ENTITY_SUFFIX: _curve_ok,
    P0_RUN_SUFFIX: lambda old, new: new in {p[0] for p in P0_PAIRS},
    P0_STOP_SUFFIX: lambda old, new: new in {p[1] for p in P0_PAIRS} and new >= 5,
    SLOT52_SUFFIX: lambda old, new: 20 <= new <= 60 and new % 5 == 0 and abs(new - old) <= 5,
    DHW_SUFFIX: lambda old, new: DHW_MIN <= new <= DHW_MAX and new == int(new),       # krok całkowity, bez limitu skoku
    SLOT12_SUFFIX: lambda old, new: 5 <= new <= 60 and new == int(new),               # zakres pompy 5–60 min, skok 5↔60 w teście
}


def _logged(conn, now: datetime, test_id: int | None, entity: str, old, new, call) -> tuple[bool, int]:
    """Wiersz `pump_writes` zapisany i zacommitowany PRZED wywołaniem HA (`call`): awaria w trakcie zapisu zostawia ślad,
    który rozstrzyga potwierdzanie. Odmowa albo wyjątek → `ok = 0`. Zwraca (przyjęty, id wiersza)."""
    row_id = conn.execute("INSERT INTO pump_writes (ts, test_id, entity_id, old, new, ok) VALUES (?, ?, ?, ?, ?, 1)",
                          (_iso(now), test_id, entity, old, new)).lastrowid
    conn.commit()
    ok = False
    try:
        ok = bool(call())
    except Exception:
        conn.execute("UPDATE pump_writes SET ok = 0 WHERE id = ?", (row_id,))
        conn.commit()
        raise
    if not ok:
        conn.execute("UPDATE pump_writes SET ok = 0 WHERE id = ?", (row_id,))
        conn.commit()
    return ok, row_id


def _write(conn, settings: dict, test_id: int | None, old: float, new: float, now: datetime, writer,
           entity: str | None = None, supersede: bool = True, max_step: float | None = None) -> bool:
    """Jedyne miejsce, które wywołuje usługę HA. `entity` domyślnie = przesunięcie krzywej z Opcji. `max_step` (tryb
    Szczyt G13) zastępuje limit kroku TYLKO dla przesunięcia krzywej; zakres ±3 i pozostałe encje bez zmian."""
    entity = entity or curve_shift_entity(settings)
    rule = next((r for suffix, r in _WRITE_RULES.items() if entity.endswith(suffix)), None)
    if max_step is not None and entity.endswith(ALLOWED_ENTITY_SUFFIX):
        rule = lambda old, new: SHIFT_MIN <= new <= SHIFT_MAX and abs(new - old) <= max_step
    if not (entity.startswith("number.") and rule and rule(old, new)):
        logger.warning("Odrzucony zapis %s: %s → %s (poza granicami)", entity, old, new)
        raise ValueError(f"zapis {entity} {old} → {new} poza granicami")
    ok, row_id = _logged(conn, now, test_id, entity, old, new, lambda: (writer or ha_client.call_service)(
        *ALLOWED_SERVICE, {"entity_id": entity, "value": new}))
    if supersede:                                      # tylko ta sama encja: zapis G13 nie unieważnia zapisu P0 testu (opt-in coexist)
        conn.execute("UPDATE pump_writes SET confirmed_at = ? WHERE confirmed_at IS NULL AND entity_id = ? AND id != ?",
                     (SUPERSEDED, entity, row_id))
        conn.commit()
    logger.info("Zapis do pompy %s: %s → %s (%s)", entity, old, new, "przyjęty" if ok else "ODRZUCONY")
    return ok


def _write_mode(conn, old_code: int | None, mode: str, now: datetime, writer=None) -> tuple[bool, int]:
    """Zapis trybu pracy pompy (`dhw`/`auto`) dla `tail_cut`; drugie (obok `_write`) miejsce z wywołaniem usługi HA.
    Nie unieważnia cudzych niepotwierdzonych wierszy; zwraca (przyjęty, id wiersza `pump_writes`)."""
    if mode not in MODE_CODES:
        logger.warning("Odrzucony zapis trybu pompy: %r (dozwolone: %s)", mode, ", ".join(MODE_CODES))
        raise ValueError(f"tryb pompy {mode!r} poza allowlistą")
    ok, row_id = _logged(conn, now, None, MODE_WRITE_ID, old_code, MODE_CODES[mode],
                         lambda: (writer or ha_client.call_service)(*MODE_SERVICE, {"mode": mode}))
    logger.info("Zapis trybu pompy %s: %s → %s (%s)", MODE_WRITE_ID, old_code, mode, "przyjęty" if ok else "ODRZUCONY")
    return ok, row_id


def write_setting(conn, entity: str, old: float, new: float, now: datetime, writer=None) -> bool:
    """Zapis jednej nastawy z allowlisty po akceptacji propozycji Doradcy (H4: slot 52), bez testu. `ValueError` przy
    złamaniu allowlisty nie jest tu łapany. Trwający test blokuje zapis (`RuntimeError`), a `supersede=False` nie
    unieważnia niepotwierdzonych zapisów testu. Potwierdzenie z ramki robi `tick` → `_confirm_writes`."""
    if running_test(conn) is not None:
        raise RuntimeError("trwa test — zatwierdź zmianę slotu 52 po jego zakończeniu")
    return _write(conn, {}, None, old, new, now, writer, entity=entity, supersede=False)


def _write_p0(conn, settings: dict, test_id: int | None, old: tuple, new: tuple, now: datetime, writer,
              force: bool = False) -> bool:
    """Para (praca, postój) jako dwa zapisy w jednej chwili. Pary spoza allowlisty odrzuca już `validate`, a każdy
    pojedynczy zapis sprawdza `_write`. `force` zapisuje też encje, które wyglądają na już zgodne (po nieudanym kroku)."""
    entities = p0_entities(settings)
    if entities is None:
        raise ValueError("nie znajduję encji P0 w HA")
    conn.execute(f"UPDATE pump_writes SET confirmed_at = ? WHERE confirmed_at IS NULL "
                 f"AND entity_id IN ({','.join('?' * len(entities))})", (SUPERSEDED, *entities))
    return all([_write(conn, settings, test_id, o, n, now, writer, entity=e, supersede=False)
                for e, o, n in zip(entities, old, new) if force or o != n])


def _target(test) -> str | None:
    from .testkit import engine
    return engine.writes_target(engine.frozen_def(test))[0]


def _write_to(conn, settings, test, old, new, now, writer, force: bool = False) -> bool:
    if isinstance(new, tuple):
        return _write_p0(conn, settings, test["id"], old, new, now, writer, force)
    target = _target(test)
    if target in SINGLE_TARGETS:
        entity = single_entity(target, settings)
        if entity is None:
            raise ValueError(f"nie znajduję encji {TARGET_WHAT[target]} w HA")
        return _write(conn, settings, test["id"], old, new, now, writer, entity=entity)
    return _write(conn, settings, test["id"], old, new, now, writer)


TARGET_TITLE = {"p0": "Heiko: test pompy obiegowej P0", "curve": "Heiko: test przesunięcia krzywej",
                "slot52": "Heiko: test opóźnienia grzałki AH", "dhw": "Heiko: test nastawy CWU",
                "slot12": "Heiko: test czasu sprężarki na min. obrotach"}


def _title(test) -> str:
    if test is None:
        return "Heiko: test przesunięcia krzywej"
    kind = KINDS.get(test["kind"])
    if kind is not None:
        return "Heiko: test pompy obiegowej P0" if kind.target == "p0" else "Heiko: test przesunięcia krzywej"
    from .testkit import engine
    target = engine.writes_target(engine.frozen_def(test))[0]
    return TARGET_TITLE.get(target, "Heiko: test nakładki ustawień")


def _notify(settings: dict, message: str, notify, title: str = "Heiko: test przesunięcia krzywej") -> bool:
    """False tylko przy nieudanej wysyłce; brak skonfigurowanej usługi = obsłużone."""
    service = settings.get("advisor_notify_service") or ""
    if not service:
        logger.warning("%s: brak usługi powiadomień (advisor_notify_service) — pominięto: %s", title, message)
    sent = (notify or ha_client.notify)(service, title, message)
    return not service or bool(sent)


def _finish(conn, test, status: str, now: datetime, reason: str | None = None, result: dict | None = None) -> None:
    conn.execute("UPDATE tests SET status = ?, ended = ?, abort_reason = ?, result = ? WHERE id = ?",
                 (status, _iso(now), reason, json.dumps(result) if result else None, test["id"]))
    conn.commit()
    for key in (READ_LOST_KEY, ALIVE_KEY, RESUME_KEY, GAPS_KEY):            # wynik (z przerwami) jest już policzony
        _clear_setting(conn, key)


def _clear_setting(conn, key: str) -> None:
    if dbm.get_setting(conn, key) is not None:
        dbm.set_setting(conn, key, None)


def _baseline(test):
    expected = _expected(test)
    return (test["baseline"], json.loads(test["schedule"])[-1]["stop"]) if isinstance(expected, tuple) else test["baseline"]


def _count_uncounted(conn, test):
    """Zapis kroku przyjęty, ale niezaliczony (crash przed licznikiem): zalicza go, żeby `_expected` mówiło, co ma pompa.
    Krok powrotny zostaje niezaliczony — wartość sprzed niego różni się od wyjściowej, więc `_abort` zapisze powrót i
    ponowi go także wtedy, gdy pompa nadal pokazuje tę wartość."""
    schedule = json.loads(test["schedule"])
    expected = _expected(test)
    if test["step"] >= len(schedule) or _after_writes(expected, _last_writes(conn, test)) == expected:
        return test
    step = schedule[test["step"]]
    if _step_value(step) == _baseline(test):
        return test
    conn.execute("UPDATE tests SET step = step + 1 WHERE id = ?", (test["id"],))
    conn.commit()
    return running_test(conn)


def _is_uncounted(test, resume, current, expected, last, schedule) -> bool:
    """Po restarcie pompa pokazuje wartość przyjętego zapisu, którego krok nie został zaliczony (crash przed licznikiem).
    P0: każda encja osobno — przy awarii w trakcie drugiego zapisu pary pompa mogła przyjąć tylko pierwszy."""
    return (resume is not None and current is not None and current != expected and test["step"] < len(schedule)
            and _each_is(current, expected, _after_writes(expected, last)))


def _is_return_step(test, schedule, current) -> bool:
    """Niezaliczony krok jest ostatnim krokiem harmonogramu, wraca do wartości wyjściowej i pompa już ją pokazuje."""
    return (test["step"] == len(schedule) - 1 and _step_value(schedule[-1]) == _baseline(test)
            and current == _baseline(test))


def _abort(conn, settings: dict, test, reason: str, now: datetime, writer, notify, force: bool = False) -> dict:
    """Przerwanie z powrotem do wartości wyjściowej (zmiana ręczna idzie osobną ścieżką w `tick` — bez zapisu)."""
    test = _count_uncounted(conn, test)
    restored, expected, baseline = None, _expected(test), _baseline(test)
    what = TARGET_WHAT_ACC.get(_target(test), "przesunięcie")
    if expected != baseline or force:
        try:
            restored = _write_to(conn, settings, test, expected, baseline, now, writer, force)
        except ValueError as exc:                          # np. brak encji P0 przy starcie HA — test i tak musi się zakończyć
            logger.error("Przywrócenie wartości wyjściowej niemożliwe: %s", exc)
            restored = False
    if restored is not None:                               # przed `_finish`: restart w tym miejscu nie gubi przywrócenia
        after_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM pump_writes").fetchone()[0]
        dbm.set_setting(conn, PENDING_RESTORE_KEY, {"test_id": test["id"], "since": _iso(now), "after_id": after_id})
    _finish(conn, test, ABORTED, now, reason)
    msg = f"Test przerwany: {reason}."
    if restored is not None:
        msg += (f" Przywracam {what} {_fmt(baseline)}." if restored
                else f" NIE udało się przywrócić ({what} {_fmt(baseline)}) — ponawiam przez {RESTORE_RETRY_MIN} min, "
                     "sprawdź pompę.")
    _notify(settings, msg, notify, _title(test))
    logger.warning("Test #%d przerwany: %s", test["id"], reason)
    return {"ok": True, "status": ABORTED, "reason": reason}


def _corrupt_running(conn):
    """Trwający test z uszkodzoną definicją (`engine.frozen_def` → `corrupt`) albo None."""
    from .testkit import engine
    test = running_test(conn)
    return test if test is not None and engine.frozen_def(test).get("corrupt") else None


def _abort_corrupt(conn, settings: dict, test, reason: str, now: datetime, get_numeric, writer, notify) -> dict:
    """Przerwanie testu z uszkodzoną definicją: cel z dziennika zapisów, zastępcza definicja do `def_json` (dalej
    działają zwykłe ścieżki, także `_retry_restore`), potem przywrócenie — chyba że ktoś zmienił nastawę. `corrupt`
    zostaje w zastępczej definicji, więc przerwanie urwane wyjątkiem powtórzy się w następnym ticku."""
    from .testkit import engine
    entities = [r["entity_id"] for r in conn.execute("SELECT entity_id FROM pump_writes WHERE test_id = ?", (test["id"],))]
    target = next((t for t, suffixes in TARGET_SUFFIXES.items() if any(e.endswith(suffixes) for e in entities)), None)
    if target is None:
        _finish(conn, test, ABORTED, now, reason)
        _notify(settings, f"Test przerwany: {reason}. Test niczego nie zapisał do pompy.", notify, _title(test))
        return {"ok": True, "status": ABORTED, "reason": reason}
    params = ("p0_run", "p0_stop") if target == "p0" else (TARGET_PARAM[target],)
    defn = {"key": test["kind"], "title": engine.frozen_def(test).get("title") or test["kind"], "corrupt": True,
            "arms": {"A": {"writes": [{"param": p, "value": "base"} for p in params]}}}
    conn.execute("UPDATE tests SET def_json = ? WHERE id = ?", (json.dumps(defn), test["id"]))
    conn.commit()
    test = running_test(conn)
    expected, last = _expected(test), _last_writes(conn, test)
    current = _current(target, settings, get_numeric)
    if (current is None or _is_own(current, expected, last)
            or _each_is(current, expected, _after_writes(expected, last))):     # także zapis bez zaliczonego kroku
        return _abort(conn, settings, test, reason, now, writer, notify,
                      force=current is not None and current != _baseline(test))
    return {"ok": True, **_abort_manual(conn, settings, test, TARGET_WHAT[target], current, expected, now, notify)}


def abort(conn, settings: dict, now: datetime, reason: str = "przerwany przez użytkownika",
          writer=None, notify=None, get_numeric=ha_client.get_numeric_state) -> dict:
    with _lock:
        test = running_test(conn)
        if test is None:
            return {"ok": False, "error": "żaden test nie jest w toku"}
        if _corrupt_running(conn) is not None:
            return _abort_corrupt(conn, settings, test, reason, now, get_numeric, writer, notify)
        return _abort(conn, settings, test, reason, now, writer, notify)


def _each_is(current, a, b) -> bool:
    """Czy każda część nastawy (P0: praca i postój osobno) równa się swojej części w `a` albo w `b`."""
    parts = zip(*(v if isinstance(v, tuple) else (v,) for v in (current, a, b)))
    return all(c in (x, y) for c, x, y in parts)


def _is_own(current, expected, writes) -> bool:
    """Odczyt to wartość oczekiwana albo sprzed niepotwierdzonego zapisu testu (nie wszedł); P0: każda encja osobno."""
    unapplied = _after_writes(expected, [{"entity_id": w["entity_id"], "new": w["old"], "ok": True} for w in writes
                                         if w["confirmed_at"] in (None, NO_CONFIRMATION)])
    return _each_is(current, expected, unapplied)


def _marker(conn, key: str, test) -> dict | None:
    """Znacznik z `settings`, o ile dotyczy tego testu."""
    marker = dbm.get_setting(conn, key)
    return marker if marker and marker["test_id"] == test["id"] else None


def _gap_minutes(resume: dict) -> int:
    return int((datetime.fromisoformat(resume["boot"]) - datetime.fromisoformat(resume["from"])).total_seconds() / 60)


def _restart_abort_reason(resume: dict) -> str | None:
    """Powód przerwania, gdy przerwa jest ujemna (cofnięty zegar) albo dłuższa niż `RESTART_MAX_GAP_MIN`."""
    gap = datetime.fromisoformat(resume["boot"]) - datetime.fromisoformat(resume["from"])
    if timedelta(0) <= gap <= timedelta(minutes=RESTART_MAX_GAP_MIN):
        return None
    return f"restart add-onu (przerwa {_gap_minutes(resume)} min)"


def note_boot(conn, now: datetime) -> None:
    """Start add-onu, PRZED schedulerem (pierwszy `tick` nadpisuje `test_alive`): przerwę testu z zapisami zapisuje do
    `test_resume`. Po restarcie przed weryfikacją początek przerwy zostaje, przesuwa się tylko jej koniec."""
    with _lock:
        _clear_setting(conn, READ_LOST_KEY)             # czas wyłączenia nie liczy się do braku odczytu
        test = writing_test(conn)
        if test is None:
            return
        resume = _marker(conn, RESUME_KEY, test)
        if resume is None:
            alive = _marker(conn, ALIVE_KEY, test)
            if alive is None:
                return
            resume = {"test_id": test["id"], "from": alive["at"]}
        dbm.set_setting(conn, RESUME_KEY, {**resume, "boot": _iso(now)})


def recover_on_start(conn, settings: dict, now: datetime, writer=None, notify=None,
                     get_numeric=ha_client.get_numeric_state) -> dict | None:
    """Po starcie add-onu test z zapisami bez `test_resume` albo po przerwie ujemnej lub dłuższej niż
    `RESTART_MAX_GAP_MIN` jest przerywany z powrotem do wartości wyjściowej; po krótszej o wznowieniu decyduje `tick`
    (przy wyłączonym `heiko_enabled` też przerywa, ale po odczycie — ręcznej zmiany nie nadpisuje).
    Ręczna zmiana nastawy w czasie przerwy nie jest nadpisywana (przerwanie bez zapisu). Wyjątek: ostatni krok
    (powrót do wartości wyjściowej) jest już zapisany, a niezaliczony — wtedy test nie jest przerywany, kończy go `tick`.
    Test samych nakładek nic nie zapisuje do pompy, więc wznawia się z bazy; tak samo test, któremu został tylko
    dziennik cykli CWU."""
    from .testkit import engine
    with _lock:
        if broken := _corrupt_running(conn):
            return _abort_corrupt(conn, settings, broken, CORRUPT_DEF, now, get_numeric, writer, notify)
        test = writing_test(conn)
        if test is None:
            return None
        if _only_awaits_dhw_log(conn, test):
            _clear_setting(conn, RESUME_KEY)
            return None
        resume = _marker(conn, RESUME_KEY, test)
        reason = "restart add-onu" if resume is None else _restart_abort_reason(resume)
        if reason is None:
            return None
        # Przed powrotem do wartości wyjściowej odczyt: ręczna zmiana z przerwy nie może zostać nadpisana (jak w `tick`).
        target = engine.writes_target(engine.frozen_def(test))[0]
        current = _current(target, settings, get_numeric)
        expected, last = _expected(test), _last_writes(conn, test)
        schedule = json.loads(test["schedule"])
        uncounted = _is_uncounted(test, resume, current, expected, last, schedule)
        if uncounted and _is_return_step(test, schedule, current):
            logger.info("Test %s: powrót do wartości wyjściowej już zapisany — kończy go tick", test["id"])
            return None                                   # test skończony (powrót zapisany): dokończy go `tick`, z przerwą w wyniku
        if current is not None and not uncounted and not _is_own(current, expected, last):
            return _abort_manual(conn, settings, test, TARGET_WHAT.get(target, "przesunięcia"), current, expected, now,
                                 notify)
        return _abort(conn, settings, test, reason, now, writer, notify)


def _resumed(conn, settings: dict, test, resume: dict, notify) -> None:
    """Weryfikacja po restarcie przeszła: przerwa trafia do `test_gaps` (ostrzeżenie w wyniku), jedno powiadomienie."""
    gaps = _marker(conn, GAPS_KEY, test) or {"test_id": test["id"], "gaps": []}
    gaps["gaps"].append([resume["from"], resume["boot"]])
    dbm.set_setting(conn, GAPS_KEY, gaps)
    _clear_setting(conn, RESUME_KEY)
    _notify(settings, f"Add-on zrestartowany, test wznowiony (przerwa {_gap_minutes(resume)} min)", notify, _title(test))


def _abort_manual(conn, settings: dict, test, what: str, current, expected, now: datetime, notify) -> dict:
    """Ktoś zmienił nastawę: test przerwany, add-on niczego nie nadpisuje."""
    _finish(conn, test, ABORTED, now, f"ręczna zmiana {what} na {_fmt(current)} (oczekiwane {_fmt(expected)})")
    _notify(settings, f"Test przerwany ręcznie: {what} zmieniono na {_fmt(current)}. Add-on niczego nie nadpisuje.",
            notify, _title(test))
    return {"status": ABORTED, "reason": "ręczna zmiana"}


def _after_writes(expected, writes):
    """Wartość, którą pompa pokazuje po przyjętych zapisach `writes` nałożonych na `expected` (P0: każda encja osobno)."""
    new = {w["entity_id"]: w["new"] for w in writes if w["ok"]}
    if isinstance(expected, tuple):
        return tuple(next((v for e, v in new.items() if e.endswith(suffix)), old)
                     for suffix, old in zip((P0_RUN_SUFFIX, P0_STOP_SUFFIX), expected))
    return next(iter(new.values()), expected)


def _only_awaits_dhw_log(conn, test) -> bool:
    """Wszystkie kroki wykonane i potwierdzone (nastawa już bazowa), a wynik czeka na nocny zapis cykli CWU."""
    from .testkit import engine
    if not engine.needs_dhw_log(engine.frozen_def(test)) or test["step"] < len(json.loads(test["schedule"])):
        return False
    return all(w["confirmed_at"] not in (None, NO_CONFIRMATION) for w in _last_writes(conn, test))


def _unconfirmed_text(conn, w) -> tuple[str, str]:
    """(tytuł, treść) powiadomienia o niepotwierdzonym zapisie według źródła wiersza `pump_writes`: test, urlop, G13,
    Doradca albo nieznane."""
    from . import g13_exec, vacation_exec              # późny import: oba importują ten moduł
    entity, new = w["entity_id"], w["new"]
    shift = entity.endswith(ALLOWED_ENTITY_SUFFIX)
    if w["test_id"] is not None:
        test = conn.execute("SELECT * FROM tests WHERE id = ?", (w["test_id"],)).fetchone()
        name = next((TARGET_WHAT[t] for t, suffixes in TARGET_SUFFIXES.items() if t != "p0" and entity.endswith(suffixes)),
                    entity)                                # P0: dwie encje, zostaje nazwa encji
        what = name if shift else f"{name} ="
        return _title(test), f"Pompa nie potwierdziła przywrócenia {what} {new:g} — sprawdź ręcznie."
    if shift:
        for module, mode in ((vacation_exec, "tryb urlopowy"), (g13_exec, "tryb Szczyt G13")):
            state = dbm.get_setting(conn, module.STATE_KEY)
            if isinstance(state, dict) and state.get("last_write_id") == w["id"]:
                return module.TITLE, f"Pompa nie potwierdziła zapisu przesunięcia {new:g} ({mode}) — sprawdź ręcznie."
        return "Heiko: zapis do pompy", f"Pompa nie potwierdziła zapisu przesunięcia {new:g} — sprawdź ręcznie."
    if entity.endswith(SLOT52_SUFFIX):
        return ("Heiko Doradca: zapis slotu 52",
                f"Pompa nie potwierdziła zapisu opóźnienia grzałki (slot 52) = {new:g} — sprawdź ręcznie.")
    if entity.endswith(SLOT12_SUFFIX):
        return (TARGET_TITLE["slot12"],
                f"Pompa nie potwierdziła zapisu maks. czasu sprężarki na min. obrotach (slot 12) = {new:g} min — "
                "sprawdź ręcznie (panel: Ustawienia → 9 Tryby pracy).")
    if entity.endswith(DHW_SUFFIX):
        return vacation_exec.TITLE, f"Pompa nie potwierdziła zapisu nastawy CWU = {new:g} — sprawdź ręcznie."
    return "Heiko: zapis do pompy", f"Pompa nie potwierdziła zapisu {entity} = {new:g} — sprawdź ręcznie."


def _confirm_writes(conn, settings: dict, get_numeric, now: datetime, notify) -> None:
    """Odczyt kontrolny niepotwierdzonych zapisów (jedyny zegar potwierdzenia — także dla powrotów po przerwaniu)."""
    deadline = _iso(now - timedelta(minutes=CONFIRM_MIN))
    after_frame = _iso(now - timedelta(minutes=FRAME_DELAY_MIN))
    current: dict[str, float | None] = {}
    pending = dbm.get_setting(conn, PENDING_RESTORE_KEY)
    restoring = pending["test_id"] if pending else None    # o tym przywróceniu mówi tylko `_retry_restore`
    for w in conn.execute("SELECT w.*, t.status AS test_status FROM pump_writes w LEFT JOIN tests t ON t.id = w.test_id "
                          "WHERE w.ok = 1 AND w.confirmed_at IS NULL").fetchall():
        if w["entity_id"] == MODE_WRITE_ID:                # tryb potwierdza sam `tail_cut`; tu tylko sieroty po awarii
            if w["ts"] < deadline:
                conn.execute("UPDATE pump_writes SET confirmed_at = ? WHERE id = ?", (NO_CONFIRMATION, w["id"]))
            continue
        value = current.setdefault(w["entity_id"], get_numeric(w["entity_id"]))
        if value is not None and value == w["new"] and w["ts"] <= after_frame:
            conn.execute("UPDATE pump_writes SET confirmed_at = ? WHERE id = ?", (_iso(now), w["id"]))
        elif w["ts"] < deadline:
            conn.execute("UPDATE pump_writes SET confirmed_at = ? WHERE id = ?", (NO_CONFIRMATION, w["id"]))
            if w["test_status"] != RUNNING and (restoring is None or w["test_id"] != restoring):
                # test w toku przerwie `tick` (z własnym powiadomieniem)
                title, message = _unconfirmed_text(conn, w)
                _notify(settings, message, notify, title)
    conn.commit()


def _day_kwh(conn, settings: dict, day, now: datetime) -> float | None:
    """Energia pompy z doby (streszczenie `energy`); brakującą dobę zamkniętą dociąga z historii HA (tylko odczyt)."""
    def stored():
        row = conn.execute("SELECT data FROM daily_summary WHERE day = ? AND topic = 'energy'", (day.isoformat(),)).fetchone()
        return json.loads(row["data"]).get("kwh") if row else None
    if stored() is None and day < now.date():
        try:
            summaries.store_day(conn, settings, day, ha_client.get_all_states() or [], now)
        except Exception:                                  # brak HA nie psuje wyniku — kWh będzie puste
            logger.warning("Nie udało się dociągnąć energii z %s", day, exc_info=True)
    return stored()


def _current(target: str | None, settings: dict, get_numeric):
    """Bieżąca nastawa: przesunięcie krzywej albo para P0 (None, gdy któregoś odczytu brak)."""
    if target == "p0":
        return _read_p0(settings, get_numeric)
    if target in SINGLE_TARGETS:
        return _read_single(target, settings, get_numeric)
    return get_numeric(curve_shift_entity(settings))


def _restore_confirmed(conn, test, baseline) -> bool:
    """Ostatni zapis testu na każdej encji to przyjęta i potwierdzona z ramki wartość wyjściowa."""
    rows = conn.execute("SELECT * FROM pump_writes WHERE id IN (SELECT MAX(id) FROM pump_writes WHERE test_id = ? "
                        "GROUP BY entity_id)", (test["id"],)).fetchall()

    def wanted(entity: str):
        if not isinstance(baseline, tuple):
            return baseline
        return baseline[0] if entity.endswith(P0_RUN_SUFFIX) else baseline[1]

    return bool(rows) and all(w["ok"] and w["confirmed_at"] not in (None, NO_CONFIRMATION, SUPERSEDED)
                              and w["new"] == wanted(w["entity_id"]) for w in rows)


def _restorable(conn, test, current, expected, baseline) -> bool:
    """Czy odczyt to nadal wartość testu (ponowienie niczego ręcznego nie nadpisze): oczekiwana, wyjściowa albo sprzed
    któregoś zapisu testu po ostatnim potwierdzonym na tej encji (pompa mogła go nie przyjąć); P0: encje osobno."""
    olds: dict[str, set] = {}
    for w in conn.execute("SELECT entity_id, old, ok, confirmed_at FROM pump_writes WHERE test_id = ? ORDER BY id",
                          (test["id"],)):
        if w["ok"] and w["confirmed_at"] not in (None, NO_CONFIRMATION, SUPERSEDED):
            olds.pop(w["entity_id"], None)
        else:
            olds.setdefault(w["entity_id"], set()).add(w["old"])
    if not isinstance(expected, tuple):
        return current in {expected, baseline}.union(*olds.values())
    return all(c in {e, b}.union(*(v for k, v in olds.items() if k.endswith(suffix)))
               for c, e, b, suffix in zip(current, expected, baseline, (P0_RUN_SUFFIX, P0_STOP_SUFFIX)))


def _retry_restore(conn, settings: dict, now: datetime, get_numeric, writer, notify) -> None:
    """Pilnuje przywrócenia z `_abort` (ponawia ten sam zapis), aż pompa potwierdzi wartość wyjściową albo odczyt ją
    pokaże, ktoś zmieni nastawę (ręcznie albo innym zapisem add-onu: G13, urlop, Doradca) albo minie
    `RESTORE_RETRY_MIN` (bez wcześniejszej próby — jeszcze jedna). Znacznik znika po końcowym komunikacie dopiero,
    gdy został dostarczony."""
    pending = dbm.get_setting(conn, PENDING_RESTORE_KEY)
    if not pending:
        return
    test = conn.execute("SELECT * FROM tests WHERE id = ?", (pending["test_id"],)).fetchone()
    if test is None:
        _clear_setting(conn, PENDING_RESTORE_KEY)
        return
    target, expected, baseline = _target(test), _expected(test), _baseline(test)
    if _restore_confirmed(conn, test, baseline):           # późniejsza ręczna zmiana zostaje
        _clear_setting(conn, PENDING_RESTORE_KEY)
        return
    foreign = any(w["entity_id"].endswith(TARGET_SUFFIXES[target]) for w in conn.execute(
        "SELECT entity_id FROM pump_writes WHERE id > ? AND test_id IS NOT ?", (pending["after_id"], test["id"])))
    if not foreign and any(w["ok"] and w["confirmed_at"] is None for w in _last_writes(conn, test)):
        return                                             # optymistyczny stan HA to nie potwierdzenie
    what = TARGET_WHAT_ACC.get(target, "przesunięcie")
    current = _current(target, settings, get_numeric)
    if current == baseline:
        if not foreign:
            logger.info("Test #%d: nastawa wróciła do %s — koniec ponawiania", test["id"], _fmt(baseline))
        _clear_setting(conn, PENDING_RESTORE_KEY)
        return
    message = pending.get("final")                          # werdykt zapadł, a wysyłka się nie udała — bez zapisów
    if message is None:
        expired = now - datetime.fromisoformat(pending["since"]) > timedelta(minutes=RESTORE_RETRY_MIN)
        if foreign:                                        # nastawą zarządza już ktoś inny — nawet przy wartości z testu
            value = "brak odczytu" if current is None else _fmt(current)
            message = (f"Nie przywracam ({what} {_fmt(baseline)}): po przerwaniu testu add-on zapisał tę nastawę "
                       f"z innego powodu (teraz: {value}) — nie nadpisuję, sprawdź pompę.")
        elif expired and (current is None or pending.get("retried")):   # po limicie jeszcze jedna próba, gdy żadnej nie było
            message = f"Nie udało się przywrócić ({what} {_fmt(baseline)}) przez {RESTORE_RETRY_MIN} min — sprawdź pompę."
        elif current is None:
            return
        elif _restorable(conn, test, current, expected, baseline):
            dbm.set_setting(conn, PENDING_RESTORE_KEY, {**pending, "retried": True})
            try:
                _write_to(conn, settings, test, current, baseline, now, writer)
            except ValueError as exc:
                logger.error("Ponowienie przywrócenia niemożliwe: %s", exc)
            return                                         # koniec dopiero po odczycie wartości wyjściowej
        else:
            message = (f"Nie przywracam ({what} {_fmt(baseline)}): pompa ma teraz {_fmt(current)} (ani wartość z "
                       "testu, ani wyjściowa) — nie nadpisuję, sprawdź pompę.")
    if _notify(settings, message, notify, _title(test)):
        _clear_setting(conn, PENDING_RESTORE_KEY)
        return
    since = pending.get("final_since") or _iso(now)
    if now - datetime.fromisoformat(since) < timedelta(minutes=FINAL_NOTIFY_MIN):
        dbm.set_setting(conn, PENDING_RESTORE_KEY, {**pending, "final": message, "final_since": since})
    else:                              # znacznik blokuje Start, G13 i urlop — nie może wisieć przez zepsute powiadomienia
        logger.error("Test #%d: nie udało się wysłać przez %d min, kończę bez powiadomienia: %s",
                     test["id"], FINAL_NOTIFY_MIN, message)
        _clear_setting(conn, PENDING_RESTORE_KEY)


def _read_lost_since(conn, test, current, now: datetime) -> datetime | None:
    """Chwila pierwszego braku odczytu w tym teście (None = odczyt jest)."""
    if current is not None:
        _clear_setting(conn, READ_LOST_KEY)
        return None
    lost = _marker(conn, READ_LOST_KEY, test)
    if lost is None:
        lost = {"test_id": test["id"], "since": _iso(now)}
        dbm.set_setting(conn, READ_LOST_KEY, lost)
    return datetime.fromisoformat(lost["since"])


def _complete(conn, settings: dict, test, defn: dict, now: datetime, notify, title: str) -> dict:
    from .testkit import engine
    try:
        result = engine.result(conn, settings, test, now)
    except Exception as exc:                      # wynik nie do policzenia nie może zostawić testu w RUNNING
        logger.exception("Test #%s: nie udało się policzyć wyniku", test["id"])
        _finish(conn, test, ABORTED, now, reason=f"błąd obliczenia wyniku: {exc}")
        return {"status": ABORTED, "reason": f"błąd obliczenia wyniku: {exc}"}
    _finish(conn, test, DONE, now, result=result)
    _notify(settings, engine.done_message(defn, test, result, settings, _balance(conn)), notify, title)
    return {"status": DONE, "result": result}


def _tick_overlay(conn, settings: dict, test, defn: dict, now: datetime, notify) -> dict:
    """Test bez `writes` (same nakładki): nic nie czyta z pompy i nic nie zapisuje; kończy się po `engine.end_at`."""
    from .testkit import engine
    arms = json.loads(test["arms_json"] or "{}")
    end = engine.end_at(defn, arms)
    ready = engine.ready_at(defn, arms)
    if ready is None or now >= ready:
        return _complete(conn, settings, test, defn, now, notify, _title(test))
    return {"status": RUNNING, "arm": engine.arm_for_day(test, now.date()), "until": _iso(end)}


def tick(conn, settings: dict, now: datetime, get_numeric=ha_client.get_numeric_state,
         writer=None, notify=None) -> dict | None:
    """Jeden krok wykonawcy: potwierdzenia → zmiana ręczna → komfort → następny krok harmonogramu → koniec."""
    from .testkit import engine
    with _lock:
        if running_test(conn) is None and not dbm.get_setting(conn, PENDING_RESTORE_KEY) and conn.execute(
                "SELECT 1 FROM pump_writes WHERE ok = 1 AND confirmed_at IS NULL LIMIT 1").fetchone() is None:
            return None                                # nic do roboty — bez odczytu z HA
        _confirm_writes(conn, settings, get_numeric, now, notify)
        _retry_restore(conn, settings, now, get_numeric, writer, notify)
        test = running_test(conn)
        if test is None:
            return None
        if _corrupt_running(conn) is not None:             # przed jakimkolwiek użyciem treści definicji
            return _abort_corrupt(conn, settings, test, CORRUPT_DEF, now, get_numeric, writer, notify)
        defn, title = engine.frozen_def(test), _title(test)
        if not engine.has_writes(defn):
            return _tick_overlay(conn, settings, test, defn, now, notify)
        dbm.set_setting(conn, ALIVE_KEY, {"test_id": test["id"], "at": _iso(now)})
        resume = _marker(conn, RESUME_KEY, test)          # nie None = pierwsza weryfikacja po restarcie add-onu
        target = engine.writes_target(defn)[0]
        what = TARGET_WHAT.get(target, "przesunięcia")
        current = _current(target, settings, get_numeric)
        lost_since = _read_lost_since(conn, test, current, now)
        expected, last = _expected(test), _last_writes(conn, test)
        schedule = json.loads(test["schedule"])
        uncounted = _is_uncounted(test, resume, current, expected, last, schedule)
        returned = uncounted and _is_return_step(test, schedule, current)
        stop_reason = None
        if resume:                                        # przerwa: także gdy job `recover_on_start` nie ruszył
            stop_reason = _restart_abort_reason(resume) or (
                None if settings.get("heiko_enabled") else "restart add-onu przy wyłączonym sterowaniu")
        if stop_reason and not returned:                  # powrót już zapisany: przerwa nie kasuje wyniku
            if _only_awaits_dhw_log(conn, test):
                _clear_setting(conn, RESUME_KEY)
                resume = None
            elif current is None or uncounted or _is_own(current, expected, last):
                return _abort(conn, settings, test, stop_reason, now, writer, notify, force=current != _baseline(test))
            else:
                return _abort_manual(conn, settings, test, what, current, expected, now, notify)
        if any(w["confirmed_at"] == NO_CONFIRMATION for w in last):
            return _abort(conn, settings, test, f"pompa nie potwierdziła zapisu {_fmt(expected)} w {CONFIRM_MIN} min",
                          now, writer, notify)
        if any(w["ok"] and w["confirmed_at"] is None for w in last):     # odrzucony zapis (crash przed przerwaniem) nie czeka
            return {"status": RUNNING, "waiting": "potwierdzenie zapisu"}
        # Po ostatnim kroku nastawa jest już bazowa i test czeka tylko na dziennik cykli CWU: zmiany ręczne w tym oknie
        # (i przy jego końcu) nie mogą przerwać testu i skasować wyniku.
        if test["step"] >= len(schedule) and engine.needs_dhw_log(defn):
            ready = engine.ready_at(defn, json.loads(test["arms_json"] or "{}"))
            if resume:
                _resumed(conn, settings, test, resume, notify)
            if ready is not None and now < ready:
                return {"status": RUNNING, "waiting": "zapis cykli CWU"}
            return _complete(conn, settings, test, defn, now, notify, title)
        if current is None:
            if now - lost_since > timedelta(minutes=READ_LOST_MIN):
                return _abort(conn, settings, test, f"brak odczytu {what} dłużej niż {READ_LOST_MIN} min",
                              now, writer, notify)
            logger.warning("Test #%d: brak odczytu %s — czekam", test["id"], what)
            return {"status": RUNNING, "waiting": f"odczyt {what}"}
        if current != expected:
            if returned:
                # crash po zapisie kroku powrotnego, przed licznikiem: pompa pokazuje powrót, test jest skończony
                conn.execute("UPDATE tests SET step = step + 1 WHERE id = ?", (test["id"],))
                conn.commit()
                test = running_test(conn)
                if resume:
                    _resumed(conn, settings, test, resume, notify)
                if engine.needs_dhw_log(defn):                # wynik czeka na dziennik cykli CWU (gałąź wyżej)
                    return {"status": RUNNING, "waiting": "zapis cykli CWU"}
                return _complete(conn, settings, test, defn, now, notify, title)
            if uncounted:
                return _abort(conn, settings, test, "restart add-onu (zapis bez zaliczonego kroku)", now, writer, notify,
                              force=current != _baseline(test))
            return _abort_manual(conn, settings, test, what, current, expected, now, notify)
        if resume:
            missed = sum(datetime.fromisoformat(s["at"]) <= now for s in schedule[test["step"]:])
            if missed >= 2:
                return _abort(conn, settings, test, f"restart add-onu: przepadłe kroki harmonogramu ({missed})", now,
                              writer, notify)
        minimum = comfort.room_min(settings)
        if comfort.sustained_cold(comfort.recent_rows(conn, now), minimum):
            return _abort(conn, settings, test, f"najzimniejszy pokój poniżej {minimum:g}°C dłużej niż "
                          f"{comfort.ALARM_MINUTES} min", now, writer, notify)
        if resume:
            _resumed(conn, settings, test, resume, notify)
        if test["step"] < len(schedule):
            step = schedule[test["step"]]
            if now < datetime.fromisoformat(step["at"]):
                return {"status": RUNNING, "next": step}
            target_value = _step_value(step)
            if target_value != current and not _write_to(conn, settings, test, current, target_value, now, writer):
                return _abort(conn, settings, test, "HA odrzuciło zapis", now, writer, notify,
                              force=isinstance(target_value, tuple))
            conn.execute("UPDATE tests SET step = step + 1 WHERE id = ?", (test["id"],))
            conn.commit()
            return {"status": RUNNING, "step": test["step"] + 1,
                    **({"wrote": step["value"]} if target_value != current else {})}
        return _complete(conn, settings, test, defn, now, notify, title)
