"""Conexión con Outlook y OneDrive a través de Microsoft Graph."""
import email
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from email import policy
from urllib.parse import quote

import msal
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from attachments import is_candidate
from store import NO_DATE, month_of

GRAPH = "https://graph.microsoft.com/v1.0"
TOKEN_FILE = "microsoft_token.json"
DELETED_FOLDER = "Facturas borradas"
MONTHS = ("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre",
          "Octubre", "Noviembre", "Diciembre")
TINY_IMAGE = 10_000  # bytes: por debajo son iconos o logos, no se descargan
log = logging.getLogger("facturas")
_token_lock = threading.Lock()
_cached = {}  # evita preparar la conexión de nuevo en cada petición


class NotConnected(Exception):
    """Falta iniciar sesión en Microsoft, o la sesión venció."""


class NotFound(Exception):
    """El archivo, la carpeta o el correo ya no existe."""


# ---------- Inicio de sesión ----------
def _scopes(cfg):
    return ["Mail.Read", cfg.get("onedrive_permission", "Files.ReadWrite.AppFolder")]


def _msal_app(cfg):
    if not cfg.get("microsoft_client_id"):
        raise NotConnected("Falta microsoft_client_id en config.json (ver README.md).")
    saved = os.stat(TOKEN_FILE).st_mtime_ns if os.path.exists(TOKEN_FILE) else None
    key = (cfg["microsoft_client_id"], cfg.get("microsoft_tenant"), saved)
    if key in _cached:
        return _cached[key]
    cache = msal.SerializableTokenCache()
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as f:
            cache.deserialize(f.read())
    app = msal.PublicClientApplication(
        cfg["microsoft_client_id"], token_cache=cache,
        authority="https://login.microsoftonline.com/" + cfg.get("microsoft_tenant", "common"))
    _cached.clear()
    _cached[key] = app, cache
    return app, cache


def _save(cache):
    if cache.has_state_changed:
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(cache.serialize())


def sign_in(cfg, address=None):
    """Abre el navegador para autorizar. Devuelve la cuenta conectada."""
    with _token_lock:
        app, cache = _msal_app(cfg)
        result = app.acquire_token_interactive(_scopes(cfg), login_hint=address,
                                               prompt="login" if address else "select_account")
        if "access_token" not in result:
            raise NotConnected(result.get("error_description") or result.get("error"))
        username = result.get("id_token_claims", {}).get("preferred_username")
        if address and (username or "").lower() != address.lower():
            raise NotConnected(f"entraste con {username} y no con {address}. No se cambió nada.")
        for account in app.get_accounts():  # una sola cuenta conectada a la vez
            if username and account["username"].lower() != username.lower():
                app.remove_account(account)
        _save(cache)
    return username


def _access_token(cfg):
    with _token_lock:
        app, cache = _msal_app(cfg)
        accounts = app.get_accounts()
        result = app.acquire_token_silent(_scopes(cfg), account=accounts[0]) if accounts else None
        _save(cache)
    if not result:
        raise NotConnected("La sesión de Microsoft no está iniciada o venció.")
    return result["access_token"]


def account_id(cfg):
    """Identifica la cuenta conectada, para saber de cuál ya se cargaron los correos anteriores."""
    with _token_lock:
        accounts = _msal_app(cfg)[0].get_accounts()
    if not accounts:
        raise NotConnected("La sesión de Microsoft no está iniciada.")
    return accounts[0]["home_account_id"]


def _clean_name(name):
    """Nombre válido en OneDrive, sin perder la extensión."""
    name = re.sub(r'[\\/:*?"<>|#%\x00-\x1f]', "_", name).strip(" .") or "archivo"
    stem, ext = os.path.splitext(name)
    return stem[:200 - len(ext)] + ext if len(ext) < 10 else name[:200]


