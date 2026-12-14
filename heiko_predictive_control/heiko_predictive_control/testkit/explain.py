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
    if value == "base":
        return f"{what}: jak przed testem"
    return f"{what} = {_num(value) if isinstance(value, (int, float)) else value}"


def arm_text(defn: dict, arm: str) -> str:
    """Nazwa wariantu: `label` z definicji albo opis z `overrides`/`writes`."""
    body = (defn.get("arms") or {}).get(arm) or {}
    if body.get("label"):
        return body["label"]
    parts = [_settings_text(k, v) for k, v in (body.get("overrides") or {}).items()]
    parts += [_settings_text(w.get("param"), w.get("value")) for w in body.get("writes") or []]
    return ", ".join(dict.fromkeys(parts))


def _named(defn: dict, arm: str) -> str:
    text = arm_text(defn, arm)
    return f"wariant {arm} ({text})" if text else f"wariant {arm}"


def _value(arms: dict, arm: str, name: str):
    return (arms[arm]["measures"].get(name) or {}).get("value")


def _daily(arms: dict, arm: str, name: str) -> list[float]:
    return [p["value"] for p in (arms[arm]["measures"].get(name) or {}).get("per_day") or []]


def _primary_paragraphs(defn: dict, arms: dict, verdict: dict) -> list[str]:
    spec, name = defn["verdict"], defn["verdict"]["primary"]
    label, unit = INFO.get(name, (name, "", None, (0, 0)))[:2]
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


def _other_measures(defn: dict, arms: dict, winner: str | None) -> tuple[str, list[str]]:
    """(akapit o pozostałych miarach, zastrzeżenia: miary przeczące zwycięzcy)."""
    a, b = sorted(arms)
    primary = defn["verdict"]["primary"]
    facts, caveats = [], []
    for name in arms[a]["measures"]:
        if name == primary or name not in INFO:
            continue
        va, vb = _value(arms, a, name), _value(arms, b, name)
        if va is None or vb is None:
            continue
        label, unit, better, (abs_tol, rel_tol) = INFO[name]
        fact = f"{label}: {a} {_with_unit(va, unit)}, {b} {_with_unit(vb, unit)}"
        diff = abs(va - vb)
        if better is not None:
            if diff <= max(abs_tol, rel_tol * max(abs(va), abs(vb))) + 1e-9:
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
    steps = []
    for name, value in (body.get("overrides") or {}).items():
        current = settings.get(name, False if isinstance(value, bool) else None)
        wanted = _settings_text(name, value)
        if current == value:
            steps.append(f"W Opcjach jest już ustawione: {wanted}. Nic nie musisz zmieniać.")
        else:
            now = f" (teraz: {_settings_text(name, current)})" if current is not None else ""
            steps.append(f"Ustaw w Opcjach: {wanted}{now}. Test sam tego nie zmienia.")
    writes = {(w.get("param"), w.get("value")) for w in body.get("writes") or []}
    for param, value in sorted(writes, key=str):
        if value == "base":
            steps.append(f"Zostaw {PARAMS.get(param, param)} jak przed testem (test przywraca tę wartość).")
        else:
            steps.append(f"Aby zostać przy tym wariancie, ustaw ręcznie na pompie: {_settings_text(param, value)} "
                         f"(po teście wraca wartość wyjściowa).")
    return " ".join(steps)


def _headline(defn: dict, arms: dict, verdict: dict) -> str:
    winner = verdict.get("winner")
    if winner:
        return f"Zalecany {_named(defn, winner)}."
    spec = defn["verdict"]
    if verdict.get("gain") is None:
        return "Bez zalecenia: za mało danych do porównania. Zostaw obecne ustawienia."
    if verdict["gain"] == 0:
        return "Bez zalecenia: oba warianty wypadły tak samo. Zostaw obecne ustawienia."
    if verdict["gain"] < (spec.get("min_gain") or 0):
        return "Bez zalecenia: różnica jest mniejsza niż próg. Zostaw obecne ustawienia."
    return f"Bez zalecenia: lepszy wynik nie spełnił warunku bezpieczeństwa ({verdict.get('reason')})."


def explain(defn: dict, result: dict, settings: dict) -> dict | None:
    """`{headline, paragraphs, caveats, action, columns}` dla wyniku A/B z `arms`; inaczej None."""
    arms, verdict = result.get("arms") or {}, result.get("verdict")
    if len(arms) != 2 or not isinstance(verdict, dict) or not (defn.get("verdict") or {}).get("primary"):
        return None
    winner = verdict.get("winner")
    other, caveats = _other_measures(defn, arms, winner)
    paragraphs = _primary_paragraphs(defn, arms, verdict) + ([other] if other else [])
    names = {n for d in arms.values() for n in d["measures"]}
    return {"headline": _headline(defn, arms, verdict), "paragraphs": paragraphs, "caveats": caveats,
            "action": _action(defn, winner, settings) if winner else None,
            "columns": {n: INFO[n][0] for n in names if n in INFO}}
