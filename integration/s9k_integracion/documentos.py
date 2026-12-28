"""Lectura de fuentes: texto, PDF con texto, PDF escaneado o mixto e imágenes con texto (OCR).

Copiado y adaptado de `legacy/v3/data-engine/app/knowledge_v3/multimodal/`@v3-archivada:

- `textutil.py`: `normalize_newlines`, `decode_text` (UTF-8 estricto, rechazo de
  binarios), `strip_span`, `split_paragraphs`, `split_bounded` y
  `join_wrapped_lines` (une las líneas visuales de un PDF SIN cambiar la longitud);
- `adapters/pdf.py`: `_open_reader` (cifrado con contraseña vacía,
  `PASSWORD_REQUIRED`, cifrado no soportado frente a PDF dañado) y la extracción
  página a página en la que una página rota no tumba el documento.

Ronda 3 (OCR, orden del propietario del 20-12-2026): cada página se clasifica
(`paginas_pdf.clasificar_pagina`: texto, escaneada o mixta) y las escaneadas y
las regiones de imagen de las mixtas se leen con Tesseract (`ocr.py`). El texto
OCR entra en el MISMO texto normalizado del documento, con un tramo por línea
que conserva página, caja (bbox) y confianza; en una página mixta el texto
nativo se conserva y el OCR solo añade lo que no está ya (`ocr_nuevo`). Sin
Tesseract instalado, las páginas que lo necesitan se declaran pendientes
(`paginas_sin_texto`), nunca como procesadas. No hay interpretación visual.
"""
from __future__ import annotations

import io
import re
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator

from s9k_contrato.fuente import SourceKind

from .errores import DependenciaSistemaAusente, FuenteIlegible

# ------------------------------------------------------------- textutil (V3)
_SENTENCE_END = re.compile(r"[.!?…](?=\s|$)")
_PARAGRAPH_SPLIT = re.compile(r"\n[ \t]*\n")
_BINARY_MARKERS = bytes(range(0, 9)) + bytes(range(14, 32))
#: Palabra, guion y salto, y la palabra siguiente. Anclada al INICIO de palabra (`(?<!\w)`): mismo resultado y
#: tiempo lineal; sin el ancla, una línea larga sin guion se reintentaba desde cada letra (cuadrática).
_WORD_BREAK = re.compile(r"(?<!\w)(\w+)[-\u00ad]\n(\w+)")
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
    """Tramo `[inicio, fin)` del texto normalizado que procede de una página.

    Un tramo OCR (`ocr=True`) es una línea leída por Tesseract: lleva su caja
    normalizada sobre la página, su confianza y una clave local de región
    (`p<página>-l<n>`) con la que el fragmentador deriva el `region_id`.
    """

    inicio: int
    fin: int
    pagina: int | None
    ocr: bool = False
    region: str | None = None
    caja: Any = None            # paginas_pdf.Caja
    confianza: float | None = None
    #: Texto OCR de una página de confianza baja (`calidad_ocr` = revisión humana): se conserva, pero es dudoso.
    dudoso: bool = False


@dataclass
class DocumentoLeido:
    """Texto normalizado del documento completo y su procedencia por tramos."""

    texto: str
    source_kind: SourceKind
    mime_type: str
    tramos: list[TramoPagina]
    paginas: int | None = None
    #: Sin texto: leídas por OCR sin texto (diagnóstico en `informe_paginas`) o pendientes si no hubo OCR.
    paginas_sin_texto: list[int] = field(default_factory=list)
    paginas_ilegibles: list[int] = field(default_factory=list)
    #: True si el texto normalizado conserva las posiciones del original (solo texto sin CR).
    posiciones_originales: bool = False
    #: Motor OCR usado (`MotorOcr.descripcion`) o None si no hubo OCR.
    ocr: dict | None = None
    #: Por página: tipo (texto/escaneada/mixta), motivo, diagnóstico OCR, segundos, confianza...
    informe_paginas: dict[int, dict] = field(default_factory=dict)
    #: Páginas cuyo OCR falló (diagnóstico) o no se llegó a hacer (OCR_FUERA_DE_PLAZO).
    paginas_ocr_fallidas: dict[int, str] = field(default_factory=dict)
    #: Por página, TODO el texto retirado como cabecera o pie (nada se pierde: aquí y en el informe).
    cabeceras_pies: dict[int, list[str]] = field(default_factory=dict)
    #: Versión del extractor de orden de lectura (`orden-lectura-v2`: v1 + titulillos con folio y títulos en su párrafo) si el texto se ordenó por cajas
    #: (PDF con `pdftotext`, OCR, imágenes); None si es el orden del fichero (texto) o del flujo de pypdf.
    extractor: str | None = None
    #: Páginas cuyo texto OCR se conserva pero es dudoso (`calidad_ocr` pide revisión humana). Sus tramos llevan
    #: `dudoso` y el fragmentador no mezcla ese texto con el fiable.
    paginas_confianza_baja: list[int] = field(default_factory=list)
    #: Avisos por página que no impiden leerla, con la forma de las incidencias del trabajo (`code`,
    #: `message_es`, `pagina`): texto OCR dudoso, casillas que no se pudieron buscar.
    avisos_paginas: list[dict] = field(default_factory=list)
    #: Lo que cambió el texto respecto de la lectura sin análisis de formularios (p. ej. `formularios-v1`): entra
    #: en la versión de fragmentación, y con ella en el id de cada fragmento. Vacío = el texto de siempre.
    versiones_texto: list[str] = field(default_factory=list)


#: Versión del texto cuando el análisis de formularios lo cambió (casillas dibujadas escritas o etiqueta y valor
#: unidos). Solo esos documentos cambian de versión; el resto conserva sus ids.
VERSION_TEXTO_FORMULARIOS = "formularios-v1"
#: Versión del texto cuando la lectura aparte de recuadros lo pudo cambiar (algún recuadro leído y escrito, o una
#: tira que no se pudo leer por error o por tiempo): otros ids, con la huella del texto.
VERSION_TEXTO_RECUADROS = "recuadros-v1"


