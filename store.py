"""Base de datos local (SQLite): mensajes procesados y facturas extraídas."""
import json
import math
import re
import sqlite3
import threading

from werkzeug.security import check_password_hash, generate_password_hash

USER_NAME = r"[a-z0-9ñ._-]{2,40}"
MIN_PASSWORD = 12
HASH = "pbkdf2:sha256:600000"
_NOBODY = generate_password_hash("nadie", HASH)  # iguala el tiempo cuando el usuario no existe


def password_problem(name, password):
    """Por qué no sirve una contraseña, o None si está bien."""
    if len(password) < MIN_PASSWORD:
        return f"Es muy corta: usa al menos {MIN_PASSWORD} caracteres."
    if len(password) > 200:
        return "Es demasiado larga."
    if len(set(password)) < 5 or name in password.lower():
        return "Es fácil de adivinar: no uses tu nombre ni repitas letras."
    return None


def to_number(value):
    """Convierte un valor extraído a número; None si no se puede interpretar."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = re.sub(r"[^\d.,-]", "", value)
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", text):    # 1.234.567,89
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):  # 1,234,567.89
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


NO_DATE = "sin-fecha"


def month_of(issue_date):
    """Mes de una factura, "2026-12"; NO_DATE si la fecha falta o no se entiende."""
    found = re.match(r"(20\d\d-(0[1-9]|1[0-2]))-\d\d", str(issue_date or ""))
    return found[1] if found else NO_DATE


def other_data(invoice):
    """Datos adicionales leídos en la factura: [(etiqueta, valor)]."""
    extras = invoice.get("other_data")
    return [(str(x["label"]), str(x["value"])) for x in (extras if isinstance(extras, list) else [])
            if isinstance(x, dict) and x.get("label") and x.get("value") not in (None, "")]


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS processed (
                    msg_id TEXT PRIMARY KEY,
                    status TEXT
                );
                CREATE TABLE IF NOT EXISTS invoices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    msg_id TEXT,
                    category TEXT,
                    provider TEXT,
                    nit TEXT,
                    invoice_number TEXT,
                    issue_date TEXT,
                    total TEXT,
                    currency TEXT,
                    data_json TEXT,
                    drive_link TEXT,
                    UNIQUE (nit, invoice_number)
                );
                -- Facturas borradas desde el panel: se guardan para poder deshacer.
                CREATE TABLE IF NOT EXISTS deleted_invoices (
                    id INTEGER PRIMARY KEY,
                    msg_id TEXT, category TEXT, provider TEXT, nit TEXT,
                    invoice_number TEXT, issue_date TEXT, total TEXT, currency TEXT,
                    data_json TEXT, drive_link TEXT,
                    deleted_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS users (name TEXT PRIMARY KEY, hash TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
                -- Paneles solares, en kWh: la última lectura de cada día y los meses escritos a mano.
                CREATE TABLE IF NOT EXISTS solar_days (
                    day TEXT PRIMARY KEY, at TEXT, kwh REAL, month REAL, total REAL
                );
                CREATE TABLE IF NOT EXISTS solar_months (month TEXT PRIMARY KEY, kwh REAL NOT NULL);
                -- Quién hizo qué y cuándo (hora de este computador).
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at TEXT DEFAULT (datetime('now', 'localtime')),
                    user TEXT, action TEXT, detail TEXT
                );
                """
            )
            have = {row[1] for row in self.db.execute("PRAGMA table_info(users)")}
            for column, kind in (
                    ("admin", "INTEGER NOT NULL DEFAULT 1"),  # los anteriores a los permisos ya veían todo
                    ("categories", "TEXT"),                   # JSON; NULL = todos los servicios
                    ("can_change", "INTEGER NOT NULL DEFAULT 1"),
                    ("must_change", "INTEGER NOT NULL DEFAULT 0")):  # clave temporal
                if column not in have:
                    self.db.execute(f"ALTER TABLE users ADD COLUMN {column} {kind}")
            self.db.commit()

    # ---------- Usuarios e historial ----------
    def user_names(self):
        with self.lock:
            return [n for n, in self.db.execute("SELECT name FROM users ORDER BY name")]

    def _user(self, row):
        name, saved, admin, categories, can_change, must_change = row
        return {"name": name, "hash": saved, "admin": bool(admin), "must_change": bool(must_change),
                # Un administrador siempre ve y puede todo.
                "categories": None if admin or categories is None else json.loads(categories),
                "can_change": bool(admin or can_change)}

    def user(self, name):
        with self.lock:
            row = self.db.execute("SELECT name, hash, admin, categories, can_change, must_change "
                                  "FROM users WHERE name=?", (name,)).fetchone()
        return row and self._user(row)

    def users(self):
        with self.lock:
            rows = self.db.execute("SELECT name, hash, admin, categories, can_change, must_change "
                                   "FROM users ORDER BY admin DESC, name").fetchall()
            last = dict(self.db.execute("SELECT user, MAX(at) FROM events "
                                        "WHERE action='Entró al panel' GROUP BY user"))
        return [{**self._user(row), "last": last.get(row[0])} for row in rows]

    def check_user(self, name, password):
        """El usuario si la contraseña es correcta; None si no."""
        user = self.user(name)
        return user if check_password_hash(user["hash"] if user else _NOBODY, password) and user else None

    def add_user(self, name, password, admin, categories, can_change, must_change=True):
        """Falla con sqlite3.IntegrityError si ya existe."""
        with self.lock, self.db:
            self.db.execute("INSERT INTO users(name, hash, admin, categories, can_change, must_change) "
                            "VALUES (?,?,?,?,?,?)",
                            (name, generate_password_hash(password, HASH), admin,
                             None if categories is None else json.dumps(categories, ensure_ascii=False),
                             can_change, must_change))

    def set_permissions(self, name, admin, categories, can_change):
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE users SET admin=?, categories=?, can_change=? WHERE name=?",
                (admin, None if categories is None else json.dumps(categories, ensure_ascii=False),
                 can_change, name)).rowcount == 1

    def set_password(self, name, password, must_change=False):
        with self.lock, self.db:
            return self.db.execute("UPDATE users SET hash=?, must_change=? WHERE name=?",
                                   (generate_password_hash(password, HASH), must_change, name)).rowcount == 1

    def set_user(self, name, password):
        """Desde el computador del panel: cambia la clave o crea un administrador."""
        if not self.set_password(name, password):
            self.add_user(name, password, True, None, True, must_change=False)

    def remove_user(self, name):
        with self.lock, self.db:
            return self.db.execute("DELETE FROM users WHERE name=?", (name,)).rowcount == 1

    def add_event(self, user, action, detail=""):
        with self.lock, self.db:
            self.db.execute("INSERT INTO events(user, action, detail) VALUES (?,?,?)",
                            (user, action, detail))

    def events(self, limit=300):
        with self.lock:
            return self.db.execute("SELECT at, user, action, detail FROM events "
                                   "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def setting(self, key):
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row and row[0]

    def set_setting(self, key, value):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?,?)", (key, value))

    # ---------- Paneles solares ----------
    def save_solar(self, r):
        """Guarda la lectura del día si es más nueva que la que había."""
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO solar_days(day, at, kwh, month, total) VALUES (?,?,?,?,?) "
                "ON CONFLICT(day) DO UPDATE SET at=excluded.at, kwh=excluded.kwh, month=excluded.month, "
                "total=excluded.total WHERE excluded.at > solar_days.at",
                (r["at"][:10], r["at"], r["day"], r["month"], r["total"]))
            self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('solar', ?)", (json.dumps(r),))

    def solar(self):
        """(lecturas por día, {mes: kWh escritos a mano}, la última lectura o None)."""
        with self.lock:
            days = self.db.execute("SELECT day, kwh, month, total FROM solar_days ORDER BY day").fetchall()
            manual = dict(self.db.execute("SELECT month, kwh FROM solar_months"))
            latest = self.db.execute("SELECT value FROM settings WHERE key='solar'").fetchone()
        return ([dict(zip(("day", "kwh", "month", "total"), d)) for d in days], manual,
                latest and json.loads(latest[0]))

    def set_solar_months(self, months):
        with self.lock, self.db:
            for month, kwh in months.items():
                if kwh is None:
                    self.db.execute("DELETE FROM solar_months WHERE month=?", (month,))
                else:
                    self.db.execute("INSERT OR REPLACE INTO solar_months(month, kwh) VALUES (?,?)", (month, kwh))

    # ---------- Correos y facturas ----------
    def is_processed(self, msg_id):
        with self.lock:
            row = self.db.execute(
                # "sin adjuntos" es de la versión que no leía fotos ni ZIP: se reintenta.
                "SELECT 1 FROM processed WHERE msg_id=? AND status<>'sin adjuntos'", (msg_id,)
            ).fetchone()
        return row is not None

    def mark(self, msg_id, status):
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO processed(msg_id, status) VALUES (?,?)",
                (msg_id, status),
            )
            self.db.commit()

    def invoice_exists(self, nit, number):
        with self.lock:
            row = self.db.execute(
                "SELECT 1 FROM invoices WHERE nit=? AND invoice_number=?", (nit, number)
            ).fetchone()
        return row is not None

    def save_invoice(self, msg_id, category, r, link):
        with self.lock:
            self.db.execute(
                """INSERT OR IGNORE INTO invoices
                   (msg_id, category, provider, nit, invoice_number, issue_date,
                    total, currency, data_json, drive_link)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (msg_id, category, r.get("provider"), r.get("nit"),
                 r.get("invoice_number"), r.get("issue_date"),
                 str(r.get("total") or ""), r.get("currency"),
                 json.dumps(r, ensure_ascii=False), link),
            )
            self.db.commit()

    def invoices_by_category(self, category):
        with self.lock:
            rows = self.db.execute(
                "SELECT id, data_json, drive_link FROM invoices "
                "WHERE category=? ORDER BY issue_date DESC, id DESC",
                (category,),
            ).fetchall()
        return [{**json.loads(data), "drive_link": link, "id": row_id}
                for row_id, data, link in rows]

    def invoice(self, invoice_id):
        with self.lock:
            row = self.db.execute(
                "SELECT data_json, category FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        return row and {**json.loads(row[0]), "category": row[1]}

    def update_invoice(self, invoice_id, r):
        """Guarda una corrección. Falla con sqlite3.IntegrityError si repite NIT y número."""
        with self.lock, self.db:
            self.db.execute(
                "UPDATE invoices SET category=?, provider=?, nit=?, invoice_number=?, issue_date=?, "
                "total=?, currency=?, data_json=? WHERE id=?",
                (r["category"], r.get("provider"), r.get("nit"), r.get("invoice_number"),
                 r.get("issue_date"), "" if r.get("total") is None else str(r["total"]),
                 r.get("currency"), json.dumps(r, ensure_ascii=False), invoice_id))

    def newest(self, categories):
        """(id de la última factura de esos servicios, su categoría, su fecha, cuántas hay, cuántas pagadas)."""
        marks = ",".join("?" * len(categories))
        with self.lock:
            return self.db.execute(
                "SELECT COALESCE(MAX(id), 0), category, issue_date, COUNT(*), "
                "COUNT(json_extract(data_json, '$.paid_at')) FROM invoices "
                f"WHERE category IN ({marks})", categories).fetchone()

    def all_invoices(self):
        with self.lock:
            rows = self.db.execute("SELECT id, category, data_json FROM invoices").fetchall()
        return [{**json.loads(data), "id": row_id, "category": category} for row_id, category, data in rows]

    def mail_counts(self):
        with self.lock:
            return dict(self.db.execute("SELECT status, COUNT(*) FROM processed GROUP BY status"))

    def deleted_count(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM deleted_invoices").fetchone()[0]

    def invoice_files(self, table, invoice_id):
        """(ids de OneDrive, o None si es anterior a OneDrive; categoría; fecha); None si no existe."""
        with self.lock:
            row = self.db.execute(
                f"SELECT data_json, category, issue_date FROM {table} WHERE id=?", (invoice_id,)
            ).fetchone()
        return row and (json.loads(row[0]).get("onedrive_files"), row[1], row[2])

    def _move(self, source, target, invoice_id):
        columns = ("id, msg_id, category, provider, nit, invoice_number, issue_date, "
                   "total, currency, data_json, drive_link")
        with self.lock, self.db:  # las dos operaciones se guardan juntas o ninguna
            moved = self.db.execute(
                f"INSERT INTO {target} ({columns}) SELECT {columns} FROM {source} WHERE id=?",
                (invoice_id,),
            ).rowcount
            self.db.execute(f"DELETE FROM {source} WHERE id=?", (invoice_id,))
        return moved == 1

    def delete_invoice(self, invoice_id):
        return self._move("invoices", "deleted_invoices", invoice_id)

    def restore_invoice(self, invoice_id):
        """Falla con sqlite3.IntegrityError si la misma factura volvió a entrar."""
        return self._move("deleted_invoices", "invoices", invoice_id)

    def period_counts(self):
        """{servicio: {mes: [por pagar, total]}}"""
        with self.lock:
            rows = self.db.execute(
                "SELECT category, issue_date, COUNT(*) - COUNT(json_extract(data_json, '$.paid_at')), COUNT(*) "
                "FROM invoices GROUP BY category, issue_date").fetchall()
        counts = {}
        for category, issue_date, pending, total in rows:
            entry = counts.setdefault(category, {}).setdefault(month_of(issue_date), [0, 0])
            entry[0] += pending
            entry[1] += total
        return counts
