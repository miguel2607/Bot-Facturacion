"""Paneles solares: lo que generan, según la página del hotel, y lo que eso ahorra según los recibos de luz."""
import calendar
import re
from datetime import date, datetime, timedelta, timezone

import requests

from store import month_of, other_data, to_number

NAME = "Ahorro solar"  # también es el nombre del permiso para ver esta página
LIGHT = "Luz"             # de este servicio salen los kWh comprados y su precio
PANELS = "Paneles solares"  # y de este, lo que se paga por la energía de los paneles
COLOMBIA = timezone(timedelta(hours=-5))
HEALTH = {1: "Sin conexión", 2: "Con una falla", 3: "Funcionando bien"}
PRICE_RANGE = (100, 5000)  # pesos por kWh; fuera de aquí, el recibo se leyó mal
MAX_MONTH = 10_000_000     # kWh
MAX_PERIOD = 100           # días que puede cobrar un recibo
_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
_NAME = r"(ene|feb|mar|abr|may|jun|jul|ago|sep|set|oct|nov|dic)[a-z]*\.?"
_TO = r"\s*(?:al?|hasta(?:\s+el)?|-|–)\s*"


def read_plant(url):
    """Pide el dato más reciente. Falla con ValueError si la respuesta no es la esperada."""
    resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (compatible)"})
    resp.raise_for_status()
    return parse_plant(resp.json())


def parse_plant(data):
    try:
        values = data["data"][0]["dataItemMap"]
        at = datetime.fromtimestamp(data["params"]["currentTime"] / 1000, COLOMBIA)
        day, month, total = (to_number(values[k]) for k in ("day_power", "month_power", "total_power"))
    except (KeyError, IndexError, TypeError, ValueError, OverflowError, OSError):
        raise ValueError("la página del hotel no entregó los datos de los paneles") from None
    if None in (day, month, total) or min(day, month, total) < 0:
        raise ValueError("los datos de los paneles llegaron incompletos")
    if month > total + 1 or day > month + 1 or (at.day == 1 and month > day + 1):
        # Pasa a medianoche: el día o el mes cambia antes que el otro. En la próxima vuelta ya coincide.
        raise ValueError("los datos de los paneles se están actualizando")
    return {"at": at.strftime("%Y-%m-%d %H:%M"), "day": day, "month": month, "total": total,
            "health": values.get("real_health_state")}


def _kwh_in(text):
    found = re.search(r"(\d[\d.,]*)\s*kwh", text, re.I)
    return to_number(found[1].rstrip(".,")) if found else None


def bill_energy(inv):
    """(kWh, valor de esa energía) de un recibo de luz; (None, None) si no se leen."""
    kwh, amount = to_number(inv.get("energy_kwh")), to_number(inv.get("energy_amount"))
    if kwh is None:  # recibos leídos antes de que existiera ese dato: está en sus conceptos
        items = [i for i in inv.get("items") or [] if isinstance(i, dict)]
        found = [(_kwh_in(str(i.get("description"))), to_number(i.get("amount"))) for i in items
                 if "reactiva" not in str(i.get("description")).lower()]
        found = [(k, a) for k, a in found if k]
        kwh = sum(k for k, _ in found) or None
        amount = sum(a for _, a in found) if found and all(a is not None for _, a in found) else None
    if not kwh or kwh < 0:
        return None, None
    good = amount and inv.get("currency") == "COP" and PRICE_RANGE[0] <= amount / kwh <= PRICE_RANGE[1]
    return kwh, amount if good else None


def _day(year, month, day):
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def _number(name):
    return _MONTHS.index("sep" if name == "set" else name) + 1


def read_period(text):
    """(primer día, último día) de un texto como «18 oct al 17 nov 2026», o None."""
    text = " ".join(text.lower().split())
    found = re.search(r"(20\d\d)-(\d\d?)-(\d\d?)" + _TO + r"(20\d\d)-(\d\d?)-(\d\d?)", text)
    if found:
        return _day(*found.groups()[:3]), _day(*found.groups()[3:])
    found = re.search(r"(\d\d?)/(\d\d?)/(20\d\d)" + _TO + r"(\d\d?)/(\d\d?)/(20\d\d)", text)
    if found:
        a, b, c, d, e, f = found.groups()
        return _day(c, b, a), _day(f, e, d)
    of = r"\s*(?:de\s+|del\s+|[-/]\s*)?"
    found = re.search(rf"\b(\d\d?)(?:{of}{_NAME}(?:{of}(20\d\d))?)?{_TO}(\d\d?){of}{_NAME}{of}(20\d\d)", text)
    if found:
        first, name, first_year, last, last_name, year = found.groups()
        end_month = _number(last_name)
        month = _number(name) if name else end_month
        return _day(first_year or int(year) - (month > end_month), month, first), _day(year, end_month, last)
    found = re.search(rf"\b{_NAME}{of}(20\d\d)", text)
    if found:  # solo dice el mes
        year, month = int(found[2]), _number(found[1])
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    return None