def _depende_del_reloj(f: dict) -> bool:
    """La página se leyó con algo cortado por el reloj (búsqueda de casillas o relectura): otra pasada, con otra
    carga de la máquina, puede dar otro texto."""
    r = f.get("relectura") or {}
    return (f.get("casillas_no_buscadas") == "plazo_agotado" or r.get("omitida") == "tope_de_tiempo_total"
            or f.get("diagnostico") in ("OCR_TIEMPO_AGOTADO", "OCR_FUERA_DE_PLAZO")
            or r.get("diagnostico_relectura") == "OCR_TIEMPO_AGOTADO" or bool(f.get("recuadros_sin_tiempo")))


def _tiras_fallidas(r: Any) -> int:
    """Tiras de recuadros que no se pudieron leer (error de Tesseract o sin tiempo): el texto pudo ser otro."""
    return sum(1 for t in getattr(r, "recuadros_tiras", None) or [] if t.get("motivo") in ("error", "tiempo_agotado"))


def _etiqueta_pegada(r: Any) -> int:
    """Tiras leídas que no entraron porque la palabra de encima no se separa de su etiqueta (`etiqueta_pegada`): su
    contenido falta del texto."""
    return sum(1 for t in getattr(r, "recuadros_tiras", None) or [] if t.get("motivo") == "etiqueta_pegada")


def _versiones_texto(informe: dict[int, dict], texto: str) -> list[str]:
    """`formularios-v1` si los formularios cambiaron el texto. Y la huella del texto (`huella-…`) cuando intervienen
    formularios o algo dependió del reloj: el mismo id no puede llevar dos textos. Un documento sin formularios que
    no relee, o que termina su relectura, conserva sus ids. `eleccion-v2` (`ocr.ELECCION_RELECTURA`) si en alguna
    zona el veto de la relectura cambió la elección (`vetada`): su texto es otro que con la elección anterior; los
    demás documentos conservan sus ids."""
    import hashlib

    from .ocr import ELECCION_RELECTURA

    cambio = any(f.get("casillas") or f.get("uniones_etiqueta_valor") for f in informe.values())
    recuadros = any(f.get("recuadros_leidos") or f.get("recuadros_tiras_fallidas") for f in informe.values())
    reloj = any(_depende_del_reloj(f) for f in informe.values())
    out = ([VERSION_TEXTO_FORMULARIOS] if cambio else []) + ([VERSION_TEXTO_RECUADROS] if recuadros else [])
    if any(z.get("vetada") for f in informe.values() for z in (f.get("relectura") or {}).get("zonas") or ()):
        out.append(ELECCION_RELECTURA)
    if cambio or recuadros or reloj:
        out.append("huella-" + hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16])
    return out


#: Sufijo del extractor cuando alguna tabla se escribió por celdas (cambia el texto: otra versión de fragmentos
#: solo para esos documentos).
EXTRACTOR_TABLAS = "+tablas-v1"
# Se queda en v1 aunque la rejilla haya cambiado (fila partida, paso normal, primera celda): nada se ha ingerido
# aún con esta versión. Desde la primera ingesta, todo cambio del texto por celdas la sube.


#: Por qué se vio un recuadro y no se escribió como casilla (aviso visible).
MOTIVO_DESCARTE = {"rellena": "estar relleno entero (viñeta o icono)",
                   "peine": "ser recuadros de dígitos o letras pegados",
                   "tope": "superar el tope de casillas por imagen (quedan más sin mirar)",
                   "no_confirmada": "no confirmarse a la resolución real (puede ser una casilla de trazo fino)",
                   "falta_recuadro": "faltar en su fila de opciones (cruzado o tachado por la marca: el grupo no se da "
                                     "por contestado)",
                   "relleno_en_su_renglon": "un relleno (viñeta, o la opción elegida rellena) lejos en el renglón de "
                                            "otras casillas: revisar si ese grupo está contestado"}
#: Por qué una casilla dibujada quedó sin decidir (regla de `casillas_detalle`, aviso visible).
MOTIVO_DUDOSA = {"glifo_contradice": "un glifo leído en el recuadro que contradice su tinta",
                 "contornos_contradicen": "contornos del mismo recuadro con estados distintos",
                 "palabra_toca": "una palabra que toca el recuadro",
                 "lectura_ambigua": "una lectura que puede ser un dígito",
                 "tinta_intermedia": "tinta a medias",
                 "sin_etiqueta": "no tener etiqueta propia (recuadro suelto, icono o contorno fantasma)",
                 "tinta_sin_forma": "tinta sin forma de marca (un dígito, una letra o un dibujo)",
                 "pagina_dudosa": "estar en una lectura dudosa (no se afirma un estado sobre ella)",
                 "letra_leida": "una letra o una cifra leída dentro (no un aspa)",
                 "letra_dudosa": "una letra leída dentro sin confianza, en un aspa que no es clara",
                 "letra_sin_comprobar": "no poder leer lo que hay dentro (error o sin tiempo)",
                 "fila_sin_recuadro": "faltar otro recuadro de su fila de opciones (el grupo no se da por contestado)",
                 "cruzado_sin_tinta": "cruzarla un trazo sin tinta dentro (una marca que solo toca una esquina)",
                 "grupo_con_rellena": "estar en fila o columna con un recuadro relleno (la opción elegida rellena "
                                      "o con un aspa gruesa no se escribe: el grupo no se da por contestado)",
                 "grupo_dudoso": "estar en fila o columna con una casilla con tinta que quedó dudosa (el grupo no "
                                 "se da por contestado)"}


