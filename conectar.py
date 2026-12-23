"""Conecta tu cuenta de Outlook. Se ejecuta una vez, o cuando el panel avise.

Para elegir la cuenta: py conectar.py tu-correo@outlook.com
"""
import json
import sys

from services import Microsoft, NotConnected, sign_in

cfg = json.load(open("config.json", encoding="utf-8"))
try:
    print("Se abrirá el navegador para iniciar sesión en Microsoft…")
    print("Cuenta conectada:", sign_in(cfg, sys.argv[1] if len(sys.argv) > 1 else None))
    ms = Microsoft(cfg)
    print("Correos recientes en la bandeja de entrada:", len(ms.recent_message_ids(cfg["days_back"])))
    ms.folder(cfg["folder_name"])
    print(f"Carpeta '{cfg['folder_name']}' lista en OneDrive. Ya puedes abrir el panel.")
except (NotConnected, RuntimeError) as exc:
    raise SystemExit(f"No se pudo conectar: {exc}")
