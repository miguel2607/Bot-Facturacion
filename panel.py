"""Servidor: lee Outlook apenas llega un correo + panel para preguntar sobre facturas."""
import hmac
import io
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import threading
import time
from datetime import date, timedelta
from functools import wraps

from flask import Flask, g, jsonify, redirect, render_template, request, send_file, session, url_for
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix

import avisos
import indicadores
import solar
from extractor import HIDDEN, answer_general, answer_question
from pipeline import process_new
from services import MONTHS, Microsoft, NotConnected, NotFound
from store import MIN_PASSWORD, NO_DATE, USER_NAME, Store, month_of, other_data, password_problem, to_number

CFG = json.load(open("config.json", encoding="utf-8"))
STORE = Store(CFG["db_path"])
PORT = CFG.get("port", 8080)
log = avisos.log

app = Flask(__name__)
# El túnel corre en este mismo computador: dice quién visita de verdad y que el enlace es https.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0, x_port=0, x_prefix=0)


class _Sessions(SecureCookieSessionInterface):
    """Por https la sesión solo viaja cifrada; en este computador se puede seguir usando http."""
    def get_cookie_secure(self, app):
        return request.is_secure


app.session_interface = _Sessions()
_mail_error = None  # aviso que se muestra en el panel si el correo no se puede leer
MAIL_DISCONNECTED = ("Outlook no está conectado y no están entrando facturas. "
                     "Ejecuta «py conectar.py» en el computador del panel.")
MAIL_FAILED = ("Hubo un problema al revisar el correo y puede faltar alguna factura. "
               "Se reintenta solo; el detalle está en panel.log.")
_change_lock = threading.Lock()
_login_lock = threading.Lock()
_failures = {}       # dirección -> (intentos fallidos, momento del último)
MAX_FAILURES = 5
LOCK_SECONDS = 60
SESSION_KEY_FILE = "sesion.key"
MAX_TURNS = 3        # turnos anteriores que recuerda el chat (los envía el navegador)
MAX_QUESTION = 1000  # caracteres


@app.url_defaults
def _static_version(endpoint, values):
    """Cambia la dirección de cada archivo al editarlo: el navegador nunca usa uno viejo."""
    if endpoint == "static":
        path = os.path.join(app.static_folder, values["filename"])
        if os.path.exists(path):
            values["v"] = int(os.path.getmtime(path))


def _secret_key():
    """Firma de las sesiones: sobrevive a los reinicios."""
    if not os.path.exists(SESSION_KEY_FILE):
        with open(SESSION_KEY_FILE, "w", encoding="ascii") as f:
            f.write(secrets.token_hex(32))
    with open(SESSION_KEY_FILE, encoding="ascii") as f:
        key = f.read().strip()
    if len(key) < 64:
        raise SystemExit(f"{SESSION_KEY_FILE} está dañado. Bórralo y vuelve a abrir el panel.")
    return key.encode()


app.config.update(
    SECRET_KEY=_secret_key(),
    SESSION_COOKIE_NAME="mocawa_facturas",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    SESSION_REFRESH_EACH_REQUEST=False,  # el refresco automático no alarga la sesión
)


def _mark(saved_hash):
    """Va en la sesión: deja de coincidir si se cambia la contraseña o se quita el usuario."""
    return hmac.new(app.config["SECRET_KEY"], saved_hash.encode(), "sha256").hexdigest()


def current_user():
    """El usuario de la sesión con sus permisos de este momento, o None."""
    name, mark = session.get("user"), session.get("mark")
    user = STORE.user(name) if name and mark else None
    return user if user and hmac.compare_digest(mark, _mark(user["hash"])) else None


