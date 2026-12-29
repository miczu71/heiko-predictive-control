"""Opis słowny wyniku testu A/B (czysty moduł, bez I/O): `explain(defn, result, settings)`.

Niczego nie rozstrzyga — tłumaczy werdykt z `verdict.decide` i pokazuje miary, które mu przeczą.
"""
from __future__ import annotations

# miara → (krótka nazwa, jednostka, lepszy kierunek albo None, różnica uznawana za brak: (bezwzględna, względna))
INFO: dict[str, tuple[str, str, str | None, tuple[float, float]]] = {
    "kwh_hdd": ("energia na stopniodzień", "kWh", "lower", (0.0, 0.03)),
    "kwh_day": ("energia na dobę", "kWh", "lower", (0.0, 0.03)),
    "floor_cost": ("koszt podłogówki na dobę", "zł", "lower", (0.0, 0.03)),
    "dhw_cycle": ("energia porannego cyklu CWU", "kWh", "lower", (0.0, 0.03)),
    "zone_spread": ("rozrzut temperatur stref", "°C", "lower", (0.2, 0.0)),
    "room_day": ("średnia temperatura najzimniejszego pokoju", "°C", "higher", (0.3, 0.0)),
    "min_room_at": ("najniższa temperatura pokoju o zadanej godzinie", "°C", "higher", (0.3, 0.0)),
    "safety_trips": ("doby z bezpiecznikiem Szczytu G13", "", "lower", (0.0, 0.0)),
    "tail_cuts": ("odcięcia ogona na dobę", "", None, (0.0, 0.0)),
    "compressor_starts": ("starty sprężarki na dobę", "", None, (0.0, 0.0)),
}

# opcja albo nastawa → nazwa po polsku
PARAMS = {
    "tail_cut_enabled": "odcinanie ogona", "slot12": "maks. czas pracy sprężarki na min. obrotach (min)",
    "slot52": "opóźnienie grzałki (min)", "dhw": "temperatura CWU (°C)", "curve_shift": "przesunięcie krzywej (°C)",
    "p0_run": "praca pompy obiegowej P0 (min)", "p0_stop": "postój pompy obiegowej P0 (min)",
    "g13_peak_preheat_shift": "przesunięcie dogrzania przed szczytem G13", "g13_peak_peak_shift": "przesunięcie w szczycie G13",
    "g13_peak_min_room_c": "minimum pokoi dla Szczytu G13 (°C)", "tail_margin_k": "margines ogona nad nastawą (K)",
    "tail_delay_min": "opóźnienie odcięcia ogona (min)", "tail_dhw_hold_min": "czas CWU przy odcięciu ogona (min)",
    "tail_min_pause_min": "przerwa między odcięciami ogona (min)", "tail_min_room_c": "minimum pokoju do odcięcia ogona (°C)",
}


def _num(v, digits: int = 2) -> str:
    text = f"{round(v, digits):.{digits}f}".rstrip("0").rstrip(".") if digits else f"{round(v):d}"
    return ("0" if text == "-0" else text).replace(".", ",")


def _with_unit(v, unit: str, digits: int = 2) -> str:
    return f"{_num(v, digits)} {unit}".strip()


def _settings_text(name: str, value) -> str:
    what = PARAMS.get(name, name)
    if isinstance(value, bool):
        return f"{what} {'włączone' if value else 'wyłączone'}"
    if isinstance(value, (int, float)):
        return f"{what} = {_num(value)}"
    text = str(value)
    if text == "base":
        return f"{what}: jak przed testem"
    if text == "other":
        return f"{what}: z drugiej pary P0 niż przed testem"
    if text.startswith("base"):
        sign, step = text[4], _num(float(text[5:]))
        how = {"+": "więcej", "-": "mniej", "~": "w górę albo w dół"}[sign]
        return f"{what}: o {step} {how} niż przed testem"
    return f"{what} = {text}"


def _window_text(write: dict) -> str:
    start, end = (str(write.get(edge) or "") for edge in ("from", "to"))
    if not start and not end:
        return ""
    if start == "+0m" and end.startswith("+"):
        return f" (przez {end[1:-1]} min od początku doby)"
    start, end = (e.replace("zone:", "strefa ") for e in (start or "00:00", end or "00:00"))
    return f" (w godz. {start}–{end})"


def _write_texts(body: dict) -> list[str]:
    return list(dict.fromkeys(_settings_text(w.get("param"), w.get("value")) + _window_text(w)
                              for w in body.get("writes") or []))


def arm_text(defn: dict, arm: str) -> str:
    """Nazwa wariantu: `label` z definicji albo opis z `overrides`/`writes`."""
    body = (defn.get("arms") or {}).get(arm) or {}
    if body.get("label"):
        return body["label"]
    parts = [_settings_text(k, v) for k, v in (body.get("overrides") or {}).items()]
    return ", ".join(parts + _write_texts(body))


