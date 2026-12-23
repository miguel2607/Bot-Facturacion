"""Flujo: correo -> ¿es factura? -> extraer -> carpeta de OneDrive + resumen."""
import logging
import time

import anthropic

from attachments import expand
from extractor import analyze_email
from services import NotConnected
from store import other_data, to_number

log = logging.getLogger("facturas")
CONFIDENCE_MIN = 0.6
GIVE_UP_AFTER = 240  # segundos de espera: al cuarto fallo de lectura la factura va a "Revisar"
unreadable = {}  # correo que la IA no logra leer -> última espera
_retry = {}  # correo -> (cuándo reintentarlo, espera): cada vez más, para no repetir gastos


def safe(text, default="sin-dato"):
    cleaned = "".join(c for c in str(text or "") if c.isalnum() or c in " -_.").strip()
    return cleaned[:60] or default


def build_summary(r, files):
    lines = [
        f"# Factura: {r.get('provider') or 'Desconocido'}",
        "",
        f"- **Categoría:** {r.get('category')}",
        f"- **Motivo de la categoría:** {r.get('category_reason') or 'sin dato'}",
        f"- **NIT:** {r.get('nit')}",
        f"- **Número:** {r.get('invoice_number')}",
        f"- **Fecha de emisión:** {r.get('issue_date')}",
        f"- **Vencimiento:** {r.get('due_date')}",
        f"- **Total:** {r.get('total')} {r.get('currency') or ''}".rstrip(),
        f"- **Confianza:** {r.get('confidence')}",
        *([f"- **Revisar:** {r['review_reason']}"] if r.get("review_reason") else []),
        "",
        "## Resumen",
        r.get("summary") or "",
        "",
        "## Ítems",
    ]
    for item in r.get("items") or []:
        lines.append(
            f"- {item.get('description')} | cant: {item.get('quantity')} "
            f"| valor: {item.get('amount')}"
        )
    extras = other_data(r)
    if extras:
        lines += ["", "## Otros datos", *[f"- **{label}:** {value}" for label, value in extras]]
    lines += ["", "## Archivos originales", *[f"- {name}" for name, _, _ in files]]
    return "\n".join(lines)


def review_reason(r, confidence):
    """Motivo para que una persona compruebe la factura, o None si está clara."""
    reasons = list(r.get("problems") or [])
    if r.get("needs_review"):
        reasons.append(str(r.get("review_reason") or "La IA no pudo leer bien algunos datos"))
    if not r.get("provider"):
        reasons.append("Falta el proveedor")
    if to_number(r.get("total")) is None:
        reasons.append("Falta el total")
    if confidence < CONFIDENCE_MIN:
        reasons.append("La IA no está segura de que sea una factura")
    return ". ".join(x.strip().rstrip(".") for x in reasons) + "." if reasons else None


class Unreadable(Exception):
    """La IA contestó, pero no se pudo leer este correo en particular."""


def _is_outage(exc):
    """Fallos de la cuenta o de la conexión: afectan a todos los correos, así que se reintenta."""
    return getattr(exc, "status_code", None) not in (400, 413, 422) or "credit" in str(exc).lower()


def _analyze(cfg, headers, body, files, problems, last_try):
    try:
        return analyze_email(cfg, headers, body, files, problems)
    except anthropic.AnthropicError as exc:
        if _is_outage(exc):
            raise
        reason = exc
    except (ValueError, KeyError, TypeError) as exc:  # respuesta incompleta o con otro formato
        reason = exc
    if not last_try:
        raise Unreadable(str(reason)[:300])
    # Nunca se pierde en silencio: queda en "Revisar" para que la lea una persona.
    return {"is_invoice": True, "confidence": 1, "category": "Revisar", "provider": None,
            "summary": f"Correo «{headers.get('Subject', '')}», de {headers.get('From', '')}.",
            "items": [], "problems": [*problems, "No se pudo leer automáticamente: abre el archivo original"]}


def process_message(ms, cfg, store, msg_id, junk=False, last_try=False):
    if store.is_processed(msg_id):
        return
    headers, body, raw = ms.get_message_content(msg_id)
    files, problems = expand(raw)
    if not files and not problems:
        store.mark(msg_id, "sin adjuntos útiles")
        return

    # Antes de pagar la lectura con IA, comprueba que OneDrive responde.
    ms.folder(cfg["folder_name"])
    r = _analyze(cfg, headers, body, files, problems, last_try)
    confidence = to_number(r.get("confidence")) or 0
    if not r.get("is_invoice"):
        store.mark(msg_id, "no es factura")
        return

    nit, number = r.get("nit"), r.get("invoice_number")
    if nit and number and store.invoice_exists(nit, number):
        store.mark(msg_id, "duplicada")
        store.add_event("Sistema", "Omitió una duplicada", f"{r.get('provider')}, número {number}")
        return

    if junk:
        r["problems"] = [*(r.get("problems") or []),
                         f"Llegó a Correo no deseado, enviada por {headers.get('From', '').strip()}. "
                         "Comprueba que el proveedor sea real antes de pagar"]

    category = r.get("category")
    r["review_reason"] = review_reason(r, confidence)
    if category not in cfg["categories"] or r["review_reason"]:
        category = "Revisar"
    r["category"] = category

    folder = ms.category_folder(category)
    base = f"{r.get('issue_date') or 'sin-fecha'} - {safe(r.get('provider'))} - {safe(number)}"

    uploaded = [ms.upload_file(folder, f"{base} - {name}", data, mime)
                for name, mime, data in files]
    summary = ms.upload_file(
        folder, f"{base} - resumen.md",
        build_summary(r, files).encode("utf-8"), "text/markdown",
    )

    r["onedrive_files"] = [f["id"] for f in [*uploaded, summary]]  # para poder borrarlos
    store.save_invoice(msg_id, category, r, summary.get("webUrl"))
    store.mark(msg_id, "procesada")
    store.add_event("Sistema", "Recibió una factura",
                    f"{r.get('provider') or 'Proveedor sin identificar'}, en {category}")
    log.info("Factura guardada en %s", category)


def process_new(ms, cfg, store):
    """Procesa los correos nuevos. Devuelve cuántos fallaron y esperan otro intento."""
    ids, now = ms.recent_message_ids(cfg["days_back"]), time.monotonic()
    junk = set()
    if cfg.get("read_junk", True):
        junk = set(ms.recent_message_ids(cfg["days_back"], "junkemail")) - set(ids)
        ids = [*ids, *junk]
    for gone in set(_retry) - set(ids):
        del _retry[gone]
        unreadable.pop(gone, None)
    for msg_id in ids:
        due, delay = _retry.get(msg_id, (0, 30))
        if due > now:
            continue
        try:
            process_message(ms, cfg, store, msg_id, msg_id in junk, unreadable.get(msg_id, 0) >= GIVE_UP_AFTER)
            unreadable.pop(msg_id, None)
            _retry.pop(msg_id, None)
        except NotConnected:
            raise
        except Exception as exc:  # un correo con problemas no frena a los demás
            delay = min(delay * 2, 3600)
            _retry[msg_id] = (now + delay, delay)
            if isinstance(exc, Unreadable):
                unreadable[msg_id] = delay
            log.warning("No se pudo procesar un correo, se reintenta en %s min: %s", delay // 60, exc)
    return len(_retry)