def login_required(view):
    """Exige haber entrado y deja el usuario en g.user."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        g.user = current_user()
        page = view.__name__ in PAGES
        if not g.user:
            return redirect(url_for("login")) if page else (jsonify(error="La sesión caducó."), 401)
        if g.user["must_change"] and view.__name__ != "password_page":
            return redirect(url_for("password_page")) if page else (
                jsonify(error="Primero cambia tu contraseña temporal."), 403)
        return view(*args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not g.user["admin"]:
            return redirect(url_for("index")) if view.__name__ in PAGES else (
                jsonify(error="Solo un administrador puede hacer esto."), 403)
        return view(*args, **kwargs)
    return login_required(wrapper)


PAGES = {"index", "solar_page", "admin_page", "history_page", "password_page"}  # el resto contesta datos


def visible():
    """Servicios que puede ver quien hace la petición."""
    mine = g.user["categories"]
    return [c for c in CFG["categories"] if mine is None or c in mine]


def sees_solar():
    return g.user["categories"] is None or solar.NAME in g.user["categories"]


def solar_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not sees_solar():
            return redirect(url_for("index")) if view.__name__ in PAGES else (
                jsonify(error="No tienes permiso para ver los paneles solares."), 403)
        return view(*args, **kwargs)
    return login_required(wrapper)


def visible_counts():
    """{servicio: {mes: [por pagar, total]}}"""
    counts = STORE.period_counts()
    return {c: counts.get(c, {}) for c in visible()}


def read_period(value):
    """Un año ("2026"), un mes ("2026-12") o NO_DATE; None si no es válido."""
    ok = isinstance(value, str) and (value == NO_DATE or re.fullmatch(r"20\d\d(-(0[1-9]|1[0-2]))?", value))
    return value if ok else None


def find_invoice(invoice_id):
    """La factura, o None si no existe o es de un servicio que esta persona no puede ver."""
    inv = STORE.invoice(invoice_id)
    return inv if inv and inv["category"] in visible() else None


def _start_session(user):
    session.clear()
    session["user"], session["mark"], session.permanent = user["name"], _mark(user["hash"]), True


def _login_page(error=None, user="", status=200):
    return render_template("entrar.html", error=error, user=user), status


@app.route("/entrar", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if current_user():
            return redirect(url_for("index"))
        return _login_page(None if STORE.user_names() else
                           "Todavía no hay usuarios. Créalos en el computador del panel con: "
                           "py usuarios.py crear nombre")
    user, address = request.form.get("user", "").strip().lower(), request.remote_addr
    with _login_lock:
        now = time.monotonic()
        for old in [ip for ip, (_, last) in _failures.items() if now - last > LOCK_SECONDS]:
            del _failures[old]
        fails = _failures.get(address, (0, 0))[0]
        if fails >= MAX_FAILURES:
            return _login_page("Demasiados intentos. Espera un minuto y vuelve a probar.", user, 429)
        _failures[address] = (fails + 1, now)  # se cuenta antes de comprobar, por si llegan a la vez
    found = STORE.check_user(user, request.form.get("password", "")[:200])
    if not found:
        log.warning("Intento de entrada fallido desde %s", address)
        return _login_page("El usuario o la contraseña no son correctos.", user, 401)
    with _login_lock:
        _failures.pop(address, None)
    _start_session(found)
    STORE.add_event(user, "Entró al panel")
    return redirect(url_for("index"))


@app.post("/salir")
def logout():
    session.clear()
    return redirect(url_for("login"))


def watch_mail():
    """Pregunta a Outlook cada pocos segundos si llegó algo, mientras el panel está abierto."""
    global _mail_error
    ms, last, alarm = None, None, avisos.Alarm("Facturas")
    while True:
        error, detail = None, None
        try:
            ms = ms or Microsoft(CFG)
            if process_new(ms, CFG, STORE):
                error, ms = MAIL_FAILED, None  # empieza de cero en la próxima vuelta
        except NotConnected as exc:
            error, detail, ms = MAIL_DISCONNECTED, exc, None
        except Exception as exc:
            error, detail, ms = MAIL_FAILED, exc, None
        if error != last and detail:  # se escribe una vez, no en cada vuelta
            log.error("Problema con el correo: %s", detail)
        alarm.update(error)
        _mail_error = last = error
        time.sleep(max(5, CFG["check_seconds"]))


def watch_solar():
    """Guarda cada pocos minutos lo que generan los paneles: la página del hotel no conserva los días anteriores."""
    last = None
    while True:
        error = None
        try:
            STORE.save_solar(solar.read_plant(CFG["solar_url"]))
        except Exception as exc:
            error = str(exc)
        if error and not last:  # se escribe una vez, no en cada vuelta
            log.warning("No se pudo leer los paneles solares: %s", error)
        last = error
        time.sleep(300)


def make_backups():
    alarm = avisos.Alarm("Copias de seguridad")
    while True:
        try:
            avisos.daily_backup(CFG["db_path"])
            alarm.update(None)
        except Exception as exc:
            log.exception("No se pudo hacer la copia de seguridad")
            alarm.update(f"No se pudo hacer la copia de hoy: {exc}")
        time.sleep(300)


@app.after_request
def security_headers(resp):
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if request.endpoint != "static":  # tras salir, "Atrás" no debe mostrar facturas
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
@login_required
def index():
    if not visible():  # solo tiene permiso para los paneles solares
        return redirect(url_for("solar_page"))
    return render_template("panel.html", categories=visible(), periods=visible_counts(), months=MONTHS,
                           max_question=MAX_QUESTION, mail_error=_mail_error, user=g.user, solar=sees_solar())


# ---------- Paneles solares ----------
@app.get("/solar")
@solar_required
def solar_page():
    return render_template("solar.html", user=g.user, invoices=bool(visible()))


@app.get("/solar/datos")
@solar_required
def solar_data():
    today = date.today()
    year = request.args.get("year") or str(today.year)
    if not re.fullmatch(r"20\d\d", year):
        return jsonify(error="Ese año no existe."), 400
    readings, manual, latest = STORE.solar()
    return jsonify(solar.summary(year, readings, manual, STORE.all_invoices(), latest, today))


@app.post("/solar/meses")
@solar_required
def solar_months():
    if not g.user["can_change"]:
        return jsonify(error="No tienes permiso para cambiar estos datos."), 403
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return jsonify(error="Petición no válida."), 415
    readings, before, _ = STORE.solar()
    try:
        months = solar.read_months(data, readings, date.today(), solar.solar_bills(STORE.all_invoices())[0])
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    changed = {m: kwh for m, kwh in months.items() if before.get(m) != kwh}
    if changed:
        STORE.set_solar_months(changed)
        STORE.add_event(g.user["name"], "Cambió la generación solar", "; ".join(
            f"{MONTHS[int(m[5:]) - 1]} {m[:4]}: " + ("borrado" if kwh is None else f"{_money(kwh, None)} kWh")
            for m, kwh in sorted(changed.items())))
    return jsonify(ok=True)


@app.route("/clave", methods=["GET", "POST"])
@login_required
def password_page():
    error, status = None, 200
    if request.method == "POST":
        new = request.form.get("new", "")
        if not g.user["must_change"] and not STORE.check_user(g.user["name"], request.form.get("current", "")[:200]):
            error = "La contraseña actual no es correcta."
        elif new != request.form.get("again"):
            error = "Las dos contraseñas nuevas no coinciden."
        elif g.user["must_change"] and STORE.check_user(g.user["name"], new[:200]):
            error = "Elige una distinta de la temporal."
        else:
            error = password_problem(g.user["name"], new)
        if not error:
            STORE.set_password(g.user["name"], new)
            _start_session(STORE.user(g.user["name"]))
            STORE.add_event(g.user["name"], "Cambió su contraseña")
            return redirect(url_for("index"))
        status = 400
    return render_template("clave.html", error=error, user=g.user, min_length=MIN_PASSWORD), status


# ---------- Administración ----------
@app.get("/admin")
@admin_required
def admin_page():
    return render_template("admin.html", user=g.user, categories=permissions_list(),
                           periods=indicadores.PERIODS)


@app.get("/admin/datos")
@admin_required
def admin_data():
    period = request.args.get("periodo")
    if period not in indicadores.PERIODS:
        return jsonify(error="Ese periodo no existe."), 400
    return jsonify(indicadores.compute(STORE.all_invoices(), STORE.mail_counts(), STORE.deleted_count(),
                                       period, date.today()))


@app.get("/admin/usuarios")
@admin_required
def admin_users():
    return jsonify(me=g.user["name"], users=[{k: v for k, v in user.items() if k != "hash"}
                                             for user in STORE.users()])


def _temporary_password():
    letters = "abcdefghjkmnpqrstuvwxyz23456789"  # sin las que se confunden: l, i, o, 0, 1
    return "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(4))


def permissions_list():
    return [*CFG["categories"], solar.NAME]


def _read_permissions(data):
    admin, services, can_change = data.get("admin"), data.get("categories"), data.get("can_change")
    if not isinstance(admin, bool) or not isinstance(can_change, bool):
        raise ValueError("Petición no válida.")
    if admin or services is None:
        return admin, None, admin or can_change
    if not isinstance(services, list) or not services or any(s not in permissions_list() for s in services):
        raise ValueError("Elige al menos un servicio.")
    return admin, [c for c in permissions_list() if c in services], can_change


def _describe(admin, services, can_change):
    if admin:
        return "administrador"
    return (("todos los servicios" if services is None else ", ".join(services))
            + ("; puede corregir, borrar y marcar pagos" if can_change else "; solo ver"))


@app.post("/admin/usuarios")
@app.post("/admin/usuarios/<name>/<any(permisos, clave, quitar):action>")
@admin_required
def change_user(name=None, action="crear"):
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return jsonify(error="Petición no válida."), 415
    me, password = g.user["name"], None
    if action != "crear":
        if not STORE.user(name):
            return jsonify(error="Ese usuario ya no existe."), 404
        if name == me:  # así siempre queda al menos un administrador
            return jsonify(error="No puedes hacer esto con tu propio usuario."), 400
    if action in ("crear", "permisos"):
        try:
            permissions = _read_permissions(data)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
    if action == "crear":
        name = data.get("name")
        name = name.strip().lower() if isinstance(name, str) else ""
        if not re.fullmatch(USER_NAME, name) or name == "sistema":
            return jsonify(error="El usuario debe tener de 2 a 40 letras o números, sin espacios ni tildes."), 400
        password = _temporary_password()
        try:
            STORE.add_user(name, password, *permissions)
        except sqlite3.IntegrityError:
            return jsonify(error=f"Ya existe el usuario {name}."), 409
        STORE.add_event(me, "Creó un usuario", f"{name}: {_describe(*permissions)}")
    elif action == "permisos":
        STORE.set_permissions(name, *permissions)
        STORE.add_event(me, "Cambió permisos", f"{name}: {_describe(*permissions)}")
    elif action == "clave":
        password = _temporary_password()
        STORE.set_password(name, password, must_change=True)
        STORE.add_event(me, "Dio una clave temporal", name)
    else:
        STORE.remove_user(name)
        STORE.add_event(me, "Quitó un usuario", name)
    return jsonify(ok=True, name=name, password=password)


@app.get("/historial")
@admin_required
def history_page():
    return redirect(url_for("admin_page") + "#historial")


@app.get("/admin/historial")
@admin_required
def admin_history():
    return jsonify(events=[dict(zip(("at", "user", "action", "detail"), event)) for event in STORE.events()])


@app.get("/facturas")
@login_required
def invoices():
    category = request.args.get("category")
    if category not in visible():
        return jsonify(error="Ese servicio no existe o no tienes permiso para verlo."), 400
    period = read_period(request.args.get("periodo"))
    if not period:
        return jsonify(error="Ese periodo no existe."), 400
    fields = ("id", "provider", "nit", "invoice_number", "issue_date", "due_date",
              "currency", "summary", "review_reason",
              "category_reason")
    rows = []
    for inv in STORE.invoices_by_category(category):
        if not month_of(inv.get("issue_date")).startswith(period):
            continue
        row = {f: inv.get(f) for f in fields}
        row.update({f: to_number(inv.get(f)) for f in ("subtotal", "tax", "total")})
        row["files"] = max(0, len(inv.get("onedrive_files") or []) - 1)  # el último es el resumen
        row["other_data"] = other_data(inv)
        row.update({f: inv.get(f) for f in ("corrected_by", "paid_at", "paid_by")})
        row["items"] = [
            {"description": it.get("description"), "quantity": it.get("quantity"),
             "amount": to_number(it.get("amount"))}
            for it in inv.get("items") or [] if isinstance(it, dict)
        ]
        rows.append(row)
    return jsonify(invoices=rows, periods=visible_counts())


@app.get("/estado")
@login_required
def state():
    """Lo consulta la página cada pocos segundos para saber si hay algo nuevo."""
    newest, category, issue_date, count, paid = STORE.newest(visible())
    return jsonify(newest=newest, category=category, month=month_of(issue_date), count=count, paid=paid, mail_error=_mail_error)


def _money(value, currency):
    number = to_number(value)
    if number is None:
        return ""
    text = f"{number:,.0f}" if number == int(number) else f"{number:,.2f}"
    text = text.translate(str.maketrans(",.", ".,"))
    return f"$ {text}" if currency == "COP" else f"{currency or ''} {text}".strip()


@app.get("/facturas/<int:invoice_id>/resumen")
@login_required
def invoice_summary(invoice_id):
    inv = find_invoice(invoice_id)
    if not inv:
        return "Esa factura ya no está en el panel.", 404, {"Content-Type": "text/plain; charset=utf-8"}
    currency = inv.get("currency")
    return render_template(
        "resumen.html", inv=inv, invoice_id=invoice_id,
        total=_money(inv.get("total"), currency) or "Sin total",
        files=max(0, len(inv.get("onedrive_files") or []) - 1),
        facts=[("Pago", f"Pagada el {inv['paid_at']}" if inv.get("paid_at") else "Pendiente"),
               ("Número", inv.get("invoice_number")), ("NIT", inv.get("nit")),
               ("Fecha", inv.get("issue_date")), ("Vence", inv.get("due_date")),
               ("Subtotal", _money(inv.get("subtotal"), currency)),
               ("Impuestos", _money(inv.get("tax"), currency)), *other_data(inv)],
        rows=[(it.get("description") or "", it.get("quantity") or "", _money(it.get("amount"), currency))
              for it in inv.get("items") or [] if isinstance(it, dict)])


# Solo estos tipos se muestran en el navegador; lo demás se descarga. Se mira el contenido, no el
# nombre: un adjunto ajeno nunca debe abrirse como página dentro del panel.
VIEWABLE = ((b"%PDF-", "application/pdf"), (b"\x89PNG\r\n", "image/png"),
            (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))


@app.get("/facturas/<int:invoice_id>/archivo/<int:n>")
@login_required
def invoice_file(invoice_id, n):
    plain = {"Content-Type": "text/plain; charset=utf-8"}
    inv = find_invoice(invoice_id)
    originals = ((inv and inv.get("onedrive_files")) or [])[:-1]
    if n >= len(originals):
        return "Ese archivo no está en el panel.", 404, plain
    try:
        name, data = Microsoft(CFG).download(originals[n])
    except NotFound:
        return "Ese archivo ya no está en OneDrive.", 404, plain
    except Exception:
        app.logger.exception("Error abriendo un archivo de OneDrive")
        return "No se pudo conectar con OneDrive. Vuelve a intentarlo.", 502, plain
    mime = next((m for magic, m in VIEWABLE if data.startswith(magic)), None)
    return send_file(io.BytesIO(data), mimetype=mime or "application/octet-stream",
                     as_attachment=mime is None, download_name=name)


NO_CHANGES = "Tu usuario puede ver facturas, pero no corregirlas, borrarlas ni marcar pagos."


@app.post("/facturas/<int:invoice_id>/<any(borrar, restaurar):action>")
@login_required
def change_invoice(invoice_id, action):
    if not request.is_json:  # impide que otra página web dispare el borrado
        return jsonify(error="Petición no válida."), 415
    if not g.user["can_change"]:
        return jsonify(error=NO_CHANGES), 403
    deleting = action == "borrar"
    with _change_lock:  # dos clics a la vez no deben cruzarse
        found = STORE.invoice_files("invoices" if deleting else "deleted_invoices", invoice_id)
        if not found or found[1] not in visible():
            return jsonify(error="Esa factura ya no está. Recarga la página."), 404
        return (_delete if deleting else _restore)(invoice_id, *found)


def _label(inv):
    return f"{inv.get('provider') or 'Proveedor sin identificar'}, número {inv.get('invoice_number') or 'sin dato'}"


TEXTS = {"provider": "Proveedor", "nit": "NIT", "invoice_number": "Número"}
DATES = {"issue_date": "Fecha", "due_date": "Vence"}
AMOUNTS = {"subtotal": "Subtotal", "tax": "Impuestos", "total": "Total"}


def _read_correction(data):
    """Valida lo escrito a mano. Devuelve los datos o lanza ValueError con el motivo."""
    clean = {}
    for key, label in {**TEXTS, **DATES, **AMOUNTS, "currency": "Moneda", "category": "Servicio"}.items():
        value = data.get(key)
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError(f"{label}: el valor no es válido.")
        clean[key] = value.strip() or None
    for key, label in DATES.items():
        try:
            clean[key] = clean[key] and date.fromisoformat(clean[key]).isoformat()
        except ValueError:
            raise ValueError(f"{label}: la fecha no es válida.") from None
    for key, label in AMOUNTS.items():
        if clean[key] is None:
            continue
        number = to_number(clean[key]) if re.fullmatch(r"-?[$ ]*\d[\d.,]*", clean[key]) else None
        if number is None:
            raise ValueError(f"{label}: escribe solo el número, por ejemplo 105.000.")
        clean[key] = int(number) if number == int(number) else number
    if not re.fullmatch(r"[A-Z]{3}", clean["currency"] or "COP"):
        raise ValueError("Moneda: usa tres letras, por ejemplo COP.")
    if clean["category"] not in visible():
        raise ValueError("Ese servicio no existe o no tienes permiso para verlo.")
    if not clean["provider"] or clean["total"] is None:
        raise ValueError("El proveedor y el total son obligatorios.")
    return clean


@app.post("/facturas/<int:invoice_id>/corregir")
@login_required
def correct_invoice(invoice_id):
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict):
        return jsonify(error="Petición no válida."), 415
    if not g.user["can_change"]:
        return jsonify(error=NO_CHANGES), 403
    try:
        new = _read_correction(data)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    with _change_lock:
        inv = find_invoice(invoice_id)
        if not inv:
            return jsonify(error="Esa factura ya no está. Recarga la página."), 404
        old_category = inv["category"]
        old, place = (old_category, inv.get("issue_date")), (new["category"], new["issue_date"])
        labels = {**TEXTS, **DATES, **AMOUNTS, "currency": "Moneda", "category": "Servicio"}
        before = {k: to_number(inv.get(k)) if k in AMOUNTS else inv.get(k) or None for k in labels}

        def show(values, key):
            if values[key] is None:
                return "vacío"
            return _money(values[key], values["currency"]) if key in AMOUNTS else values[key]

        changes = [f"{labels[k]}: {show(before, k)} → {show(new, k)}" for k in labels if before[k] != new[k]]
        if not changes and not (inv.get("review_reason") and new["category"] != "Revisar"):
            return jsonify(ok=True, category=old_category, month=month_of(old[1]), message="No había nada que cambiar")
        inv.update(new)
        inv["corrected_by"] = g.user["name"]
        inv["corrections"] = [*(inv.get("corrections") or []), *changes]
        if new["category"] != "Revisar":
            inv["review_reason"] = None  # una persona ya la comprobó
        ms, files = Microsoft(CFG), inv.get("onedrive_files")
        try:
            ms.refile(files, old, place)
        except Exception:
            app.logger.exception("Error moviendo archivos en OneDrive")
            return jsonify(error="No se pudo conectar con OneDrive, así que no se cambió nada. "
                                 "Vuelve a intentarlo."), 502
        try:
            STORE.update_invoice(invoice_id, inv)
        except sqlite3.IntegrityError:
            try:
                ms.refile(files, place, old)
            except Exception:
                app.logger.exception("Error devolviendo archivos en OneDrive")
            return jsonify(error="Ya hay otra factura con ese NIT y ese número."), 409
    STORE.add_event(g.user["name"], "Corrigió una factura", f"{_label(inv)}. " + ". ".join(changes))
    return jsonify(ok=True, category=new["category"], month=month_of(place[1]), message="Factura corregida")


@app.post("/facturas/<int:invoice_id>/pago")
@login_required
def pay_invoice(invoice_id):
    """Marca una factura como pagada en una fecha, o la devuelve a pendientes."""
    data = request.get_json(silent=True) if request.is_json else None
    if not isinstance(data, dict) or not isinstance(data.get("paid"), bool):
        return jsonify(error="Petición no válida."), 415
    if not g.user["can_change"]:
        return jsonify(error=NO_CHANGES), 403
    paid, day = data["paid"], None
    if paid:
        try:
            day = date.fromisoformat(data.get("date"))
        except (TypeError, ValueError):
            return jsonify(error="Escribe la fecha del pago."), 400
        if not date(2000, 1, 1) <= day <= date.today():
            return jsonify(error="La fecha del pago no puede ser futura."), 400
    with _change_lock:
        inv = find_invoice(invoice_id)
        if not inv:
            return jsonify(error="Esa factura ya no está. Recarga la página."), 404
        if bool(inv.get("paid_at")) == paid:
            return jsonify(ok=True, message="Ya estaba pagada" if paid else "Ya estaba pendiente")
        inv["paid_at"], inv["paid_by"] = (day.isoformat(), g.user["name"]) if paid else (None, None)
        STORE.update_invoice(invoice_id, inv)
    if paid:
        STORE.add_event(g.user["name"], "Marcó una factura como pagada", f"{_label(inv)}. Pago del {day.isoformat()}")
    else:
        STORE.add_event(g.user["name"], "Devolvió una factura a pendientes", _label(inv))
    return jsonify(ok=True, message="Pago guardado" if paid else "La factura está pendiente otra vez")


def _delete(invoice_id, file_ids, category, issue_date):
    try:
        # file_ids es None en facturas anteriores a OneDrive: no hay nada que mover.
        Microsoft(CFG).set_deleted(file_ids, category, issue_date, True)
    except Exception:
        app.logger.exception("Error moviendo archivos en OneDrive")
        return jsonify(error="No se pudo conectar con OneDrive, así que no se borró nada. "
                             "Vuelve a intentarlo."), 502
    inv = STORE.invoice(invoice_id)
    STORE.delete_invoice(invoice_id)
    STORE.add_event(g.user["name"], "Borró una factura", _label(inv))
    if file_ids is None:
        return jsonify(ok=True, warning="Factura borrada del panel. Es anterior a OneDrive: sus "
                                        "archivos siguen donde estaban.")
    return jsonify(ok=True)


def _restore(invoice_id, file_ids, category, issue_date):
    try:
        STORE.restore_invoice(invoice_id)
    except sqlite3.IntegrityError:
        return jsonify(error="No se puede recuperar: esa misma factura ya está en la lista."), 409
    STORE.add_event(g.user["name"], "Recuperó una factura", _label(STORE.invoice(invoice_id)))
    try:
        Microsoft(CFG).set_deleted(file_ids, category, issue_date, False)
    except Exception:
        app.logger.exception("Error recuperando archivos de OneDrive")
        return jsonify(ok=True, warning="Factura recuperada, pero sus archivos siguen en la carpeta "
                                        "«Facturas borradas» de OneDrive. Muévelos desde allí.")
    return jsonify(ok=True)


def _history(turns):
    """Convierte los turnos visibles en el navegador en mensajes para el modelo."""
    messages = []
    for turn in (turns if isinstance(turns, list) else [])[-MAX_TURNS:]:
        q, a = (turn.get("q"), turn.get("a")) if isinstance(turn, dict) else (None, None)
        if isinstance(q, str) and isinstance(a, str) and q.strip() and a.strip():
            messages += [{"role": "user", "content": q[:MAX_QUESTION]},
                         {"role": "assistant", "content": a[:6000]}]
    return messages


def _question(data):
    text = data.get("question")
    return text.strip()[:MAX_QUESTION] if isinstance(text, str) else ""  # la página ya limita el largo


def _chat_failed():
    app.logger.exception("Error respondiendo una pregunta")
    return jsonify(error="La IA no pudo responder. Revisa la conexión y el saldo "
                         "de la API, y vuelve a intentarlo."), 502


def _chat_reply(answer, included, available):
    if not answer.strip():
        return jsonify(error="La IA devolvió una respuesta vacía. Vuelve a intentarlo."), 502
    return jsonify(answer=answer, included=included, available=available)


@app.post("/chat")
@login_required
def chat():
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    category = data.get("category")
    question = _question(data)
    if category not in visible() or not question:
        return jsonify(error="Elige un servicio y escribe una pregunta."), 400

    rows, period = STORE.invoices_by_category(category), read_period(data.get("period"))
    if period:  # si no caben todas, que la IA vea primero las que hay en pantalla
        rows.sort(key=lambda r: not month_of(r.get("issue_date")).startswith(period))
    for row in rows:
        row["enlace"] = url_for("invoice_summary", invoice_id=row["id"], _external=True)
        row["estado_pago"] = f"pagada el {row['paid_at']}" if row.get("paid_at") else "pendiente"
        for key in ("id", *HIDDEN):
            row.pop(key, None)
    try:
        answer, included = answer_question(
            CFG, category, rows, question, _history(data.get("turns")), period)
    except Exception:
        return _chat_failed()
    return _chat_reply(answer, included, len(rows))


@app.post("/chat/general")
@login_required
def general_chat():
    """Preguntas sobre todos los servicios que esta persona puede ver."""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    question, year = _question(data), data.get("year")
    if not question or not isinstance(year, str) or not re.fullmatch(r"20\d\d", year):
        return jsonify(error="Escribe una pregunta."), 400
    services = visible()
    rows = [inv for inv in STORE.all_invoices() if inv["category"] in services]
    link = url_for("invoice_summary", invoice_id=0, _external=True).replace("/0/", "/ID/")
    try:
        answer, included = answer_general(CFG, rows, question, _history(data.get("turns")), year, link)
    except Exception:
        return _chat_failed()
    return _chat_reply(answer, included, len(rows))


if __name__ == "__main__":
    from waitress import serve

    with socket.socket() as probe:  # dos paneles a la vez leerían cada correo dos veces
        if probe.connect_ex(("127.0.0.1", PORT)) == 0:
            print("El panel ya está abierto en otra ventana. Ciérralo allí con Ctrl + C.")
            raise SystemExit(3)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Falta la clave de la IA: define ANTHROPIC_API_KEY (ver README.md).")
        raise SystemExit(3)
    avisos.setup_logging()
    threading.Thread(target=watch_mail, daemon=True).start()
    threading.Thread(target=make_backups, daemon=True).start()
    if CFG.get("solar_url"):
        threading.Thread(target=watch_solar, daemon=True).start()
    log.info("Panel abierto en http://localhost:%s", PORT)
    # Solo escucha en este computador; desde fuera se entra por el túnel, que pone el https.
    serve(app, host="127.0.0.1", port=PORT, threads=8, ident=None, clear_untrusted_proxy_headers=False,
          max_request_body_size=1_000_000)
