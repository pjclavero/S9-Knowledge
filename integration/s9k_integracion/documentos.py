"""Lectura de fuentes: texto y PDF con capa de texto. OCR y visión: interfaz preparada.

Copiado y adaptado de `legacy/v3/data-engine/app/knowledge_v3/multimodal/`@v3-archivada:

- `textutil.py`: `normalize_newlines`, `decode_text` (UTF-8 estricto, rechazo de
  binarios), `strip_span`, `split_paragraphs`, `split_bounded` y
  `join_wrapped_lines` (une las líneas visuales de un PDF SIN cambiar la longitud);
- `adapters/pdf.py`: `_open_reader` (cifrado con contraseña vacía,
  `PASSWORD_REQUIRED`, cifrado no soportado frente a PDF dañado) y la extracción
  página a página en la que una página rota no tumba el documento.

Se copian solo esas funciones. No se trae la detección de escaneos por cobertura
de imagen ni el OCR: en este entorno **no hay motor OCR instalado** (Tesseract y
pdftoppm no están autorizados aquí). Una página sin texto nativo queda declarada
como pendiente de reconocimiento (`paginas_sin_texto`), nunca como procesada.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from s9k_contrato.fuente import SourceKind

from .errores import FuenteIlegible

# ------------------------------------------------------------- textutil (V3)
_SENTENCE_END = re.compile(r"[.!?…](?=\s|$)")
_PARAGRAPH_SPLIT = re.compile(r"\n[ \t]*\n")
_BINARY_MARKERS = bytes(range(0, 9)) + bytes(range(14, 32))
_WORD_BREAK = re.compile(r"(\w+)[-\u00ad]\n(\w+)")
SERVER_FAILURES = (MemoryError, RecursionError)


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def decode_text(data: bytes, *, where: str = "fuente") -> str:
    """UTF-8 estricto (sin `errors="replace"`), rechazo de binarios y saltos normalizados."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    sample = data[:4096]
    if b"\x00" in sample or any(b in _BINARY_MARKERS for b in sample):
        raise FuenteIlegible(f"{where} contiene bytes de control binarios: no es texto")
    try:
        return normalize_newlines(data.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise FuenteIlegible(f"{where} no es UTF-8 válido: {exc}") from exc


def strip_span(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def split_paragraphs(text: str) -> list[tuple[int, int]]:
    """Párrafos separados por línea en blanco, con offsets absolutos."""
    spans: list[tuple[int, int]] = []
    cursor = 0
    for m in _PARAGRAPH_SPLIT.finditer(text):
        spans.append((cursor, m.start()))
        cursor = m.end()
    spans.append((cursor, len(text)))
    out = []
    for s, e in spans:
        s, e = strip_span(text, s, e)
        if s < e:
            out.append((s, e))
    return out


def split_bounded(text: str, start: int, end: int, max_chars: int) -> list[tuple[int, int]]:
    """Tramos de `text[start:end]` de como mucho `max_chars`; corta en salto, fin de frase o espacio."""
    if max_chars < 1:
        raise ValueError("max_chars >= 1")
    out = []
    cursor = start
    while cursor < end:
        while cursor < end and text[cursor].isspace():
            cursor += 1
        if cursor >= end:
            break
        limit = cursor + max_chars
        if limit >= end:
            corte = end
        else:
            cut = text.rfind("\n", cursor + 1, limit)
            if cut == -1:
                last = None
                for last in _SENTENCE_END.finditer(text, cursor, limit):
                    pass
                if last is not None and last.end() > cursor:
                    cut = last.end()
            if cut == -1:
                cut = max(text.rfind(" ", cursor + 1, limit), text.rfind("\t", cursor + 1, limit))
            corte = cut if cut > cursor else limit
        s, e = strip_span(text, cursor, corte)
        if s < e:
            out.append((s, e))
        cursor = corte
    return out


def _join_word_break(m: "re.Match[str]") -> str:
    antes, despues = m.group(1), m.group(2)
    if not (antes[-1].isalpha() and despues[0].isalpha() and despues[0].islower()):
        return m.group(0)
    return "  " + antes + despues  # misma longitud


def join_wrapped_lines(text: str) -> str:
    """Une las líneas visuales de un PDF en su párrafo. MISMA LONGITUD que la entrada normalizada."""
    text = _WORD_BREAK.sub(_join_word_break, normalize_newlines(text))
    if "\n" not in text:
        return text
    protegidos = {i for m in _PARAGRAPH_SPLIT.finditer(text) for i in range(m.start(), m.end()) if text[i] == "\n"}
    return "".join(" " if c == "\n" and i not in protegidos else c for i, c in enumerate(text))


# ------------------------------------------------------------ documento leído
@dataclass(frozen=True)
class TramoPagina:
    """Tramo `[inicio, fin)` del texto normalizado que procede de una página."""

    inicio: int
    fin: int
    pagina: int | None


@dataclass
class DocumentoLeido:
    """Texto normalizado del documento completo y su procedencia por tramos."""

    texto: str
    source_kind: SourceKind
    mime_type: str
    tramos: list[TramoPagina]
    paginas: int | None = None
    paginas_sin_texto: list[int] = field(default_factory=list)   # pendientes de OCR
    paginas_ilegibles: list[int] = field(default_factory=list)
    #: True si el texto normalizado conserva las posiciones del original (solo texto sin CR).
    posiciones_originales: bool = False


SEPARADOR_PAGINAS = "\n\n"


class ProveedorOcr(Protocol):
    """Interfaz preparada para el OCR local (Tesseract en la V3). No hay implementación instalada."""

    nombre: str
    version: str

    def reconocer(self, imagen_png: bytes, idiomas: list[str]) -> tuple[str, float | None]: ...


def leer_texto(data: bytes, *, nombre: str = "fuente") -> DocumentoLeido:
    texto = decode_text(data, where=nombre)
    if not texto.strip():
        raise FuenteIlegible(f"{nombre} no contiene texto")
    mime = "text/markdown" if nombre.lower().endswith((".md", ".markdown")) else "text/plain"
    return DocumentoLeido(texto=texto, source_kind=SourceKind.text, mime_type=mime,
                          tramos=[TramoPagina(0, len(texto), None)],
                          posiciones_originales=b"\r" not in data and not data.startswith(b"\xef\xbb\xbf"))


def _fallo_de_cifrado(exc: BaseException) -> bool:
    if type(exc).__name__ == "DependencyError":
        return True
    marco = exc.__traceback__
    while marco is not None:
        f = marco.tb_frame.f_code.co_filename.replace("\\", "/")
        if "/pypdf/" in f and ("_encryption" in f or "_crypt_providers" in f):
            return True
        marco = marco.tb_next
    return False


def _abrir_pdf(data: bytes, nombre: str) -> Any:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise FuenteIlegible(f"pypdf no disponible: {exc}", codigo="dependencia_ausente") from exc
    if not data.startswith(b"%PDF-"):
        raise FuenteIlegible(f"{nombre} no empieza por %PDF-: no es un PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and int(reader.decrypt("")) == 0:
            raise FuenteIlegible(f"{nombre} pide contraseña de apertura", codigo="contrasena_requerida")
        _ = len(reader.pages)
    except FuenteIlegible:
        raise
    except SERVER_FAILURES:
        raise
    except Exception as exc:  # pypdf lanza varios tipos propios
        if _fallo_de_cifrado(exc):
            raise FuenteIlegible(f"{nombre} usa un cifrado no soportado: {type(exc).__name__}",
                                 codigo="cifrado_no_soportado") from exc
        raise FuenteIlegible(f"{nombre} no se puede abrir como PDF: {type(exc).__name__}") from exc
    return reader


def leer_pdf(data: bytes, *, nombre: str = "fuente.pdf", min_caracteres: int = 16) -> DocumentoLeido:
    """PDF con capa de texto, página a página. Páginas unidas por línea en blanco."""
    reader = _abrir_pdf(data, nombre)
    partes: list[str] = []
    tramos: list[TramoPagina] = []
    sin_texto: list[int] = []
    ilegibles: list[int] = []
    cursor = 0
    paginas = list(reader.pages)
    for n, page in enumerate(paginas, start=1):
        try:
            crudo = page.extract_text() or ""
        except SERVER_FAILURES:
            raise
        except Exception:  # noqa: BLE001 - la página, no el documento
            ilegibles.append(n)
            continue
        texto = join_wrapped_lines(crudo)
        s, e = strip_span(texto, 0, len(texto))
        texto = texto[s:e]
        if sum(1 for c in texto if not c.isspace()) < min_caracteres:
            sin_texto.append(n)
            continue
        if partes:
            partes.append(SEPARADOR_PAGINAS)
            cursor += len(SEPARADOR_PAGINAS)
        partes.append(texto)
        tramos.append(TramoPagina(cursor, cursor + len(texto), n))
        cursor += len(texto)
    if len(ilegibles) == len(paginas):
        raise FuenteIlegible(f"{nombre}: ninguna de sus {len(paginas)} páginas se puede leer")
    return DocumentoLeido(texto="".join(partes), source_kind=SourceKind.pdf_text, mime_type="application/pdf",
                          tramos=tramos, paginas=len(paginas), paginas_sin_texto=sin_texto,
                          paginas_ilegibles=ilegibles)


def leer_fuente(data: bytes, *, nombre: str) -> DocumentoLeido:
    """Elige el lector por extensión y firma. Otros formatos: no soportados (se declara)."""
    bajo = nombre.lower()
    if data.startswith(b"%PDF-") or bajo.endswith(".pdf"):
        return leer_pdf(data, nombre=nombre)
    if bajo.endswith((".txt", ".text", ".md", ".markdown", ".note")):
        return leer_texto(data, nombre=nombre)
    raise FuenteIlegible(f"{nombre}: formato no soportado todavía", codigo="formato_no_soportado")
