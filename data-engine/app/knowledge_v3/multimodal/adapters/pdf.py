# -*- coding: utf-8 -*-
"""Adaptador PDF con texto nativo (pypdf), pagina a pagina.

Implementa la primera rama del flujo del dosier 7.5: **si el texto nativo es
suficiente, no se aplica OCR**. Una pagina con texto nativo produce episodios
`TEXT` con `page` y evidencia `EMBEDDED_TEXT`; una pagina sin texto extraible
produce un episodio `IMAGE` marcado `NO_NATIVE_TEXT` +
`UNPROCESSED_PENDING_PROVIDER`, con bbox de pagina completa y **cero
fragmentos**.

Ese episodio pendiente es el punto de enganche del subsistema de proveedores:
la pagina queda direccionable, ordenada y trazada, y cuando OCR/HTR se ejecute
de verdad producira sus propios episodios sobre el mismo asset. Lo que NO hace
este adaptador es fingir que la pagina se proceso: `score = 0.0`, sin texto y
sin evidencia.

LINEAS VISUALES (P2). pypdf termina cada linea VISUAL con un salto, y el
extractor trata el salto como fin de frase. El texto de cada pagina pasa por
`textutil.join_wrapped_lines` antes de segmentarse: los saltos sueltos se
vuelven espacios y los cortes de palabra con guion se unen, sin cambiar la
longitud del texto.

UNA PAGINA ROTA NO TIRA EL LIBRO (P2). Si pypdf no puede leer una pagina, esa
pagina sale como episodio `IMAGE` sin texto, marcado `PAGE_UNREADABLE`, y se
declara en `pdf_pages_unreadable`; el resto del documento sigue. Lo unico que no
se traga es el fallo del SERVIDOR (`MemoryError`, `RecursionError`): eso no es
un defecto de la pagina y se deja subir.

Dependencias: `pypdf` y, para los PDF cifrados con AES, `cryptography`; las
dos pineadas en `data-engine/requirements.lock`.

PAGINAS ESCANEADAS -> OCR LOCAL (F-3)
-------------------------------------
Si se le inyectan un proveedor OCR (`ocr_provider`, Tesseract en el producto)
y un rasterizador (`rasterizer`, `pdftoppm`), cada pagina SIN texto nativo se
dibuja como imagen y se lee con el carril `OCR_TEXT`: sale un episodio
`OCR_TEXT` con su `page` y fragmentos con `bbox` medido por el proveedor,
exactamente los mismos que produce una imagen (`visual._episode_from_result`).
La politica de proveedores es la de la via visual
(`visual.exigir_proveedor_permitido`), ANTES y DESPUES de invocar.

Una pagina que el OCR tampoco lee sigue siendo un episodio pendiente
`NO_NATIVE_TEXT`, con el diagnostico del OCR en `ocr_diagnostic`, y se sigue
declarando en `pdf_pages_pending_recognition`. Lo que NO se mezcla:

* una pagina que el OCR leyo y no tiene texto (`OCR_NO_TEXT_DETECTED`) es
  «sin texto»;
* una pagina que no se pudo dibujar o leer (`OCR_PAGINA_NO_RASTERIZABLE`,
  `OCR_FALLIDO`, `OCR_TIEMPO_AGOTADO`, `OCR_IMAGEN_DEMASIADO_GRANDE`) es un
  FALLO, y va aparte en `pdf_pages_ocr_failed` con su diagnostico;
* una pagina que pasa del tope de paginas OCR (`max_ocr_pages`) no se lee y
  va en `pdf_pages_ocr_over_limit`.

QUE PAGINAS PASAN POR OCR (`motivo_de_ocr`): las que no tienen texto nativo
y las que solo tienen un texto RESIDUAL (un pie «Escaneado con CamScanner»)
sobre una IMAGEN que tapa al menos la mitad de la pagina. Las paginas con texto
nativo de verdad NO pasan por OCR. El coste esta acotado: el PDF se escribe una
vez y se dibuja por rangos (`rasterizer.SesionDeRasterizado`), y el numero de
paginas leidas con OCR tiene tope. Sin proveedor o sin rasterizador el
adaptador hace lo de antes (y declara las paginas de imagen que no ha podido
leer en `pdf_pages_image_without_ocr`).
"""
from __future__ import annotations

import difflib
import io
import subprocess
from dataclasses import dataclass, replace
from typing import Any, Optional

from .. import errors
from ...ocr_config import DEFECTO_MAX_PAGINAS as DEFECTO_MAX_PAGINAS_OCR
from ..base import (
    AdapterOutput,
    EpisodeDraft,
    IngestOptions,
    SourceAdapter,
    SourceInput,
    provider_step,
)
from ..quality import NO_NATIVE_TEXT, PAGE_UNREADABLE, pending_quality, quality
from ..textutil import join_wrapped_lines
from .text import episodes_from_text
from .visual import (
    MODE_OCR,
    STEP_VISION,
    VisualRegion,
    VisualRequest,
    VisualResult,
    _episode_from_result,
    exigir_proveedor_permitido,
    proveedor_de_traza,
)