def _named(defn: dict, arm: str) -> str:
    text = arm_text(defn, arm)
    return f"wariant {arm} ({text})" if text else f"wariant {arm}"


def _value(arms: dict, arm: str, name: str):
    return (arms[arm]["measures"].get(name) or {}).get("value")


def _daily(arms: dict, arm: str, name: str) -> list[float]:
    return [p["value"] for p in (arms[arm]["measures"].get(name) or {}).get("per_day") or []]


def _primary_paragraphs(defn: dict, info: dict, arms: dict, verdict: dict) -> list[str]:
    spec, name = defn["verdict"], defn["verdict"]["primary"]
    label, unit = info.get(name, (name, "", None, (0, 0)))[:2]
    a, b = sorted(arms)
    va, vb = arms[a]["value"], arms[b]["value"]
    if va is None or vb is None:
        return []
    out = [f"O zaleceniu decyduje {label}: {a} = {_with_unit(va, unit, 3)}, {b} = {_with_unit(vb, unit, 3)}."]
    lower = spec.get("better") == "lower"
    best, other = (a, b) if (va < vb) == lower else (b, a)
    gain = abs(va - vb)
    if gain:
        base = abs(arms[other]["value"])
        percent = f" ({_num(100 * gain / base, 1)}%)" if base else ""
        threshold = f" Próg uznania różnicy to {_with_unit(spec['min_gain'], unit)}." if spec.get("min_gain") else ""
        out[0] += (f" Wariant {best} ma o {_with_unit(gain, unit, 3)}{percent} "
                   f"{'mniej' if lower else 'więcej'} niż {other}.{threshold}")
    mine, theirs = _daily(arms, best, name), _daily(arms, other, name)
    if mine and theirs and gain:
        edge = min(theirs) if lower else max(theirs)
        wins = sum(1 for v in mine if (v < edge if lower else v > edge))
        out.append(f"Doba po dobie: {a} od {_num(min(_daily(arms, a, name)))} do {_num(max(_daily(arms, a, name)))}, "
                   f"{b} od {_num(min(_daily(arms, b, name)))} do {_num(max(_daily(arms, b, name)))}. "
                   f"W {wins} z {len(mine)} dób wariant {best} był lepszy niż najlepsza doba wariantu {other}.")
    if verdict.get("confidence"):
        temps = [arms[x].get("outdoor_c") for x in (a, b)]
        facts = [f"liczba dób z danymi: {a} {arms[a].get('n', 0)}, {b} {arms[b].get('n', 0)} "
                 f"(wymagane co najmniej {spec.get('min_n') or 0})"]
        if None not in temps and spec.get("weather_band_c") is not None:
            facts.append(f"średnio na zewnątrz {a} {_num(temps[0], 1)}°C, {b} {_num(temps[1], 1)}°C "
                         f"(dopuszczalna różnica {_num(spec['weather_band_c'], 1)}°C)")
        elif None in temps:
            facts.append("brak temperatury zewnętrznej")
        out.append(f"Pewność {verdict['confidence']}: {'; '.join(facts)}. To reguła o ilości danych i podobnej "
                   f"pogodzie, nie test statystyczny.")
    return out


def differs(va: float, vb: float, tolerance: tuple[float, float]) -> bool:
    """Czy różnica miary wychodzi poza próg z `INFO` (bezwzględny albo względny)."""
    abs_tol, rel_tol = tolerance
    return abs(va - vb) > max(abs_tol, rel_tol * max(abs(va), abs(vb))) + 1e-9


def _other_measures(defn: dict, info: dict, arms: dict, winner: str | None) -> tuple[str, list[str]]:
    """(akapit o pozostałych miarach, zastrzeżenia: miary przeczące zwycięzcy)."""
    a, b = sorted(arms)
    primary = defn["verdict"]["primary"]
    facts, caveats = [], []
    for name in arms[a]["measures"]:
        if name == primary or name not in info:
            continue
        va, vb = _value(arms, a, name), _value(arms, b, name)
        if va is None or vb is None:
            continue
        label, unit, better, tolerance = info[name]
        fact = f"{label}: {a} {_with_unit(va, unit)}, {b} {_with_unit(vb, unit)}"
        if better is not None:
            if not differs(va, vb, tolerance):
                fact += " (bez istotnej różnicy)"
            else:
                best = a if (va < vb) == (better == "lower") else b
                fact += f" (lepiej w {best})"
                if winner and best != winner:
                    caveats.append(f"Przeciw zaleceniu: {label} wypada lepiej w {best} "
                                   f"({a} {_with_unit(va, unit)}, {b} {_with_unit(vb, unit)}).")
        facts.append(fact)
    lows = [(arms[x]["measures"].get("room_day") or {}).get("min") for x in (a, b)]
    if None not in lows:
        facts.append(f"najniższa zanotowana temperatura pokoju: {a} {_num(lows[0], 1)}°C, {b} {_num(lows[1], 1)}°C")
        if winner and lows[(a, b).index(winner)] < max(lows) - 0.3:
            caveats.append(f"Przeciw zaleceniu: w wariancie {winner} pokój bywał chłodniejszy "
                           f"(minimum {_num(min(lows), 1)}°C).")
    return (f"Pozostałe miary (informacyjnie) — {'; '.join(facts)}." if facts else ""), caveats


