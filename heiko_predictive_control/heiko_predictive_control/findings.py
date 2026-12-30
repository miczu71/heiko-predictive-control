"""Wnioski dla domownika (`GET /api/findings`): pytanie, odpowiedź prostym językiem, pewność, fakty i zastrzeżenie.

**Tylko odczyt** i bez nowych statystyk: liczby pochodzą z kafla „Sezon”, raportu, KPI, widoku CWU, testów, propozycji
i planu. `level`: "measured" (z licznika / czujnika) | "likely" (szacunek) | "unknown" (czego brakuje — w treści)
| None (wniosek bez oceny pewności). Awaria jednego źródła psuje tylko wnioski, które go potrzebują."""
from __future__ import annotations

import logging
from datetime import datetime

from . import advisor, analysis, cwu_peak_view, experiments, floor_model, kpi, season
from .testkit.explain import INFO, differs
from .testkit.p0_weather import HIGH_CONF_MIN_DAYS, p0_weather_adjust

logger = logging.getLogger(__name__)

REPORT_STALE_DAYS = 3
PV_SMALL_SHARE = 0.10              # przesuwalne mniej niż 10% prądu z sieci na grzanie = „mało”
TAIL_MEASURES = ("kwh_hdd", "kwh_day", "floor_cost")
NO_REPORT = "Raport jeszcze nie policzony"
UNREADABLE = "Nie udało się odczytać danych."
YES, NO, DUNNO = "tak", "nie", "nie wiadomo"

QUESTIONS = {
    "decision": ("Czy muszę teraz coś zrobić?", "/advisor"),
    "comfort": ("Czy w domu jest ciepło?", "/szczegoly#dom"),
    "cost": ("Ile kosztuje grzanie w tym sezonie?", "/koszty"),
    "house": ("Jak szybko dom traci ciepło?", "/szczegoly#dom"),
    "pump": ("Jak pracuje pompa ciepła?", "/szczegoly#pompa"),
    "worth": ("Co się opłaca?", "/szczegoly#pompa"),
    "model": ("Czy prognozom temperatury można wierzyć?", "/szczegoly#model"),
}
ROWS = {
    "cwu": ("Ciepła woda poza szczytem G13", "/cwu"),
    "g13": ("Przesuwanie grzania pod G13", "/koszty"),
    "tail": ("Odcinanie ogona grzania", "/tests"),
    "pv": ("Grzanie pod produkcję z paneli i tanie godziny", "/szczegoly#pompa"),
    "p0": ("Pompa obiegowa 5/5 zamiast 1/6", "/tests"),
}

_FAILED = object()


class _Unreadable(Exception):
    pass


def _read(name: str, fn):
    try:
        return fn()
    except Exception:
        logger.warning("Wnioski: nie udało się odczytać źródła „%s”", name, exc_info=True)
        return _FAILED


def _need(value):
    if value is _FAILED:
        raise _Unreadable
    return value


def _num(v, digits: int = 1) -> str:
    text = f"{v:.{digits}f}"
    if text.startswith("-") and not float(text):
        text = text[1:]
    return text.replace(".", ",")


def _signed(v, digits: int = 1) -> str:
    return ("+" if round(v, digits) > 0 else "") + _num(v, digits)


def _temp(v, digits: int = 1) -> str:
    return f"{_num(v, digits)}°C"