#: Diagnosticos de pagina que significan «se leyo y no hay texto». Todo lo
#: demas es un FALLO de la lectura y se declara aparte.
OCR_SIN_TEXTO = "OCR_NO_TEXT_DETECTED"
DIAGNOSTICOS_SIN_TEXTO = frozenset({OCR_SIN_TEXTO, "NO_CONTENT_DETECTED"})
#: Pagina que necesitaba OCR y no se leyo por el tope de paginas.
OCR_FUERA_DE_TOPE = "OCR_FUERA_DE_TOPE"

#: Caracteres no blancos minimos para considerar que una pagina tiene texto
#: nativo aprovechable. Por debajo, la pagina se enruta a OCR en vez de dar por
#: buena una linea suelta de cabecera como si fuera el contenido de la pagina.
MIN_NATIVE_CHARS = 16

#: bbox de pagina completa para las paginas pendientes de reconocimiento.
FULL_PAGE_BBOX = {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}

#: Fallos del SERVIDOR, no del documento. Nunca se convierten en «pagina rota»
#: ni en «PDF ilegible»: quien los recibe tiene que poder decir que lo que
#: falto fue memoria o pila, no que el fichero este mal.
SERVER_FAILURES = (MemoryError, RecursionError)


def _open_reader(data: bytes, where: str) -> Any:
    """`PdfReader` abierto y, si esta cifrado, descifrado con contrasena vacia.

    pypdf ya prueba la contrasena vacia al abrir. Si el documento pide una
    contrasena DE APERTURA de verdad, eso no es un PDF danado: se dice con su
    propio codigo (`PASSWORD_REQUIRED`).
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - dependencia declarada
        raise errors.NormalizationError(
            errors.UNSUPPORTED_SOURCE_KIND, f"pypdf no disponible: {exc}"
        ) from exc

    if not data.startswith(b"%PDF-"):
        raise errors.NormalizationError(
            errors.CORRUPT_SOURCE, f"{where} no empieza por %PDF-: no es un PDF"
        )
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and int(reader.decrypt("")) == 0:
            raise errors.NormalizationError(
                errors.PASSWORD_REQUIRED,
                f"{where} esta cifrado y pide una contrasena de apertura",
            )
        _ = len(reader.pages)  # fuerza la lectura del arbol de paginas aqui
    except errors.NormalizationError:
        raise
    except SERVER_FAILURES:
        raise
    except Exception as exc:  # pypdf lanza varios tipos propios
        if _fallo_de_cifrado(exc):
            # Cifrado por CERTIFICADO, DRM o un algoritmo que pypdf no
            # implementa: el fichero puede estar perfecto. Decir «danado»
            # seria falso y mandaria a reexportar algo que no se puede abrir.
            raise errors.NormalizationError(
                errors.ENCRYPTION_UNSUPPORTED,
                f"{where} usa un cifrado que no se puede abrir: {type(exc).__name__}",
            ) from exc
        raise errors.NormalizationError(
            errors.CORRUPT_SOURCE, f"{where} no se puede abrir como PDF: {exc}"
        ) from exc
    return reader


def _fallo_de_cifrado(exc: BaseException) -> bool:
    """¿El fallo al abrir viene del CIFRADO y no de un fichero danado?

    Se decide por DONDE nace la excepcion, no por su texto: si alguno de los
    marcos de la traza esta en los modulos de cifrado de pypdf
    (`_encryption`, `_crypt_providers`) --que es donde pypdf rechaza un
    `/Filter` distinto de `/Standard` o una revision que no implementa--, o si
    es la `DependencyError` de pypdf (falta la biblioteca criptografica).
    """
    if type(exc).__name__ == "DependencyError":
        return True
    marco = exc.__traceback__
    while marco is not None:
        fichero = marco.tb_frame.f_code.co_filename.replace("\\", "/")
        if "/pypdf/" in fichero and ("_encryption" in fichero or "_crypt_providers" in fichero):
            return True
        marco = marco.tb_next
    return False


def _text_outside_pages(reader: Any) -> bool:
    """¿Hay texto en ANOTACIONES o en CAMPOS DE FORMULARIO?

    Solo se pregunta cuando ninguna pagina tiene texto propio, para que el
    mensaje sea exacto: un PDF cuyo unico texto son notas o campos rellenados
    no es «un escaneado». Ese texto no se ingiere (no es el contenido de la
    pagina y no tiene posicion en ella), pero se nombra.
    """
    try:
        for campo in (reader.get_fields() or {}).values():
            valor = campo.get("/V") if hasattr(campo, "get") else None
            if isinstance(valor, str) and valor.strip():
                return True
        for pagina in reader.pages:
            anotaciones = pagina.get("/Annots")
            if anotaciones is None:
                continue
            for anotacion in anotaciones.get_object():
                contenido = anotacion.get_object().get("/Contents")
                if isinstance(contenido, str) and contenido.strip():
                    return True
    except SERVER_FAILURES:
        raise
    except Exception:  # noqa: BLE001 - sin poder mirarlo, no se afirma que lo haya
        return False
    return False


#: F-3. Una pagina cuyo texto nativo es RESIDUAL --un pie «Escaneado con
#: CamScanner», un numero de pagina-- y cuyo contenido es una IMAGEN grande es
#: un escaneo, y se lee con OCR. Criterio por cobertura de imagen: al menos
#: esta fraccion del area de la pagina tapada por imagenes...
COBERTURA_MINIMA_DE_IMAGEN = 0.5
#: ...y como mucho estos caracteres no blancos de texto nativo (una pagina de
#: libro tiene miles; un pie, decenas).
TEXTO_RESIDUAL_MAX = 200
#: Operaciones del flujo de contenido que se miran para medir la cobertura.
#: Una pagina normal tiene cientos; el tope acota el coste de una patologica.
MAX_OPERACIONES_DE_CONTENIDO = 20000

#: Por que una pagina necesita OCR.
SIN_TEXTO_NATIVO = "NO_NATIVE_TEXT"
IMAGEN_DOMINANTE = "IMAGE_DOMINANT"
#: Pagina ILUSTRADA: imagen grande y texto nativo corto FUERA de los bordes (un
#: pie de lamina, un rotulo, un parrafo). Su texto nativo es contenido de
#: verdad: se lee tal cual, NO pasa por el OCR, no cuenta para el tope de
#: paginas OCR y no genera ninguna carencia. Solo una pagina cuyo texto nativo
#: cabe ENTERO en una franja de pie o de cabecera («Escaneado con
#: CamScanner», un numero de pagina) es un escaneo (`IMAGEN_DOMINANTE`).
IMAGEN_ILUSTRADA = "IMAGE_ILLUSTRATED"
#: Fraccion del alto de la pagina que cuenta como franja de pie o de cabecera.
FRANJA_DE_BORDE = 0.12
#: Una pagina CASI ENTERA imagen (al menos esta cobertura)...
COBERTURA_DE_ESCANEO = 0.9
#: ...con tan poco texto nativo (caracteres no blancos) es un escaneo aunque
#: el texto este en el centro: un sello, una marca de agua o un rotulo de
#: archivo no convierten un escaneo en lamina. Pasa por el OCR y su texto
#: nativo se conserva (`solo_lo_nuevo`).
TEXTO_DE_SELLO_MAX = 30
#: Similitud (difflib, [0,1]) a partir de la cual una LINEA del OCR es la
#: misma linea que una del texto nativo, con alguna errata del OCR.
SIMILITUD_DE_LINEA_REPETIDA = 0.85
#: Profundidad maxima de Form XObjects anidados que se recorre al medir la
#: cobertura de imagen (un escaneo envuelto en un Form; un Form que se
#: referencia a si mismo no puede colgar la medida).
PROFUNDIDAD_MAXIMA_DE_FORMS = 8
#: El OCR de una pagina escaneada con pie nativo no ha leido NADA que no
#: estuviera ya en el texto nativo: se leyo, y no hay nada que anadir.
OCR_SOLO_LO_NATIVO = "OCR_ONLY_NATIVE_TEXT"


def _producto(m: list[float], ctm: list[float]) -> list[float]:
    a1, b1, c1, d1, e1, f1 = m
    a2, b2, c2, d2, e2, f2 = ctm
    return [a1 * a2 + b1 * c2, a1 * b2 + b1 * d2,
            c1 * a2 + d1 * c2, c1 * b2 + d1 * d2,
            e1 * a2 + f1 * c2 + e2, e1 * b2 + f1 * d2 + f2]


def cobertura_de_imagen(page: Any) -> float:
    """Fraccion [0,1] del area de la pagina tapada por IMAGENES.

    Se recorre el flujo de contenido siguiendo la matriz de transformacion
    (`q`/`Q`/`cm`): una imagen (`Do` de un XObject `/Image`, o imagen en linea)
    ocupa el cuadrado unidad transformado, de area |a*d - b*c|. Es la
    alternativa equivalente a extraer las imagenes embebidas: dice CUANTO de la
    pagina es imagen y DONDE (la pagina se rasteriza entera y el OCR mide las
    cajas en coordenadas de PAGINA, que es lo que la evidencia necesita).
    Un `Do` de un Form XObject se RECORRE (con su `/Matrix` y sus recursos),
    hasta `PROFUNDIDAD_MAXIMA_DE_FORMS` niveles: un escaneo envuelto en un Form
    es tan imagen como uno dibujado directamente.
    Cualquier fallo al mirarla es 0.0: sin poder medirla no se afirma nada.
    """
    try:
        caja = page.mediabox
        area = abs(float(caja.width) * float(caja.height))
        if area <= 0:
            return 0.0
        contenido = page.get_contents()
        if contenido is None:
            return 0.0
        operaciones = [0]
        tapado = _area_de_imagen(contenido.operations, _xobjetos_de(page.get("/Resources")),
                                 [1.0, 0.0, 0.0, 1.0, 0.0, 0.0], 0, getattr(page, "pdf", None),
                                 operaciones)
        return max(0.0, min(1.0, tapado / area))
    except SERVER_FAILURES:
        raise
    except Exception:  # noqa: BLE001 - sin poder medirla no se afirma nada
        return 0.0


def _xobjetos_de(recursos: Any) -> Any:
    recursos = recursos.get_object() if recursos is not None else {}
    xobjetos = recursos.get("/XObject") if hasattr(recursos, "get") else None
    return xobjetos.get_object() if xobjetos is not None else {}


def _area_de_imagen(operations: Any, xobjetos: Any, ctm: list[float], profundidad: int,
                    pdf: Any, operaciones: list[int]) -> float:
    """Area (en unidades de pagina) tapada por imagenes en un flujo de contenido."""
    pila: list[list[float]] = []
    tapado = 0.0
    for operandos, operador in operations:
        operaciones[0] += 1
        if operaciones[0] > MAX_OPERACIONES_DE_CONTENIDO:
            break
        if operador == b"q":
            pila.append(list(ctm))
        elif operador == b"Q":
            ctm = pila.pop() if pila else [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        elif operador == b"cm" and len(operandos) == 6:
            ctm = _producto([float(x) for x in operandos], ctm)
        elif operador == b"INLINE IMAGE":
            tapado += abs(ctm[0] * ctm[3] - ctm[1] * ctm[2])
        elif operador == b"Do":
            nombre = operandos[0] if operandos else None
            objeto = xobjetos.get(nombre) if nombre is not None else None
            objeto = objeto.get_object() if objeto is not None else None
            if objeto is None:
                continue
            subtipo = objeto.get("/Subtype")
            if subtipo == "/Image":
                tapado += abs(ctm[0] * ctm[3] - ctm[1] * ctm[2])
            elif subtipo == "/Form" and profundidad < PROFUNDIDAD_MAXIMA_DE_FORMS:
                tapado += _area_de_forma(objeto, xobjetos, ctm, profundidad, pdf, operaciones)
    return tapado


def _area_de_forma(forma: Any, xobjetos_del_padre: Any, ctm: list[float], profundidad: int,
                   pdf: Any, operaciones: list[int]) -> float:
    """Un Form XObject: su `/Matrix` sobre la CTM y su flujo, un nivel mas abajo."""
    from pypdf.generic import ContentStream

    matriz = forma.get("/Matrix")
    matriz = ([float(x) for x in matriz] if matriz is not None and len(matriz) == 6
              else [1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
    recursos = forma.get("/Resources")
    xobjetos = _xobjetos_de(recursos) if recursos is not None else xobjetos_del_padre
    flujo = ContentStream(forma, pdf)
    return _area_de_imagen(flujo.operations, xobjetos, _producto(matriz, ctm),
                           profundidad + 1, pdf, operaciones)


def texto_solo_en_los_bordes(page: Any, franja: float = FRANJA_DE_BORDE) -> bool:
    """¿TODO el texto nativo visible cae en una franja de pie o de cabecera?

    Es la diferencia entre un escaneo con pie («Escaneado con CamScanner»,
    numero de pagina) y una lamina ilustrada con su rotulo o su parrafo: la
    posicion de cada trozo de texto: el origen de la matriz de texto por la CTM
    completa, relativo a la `MediaBox` y GIRADO por el `/Rotate` de la pagina
    (un escaneo apaisado guardado en vertical con `/Rotate 90` tiene el pie en
    el borde DERECHO del espacio de usuario, que es el de abajo en pantalla).
    Si no se puede situar el texto, se trata como escaneo: la cobertura ya dijo
    que la pagina es casi toda imagen, y pasarla por el OCR no pierde el texto
    nativo (se conserva igual).
    """
    try:
        caja = page.mediabox
        izquierda, abajo = float(caja.left), float(caja.bottom)
        ancho, alto = float(caja.width), float(caja.height)
        if alto <= 0 or ancho <= 0:
            return True
        # `rotation` resuelve el `/Rotate` heredado del arbol de paginas.
        giro = int(getattr(page, "rotation", 0) or 0) % 360
        alturas: list[float] = []

        def visitante(texto: Any, cm: Any, tm: Any, *_: Any) -> None:
            if isinstance(texto, str) and texto.strip():
                matriz = _producto([float(v) for v in tm[:6]], [float(v) for v in cm[:6]])
                alturas.append(altura_visible((matriz[4] - izquierda) / ancho,
                                              (matriz[5] - abajo) / alto, giro))

        page.extract_text(visitor_text=visitante)
        if not alturas:
            return True
        return all(h <= franja or h >= 1.0 - franja for h in alturas)
    except SERVER_FAILURES:
        raise
    except Exception:  # noqa: BLE001 - sin poder situarlo, se lee con OCR
        return True


def altura_visible(u: float, v: float, giro: int) -> float:
    """Altura [0 abajo, 1 arriba] EN PANTALLA de un punto (u, v) normalizado.

    `/Rotate` gira la pagina en sentido horario al mostrarla: con 90 el borde
    derecho del espacio de usuario queda abajo; con 180, el de arriba; con
    270, el izquierdo.
    """
    if giro == 90:
        return 1.0 - u
    if giro == 180:
        return 1.0 - v
    if giro == 270:
        return u
    return v


def motivo_de_ocr(page: Any, text: str, *, min_chars: int = MIN_NATIVE_CHARS) -> Optional[str]:
    """`None` si el texto nativo vale; si no, que clase de pagina es.

    * `SIN_TEXTO_NATIVO`: escaneada sin texto (OCR);
    * `IMAGEN_DOMINANTE`: escaneada, con un texto nativo que cabe entero en
      una franja de pie o cabecera, o casi toda imagen
      (`COBERTURA_DE_ESCANEO`) con un texto nativo de sello
      (`TEXTO_DE_SELLO_MAX`) este donde este (OCR, y el texto nativo se
      conserva);
    * `IMAGEN_ILUSTRADA`: lamina con texto nativo de verdad (NO pasa por el
      OCR: el texto nativo es el contenido; ver `necesita_ocr`). El informe
      la declara y el panel lo dice con su carencia.

    La MISMA decision en la sonda previa y en el adaptador.
    """
    # El umbral de siempre (`strip`), para que una pagina de texto corto que ya
    # se leia no cambie de camino.
    if len(text.strip()) < min_chars:
        return SIN_TEXTO_NATIVO
    caracteres = len("".join(text.split()))
    if caracteres <= TEXTO_RESIDUAL_MAX:
        cobertura = cobertura_de_imagen(page)
        if cobertura >= COBERTURA_DE_ESCANEO and caracteres <= TEXTO_DE_SELLO_MAX:
            return IMAGEN_DOMINANTE
        if cobertura >= COBERTURA_MINIMA_DE_IMAGEN:
            return IMAGEN_DOMINANTE if texto_solo_en_los_bordes(page) else IMAGEN_ILUSTRADA
    return None


def necesita_ocr(motivo: Optional[str]) -> bool:
    """Solo las paginas ESCANEADAS van al OCR (y cuentan para su tope)."""
    return motivo in (SIN_TEXTO_NATIVO, IMAGEN_DOMINANTE)


def _normalizado(texto: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in texto).split())


def linea_repetida(linea: str, nativas: frozenset[str]) -> bool:
    """¿Esta LINEA del OCR es, ENTERA, una linea del texto nativo?

    Se compara la linea entera (normalizada), nunca una subcadena: la linea
    «con» o «12» del cuerpo de un escaneo NO esta repetida porque el pie diga
    «Escaneado con CamScanner 12». La comparacion tolera las erratas del OCR
    (similitud >= `SIMILITUD_DE_LINEA_REPETIDA`): el pie leido con una letra
    de menos sigue siendo el pie y no se duplica. Una linea vacia no aporta.
    """
    propia = _normalizado(linea)
    if not propia:
        return True
    if propia in nativas:
        return True
    for nativa in nativas:
        mas_larga = max(len(propia), len(nativa))
        if abs(len(propia) - len(nativa)) > mas_larga * (1.0 - SIMILITUD_DE_LINEA_REPETIDA):
            continue
        if (difflib.SequenceMatcher(None, propia, nativa).ratio()
                >= SIMILITUD_DE_LINEA_REPETIDA):
            return True
    return False


def solo_lo_nuevo(result: VisualResult, nativo: str) -> Optional[VisualResult]:
    """El resultado del OCR sin las lineas que YA estan en el texto nativo.

    Una pagina escaneada con pie nativo conserva su texto nativo; el OCR solo
    AÑADE lo que el nativo no tiene (el escaneo). `None` si no queda nada.
    Las lineas que quedan se recolocan (offsets) sin tocar su caja. Que una
    linea este repetida lo decide `linea_repetida` (linea entera, con
    tolerancia a erratas), nunca una subcadena.
    """
    nativas = frozenset(n for n in (_normalizado(linea) for linea in nativo.splitlines()) if n)
    if not nativas:
        return result
    if not result.spans:
        # Sin cajas por linea: se filtra por lineas del texto.
        lineas = [linea for linea in (result.text or "").splitlines()
                  if not linea_repetida(linea, nativas)]
        if not lineas:
            return None
        return replace(result, text="\n".join(lineas))
    quedan = [s for s in result.spans if not linea_repetida(s.text, nativas)]
    if not quedan:
        return None
    if len(quedan) == len(result.spans):
        return result
    trozos: list[str] = []
    spans = []
    cursor = 0
    for span in quedan:
        if trozos:
            trozos.append("\n")
            cursor += 1
        spans.append(replace(span, start=cursor, end=cursor + len(span.text)))
        trozos.append(span.text)
        cursor += len(span.text)
    return replace(result, text="".join(trozos), spans=tuple(spans))


@dataclass(frozen=True)
class NativeTextProbe:
    """Lo que una lectura previa sabe de un PDF antes de procesarlo.

    `first_page` es la primera pagina con texto nativo aprovechable (desde 1)
    o `None`. `unreadable_pages` son las paginas que pypdf no pudo leer HASTA
    esa (si no hay ninguna con texto, todas las ilegibles MIRADAS).
    `text_outside_pages` solo se calcula cuando `first_page` es `None`.
    `probed_pages` es cuantas paginas se miraron: menos que `pages` si la
    sonda llego a su tope sin encontrar texto.
    """

    first_page: Optional[int]
    pages: int
    unreadable_pages: tuple[int, ...] = ()
    text_outside_pages: bool = False
    probed_pages: int = 0


def probe_native_text(
    data: bytes, *, min_chars: int = MIN_NATIVE_CHARS, where: str = "PDF",
    max_pages: Optional[int] = None,
) -> NativeTextProbe:
    """Busca la primera pagina con texto nativo. Se PARA en cuanto la encuentra.

    Existe para que la ingesta pueda decir ANTES de gastar la corrida que un
    PDF no tiene texto: sin esto, un PDF escaneado recorria la cadena entera y
    terminaba «bien» con cero menciones. Con un PDF normal mira una o dos
    paginas. Sin texto en ninguna, mira como mucho `max_pages` (F-3: un PDF
    de miles de paginas escaneadas no se recorre entero antes de empezar).

    Mismo criterio que `PdfAdapter.extract` (`motivo_de_ocr`: umbral de
    caracteres y cobertura de imagen), y la misma tolerancia: una pagina que
    no se puede leer se anota y se sigue. Levanta `NormalizationError` si el
    PDF no se puede abrir (`CORRUPT_SOURCE`, `EMPTY_SOURCE`) o pide
    contrasena (`PASSWORD_REQUIRED`).
    """
    reader = _open_reader(data, where)
    total = len(reader.pages)
    if not total:
        raise errors.NormalizationError(errors.EMPTY_SOURCE, f"{where} no tiene paginas")
    tope = total if max_pages is None else max(1, min(total, int(max_pages)))
    ilegibles: list[int] = []
    for index in range(tope):
        try:
            page = reader.pages[index]
            text = page.extract_text() or ""
        except SERVER_FAILURES:
            raise
        except Exception:  # noqa: BLE001 - la pagina, no el documento
            ilegibles.append(index + 1)
            continue
        if not necesita_ocr(motivo_de_ocr(page, text, min_chars=min_chars)):
            return NativeTextProbe(index + 1, total, tuple(ilegibles), probed_pages=index + 1)
    return NativeTextProbe(None, total, tuple(ilegibles), _text_outside_pages(reader),
                           probed_pages=tope)


def first_page_with_native_text(
    data: bytes, *, min_chars: int = MIN_NATIVE_CHARS, where: str = "PDF"
) -> Optional[int]:
    """Numero (desde 1) de la primera pagina con texto nativo, o `None`."""
    return probe_native_text(data, min_chars=min_chars, where=where).first_page


class PdfAdapter(SourceAdapter):
    """`PDF`: extraccion de texto por pagina; sin texto -> OCR local o pendiente."""

    name = "knowledge_v3.multimodal.adapters.pdf"
    source_kinds = ("PDF",)
    mime_types = ("application/pdf",)
    extensions = (".pdf",)
    is_stub = False

    min_native_chars = MIN_NATIVE_CHARS

    def __init__(self, ocr_provider: Optional[Any] = None,
                 rasterizer: Optional[Any] = None,
                 max_ocr_pages: Optional[int] = None) -> None:
        #: F-3. Los dos o ninguno: sin rasterizador no hay imagen que leer, y
        #: sin proveedor no hay quien la lea.
        self.ocr_provider = ocr_provider
        self.rasterizer = rasterizer
        #: Paginas que se leen con OCR en un documento. Las que pasan del tope
        #: se DECLARAN (`pdf_pages_ocr_over_limit`), no se leen.
        self.max_ocr_pages = int(max_ocr_pages) if max_ocr_pages else DEFECTO_MAX_PAGINAS_OCR

    @property
    def ocr_enabled(self) -> bool:
        return self.ocr_provider is not None and self.rasterizer is not None

    def _paginas_dibujadas(self, data: bytes, paginas: list[int]):
        """`(pagina, png, diagnostico)` por pagina, escribiendo el PDF UNA vez."""
        sesion = getattr(self.rasterizer, "sesion", None)
        if sesion is not None:
            with sesion(data) as abierta:
                yield from abierta.paginas(paginas)
            return
        for pagina in paginas:  # un rasterizador sin sesiones (dobles de prueba)
            try:
                yield pagina, self.rasterizer.rasterize(data, pagina), None
            except SERVER_FAILURES:
                raise
            except Exception:  # noqa: BLE001 - la pagina, no el documento
                yield pagina, None, "OCR_PAGINA_NO_RASTERIZABLE"

    def _ocr_png(
        self, png: bytes, options: IngestOptions, page: int,
        results: list[VisualResult], nativo: str = "",
    ) -> tuple[Optional[EpisodeDraft], str]:
        """PNG de una pagina -> `(episodio OCR_TEXT, "")` o `(None, diagnostico)`.

        Un fallo de ESTA pagina (el OCR falla o no ve texto) devuelve su
        diagnostico y el documento sigue. Los fallos del servidor y la
        violacion de politica suben. Con `nativo` (escaneo con pie), el
        episodio OCR lleva solo lo que el texto nativo NO tiene; si no queda
        nada, `(None, OCR_SOLO_LO_NATIVO)`.
        """
        region = VisualRegion(bbox=dict(FULL_PAGE_BBOX), region_id=f"p{page}", page=page)
        try:
            result = self.ocr_provider.recognize(
                VisualRequest(
                    mode=MODE_OCR,
                    region=region,
                    data=png,
                    mime_type="image/png",
                    language_hint=options.language_hint,
                )
            )
        except SERVER_FAILURES:
            raise
        except subprocess.TimeoutExpired:
            return None, "OCR_TIEMPO_AGOTADO"
        except (subprocess.SubprocessError, OSError):
            return None, "OCR_FALLIDO"
        if result is None:
            return None, "OCR_SIN_RESPUESTA"
        if result.mode != MODE_OCR:
            raise errors.NormalizationError(
                errors.MISSING_PAYLOAD,
                f"el proveedor respondio en modo {result.mode!r} a una peticion OCR",
            )
        # Comprobacion POSTERIOR, como en la via visual: el resultado declara
        # siempre su clase de proveedor.
        exigir_proveedor_permitido(result.provider, options)
        if nativo.strip() and (result.text or "").strip():
            nuevo = solo_lo_nuevo(result, nativo)
            if nuevo is None:
                return None, OCR_SOLO_LO_NATIVO
            result = nuevo
        episode = _episode_from_result(result, region)
        if not episode.text:
            return None, str(result.metadata.get("diagnostic") or OCR_SIN_TEXTO)
        results.append(result)
        return episode, ""

    @staticmethod
    def _ocr_step(results: list[VisualResult]) -> dict:
        first = results[0]
        # La MISMA tabla que la via visual: la traza no puede firmar «local»
        # lo que la puerta N-1 no admitiria como local.
        return provider_step(
            STEP_VISION, proveedor_de_traza(first.provider), first.name, first.version,
            ["text", "bbox", "confidence"], model=first.model,
        )

    def extract(self, source: SourceInput, options: IngestOptions) -> AdapterOutput:
        if self.ocr_enabled:
            # ANTES de abrir nada: la politica se valida y el proveedor se
            # comprueba por su clase declarada, para que una pagina privada no
            # llegue nunca a un proveedor que no puede recibirla.
            options.processing_policy()
            exigir_proveedor_permitido(
                str(getattr(self.ocr_provider, "provider_kind", "") or ""), options
            )
        reader = _open_reader(source.data, source.original_name)
        try:
            pages = list(reader.pages)
        except SERVER_FAILURES:
            raise
        except Exception as exc:  # el arbol de paginas, no una pagina
            raise errors.NormalizationError(
                errors.CORRUPT_SOURCE,
                f"{source.original_name} no se puede abrir como PDF: {exc}",
            ) from exc
        if not pages:
            raise errors.NormalizationError(
                errors.EMPTY_SOURCE, f"{source.original_name} no tiene paginas"
            )

        # Los episodios se guardan POR PAGINA y se ordenan al final: el OCR
        # corre despues de la primera pasada, y el orden del documento no
        # puede depender de eso.
        por_pagina: dict[int, list[EpisodeDraft]] = {}
        nativos: dict[int, str] = {}
        candidatas: list[tuple[int, str]] = []  # (pagina, motivo)
        ilustradas: list[int] = []
        unreadable: list[int] = []
        for index, page in enumerate(pages, start=1):
            try:
                text = page.extract_text() or ""
            except SERVER_FAILURES:
                raise
            except Exception as exc:  # noqa: BLE001 - la pagina, no el documento
                unreadable.append(index)
                por_pagina[index] = [
                    EpisodeDraft(
                        modality="IMAGE",
                        text=None,
                        page=index,
                        bbox={**FULL_PAGE_BBOX, "page": index},
                        quality=quality(0.0, [PAGE_UNREADABLE]),
                        metadata={
                            "pending_reason": PAGE_UNREADABLE,
                            # El TIPO, no el mensaje: el mensaje de pypdf puede
                            # citar bytes del fichero.
                            "error_type": type(exc).__name__,
                        },
                    )
                ]
                continue
            motivo = motivo_de_ocr(page, text, min_chars=self.min_native_chars)
            if not necesita_ocr(motivo):
                # Texto nativo de verdad, tambien el de una lamina ILUSTRADA:
                # se lee tal cual, sin OCR, sin tope y sin carencia.
                por_pagina[index] = episodes_from_text(join_wrapped_lines(text), page=index)
                if motivo == IMAGEN_ILUSTRADA:
                    ilustradas.append(index)
            else:
                nativos[index] = text
                candidatas.append((index, motivo))

        if len(unreadable) == len(pages):
            # NI UNA pagina se pudo leer: eso ya no es «una pagina rota», es un
            # documento que no se puede leer, y se dice como tal.
            raise errors.NormalizationError(
                errors.CORRUPT_SOURCE,
                f"{source.original_name}: ninguna de sus {len(pages)} paginas se puede leer",
            )

        # F-3. OCR de las paginas que lo necesitan, HASTA el tope.
        ocr_results: list[VisualResult] = []
        leidas: dict[int, EpisodeDraft] = {}
        solo_nativo: set[int] = set()
        diagnosticos: dict[int, str] = {}
        fuera_de_tope: list[int] = []
        #: F-2. La pagina DIBUJADA de cada pagina leida con OCR, para recortar
        #: despues la region de cada fragmento (`knowledge_v3.recortes`).
        imagenes: dict[int, bytes] = {}
        if self.ocr_enabled and candidatas:
            a_leer = [pagina for pagina, _ in candidatas][: self.max_ocr_pages]
            fuera_de_tope = [pagina for pagina, _ in candidatas][self.max_ocr_pages:]
            motivos = dict(candidatas)
            for pagina, png, diagnostico in self._paginas_dibujadas(source.data, a_leer):
                if png is None:
                    diagnosticos[pagina] = diagnostico or "OCR_PAGINA_NO_RASTERIZABLE"
                    continue
                nativo = nativos[pagina] if motivos.get(pagina) == IMAGEN_DOMINANTE else ""
                episodio, diagnostico = self._ocr_png(png, options, pagina,
                                                      ocr_results, nativo)
                if episodio is not None:
                    leidas[pagina] = episodio
                    # Una copia REDUCIDA, no el PNG de 3508 px (memoria).
                    from ...recortes import pagina_para_recortes

                    copia = pagina_para_recortes(png)
                    if copia is not None:
                        imagenes[pagina] = copia
                elif diagnostico == OCR_SOLO_LO_NATIVO:
                    solo_nativo.add(pagina)
                else:
                    diagnosticos[pagina] = diagnostico

        with_text = sum(1 for p in por_pagina if p not in unreadable)
        pending: list[int] = []
        failed: dict[str, str] = {}
        image_without_ocr: list[int] = []
        for pagina, motivo in candidatas:
            # El texto nativo de un escaneo con pie SE CONSERVA siempre: el OCR
            # anade lo que el nativo no tiene, no lo sustituye.
            nativo_eps = (
                episodes_from_text(join_wrapped_lines(nativos[pagina]), page=pagina)
                if motivo == IMAGEN_DOMINANTE and nativos[pagina].strip() else [])
            if pagina in leidas or pagina in solo_nativo:
                por_pagina[pagina] = nativo_eps + (
                    [leidas[pagina]] if pagina in leidas else [])
                continue
            diagnostico = diagnosticos.get(pagina)
            if diagnostico is not None and diagnostico not in DIAGNOSTICOS_SIN_TEXTO:
                failed[str(pagina)] = diagnostico
            if motivo == IMAGEN_DOMINANTE:
                # Escaneo con un pie de texto nativo: si el OCR no lo ha leido,
                # al menos se lee lo nativo, y lo que falta se declara.
                with_text += 1
                por_pagina[pagina] = nativo_eps
                if not self.ocr_enabled:
                    image_without_ocr.append(pagina)
                continue
            pending.append(pagina)
            episodio = EpisodeDraft(
                modality="IMAGE",
                text=None,
                page=pagina,
                bbox={**FULL_PAGE_BBOX, "page": pagina},
                quality=pending_quality(NO_NATIVE_TEXT),
                metadata={
                    "pending_reason": "NO_NATIVE_TEXT",
                    "next_adapters": ["OCR_TEXT", "HTR_TEXT", "IMAGE_DESCRIPTION"],
                    "native_characters": len(nativos[pagina].strip()),
                },
            )
            if diagnostico is not None:
                # El OCR SI se intento y no leyo nada: se dice por que, para no
                # confundirla con una pagina que nadie miro.
                episodio.metadata["ocr_diagnostic"] = diagnostico
            elif pagina in fuera_de_tope:
                episodio.metadata["ocr_diagnostic"] = OCR_FUERA_DE_TOPE
            por_pagina[pagina] = [episodio]

        episodes: list[EpisodeDraft] = []
        for pagina in sorted(por_pagina):
            episodes.extend(por_pagina[pagina])

        trace_steps = [self.local_step(["episodes", "text", "page", "evidence_fragments"])]
        report: dict[str, Any] = {
            "pdf_pages": len(pages),
            "pdf_pages_with_native_text": with_text,
            "pdf_pages_pending_recognition": pending,
            "pdf_pages_unreadable": unreadable,
        }
        if self.ocr_enabled:
            # Solo cuando habia OCR: sin el, el informe queda como antes.
            report["pdf_pages_ocr"] = sorted(set(leidas) | solo_nativo)
            if ocr_results:
                trace_steps.insert(0, self._ocr_step(ocr_results))
        # Solo si las hay: un PDF que se leyo entero no gana claves vacias.
        if ilustradas:
            # Laminas con texto nativo de verdad: se leyeron enteras por su
            # texto; no son paginas pendientes ni cuentan para el tope OCR.
            report["pdf_pages_illustrated"] = ilustradas
        if failed:
            report["pdf_pages_ocr_failed"] = failed
        if fuera_de_tope:
            report["pdf_pages_ocr_over_limit"] = fuera_de_tope
        if image_without_ocr:
            report["pdf_pages_image_without_ocr"] = image_without_ocr
        return AdapterOutput(
            source_kind="PDF",
            mime_type="application/pdf",
            episodes=episodes,
            trace_steps=trace_steps,
            report=report,
            page_images=imagenes,
        )
