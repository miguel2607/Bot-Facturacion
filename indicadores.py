"""Cálculo de los indicadores del panel administrativo. Solo cuentas: no usa la IA."""
from collections import Counter, defaultdict
from datetime import date, timedelta

from store import to_number

PERIODS = {"mes": "Este mes", "anterior": "Mes pasado", "trimestre": "Últimos 3 meses",
           "ano": "Este año", "todo": "Todo"}
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
TOP = 6


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _add_months(day, n):
    """El mismo día n meses después, o el último de ese mes si no existe."""
    month = day.year * 12 + day.month - 1 + n
    year, month = divmod(month, 12)
    last = (date(year + month // 11, (month + 1) % 12 + 1, 1) - timedelta(1)).day
    return date(year, month + 1, min(day.day, last))


def _text(day, year=False):
    return f"{day.day} {MONTHS[day.month - 1]}" + (f" {day.year}" if year else "")


def ranges(period, today):
    """(inicio, fin, inicio anterior, fin anterior). El periodo en curso se compara hasta el mismo día."""
    first = today.replace(day=1)
    if period == "mes":
        return first, _add_months(first, 1) - timedelta(1), _add_months(first, -1), _add_months(today, -1)
    if period == "anterior":
        return _add_months(first, -1), first - timedelta(1), _add_months(first, -2), _add_months(first, -1) - timedelta(1)
    if period == "trimestre":
        return _add_months(first, -2), _add_months(first, 1) - timedelta(1), _add_months(first, -5), _add_months(today, -3)
    if period == "ano":
        return (date(today.year, 1, 1), date(today.year, 12, 31),
                date(today.year - 1, 1, 1), _add_months(today, -12))
    return None, None, None, None


def _buckets(start, end):
    """Divide el periodo en días, semanas, meses o años: [(inicio, fin, etiqueta, nombre completo)]."""
    span, out, day = (end - start).days + 1, [], start
    unit = "día" if span <= 31 else "semana" if span <= 120 else "mes" if span <= 760 else "año"
    while day <= end:
        if unit == "día":
            stop, label, full = day, str(day.day), _text(day, True)
        elif unit == "semana":
            stop = min(day + timedelta(6 - day.weekday()), end)
            label, full = _text(day), f"{_text(day)} a {_text(stop, True)}"
        elif unit == "mes":
            stop = min(_add_months(day.replace(day=1), 1) - timedelta(1), end)
            label, full = MONTHS[day.month - 1], f"{MONTHS[day.month - 1]} {day.year}"
        else:
            stop, label, full = min(date(day.year, 12, 31), end), str(day.year), str(day.year)
        out.append((day, stop, label, full))
        day = stop + timedelta(1)
    return unit, out


def _ranking(rows, key):
    groups = defaultdict(lambda: [0, 0])
    for row in rows:
        groups[row[key]][0] += row["amount"]
        groups[row[key]][1] += 1
    return [{"name": name, "amount": amount, "count": count}
            for name, (amount, count) in sorted(groups.items(), key=lambda g: (-g[1][0], g[0]))]


def compute(invoices, mail, deleted, period, today):
    """invoices: facturas con su categoría; mail: {estado del correo: cuántos}; deleted: borradas."""
    rows = [{"id": i["id"], "category": i["category"], "provider": i.get("provider") or "Sin identificar",
             "day": _day(i.get("issue_date")), "due": _day(i.get("due_date")), "amount": to_number(i.get("total")),
             "tax": to_number(i.get("tax")) or 0, "currency": i.get("currency") or "COP",
             "paid": bool(i.get("paid_at")),
             "helped": bool(i.get("review_reason") or i.get("corrected_by"))} for i in invoices]
    # Las cifras van en la moneda más usada; las demás se informan aparte, nunca se suman.
    currency = Counter(r["currency"] for r in rows).most_common(1)[0][0] if rows else "COP"
    start, end, before_start, before_end = ranges(period, today)

    def between(a, b):
        return [r for r in rows if a is None or (r["day"] and a <= r["day"] <= b)]

    inside = between(start, end)
    main = [r for r in inside if r["currency"] == currency and r["amount"] is not None]
    total = sum(r["amount"] for r in main)
    previous = None
    if before_start:
        old = [r["amount"] for r in between(before_start, before_end)
               if r["currency"] == currency and r["amount"] is not None]
        previous = {"amount": sum(old), "count": len(old),
                    "label": f"{_text(before_start)} a {_text(before_end, True)}"}

    dated = [r for r in main if r["day"]]
    unit, series = "día", []
    if start or dated:
        unit, buckets = _buckets(start or min(r["day"] for r in dated), end or max(r["day"] for r in dated))
        for a, b, label, full in buckets:
            hits = [r["amount"] for r in dated if a <= r["day"] <= b]
            series.append({"label": label, "full": full, "amount": sum(hits), "count": len(hits)})

    providers = _ranking(main, "provider")
    due = sorted((r for r in rows if r["due"] and not r["paid"]), key=lambda r: (r["due"], r["id"]))

    def owed(a, b):
        hits = [r for r in due if (a is None or r["due"] >= a) and r["due"] <= b]
        return {"count": len(hits), "amount": sum(r["amount"] or 0 for r in hits if r["currency"] == currency)}

    others = [r for r in inside if r["currency"] != currency and r["amount"] is not None]
    return {
        "period": period, "currency": currency, "unit": unit, "series": series,
        "total": total, "count": len(inside), "average": total / len(main) if main else None,
        "tax": sum(r["tax"] for r in main), "highest": max((r["amount"] for r in main), default=None),
        "previous": previous, "paid": sum(r["amount"] for r in main if r["paid"]),
        "paid_count": sum(r["paid"] for r in inside),
        "without_total": sum(r["amount"] is None for r in inside),
        "undated": sum(r["day"] is None for r in rows) if start else 0,
        "other_currencies": [{"currency": c, "amount": sum(r["amount"] for r in others if r["currency"] == c),
                              "count": sum(r["currency"] == c for r in others)}
                             for c in sorted({r["currency"] for r in others})],
        "services": _ranking(main, "category"),
        "providers": providers[:TOP], "providers_total": len(providers),
        "providers_rest": sum(p["amount"] for p in providers[TOP:]),
        "today": {
            "review": sum(r["category"] == "Revisar" for r in rows),
            "pending": {"count": sum(not r["paid"] for r in rows),
                        "amount": sum(r["amount"] or 0 for r in rows if not r["paid"] and r["currency"] == currency)},
            "past": owed(None, today - timedelta(1)),
            "week": owed(today, today + timedelta(7)),
            "month": owed(today, today + timedelta(30)),
            "next": [{"id": r["id"], "provider": r["provider"], "due": r["due"].isoformat(), "amount": r["amount"],
                      "currency": r["currency"], "days": (r["due"] - today).days}
                     for r in due if r["due"] >= today][:5],
        },
        "system": {
            "mails": sum(mail.values()), "invoices": len(rows),
            "ignored": mail.get("no es factura", 0) + mail.get("sin adjuntos útiles", 0),
            "duplicates": mail.get("duplicada", 0), "deleted": deleted,
            "alone": round(100 * sum(not r["helped"] for r in rows) / len(rows)) if rows else None,
        },
    }