def _marcar_dudosas(tramos: list[TramoPagina], informe: dict[int, dict]) -> tuple[list[TramoPagina], list[int], list[dict]]:
    """Páginas con texto OCR cuya calidad pide revisión humana: sus tramos OCR quedan `dudoso` y cada página da un
    aviso visible. El texto no se descarta ni se da por bueno en silencio. También avisa de las casillas que no se
    pudieron buscar en una imagen suelta."""
    def decision(f: dict) -> str | None:
        return (f.get("calidad_ocr") or {}).get("decision")

    def revision_inicial(f: dict) -> bool:
        # Una página que pedía revisión humana la sigue pidiendo aunque su relectura gane: releer no la da por buena.
        return ((f.get("relectura") or {}).get("calidad_inicial") or {}).get("decision") == "revision_humana"
    from .estructura import RELEER_SI_MEDIA_MENOR

    def baja(f: dict) -> bool:
        # La lectura ELEGIDA sigue por debajo del umbral de releer, a cualquier resolución (a 400 ppp ya no se pide
        # «releer», pero tampoco se da por buena).
        media = (f.get("calidad_ocr") or {}).get("confianza_media")
        return media is not None and media < RELEER_SI_MEDIA_MENOR
    con_texto = {t.pagina for t in tramos if t.ocr}
    revision = sorted(n for n, f in informe.items() if (decision(f) == "revision_humana" or revision_inicial(f))
                      and f.get("lineas_ocr", 1) and n in con_texto)
    # «Releer» que se queda en «releer» (la relectura no mejora, se omite o no se hace) o una lectura elegida que sigue
    # por debajo del umbral: tampoco se da por buena.
    releer = sorted(n for n, f in informe.items() if (decision(f) == "releer_mayor_resolucion" or baja(f))
                    and f.get("lineas_ocr", 1) and n in con_texto and n not in revision)
    dudosas = sorted(revision + releer)
    avisos = []
    for n in revision:
        f = informe[n]
        c = f["calidad_ocr"]
        ini = (f.get("relectura") or {}).get("calidad_inicial") or {}
        # Si la pedía la primera lectura y la relectura ganó, el motivo es el de la primera (la final no tiene).
        motivo = c.get("motivo") if c.get("decision") == "revision_humana" else \
            f"{ini.get('motivo')} en la primera lectura (media {ini.get('confianza_media')}); releída"
        f["texto_dudoso"] = True
        avisos.append({"code": "pagina_confianza_baja", "pagina": n,
                       "message_es": f"página {n}: texto OCR dudoso (confianza media {c.get('confianza_media')}, "
                                     f"{motivo}); se conserva para revisión humana"})
    for n in releer:
        f = informe[n]
        rel = f.get("relectura") or {}
        gano = any(z.get("elegida") == "relectura" for z in rel.get("zonas") or [])
        por_que = (f"relectura omitida ({rel['omitida']})" if rel.get("omitida")
                   else f"relectura fallida ({rel['diagnostico_relectura']})" if rel.get("diagnostico_relectura")
                   else f"la relectura a {rel['dpi_relectura']} ppp mejoró pero no llega a {RELEER_SI_MEDIA_MENOR}"
                   if gano and rel.get("dpi_relectura")
                   else "la relectura no mejoró" if rel.get("dpi_relectura")
                   else f"leída a {f.get('dpi')} ppp sin relectura" if f.get("dpi") else "sin relectura")
        f["texto_dudoso"] = True
        avisos.append({"code": "pagina_releer_sin_mejora", "pagina": n,
                       "message_es": f"página {n}: confianza baja (media {f['calidad_ocr'].get('confianza_media')}) "
                                     f"y {por_que}; se conserva para revisión humana"})
    for n, f in sorted(informe.items()):
        if f.get("recuadros_sin_leer"):
            avisos.append({"code": "recuadros_sin_leer", "pagina": n,
                           "message_es": f"página {n}: {f['recuadros_sin_leer']} recuadros con contenido (dígitos, "
                                         "letras o marcas) que el OCR no leyó; ese contenido falta del texto: "
                                         "revisar a mano"})
        if f.get("recuadros_sin_tiempo"):
            avisos.append({"code": "recuadros_sin_tiempo", "pagina": n,
                           "message_es": f"página {n}: se acabó el tiempo para leer aparte los recuadros y comprobar "
                                         "las marcas; lo que quedó sin leer falta del texto y la lectura es "
                                         "provisional: revisar a mano"})
        if f.get("recuadros_no_buscados"):
            avisos.append({"code": "recuadros_no_buscados", "pagina": n,
                           "message_es": f"página {n}: no se buscaron recuadros con contenido "
                                         f"({f['recuadros_no_buscados']}); puede faltar contenido: revisar a mano"})
        if f.get("recuadros_etiqueta_pegada"):
            avisos.append({"code": "recuadros_etiqueta_pegada", "pagina": n,
                           "message_es": f"página {n}: {f['recuadros_etiqueta_pegada']} lecturas de recuadros no "
                                         "entran: el OCR las leyó pegadas a su etiqueta y no se pueden separar; ese "
                                         "contenido falta del texto: revisar a mano"})
        if f.get("recuadros_sin_su_linea"):
            avisos.append({"code": "recuadros_sin_su_linea", "pagina": n,
                           "message_es": f"página {n}: {f['recuadros_sin_su_linea']} lecturas de recuadros quedan "
                                         "sueltas en el texto: la línea de su etiqueta no se leyó con confianza; "
                                         "revisar a mano a qué etiqueta pertenecen"})
        motivo = f.get("casillas_no_buscadas")
        if motivo and motivo != "resolucion_supuesta":
            avisos.append({"code": "casillas_no_buscadas", "pagina": n,
                           "message_es": f"página {n}: no se pudieron buscar casillas dibujadas ({motivo})"})
        if f.get("casillas_dudosas"):
            reglas: dict[str, int] = {}
            for d in f.get("casillas_detalle") or []:
                if d.get("marcada") is None:
                    reglas[d.get("regla") or "?"] = reglas.get(d.get("regla") or "?", 0) + 1
            motivos = "".join(f", {v} por {MOTIVO_DUDOSA.get(k, k)}" for k, v in sorted(reglas.items()))
            motivos += "".join(f", {v} por {MOTIVO_DESCARTE.get(k, k)}"
                               for k, v in sorted((f.get("casillas_descartadas") or {}).items()))
            avisos.append({"code": "casillas_dudosas", "pagina": n,
                           "message_es": f"página {n}: {f['casillas_dudosas']} casillas dibujadas sin decidir si están "
                                         f"marcadas (no se escriben{motivos}); revisar a mano"})
    marcar = set(dudosas)
    tramos = [replace(t, dudoso=True) if t.ocr and t.pagina in marcar else t for t in tramos]
    return tramos, dudosas, avisos