class Microsoft:
    def __init__(self, cfg):
        self.cfg = cfg
        self.http = requests.Session()
        self.http.mount("https://", HTTPAdapter(max_retries=Retry(
            total=3, backoff_factor=1, status_forcelist=(429, 502, 503, 504),
            allowed_methods=("GET", "PATCH"), raise_on_status=False)))
        self._folders = {}

    def _call(self, method, path, headers=None, **kwargs):
        url = path if path.startswith(GRAPH + "/") else GRAPH + path
        resp = self.http.request(method, url, timeout=60, headers={
            "Authorization": "Bearer " + _access_token(self.cfg),
            # Con id inmutable, mover un correo de carpeta no lo hace parecer nuevo.
            "Prefer": 'IdType="ImmutableId", outlook.body-content-type="text"',
            **(headers or {})}, **kwargs)
        if resp.status_code == 404:
            raise NotFound(path)
        if resp.status_code == 401:
            raise NotConnected("Microsoft rechazó la sesión.")
        if not resp.ok:
            raise RuntimeError(f"Microsoft respondió {resp.status_code}: {resp.text[:300]}")
        return resp

    def _pages(self, path, params):
        page = self._call("GET", path, params=params).json()
        yield from page["value"]
        while page.get("@odata.nextLink"):
            page = self._call("GET", page["@odata.nextLink"]).json()
            yield from page["value"]

    # ---------- Outlook ----------
    def recent_message_ids(self, days, folder="inbox"):
        since = datetime.now(timezone.utc) - timedelta(days=days)
        # No se filtra por hasAttachments: es falso si la foto va pegada en el cuerpo.
        only = {a.lower() for a in self.cfg.get("only_from") or []}  # si está vacío, se leen todos
        return [m["id"] for m in self._pages(f"/me/mailFolders/{folder}/messages", {
            "$filter": f"receivedDateTime ge {since:%Y-%m-%dT%H:%M:%SZ}",
            "$orderby": "receivedDateTime desc", "$select": "id,from", "$top": 100})
                if not only or ((m.get("from") or {}).get("emailAddress") or {}).get("address", "").lower() in only]

    def get_message_content(self, msg_id):
        """Devuelve (cabeceras, cuerpo en texto, [(nombre, mime, bytes)] sin filtrar)."""
        path = f"/me/messages/{quote(msg_id, safe='')}"
        msg = self._call("GET", path, params={"$select": "subject,from,body"}).json()
        sender = (msg.get("from") or {}).get("emailAddress") or {}
        headers = {"Subject": msg.get("subject") or "",
                   "From": f"{sender.get('name', '')} <{sender.get('address', '')}>"}
        files = []

        def add(name, mime, size, read):
            if is_candidate(name, mime) and not (mime.startswith("image/") and size < TINY_IMAGE):
                name = name or f"adjunto-{len(files) + 1}.{mime.split('/')[-1]}"
                files.append((name, mime or "application/octet-stream", read()))

        for att in list(self._pages(f"{path}/attachments",
                                    {"$select": "id,name,contentType,size"})):
            def raw(att_id=att["id"]):
                return self._call(
                    "GET", f"{path}/attachments/{quote(att_id, safe='')}/$value").content

            kind = att.get("@odata.type", "")
            if kind.endswith("itemAttachment"):  # correo reenviado como adjunto
                for part in email.message_from_bytes(raw(), policy=policy.default).walk():
                    if not part.is_multipart():
                        data = part.get_payload(decode=True) or b""
                        add(part.get_filename() or "", part.get_content_type(), len(data),
                            lambda data=data: data)
            elif not kind.endswith("referenceAttachment"):  # esos son solo enlaces a la nube
                add(att.get("name") or "", att.get("contentType") or "", att.get("size") or 0, raw)
        return headers, (msg.get("body") or {}).get("content") or "", files

    # ---------- OneDrive ----------
    def folder(self, *names):
        """Id de una carpeta dentro de la carpeta de la aplicación; la crea si falta."""
        if names in self._folders:
            return self._folders[names]
        if not names:
            folder_id = self._call("GET", "/me/drive/special/approot").json()["id"]
        else:
            parent, name = self.folder(*names[:-1]), _clean_name(names[-1])
            try:
                folder_id = self._call(
                    "GET", f"/me/drive/items/{parent}:/{quote(name)}").json()["id"]
            except NotFound:
                folder_id = self._call("POST", f"/me/drive/items/{parent}/children",
                                       json={"name": name, "folder": {}}).json()["id"]
        self._folders[names] = folder_id
        return folder_id

    def invoice_folder(self, category, issue_date):
        """Carpeta por año, mes y servicio: Facturas/2026/12 - Diciembre/Luz."""
        month = month_of(issue_date)
        if month == NO_DATE:
            return self.folder(self.cfg["folder_name"], "Sin fecha", category)
        year, number = month.split("-")
        return self.folder(self.cfg["folder_name"], year, f"{number} - {MONTHS[int(number) - 1]}", category)

    def upload_file(self, folder_id, filename, data, mime):
        # rename: si ya hay un archivo con ese nombre, no lo reemplaza.
        return self._call(
            "PUT", f"/me/drive/items/{folder_id}:/{quote(_clean_name(filename))}:/content"
                   "?@microsoft.graph.conflictBehavior=rename",
            headers={"Content-Type": mime}, data=data).json()

    def download(self, file_id):
        """(nombre, contenido) de un archivo guardado."""
        name = self._call("GET", f"/me/drive/items/{file_id}", params={"$select": "id,name"}).json()["name"]
        return name, self._call("GET", f"/me/drive/items/{file_id}/content").content

    def _move(self, file_id, folder_id):
        self._call("PATCH", f"/me/drive/items/{file_id}", json={
            "parentReference": {"id": folder_id},
            "@microsoft.graph.conflictBehavior": "rename"})

    def set_deleted(self, file_ids, category, issue_date, deleted):
        """Lleva los archivos a "Facturas borradas" o los devuelve."""
        if file_ids:
            home, bin_ = self.invoice_folder(category, issue_date), self.folder(DELETED_FOLDER)
            self._move_all(file_ids, *((home, bin_) if deleted else (bin_, home)))

    def refile(self, file_ids, old, new):
        """Cambia los archivos de carpeta. old y new son (servicio, fecha de la factura)."""
        if file_ids and (old[0], month_of(old[1])) != (new[0], month_of(new[1])):
            self._move_all(file_ids, self.invoice_folder(*old), self.invoice_folder(*new))

    def _move_all(self, file_ids, source, target):
        """Mueve todos los archivos. Si uno falla, devuelve los anteriores a su sitio."""
        done = []
        try:
            for file_id in file_ids:
                try:
                    self._move(file_id, target)
                    done.append(file_id)
                except NotFound:  # ya lo eliminaron a mano
                    pass
        except Exception:
            for file_id in done:
                try:
                    self._move(file_id, source)
                except Exception:
                    log.error("No se pudo revertir en OneDrive el archivo %s", file_id)
            raise
