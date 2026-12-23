"""Usuarios del panel. Los que se crean aquí son administradores; los demás se crean en el panel,
en Administración. No hace falta reiniciarlo: los cambios valen al instante.

  py usuarios.py lista
  py usuarios.py crear ana     (pide la contraseña; si ya existe, la cambia)
  py usuarios.py quitar ana    (cierra también sus sesiones abiertas)
"""
import getpass
import json
import re
import sys

from store import MIN_PASSWORD, USER_NAME, Store, password_problem


def main(args):
    store = Store(json.load(open("config.json", encoding="utf-8"))["db_path"])
    action, name = (args + ["", ""])[:2]
    name = name.strip().lower()
    if action == "lista" and len(args) == 1:
        print("\n".join(store.user_names()) or "Todavía no hay usuarios.")
    elif action == "crear" and re.fullmatch(USER_NAME, name):
        print(f"Contraseña para {name}, de {MIN_PASSWORD} caracteres o más. No se ve mientras la escribes.")
        password = getpass.getpass("Contraseña: ")
        problem = password_problem(name, password)
        if problem:
            raise SystemExit(problem + " No se cambió nada.")
        if getpass.getpass("Repítela: ") != password:
            raise SystemExit("Las dos no coinciden. No se cambió nada.")
        store.set_user(name, password)
        print(f"Listo: {name} ya puede entrar al panel.")
    elif action == "quitar" and name:
        print(f"{name} ya no puede entrar." if store.remove_user(name) else f"No existe el usuario {name}.")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