SEPARADOR_PAGINAS = "\n\n"
#: Versión del orden de lectura por cajas (`orden_lectura`). Cambia si cambia el texto que produce.
EXTRACTOR_ORDEN = "orden-lectura-v3"     # v3: cabeceras solo con repetición demostrada y folio coherente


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


AUTO = "auto"


def exigir_pdftotext(configurado: str | None = None) -> str:
    """Ruta de `pdftotext` (poppler-utils), dependencia de instalación (`integration/requisitos-sistema.txt`).

    Sin él no se lee ningún PDF: el texto de pypdf cambiaría el orden y los espacios del texto (y con ellos los
    anclajes), así que no hay respaldo silencioso."""
    ruta = configurado or shutil.which("pdftotext")
    if not ruta:
        raise DependenciaSistemaAusente(
            "falta pdftotext (paquete poppler-utils; ver integration/requisitos-sistema.txt): instálalo. "
            "Sin él no se lee ningún PDF; no se sustituye por el texto de pypdf")
    return ruta


def _motor(ocr: Any) -> Any:
    """`"auto"`: Tesseract si está instalado (si no, None y las páginas quedan pendientes)."""
    if ocr == AUTO:
        from .ocr import MotorOcr

        return MotorOcr.si_disponible()
    return ocr


@contextmanager
def _como_fichero(fuente: bytes | Path, sufijo: str) -> Iterator[Path]:
    """Las herramientas locales leen un fichero: si llegan bytes, se escriben UNA vez en un temporal."""
    if isinstance(fuente, (str, Path)):
        yield Path(fuente)
        return
    with tempfile.TemporaryDirectory(prefix="s9k-doc-") as carpeta:
        ruta = Path(carpeta) / f"fuente{sufijo}"
        ruta.write_bytes(fuente)
        yield ruta


