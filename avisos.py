"""Registro en panel.log, avisos en la pantalla del computador y copias de seguridad."""
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import date
from logging.handlers import RotatingFileHandler

LOG_FILE = "panel.log"
BACKUP_DIR = "copias"
BACKUPS_KEPT = 14
ALERT_AFTER = 180  # segundos con un fallo antes de avisar: los cortes breves no molestan
log = logging.getLogger("facturas")

# El texto va en variables de entorno, así nunca se interpreta como código.
_BALLOON = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$n = New-Object System.Windows.Forms.NotifyIcon
$n.Icon = [System.Drawing.SystemIcons]::Information
$n.Visible = $true
$n.ShowBalloonTip(10000, $env:AVISO_TITULO, $env:AVISO_TEXTO, 'Info')
Start-Sleep 12
$n.Dispose()
"""


def setup_logging():
    form = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    screen = logging.StreamHandler()
    file = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (screen, file):
        handler.setFormatter(form)
        root.addHandler(handler)
    for noisy in ("httpx", "httpx2", "anthropic", "msal", "urllib3", "waitress.queue"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def notify(title, text):
    """Notificación de Windows. Si no se puede mostrar, queda en el registro."""
    log.warning("AVISO: %s. %s", title, text)
    if sys.platform != "win32":
        return
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _BALLOON],
            env={**os.environ, "AVISO_TITULO": title, "AVISO_TEXTO": text},
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        log.exception("No se pudo mostrar el aviso")


class Alarm:
    """Avisa una vez si un fallo dura, y otra vez cuando se arregla."""
    def __init__(self, name):
        self.name, self.since, self.sent = name, None, False

    def update(self, error):
        now = time.monotonic()
        if not error:
            if self.sent:
                notify(f"{self.name}: arreglado", "Ya funciona otra vez.")
            self.since, self.sent = None, False
            return
        self.since = now if self.since is None else self.since
        if not self.sent and now - self.since >= ALERT_AFTER:
            self.sent = True
            notify(f"{self.name}: hay un problema", error)


def daily_backup(db_path):
    """Copia la base una vez al día, comprueba la copia y conserva las más recientes."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    target = os.path.join(BACKUP_DIR, f"facturas-{date.today().isoformat()}.db")
    if os.path.exists(target):
        return None
    partial = target + ".tmp"
    if os.path.exists(partial):
        os.remove(partial)
    source, copy = sqlite3.connect(db_path), sqlite3.connect(partial)
    try:
        source.backup(copy)
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
        source.close()
    if result != "ok":
        raise RuntimeError(f"la copia salió dañada: {result}")
    os.replace(partial, target)
    ours = sorted(f for f in os.listdir(BACKUP_DIR) if re.fullmatch(r"facturas-\d{4}-\d\d-\d\d\.db", f))
    for old in ours[:-BACKUPS_KEPT]:
        os.remove(os.path.join(BACKUP_DIR, old))
    log.info("Copia de seguridad guardada en %s", target)
    return target