def _action(defn: dict, winner: str, settings: dict) -> str:
    body = (defn.get("arms") or {}).get(winner) or {}
    ready, change = [], []
    for name, value in (body.get("overrides") or {}).items():
        current = settings.get(name, False if isinstance(value, bool) else None)
        if current == value:
            ready.append(_settings_text(name, value))
        else:
            now = f" (teraz: {_settings_text(name, current)})" if current is not None else ""
            change.append(_settings_text(name, value) + now)
    steps = []
    if change:
        steps.append(f"Ustaw w Opcjach: {', '.join(change)}. Test sam tego nie zmienia.")
    if ready:
        steps.append(f"W Opcjach jest już ustawione: {', '.join(ready)}.")
    writes = body.get("writes") or []
    if writes and all(w.get("value") == "base" for w in writes):
        steps.append(f"Zostaw nastawy pompy jak przed testem: {', '.join(PARAMS.get(w['param'], w['param']) for w in writes)}.")
    elif writes:
        steps.append(f"Aby zostać przy tym wariancie, ustaw to sam na pompie: {'; '.join(_write_texts(body))}. "
                     f"Po teście wracają wartości wyjściowe.")
    if ready and not change and not writes:
        steps.append("Nic nie musisz zmieniać.")
    return " ".join(steps)


def _low_confidence(verdict: dict) -> bool:
    return bool(verdict.get("winner")) and verdict.get("confidence") == "niska"


def _headline(defn: dict, arms: dict, verdict: dict) -> str:
    winner = verdict.get("winner")
    if _low_confidence(verdict):
        return (f"Bez pewnego zalecenia: lepiej wypadł {_named(defn, winner)}, ale pewność jest niska "
                f"(za mało dób z danymi albo zbyt różna pogoda). Zostaw obecne ustawienia i powtórz test.")
    if winner:
        return f"Zalecany {_named(defn, winner)}."
    spec = defn["verdict"]
    if verdict.get("gain") is None:
        if verdict.get("no_cut_arm"):   # test ogona bez ani jednego cięcia
            return f"Bez zalecenia: {verdict['reason']}. Zostaw obecne ustawienia."
        return "Bez zalecenia: za mało danych do porównania. Zostaw obecne ustawienia."
    if verdict["gain"] == 0:
        return "Bez zalecenia: oba warianty wypadły tak samo. Zostaw obecne ustawienia."
    if verdict["gain"] < (spec.get("min_gain") or 0):
        return "Bez zalecenia: różnica jest mniejsza niż próg. Zostaw obecne ustawienia."
    return f"Bez zalecenia: lepszy wynik nie spełnił warunku bezpieczeństwa ({verdict.get('reason')})."


def _info(defn: dict) -> dict:
    """`INFO` z uwzględnieniem parametrów miar z definicji (`floor_cost` na stopniodzień)."""
    per_hdd = any(isinstance(m, dict) and m.get("name") == "floor_cost" and m.get("per") == "hdd"
                  for m in defn.get("measures") or [])
    if not per_hdd:
        return INFO
    return {**INFO, "floor_cost": ("koszt podłogówki na stopniodzień", *INFO["floor_cost"][1:])}


def explain(defn: dict, result: dict, settings: dict) -> dict | None:
    """`{headline, paragraphs, caveats, action, columns}` dla wyniku A/B z `arms`; inaczej None."""
    arms, verdict = result.get("arms") or {}, result.get("verdict")
    if len(arms) != 2 or not isinstance(verdict, dict) or not (defn.get("verdict") or {}).get("primary"):
        return None
    winner, info = verdict.get("winner"), _info(defn)
    other, caveats = _other_measures(defn, info, arms, winner)
    paragraphs = _primary_paragraphs(defn, info, arms, verdict) + ([other] if other else [])
    names = {n for d in arms.values() for n in d["measures"]}
    return {"headline": _headline(defn, arms, verdict), "paragraphs": paragraphs, "caveats": caveats,
            "action": _action(defn, winner, settings) if winner and not _low_confidence(verdict) else None,
            "columns": {n: info[n][0] for n in names if n in info}}