def _hash_fichero(ruta: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for bloque in iter(lambda: f.read(1 << 20), b""):
            h.update(bloque)
    return h.hexdigest()


class _Ensamblador:
    """Construye el texto normalizado del documento por segmentos, con sus tramos."""

    def __init__(self) -> None:
        self.partes: list[str] = []
        self.tramos: list[TramoPagina] = []
        self.cursor = 0

    def _separar(self) -> None:
        if self.partes:
            self.partes.append(SEPARADOR_PAGINAS)
            self.cursor += len(SEPARADOR_PAGINAS)

    def nativo(self, texto: str, pagina: int | None) -> None:
        self._separar()
        self.partes.append(texto)
        self.tramos.append(TramoPagina(self.cursor, self.cursor + len(texto), pagina))
        self.cursor += len(texto)

    def lineas(self, orden: Any, pagina: int, ocr: bool) -> None:
        """Líneas ya ordenadas (`orden_lectura.PaginaOrdenada`): un tramo por línea con su caja.

        Párrafos por línea en blanco; líneas del mismo párrafo por salto (que
        `join_wrapped_lines` une sin cambiar la longitud). Una línea OCR lleva además su
        confianza y una clave de región (`p<página>-l<n>`).
        """
        if not orden.lineas:
            return
        partes: list[str] = []
        posiciones: list[tuple[int, int, Any]] = []
        cursor = 0
        previo_par = None
        # Tablas por celdas (`orden_lectura`): separador propio (celdas en la misma línea, una fila por párrafo).
        separadores = list(getattr(orden, "separadores", None) or []) or [None] * len(orden.lineas)
        for e, par, propio in zip(orden.lineas, orden.parrafos, separadores):
            if partes:
                sep = propio if propio is not None else ("\n" if par == previo_par else "\n\n")
                partes.append(sep)
                cursor += len(sep)
            posiciones.append((cursor, cursor + len(e.texto), e))
            partes.append(e.texto)
            cursor += len(e.texto)
            previo_par = par
        texto = join_wrapped_lines("".join(partes))
        self._separar()
        base = self.cursor
        previo = 0
        for i, (a, b, e) in enumerate(posiciones):
            if a > previo:
                self.tramos.append(TramoPagina(base + previo, base + a, pagina, ocr=ocr))
            self.tramos.append(TramoPagina(base + a, base + b, pagina, ocr=ocr,
                                           region=f"p{pagina}-l{i}" if ocr else None, caja=e.caja,
                                           # una línea solo de casillas (0 palabras) no tiene confianza OCR
                                           confianza=(getattr(e.dato, "confianza", None)
                                                      if getattr(e.dato, "palabras", 1) else None) if ocr else None))
            previo = b
        self.partes.append(texto)
        self.cursor += len(texto)

    @property
    def texto(self) -> str:
        return "".join(self.partes)


def _abrir_pdf_ruta(ruta: Path, nombre: str) -> Any:
    with open(ruta, "rb") as f:
        if f.read(5) != b"%PDF-":
            raise FuenteIlegible(f"{nombre} no empieza por %PDF-: no es un PDF")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise FuenteIlegible(f"pypdf no disponible: {exc}", codigo="dependencia_ausente") from exc
    try:
        reader = PdfReader(str(ruta))  # perezoso: las páginas se leen del fichero al pedirlas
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


def _tamano_visible(page: Any) -> tuple[float, float]:
    caja = page.cropbox
    w, h = abs(float(caja.width)), abs(float(caja.height))
    return (h, w) if (int(getattr(page, "rotation", 0) or 0) % 180) == 90 else (w, h)


def leer_pdf(data: bytes | Path, *, nombre: str = "fuente.pdf", min_caracteres: int = 16,
             ocr: Any = AUTO, orden_por_columnas: bool = True,
             quitar_cabeceras_pies: bool = True, relectura: Any = AUTO) -> DocumentoLeido:
    """PDF página a página: texto nativo, OCR de las escaneadas y de las regiones de imagen de las mixtas.

    `ocr`: `"auto"` (Tesseract si está instalado), un `MotorOcr` o `None` (sin
    OCR: lo que lo necesitaría queda en `paginas_sin_texto`). Acepta bytes o la
    ruta del fichero (no se carga entero en memoria).

    `relectura`: `"auto"` (topes por defecto de `ocr.TopesRelectura`), unos topes o `None` (sin relectura). Solo
    se releen las páginas o zonas de mala calidad; el informe de la página dice qué se intentó y qué se eligió.

    Ronda 4 (orden de lectura): con `pdftotext` disponible, el texto nativo se toma por
    LÍNEAS con caja (`lineas_pdf`) y nativo y OCR se ordenan con el mismo algoritmo por
    columnas (`orden_lectura`); las cabeceras y pies repetidos y los números de página
    salen del flujo (se cuentan en `informe_paginas`). `pdftotext` es obligatorio
    (`exigir_pdftotext`): sin él, error claro. Una página que `pdftotext` no pudo leer conserva
    el texto de pypdf y lo dice en su informe (`texto_nativo`).
    """
    from . import orden_lectura as ol
    from . import paginas_pdf as pp
    from .lineas_pdf import lineas_nativas
    from .estructura import calidad_ocr, casillas_y_campos, lineas_de_formulario

    motor = _motor(ocr)
    with _como_fichero(data, ".pdf") as ruta:
        reader = _abrir_pdf_ruta(ruta, nombre)
        paginas = len(reader.pages)
        nativos: dict[int, str] = {}
        clasif: dict[int, Any] = {}
        tamanos: dict[int, tuple[float, float]] = {}
        ilegibles: list[int] = []
        for n in range(1, paginas + 1):
            try:
                page = reader.pages[n - 1]
                crudo = page.extract_text() or ""
                tamanos[n] = _tamano_visible(page)
            except SERVER_FAILURES:
                raise
            except Exception:  # noqa: BLE001 - la página, no el documento
                ilegibles.append(n)
                continue
            texto = join_wrapped_lines(crudo)
            s, e = strip_span(texto, 0, len(texto))
            nativos[n] = texto[s:e]
            clasif[n] = pp.clasificar_pagina(pp.medir_pagina(page, n, nativos[n]))
        pdftotext = exigir_pdftotext(getattr(motor, "pdftotext", None))
        con_cajas = lineas_nativas(pdftotext, ruta, paginas) if orden_por_columnas else {}
        leidas: dict[int, Any] = {}
        relecturas: dict[int, dict] = {}
        if motor is not None:
            from .ocr import Reanudacion, TrabajoPagina, leer_paginas_pdf

            trabajos = [TrabajoPagina(n, c.regiones, *tamanos[n],
                                      confianza_minima=motor.config.confianza_minima_linea
                                      if c.tipo == pp.TipoPagina.escaneada
                                      else max(motor.config.confianza_minima_linea,
                                               motor.config.confianza_minima_region))
                        for n, c in clasif.items() if c.tipo != pp.TipoPagina.texto]
            rean = (Reanudacion(motor.config.dir_reanudacion, _hash_fichero(ruta), motor.config.clave(motor.version))
                    if motor.config.dir_reanudacion and trabajos else None)
            leidas = leer_paginas_pdf(motor, ruta, trabajos, reanudacion=rean)
            if relectura is not None and trabajos:
                from .ocr import TopesRelectura, releer_mayor_resolucion

                leidas, relecturas = releer_mayor_resolucion(
                    motor, ruta, trabajos, leidas, TopesRelectura() if relectura == AUTO else relectura,
                    reanudacion=rean)
        # Pasada 1: por página, las líneas nativas (con caja) y las OCR que se conservan.
        sin_texto: list[int] = []
        fallidas: dict[int, str] = {}
        informe: dict[int, dict] = {}
        plan: dict[int, tuple[Any, list[Any]]] = {}   # página -> (nativo: texto | [Elemento], [Elemento OCR])
        for n in range(1, paginas + 1):
            if n in ilegibles:
                informe[n] = {"tipo": "ilegible"}
                continue
            c, nativo = clasif[n], nativos[n]
            nativo_util = sum(1 for ch in nativo if not ch.isspace())
            fila: dict[str, Any] = {"tipo": c.tipo.value, "motivo": c.motivo, "caracteres_nativos": nativo_util,
                                    "regiones_ocr": len(c.regiones), "fondos_ignorados": c.fondos_ignorados,
                                    "regiones_sin_leer": c.regiones_sin_leer}
            informe[n] = fila
            nat: Any = None
            if c.tipo == pp.TipoPagina.texto or nativo_util >= (1 if n in leidas else min_caracteres):
                if nativo:
                    cajas_n = con_cajas.get(n)
                    if orden_por_columnas and n not in con_cajas:
                        fila["texto_nativo"] = "pypdf: pdftotext no pudo leer esta página"
                    nat = [ol.Elemento(caja, texto) for texto, caja in cajas_n] if cajas_n else nativo
            try:      # valores de formulario (AcroForm): no están en el texto de la página
                campos = lineas_de_formulario(reader.pages[n - 1])
            except Exception as exc:  # noqa: BLE001 - un formulario mal formado no tumba la página
                campos, fila["campos_formulario_error"] = [], type(exc).__name__
            if campos:
                fila["campos_formulario"] = len(campos)
                elementos = [ol.Elemento(caja, texto) for texto, caja in campos]
                if isinstance(nat, list) or not nat:
                    nat = [*(nat or []), *elementos]
                else:                 # sin cajas nativas: al final de la página, en el orden del PDF
                    nat = nat + "\n" + "\n".join(t for t, _ in campos)
            ocr_lineas: list[Any] = []
            plan[n] = (nat, ocr_lineas)
            if c.tipo == pp.TipoPagina.texto:
                continue
            r = leidas.get(n)
            if r is None:  # sin motor OCR
                if c.tipo == pp.TipoPagina.escaneada and nativo_util < min_caracteres:
                    sin_texto.append(n)
                fila["ocr"] = "pendiente_sin_motor"
                continue
            fila.update({"diagnostico": r.diagnostico, "segundos": r.segundos, "dpi": r.dpi,
                         "confianza_media": r.confianza_media, "palabras": r.palabras,
                         "lineas_descartadas": r.lineas_descartadas, "reanudada": r.reanudada,
                         "casillas": getattr(r, "casillas", 0), "casillas_dudosas": getattr(r, "casillas_dudosas", 0),
                         "uniones_etiqueta_valor": getattr(r, "uniones_etiqueta_valor", 0)})
            if getattr(r, "casillas_no_buscadas", None):
                fila["casillas_no_buscadas"] = r.casillas_no_buscadas
            if getattr(r, "casillas_descartadas", None):
                fila["casillas_descartadas"] = dict(r.casillas_descartadas)
            if getattr(r, "casillas_detalle", None):
                fila["casillas_detalle"] = list(r.casillas_detalle)
            if getattr(r, "recuadros_sin_leer", None) is not None:
                fila["recuadros_sin_leer"] = r.recuadros_sin_leer
                fila["segundos_recuadros"] = getattr(r, "segundos_recuadros", 0.0)
            if getattr(r, "recuadros_leidos", None) is not None:
                fila["recuadros_leidos"] = r.recuadros_leidos
                fila["segundos_lectura_recuadros"] = getattr(r, "segundos_lectura_recuadros", 0.0)
            if getattr(r, "recuadros_tiras", None):
                fila["recuadros_tiras"] = list(r.recuadros_tiras)
            if getattr(r, "recuadros_sin_su_linea", 0):
                fila["recuadros_sin_su_linea"] = r.recuadros_sin_su_linea
            if _tiras_fallidas(r):
                fila["recuadros_tiras_fallidas"] = _tiras_fallidas(r)
            if _etiqueta_pegada(r):
                fila["recuadros_etiqueta_pegada"] = _etiqueta_pegada(r)
            if getattr(r, "recuadros_sin_tiempo", False):
                fila["recuadros_sin_tiempo"] = True
            if getattr(r, "recuadros_no_buscados", None):
                fila["recuadros_no_buscados"] = r.recuadros_no_buscados
            if r.diagnostico is None:
                fila["calidad_ocr"] = calidad_ocr(r.lineas, r.dpi, r.lineas_descartadas)
            if n in relecturas:
                fila["relectura"] = relecturas[n]
            if r.diagnostico not in (None, "OCR_NO_TEXT_DETECTED"):
                fallidas[n] = r.diagnostico
                if nativo_util < min_caracteres:
                    sin_texto.append(n)
                continue
            lineas = r.lineas
            if nativo_util:
                cajas = [e.caja for e in nat] if isinstance(nat, list) else motor.cajas_nativas(ruta, n)
                filtrado = pp.ocr_nuevo(lineas, nativo, cajas)
                lineas = filtrado.conservadas
                fila["lineas_repetidas_con_nativo"] = filtrado.repetidas
            lineas, campos_ocr = casillas_y_campos(lineas, n)     # formulario escaneado
            if campos_ocr:
                fila["campos_ocr"] = campos_ocr
            fila["lineas_ocr"] = len(lineas)
            ocr_lineas += [ol.Elemento(x.caja, x.texto, x) for x in lineas]
            if not lineas and nativo_util == 0:
                sin_texto.append(n)
        # Pasada 2: cabeceras/pies repetidos en el documento y orden de lectura por columnas.
        por_pagina = [[*(nat if isinstance(nat, list) else []), *oc] for nat, oc in plan.values()]
        repetidas = (ol.firmas_repetidas(por_pagina, list(plan)) if (orden_por_columnas and quitar_cabeceras_pies)
                     else frozenset())
        retirado: dict[int, list[str]] = {}
        ens = _Ensamblador()
        por_celdas = 0
        for n, (nat, oc) in plan.items():
            fila = informe[n]
            if isinstance(nat, list):
                o = ol.ordenar_pagina(nat, repetidas, quitar_cabeceras_pies, pagina=n)
                retirado.setdefault(n, []).extend(e.texto for e in o.cabeceras_pies)
                por_celdas += o.tablas_por_celdas
                fila.update({"columnas": o.columnas_max, "tablas": o.tablas, "tablas_por_celdas": o.tablas_por_celdas,
                             "cabeceras_pies": len(o.cabeceras_pies),
                             "cabeceras_pies_texto": [e.texto for e in o.cabeceras_pies],
                             "titulos": [e.texto for e in o.titulos][:8]})
                ens.lineas(o, n, ocr=False)
            elif nat:
                ens.nativo(nat, n)
            if oc:
                if orden_por_columnas:
                    o = ol.ordenar_pagina(oc, repetidas, quitar_cabeceras_pies, pagina=n)
                    retirado.setdefault(n, []).extend(e.texto for e in o.cabeceras_pies)
                    por_celdas += o.tablas_por_celdas
                    fila.update({"columnas_ocr": o.columnas_max, "tablas_ocr": o.tablas,
                                 "tablas_por_celdas_ocr": o.tablas_por_celdas,
                                 "cabeceras_pies_ocr": len(o.cabeceras_pies),
                                 "cabeceras_pies_texto_ocr": [e.texto for e in o.cabeceras_pies],
                                 "titulos_ocr": [e.texto for e in o.titulos][:8]})
                else:
                    o = ol.PaginaOrdenada(lineas=list(oc), parrafos=[x.dato.parrafo for x in oc])
                ens.lineas(o, n, ocr=True)
    if ilegibles and len(ilegibles) == paginas:
        raise FuenteIlegible(f"{nombre}: ninguna de sus {paginas} páginas se puede leer")
    hay_ocr = any(t.ocr for t in ens.tramos)
    hay_nativo = any(not t.ocr for t in ens.tramos)
    tramos, dudosas, avisos = _marcar_dudosas(ens.tramos, informe)
    extractor = None
    if orden_por_columnas and (con_cajas or hay_ocr):
        extractor = EXTRACTOR_ORDEN + (EXTRACTOR_TABLAS if por_celdas else "")
    return DocumentoLeido(texto=ens.texto, source_kind=SourceKind.pdf_text if hay_nativo or not hay_ocr else SourceKind.ocr,
                          mime_type="application/pdf", tramos=tramos, paginas=paginas,
                          paginas_sin_texto=sorted(set(sin_texto)), paginas_ilegibles=ilegibles,
                          ocr=motor.descripcion if motor is not None and leidas else None,
                          informe_paginas=informe, paginas_ocr_fallidas=fallidas,
                          cabeceras_pies={k: v for k, v in retirado.items() if v},
                          extractor=extractor, paginas_confianza_baja=dudosas, avisos_paginas=avisos,
                          versiones_texto=_versiones_texto(informe, ens.texto))


MIME_IMAGEN = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tif": "image/tiff",
               ".tiff": "image/tiff", ".bmp": "image/bmp", ".webp": "image/webp", ".pnm": "image/x-portable-anymap"}


