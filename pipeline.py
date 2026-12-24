"""Flujo: correo -> ¿es factura? -> extraer -> carpeta de OneDrive + resumen."""
import logging
import re
import time
from datetime import date

import anthropic

import dian
import efigas
from attachments import expand
from extractor import analyze_email
from services import NotConnected, NotFound, account_id
from store import other_data, to_number

log = logging.getLogger("facturas")
CONFIDENCE_MIN = 0.6
GIVE_UP_AFTER = 240  # segundos de espera: al cuarto fallo de lectura la factura va a "Revisar"
unreadable = {}  # correo que la IA no logra leer -> última espera
HISTORY_BATCH = 5  # correos anteriores por vuelta: así los nuevos no esperan
_history = {}  # clave de la cuenta -> correos anteriores que faltan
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


def by_niu(cfg, r):
    """(categoría, motivo de revisión). El NIU manda sobre la IA: dice de cuál cuenta de energía es el recibo."""
    known, category = cfg.get("niu") or {}, r.get("category")
    read = [re.sub(r"\D", "", value).lstrip("0") for label, value in other_data(r)
            if re.search(r"\bn\.?i\.?u\b", label, re.I)]
    found = {known[n] for n in read if n in known}
    if len(found) == 1:
        return found.pop(), None
    names = " o de ".join(dict.fromkeys(known.values()))
    if found:
        return category, f"Tiene más de un NIU: comprueba si es de {names}"
    if category not in known.values():
        return category, None
    problem = f"El NIU {read[0]} no está registrado" if read and read[0] else "No se pudo leer el NIU"
    return category, f"{problem}: comprueba si es de {names}"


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


def _from_xml(cfg, files):
    """La factura leída de su XML, sin IA, si su NIU dice de qué servicio es. None: la lee la IA."""
    if not cfg.get("niu"):
        return None
    r = dian.read(files, cfg.get("provider_names"))
    if not r or by_niu(cfg, r)[0]:
        return r
    if not cfg.get("only_from"):
        return None
    niu = next((value for label, value in other_data(r) if label == "NIU"), None)
    r["problems"].append(f"Es de la cuenta {niu}, que no está registrada como " + " ni como ".join(cfg["niu"].values())
                         if niu else "No se pudo leer el NIU")
    return r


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
    gas = efigas.read_all(files)
    if gas:  # Efigas a veces manda en un solo correo los recibos de varios contratos
        wanted = cfg.get("gas_contracts")  # vacío: todos
        gas = [(r, own) for r, own in gas if not wanted or r["other_data"][0]["value"] in wanted]
        if not gas:
            store.mark(msg_id, "contrato de gas no incluido")
            return
        saved = [_save(ms, cfg, store, msg_id, {**r, "problems": [*problems, *r["problems"]]}, own, headers, junk)
                 for r, own in gas]
        store.mark(msg_id, "procesada" if any(saved) else "duplicada")
        return
    r = _from_xml(cfg, files)
    if r:
        r["problems"] = [*problems, *r["problems"]]
    else:
        r = _analyze(cfg, headers, body, files, problems, last_try)
    if not r.get("is_invoice"):
        store.mark(msg_id, "no es factura")
        return
    store.mark(msg_id, "procesada" if _save(ms, cfg, store, msg_id, r, files, headers, junk) else "duplicada")


def _save(ms, cfg, store, msg_id, r, files, headers, junk):
    """Clasifica una factura ya leída y la guarda en OneDrive y en el panel. False si ya estaba."""
    confidence = to_number(r.get("confidence")) or 0
    nit, number = r.get("nit"), r.get("invoice_number")
    if nit and number and store.invoice_exists(nit, number):
        store.add_event("Sistema", "Omitió una duplicada", f"{r.get('provider')}, número {number}")
        return False

    if junk:
        r["problems"] = [*(r.get("problems") or []),
                         f"Llegó a Correo no deseado, enviada por {headers.get('From', '').strip()}. "
                         "Comprueba que el proveedor sea real antes de pagar"]

    category, doubt = by_niu(cfg, r)
    if doubt:
        r["problems"] = [*(r.get("problems") or []), doubt]
    elif category != r.get("category"):
        r["category_reason"] = "Por el NIU del recibo"
    r["review_reason"] = review_reason(r, confidence)
    if category not in cfg["categories"] or r["review_reason"]:
        category = "Revisar"
    r["category"] = category

    folder = ms.invoice_folder(category, r.get("issue_date"))
    base = f"{r.get('issue_date') or 'sin-fecha'} - {safe(r.get('provider'))} - {safe(number)}"

    uploaded = [ms.upload_file(folder, f"{base} - {name}", data, mime)
                for name, mime, data in files]
    summary = ms.upload_file(
        folder, f"{base} - resumen.md",
        build_summary(r, files).encode("utf-8"), "text/markdown",
    )

    r["onedrive_files"] = [f["id"] for f in [*uploaded, summary]]  # para poder borrarlos
    store.save_invoice(msg_id, category, r, summary.get("webUrl"))
    store.add_event("Sistema", "Recibió una factura",
                    f"{r.get('provider') or 'Proveedor sin identificar'}, en {category}")
    log.info("Factura guardada en %s", category)
    return True


def _list_mail(ms, cfg, days):
    """(todos los correos de esos días, cuáles están en Correo no deseado)."""
    ids, junk = ms.recent_message_ids(days), set()
    if cfg.get("read_junk", True):
        junk = set(ms.recent_message_ids(days, "junkemail")) - set(ids)
    return [*ids, *junk], junk


def _pending_history(ms, cfg, store):
    """Correos de los últimos meses que faltan por leer. Se cargan una sola vez por cuenta."""
    months = cfg.get("history_months", 0)
    key = months and f"historial de {months} meses: {account_id(cfg)}"
    if key and cfg.get("only_from"):  # si después se leen más remitentes, se vuelve a buscar
        key += " de " + ", ".join(sorted(cfg["only_from"]))
    if not key or store.setting(key):
        return [], set()
    if key not in _history:
        _history.clear()
        _history[key] = _list_mail(ms, cfg, months * 31)
        log.info("Correos de los últimos %s meses: %s", months, len(_history[key][0]))
    ids, junk = _history[key]
    ids = [i for i in ids if not store.is_processed(i)]
    _history[key] = ids, junk
    if not ids:
        store.set_setting(key, date.today().isoformat())
        store.add_event("Sistema", "Terminó de leer los correos anteriores", f"Últimos {months} meses")
        log.info("Se terminaron de leer los correos de los últimos %s meses", months)
    return ids, junk


def process_new(ms, cfg, store):
    """Procesa los correos nuevos y unos pocos anteriores. Devuelve cuántos esperan otro intento."""
    ids, junk = _list_mail(ms, cfg, cfg["days_back"])
    older, older_junk = _pending_history(ms, cfg, store)
    now, recent = time.monotonic(), set(ids)
    older = [i for i in older if i not in recent]
    ready = [i for i in older if _retry.get(i, (0, 0))[0] <= now][:HISTORY_BATCH]
    waiting = [i for i in older if i in _retry and i not in ready]
    ids, junk = [*ids, *ready, *waiting], junk | older_junk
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
            if isinstance(exc, NotFound):
                _history.clear()  # quizá borraron ese correo: la lista se pide otra vez
            if isinstance(exc, Unreadable):
                unreadable[msg_id] = delay
            log.warning("No se pudo procesar un correo, se reintenta en %s min: %s", delay // 60, exc)
    return len(_retry)