def _day(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%d.%m")


def _finding(key: str, answer: str, level: str | None, as_of: str | None, facts=(), caveat: str | None = None,
             action: str | None = None, link: str | None = None) -> dict:
    question, default_link = QUESTIONS[key]
    return {"id": key, "question": question, "answer": answer, "level": level, "facts": [list(f) for f in facts],
            "caveat": caveat, "action": action, "link": link or default_link, "as_of": as_of}


def _row(key: str, verdict: str, level: str, answer: str, caveat: str | None = None) -> dict:
    label, link = ROWS[key]
    return {"id": key, "label": label, "verdict": verdict, "level": level, "answer": answer, "caveat": caveat, "link": link}


def _report(report) -> dict:
    """Raport albo pusty słownik, gdy jeszcze nie policzony."""
    return _need(report) or {}


# ── wnioski ──────────────────────────────────────────────────────────────

def _decision(now: datetime, report, pending, running, report_error: str | None) -> dict:
    pending, running = _need(pending), _need(running)
    facts = [("Propozycje czekające na decyzję", str(len(pending)))]
    test = None
    if running is not None:
        test = experiments.def_title(running)
        facts.append(("Trwający test", test))
    age = None
    if report is _FAILED:
        facts.append(("Raport", "nie udało się odczytać"))
    elif report:
        created = datetime.fromisoformat(report["created"]).replace(tzinfo=None)
        age = (now.replace(tzinfo=None) - created).days
        facts.append(("Raport z", _day(report["created"])))
    else:
        facts.append(("Raport", NO_REPORT))
    stale = age is not None and age >= REPORT_STALE_DAYS
    if report_error:
        facts.append(("Ostatnie liczenie raportu", "nie udało się"))
    check = "Otwórz Szczegóły → Dane i dziennik i sprawdź, czy raport się liczy."
    link = action = None
    if pending:
        answer = f"Tak — czekają propozycje do decyzji: {len(pending)}."
        action = "Otwórz Doradcę i zatwierdź albo odrzuć."
    elif test:
        answer, link = f"Nie — trwa test „{test}”. Nie zmieniaj ręcznie ustawień pompy.", "/tests"
    elif report_error:
        answer = "Ostatnie liczenie raportu się nie udało, więc wnioski mogą być nieaktualne."
        link, action = "/szczegoly#dane", check
    elif stale:
        answer = f"Raport jest sprzed {age} dni, więc część wniosków może być nieaktualna."
        link, action = "/szczegoly#dane", check
    else:
        answer = "Nie, nic nie czeka."
    caveat = f"Raport jest sprzed {age} dni." if stale and (pending or test) else None
    return _finding("decision", answer, None, now.isoformat(timespec="minutes"), facts, caveat, action, link)


def _comfort(report) -> dict:
    rep = _report(report)
    c = rep.get("comfort")
    as_of = rep.get("created")
    if not c:
        answer = (NO_REPORT if not rep else
                  "Za mało danych: brakuje godzin z temperaturą wszystkich pokoi w sezonie grzewczym.")
        return _finding("comfort", answer, "unknown", as_of)
    avg, cold = c["average"], c["coldest"]
    below = cold["below_room_min_h"]
    facts = [("Średnio w pokojach", _temp(avg["mean"])), ("Cel", _temp(c["target"]))]
    rooms = {z: r for z, r in c["rooms"].items() if z in c["min_rooms"]}
    if rooms:
        coldest = min(rooms, key=lambda z: rooms[z]["mean"])
        facts.append(("Najzimniejszy pokój", f"{analysis.room_name(rep, coldest)}, średnio {_temp(rooms[coldest]['mean'])}"))
    facts += [("Najniższy odczyt", _temp(cold["min"])),
              (f"Godziny poniżej {_temp(c['room_min'])}", f"{below} z {c['hours']}")]
    season = c.get("season")          # brak w raporcie sprzed 0.41.1, do pierwszego przeliczenia
    if c.get("current"):
        until = f" do {c['until']}" if c.get("until") else ""
        period, caveat = "W tym sezonie (od 15.10)", f"Liczone z godzin grzewczych od 15.10{until}."
    else:
        period = f"Zimą {season}" if season else "W ostatnim pełnym sezonie"
        winter = f"zimy {season}" if season else "ostatniego pełnego sezonu"
        caveat = f"{c.get('why', '')} Liczone z godzin grzewczych {winter}.".lstrip()
    mean = f"średnio {_temp(avg['mean'])} (wszystkie pokoje, cała doba)"
    if below:
        answer = (f"Nie zawsze. {period} {mean}, ale w {below} z {c['hours']} godz. co najmniej w jednym z pilnowanych "
                  f"pokoi było poniżej {_temp(c['room_min'])}.")
        worst = max(rooms, key=lambda z: rooms[z].get("below_h") or 0, default=None)
        if worst and rooms[worst].get("below_h"):
            answer += f" Najczęściej: {analysis.room_name(rep, worst)} ({rooms[worst]['below_h']} godz.)."
    else:
        answer = f"Tak. {period} {mean}, żaden z pilnowanych pokoi nie spadł poniżej {_temp(c['room_min'])}."
    return _finding("comfort", answer, "measured", as_of, facts, caveat)


def _cost(now: datetime, season_data, recent) -> dict:
    data = _need(season_data)
    as_of = now.date().isoformat()
    if not data["active"]:
        return _finding("cost", "Poza sezonem grzewczym (15.10–15.04) — nie ma kosztu sezonu ani porównania.",
                        "unknown", as_of)
    total = data["totals"]["total"]
    compare, forecast = data.get("compare"), data.get("forecast")
    reason = data.get("forecast_reason")
    if not total["kwh"]:
        return _finding("cost", "Brakuje danych o zużyciu od początku sezonu.", "unknown", as_of, caveat=reason)
    answer = f"Od {_day(data['from'])}: {_num(total['kwh'], 0)} kWh, ok. {_num(total['pln'], 0)} zł."
    facts = [("Od początku sezonu", f"{_num(total['kwh'], 0)} kWh, {_num(total['pln'], 0)} zł")]
    caveats = []
    if data.get("data_from"):
        caveats.append(f"Komplet dzienników jest dopiero od {_day(data['data_from'])} — suma i szacunek są zaniżone "
                       "o wcześniejsze doby.")
    if forecast:
        facts.append(("Cały sezon (szacunek)", f"{_num(forecast['kwh_total'], 0)} kWh, {_num(forecast['pln_total'], 0)} zł"))
        caveats.append("Kwota na cały sezon to szacunek z pogody poprzedniej zimy.")
    elif reason:
        caveats.append(f"Szacunku na cały sezon nie ma. {reason}")
    if compare:
        main = compare.get("pct_model")
        main = compare.get("pct_hdd") if main is None else main
        raw = compare.get("pct")
        if main is not None:
            change = _num(abs(main), 0)
            answer += (" Po uwzględnieniu pogody pompa zużywa " +
                       ("tyle samo prądu co rok wcześniej." if change == "0" else
                        f"o {change}% {'więcej' if main > 0 else 'mniej'} prądu niż rok wcześniej."))
            facts.append(("Rok do roku po uwzględnieniu pogody", f"{_signed(main)}%"))
        if compare.get("pct_model") is not None and compare.get("pct_hdd") is not None:
            facts.append(("Rok do roku na stopniodzień (jak w kaflu „Sezon”)", f"{_signed(compare['pct_hdd'])}%"))
        if raw is not None:
            facts.append(("Rok do roku bez korekty", f"{_signed(raw)}%"))
        facts += [("Średnio na dworze teraz", _temp(compare["temp_c"])),
                  ("Średnio na dworze rok temu", _temp(compare["prev_temp_c"]))]
        if compare.get("pred_kwh") is not None:
            facts.append(("Z różnicy zużycia tłumaczy pogoda",
                          f"{_signed(compare['pred_kwh'] - compare['prev_kwh'], 0)} kWh z "
                          f"{_signed(compare['kwh'] - compare['prev_kwh'], 0)} kWh"))
        if main is not None and raw is not None:
            caveats.insert(0, "Przyczyna różnicy nie jest znana, a wynik zależy od sposobu uwzględnienia pogody "
                              f"(bez korekty {_signed(raw)}%, z korektą {_signed(main)}%).")
        else:
            caveats.insert(0, "Przyczyna różnicy nie jest znana; korekty o pogodę nie dało się policzyć.")
    elif data.get("source_error"):
        caveats.append("Porównania z zeszłym rokiem też nie ma z tego samego powodu.")
    else:
        caveats.append(f"Brakuje porównania z zeszłym rokiem: potrzeba co najmniej {season.MIN_DAYS} dób z danymi w obu latach.")
    if recent is _FAILED:
        facts.append(("Prąd w szczycie popołudniowym (7 dni)", "nie udało się odczytać"))
    elif recent:
        facts.append(("Prąd w szczycie popołudniowym (7 dni)", f"{_num(recent['share'] * 100, 0)}%"))
    return _finding("cost", answer, "measured", as_of, facts, " ".join(caveats) or None)


def _house(report) -> dict:
    rep = _report(report)
    as_of = rep.get("created")
    if not rep:
        return _finding("house", NO_REPORT, "unknown", as_of)
    facts = []
    for entity, data in (rep.get("rooms") or {}).items():
        night = None if entity == "rank_cooling" else data.get("night")
        if night:
            k = night["median_k_h"]
            text = "nie stygnie" if k >= 0 else f"1°C w ok. {_num(1 / abs(k), 0)} godz."
            facts.append((f"Nocą stygnie: {analysis.room_name(rep, entity)}", text))
    bal = rep.get("balance")
    if not bal or not bal.get("reliable"):
        answer = ("Brakuje dobowych danych o zużyciu i temperaturze." if not bal else
                  f"Jeszcze nie wiadomo. Dób z grzaniem: {bal['days_heating']}, bez grzania: {bal['days_flat']}; potrzeba co "
                  f"najmniej {analysis.BALANCE_MIN_SIDE_DAYS} z każdej strony i wyraźnej zależności od temperatury.")
        return _finding("house", answer, "unknown", as_of, facts)
    answer = (f"Ogrzewanie jest potrzebne poniżej ok. {_temp(bal['tb_c'])} na dworze; każdy 1°C chłodniej to ok. "
              f"{_num(bal['slope_kwh_k'])} kWh prądu więcej na dobę.")
    if bal.get("w_per_k") is not None:
        facts.insert(0, ("Straty ciepła domu", f"ok. {_num(bal['w_per_k'], 0)} W na 1°C"))
    return _finding("house", answer, "likely", as_of, facts,
                    "Szacunek z dobowego zużycia; spadki w pokojach to nocne pomiary przy stojącej pompie.")


def _pump(report) -> dict:
    rep = _report(report)
    as_of = rep.get("created")
    if not rep:
        return _finding("pump", NO_REPORT, "unknown", as_of)
    facts = []
    cycling = rep.get("cycling")
    if cycling:
        cls, c = max(cycling.items(), key=lambda kv: kv[1]["runs"])
        facts.append((f"Cykle grzania przy ok. {cls}°C", str(c["runs"])))
        if c.get("median_min") is not None:
            facts.append(("Typowy odstęp między startami", f"{_num(c['median_min'], 0)} min"))
        facts.append(("Krótkie cykle", f"{_num(c['short_share'] * 100, 0)}%"))
    reg = (rep.get("cop_curve") or {}).get("regression")
    if not reg:
        return _finding("pump", "Brakuje próbek z pracy grzania przy różnych temperaturach, żeby ocenić sprawność.",
                        "unknown", as_of, facts)
    facts.insert(0, ("Ciepło z 1 kWh prądu (średnio)", f"ok. {_num(reg['mean_cop'])} kWh"))
    facts.insert(1, ("Sprawność na 1°C cieplej na dworze", f"{_signed(reg['pct_per_out_c'])}%"))
    answer = f"Z 1 kWh prądu robi średnio ok. {_num(reg['mean_cop'])} kWh ciepła."
    return _finding("pump", answer, "likely", as_of, facts, "Sprawność jest szacowana z czujników pompy, nie z licznika ciepła.")


def _model(report, plan) -> dict:
    rep, plan = _report(report), _need(plan)
    as_of = rep.get("created")
    if not rep:
        return _finding("model", NO_REPORT, "unknown", as_of)
    identified = bool((plan.get("model") or {}).get("identified"))
    oos = (rep.get("floor_fit") or {}).get("out_of_sample") or {}
    h6 = oos.get("h6")
    caveat = None if identified else "Bezwładność domu nie została jeszcze zmierzona testem."
    if not h6:
        return _finding("model", "Brakuje prognoz spoza okresu dopasowania, żeby ocenić model.", "unknown", as_of,
                        caveat=caveat)
    facts = [("Błąd prognozy na 6 godz.", _temp(h6["rmse"], 2)),
             ("Błąd przy założeniu „bez zmian”", _temp(h6["persist"], 2)),
             ("Dób sprawdzonych", str(oos.get("days")))]
    if h6["rmse"] >= h6["persist"]:
        answer, level = ("Jeszcze nie — prognoza na 6 godz. nie jest lepsza niż założenie, że temperatura się nie zmieni.",
                         "unknown")
    elif not oos.get("reliable"):
        answer, level = (f"Jeszcze nie wiadomo — brakuje dób do sprawdzenia (jest {oos.get('days')}, potrzeba "
                         f"{analysis.COND_MIN_DAYS}).", "unknown")
    else:
        answer, level = f"W miarę tak — prognoza na 6 godz. myli się typowo o {_temp(h6['rmse'], 2)}.", "likely"
    return _finding("model", answer, level, as_of, facts, caveat)


# ── co się opłaca ────────────────────────────────────────────────────────

def _cwu(view) -> dict:
    week = _need(view)["week"]
    if not week["cycles"] or not week["workdays"]:
        return _row("cwu", DUNNO, "unknown",
                    "Brakuje cykli ciepłej wody albo godzin szczytu z dni roboczych w ostatnich 7 dobach.")
    if not week["peak_starts"]:
        return _row("cwu", YES, "measured", "Udaje się: w ostatnich 7 dobach woda ani razu nie ruszyła w szczycie.")
    return _row("cwu", NO, "measured",
                f"Nie w pełni: {week['peak_starts']} z {week['cycles']} grzań wody ruszyło w szczycie "
                f"(w szczycie ok. {_num(week['peak_pln'], 2)} zł w 7 dób).")


def _savings_row(key: str, mode: str, data: dict, caveat: str) -> dict:
    savings = data.get("savings") if data["active"] else None
    if not data["active"]:
        return _row(key, DUNNO, "unknown", "Poza sezonem grzewczym — brakuje dób do porównania.")
    if not savings or savings["status"] != "ok":
        why = (savings or {}).get("reason") or "Brakuje rozliczenia oszczędności."
        return _row(key, DUNNO, "unknown", why)
    part = savings["by_mode"].get(mode)
    if not part or part["verdict"] == "za mało danych":
        have = part["days"] if part else 0
        return _row(key, DUNNO, "unknown", f"Dób tylko z tym trybem jest {have} — za mało do porównania.", caveat)
    if part["verdict"] not in ("oszczędność", "strata"):
        return _row(key, DUNNO, "unknown",
                    f"Brakuje dowodu: dób z tym trybem jest {part['days']}, a różnica nie wychodzi poza zwykłe wahania.", caveat)
    saved = part["verdict"] == "oszczędność"
    pln = "" if part["pln"] is None else f", ok. {_num(abs(part['pln']), 0)} zł"
    answer = (f"{'Oszczędza' if saved else 'Zużywa więcej'}: ok. {_num(abs(part['kwh']), 0)} kWh{pln} "
              f"w {part['days']} dobach.")
    return _row(key, YES if saved else NO, "likely", answer, caveat)


def _g13(season_data) -> dict:
    """Rozliczenie liczy tylko kWh, a G13 przesuwa grzanie na tańsze godziny, więc o opłacalności nic nie mówi."""
    data = _need(season_data)
    answer = "Ile to daje w złotówkach, nie wiadomo (rozliczenie nie liczy cen stref)."
    if not data["active"]:
        return _row("g13", DUNNO, "unknown", answer, "Poza sezonem grzewczym — brakuje dób do porównania.")
    savings = data.get("savings") or {}
    if savings.get("status") != "ok":
        return _row("g13", DUNNO, "unknown", answer, savings.get("reason") or "Brakuje rozliczenia oszczędności.")
    part = savings["by_mode"].get("g13")
    if part and part["verdict"] in ("oszczędność", "strata"):
        size = "mniejsze" if part["verdict"] == "oszczędność" else "większe"
        answer += f" Zużycie prądu o ok. {_num(abs(part['kwh']), 0)} kWh {size} w {part['days']} dobach."
    return _row("g13", DUNNO, "unknown", answer)


def _conflict(result: dict) -> bool:
    """Czy miary energii i kosztu z testu A/B wskazują różne warianty (różnice poniżej progu z opisu testu się nie liczą)."""
    arms = result.get("arms") or {}
    if len(arms) != 2:
        return False
    a, b = sorted(arms)
    sides = set()
    for name in TAIL_MEASURES:
        va, vb = (((arms[x].get("measures") or {}).get(name) or {}).get("value") for x in (a, b))
        if va is None or vb is None:
            continue
        if differs(va, vb, INFO[name][3]):
            sides.add(va < vb)
    return len(sides) == 2


def _tail(season_data, test) -> dict:
    data, test = _need(season_data), _need(test)
    if test and _conflict(test["result"]):
        return _row("tail", DUNNO, "unknown", "Wyniki testu są sprzeczne: jedna miara wskazuje na odcinanie, inna przeciw.",
                    "Potrzebny dłuższy test przy podobnej pogodzie.")
    return _savings_row("tail", "tail_cut", data, "Szacunek z porównania dób z trybem i bez niego przy tej samej pogodzie.")


def _pv(report) -> dict:
    rep = _report(report)
    if not rep:
        return _row("pv", DUNNO, "unknown", NO_REPORT)
    pv = rep.get("pv_shift")
    if not pv or not pv["reliable"]:
        have = pv["days"] if pv else 0
        return _row("pv", DUNNO, "unknown",
                    f"Brakuje danych: dób grzewczych z pomiarem sieci jest {have} (potrzeba {analysis.COND_MIN_DAYS} "
                    "i zmierzonej bezwładności domu).")
    best = max((pv["surplus"], pv["cheap"]), key=lambda p: p["kwh"])
    small = best["kwh"] < PV_SMALL_SHARE * pv["heating_grid_kwh"] or best["kwh"] <= 0
    answer = (f"{'Mało' if small else 'Warto spróbować'}: najwyżej {_num(best['kwh'], 0)} kWh, "
              f"ok. {_num(best['pln'], 0)} zł w {pv['days']} dobach.")
    return _row("pv", NO if small else YES, "likely", answer, "To górna granica, nie obietnica oszczędności.")


def _p0(report, test) -> dict:
    """Zwycięzcę testu wybiera tylko rozrzut temperatur, więc „tak” wymaga jeszcze niewiększego zużycia po korekcie o pogodę."""
    test = _need(test)
    if not test or not test["result"].get("verdict"):
        return _row("p0", DUNNO, "unknown", "Brakuje zakończonego testu pompy obiegowej z wynikiem.")
    result = test["result"]
    balance = None if report is _FAILED else (report or {}).get("balance")
    adj = p0_weather_adjust(result, balance)
    even = result["verdict"] == "5/5"
    temps = ("Przy 5/5 temperatury w pokojach były równiejsze niż przy 1/6." if even else
             "Przy 5/5 temperatury w pokojach nie były wyraźnie lepsze niż przy 1/6.")
    extra = adj.get("extra_adj_kwh_day")
    if extra is None:
        power = "O prądzie nie wiadomo: zużycia nie dało się porównać z uwzględnieniem pogody."
    elif not extra:
        power = "Prądu pompa zużywała przy 5/5 tyle samo."
    else:
        power = f"Prądu pompa zużywała przy 5/5 o ok. {_num(abs(extra), 2)} kWh na dobę {'więcej' if extra > 0 else 'mniej'}."
    answer = f"{temps} {power}"
    if adj["confidence"] != "wysoka":
        return _row("p0", DUNNO, "unknown",
                    f"{answer} Pewność testu jest niska: potrzeba co najmniej {HIGH_CONF_MIN_DAYS} dób na wariant "
                    f"(wbudowany test daje {experiments.P0_DAYS // 2}) i podobnej pogody.")
    if extra is None or (not even and extra < 0):
        return _row("p0", DUNNO, "unknown", answer)
    return _row("p0", YES if even and extra <= 0 else NO, "likely", answer)


def _worth(now: datetime, rows: list[dict]) -> dict:
    parts = []
    for verdict, label in ((YES, "Tak"), (NO, "Nie"), (DUNNO, "Nie wiadomo")):
        names = [r["label"] for r in rows if r["verdict"] == verdict]
        if names:
            parts.append(f"{label}: {', '.join(names)}.")
    return {**_finding("worth", " ".join(parts), None, now.isoformat(timespec="minutes")), "rows": rows}


# ── źródła domyślne ──────────────────────────────────────────────────────

def _pending(conn, now: datetime) -> list[dict]:
    return advisor.list_proposals(conn, now)["pending"]


def _plan(conn, settings: dict) -> dict:
    """Plan i model jak w `/api/plan`."""
    return {"plan": settings.get("heiko_plan"),
            "model": floor_model.FloorModel.from_dict(settings.get("floor_model_state")).as_dict()}


def build(conn, settings: dict, now: datetime, *, season_build=season.build, load_report=analysis.load_report,
          recent_kpi=kpi.recent_kpi, cwu_build=cwu_peak_view.build, last_test=experiments.last_done, pending=_pending,
          running_test=experiments.running_test, plan=_plan,
          report_error=lambda: analysis.report_state["error"]) -> dict:
    """`{findings, generated}`. `now` ze strefą; widoki liczące na czasie lokalnym dostają go bez niej."""
    local = now.replace(tzinfo=None)
    report = _read("raport", lambda: load_report(conn))
    season_data = _read("sezon", lambda: season_build(conn, settings, now))
    recent = _read("kpi", lambda: recent_kpi(conn, local, settings.get("peak_baseline")))
    cwu = _read("cwu", lambda: cwu_build(conn, settings, local))
    tail_test = _read("test ogona", lambda: last_test(conn, "ogon_ab"))
    p0_test = _read("test P0", lambda: last_test(conn, "p0_ab"))
    proposals = _read("propozycje", lambda: pending(conn, local))
    running = _read("trwający test", lambda: running_test(conn))
    model_plan = _read("plan", lambda: plan(conn, settings))

    def safe(name: str, fn, fallback):
        try:
            return fn()
        except Exception as exc:
            if not isinstance(exc, _Unreadable):             # źródło zalogowane już w `_read`
                logger.warning("Wnioski: „%s” nie dał się złożyć", name, exc_info=True)
            return fallback()

    def finding(key: str, fn):
        return safe(key, fn, lambda: _finding(key, UNREADABLE, "unknown", None))

    def row(key: str, fn):
        return safe(key, fn, lambda: _row(key, DUNNO, "unknown", UNREADABLE))

    rows = [row("cwu", lambda: _cwu(cwu)),
            row("g13", lambda: _g13(season_data)),
            row("tail", lambda: _tail(season_data, tail_test)),
            row("pv", lambda: _pv(report)),
            row("p0", lambda: _p0(report, p0_test))]
    findings = [finding("decision", lambda: _decision(now, report, proposals, running, report_error())),
                finding("comfort", lambda: _comfort(report)),
                finding("cost", lambda: _cost(now, season_data, recent)),
                finding("house", lambda: _house(report)),
                finding("pump", lambda: _pump(report)),
                finding("worth", lambda: _worth(now, rows)),
                finding("model", lambda: _model(report, model_plan))]
    return {"findings": findings, "generated": now.isoformat(timespec="minutes")}