def bill_period(inv):
    """Los días de consumo que cobra un recibo, o None si no se sabe."""
    options = [f"{inv.get('energy_from')} a {inv.get('energy_to')}"]
    # Recibos leídos antes de que existieran esos datos: está entre los demás datos o en el resumen.
    options += [value for label, value in other_data(inv) if re.search(r"per[ií]odo", label, re.I)]
    options += [m[1] for m in re.finditer(r"per[ií]odo(.{1,75})", str(inv.get("summary") or ""), re.I | re.S)]
    issued = re.match(r"20\d\d-\d\d-\d\d", str(inv.get("issue_date") or ""))
    issued = issued and _day(*issued[0].split("-"))
    for text in options:
        start, end = read_period(text) or (None, None)
        if not start or not end or not 0 <= (end - start).days < MAX_PERIOD:
            continue
        if issued and not -10 <= (issued - end).days <= 200:  # no es el consumo de este recibo
            continue
        return start, end
    return None


def split_days(start, end):
    """{mes: conjunto de sus días} entre dos fechas."""
    months = {}
    for n in range((end - start).days + 1):
        day = start + timedelta(days=n)
        months.setdefault(day.isoformat()[:7], set()).add(day)
    return months


def generation(readings, manual, billed=None):
    """{mes: (kWh, si está completo, de dónde salió)} con las lecturas, las facturas de paneles y lo escrito a mano."""
    last = {}
    for r in readings:  # vienen de la más antigua a la más nueva
        last[r["day"][:7]] = r
    billed = {m: (kwh, True, "factura") for m, kwh in (billed or {}).items()}
    result = {**{m: (kwh, True, "mano") for m, kwh in manual.items()}, **billed}
    for month, r in last.items():
        year, number = int(month[:4]), int(month[5:])
        kwh, complete = r["month"], int(r["day"][8:]) == calendar.monthrange(year, number)[1]
        after = last.get(f"{year + number // 12}-{number % 12 + 1:02d}")
        if after and not complete:
            # El panel estuvo apagado al final del mes: el acumulado de la planta dice lo que faltó.
            kwh, complete = max(kwh, round((after["total"] - after["month"]) - (r["total"] - r["month"]), 2)), True
        if complete or month not in billed:
            result[month] = (kwh, complete, "planta")
    return result


def _price(bills):
    priced = [b for b in bills if b["amount"]]
    kwh = sum(b["kwh"] for b in priced)
    return sum(b["amount"] for b in priced) / kwh if kwh else None


def _nearest_price(parts, year):
    """(precio del kWh, de qué año es): el de ese año o, si no hay, el del más cercano que tenga."""
    for other in sorted({p["month"][:4] for p in parts}, key=lambda y: (abs(int(y) - int(year)), y)):
        price = _price([p for p in parts if p["month"][:4] == other])
        if price is not None:
            return price, other
    return None, None


def solar_bills(invoices):
    """(kWh de cada mes que las facturas de paneles cubren completo, lo que cobran por mes)."""
    parts = []
    for inv in invoices:
        kwh, amount = bill_energy(inv) if inv["category"] == PANELS else (None, None)
        period = kwh and bill_period(inv)
        if not period:
            continue
        spread = split_days(*period)
        size = sum(len(d) for d in spread.values())
        for month, days in spread.items():
            share = len(days) / size
            parts.append({"month": month, "kwh": kwh * share, "amount": amount and amount * share, "days": days})
    full = {}
    for month in {p["month"] for p in parts}:
        here = [p for p in parts if p["month"] == month]
        if len(set().union(*(p["days"] for p in here))) == calendar.monthrange(int(month[:4]), int(month[5:]))[1]:
            full[month] = round(sum(p["kwh"] for p in here), 2)
    return full, parts


