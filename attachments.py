"""Prepara los adjuntos: abre ZIP, descarta logos y convierte fotos y escaneados."""
import base64
import html
import io
import os
import re
import zipfile

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".heif")
DOC_EXT = (".pdf", ".xml", ".zip")

MAX_FILE = 25 * 1024 * 1024   # bytes por archivo
MAX_ZIP_TOTAL = 60 * 1024 * 1024  # bytes descomprimidos por correo
MAX_FILES = 30                # archivos útiles por correo
MAX_VISUALS = 8               # fotos o escaneados que se envían a la IA
MAX_SCAN_PAGES = 10
MIN_PDF_TEXT = 200            # con menos caracteres se trata como escaneado
MAX_SIDE = 2400               # píxeles; suficiente para leer letra pequeña


def is_candidate(name, mime):
    """¿Vale la pena descargar este adjunto?"""
    name, mime = (name or "").lower(), (mime or "").lower()
    return (name.endswith(DOC_EXT + IMAGE_EXT) or mime.startswith("image/")
            or mime in ("application/pdf", "application/zip", "application/x-zip-compressed",
                        "application/xml", "text/xml"))


def _kind(name, mime, data):
    # El contenido manda: muchos correos envían los archivos con un tipo equivocado.
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        return "zip"
    if name.lower().endswith(".xml") or data[:200].lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<?xml"):
        return "xml"
    if name.lower().endswith(IMAGE_EXT) or (mime or "").startswith("image/"):
        return "image"
    return None


def _looks_like_logo(width, height):
    """Logos, iconos y banners de firma. Los tiquetes, altos y estrechos, sí pasan."""
    return min(width, height) < 300 or width * height < 250_000 or width / height > 3


def expand(raw):
    """Recibe [(nombre, mime, bytes)] y devuelve (archivos útiles, problemas)."""
    files, problems = [], []
    budget = [MAX_ZIP_TOTAL]

    def add(name, mime, data, depth):
        kind = _kind(name, mime, data)
        if kind is None:
            return
        if kind == "zip":
            open_zip(name, data, depth)
            return
        if kind == "image":
            try:
                with Image.open(io.BytesIO(data)) as img:
                    if _looks_like_logo(*img.size):
                        return
                    mime = Image.MIME.get(img.format, mime)
            except Exception:
                problems.append(f"No se pudo abrir la imagen {name}")
                return
        if len(files) >= MAX_FILES:
            note = f"El correo trae más de {MAX_FILES} archivos; no se leyeron todos"
            if note not in problems:
                problems.append(note)
            return
        files.append((name, {"pdf": "application/pdf", "xml": "application/xml"}.get(kind, mime), data))

    def open_zip(name, data, depth):
        if depth >= 2:
            problems.append(f"{name} tiene demasiados ZIP anidados")
            return
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for info in archive.infolist():
                    inner = os.path.basename(info.filename.replace("\\", "/"))
                    if (info.is_dir() or info.filename.startswith("__MACOSX")
                            or not inner.lower().endswith(DOC_EXT + IMAGE_EXT)):
                        continue
                    if info.flag_bits & 1:
                        problems.append(f"{name} está protegido con contraseña")
                        return
                    # Se lee con tope real: el tamaño declarado en un ZIP puede ser falso.
                    limit = min(MAX_FILE, budget[0])
                    with archive.open(info) as handle:
                        content = handle.read(limit + 1)
                    if len(content) > limit:
                        problems.append(f"{inner} (dentro de {name}) es demasiado grande")
                        continue
                    budget[0] -= len(content)
                    add(inner, "", content, depth + 1)
        except Exception:
            problems.append(f"No se pudo abrir {name}")

    for name, mime, data in raw:
        if len(data) > MAX_FILE:
            problems.append(f"{name} es demasiado grande")
        else:
            add(name, mime, data, 0)
    return files, problems


def _xml_text(data):
    """Quita firmas y certificados: ocupan mucho y desplazan los datos de la factura."""
    text = data.decode("utf-8", "ignore")
    if "&lt;" in text:
        text = html.unescape(text)
    text = re.sub(r"<((?:\w+:)?Signature)\b[^>]*>.*?</\1>", "", text, flags=re.S)
    text = re.sub(r"[A-Za-z0-9+/=]{300,}", "", text)
    return re.sub(r">\s+<", "><", text)


def _image_block(data):
    with Image.open(io.BytesIO(data)) as img:
        img = ImageOps.exif_transpose(img)  # endereza las fotos de celular
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            white = Image.new("RGBA", img.size, "white")
            img = Image.alpha_composite(white, img)
        img = img.convert("RGB")
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=90)
    return _block("image", "image/jpeg", out.getvalue())


def _block(kind, media_type, data):
    return {"type": kind, "source": {
        "type": "base64", "media_type": media_type,
        "data": base64.standard_b64encode(data).decode("ascii")}}


def _pdf(name, data):
    """Devuelve (texto, bloque visual, problema); el bloque solo si está escaneado."""
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        return "", None, f"{name} está protegido con contraseña"
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    if len("".join(text.split())) >= MIN_PDF_TEXT:
        return text, None, None
    total = len(reader.pages)
    writer = PdfWriter()
    for page in reader.pages[:MAX_SCAN_PAGES]:
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    problem = f"De {name} solo se leyeron {MAX_SCAN_PAGES} de {total} páginas" if total > MAX_SCAN_PAGES else None
    return text, _block("document", "application/pdf", out.getvalue()), problem


def to_blocks(files):
    """Convierte los archivos en contenido para la IA: (bloques, problemas)."""
    blocks, problems, visuals = [], [], 0
    for name, mime, data in files:
        text, visual, problem = "", None, None
        try:
            if mime == "application/pdf":
                text, visual, problem = _pdf(name, data)
            elif mime == "application/xml":
                text = _xml_text(data)
            else:
                visual = _image_block(data)
        except Exception:
            problem = f"No se pudo leer {name}"
        if problem:
            problems.append(problem)
        if visual and visuals >= MAX_VISUALS:
            problems.append(f"No se leyó {name}: el correo trae demasiadas imágenes")
            visual = None
        if visual or text.strip():
            limit = 40000 if mime == "application/xml" else 15000
            blocks.append({"type": "text", "text": f"--- Adjunto: {name} ---\n{text[:limit]}".strip()})
        if visual:
            blocks.append(visual)
            visuals += 1
    return blocks, problems