#: Tope de píxeles de una imagen (lado × lado). Una «bomba» de descompresión no llega al OCR.
MAX_PIXELES_IMAGEN = 80_000_000


def dimensiones_imagen(cab: bytes) -> tuple[int, int] | None:
    """(ancho, alto) leídos de la cabecera (PNG, JPEG con o sin relleno, TIFF, BMP, GIF, WebP, PNM) sin decodificar la
    imagen; None si no se sabe."""
    import struct
    if cab[:8] == b"\x89PNG\r\n\x1a\n" and len(cab) >= 24:
        return struct.unpack(">II", cab[16:24])
    if cab[:6] in (b"GIF87a", b"GIF89a") and len(cab) >= 10:
        return struct.unpack("<HH", cab[6:10])
    if cab[:2] == b"BM" and len(cab) >= 26:
        w, h = struct.unpack("<ii", cab[18:26])
        return abs(w), abs(h)
    if cab[:2] == b"\xff\xd8":
        i = 2
        while i + 1 < len(cab):
            if cab[i] != 0xFF:
                return None
            marca = cab[i + 1]
            if marca == 0xFF:                      # bytes de relleno 0xFF entre segmentos
                i += 1
                continue
            if marca == 0x01 or 0xD0 <= marca <= 0xD8:   # marcas sin longitud
                i += 2
                continue
            if i + 4 > len(cab):
                return None
            largo = struct.unpack(">H", cab[i + 2:i + 4])[0]
            if 0xC0 <= marca <= 0xCF and marca not in (0xC4, 0xC8, 0xCC):
                if i + 9 > len(cab):
                    return None
                h, w = struct.unpack(">HH", cab[i + 5:i + 9])
                return w, h
            i += 2 + largo
        return None
    if cab[:4] == b"RIFF" and cab[8:12] == b"WEBP" and len(cab) >= 16:
        trozo = cab[12:16]                         # cada variante, con su propia longitud mínima
        if trozo == b"VP8 " and len(cab) >= 30:
            w, h = struct.unpack("<HH", cab[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if trozo == b"VP8L" and len(cab) >= 25 and cab[20] == 0x2F:
            bits = struct.unpack("<I", cab[21:25])[0]
            return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
        if trozo == b"VP8X" and len(cab) >= 30:
            return 1 + int.from_bytes(cab[24:27], "little"), 1 + int.from_bytes(cab[27:30], "little")
        return None
    if len(cab) >= 2 and cab[:1] == b"P" and cab[1:2] in b"123456":
        campos, i = [], 2                          # PNM: números ASCII separados por blancos, con comentarios «#»
        while len(campos) < 2 and i < len(cab):
            c = cab[i:i + 1]
            if c == b"#":
                while i < len(cab) and cab[i:i + 1] not in (b"\n", b"\r"):
                    i += 1
            elif c.isdigit():
                j = i
                while j < len(cab) and cab[j:j + 1].isdigit():
                    j += 1
                campos.append(int(cab[i:j]))
                i = j
            elif c.isspace():
                i += 1
            else:
                return None
        return (campos[0], campos[1]) if len(campos) == 2 else None
    if cab[:4] in (b"II*\x00", b"MM\x00*") and len(cab) >= 8:
        e = "<" if cab[:2] == b"II" else ">"
        ifd = struct.unpack(e + "I", cab[4:8])[0]
        if ifd + 2 > len(cab):
            return None
        n = struct.unpack(e + "H", cab[ifd:ifd + 2])[0]
        dims = {}
        for k in range(n):
            o = ifd + 2 + 12 * k
            if o + 12 > len(cab):
                break
            tag, tipo = struct.unpack(e + "HH", cab[o:o + 4])
            if tag in (256, 257):
                dims[tag] = struct.unpack(e + ("H" if tipo == 3 else "I"), cab[o + 8:o + (10 if tipo == 3 else 12)])[0]
        return (dims[256], dims[257]) if len(dims) == 2 else None
    return None


def leer_imagen(data: bytes | Path, *, nombre: str, ocr: Any = AUTO) -> DocumentoLeido:
    """Imagen con texto: OCR con cajas por línea. Sin Tesseract: error declarado (no «sin texto»)."""
    from . import orden_lectura as ol

    motor = _motor(ocr)
    sufijo = Path(nombre).suffix.lower()
    if motor is None:
        raise FuenteIlegible(f"{nombre}: imagen sin motor OCR instalado", codigo="ocr_no_disponible")
    if isinstance(data, (bytes, bytearray)):
        cab = bytes(data[:1 << 16])
    else:
        with Path(data).open("rb") as f:
            cab = f.read(1 << 16)
    dims = dimensiones_imagen(cab)
    if dims is None and len(cab) == 1 << 16:
        # Cabecera más larga que lo leído (metadatos EXIF o ICC antes del tamaño): se mira el fichero entero.
        completo = bytes(data) if isinstance(data, (bytes, bytearray)) else Path(data).read_bytes()
        dims = dimensiones_imagen(completo)
    if dims is None:                      # sin tamaño conocido no se pasa a ciegas al OCR
        raise FuenteIlegible(f"{nombre}: no se puede saber el tamaño de la imagen", codigo="imagen_sin_dimensiones")
    if dims[0] * dims[1] > MAX_PIXELES_IMAGEN:
        raise FuenteIlegible(f"{nombre}: imagen de {dims[0]}×{dims[1]} píxeles, por encima del tope "
                             f"({MAX_PIXELES_IMAGEN})", codigo="imagen_demasiado_grande")
    with _como_fichero(data, sufijo or ".img") as ruta:
        leidas = motor.leer_imagen(ruta)
    ens = _Ensamblador()
    informe: dict[int, dict] = {}
    fallidas: dict[int, str] = {}
    from .estructura import calidad_ocr, casillas_y_campos

    por_celdas = 0
    for r in leidas:
        lineas_r, campos_ocr = casillas_y_campos(r.lineas, r.pagina)     # formulario escaneado
        informe[r.pagina] = {"tipo": "imagen", "diagnostico": r.diagnostico, "segundos": r.segundos,
                             "confianza_media": r.confianza_media, "palabras": r.palabras,
                             "lineas_descartadas": r.lineas_descartadas, "ancho_px": r.ancho_px, "alto_px": r.alto_px,
                             "psm": r.psm, "lineas_ocr": len(lineas_r), "casillas": getattr(r, "casillas", 0),
                             "casillas_dudosas": getattr(r, "casillas_dudosas", 0),
                             "uniones_etiqueta_valor": getattr(r, "uniones_etiqueta_valor", 0)}
        if getattr(r, "casillas_no_buscadas", None):
            informe[r.pagina]["casillas_no_buscadas"] = r.casillas_no_buscadas
        if getattr(r, "casillas_descartadas", None):
            informe[r.pagina]["casillas_descartadas"] = dict(r.casillas_descartadas)
        if getattr(r, "casillas_detalle", None):
            informe[r.pagina]["casillas_detalle"] = list(r.casillas_detalle)
        if getattr(r, "recuadros_sin_leer", None) is not None:
            informe[r.pagina]["recuadros_sin_leer"] = r.recuadros_sin_leer
        if getattr(r, "recuadros_leidos", None) is not None:
            informe[r.pagina]["recuadros_leidos"] = r.recuadros_leidos
        if getattr(r, "recuadros_sin_su_linea", 0):
            informe[r.pagina]["recuadros_sin_su_linea"] = r.recuadros_sin_su_linea
        if _tiras_fallidas(r):
            informe[r.pagina]["recuadros_tiras_fallidas"] = _tiras_fallidas(r)
        if _etiqueta_pegada(r):
            informe[r.pagina]["recuadros_etiqueta_pegada"] = _etiqueta_pegada(r)
        if getattr(r, "recuadros_sin_tiempo", False):
            informe[r.pagina]["recuadros_sin_tiempo"] = True
        if getattr(r, "recuadros_no_buscados", None):
            informe[r.pagina]["recuadros_no_buscados"] = r.recuadros_no_buscados
        if r.diagnostico is None:
            informe[r.pagina]["calidad_ocr"] = calidad_ocr(r.lineas, r.dpi, r.lineas_descartadas)
        if campos_ocr:
            informe[r.pagina]["campos_ocr"] = campos_ocr
        if r.diagnostico not in (None, "OCR_NO_TEXT_DETECTED"):
            fallidas[r.pagina] = r.diagnostico
        o = ol.ordenar_pagina([ol.Elemento(x.caja, x.texto, x) for x in lineas_r], quitar_cabeceras_pies=False)
        por_celdas += o.tablas_por_celdas
        informe[r.pagina].update({"columnas_ocr": o.columnas_max, "tablas_ocr": o.tablas,
                                  "tablas_por_celdas_ocr": o.tablas_por_celdas})
        ens.lineas(o, r.pagina, ocr=True)
    if fallidas and len(fallidas) == len(leidas):
        raise FuenteIlegible(f"{nombre}: el OCR falló ({sorted(set(fallidas.values()))})", codigo="ocr_fallido")
    tramos, dudosas, avisos = _marcar_dudosas(ens.tramos, informe)
    return DocumentoLeido(texto=ens.texto, source_kind=SourceKind.ocr, mime_type=MIME_IMAGEN.get(sufijo, "image/unknown"),
                          tramos=tramos, paginas=len(leidas),
                          paginas_sin_texto=[r.pagina for r in leidas if not r.lineas and r.pagina not in fallidas],
                          ocr=motor.descripcion, informe_paginas=informe, paginas_ocr_fallidas=fallidas,
                          extractor=EXTRACTOR_ORDEN + (EXTRACTOR_TABLAS if por_celdas else ""),
                          paginas_confianza_baja=dudosas, avisos_paginas=avisos,
                          versiones_texto=_versiones_texto(informe, ens.texto))


def leer_fuente(data: bytes | Path, *, nombre: str, ocr: Any = AUTO, relectura: Any = AUTO) -> DocumentoLeido:
    """Elige el lector por extensión y firma. Otros formatos: no soportados (se declara)."""
    bajo = nombre.lower()
    if isinstance(data, Path):
        with open(data, "rb") as f:
            cabecera = f.read(8)
    else:
        cabecera = data[:8]
    if cabecera.startswith(b"%PDF-") or bajo.endswith(".pdf"):
        return leer_pdf(data, nombre=nombre, ocr=ocr, relectura=relectura)
    if bajo.endswith(tuple(MIME_IMAGEN)):
        return leer_imagen(data, nombre=nombre, ocr=ocr)
    if bajo.endswith((".txt", ".text", ".md", ".markdown", ".note")):
        return leer_texto(data if isinstance(data, bytes) else data.read_bytes(), nombre=nombre)
    raise FuenteIlegible(f"{nombre}: formato no soportado todavía", codigo="formato_no_soportado")
