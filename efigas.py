"""Lee los recibos de gas de Efigas de su propio PDF: datos exactos y sin gastar IA."""
import io
import re
from datetime import date

from pypdf import PdfReader

NIT = "800202395"
# Código con el que Efigas marca el código de barras de todos sus recibos: referencia y total a pagar.
BARCODE = re.compile(r"\(415\)7709998002425\(8020\)(\d+)\(3900\)(\d+)\(96\)\d{8}")
MONTHS = ("ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC")
AMOUNT = r"-?\d[\d.,]*"


def _pesos(text):
    """Los recibos escriben los miles con punto o con coma, y nunca traen centavos."""
    digits = re.sub(r"\D", "", text)
    return (-1 if "-" in text else 1) * int(digits) if digits else 0


def _day(text):
    d, m, y = text.split("/")
    return f"{y}-{m}-{d}"


def _money(value):
    return f"$ {value:,.0f}".replace(",", ".")


def _items(block):
    """(conceptos del mes, deuda anterior) de las líneas entre SERVICIO DE GAS y TOTAL SERVICIO."""
    items, old = [], 0
    for line in block:
        coded = re.match(rf"(?:\d+\s+\d+ - (.+?)\s+)?1 und\s+\$?\s*({AMOUNT})\s+\$?\s*({AMOUNT})", line)
        plain = re.match(rf"([^\d$-][^$]*?)\s*\$?\s*({AMOUNT})\s*$", line)
        if coded:
            name, amount = coded[1] or "Cuota de financiación", _pesos(coded[3])
        elif plain:
            name, amount = plain[1].strip(), _pesos(plain[2])
        else:
            continue
        if name.upper().startswith("SALDO ANTERIOR"):
            old += amount
        else:
            items.append({"description": name, "quantity": None, "unit_price": None, "amount": amount})
    return items, old


def _period(text, issued):
    found = re.search(r"\b(\d{2})/([A-Z]{3}) - (\d{2})/([A-Z]{3})\b", text)
    if not found or found[2] not in MONTHS or found[4] not in MONTHS:
        return None, None
    start, end = MONTHS.index(found[2]) + 1, MONTHS.index(found[4]) + 1
    year = int(issued[:4]) - (end > int(issued[5:7]))
    try:
        return (date(year - (start > end), start, int(found[1])).isoformat(),
                date(year, end, int(found[3])).isoformat())
    except ValueError:
        return None, None


def read(data):
    """Los datos del recibo con las mismas claves que entrega la IA, o None si no es uno de Efigas completo."""
    try:
        text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages[:3])
    except Exception:
        return None
    lines = [line.strip() for line in text.splitlines()]
    code, number = BARCODE.search(text), next((x for x in lines if re.fullmatch(r"EFIR\d+", x)), None)
    made = re.search(r"\b(\d\d/\d\d/20\d\d) \d?\d:\d\d:\d\d?\b", text)
    contract = next((x for x in lines if re.fullmatch(r"\d{6}", x)), None)
    first = next((i for i, x in enumerate(lines) if x.startswith("SERVICIO DE GAS")), None)
    last = next((i for i, x in enumerate(lines) if x.startswith("TOTAL SERVICIO:")), None)
    if not (code and number and made and contract and first is not None and last is not None and first < last):
        return None

    issued = _day(made[1])
    items, old = _items(lines[first + 1:last])
    # TOTAL SERVICIO: capital, intereses, IVA y saldo por financiar. El formato nuevo no trae intereses.
    tail = lines[last].split(":", 1)[1]
    cells = [_pesos(x) for x in tail.split("$")[1:]] if tail.count("$") >= 3 else [
        *[_pesos(x) for x in re.findall(AMOUNT, tail)][:1], 0, *[_pesos(x) for x in re.findall(AMOUNT, tail)][1:2]]
    interest, tax = (cells + [0, 0, 0])[1:3]
    if interest:
        items.append({"description": "Intereses de financiación", "quantity": None, "unit_price": None,
                      "amount": interest})
    to_pay = int(code[2])
    total = to_pay - old

    meter = re.search(r"^\d+ \d+ [01][.,]\d{3,4} (\d+)$", text, re.M)
    m3 = int(meter[1]) if meter else None
    gas = next((i for i in items if i["description"].startswith("Consumo de gas")), None)
    if gas and m3:
        gas.update(quantity=m3, unit_price=round(gas["amount"] / m3, 2))
    start, end = _period(text, issued)
    dates = sorted(_day(x) for x in lines if re.fullmatch(r"\d\d/\d\d/20\d\d", x))
    due = issued if "INMEDIATO" in lines else next((d for d in dates if d > issued), None)
    owner = next((x for x in lines if re.search(r"MOCAWA", x) and "HOTEL" not in x), None)
    place = "Hotel" if "HOTEL MOCAWA" in text else None

    problems = []
    expected = sum(i["amount"] for i in items) + tax
    if abs(expected - total) > 5 and not (expected < 0 and total == 0):
        problems.append(f"Los conceptos suman {_money(expected)} y el recibo cobra {_money(total)}")
    summary = [f"Recibo de gas {number} de Efigas, contrato {contract}.",
               f"Consumo de {m3:,} m³".replace(",", ".") + (f" del {start} al {end}." if start else ".")
               if m3 is not None else "",
               f"El total a pagar del recibo es {_money(to_pay)}, porque incluye {_money(old)} de un saldo "
               "anterior que no se suma aquí." if old else "",
               "Lo cubre un saldo a favor." if total == 0 else ""]
    extras = [("Contrato", contract), ("Lugar", place), ("Cliente", owner), ("Periodo", start and f"{start} a {end}"),
              ("Consumo", None if m3 is None else f"{m3:,} m³".replace(",", ".")),
              ("Saldo anterior", old and _money(old)), ("Referencia de pago", code[1].lstrip("0"))]
    return {"is_invoice": True, "confidence": 1, "provider": "Efigas", "nit": NIT, "invoice_number": number,
            "issue_date": issued, "due_date": due, "currency": "COP", "subtotal": total - tax, "tax": tax,
            "total": total, "energy_kwh": None, "energy_amount": None, "energy_from": None, "energy_to": None,
            "items": items, "other_data": [{"label": a, "value": b} for a, b in extras if b],
            "summary": " ".join(x for x in summary if x), "category": "Gas", "category_reason": "Es un recibo de Efigas",
            "needs_review": False, "review_reason": None, "problems": problems, "source": "PDF de Efigas"}


def read_all(files):
    """[(recibo, su archivo)] si todos los PDF del correo son de Efigas; si no, None."""
    pdfs = [f for f in files if f[1] == "application/pdf" or f[0].lower().endswith(".pdf")]
    found = [(read(f[2]), [f]) for f in pdfs]
    return found if found and all(r for r, _ in found) else None