def summary(year, readings, manual, invoices, latest, today):
    """Todo lo que muestra la página para un año."""
    from_bills, solar_parts = solar_bills(invoices)
    made = generation(readings, manual, from_bills)
    bills, parts = [], []  # los recibos, y lo que cada uno cobra de cada mes
    for inv in invoices:
        month = month_of(inv.get("issue_date"))
        if inv["category"] != LIGHT or not month.startswith("20"):
            continue
        kwh, amount = bill_energy(inv)
        total = to_number(inv.get("total")) if inv.get("currency") == "COP" else None
        period = bill_period(inv)
        bills.append({"year": month[:4], "total": total or 0, "unread": not kwh, "guessed": bool(kwh) and not period})
        # Sin periodo no se sabe de qué días es: cuenta en el mes de su fecha, sin darlo por completo.
        spread = split_days(*period) if period else {month: set()}
        size = sum(len(d) for d in spread.values())
        for m, covered in spread.items():
            share = len(covered) / size if size else 1
            parts.append({"month": m, "kwh": (kwh or 0) * share, "amount": amount and amount * share,
                          "days": covered if kwh else set()})
    now = today.isoformat()[:7]
    years = sorted({now[:4], *(m[:4] for m in made), *(p["month"][:4] for p in parts), *(b["year"] for b in bills)}, reverse=True)

    mine = [b for b in bills if b["year"] == year]
    used = [p for p in parts if p["month"][:4] == year]
    price, price_from = _nearest_price(parts, year)
    solar_price, solar_from = _nearest_price(solar_parts, year)
    # La energía de los paneles también se paga: solo se ahorra la diferencia.
    gain = None if price is None else price - (solar_price or 0)
    months = []
    for number in range(1, 13):
        month = f"{year}-{number:02d}"
        kwh, complete, source = made.get(month, (None, False, None))
        here = [p for p in used if p["month"] == month]
        size, covered = calendar.monthrange(int(year), number)[1], len(set().union(*(p["days"] for p in here)))
        partial = kwh is not None and not complete and month != now
        months.append({"month": month, "made": kwh, "source": source, "future": month > now, "current": month == now,
                       "partial": partial,
                       "bought": round(sum(p["kwh"] for p in here), 2) if any(p["kwh"] for p in here) else None,
                       "bills": len(here), "days": size, "covered": covered,
                       # Solo se comparan meses terminados, con todos sus días en los dos lados.
                       "fair": kwh is not None and not partial and month < now and covered == size,
                       "saved": None if kwh is None or gain is None else round(kwh * gain)})
    known = [m["made"] for m in months if m["made"] is not None]
    saved = round(sum(known), 2) if known else None
    days = [{"day": r["day"], "kwh": r["kwh"]} for r in readings
            if r["day"] > (today - timedelta(days=30)).isoformat()]
    return {"year": year, "years": years, "months": months, "saved_kwh": saved,
            "saved_money": None if saved is None or gain is None else round(saved * gain),
            "solar_price": solar_price, "solar_from": solar_from,
            "price": price, "price_from": price_from,
            "bought_kwh": round(sum(p["kwh"] for p in used), 2), "billed": sum(b["total"] for b in mine),
            "bills": len(mine), "unread": sum(b["unread"] for b in mine),
            "guessed": sum(b["guessed"] for b in mine),
            "missing": [m["month"] for m in months if m["made"] is None and not m["future"]],
            "days": days, "plant": latest and {**latest, "state": HEALTH.get(latest["health"])}}


def read_months(data, readings, today, billed=()):
    """Lo que alguien escribió: {mes: kWh, o None para borrarlo}. Falla con ValueError."""
    values = data.get("months")
    if not isinstance(values, dict) or not values:
        raise ValueError("Petición no válida.")
    real, now, result = {*billed, *(r["day"][:7] for r in readings)}, today.isoformat()[:7], {}
    for month, value in values.items():
        if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month) or month >= now:
            raise ValueError("Solo se pueden escribir meses que ya terminaron.")
        if month in real:
            raise ValueError("Ese mes ya tiene los datos de la planta.")
        text = str(value or "").strip() if not isinstance(value, bool) else "?"
        kwh = to_number(text) if re.fullmatch(r"[\d.,]+", text) else None
        if text and (kwh is None or kwh > MAX_MONTH):
            raise ValueError("Escribe los kWh solo con números, por ejemplo 11.046,4.")
        result[month] = kwh if text else None
    return result
