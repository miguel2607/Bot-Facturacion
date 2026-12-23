"""Abre el panel y lo mantiene encendido. Con «tunel», además lo publica en internet.

  py iniciar.py          solo en este computador
  py iniciar.py tunel    también con un enlace de Cloudflare
Para cerrar todo: Ctrl + C.
"""
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import requests

import avisos
from store import Store

PORT = 8080
LINK = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")


def keep_awake(on):
    """Evita que Windows suspenda el computador mientras esto esté abierto (la pantalla sí se apaga)."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))


def tunnel_program(cfg):
    path = cfg.get("cloudflared") or ""
    found = path if os.path.isfile(path) else shutil.which("cloudflared")
    if not found:
        raise SystemExit("No se encontró cloudflared.exe. Escribe su ubicación en «cloudflared», en config.json.")
    return found


def announce(process, link):
    """Muestra el enlace cuando ya funciona. Cloudflare puede tardar varios minutos en publicarlo.

    Se pregunta por https a su DNS: abrirlo antes de tiempo haría que Windows recuerde que no existe.
    """
    print("\n  Preparando el enlace. Puede tardar hasta 15 minutos: no cierres esta ventana.\n", flush=True)
    start, warned = time.monotonic(), False
    while process.poll() is None:
        try:
            answer = requests.get("https://cloudflare-dns.com/dns-query", timeout=10,
                                  params={"name": link.removeprefix("https://"), "type": "A"},
                                  headers={"accept": "application/dns-json"}).json()
            if answer.get("Answer"):
                print(f"\n  ENLACE PARA COMPARTIR:  {link}\n  Cambia cada vez que se abre el túnel.\n", flush=True)
                avisos.log.info("Túnel listo en %.0f min: %s", (time.monotonic() - start) / 60, link)
                return
        except (requests.RequestException, ValueError):
            pass
        if not warned and time.monotonic() - start > 1200:
            warned = True
            print("  Cloudflare está tardando más de lo normal. Puedes seguir esperando, o cerrar con "
                  "Ctrl + C y abrirlo otra vez.\n", flush=True)
        time.sleep(10)


def watch_tunnel(process):
    """Lee la salida del túnel: busca el enlace y guarda los errores en el registro."""
    shown = False
    for line in process.stderr:
        link = LINK.search(line)
        if link and not shown:
            shown = True
            threading.Thread(target=announce, args=(process, link[0]), daemon=True).start()
        elif " ERR " in line:
            avisos.log.warning("Túnel: %s", line.strip()[:300])


def start_tunnel(program, port):
    process = subprocess.Popen(
        [program, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
        stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    threading.Thread(target=watch_tunnel, args=(process,), daemon=True).start()
    return process


def main(args):
    if args not in ([], ["tunel"]):
        raise SystemExit(__doc__)
    cfg = json.load(open("config.json", encoding="utf-8"))
    if not Store(cfg["db_path"]).user_names():
        raise SystemExit("Primero crea tu usuario:  py usuarios.py crear tu-nombre")
    port = cfg.get("port", PORT)
    parts = {"panel": lambda: subprocess.Popen([sys.executable, "panel.py"])}
    if args:
        program = tunnel_program(cfg)
        parts["túnel"] = lambda: start_tunnel(program, port)
    avisos.setup_logging()
    running, started, fails = {}, {}, dict.fromkeys(parts, 0)
    keep_awake(True)
    try:
        while True:
            for name, start in parts.items():
                process = running.get(name)
                if process and process.poll() is None:
                    if time.monotonic() - started[name] > 60:
                        fails[name] = 0
                    continue
                if process:
                    if name == "panel" and process.returncode == 3:  # no se arregla reintentando
                        raise SystemExit(1)
                    fails[name] += 1
                    avisos.log.error("Se cerró el %s (código %s). Se abre otra vez.", name, process.returncode)
                    if fails[name] == 3:
                        avisos.notify(f"El {name} se está cerrando", "Revisa panel.log en el computador del panel.")
                    time.sleep(min(2 ** fails[name], 60))
                running[name], started[name] = start(), time.monotonic()
            time.sleep(1)
    except KeyboardInterrupt:
        print("Cerrando…")
    finally:
        keep_awake(False)
        for process in running.values():
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    main(sys.argv[1:])
