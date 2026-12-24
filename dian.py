"""Lee facturas electrónicas colombianas directamente de su XML de la DIAN: datos exactos y sin gastar IA."""
import io
import re
import xml.etree.ElementTree as ET

from pypdf import PdfReader

from store import to_number

MAX_PDF_PAGES = 3  # el NIU y el saldo anterior están al principio


def _name(tag):
    return tag.split("}")[-1]


def _all(node, path):
    """Todos los elementos de una ruta, sin tener en cuenta los espacios de nombres."""
    found = [node]
    for step in path.split("/"):
        found = [c for n in found for c in n if _name(c.tag) == step]
    return found


def _text(node, path):
    return next(((e.text or "").strip() for e in _all(node, path) if (e.text or "").strip()), None)


def _amount(node, path):
    text = _text(node, path)
    try:
        return float(text) if text else None
    except ValueError:
        return None


def _invoice(data):
    """La factura dentro del XML: viene sola o envuelta en el documento que la entrega."""
    text = data.decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        return None
    try:
        root = ET.fromstring(text.encode("utf-8"))
        if _name(root.tag) == "AttachedDocument":
            inner = _text(root, "Attachment/ExternalReference/Description") or ""
            if "<!DOCTYPE" in inner or "<!ENTITY" in inner:
                return None
            root = ET.fromstring(inner.encode("utf-8"))
    except (ET.ParseError, ValueError):
        return None
    return root if _name(root.tag) == "Invoice" else None


def _pdf_text(files):
    for _, mime, data in files:
        if mime == "application/pdf":
            try:
                pages = PdfReader(io.BytesIO(data)).pages[:MAX_PDF_PAGES]
                return "\n".join(p.extract_text() or "" for p in pages)
            except Exception:
                return ""
    return ""


def _items(root):
    """(conceptos, kWh de energía activa, lo que se cobra por ellos)."""
    items, kwh, value = [], 0, 0
    for line in _all(root, "InvoiceLine"):
        description = _text(line, "Item/Description") or "Sin descripción"
        quantity, amount = _amount(line, "InvoicedQuantity"), _amount(line, "LineExtensionAmount")
        unit = next((q.get("unitCode") for q in _all(line, "InvoicedQuantity")), None)
        energy = unit == "KWH" and quantity and amount and not re.search(r"react|contrib", description, re.I)
        if energy:
            kwh, value = kwh + quantity, value + amount
        items.append({"description": description + (" (kWh)" if unit == "KWH" else ""), "quantity": quantity,
                      "unit_price": _amount(line, "Price/PriceAmount"), "amount": amount})
    for extra in _all(root, "AllowanceCharge"):
        amount = _amount(extra, "Amount")
        if amount:
            sign = 1 if _text(extra, "ChargeIndicator") == "true" else -1
            items.append({"description": _text(extra, "AllowanceChargeReason") or "Ajuste", "quantity": None,
                          "unit_price": None, "amount": sign * amount})
    return items, kwh or None, value or None


def _period(root):
    start, end = _text(root, "InvoicePeriod/StartDate"), _text(root, "InvoicePeriod/EndDate")
    if start and end:
        return start, end
    for note in _all(root, "Note"):
        found = re.fullmatch(r"\s*(20\d\d-\d\d-\d\d) al (20\d\d-\d\d-\d\d)\s*", note.text or "")
        if found:
            return found.groups()
    return None, None


def read(files, names=None):
    """Los datos de la factura con las mismas claves que entrega la IA, o None si no trae un solo XML completo."""
    found = [r for _, mime, data in files if mime == "application/xml" and (r := _invoice(data)) is not None]
    if len(found) != 1:
        return None
    root = found[0]
    nit = _text(root, "AccountingSupplierParty/Party/PartyTaxScheme/CompanyID")
    provider = (names or {}).get(nit) or _text(root, "AccountingSupplierParty/Party/PartyTaxScheme/RegistrationName")
    number, issued = _text(root, "ID"), _text(root, "IssueDate")
    total = _amount(root, "LegalMonetaryTotal/PayableAmount")
    if not (nit and provider and number and total is not None and re.fullmatch(r"20\d\d-\d\d-\d\d", issued or "")):
        return None
    items, kwh, value = _items(root)
    start, end = _period(root)
    tax = sum(_amount(t, "TaxAmount") or 0 for t in _all(root, "TaxTotal"))
    text = _pdf_text(files)
    in_pdf = re.search(r"\bNIU\s*:?\s*(\d{4,12})\b", text)
    niu = _text(root, "AccountingCostCode") or (in_pdf and in_pdf[1])
    customer = "AccountingCustomerParty/Party/"
    old = re.search(r"SALDO ANTERIOR\s+([\d.,]+)", text)
    old = to_number(old[1]) if old else None
    extras = [("NIU", niu), ("Cliente", _text(root, customer + "PartyTaxScheme/RegistrationName")),
              ("NIT del cliente", _text(root, customer + "PartyTaxScheme/CompanyID")),
              ("Dirección", _text(root, customer + "PhysicalLocation/Address/AddressLine/Line")),
              ("Ciudad", _text(root, customer + "PhysicalLocation/Address/CityName")),
              ("Periodo", start and f"{start} a {end}"),
              ("Saldo anterior", old and f"$ {old:,.0f}".replace(",", ".")),
              ("CUFE o CUDE", _text(root, "UUID"))]
    main = "; ".join(i["description"].capitalize() for i in sorted(items, key=lambda i: -(i["amount"] or 0))[:3])
    summary = [f"Factura {number} de {provider}.", f"Cobra: {main}." if main else "",
               f"Consumo de {kwh:,.0f} kWh".replace(",", ".") + (f" del {start} al {end}." if start else ".") if kwh else "",
               "Aparte, el documento trae un saldo anterior de $ " + f"{old:,.0f}".replace(",", ".") + ", que no se suma al total."
               if old else ""]
    problems = []
    if items and abs(sum(i["amount"] or 0 for i in items) + tax - total) > 5:
        problems.append("Los conceptos no suman el total de la factura")
    return {"is_invoice": True, "confidence": 1, "provider": provider, "nit": nit, "invoice_number": number,
            "issue_date": issued, "due_date": _text(root, "PaymentMeans/PaymentDueDate") or _text(root, "DueDate"),
            "currency": _text(root, "DocumentCurrencyCode") or "COP",
            "subtotal": _amount(root, "LegalMonetaryTotal/LineExtensionAmount"), "tax": tax, "total": total,
            "energy_kwh": kwh, "energy_amount": value, "energy_from": start if kwh else None,
            "energy_to": end if kwh else None, "items": items,
            "other_data": [{"label": a, "value": b} for a, b in extras if b],
            "summary": " ".join(x for x in summary if x), "category_reason": None, "category": None,
            "needs_review": False, "review_reason": None, "problems": problems, "source": "XML de la DIAN"}
