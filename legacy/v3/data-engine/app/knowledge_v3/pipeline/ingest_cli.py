# -*- coding: utf-8 -*-
"""Ingesta V3 de una fuente REAL de operador, en dry-run.

    export PYTHONPATH=data-engine/app
    python3 -m knowledge_v3.pipeline.ingest_cli <fichero> \
        --perfil examples/ingesta-v3/perfil-operador.json \
        --catalogo examples/ingesta-v3/catalogo-workspace.json \
        --dry-run

QUE ES ESTO Y QUE NO ES
-----------------------
`pipeline.runner` corre la cadena sobre un SPLIT DEL GOLD y la puntua con el
arnes. Es medicion, no operacion: sus fuentes son documentos del dataset y sus
identificadores estan redactados a mano. Este modulo es la otra puerta, la que
faltaba: coge **bytes de un fichero del operador**, los mete por el normalizador
real y publica lo que la cadena produjo.

    fichero -> SourceInput -> SourceCase -> episodios + evidencia
            -> extraccion -> reconciliacion -> resolucion -> motor -> plan

DE DONDE SALE EL MUNDO: DEL GRAFO, NO DE UN FICHERO
---------------------------------------------------
`--catalogo` lee de un JSON que entidades existen. Ese fichero y el grafo real
eran dos afirmaciones independientes sobre el mismo mundo, sin nada que las
contrastara: el fichero decia que `entity:sela-marrec` existe, el grafo estaba
vacio, y el APPLY abortaba con `EXEC_TARGET_MISSING`. La unica salida era
sembrar las entidades a mano por Cypher.

`--desde-grafo` cierra ese hueco: el catalogo se LEE del grafo (solo lectura,
`writer.reads.list_entities`) y cada mencion sale reconciliada como
`LINK_EXISTING` o `CREATE_ENTITY_REQUIRED`.

LAS ALTAS LAS APRUEBA UNA PERSONA
---------------------------------
`LINK_EXISTING` NO es "enlaza, y si no existe creala". Un enlace sin respaldo
en el grafo se DEGRADA a alta pendiente y se para. Las altas se aprueban por
id, una a una (`--revisar --aprobar-alta <id> --revisor <quien>`); no hay
"aprobar todas".

Y AHORA HAY UNA SEGUNDA SUPERFICIE. DECLARADA, NO DESCUBIERTA.
--------------------------------------------------------------
Desde el Corte de altas de entidad, la misma decision se puede tomar desde el
producto (`/panel/operations/altas`), y ALLI la autoridad es el almacen de
revision del visor --la misma base que sostiene las decisiones de propuesta y
los planes sellados--, no este fichero de decisiones.

Las dos NO se hablan, y eso es DEUDA, no diseño:

  * el camino WEB (cola de trabajos -> revision -> sellado -> apply) no lee ni
    escribe `--decisiones`: emite `CREATE_ENTITY` unicamente para lo aprobado
    en el almacen de revision;
  * este camino CLI no lee la tabla del visor, y sigue usando su fichero.

Mientras cada camino consuma SOLO su propia autoridad no hay dos verdades
sobre un mismo plan --un plan lo sella uno de los dos, nunca los dos-- pero sí
hay dos sitios donde mirar quien aprobo que. Unificarlas exige que el motor
pueda leer el almacen del visor, y hoy la dependencia solo va en el otro
sentido (visor -> motor): es un carril aparte, no un apaño dentro de este.

ESCRITURA REAL
--------------
`--dry-run` sigue siendo el defecto. `--apply` existe ahora, y NO relaja nada:
el gate del writer sigue mandando (`S9K_ALLOW_REAL_INGEST=1`,
`S9K_WRITER_WORKSPACE`, `--operador`, hash de plan confirmado por la propia
cadena), la contrasena no viaja por `argv` y sin documento de decisiones
revisado no se escribe. Los tres pasos del operador:

    ...ingest_cli fuente.md --perfil P --desde-grafo --out-dir DIR \
        --neo4j-uri "$S9K_NEO4J_URI" --neo4j-user neo4j \
        --neo4j-password-file /ruta/privada/neo4j.pass

    ...ingest_cli --revisar --decisiones DIR/decisiones.json \
        --revisor pjc --aprobar-alta entity:new:...

    S9K_ALLOW_REAL_INGEST=1 S9K_WRITER_WORKSPACE=ws \
    ...ingest_cli fuente.md --perfil P --apply --operador pjc \
        --decisiones DIR/decisiones.json --neo4j-...

DE DONDE SALE EL MUNDO
----------------------
El extractor determinista no tiene reconocedor de entidades propio: sus
menciones salen del GLOSARIO (alias del perfil + nombres del catalogo) o del
patron `<titulo declarado> <Nombre Propio>` (defecto D-6, `docs/v3/11-e2e.md`).
Por eso el CLI pide un perfil y admite un catalogo, y por eso, cuando el
glosario queda vacio, lo DECLARA (`SIN_GLOSARIO`) en vez de publicar un cero
mudo. Con el extractor semantico activo, `SIN_GLOSARIO` es solo un aviso: el
modelo es la via principal y el glosario, opcional.

El perfil que entra en la cadena es el EFECTIVO
(`generic_ontology.effective_profile`): el perfil del juego unido al nucleo
generico de tipos y relaciones, para que un juego nuevo no tenga que declarar
nada antes de que el motor escriba lo que ya sabe leer.

DETERMINISMO
------------
La cadena no llama al reloj: `--ahora` y `--ingerido-en` son datos. Si no se
dan, el CLI lee el reloj UNA vez, en la frontera, y lo declara en el informe;
dentro de la cadena sigue siendo un dato inyectado.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import dataclasses
import logging
import mimetypes
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from ..contracts.base import sha256_hash
from ..contracts.game_profile import GameProfile
from ..driver_neo4j import (
    ENV_DATABASE,
    ENV_PASSWORD_FILE,
    ENV_URI,
    ENV_USER,
    DriverConfigError,
    build_driver_factory,
    resolve_config,
)
from ..extraction.lexicon import Lexicon, LexiconEntry
from ..multimodal.base import IngestOptions, SourceInput
from ..ocr_config import ENV_IDIOMA, IDIOMA_POR_DEFECTO, ConfiguracionOcr
from ..multimodal.registry import default_registry
from ..generic_ontology import effective_profile
from ..resolution.catalog import CatalogEntity, InMemoryEntityCatalog
from ..resolution.config import DEFAULT_CONFIG as RESOLUTION_DEFAULT
from .config import LOCAL_WITH_OLLAMA, NO_OLLAMA, PipelineConfig
from . import bridge
from .errors import PipelineError
from ..writer import exit_codes
from .ingest_report import ingest_report, to_markdown
from .pipeline import KnowledgePipeline, SourceCase
from . import entity_decisions, graph_catalog, ocr_temporal
from ..engine import promotion as promo
from ..review_paths import default_proposals_dir
from ..writer.apply import ProvenanceBundle
from ..writer.visibility import NIVELES_INICIALES

log = logging.getLogger(__name__)

#: Extension -> `source_kind`, solo para las que este CLI declara soportar de
#: verdad. Lo demas se le deja al registro de adaptadores, que resuelve por
#: MIME y extension y falla con un mensaje claro si no sabe.
KIND_BY_EXTENSION = {
    ".md": "MARKDOWN",
    ".markdown": "MARKDOWN",
    ".txt": "TEXT",
    ".text": "TEXT",
    ".note": "NOTE",
    # PDF CON TEXTO NATIVO (P2). El adaptador (`multimodal/adapters/pdf.py`)
    # existia y solo era alcanzable con `--source-kind`; el panel no podia
    # ofrecerlo. Un PDF escaneado NO entra por aqui: `run_ingest` lo detiene
    # antes de la corrida con `PDF_SIN_TEXTO_EXTRAIBLE` (no hay OCR).
    ".pdf": "PDF",
    # F-1. IMAGENES CON TEXTO IMPRESO (foto, captura, escaneo). Las lee el OCR
    # LOCAL (Tesseract + `spa`, carril `OCR_TEXT`) por el mismo camino que el
    # PDF. C: ademas, la funcion `vision` (si la web la asigna) la INTERPRETA;
    # sin vision, el contexto del fichero entra junto al OCR y la corrida
    # declara `VISION_NO_CONFIGURADA`. Una imagen sin texto ya no para: se
    # declara la carencia `IMAGEN_SIN_TEXTO`.
    ".png": "IMAGE",
    ".jpg": "IMAGE",
    ".jpeg": "IMAGE",
    ".webp": "IMAGE",
    ".tif": "IMAGE",
    ".tiff": "IMAGE",
    # F-5 / C. Un dibujo vectorial no tiene pixeles que leer ni se puede mandar
    # a un modelo de vision (no hay conversor local): entra con su CONTEXTO
    # (nombre, carpeta y los `<title>`/`<desc>`/`<text>` que el propio SVG
    # declara) y la corrida declara la carencia de vision que corresponda.
    ".svg": "DIAGRAM",
}

#: F-1. `source_kind` que se leen con el OCR local.
KINDS_OCR_IMAGEN = frozenset({"IMAGE", "CHARACTER_SHEET"})
#: F-5. `source_kind` que solo se pueden INTERPRETAR (mapas, diagramas,
#: dibujos) o TRANSCRIBIR a mano (manuscrito): necesitan un modelo de vision
#: (funcion `vision` de `/admin/proveedores-ia`). Sin el, una imagen RASTER de
#: estos tipos se lee como imagen (OCR + contexto) y la corrida declara
#: `VISION_NO_CONFIGURADA`; un SVG, que no se puede leer con OCR, entra solo
#: con su contexto (nombre, carpeta y los textos que el propio SVG declara).
KINDS_INTERPRETACION_VISUAL = frozenset({"MAP", "DIAGRAM", "HANDWRITING"})
#: Toda fuente visual: lleva contexto de fichero y puede usar la vision.
KINDS_VISUALES = KINDS_OCR_IMAGEN | KINDS_INTERPRETACION_VISUAL
#: Carpetas cuyo nombre DECLARA manuscritos (`docs/89`: las carpetas de formato
#: son del operador y transparentes para el ambito). Solo con vision
#: configurada: sin ella, un manuscrito se lee como imagen (OCR + contexto).
CARPETAS_DE_MANUSCRITOS = frozenset({"manuscritos", "manuscrito", "a-mano", "a_mano"})

#: Carencias del carril de vision (no paran la corrida: se declaran).
VISION_NO_CONFIGURADA = "VISION_NO_CONFIGURADA"
VISION_RESERVADO_SIN_LOCAL = "VISION_RESERVADO_SIN_PROVEEDOR_LOCAL"
VISION_FALLIDA = "VISION_FALLIDA"
VISION_FORMATO_NO_ADMITIDO = "VISION_FORMATO_NO_ADMITIDO"
#: Motivo de descarte (no carencia): proveedor de `vision` sin `admite_imagenes`.
VISION_SIN_ADMITE_IMAGENES = "PROVIDER_NOT_IMAGE_CAPABLE"

#: Codigos de la via de imagen y OCR (F-1, F-3, F-5). Mismo trato que los del
#: PDF: viajan en `PipelineError.code` y el handler los publica tal cual.
OCR_NO_DISPONIBLE = "OCR_NO_DISPONIBLE"
IMAGEN_SIN_TEXTO = "IMAGEN_SIN_TEXTO"
IMAGEN_ILEGIBLE = "IMAGEN_ILEGIBLE"
INTERPRETACION_VISUAL_NO_CONFIGURADA = "INTERPRETACION_VISUAL_NO_CONFIGURADA"
PROVEEDOR_EXTERNO_NO_PERMITIDO = "PROVEEDOR_EXTERNO_NO_PERMITIDO"
#: El OCR (o el rasterizador) FALLO --no es que no haya texto--: un Tesseract
#: que se rompe o agota su plazo, o una pagina que no se puede dibujar.
OCR_FALLIDO = "OCR_FALLIDO"
#: La imagen pasa del tope de pixeles (`S9K_OCR_MAX_MEGAPIXELES`) o es una
#: bomba de descompresion: no se abre.
IMAGEN_DEMASIADO_GRANDE = "IMAGEN_DEMASIADO_GRANDE"
#: El directorio temporal del OCR (`S9K_OCR_TMPDIR`) no existe o no se puede
#: escribir: es configuracion del servidor, no el documento ni el OCR.
OCR_TEMPORAL_NO_DISPONIBLE = "OCR_TEMPORAL_NO_DISPONIBLE"

#: Idioma, binarios, plazos y topes del OCR: la configuracion TIPADA del worker
#: (`knowledge_v3/ocr_config.py`), la misma que lee la salud. Estos nombres se
#: conservan para quien ya los importaba.
ENV_OCR_IDIOMA = ENV_IDIOMA
IDIOMA_OCR_POR_DEFECTO = IDIOMA_POR_DEFECTO

#: Codigos estables con los que `run_ingest` rechaza un PDF ANTES de gastar la
#: corrida. Viajan en `PipelineError.code`; el handler de la cola los publica
#: tal cual y el panel los traduce a una frase.
PDF_SIN_TEXTO_EXTRAIBLE = "PDF_SIN_TEXTO_EXTRAIBLE"
PDF_ILEGIBLE = "PDF_ILEGIBLE"
PDF_CON_CONTRASENA = "PDF_CON_CONTRASENA"
PDF_CIFRADO_NO_SOPORTADO = "PDF_CIFRADO_NO_SOPORTADO"
PDF_TEXTO_SOLO_EN_ANOTACIONES = "PDF_TEXTO_SOLO_EN_ANOTACIONES"


def _utc_now() -> str:
    """Reloj leido UNA vez, en la frontera. Dentro de la cadena es un dato."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def profile_from_doc(doc: dict, *, workspace: Optional[str] = None,
                     origen: str = "el perfil por defecto") -> GameProfile:
    """`GameProfile` de un documento ya en memoria, con las MISMAS reglas que
    `load_profile`: contrato congelado y workspace exacto."""
    profile = GameProfile.from_dict(doc)
    if workspace is not None and profile.workspace != workspace:
        raise PipelineError(
            "config",
            f"{origen} es del workspace {profile.workspace!r} y se pidio "
            f"{workspace!r}. No se reescribe en silencio: corrige uno de los dos",
        )
    return profile


def load_profile(path: Path, *, workspace: Optional[str] = None) -> GameProfile:
    """`GameProfile` del operador, validado contra el contrato congelado."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    profile = GameProfile.from_dict(doc)
    if workspace is not None and profile.workspace != workspace:
        raise PipelineError(
            "config",
            f"el perfil {path} es del workspace {profile.workspace!r} y se pidio "
            f"{workspace!r}. No se reescribe en silencio: corrige uno de los dos",
        )
    return profile


def load_catalog(path: Optional[Path]) -> list[dict[str, Any]]:
    """Entidades declaradas del workspace. Lista vacia si no hay fichero."""
    if path is None:
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    entities = doc.get("entities") if isinstance(doc, dict) else doc
    if not isinstance(entities, list):
        raise PipelineError(
            "input", f"{path}: se esperaba una lista `entities` de entidades"
        )
    for entity in entities:
        missing = {"entity_id", "type", "name"} - set(entity)
        if missing:
            raise PipelineError(
                "input", f"{path}: entidad sin {sorted(missing)}: {entity!r}"
            )
    return entities


def merge_catalogo(graph_rows: Sequence[dict], declaradas: Sequence[dict]) -> list[dict]:
    """El mundo: lo OBSERVADO en el grafo, mas lo DECLARADO que aun no existe.

    El grafo manda cuando el mismo `entity_id` esta en los dos: su fila trae la
    `version` y el `state_hash` observados, y una fila de fichero los inventaria.

    EQUIPO 8A. Existe como funcion propia porque ahora tiene DOS consumidores:
    `run_ingest`, que construye con ella el catalogo del resolutor, y `main`,
    que necesita el mismo mundo para decirle a `reconcile` COMO SE LLAMAN las
    entidades. Copiar la fusion en el segundo sitio habria creado justo lo que
    este fichero ya advierte en `reconcile`: una segunda ruta que se desvia de
    la primera sin que nada lo note.
    """
    observados = {f["entity_id"] for f in graph_rows}
    return list(graph_rows) + [
        e for e in declaradas if e["entity_id"] not in observados
    ]


def identidades_por_entidad(entities: Sequence[dict]) -> dict[str, dict]:
    """`entity_id -> {name, aliases}`: el nombre CANONICO y sus alias.

    Es lo que `reconcile` necesita para no volver a nombrar una entidad con la
    superficie que la menciono. Solo se incluyen las entradas que traen nombre:
    una fila sin `name` no aporta nada y dejarla entrar haria que un `name`
    vacio del catalogo pisara la superficie, que es peor que la superficie.
    """
    salida: dict[str, dict] = {}
    for e in entities:
        entity_id = e.get("entity_id")
        nombre = e.get("name")
        if not entity_id or not nombre:
            continue
        salida[str(entity_id)] = {
            "name": str(nombre),
            "aliases": [str(a) for a in (e.get("aliases") or ()) if str(a).strip()],
        }
    return salida


def build_catalog(entities: Sequence[dict], workspace: str) -> InMemoryEntityCatalog:
    """Catalogo del resolutor: SOLO lo que ya existe en el grafo.

    Las provisionales quedan fuera a proposito — mismo criterio que
    `sources.entity_catalog`: una entidad que aun no existe no puede ser
    candidata a enlace, y es justo lo que obliga al motor a proponer un alta.
    """
    return InMemoryEntityCatalog(
        [
            CatalogEntity(
                entity_id=e["entity_id"],
                workspace=workspace,
                entity_type=e["type"],
                canonical_name=e["name"],
                aliases=tuple(e.get("aliases") or ()),
            )
            for e in entities
            if not e.get("provisional")
        ]
    )


def build_lexicon(entities: Sequence[dict], profile: GameProfile) -> Lexicon:
    """Glosario: alias del perfil (sin tipo) + nombres del catalogo (con tipo).

    Las provisionales SI entran: el extractor tiene que saber leer el nombre
    aunque la entidad no exista todavia en el grafo.
    """
    catalog = [
        LexiconEntry(
            canonical=e["name"],
            entity_type=e["type"],
            variants=tuple(e.get("aliases") or ()),
            confidence=0.9,
            origin="catalog",
        )
        for e in entities
    ]
    return Lexicon.from_profile(profile).merged(Lexicon(catalog))


def build_source(path: Path, *, source_kind: Optional[str] = None,
                 max_paginas: Optional[int] = None) -> SourceInput:
    """Bytes REALES del fichero. Nada se reconstruye ni se rellena.

    F-1. Una imagen lleva sus PAGINAS como regiones (`_regiones_de_la_imagen`):
    una por fotograma de un TIFF o un WebP, como mucho `max_paginas`.
    """
    data = path.read_bytes()
    if not data:
        raise PipelineError("input", f"{path}: fichero vacio; no hay fuente que ingerir")
    extension = path.suffix.lower()
    mime, _ = mimetypes.guess_type(path.name)
    kind = source_kind or KIND_BY_EXTENSION.get(extension)
    payload: Optional[dict] = None
    if kind in KINDS_VISUALES:
        # F-1: las PAGINAS de la imagen como regiones (un SVG es una pagina).
        payload = _regiones_de_la_imagen(data, max_paginas)
        # C: el CONTEXTO del fichero, para cuando no hay interpretacion visual
        # (y como dato para el modelo de vision cuando la hay).
        contexto, origen = contexto_del_fichero(path, data, mime)
        if contexto:
            payload["contexto"] = contexto
            payload["contexto_origen"] = origen
    return SourceInput(
        data=data,
        original_name=path.name,
        original_location=path.resolve().as_uri(),
        mime_type=mime,
        source_kind=kind,
        payload=payload,
    )


#: Claves de texto incrustado que se leen de una imagen (PNG `tEXt`/`iTXt`).
_CLAVES_DE_METADATOS = ("Title", "Description", "Subject", "Comment", "title",
                        "description", "comment")
#: EXIF `ImageDescription`.
_EXIF_DESCRIPCION = 0x010E
#: Tope de caracteres por trozo de contexto.
_MAX_TROZO = 300


def _humanizar(nombre: str) -> str:
    """`retrato-de_Liora.Vale` -> `retrato de Liora Vale` (sin inventar nada)."""
    limpio = "".join(" " if c in "-_.+" else c for c in nombre)
    return " ".join(limpio.split())[:_MAX_TROZO]


def _textos_del_svg(data: bytes) -> list[str]:
    """`<title>`, `<desc>` y `<text>` de un SVG, sin interpretar el XML.

    Se buscan con una expresion acotada sobre los primeros 2 MB, no con un
    parser XML: un SVG es material del operador y un parser con entidades es
    una puerta (XXE, bomba de entidades) que aqui no hace falta abrir.
    """
    import html
    import re

    texto = data[: 2 * 1024 * 1024].decode("utf-8", errors="replace")
    salida: list[str] = []
    for bruto in re.findall(r"<(?:title|desc|text)\b[^>]*>(.*?)</(?:title|desc|text)>",
                            texto, flags=re.IGNORECASE | re.DOTALL)[:200]:
        limpio = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", bruto)).split())
        if limpio and limpio not in salida:
            salida.append(limpio[:_MAX_TROZO])
    return salida


def _metadatos_de_la_imagen(data: bytes) -> list[str]:
    """Titulo/descripcion/comentario incrustados (PNG) y EXIF ImageDescription."""
    try:
        import warnings

        from PIL import Image
    except ImportError:  # el visor no instala Pillow; el worker si
        return []
    salida: list[str] = []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(io.BytesIO(data)) as imagen:
                info = dict(getattr(imagen, "info", {}) or {})
                valores = [info.get(k) for k in _CLAVES_DE_METADATOS]
                try:
                    valores.append(imagen.getexif().get(_EXIF_DESCRIPCION))
                except Exception:  # noqa: BLE001 - sin EXIF legible
                    pass
    except Exception:  # noqa: BLE001 - lo dira el OCR, con su codigo
        return []
    for valor in valores:
        if isinstance(valor, bytes):
            valor = valor.decode("utf-8", errors="replace")
        if isinstance(valor, str):
            limpio = " ".join(valor.replace("\x00", " ").split())
            if limpio and limpio not in salida:
                salida.append(limpio[:_MAX_TROZO])
    return salida


def contexto_del_fichero(path: Path, data: bytes, mime: Optional[str]) -> tuple[str, list]:
    """`(texto, origen)`: lo que el FICHERO dice de si mismo, sin mirar pixeles.

    Nombre del fichero, nombre de SU carpeta (solo esa: nada de la ruta del
    servidor) y los textos incrustados (metadatos de la imagen o textos de un
    SVG). Es lo que entra al extractor cuando no hay interpretacion visual.
    `origen` dice de donde sale cada trozo, para la procedencia.
    """
    trozos: list[str] = []
    origen: list[str] = []
    nombre = _humanizar(path.stem)
    if nombre:
        trozos.append(f"Imagen «{nombre}».")
        origen.append("NOMBRE_DEL_FICHERO")
    carpeta = _humanizar(path.parent.name) if path.parent.name else ""
    if carpeta:
        trozos.append(f"Carpeta «{carpeta}».")
        origen.append("NOMBRE_DE_LA_CARPETA")
    incrustados = (_textos_del_svg(data) if mime == "image/svg+xml"
                   else _metadatos_de_la_imagen(data))
    if incrustados:
        trozos.extend(t if t.endswith((".", "!", "?")) else t + "." for t in incrustados)
        origen.append("TEXTO_DEL_SVG" if mime == "image/svg+xml" else "METADATOS_DE_LA_IMAGEN")
    return " ".join(trozos), origen


def paginas_de_la_imagen(data: bytes) -> int:
    """Cuantas PAGINAS (fotogramas) tiene una imagen: 1 si no se sabe.

    Solo lee la cabecera. Una imagen ilegible o demasiado grande cuenta como
    una pagina: el OCR dira despues, con su codigo, que no se puede leer.
    """
    try:
        import warnings

        from PIL import Image
    except ImportError:  # el visor no instala Pillow; el worker si
        return 1
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(io.BytesIO(data)) as imagen:
                return max(1, int(getattr(imagen, "n_frames", 1) or 1))
    except Exception:  # noqa: BLE001 - lo dira el OCR, con su codigo
        return 1


def _regiones_de_la_imagen(data: bytes, max_paginas: Optional[int] = None) -> dict:
    """F-1. Las PAGINAS de una imagen, cada una como region entera.

    Una imagen suelta es UNA pagina (pagina 1). Un TIFF o un WebP de varios
    fotogramas son varias: cada fotograma con su numero, su caja y su OCR. Sin
    esto la evidencia de una foto no diria pagina ninguna y un TIFF de tres
    paginas se leeria solo por la primera. Lo que pasa del tope
    (`S9K_OCR_MAX_PAGINAS`) no se lee y se declara (`paginas_totales`).
    """
    from ..multimodal.adapters.visual import FULL_REGION_BBOX

    total = paginas_de_la_imagen(data)
    tope = total if not max_paginas else max(1, min(total, int(max_paginas)))
    regiones = [
        {"bbox": dict(FULL_REGION_BBOX),
         "region_id": "full" if total == 1 else f"p{pagina}",
         "page": pagina}
        for pagina in range(1, tope + 1)
    ]
    return {"regions": regiones, "paginas_totales": total}


def exigir_texto_nativo_pdf(source: SourceInput) -> None:
    """Un PDF sin una sola pagina de texto nativo no se ingiere: se dice por que.

    Cada causa tiene su codigo, porque cada una pide al operador algo distinto:

      * `PDF_CON_CONTRASENA`: cifrado con contrasena de APERTURA;
      * `PDF_CIFRADO_NO_SOPORTADO`: cifrado por certificado, DRM o un
        algoritmo que no se sabe abrir (el fichero puede estar perfecto);
      * `PDF_ILEGIBLE`: no se abre, o no se puede leer ni una pagina;
      * `PDF_TEXTO_SOLO_EN_ANOTACIONES`: las paginas no tienen texto, pero hay
        texto en notas o campos de formulario (decir «escaneado» seria falso);
      * `PDF_SIN_TEXTO_EXTRAIBLE`: ni una pagina con texto nativo.

    `MemoryError` y `RecursionError` NO se traducen: son fallos del servidor y
    suben tal cual.

    F-3: `run_ingest` ya no la usa para PARAR un PDF escaneado (lo manda al
    OCR, ver `preparar_ocr`); se conserva como la comprobacion SIN OCR.
    """
    sonda = sondear_pdf(source)
    if sonda.first_page is not None:
        return
    _pdf_sin_texto(source, sonda)


def sondear_pdf(source: SourceInput, *, max_paginas: Optional[int] = None) -> Any:
    """La sonda de texto nativo, con cada defecto del FICHERO ya traducido.

    Devuelve la `NativeTextProbe`. Levanta `PipelineError` con
    `PDF_CON_CONTRASENA`, `PDF_CIFRADO_NO_SOPORTADO` o `PDF_ILEGIBLE` (que no se
    abre, o ninguna pagina se puede leer). NO decide nada sobre un PDF sin
    texto: eso depende de si hay OCR. Mira como mucho `max_paginas`
    (`S9K_PDF_MAX_PAGINAS_SONDEADAS`).
    """
    from ..multimodal import errors as normalization_errors
    from ..multimodal.adapters.pdf import probe_native_text

    try:
        sonda = probe_native_text(source.data, where=source.original_name,
                                  max_pages=max_paginas)
    except normalization_errors.NormalizationError as exc:
        codigo = {
            normalization_errors.PASSWORD_REQUIRED: PDF_CON_CONTRASENA,
            normalization_errors.ENCRYPTION_UNSUPPORTED: PDF_CIFRADO_NO_SOPORTADO,
        }.get(exc.reason_code, PDF_ILEGIBLE)
        raise PipelineError(
            "input",
            f"{codigo}: {source.original_name} no se puede leer como PDF "
            f"({exc.reason_code}): {exc.message}",
            code=codigo,
        ) from exc
    if (sonda.first_page is None and sonda.unreadable_pages
            and len(sonda.unreadable_pages) == sonda.pages):
        raise PipelineError(
            "input",
            f"{PDF_ILEGIBLE}: {source.original_name}: ninguna de sus "
            f"{sonda.pages} paginas se puede leer",
            code=PDF_ILEGIBLE,
        )
    return sonda


def _pdf_sin_texto(source: SourceInput, sonda: Any, *, con_ocr: bool = False,
                   leidas: Optional[int] = None) -> None:
    """Un PDF sin una sola pagina con texto: el codigo que corresponde.

    `con_ocr=True` = el OCR local SI se paso por las paginas (`leidas`, todas
    si es `None`) y tampoco leyo nada; la prosa lo dice (el codigo es el mismo).
    """
    if sonda.text_outside_pages:
        raise PipelineError(
            "input",
            f"{PDF_TEXTO_SOLO_EN_ANOTACIONES}: {source.original_name} no tiene "
            "texto en sus paginas; solo en anotaciones o campos de formulario, "
            "que esta ingesta no lee"
            + ("; el OCR tampoco ha leido texto en ellas" if con_ocr else ""),
            code=PDF_TEXTO_SOLO_EN_ANOTACIONES,
        )
    if con_ocr and leidas is not None and leidas < sonda.pages:
        cola = (f"; el OCR local tampoco ha leido texto en las {leidas} primeras "
                f"(tope S9K_OCR_MAX_PAGINAS)")
    elif con_ocr:
        cola = "; el OCR local tampoco ha leido texto en ninguna"
    else:
        cola = "; necesita OCR, y esta ingesta no lo hace"
    raise PipelineError(
        "input",
        f"{PDF_SIN_TEXTO_EXTRAIBLE}: {source.original_name} no tiene texto "
        "extraible en ninguna pagina (escaneado o solo imagen)" + cola,
        code=PDF_SIN_TEXTO_EXTRAIBLE,
    )


# ===========================================================================
# F-1 / F-3 / F-5: OCR LOCAL PARA IMAGENES Y PDF ESCANEADOS
# ===========================================================================

#: Diagnosticos de pagina del OCR que significan «se leyo y no hay texto».
#: Cualquier otro es un FALLO de la lectura y se dice como fallo.
DIAGNOSTICOS_SIN_TEXTO = frozenset({"OCR_NO_TEXT_DETECTED", "NO_CONTENT_DETECTED", ""})


class OcrConMemoria:
    """El MISMO resultado para la MISMA peticion, sin volver a llamar al OCR.

    `run_ingest` comprueba ANTES de la corrida que una imagen o un PDF
    escaneado tienen texto que leer (si no, la corrida terminaria «bien» con
    cero propuestas, que es justo lo que F-1 prohibe). Esa comprobacion y la
    corrida piden lo mismo al OCR; con esta memoria la segunda vez no se
    vuelve a ejecutar Tesseract y, sobre todo, el resultado es IDENTICO: lo
    que se comprobo es lo que se ingiere.

    La clave es la peticion entera (modo, region, pagina, idioma y el sha256 de
    los bytes de la imagen). Solo guarda resultados (texto y cajas), no
    imagenes. `provider_kind` es el del proveedor que envuelve: la puerta N-1
    ve a traves de la memoria.
    """

    def __init__(self, proveedor: Any) -> None:
        self._proveedor = proveedor
        self._memoria: dict = {}
        self.provider_kind = str(getattr(proveedor, "provider_kind", "") or "")
        self.name = getattr(proveedor, "name", "unknown")
        self.version = getattr(proveedor, "version", "unknown")
        #: Llamadas REALES al proveedor (las que no salieron de la memoria).
        self.llamadas = 0

    def recognize(self, request: Any) -> Any:
        region = request.region
        clave = (
            request.mode, region.region_id, region.page, request.language_hint,
            tuple(sorted((str(k), float(v)) for k, v in region.bbox.items()
                         if isinstance(v, (int, float)))),
            hashlib.sha256(request.data).hexdigest(),
        )
        if clave not in self._memoria:
            self.llamadas += 1
            self._memoria[clave] = self._proveedor.recognize(request)
        return self._memoria[clave]


def _directorio_temporal_del_ocr() -> Optional[str]:
    """El directorio temporal de ESTA ingesta, o `OCR_TEMPORAL_NO_DISPONIBLE`.

    Un `S9K_OCR_TMPDIR` declarado que no existe o no se puede escribir es un
    fallo de CONFIGURACION del servidor: no es «falta Tesseract» ni un OCR que
    fallo, y se dice con su propio codigo (el mismo que da la salud). El
    mensaje no lleva la ruta.
    """
    try:
        return ocr_temporal.directorio()
    except OSError as exc:
        raise PipelineError(
            "input",
            f"{OCR_TEMPORAL_NO_DISPONIBLE}: el directorio temporal del OCR "
            f"(S9K_OCR_TMPDIR) no existe o no se puede escribir: {type(exc).__name__}",
            code=OCR_TEMPORAL_NO_DISPONIBLE,
        ) from exc


def proveedor_ocr_local(config: Optional[ConfiguracionOcr] = None) -> Any:
    """Tesseract local con la configuracion del worker, o `OCR_NO_DISPONIBLE`.

    Es el UNICO proveedor del carril `OCR_TEXT` (`docs/v3/28` §3, §8): un VLM no
    puede ocupar este carril porque no da posiciones fiables. Binario, idioma,
    plazo y tope de pixeles salen de `ConfiguracionOcr` (la misma que lee la
    salud). Se exige que el idioma este instalado: sin `spa`, Tesseract
    «leeria» en ingles un texto en espanol y lo daria por bueno.
    """
    from ..multimodal.providers.tesseract import (
        TesseractNotAvailable,
        TesseractVisualProvider,
    )

    config = config or ConfiguracionOcr.desde_entorno()
    for aviso in config.avisos:
        log.warning("configuracion del OCR: %s", aviso)
    idiomas = list(config.idiomas)
    ruta = config.ruta_tesseract()
    temporal = _directorio_temporal_del_ocr()
    try:
        if ruta is None:
            raise TesseractNotAvailable(
                "no se encuentra el binario"
                + (" declarado en S9K_TESSERACT_CMD" if config.tesseract_cmd else " en el PATH"))
        proveedor = TesseractVisualProvider(
            ruta,
            timeout_seconds=float(config.segundos_por_llamada),
            default_language=config.idioma,
            max_pixels=config.max_pixeles,
            temp_dir=temporal,
        )
        instalados = proveedor.languages()
    except (TesseractNotAvailable, OSError, subprocess.SubprocessError) as exc:
        raise PipelineError(
            "input",
            f"{OCR_NO_DISPONIBLE}: el OCR local (Tesseract) no esta disponible "
            f"en este servidor: {type(exc).__name__}: {exc}",
            code=OCR_NO_DISPONIBLE,
        ) from exc
    faltan = [i for i in idiomas if i not in instalados]
    if faltan:
        raise PipelineError(
            "input",
            f"{OCR_NO_DISPONIBLE}: Tesseract esta instalado pero le falta el "
            f"idioma {'+'.join(faltan)} (paquete tesseract-ocr-{faltan[0]})",
            code=OCR_NO_DISPONIBLE,
        )
    return proveedor


def rasterizador_local(config: Optional[ConfiguracionOcr] = None) -> Any:
    """`pdftoppm` (poppler-utils) local, o `OCR_NO_DISPONIBLE`."""
    from ..multimodal.providers.rasterizer import (
        PdftoppmRasterizer,
        RasterizerNotAvailable,
    )

    config = config or ConfiguracionOcr.desde_entorno()
    ruta = config.ruta_pdftoppm()
    temporal = _directorio_temporal_del_ocr()
    try:
        if ruta is None:
            raise RasterizerNotAvailable(
                "pdftoppm (poppler-utils) no esta instalado"
                + (" en la ruta declarada en S9K_PDFTOPPM_CMD" if config.pdftoppm_cmd else ""))
        return PdftoppmRasterizer(ruta, timeout_seconds=float(config.segundos_por_llamada),
                                  temp_dir=temporal)
    except (RasterizerNotAvailable, OSError) as exc:
        raise PipelineError(
            "input",
            f"{OCR_NO_DISPONIBLE}: no se pueden convertir en imagen las paginas "
            f"del PDF para leerlas con OCR: {exc}",
            code=OCR_NO_DISPONIBLE,
        ) from exc


# ===========================================================================
# C: EL CARRIL DE VISION (funcion `vision` del almacen de proveedores)
# ===========================================================================


def _modelo_de_vision(candidato: Any, env: Optional[dict] = None) -> Any:
    """El `ModeloVision` de un candidato ya ADMITIDO, con el conector existente."""
    from ..multimodal.providers.vision import (
        ModeloVisionCompatibleOpenAI,
        ModeloVisionOllama,
    )

    proveedor = candidato.proveedor
    tiempo = int(max(1, float(proveedor.opcion("tiempo_max_s") or 300)))
    if not candidato.remoto:
        from external_processing.providers.ollama import OllamaProcessingProvider

        cliente = OllamaProcessingProvider(
            base_url=proveedor.endpoint, model=candidato.modelo,
            vision_model=candidato.modelo, timeout_seconds=tiempo,
            max_retries=int(proveedor.opcion("reintentos") or 0))
        return ModeloVisionOllama(cliente, modelo=candidato.modelo, nombre=proveedor.nombre)
    from external_processing.providers.nvidia import NvidiaProcessingProvider

    from ..proveedores_ia import descifrar_credencial

    cliente = NvidiaProcessingProvider(
        Path("."), base_url=proveedor.endpoint,
        # POR DEMANDA: la clave se descifra al enviar y no se guarda en ningun
        # atributo (misma regla que `providers.cadena.puerto_real`).
        api_key_getter=lambda: descifrar_credencial(proveedor, env=env),
        timeout_seconds=tiempo, chat_model=candidato.modelo)
    return ModeloVisionCompatibleOpenAI(cliente, modelo=candidato.modelo,
                                        nombre=proveedor.nombre)


def resolver_vision(visibility: Optional[str], *, configuracion: Any = None,
                    contexto: Optional[str] = None,
                    glosario: frozenset = frozenset(),
                    env: Optional[dict] = None,
                    construir: Any = None) -> tuple:
    """`(ProveedorVision | None, estado)` para UNA corrida.

    La eleccion es de la web (`/admin/proveedores-ia`, funcion `vision`), y la
    hace el MISMO resolver que la extraccion (`providers.cadena.resolver`):
    inactivo fuera, lo reservado (visibilidad no publica o no declarada) nunca
    a un remoto, el remoto solo con los externos encendidos, con credencial y
    si sus visibilidades lo admiten; local primero y el orden de la web.

    «Solo bajo carga» no entra: esta corrida no mide la carga del local.
    «Solo como alternativa» va detras de los demas (recambio).

    Nunca lanza por la configuracion: sin proveedor admisible, `None` y el
    motivo en `estado["motivo"]` (la corrida lo declara como carencia).
    """
    from ..proveedores_ia import USO_ALTERNATIVA, USO_BAJO_CARGA
    from ..providers import cadena

    estado: dict = {"funcion": "vision", "configurada": False, "motivo": None,
                    "candidatos": [], "descartes": []}
    try:
        if configuracion is None:
            from ..proveedores_ia import configuracion_para_el_worker

            configuracion, _almacen = configuracion_para_el_worker(env)
        resolucion = cadena.resolver(configuracion, "vision", visibilidad=visibility)
    except Exception as exc:  # noqa: BLE001 - la vision nunca tumba la corrida
        log.warning("vision: no se pudo leer la configuracion (%s)", type(exc).__name__)
        estado["motivo"] = VISION_NO_CONFIGURADA
        return None, estado
    estado["descartes"] = [{"proveedor": n, "motivo": m} for n, m in resolucion.descartes]
    # SOLO quien DECLARA que admite imagenes (`admite_imagenes`, casilla del
    # formulario de la web). Falso o no declarado: fuera, con su motivo. Un
    # modelo de texto asignado por error a `vision` no recibe la imagen.
    admiten = []
    for c in resolucion.candidatos:
        if c.proveedor.opcion("admite_imagenes") is True:
            admiten.append(c)
        else:
            estado["descartes"].append({"proveedor": c.nombre,
                                        "motivo": VISION_SIN_ADMITE_IMAGENES})
    candidatos = [c for c in admiten if c.proveedor.uso != USO_BAJO_CARGA]
    candidatos.sort(key=lambda c: c.proveedor.uso == USO_ALTERNATIVA)  # estable
    if not candidatos:
        asignados = bool(configuracion.de_funcion("vision")) if configuracion else False
        estado["configurada"] = asignados
        # Reservado-sin-local SOLO si lo unico que habia eran remotos apartados
        # por privacidad; un proveedor sin `admite_imagenes` es «no configurada».
        estado["motivo"] = (VISION_RESERVADO_SIN_LOCAL
                            if (asignados and not resolucion.candidatos
                                and resolucion.descartado_por(cadena.PRIVADO_SE_QUEDA))
                            else VISION_NO_CONFIGURADA)
        return None, estado
    estado["configurada"] = True
    estado["candidatos"] = [{"proveedor": c.nombre, "modelo": c.modelo, "remoto": c.remoto}
                            for c in candidatos]
    from ..multimodal.providers.vision import ProveedorVision

    hacer = construir or (lambda c: _modelo_de_vision(c, env))
    return ProveedorVision([hacer(c) for c in candidatos], contexto=contexto,
                           glosario=glosario), estado


def ajustar_tipo_visual(source: SourceInput, vision: Any) -> SourceInput:
    """El `source_kind` con el que se lee una fuente visual, segun haya vision.

    * Sin vision, un mapa, diagrama o manuscrito RASTER se lee como IMAGEN
      (OCR + contexto): es lo unico que se puede hacer en local sin modelo, y
      es mejor que parar. El tipo pedido queda en el payload.
    * Con vision, una imagen de una carpeta de manuscritos se transcribe
      (HTR) en vez de pasar por el OCR de impresos.
    """
    from dataclasses import replace

    from ..multimodal.providers.vision import MIME_RASTER

    kind = source.source_kind
    raster = (source.mime_type or "").lower() in MIME_RASTER
    payload = dict(source.payload or {})
    if vision is None and kind in KINDS_INTERPRETACION_VISUAL and raster:
        payload["tipo_solicitado"] = kind
        return replace(source, source_kind="IMAGE", payload=payload)
    if vision is not None and kind == "IMAGE" and raster:
        carpeta = Path(source.original_location).parent.name.lower() \
            if source.original_location.startswith("file:") else ""
        if carpeta in CARPETAS_DE_MANUSCRITOS:
            payload["tipo_por_carpeta"] = "HANDWRITING"
            return replace(source, source_kind="HANDWRITING", payload=payload)
    return source


def _exigir_ocr(visual_provider: Any, options: IngestOptions,
                config: Optional[ConfiguracionOcr] = None) -> OcrConMemoria:
    """El proveedor OCR de esta corrida, ya comprobado contra la politica (N-1).

    N-1: nada sale a un proveedor externo salvo `compartido/` y `referencia/`,
    y el externo esta APAGADO de serie. Esta ingesta solo lo enciende para la
    VISION y solo cuando `providers.cadena.resolver` admitio un remoto
    (contenido publico, externos encendidos en la web, credencial); en
    cualquier otro caso `allow_external_providers=False`, y solo un proveedor
    que se declare `local` pasa: uno que se declare externo, `nvidia`,
    `remote` o nada se rechaza AQUI, antes de mandarle un solo byte.
    """
    from ..multimodal import errors as normalization_errors
    from ..multimodal.adapters.visual import exigir_proveedor_permitido

    proveedor = (visual_provider if visual_provider is not None
                 else proveedor_ocr_local(config))
    options.processing_policy()
    try:
        exigir_proveedor_permitido(
            str(getattr(proveedor, "provider_kind", "") or ""), options)
    except normalization_errors.NormalizationError as exc:
        raise PipelineError(
            "input",
            f"{PROVEEDOR_EXTERNO_NO_PERMITIDO}: el proveedor de reconocimiento "
            "configurado no es local y esta fuente solo se procesa en local",
            code=PROVEEDOR_EXTERNO_NO_PERMITIDO,
        ) from exc
    return proveedor if isinstance(proveedor, OcrConMemoria) else OcrConMemoria(proveedor)


def _exigir_permitido(proveedor: Any, options: IngestOptions) -> None:
    """N-1 para el proveedor COMPUESTO (OCR + vision), antes de mandar nada."""
    from ..multimodal import errors as normalization_errors
    from ..multimodal.adapters.visual import exigir_proveedor_permitido

    try:
        exigir_proveedor_permitido(
            str(getattr(proveedor, "provider_kind", "") or ""), options)
    except normalization_errors.NormalizationError as exc:
        raise PipelineError(
            "input",
            f"{PROVEEDOR_EXTERNO_NO_PERMITIDO}: el proveedor de vision configurado "
            "no es local y esta fuente solo se procesa en local",
            code=PROVEEDOR_EXTERNO_NO_PERMITIDO,
        ) from exc


def _leer_con_ocr(proveedor: Any, request: Any, options: IngestOptions) -> Any:
    """Una llamada al OCR con la politica comprobada DESPUES tambien."""
    from ..multimodal import errors as normalization_errors
    from ..multimodal.adapters.visual import exigir_proveedor_permitido

    resultado = proveedor.recognize(request)
    if resultado is not None:
        try:
            exigir_proveedor_permitido(str(resultado.provider or ""), options)
        except normalization_errors.NormalizationError as exc:
            raise PipelineError(
                "input",
                f"{PROVEEDOR_EXTERNO_NO_PERMITIDO}: el reconocimiento lo ha hecho "
                "un proveedor que no es local y esta fuente solo se procesa en local",
                code=PROVEEDOR_EXTERNO_NO_PERMITIDO,
            ) from exc
    return resultado


def _lee_texto(resultado: Any) -> bool:
    """¿El OCR ha leido TEXTO? Al menos una letra o cifra.

    Un punto, una raya o una barra sueltos son la mota o el borde que el OCR
    confunde con un signo, no texto impreso: con solo eso, la fuente no tiene
    nada que revisar y se dice asi.
    """
    texto = "" if resultado is None else (resultado.text or "")
    return any(c.isalnum() for c in texto)


def _diagnostico(resultado: Any) -> str:
    if resultado is None:
        return "OCR_SIN_RESPUESTA"
    return str((resultado.metadata or {}).get("diagnostic") or "")


def _paginas_en_texto(paginas: Any) -> str:
    """`{1: "OCR_FALLIDO", 3: "OCR_TIEMPO_AGOTADO"}` -> `1 (OCR_FALLIDO), 3 (...)`."""
    return ", ".join(f"{p} ({d})" for p, d in sorted(paginas.items(), key=lambda x: int(x[0])))


def exigir_texto_en_imagen(source: SourceInput, proveedor: Any,
                           options: IngestOptions, *,
                           tolerar_sin_texto: bool = False) -> bool:
    """Una imagen sin texto impreso legible no se ingiere: se dice por que.

    Devuelve `True` si alguna pagina tiene texto. `tolerar_sin_texto` (C):
    una imagen que se LEYO entera y no tiene texto devuelve `False` en vez de
    `IMAGEN_SIN_TEXTO`, porque la corrida aun tiene que ofrecer (la
    interpretacion visual, o el contexto del fichero) y la carencia se declara
    despues. Un FALLO de la lectura (ilegible, demasiado grande, OCR roto)
    sigue parando con su codigo: eso no es «sin texto».

    Mira sus PAGINAS en orden y se para en la primera con texto. Las
    peticiones son EXACTAMENTE las que hara `ImageAdapter` (cada region, modo
    OCR), asi que con `OcrConMemoria` la corrida reutiliza estos resultados.
    Si ninguna tiene texto, el codigo dice POR QUE, y un fallo no se llama
    «sin texto»:

      * `IMAGEN_DEMASIADO_GRANDE`: pasa del tope de pixeles (o es una bomba);
      * `IMAGEN_ILEGIBLE`: no se puede abrir como imagen;
      * `OCR_FALLIDO`: Tesseract fallo o agoto su plazo en alguna pagina;
      * `IMAGEN_SIN_TEXTO`: se leyo entera y no tiene texto impreso.
    """
    from ..multimodal.adapters.visual import (
        MODE_OCR,
        ImageAdapter,
        VisualRequest,
        _regions_from,
    )

    fallos: dict = {}
    for region in _regions_from(source):
        resultado = _leer_con_ocr(proveedor, VisualRequest(
            mode=MODE_OCR,
            region=region,
            data=source.data,
            mime_type=source.mime_type or ImageAdapter.default_mime_type,
            language_hint=options.language_hint,
        ), options)
        if _lee_texto(resultado):
            return True
        diagnostico = _diagnostico(resultado)
        if diagnostico not in DIAGNOSTICOS_SIN_TEXTO:
            fallos[region.page if isinstance(region.page, int) else 1] = diagnostico
    diagnosticos = set(fallos.values())
    if "OCR_IMAGEN_DEMASIADO_GRANDE" in diagnosticos:
        raise PipelineError(
            "input",
            f"{IMAGEN_DEMASIADO_GRANDE}: {source.original_name} pasa del tamano "
            "maximo que el OCR acepta (S9K_OCR_MAX_MEGAPIXELES)",
            code=IMAGEN_DEMASIADO_GRANDE,
        )
    if diagnosticos == {"OCR_UNREADABLE_IMAGE"}:
        raise PipelineError(
            "input",
            f"{IMAGEN_ILEGIBLE}: {source.original_name} no se puede abrir como imagen",
            code=IMAGEN_ILEGIBLE,
        )
    if fallos:
        raise PipelineError(
            "input",
            f"{OCR_FALLIDO}: el OCR local no ha podido leer {source.original_name}; "
            f"paginas con fallo: {_paginas_en_texto(fallos)}",
            code=OCR_FALLIDO,
        )
    if tolerar_sin_texto:
        return False
    raise PipelineError(
        "input",
        f"{IMAGEN_SIN_TEXTO}: el OCR local no ha leido texto impreso en "
        f"{source.original_name}; si es un dibujo, un mapa o un diagrama, "
        "necesita interpretacion visual, que no esta configurada",
        code=IMAGEN_SIN_TEXTO,
    )


def exigir_texto_en_pdf_escaneado(source: SourceInput, sonda: Any, proveedor: Any,
                                  rasterizador: Any, options: IngestOptions,
                                  max_paginas: Optional[int] = None) -> None:
    """Un PDF sin texto nativo se lee con OCR; si el OCR no lee NADA, se para.

    Se PARA en la primera pagina que el OCR lee: con un escaneado normal mira
    una pagina. Mira como mucho `max_paginas` (el tope de paginas OCR) y dibuja
    el PDF por rangos sin reescribirlo. Las peticiones son las mismas que hara
    `PdfAdapter`, asi que la memoria del proveedor evita leerlas dos veces.
    Un fallo de una pagina (no se dibuja, el OCR falla o agota su plazo) NO
    para la comprobacion: se sigue con la siguiente. Si ninguna tiene texto y
    alguna FALLO, el codigo es `OCR_FALLIDO`, no «sin texto».
    """
    from ..multimodal.adapters.pdf import FULL_PAGE_BBOX
    from ..multimodal.adapters.visual import MODE_OCR, VisualRegion, VisualRequest

    total = sonda.pages
    tope = total if not max_paginas else max(1, min(total, int(max_paginas)))
    paginas = list(range(1, tope + 1))
    fallos: dict = {}
    sesion = getattr(rasterizador, "sesion", None)
    if sesion is None:  # dobles de prueba sin sesiones
        def dibujadas():
            for pagina in paginas:
                try:
                    yield pagina, rasterizador.rasterize(source.data, pagina), None
                except (MemoryError, RecursionError):
                    raise
                except Exception:  # noqa: BLE001 - esa pagina; se sigue
                    yield pagina, None, "OCR_PAGINA_NO_RASTERIZABLE"
        recorrido = dibujadas()
        abierta = None
    else:
        abierta = sesion(source.data)
        recorrido = abierta.__enter__().paginas(paginas)
    try:
        for pagina, png, diagnostico in recorrido:
            if png is None:
                fallos[pagina] = diagnostico or "OCR_PAGINA_NO_RASTERIZABLE"
                continue
            resultado = _leer_con_ocr(proveedor, VisualRequest(
                mode=MODE_OCR,
                region=VisualRegion(bbox=dict(FULL_PAGE_BBOX), region_id=f"p{pagina}",
                                    page=pagina),
                data=png,
                mime_type="image/png",
                language_hint=options.language_hint,
            ), options)
            if _lee_texto(resultado):
                return
            diagnostico = _diagnostico(resultado)
            if diagnostico not in DIAGNOSTICOS_SIN_TEXTO:
                fallos[pagina] = diagnostico
    finally:
        if abierta is not None:
            abierta.__exit__(None, None, None)
    if fallos:
        raise PipelineError(
            "input",
            f"{OCR_FALLIDO}: {source.original_name} no tiene texto nativo y el OCR "
            f"local no ha podido leer sus paginas: {_paginas_en_texto(fallos)}",
            code=OCR_FALLIDO,
        )
    _pdf_sin_texto(source, sonda, con_ocr=True, leidas=tope)


def preparar_ocr(source: SourceInput, options: IngestOptions, *,
                 visual_provider: Any = None,
                 pdf_rasterizer: Any = None,
                 config: Optional[ConfiguracionOcr] = None,
                 vision: Any = None) -> tuple:
    """Que OCR lleva esta corrida: `(proveedor, rasterizador, estado)`.

    * Dibujo, mapa, diagrama o manuscrito (F-5, C): con `vision`, el proveedor
      es el de vision (sin OCR: esos adaptadores no lo piden). Sin vision
      (`ajustar_tipo_visual` ya paso los raster a IMAGEN), lo que queda es un
      SVG: entra sin OCR y sin proveedor, solo con su contexto.
    * Imagen (F-1): OCR OBLIGATORIO; sin Tesseract, `OCR_NO_DISPONIBLE`. Sin
      texto ya NO para (C): `estado["sin_texto"]` y la corrida sigue con la
      interpretacion visual o, sin ella, con el contexto del fichero. Con
      `vision`, el proveedor es el COMPUESTO: OCR para `OCR`, vision para lo
      demas.
    * PDF sin una sola pagina con texto nativo (F-3): OCR OBLIGATORIO; si el
      OCR tampoco lee nada, `PDF_SIN_TEXTO_EXTRAIBLE` (o `OCR_FALLIDO`).
    * PDF con texto nativo: el OCR es para sus paginas escaneadas, si las hay.
      Si no esta instalado NO se para (el texto nativo se lee igual) y el
      estado lo dice, para que la pantalla lo cuente.
    * Texto, Markdown: `(None, None, None)`, nada cambia.

    Todo ANTES de la corrida: no se gasta una ingesta en algo que no puede
    producir nada que revisar. `config` es la del worker
    (`ConfiguracionOcr.desde_entorno()` si no se da).
    """
    config = config or ConfiguracionOcr.desde_entorno()
    kind = source.source_kind
    if kind in KINDS_INTERPRETACION_VISUAL:
        if vision is None:
            return None, None, None
        from ..multimodal.providers.vision import ProveedorVisualCompuesto

        compuesto = ProveedorVisualCompuesto(None, vision)
        _exigir_permitido(compuesto, options)
        return compuesto, None, None
    if kind in KINDS_OCR_IMAGEN:
        proveedor = _exigir_ocr(visual_provider, options, config)
        sin_texto = not exigir_texto_en_imagen(source, proveedor, options,
                                               tolerar_sin_texto=True)
        estado: dict = {"disponible": True, "motivo": None}
        if sin_texto:
            estado["sin_texto"] = True
        if vision is not None:
            from ..multimodal.providers.vision import ProveedorVisualCompuesto

            proveedor = ProveedorVisualCompuesto(proveedor, vision)
            _exigir_permitido(proveedor, options)
        payload = dict(source.payload or {})
        total = payload.get("paginas_totales")
        leidas = len(payload.get("regions") or ())
        if isinstance(total, int) and total > leidas:
            estado["paginas_fuera_de_tope"] = list(range(leidas + 1, total + 1))
        return proveedor, None, estado
    if kind != "PDF":
        return None, None, None
    sonda = sondear_pdf(source, max_paginas=config.max_paginas_sondeadas)
    if sonda.first_page is not None:
        try:
            proveedor = _exigir_ocr(visual_provider, options, config)
            rasterizador = (pdf_rasterizer if pdf_rasterizer is not None
                            else rasterizador_local(config))
        except PipelineError as exc:
            if exc.code not in (OCR_NO_DISPONIBLE, OCR_TEMPORAL_NO_DISPONIBLE):
                raise
            return None, None, {"disponible": False, "motivo": exc.code}
        return proveedor, rasterizador, {"disponible": True, "motivo": None}
    proveedor = _exigir_ocr(visual_provider, options, config)
    rasterizador = (pdf_rasterizer if pdf_rasterizer is not None
                    else rasterizador_local(config))
    exigir_texto_en_pdf_escaneado(source, sonda, proveedor, rasterizador, options,
                                  max_paginas=config.max_paginas)
    return proveedor, rasterizador, {"disponible": True, "motivo": None}


def input_hash_of(source: SourceInput) -> dict:
    """`input_hash` del informe.

    Para texto se conserva la forma historica (hash del texto decodificado),
    para que los informes de Markdown y TXT no cambien. Para un PDF se hashean
    los BYTES: decodificar como UTF-8 un binario de cientos de megas solo para
    hashearlo multiplicaba su tamano en memoria (cadena con caracteres de
    sustitucion, y despues su JSON canonico) en un worker que tiene poca, y el
    resultado no significaba nada. El valor coincide con `content_hash` del
    asset, que es el sha256 de los mismos bytes.
    """
    if (source.source_kind == "PDF"
            or source.source_kind in KINDS_OCR_IMAGEN
            or source.source_kind in KINDS_INTERPRETACION_VISUAL):
        # F-1: una imagen tambien es binaria; mismo criterio que el PDF.
        return {"algorithm": "sha256", "value": hashlib.sha256(source.data).hexdigest()}
    return sha256_hash(source.data.decode("utf-8", errors="replace"))


def supported_kinds() -> list[str]:
    """Lo que el registro de adaptadores dice soportar. Observado, no cableado."""
    return default_registry().source_kinds()


def _como_provisionales(altas: Sequence[dict]) -> list[dict]:
    """Altas aprobadas, en la forma que `build_catalog`/`build_lexicon` leen."""
    return [
        {
            "entity_id": a["entity_id"],
            "type": a["type"],
            "name": a.get("name") or a["entity_id"],
            "aliases": list(a.get("aliases") or ()),
            "provisional": True,
        }
        for a in altas
    ]


@ocr_temporal.con_directorio_del_trabajo(
    lambda: ConfiguracionOcr.desde_entorno().directorio_temporal)
def run_ingest(
    path: Path,
    *,
    profile_path: Optional[Path],
    profile_doc: Optional[dict] = None,
    catalog_path: Optional[Path] = None,
    workspace: Optional[str] = None,
    collection_id: Optional[str] = None,
    now: Optional[str] = None,
    ingested_at: Optional[str] = None,
    source_kind: Optional[str] = None,
    driver: Any = None,
    partida_id: Optional[str] = None,
    known_from_session: Optional[int] = None,
    visibility: Optional[str] = None,
    approved_altas: Sequence[dict] = (),
    promotions: Sequence[Any] = (),
    apply: bool = False,
    operator_id: Optional[str] = None,
    writer_env: Optional[dict] = None,
    review_proposals_dir: Optional[Path] = None,
    job_id: Optional[str] = None,
    visual_provider: Any = None,
    pdf_rasterizer: Any = None,
    ollama_client: Any = None,
    lotes: Any = None,
    vision_provider: Any = None,
    vision_config: Any = None,
    caracteres_por_episodio: Optional[int] = None,
) -> dict:
    """Corre la cadena sobre UN fichero y devuelve el informe estructurado.

    `lotes` presente (el worker, con carril semantico): la corrida se hace por
    FRAGMENTOS de episodios y cada fragmento terminado se entrega al control
    (`por_lotes.ControlDeLotes`) para que se acepte y escriba mientras el
    resto sigue. `None`: la corrida de siempre, sin cambio alguno.

    `caracteres_por_episodio` (el worker, con carril semantico): junta parrafos
    contiguos en episodios de ese tamano, porque cada episodio cuesta una llamada
    al modelo (`multimodal.agrupacion`). `None`: un parrafo, un episodio.

    C. Vision: para una fuente VISUAL, `vision_provider` (un `ProveedorVision`
    o un doble) se usa tal cual; si no se da, se resuelve la funcion `vision`
    del almacen de proveedores (`resolver_vision`), o de `vision_config` (una
    `ConfiguracionIA`) si se inyecta. Sin proveedor admisible la corrida NO
    falla: OCR + contexto del fichero y la carencia `VISION_NO_CONFIGURADA`.

    `driver` presente = el mundo sale del GRAFO, no del fichero `--catalogo`.
    Leer no es escribir: con `apply=False` el driver solo se usa para la
    consulta de solo lectura del catalogo, y el writer sigue simulando.

    F-1/F-3. `visual_provider` y `pdf_rasterizer` existen para INYECTAR un
    doble en las pruebas. `None` (el producto) = los LOCALES del despliegue
    (`proveedor_ocr_local`, `rasterizador_local`), y solo cuando la fuente los
    necesita (`preparar_ocr`). Nunca se resuelve un proveedor externo.

    `ollama_client` presente = el extractor SEMANTICO (el medido en
    `docs/v3/12`, el mismo motor que el benchmark) corre ademas del
    determinista, con proveedor `ollama` (LLM local, permitido por la
    politica de proveedores). Todo lo que propone sale con `force_review`
    y con su proveedor y modelo en `provider_trace`: a revision humana,
    nunca a escritura. Sin cliente, la corrida es exactamente la de siempre.
    """
    # EQUIPO 6C. FAIL CLOSED lo antes posible: si el ambito es de partida y no
    # hay sesion de revelacion declarada, no se abre conexion, no se extrae y
    # no se planifica. El motor volveria a rechazarlo mas abajo
    # (`PlanContext.__post_init__`), pero para entonces ya se habria gastado
    # una corrida entera —y, con `--apply`, credenciales— en un plan que el
    # writer no podia admitir. Nunca se degrada a capa juego.
    if partida_id is not None and known_from_session is None:
        raise PipelineError(
            "scope",
            "PLAN_SESION_NO_DECLARADA: --partida exige --sesion N (la sesion "
            "de REVELACION del contenido; 0 = conocido desde el inicio). Sin "
            "ella el writer aborta con EXEC_REVELACION_NO_DECLARADA, y "
            "asumirla seria conceder una revelacion que nadie declaro."
        )
    if partida_id is None and known_from_session is not None:
        raise PipelineError(
            "scope",
            "PLAN_SESION_SIN_AMBITO: --sesion solo tiene sentido con "
            "--partida. La capa juego no esta sujeta a progresion de sesion y "
            "el valor se descartaria en silencio."
        )
    # P4. La visibilidad INICIAL la declara quien pide la ingesta (en el
    # producto, la carpeta de origen de la fuente, docs/89 §3). `None` = no
    # declarada, y entonces el writer escribe `secret` como siempre. Un valor
    # fuera del vocabulario no se degrada en silencio: se rechaza aqui, antes
    # de gastar la corrida. Quien traduce un dato desconocido a «no declarado»
    # es el adaptador que lo recibe de fuera (el handler de la cola).
    if visibility is not None and (
        not isinstance(visibility, str) or visibility not in NIVELES_INICIALES
    ):
        raise PipelineError(
            "scope",
            f"PLAN_VISIBILIDAD_INVALIDA: visibilidad inicial {visibility!r} no "
            f"admitida; debe ser una de {sorted(NIVELES_INICIALES)}."
        )
    # `profile_doc`: el perfil YA en memoria (el worker, para una carpeta de
    # juego sin perfil, `docs/89` §2). Se valida igual que uno leido de disco.
    if profile_path is None:
        if profile_doc is None:
            raise PipelineError("config", "falta el perfil del juego (ni fichero ni documento)")
        profile = profile_from_doc(profile_doc, workspace=workspace)
    else:
        profile = load_profile(profile_path, workspace=workspace)
    # EL NUCLEO GENERICO, SIEMPRE. El perfil del juego (el neutro de la
    # plantilla o uno escrito a mano) se une a la ontologia comun
    # (`generic_ontology.effective_profile`): un juego nuevo no prepara nada
    # para que el motor pueda escribir las relaciones que ya sabe leer. Antes,
    # 8 de las 14 reglas del determinista y la mayoria de las definiciones del
    # prompt semantico apuntaban a predicados que el perfil neutro no tenia, y
    # morian como `PREDICATE_NOT_IN_PROFILE`. Un perfil PROPIO conserva sus
    # restricciones de tipos y sus predicados tal cual.
    profile = effective_profile(profile)
    ws = profile.workspace
    moment = now or _utc_now()
    ingested = ingested_at or moment
    collection = collection_id or f"collection:{ws}"

    # DOS FUENTES, DOS PREGUNTAS DISTINTAS. Es el reparto que faltaba y el que
    # explica todo este carril:
    #
    #   * el CATALOGO declarado (`--catalogo`) dice COMO SE LLAMAN las cosas.
    #     Es vocabulario de identidad: sin el, el resolutor no tiene con que
    #     enlazar y todo sale provisional — y el motor manda a revision humana
    #     cualquier hecho sobre una entidad provisional (`ENTITY_PROVISIONAL`),
    #     asi que no se escribe nada. MEDIDO: con el grafo vacio y sin
    #     catalogo, 5 claims -> 3 REVIEW + 2 ABSTAIN, 0 operaciones.
    #   * el GRAFO dice QUE EXISTE de verdad, con su `version` y su
    #     `state_hash`.
    #
    # Antes solo habia la primera, tratada como si respondiera tambien a la
    # segunda. De ahi el `EXEC_TARGET_MISSING`: el fichero declaraba
    # `entity:cofradia-ambar` y el grafo no la tenia.
    #
    # Se juntan para RESOLVER, y el grafo manda cuando el mismo id esta en los
    # dos (su fila trae la version observada). Lo declarado y ausente NO entra
    # en el snapshot: sale como `CREATE_ENTITY_REQUIRED` y espera a un humano.
    declaradas = load_catalog(catalog_path)
    graph_rows: list[dict] = []
    if driver is not None:
        graph_rows = graph_catalog.catalog_rows(driver, ws, partida_id)
        entities = merge_catalogo(graph_rows, declaradas)
    else:
        entities = declaradas
    # La configuracion TIPADA del OCR del worker: la misma que lee la salud.
    ocr_config = ConfiguracionOcr.desde_entorno()
    source = build_source(path, source_kind=source_kind,
                          max_paginas=ocr_config.max_paginas)
    # C. EL CARRIL DE VISION, solo para fuentes visuales. Se resuelve ANTES de
    # decidir como se lee la fuente: con vision un manuscrito se transcribe y
    # un mapa se interpreta; sin ella, se leen como imagen (OCR + contexto).
    vision: Any = None
    vision_estado: Optional[dict] = None
    if source.source_kind in KINDS_VISUALES:
        if vision_provider is not None:
            vision = vision_provider
            vision_estado = {"funcion": "vision", "configurada": True, "motivo": None,
                             "candidatos": [], "descartes": [], "origen": "inyectado"}
        else:
            vision, vision_estado = resolver_vision(
                visibility, configuracion=vision_config,
                contexto=dict(source.payload or {}).get("contexto"),
                glosario=frozenset(
                    str(n) for e in entities
                    for n in [e.get("name"), *(e.get("aliases") or ())] if n))
        source = ajustar_tipo_visual(source, vision)
    options = IngestOptions(
        workspace=ws,
        collection_id=collection,
        ingested_at=ingested,
        game_profile=profile.profile_id,
        # C. Solo la VISION puede ser remota, y solo si `cadena.resolver` la
        # admitio: contenido publico (`player`/`reference`), externos
        # encendidos en la web y credencial. Lo reservado no llega aqui nunca
        # con un remoto. El OCR sigue siendo Tesseract local.
        allow_external_providers=bool(
            vision is not None
            and str(getattr(vision, "provider_kind", "") or "") != "local"),
        episode_target_chars=caracteres_por_episodio,
    )
    # ANTES de la corrida (F-1, F-3, F-5): una imagen o un PDF sin texto que
    # leer no produce nada que revisar, y decirlo despues de recorrer la cadena
    # seria tarde y seria un cero. Un PDF escaneado ya no se para: va al OCR.
    ocr_proveedor, ocr_rasterizador, ocr_estado = preparar_ocr(
        source, options,
        visual_provider=visual_provider, pdf_rasterizer=pdf_rasterizer,
        config=ocr_config, vision=vision)
    config = PipelineConfig(
        workspace=ws,
        collection_id=collection,
        profile=profile,
        now=moment,
        ingested_at=ingested,
        # F-1/F-3. El OCR LOCAL que `preparar_ocr` ya comprobo (o `None`).
        visual_provider=ocr_proveedor,
        pdf_rasterizer=ocr_rasterizador,
        pdf_ocr_max_pages=ocr_config.max_paginas,
        # EQUIPO 5A. `--partida` llegaba hasta aqui y se quedaba en la puerta:
        # se usaba para LEER el catalogo acotado (`catalog_rows`) y para el
        # documento de rollback, pero NUNCA entraba en la corrida, asi que el
        # plan salia sin ambito. Ese era el tramo que faltaba de la carretera.
        partida_id=partida_id,
        # EQUIPO 6C. Y con el ambito viaja su sesion de revelacion. Iban por
        # rutas distintas hasta aqui y por eso el plan de partida salia sin
        # ella: el ambito entraba en la corrida y la sesion no existia.
        known_from_session=known_from_session,
        # P4. Y su visibilidad inicial, por la misma carretera: contexto del
        # plan -> payload de cada operacion -> `visibility.stamp` del writer.
        visibility=visibility,
        # Las altas aprobadas NO entran aqui. Ni en el catalogo ni en el
        # glosario. MEDIDO: al meterlas, la cascada del resolutor cambiaba de
        # rama y los `entity_id` derivados pasaban de `entity:prov:...` a
        # `entity:new:...` entre la primera pasada y la segunda — es decir, el
        # operador aprobaba unos ids y se escribian otros, y la aprobacion
        # dejaba de cubrir lo que se escribia.
        #
        # La regla que queda: **aprobar un alta autoriza una creacion; no
        # cambia como se resuelve la identidad.** La resolucion es la misma
        # con aprobacion y sin ella (misma entrada, misma salida), y lo unico
        # que la aprobacion mueve es el SNAPSHOT, mas abajo.
        promotions=tuple(promotions),
        catalog=build_catalog(entities, ws),
        lexicon=build_lexicon(entities, profile),
        # Los TITULOS del perfil son tratamientos del juego: el resolutor los
        # recorta como variante ("<titulo> Nombre" alcanza a "Nombre"). Dato
        # del perfil, no codigo; sin titulos, solo los genericos del nucleo.
        resolution_config=replace(
            RESOLUTION_DEFAULT, honorifics=frozenset(profile.titles or ())
        ),
        # El writer solo escribe si el operador lo pidio Y hay driver. Sin
        # `--apply` sigue siendo DRY-RUN aunque la conexion exista, porque el
        # driver tambien se usa para LEER el catalogo.
        apply=bool(apply),
        writer_driver=driver if apply else None,
        operator_id=operator_id or "s9k.pipeline",
        # El gate lee de AQUI, no de `os.environ`, si el diccionario no es
        # vacio. Pasarle `{}` seria falsificar un entorno sin
        # `S9K_ALLOW_REAL_INGEST` y hacer que el APPLY se bloquease siempre
        # con `GATE_ENV_NOT_ALLOWED` — un fallo cerrado, pero por el motivo
        # equivocado. Se le pasa el entorno REAL del proceso: la declaracion
        # sigue siendo del operador, no de este modulo.
        writer_env=dict(writer_env) if writer_env is not None else dict(os.environ),
        ablation="operator_ingest",
        # EL CARRIL SEMANTICO, SOLO SI QUIEN LLAMA LO TRAE. Sin cliente la
        # configuracion es byte a byte la de antes (`NO_OLLAMA`, sin cliente).
        providers=LOCAL_WITH_OLLAMA if ollama_client is not None else NO_OLLAMA,
        ollama_client=ollama_client,
        # Un fallo del proveedor NO es contenido que revisar: se queda en los
        # diagnosticos y el informe lo declara (`OLLAMA_NO_DISPONIBLE`).
        semantic_abstain_on_failure=ollama_client is None,
    )
    case = SourceCase(
        source_id=path.name, source=source, ingest_options=options
    )
    lexicon = config.lexicon
    # El snapshot del motor arranca del catalogo: sin el, NINGUNA entidad
    # existe para el motor y todo cae por `ENTITY_NOT_IN_SNAPSHOT` aunque el
    # resolutor haya enlazado con confianza 1.0. Mismo puente que usa el runner.
    #
    # Con driver, el snapshot lleva ademas la `version`/`state_hash` OBSERVADAS
    # y las altas APROBADAS marcadas `pending_creation`, que es lo que hace que
    # el planificador emita sus `CREATE_ENTITY`.
    if driver is not None:
        # SOLO lo observado + las altas aprobadas. Lo declarado y ausente se
        # queda fuera a proposito: meterlo aqui es exactamente lo que producia
        # el `EXEC_TARGET_MISSING` — un plan anclado a entidades que el grafo
        # no tiene.
        snapshot_entities = graph_catalog.snapshot_entities(
            graph_rows, altas=approved_altas
        )
    else:
        snapshot_entities = bridge.entities_from_catalog(entities)
    # LA COLA DE REVISION SE ESCRIBE AQUI, Y POR ESO EXISTE.
    #
    # Hasta el Corte 3 esta llamada no pasaba `review_proposals_dir` y el
    # exportador de propuestas quedaba SIN LLAMADOR en el camino del producto:
    # el informe decia `REVIEW=2`, el job quedaba `complete` y `/panel/review`
    # decia «Sin propuestas visibles». El operador daba por buena una ingesta
    # cuyas ambiguedades no habia visto nunca.
    #
    # La ruta NO se deriva aqui: se pide al unico resolvedor del producto
    # (`knowledge_v3.review_paths`), que es el mismo que usa el visor para
    # leerlas. Si este modulo derivara la suya, escritor y lector podrian
    # apuntar a almacenes distintos sin un solo error.
    proposals_dir = (
        review_proposals_dir
        if review_proposals_dir is not None
        else default_proposals_dir()
    )
    # ATRIBUCION DE LA CORRIDA (Corte 4). `job_id` viene de la cola, no se
    # deriva aqui: es la MISMA identidad que el operador ve en `/panel/
    # operations`, y por eso el enlace desde el acuse a su revision puede
    # existir. Sin `job_id` (CLI a mano) no se atribuye nada y el paquete
    # conserva su forma anterior.
    review_run = {
        "job_id": job_id,
        "source_id": case.source_id,
        "exported_at": _utc_now(),
    } if job_id else None

    def _informe_de_la_corrida(res: Any, vistas: Sequence[dict], lex: Any) -> dict:
        return _run_ingest_informe(
            res, path=path, source=source, entities=vistas, profile=profile,
            lexicon=lex, now=now, driver=driver, ocr_estado=ocr_estado, ws=ws,
            vision=vision, vision_estado=vision_estado)

    if lotes is not None:
        # ESCRITURA PROGRESIVA (carril B): la MISMA cadena, por fragmentos de
        # episodios, cada uno exportado con su propia identidad para que la
        # aceptacion automatica lo escriba mientras el resto sigue. Ver
        # `por_lotes`. Sin `lotes` (CLI, pruebas, sin carril semantico) esta
        # rama no existe y la corrida es byte a byte la de siempre.
        from .por_lotes import correr_por_lotes  # noqa: PLC0415

        def _refrescar() -> tuple:
            """Lo que el grafo dice AHORA: lo aceptado de un fragmento anterior
            se enlaza en el siguiente en vez de volver a proponerse."""
            if driver is None:
                return config, snapshot_entities, entities, lexicon
            filas = graph_catalog.catalog_rows(driver, ws, partida_id)
            vistas = merge_catalogo(filas, declaradas)
            lex = build_lexicon(vistas, profile)
            cfg = dataclasses.replace(config, catalog=build_catalog(vistas, ws), lexicon=lex)
            return (cfg, graph_catalog.snapshot_entities(filas, altas=approved_altas),
                    vistas, lex)

        return correr_por_lotes(
            config=config, case=case, control=lotes, proposals_dir=proposals_dir,
            job_id=job_id, refrescar=_refrescar,
            informe=lambda res, vistas, lex: _informe_de_la_corrida(res, vistas, lex),
            utc_now=_utc_now,
        )
    result = KnowledgePipeline(config).run(
        [case],
        catalog_entities=snapshot_entities,
        review_proposals_dir=proposals_dir,
        review_run=review_run,
    )
    return _informe_de_la_corrida(result, entities, lexicon)


def _run_ingest_informe(
    result: Any, *, path: Path, source: Any, entities: Sequence[dict], profile: Any,
    lexicon: Any, now: Optional[str], driver: Any, ocr_estado: Optional[dict], ws: str,
    vision: Any = None, vision_estado: Optional[dict] = None,
) -> dict:
    """El informe de UNA corrida de la cadena (la de siempre o un fragmento)."""
    report = ingest_report(
        result,
        source_path=path,
        input_hash=input_hash_of(source),
        source_bytes=len(source.data),
        catalog_entities=entities,
        profile=profile,
        lexicon_entries=len(getattr(lexicon, "entries", ()) or ()),
        clock_read_at_boundary=now is None,
        # OBSERVADO, no supuesto: `--desde-grafo` abre driver para LEER el
        # catalogo aunque sea dry-run. El acta lo dira tal cual.
        driver_opened=driver is not None,
    )
    # Lo que el writer HIZO, publicado en el informe. `ingest_report` no lo
    # traia porque hasta ahora no habia escritura que contar; sin este bloque,
    # un APPLY exitoso y uno abortado producen actas indistinguibles.
    # F-1/F-3. Si esta corrida necesitaba o podia usar OCR, se dice si lo
    # tenia. Una fuente de texto no gana la clave.
    if ocr_estado is not None:
        report["ocr"] = dict(ocr_estado)
    # C. Lo que la vision hizo, o por que no estaba, DECLARADO. Nada de esto
    # para la corrida: son carencias, con codigo estable, que el handler
    # publica tal cual (`_carencias_publicables`).
    if vision_estado is not None:
        _declarar_vision(report, vision, vision_estado, ocr_estado, source)
    run = result.runs[0]
    # LO QUE COSTO EL MODELO Y LO QUE SE DESCARTO, POR CODIGO. Recuentos: ni
    # texto del documento ni direcciones (el detalle de cada diagnostico, que si
    # puede llevarlos, se queda en `diagnostics` y no se publica).
    if run.uso_del_modelo is not None:
        report["uso_del_modelo"] = dict(run.uso_del_modelo)
        codigos: dict = {}
        for d in run.diagnostics:
            codigos[d["code"]] = codigos.get(d["code"], 0) + 1
        report["diagnosticos_por_codigo"] = dict(sorted(codigos.items()))
    escritura = run.write_result
    # EL PAQUETE DE PROCEDENCIA, PUBLICADO. Es lo unico que el fichero de plan
    # no puede contener y sin lo cual el conocimiento se escribe con las
    # referencias de evidencia colgando. Publicarlo es lo que permite que el
    # mando de bajo nivel (`writer.cli --procedencia`) llegue al MISMO grafo:
    # la diferencia entre las dos rutas son datos, no dos implementaciones.
    # LO PROMOVIBLE Y LO PROMOVIDO, EN EL INFORME. Antes, revisar era leer:
    # el motor mandaba una relacion a REVIEW y no habia mando para promoverla.
    if run.engine_result is not None:
        report["revision"] = {
            "pendientes": promo.pending_rows(run.engine_result.decisions),
            "promociones": [dict(e) for e in run.engine_result.promotion_report],
        }
    # LA COLA DE REVISION DE ESTA CORRIDA, PUBLICADA EN EL INFORME.
    #
    # `None` cuando no se exporto: "no se exporto" y "se exporto y no habia
    # nada" son hechos distintos y el resumen del panel los dice distinto. La
    # ruta del paquete NO entra: es del servidor. Entra el NOMBRE del fichero,
    # que es content-addressed y no revela donde vive.
    exportacion = getattr(result, "review_export", None)
    report["cola_de_revision"] = None if exportacion is None else {
        "job_id": exportacion.job_id,
        "propuestas": exportacion.count,
        "proposal_ids": list(exportacion.proposal_ids),
        "paquete": exportacion.path.name,
        "workspace": exportacion.workspace,
    }
    # F-2. Los recortes de region que dejo esta corrida, y los que no pudo por
    # el tope (el handler lo dice como carencia). Solo si se exporto.
    if exportacion is not None:
        report["recortes"] = {
            "guardados": int(getattr(result, "review_crops", 0) or 0),
            "fuera_de_tope": int(getattr(result, "review_crops_over_limit", 0) or 0),
        }
    report["procedencia_paquete"] = ProvenanceBundle.of(
        source_asset=run.asset.to_dict() if run.asset else None,
        episodes=[e.to_dict() for e in run.episodes],
        fragments=[f.to_dict() for f in run.fragments],
    ).to_dict()
    # IDENTIDAD DEL APPLY, PUBLICADA Y DESGLOSADA. Un equipo anterior afirmo
    # que `apply_id` era "la misma cadena en cualquier base y tras un restore".
    # Es cierto A IGUALDAD DE PLAN -- y `plan_hash` cubre `created_at`, que sale
    # del reloj de pared. Sin `--ahora`, cada ejecucion produce un plan nuevo y
    # por tanto un `apply_id` nuevo. Aqui se dice, con las piezas a la vista,
    # en vez de dejarlo para que alguien lo descubra comparando.
    report["apply_identity"] = {
        "apply_id": run.apply_id,
        "plan_id": (run.plan.plan_id if run.plan else None),
        "plan_hash": (run.plan.plan_hash["value"] if run.plan else None),
        "snapshot_id": (run.plan.snapshot_id if run.plan else None),
        "workspace": ws,
        "partida_id": (run.plan.partida_id if run.plan else None),
        "created_at": (run.plan.created_at if run.plan else None),
        "reloj_fijado": now is not None,
        "carencia": (
            None if now is not None else
            "SIN --ahora: `created_at` sale del reloj de pared, entra en "
            "`plan_hash` y por tanto en `apply_id`. Repetir esta misma orden "
            "produce OTRO apply_id. La identidad LOGICA estable del plan es "
            "`plan_id` (no depende del reloj), pero el contrato congelado la "
            "declara NO FIRMADA, asi que no puede sostener una decision de "
            "escritura. Fija --ahora para que el apply_id sea reproducible."
        ),
    }
    if escritura is not None:
        report["write"] = {
            "outcome": escritura.outcome,
            "mode": escritura.mode,
            "codes": list(escritura.codes),
            "applied_operations": escritura.applied_operations,
            "noop_operations": escritura.noop_operations,
            # IDENTIDAD DURABLE, NO `elementId`. `created_ids` devolvia al
            # operador el `elementId` crudo de cada arista creada
            # (`cypher.create_relation` termina en `RETURN elementId(r)`),
            # mezclado con los `entity_id`/`assertion_id` de los nodos y sin
            # forma de distinguirlos. El `elementId` se regenera al restaurar
            # un dump: no identifica nada durable, y publicarlo como "id
            # creado" invita a usarlo como si lo fuera.
            "created": _creado_durable(escritura),
            # Se conserva el nombre historico, pero SOLO con ids durables: los
            # `elementId` de arista salen de aqui y viven en `created`, bajo
            # `element_id_at_write`.
            "created_ids": [
                c["identidad_durable"]["id"]
                for c in _creado_durable(escritura)
                if c["kind"] == "NODE" and c["identidad_durable"].get("id")
            ],
        }
        if escritura.rollback is not None:
            report["rollback"] = escritura.rollback.to_dict()
    if run.apply_outcome is not None:
        salida = run.apply_outcome
        report["apply"] = {
            "notes": [dict(n) for n in salida.notes],
            "dangling_fragment_ids": list(salida.dangling_fragment_ids),
        }
    if run.provenance_result is not None:
        report["provenance"] = run.provenance_result.to_dict()
    return report


def _declarar_vision(report: dict, vision: Any, estado: dict,
                     ocr_estado: Optional[dict], source: SourceInput) -> None:
    """`report["vision"]` y las carencias del carril visual (C)."""
    bloque = dict(estado)
    registro = getattr(vision, "registro", None)
    if registro is not None and hasattr(registro, "resumen"):
        bloque["uso"] = registro.resumen()
    payload = dict(source.payload or {})
    for clave in ("tipo_solicitado", "tipo_por_carpeta"):
        if payload.get(clave):
            bloque[clave] = payload[clave]
    if payload.get("contexto_origen"):
        bloque["contexto_origen"] = list(payload["contexto_origen"])
    report["vision"] = bloque
    faltas = report.setdefault("carencias", [])

    def falta(codigo: str, detalle: str) -> None:
        if not any(isinstance(f, dict) and f.get("code") == codigo for f in faltas):
            faltas.append({"code": codigo, "detail": detalle})

    if ocr_estado and ocr_estado.get("sin_texto"):
        falta(IMAGEN_SIN_TEXTO, "el OCR local leyo la imagen entera y no encontro "
                                "texto impreso")
    if vision is None:
        if estado.get("motivo") == VISION_RESERVADO_SIN_LOCAL:
            falta(VISION_RESERVADO_SIN_LOCAL,
                  "la vision solo tiene proveedores remotos y este contenido es "
                  "reservado: no sale de la infraestructura; se proceso con OCR y "
                  "el contexto del fichero")
        else:
            falta(VISION_NO_CONFIGURADA,
                  "ningun proveedor asignado a la funcion vision en "
                  "/admin/proveedores-ia; se proceso con OCR y el contexto del fichero")
        return
    if registro is not None:
        if getattr(registro, "fallidas", 0):
            falta(VISION_FALLIDA, f"{registro.fallidas} peticion(es) de vision sin "
                                  "respuesta valida de ningun proveedor")
        if getattr(registro, "formato_no_admitido", 0):
            falta(VISION_FORMATO_NO_ADMITIDO,
                  "el formato no se puede enviar a un modelo de vision (SVG); "
                  "se proceso con el contexto del fichero")


def _creado_durable(escritura: Any) -> list:
    """Lo que el APPLY creo, con IDENTIDAD DURABLE y no con `elementId`.

    DEFECTO CERRADO. `write.created_ids` publicaba al operador la lista cruda
    de `WriteResult.created_ids`, que para las ARISTAS es el `elementId(r)` que
    devuelve `cypher.create_relation`. Tres cosas mal a la vez:

    * el `elementId` se regenera al restaurar un dump -- deja de identificar
      justo durante una recuperacion, que es cuando hace falta;
    * iba mezclado con los `entity_id`/`assertion_id` de los nodos, sin ninguna
      marca que permitiera distinguir cual era cual;
    * publicado como "id creado", invita a usarlo como identidad durable, que
      es exactamente lo que el proyecto tiene escrito que NO es.

    La identidad de producto es `(workspace, entity_id)`; la de una arista, la
    tripleta `(sujeto, predicado, objeto)` dentro de su ambito. Eso es lo que
    se publica. El `elementId` se conserva bajo el nombre que le corresponde
    --`element_id_at_write`, el mismo que ya usa el documento de rollback-- y
    solo para las aristas, que es donde existe.
    """
    salida: list = []
    if escritura.rollback is None:
        return salida
    for instr in escritura.rollback.instructions:
        det = dict(instr.detail or {})
        if instr.action == "DELETE_RELATIONSHIP":
            salida.append({
                "operation_id": instr.operation_id,
                "kind": "RELATIONSHIP",
                "identidad_durable": {
                    "workspace": det.get("workspace"),
                    "subject_id": det.get("subject"),
                    "predicate": det.get("predicate"),
                    "object_id": det.get("object"),
                    "partida_id": det.get("partida_id"),
                },
                # Se conserva con el nombre que dice lo que es: dato del
                # momento de la escritura, NUNCA identidad durable.
                "element_id_at_write": det.get("element_id_at_write"),
            })
        elif instr.action == "DELETE_NODE":
            salida.append({
                "operation_id": instr.operation_id,
                "kind": "NODE",
                "identidad_durable": {
                    "workspace": det.get("workspace"),
                    "id": det.get("created_id") or instr.target_id,
                    "label": det.get("label"),
                    "partida_id": det.get("partida_id"),
                },
            })
    return salida


def _driver_factory(args: argparse.Namespace, env: Optional[dict] = None):
    """La FABRICA de driver, con las reglas de `driver_neo4j` intactas.

    La contrasena NO viaja por `argv`: se declara el CAMINO de un fichero
    privado (modo 0o600), o `-` para leerla de la entrada estandar. Este
    modulo no la ve, no la guarda y no la imprime.
    """
    config = resolve_config(
        uri=args.neo4j_uri,
        user=args.neo4j_user,
        password_file=args.neo4j_password_file,
        database=args.neo4j_database,
        env=env,
    )
    return build_driver_factory(config)


def _necesita_grafo(args: argparse.Namespace) -> bool:
    """¿Hay que abrir conexion? Leer el catalogo del grafo tambien cuenta."""
    return bool(args.desde_grafo or args.apply)


def _ledger_path(args: argparse.Namespace) -> Path:
    if args.decisiones is not None:
        return args.decisiones
    if args.out_dir is not None:
        return args.out_dir / "decisiones.json"
    raise PipelineError(
        "config",
        "no se dijo donde vive el documento de decisiones: usa --decisiones o "
        "--out-dir",
    )


def _volcar(ruta: Path, doc: Any) -> None:
    """Un documento JSON del operador, determinista y sin rutas de nadie."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _escribir_ledger(ruta: Path, ledger: entity_decisions.DecisionLedger) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(ledger.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )


def _leer_ledger(ruta: Path) -> entity_decisions.DecisionLedger:
    return entity_decisions.DecisionLedger.from_dict(
        json.loads(ruta.read_text(encoding="utf-8"))
    )


def _resoluciones(report: dict) -> list[dict]:
    """Todas las candidatas del informe, sin reagrupar.

    El criterio de reparto sigue siendo el `action` del contrato, que
    `entity_decisions.reconcile` vuelve a leer. Aqui solo se juntan las tres
    listas que `ingest_report` publico por separado.
    """
    cand = report.get("candidates") or {}
    return (
        list(cand.get("link_existing") or ())
        + list(cand.get("create_entity") or ())
        + list(cand.get("review_identity") or ())
    )


def _nombres_por_mencion(report: dict) -> dict:
    """`mention_id -> superficie`. Es el nombre que llevara un alta."""
    return {
        m["mention_id"]: m.get("surface")
        for m in (report.get("mentions") or ())
        if m.get("mention_id") and m.get("surface")
    }


def _metadatos_por_mencion(report: dict) -> dict:
    """`mention_id -> metadata`. De ahi salen el subtipo y los atributos del alta."""
    return {
        m["mention_id"]: m.get("metadata")
        for m in (report.get("mentions") or ())
        if m.get("mention_id") and isinstance(m.get("metadata"), dict)
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowledge_v3.pipeline.ingest_cli",
        description=(
            "Mete una fuente real por la cadena V3. DRY-RUN por defecto. "
            "Con --desde-grafo el catalogo se LEE del grafo en vez de un "
            "fichero; con --apply se escribe, y entonces manda el gate del "
            "writer, no esta CLI."
        ),
    )
    parser.add_argument("fichero", type=Path, nargs="?",
                        help="fuente a ingerir (.md, .txt)")
    parser.add_argument(
        "--perfil", type=Path, default=None, help="GameProfile del workspace (JSON)"
    )
    parser.add_argument(
        "--catalogo", type=Path, default=None,
        help="entidades ya existentes (JSON). Alternativa OFFLINE a "
             "--desde-grafo; si se dan las dos, manda el grafo",
    )
    parser.add_argument("--workspace", default=None, help="debe coincidir con el perfil")
    parser.add_argument("--partida", default=None, dest="partida_id",
                        help="ambito de partida; sin el, capa juego (lore)")
    # EQUIPO 6C. La sesion de REVELACION (T2) la declara quien ingiere, igual
    # que el ambito: es un dato del mundo (en que sesion se juega/se revela lo
    # que hay en la fuente) que ningun punto del software puede deducir del
    # fichero. Obligatoria con `--partida`.
    parser.add_argument("--sesion", default=None, dest="known_from_session",
                        type=int, metavar="N",
                        help="sesion de REVELACION del contenido (T2): desde "
                             "que sesion puede revelarse. Obligatoria con "
                             "--partida; 0 = conocido desde el inicio")
    parser.add_argument("--collection", default=None)
    parser.add_argument("--source-kind", default=None, help="fuerza el adaptador")
    parser.add_argument("--ahora", default=None, help="instante inyectado (ISO-8601 Z)")
    parser.add_argument("--ingerido-en", default=None, dest="ingerido_en")
    parser.add_argument(
        "--dry-run", action="store_true", default=True,
        help="no escribe en el grafo. Sigue siendo el defecto",
    )
    parser.add_argument(
        "--formato", choices=("markdown", "json", "ambos"), default="markdown",
        help="markdown = acta legible; json = informe estructurado; ambos = las dos",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=None,
        help="escribe acta.md, informe.json y decisiones.json ahi",
    )

    # -- reconciliacion contra el grafo real --------------------------------
    parser.add_argument(
        "--desde-grafo", action="store_true", dest="desde_grafo",
        help="el catalogo del workspace se LEE del grafo (solo lectura). Es "
             "lo que permite decidir que entidades existen de verdad",
    )
    parser.add_argument(
        "--decisiones", type=Path, default=None,
        help="documento de decisiones de identidad. SE ESCRIBE solo cuando la "
             "corrida abrio el grafo (--desde-grafo o --apply): el documento "
             "se reconcilia contra lo que el grafo tiene, y sin grafo no hay "
             "con que reconciliar. En una ingesta OFFLINE esta ruta no se "
             "escribe y el mando lo dice, en vez de ignorarla en silencio. "
             "Se LEE en --revisar y en el APPLY",
    )
    parser.add_argument(
        "--revisar", action="store_true",
        help="modo REVISION: no ingiere nada; aprueba altas sobre un "
             "documento de decisiones ya generado",
    )
    parser.add_argument(
        "--aprobar-alta", action="append", default=[], dest="aprobar_alta",
        metavar="ENTITY_ID",
        help="aprueba el alta de ESE entity_id. Repetible. No existe "
             "'aprobar todas': cada alta se aprueba por su id",
    )
    parser.add_argument(
        "--tipo-alta", action="append", default=[], dest="tipo_alta",
        metavar="ENTITY_ID=TIPO",
        help="declara el `entity_type` de un alta que se esta aprobando. "
             "Repetible. Hace falta cuando el resolutor no pudo inferirlo "
             "(tipico en un grafo nuevo): sin tipo, la creacion no se puede "
             "construir y el mando lo dice en vez de descartar el alta",
    )
    parser.add_argument("--revisor", default=None,
                        help="quien aprueba las altas o promueve revisiones. "
                             "Obligatorio con --revisar")
    parser.add_argument(
        "--promociones", type=Path, default=None, metavar="RUTA",
        help="documento de PROMOCIONES de revision. Se ESCRIBE en cada "
             "ingesta con lo que el motor mando a REVIEW (para que el revisor "
             "no tenga que abrir el informe.json), se edita con "
             "--revisar --promover, y se LEE en la ingesta siguiente. "
             "Con --out-dir se escribe ademas en DIR/promociones.json",
    )
    parser.add_argument(
        "--promover", action="append", default=[], dest="promover",
        metavar="CLAIM_ID",
        help="MODO REVISION: promueve ESE claim de REVIEW asumiendo sus "
             "motivos actuales. Repetible. No existe 'promover todo': cada "
             "promocion es una firma sobre unos motivos concretos, y si esos "
             "motivos cambian la firma caduca y no se aplica",
    )
    parser.add_argument(
        "--nota-promocion", default=None, dest="nota_promocion",
        help="por que se promueve. Queda en el documento y en la explicacion "
             "de la decision",
    )

    # -- escritura real ------------------------------------------------------
    parser.add_argument(
        "--apply", action="store_true",
        help="ESCRITURA REAL. Exige ademas el gate del writer: "
             "S9K_ALLOW_REAL_INGEST=1, S9K_WRITER_WORKSPACE y --operador",
    )
    parser.add_argument(
        "--rollback-out", type=Path, default=None, metavar="RUTA",
        help="donde guardar el DOCUMENTO DE ROLLBACK del apply: la poliza que "
             "`knowledge_v3.writer.cli_rollback` ejecuta para deshacerlo. Sin "
             "--out-dir, este mando no emitia ninguna y el operador tenia que "
             "extraer el plan del informe.json a mano. Con --out-dir se "
             "escribe ademas en DIR/rollback.json",
    )
    parser.add_argument("--operador", default=None, dest="operator_id",
                        help="identificador del operador que autoriza el APPLY")
    parser.add_argument("--neo4j-uri", default=None, help=f"URI del servidor ({ENV_URI})")
    parser.add_argument("--neo4j-user", default=None, help=f"usuario ({ENV_USER})")
    parser.add_argument(
        "--neo4j-password-file", default=None,
        help=f"CAMINO de un fichero privado con la contrasena, o '-' para "
             f"stdin ({ENV_PASSWORD_FILE}). NUNCA se pasa por argv.",
    )
    parser.add_argument("--neo4j-database", default=None,
                        help=f"base de datos ({ENV_DATABASE})")
    return parser


def _tipos_declarados(pares: Sequence[str]) -> dict:
    """`--tipo-alta id=Tipo` -> dict. Un par mal escrito es un ERROR de uso.

    No se acepta `id=` vacio: declarar un tipo vacio es lo mismo que no
    declararlo, y tragarselo devolveria el descarte silencioso por otra via.
    """
    tipos: dict = {}
    for par in pares:
        if "=" not in par:
            raise ValueError(f"--tipo-alta espera ENTITY_ID=TIPO, no {par!r}")
        entity_id, _, tipo = par.partition("=")
        entity_id, tipo = entity_id.strip(), tipo.strip()
        if not entity_id or not tipo:
            raise ValueError(f"--tipo-alta con id o tipo vacio: {par!r}")
        if entity_id in tipos and tipos[entity_id] != tipo:
            raise ValueError(
                f"dos tipos distintos para {entity_id}: "
                f"{tipos[entity_id]!r} y {tipo!r}"
            )
        tipos[entity_id] = tipo
    return tipos


def _promociones_path(args: argparse.Namespace) -> Path:
    if args.promociones is not None:
        return args.promociones
    if args.out_dir is not None:
        return args.out_dir / "promociones.json"
    raise PipelineError(
        "config",
        "no se dijo donde vive el documento de promociones: usa "
        "--promociones o --out-dir",
    )


def _leer_promociones(ruta: Path) -> promo.PromotionLedger:
    return promo.PromotionLedger.from_dict(
        json.loads(ruta.read_text(encoding="utf-8"))
    )


def _promover(args: argparse.Namespace) -> int:
    """Firma la promocion de unos claims en REVIEW. No abre ninguna conexion.

    La firma se ata a los motivos que el documento registro cuando la corrida
    los produjo. Aqui no se juzga nada: se comprueba que el claim esta en la
    lista de pendientes y se copian SUS motivos a la firma. Que la firma siga
    valiendo en la ingesta siguiente lo decide `engine.promotion`, comparando
    contra lo que el motor produzca entonces.
    """
    ruta = _promociones_path(args)
    if not ruta.exists():
        print(f"ERROR: no hay documento de promociones en {ruta}. Corre "
              "primero la ingesta con --out-dir o --promociones para que se "
              "genere con lo que el motor mando a REVIEW", file=sys.stderr)
        return exit_codes.EXIT_USAGE
    doc = _leer_promociones(ruta)
    pendientes = {p["claim_id"]: p for p in doc.pending}
    ya = doc.by_claim()
    incompletos = sorted(
        c for c in args.promover
        if c in pendientes and not pendientes[c].get("promovible", True)
    )
    if incompletos:
        for c in incompletos:
            print(f"ERROR: {c} no es promovible: le falta "
                  f"{pendientes[c]['no_promovible_por']}. Un ACCEPT sobre un "
                  "claim incompleto no valida contra el contrato congelado",
                  file=sys.stderr)
        return exit_codes.EXIT_USAGE
    desconocidos = sorted(set(args.promover) - set(pendientes))
    if desconocidos:
        print(f"ERROR: estos claims no estan pendientes de revision en "
              f"{ruta}: {desconocidos}. Pendientes: {sorted(pendientes)}",
              file=sys.stderr)
        return exit_codes.EXIT_USAGE
    ahora = _utc_now()
    nuevas = []
    for claim_id in sorted(set(args.promover)):
        if claim_id in ya:
            continue
        nuevas.append(promo.ClaimPromotion(
            claim_id=claim_id,
            reason_codes=tuple(pendientes[claim_id]["reason_codes"]),
            promoted_by=args.revisor,
            promoted_at=ahora,
            note=args.nota_promocion or "",
        ))
    doc.promotions = list(doc.promotions) + nuevas
    _volcar(ruta, doc.to_dict())
    print(json.dumps({
        "documento": str(ruta),
        "revisor": args.revisor,
        "promovidas_ahora": [p.claim_id for p in nuevas],
        "ya_promovidas": sorted(set(args.promover) & set(ya)),
        "pendientes_sin_promover": sorted(set(pendientes) - {p.claim_id for p in doc.promotions}),
        "totals": doc.to_dict()["totals"],
    }, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _modo_revision(args: argparse.Namespace) -> int:
    """Aprueba altas. No abre ninguna conexion y no toca el grafo."""
    if not args.revisor:
        print("ERROR: --revisar exige --revisor: una aprobacion sin revisor no "
              "es una aprobacion", file=sys.stderr)
        return exit_codes.EXIT_USAGE
    try:
        tipos = _tipos_declarados(args.tipo_alta)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exit_codes.EXIT_USAGE
    # PROMOCION DE REVISIONES. Es la salida que `REVIEW` no tenia: hasta
    # ahora `--aprobar-alta` solo aprobaba altas de ENTIDAD y una relacion en
    # revision no tenia ningun mando que la moviera.
    if args.promover:
        return _promover(args)
    ruta = _ledger_path(args)
    ledger = _leer_ledger(ruta)
    try:
        nuevo = entity_decisions.approve(
            ledger, args.aprobar_alta, reviewer=args.revisor, at=_utc_now(),
            entity_types=tipos,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exit_codes.EXIT_USAGE
    # EQUIPO 5A. Se avisa AQUI, cuando el revisor todavia esta mirando, de las
    # altas que aprobo y no podran crearse por falta de tipo. Descubrirlo en
    # el apply siguiente es tarde, y descubrirlo nunca era el defecto.
    sin_tipo = sorted(
        str(d.entity_id) for d in nuevo.aprobadas
        if d.entity_id and not d.entity_type
    )
    _escribir_ledger(ruta, nuevo)
    print(json.dumps(
        {
            "documento": str(ruta),
            "revisor": args.revisor,
            "aprobadas_ahora": sorted(args.aprobar_alta),
            "aprobadas_sin_tipo": sin_tipo,
            "totals": nuevo.to_dict()["totals"],
            "pendientes": sorted(
                str(d.entity_id) for d in nuevo.pendientes
                if d.decision == entity_decisions.CREATE_ENTITY_REQUIRED
            ),
        },
        ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _rc_del_desenlace(report: dict) -> int:
    """`rc` de la corrida, derivado del DESENLACE resuelto de la corrida.

    DEFECTO CERRADO (equipo 5C). Esta funcion decia antes: "sin bloque `write`
    no hubo writer, la corrida es una ingesta que produjo su informe y eso es
    un exito (0)". Es cierto en dry-run y **falso bajo `--apply`**: un
    `--apply --operador ... --desde-grafo` cuya cadena paraba antes del writer
    (`SIN_PLAN`, `CADENA_DETENIDA`) publicaba un acta honesta que decia
    `SIN_RESULTADO_DE_ESCRITURA` ... y salia `0`, con el grafo intacto. Un
    runner desatendido no podia distinguir ese APPLY fallido de uno aplicado.

    Ahora el desenlace se RESUELVE primero -- cruzando lo que el usuario pidio
    (`run.writer_mode`, que es el modo PEDIDO, no el ejecutado) con lo que
    ocurrio -- y el `rc` sale de ese desenlace. `describe_outcome` publica la
    frase a partir de la MISMA cadena, asi que acta y `rc` no pueden divergir.

    Lo que NO se hace, a proposito: `operaciones == 0 -> error`. Un `--apply`
    repetido sobre conocimiento ya escrito da 0 operaciones y es un EXITO
    (`NOOP_IDEMPOTENT`); esa regla simplista romperia la idempotencia.
    """
    modo_pedido = (report.get("run") or {}).get("writer_mode")
    escritura = report.get("write")
    desenlace = exit_codes.resolve_run_outcome(modo_pedido, escritura)
    return exit_codes.exit_code_for_run(
        desenlace,
        (escritura or {}).get("codes") or (),
        requested_mode=modo_pedido,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.revisar:
        try:
            return _modo_revision(args)
        except (PipelineError, ValueError, OSError, json.JSONDecodeError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return exit_codes.EXIT_USAGE

    if args.fichero is None or args.perfil is None:
        parser.error("hace falta el fichero a ingerir y --perfil")
    # Las dos declaraciones que nadie puede poner por el operador se exigen
    # ANTES de abrir conexion: gastar credenciales y una sesion en un APPLY
    # que ya no puede autorizarse no aporta nada, y deja el fallo detras de un
    # error de red que lo tapa.
    if args.apply and not args.operator_id:
        parser.error("--apply exige --operador: el gate del writer rechaza un "
                     "APPLY sin operador identificado")
    if args.apply and (args.decisiones is None or not args.decisiones.exists()):
        parser.error(
            "--apply exige --decisiones apuntando a un documento de decisiones "
            "REVISADO. Sin el no hay constancia de que nadie haya aprobado las "
            "altas de entidad que se van a escribir"
        )

    driver = None
    ledger = None
    try:
        if _necesita_grafo(args):
            try:
                factory = _driver_factory(args)
            except DriverConfigError as exc:
                # Falla CERRADO y sin secreto en el mensaje. No se degrada a
                # dry-run offline en silencio: si el operador pidio leer el
                # grafo, seguir con un catalogo de fichero seria contestar
                # otra pregunta.
                print(f"ERROR [conexion]: {exc}", file=sys.stderr)
                return exit_codes.EXIT_USAGE
            driver = factory()

        aprobadas: list[dict] = []
        ledger_previo = None
        if args.decisiones is not None and args.decisiones.exists():
            ledger_previo = _leer_ledger(args.decisiones)
            if args.apply:
                # Falla CERRADO: con altas sin aprobar no se escribe nada.
                entity_decisions.require_reviewed(ledger_previo)
            aprobadas = entity_decisions.approved_snapshot_entities(ledger_previo)

        promociones: list = []
        if args.promociones is not None and args.promociones.exists():
            promociones = list(_leer_promociones(args.promociones).promotions)

        report = run_ingest(
            args.fichero,
            profile_path=args.perfil,
            catalog_path=args.catalogo,
            workspace=args.workspace,
            collection_id=args.collection,
            now=args.ahora,
            ingested_at=args.ingerido_en,
            source_kind=args.source_kind,
            driver=driver,
            partida_id=args.partida_id,
            known_from_session=args.known_from_session,
            approved_altas=aprobadas,
            promotions=promociones,
            apply=bool(args.apply),
            operator_id=args.operator_id,
        )

        if driver is not None:
            filas = graph_catalog.catalog_rows(driver, report["run"]["workspace"],
                                               args.partida_id)
            ledger = entity_decisions.reconcile(
                resolutions=_resoluciones(report),
                graph_entity_ids=graph_catalog.entity_ids(filas),
                workspace=report["run"]["workspace"],
                source_path=str(args.fichero),
                partida_id=args.partida_id,
                generated_at=report["run"]["now"],
                names_by_mention=_nombres_por_mencion(report),
                # EQUIPO 8A. La superficie de la mencion ya no basta para
                # nombrar una entidad: cuando el mundo (grafo + `--catalogo`)
                # conoce esa identidad, el nombre y los alias salen de ahi.
                catalog_by_entity=identidades_por_entidad(
                    merge_catalogo(filas, load_catalog(args.catalogo))
                ),
                # Subtipo y atributos de las menciones: viajan con el alta
                # aprobada hasta el `CREATE_ENTITY` del `--apply`, igual que
                # en la ruta de sellado y aceptacion automatica.
                metadata_by_mention=_metadatos_por_mencion(report),
            )
            # Una revision previa no se pierde al reingerir: lo aprobado sigue
            # aprobado si la decision sigue siendo la misma alta pendiente.
            if ledger_previo is not None and ledger_previo.aprobadas:
                pendientes_ahora = {p.entity_id for p in ledger.pendientes}
                # DEDUPLICADO: varias menciones distintas pueden resolver a la
                # MISMA entidad, asi que el mismo id aparece varias veces entre
                # las aprobadas. Aprobarlo dos veces fallaba con "no es un alta
                # pendiente" — la primera pasada ya lo habia dejado aprobado.
                ya = sorted({
                    d.entity_id for d in ledger_previo.aprobadas
                    if d.entity_id in pendientes_ahora
                })
                if ya:
                    quien = next(
                        (d.approved_by for d in ledger_previo.aprobadas
                         if d.entity_id in ya and d.approved_by), "revision-previa")
                    cuando = next(
                        (d.approved_at for d in ledger_previo.aprobadas
                         if d.entity_id in ya and d.approved_at), _utc_now())
                    # EQUIPO 5A. El tipo que el revisor declaro vive en el
                    # ledger ANTERIOR; la reconciliacion lo acaba de
                    # regenerar desde las resoluciones, donde vuelve a ser
                    # `None`. Sin arrastrarlo, reingerir borraba el dato que
                    # una persona habia aportado y el alta volvia a caerse.
                    tipos_previos = {
                        d.entity_id: d.entity_type
                        for d in ledger_previo.aprobadas
                        if d.entity_id in ya and d.entity_type
                    }
                    ledger = entity_decisions.approve(
                        ledger, ya, reviewer=quien, at=cuando,
                        entity_types=tipos_previos)
            report["entity_decisions"] = ledger.to_dict()
            report.setdefault("carencias", []).extend(graph_catalog.carencias(filas))

    except entity_decisions.AltaNoAprobada as exc:
        print(f"ERROR [altas]: {exc}", file=sys.stderr)
        return exit_codes.EXIT_ALTAS_NOT_APPROVED
    except entity_decisions.AltaAprobadaSinTipo as exc:
        # Mismo rc que "altas sin aprobar" y por la misma razon de producto:
        # hay altas que una persona tiene que atender antes de que se escriba
        # nada. No es un desenlace nuevo del writer; es la misma puerta.
        print(f"ERROR [altas]: {exc}", file=sys.stderr)
        return exit_codes.EXIT_ALTAS_NOT_APPROVED
    except PipelineError as exc:
        print(f"ERROR [{exc.stage}]: {exc}", file=sys.stderr)
        return exit_codes.EXIT_USAGE
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return exit_codes.EXIT_USAGE
    finally:
        if driver is not None:
            driver.close()

    acta = to_markdown(report)
    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / "acta.md").write_text(acta, encoding="utf-8")
        (args.out_dir / "informe.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"acta:    {args.out_dir / 'acta.md'}")
        print(f"informe: {args.out_dir / 'informe.json'}")
        # EL PLAN SELLADO, COMO FICHERO. El unico mando que emitia poliza
        # (`writer.cli --rollback-out`) exige un fichero de plan que NADIE
        # producia: un supervisor tuvo que extraerlo del informe.json a mano.
        # Ahora sale solo, y es el mismo documento que el writer verifica.
        if report.get("plan") is not None:
            _volcar(args.out_dir / "plan.json", report["plan"])
            print(f"plan:    {args.out_dir / 'plan.json'}")
        # EL PAQUETE DE PROCEDENCIA. Es lo que el plan no puede llevar dentro y
        # lo que hace que `writer.cli --procedencia` alcance el MISMO grafo.
        if report.get("procedencia_paquete") is not None:
            _volcar(args.out_dir / "procedencia.json",
                    report["procedencia_paquete"])
            print(f"procedencia: {args.out_dir / 'procedencia.json'}")
    # EL DOCUMENTO DE PROMOCIONES, SIEMPRE. Es lo que hace que revisar deje de
    # ser leer: sale con los claims que el motor mando a REVIEW y sus motivos,
    # listo para `--revisar --promover`. No hace falta grafo: la revision de
    # claims es una decision sobre lo que el motor dijo, no sobre el grafo.
    revision = report.get("revision") or {}
    destinos_promo: list = []
    if args.promociones is not None:
        destinos_promo.append(args.promociones)
    if args.out_dir is not None and args.promociones is None:
        destinos_promo.append(args.out_dir / "promociones.json")
    for destino in destinos_promo:
        previas = []
        if destino.exists():
            try:
                previas = list(_leer_promociones(destino).promotions)
            except (ValueError, json.JSONDecodeError) as exc:
                # Falla CERRADO: no se pisa un documento que no se entiende.
                print(f"ERROR [promociones]: {destino} ilegible: {exc}",
                      file=sys.stderr)
                return exit_codes.EXIT_USAGE
        doc = promo.PromotionLedger(
            workspace=report["run"]["workspace"],
            partida_id=args.partida_id,
            source_path=str(args.fichero),
            generated_at=report["run"]["now"],
            promotions=previas,
            pending=revision.get("pendientes") or [],
        )
        _volcar(destino, doc.to_dict())
        print(f"promociones: {destino} "
              f"({len(doc.pending)} en REVIEW, {len(doc.promotions)} promovidas)")
    for entrada in revision.get("promociones") or []:
        print(f"promocion[{entrada['code']}] {entrada['claim_id']}: "
              f"{entrada['detail']}")
    for fila in revision.get("pendientes") or []:
        marca = "" if fila.get("promovible", True) else \
            f" [NO PROMOVIBLE: falta {','.join(fila['no_promovible_por'])}]"
        print(f"  REVISION PENDIENTE {fila['claim_id']} "
              f"({fila['predicate']} conf={fila['confidence']:.3f}) "
              f"{','.join(fila['reason_codes'])}{marca}")

    if ledger is None and args.decisiones is not None:
        # Antes esto no se decia: el operador pasaba --decisiones RUTA en una
        # ingesta offline, el fichero no aparecia nunca y la ayuda afirmaba
        # que "se escribe en la ingesta".
        print(f"decisiones: NO SE ESCRIBE {args.decisiones}: esta corrida no "
              "abrio el grafo (hace falta --desde-grafo o --apply para poder "
              "reconciliar las decisiones contra lo que el grafo tiene)",
              file=sys.stderr)
    if ledger is not None:
        destino = _ledger_path(args)
        _escribir_ledger(destino, ledger)
        print(f"decisiones: {destino}")
        print(json.dumps(ledger.to_dict()["totals"], ensure_ascii=False,
                         sort_keys=True))
        for d in ledger.pendientes:
            if d.decision == entity_decisions.CREATE_ENTITY_REQUIRED:
                print(f"  ALTA PENDIENTE {d.entity_id} ({d.entity_type}) "
                      f"{','.join(d.reason_codes)}")
    # LA POLIZA DEL APPLY. Un apply que escribe y no publica como deshacerlo
    # deja al operador con conocimiento en el grafo y sin documento de
    # reversion -- que es justo lo que la ruta de operador existe para evitar.
    destinos_rollback = []
    if args.rollback_out is not None:
        destinos_rollback.append(args.rollback_out)
    if args.out_dir is not None:
        destinos_rollback.append(args.out_dir / "rollback.json")
    doc_rollback = report.get("rollback")
    for destino in destinos_rollback:
        if doc_rollback is None:
            print(f"rollback: SIN DOCUMENTO ({destino} no se escribe): "
                  "esta corrida no aplico nada", file=sys.stderr)
            continue
        # NUNCA se pisa una poliza existente con un documento SIN
        # instrucciones: repetir un apply es un no-op idempotente y su
        # documento va vacio; escribirlo encima borraria la unica forma de
        # deshacer lo que se aplico la primera vez. Misma regla que
        # `writer.cli.save_rollback`, y por la misma razon.
        if destino.exists() and not (doc_rollback.get("instructions") or []):
            print(f"rollback: SE CONSERVA la poliza previa en {destino} (el "
                  "documento nuevo no trae instrucciones)")
            continue
        _volcar(destino, doc_rollback)
        print(f"rollback: {destino} "
              f"({len(doc_rollback.get('instructions') or [])} instrucciones)")
    if args.apply and report.get("apply_identity"):
        print("apply_identity: " + json.dumps(
            report["apply_identity"], ensure_ascii=False, sort_keys=True))
    if args.apply and report.get("apply"):
        for nota in report["apply"]["notes"]:
            print(f"apply[{nota['code']}] {nota['detail']}")
        if report["apply"]["dangling_fragment_ids"]:
            print("apply: REFERENCIAS COLGANTES -> "
                  + ", ".join(report["apply"]["dangling_fragment_ids"]),
                  file=sys.stderr)
    if args.apply and report.get("write"):
        print("write: " + json.dumps(report["write"], ensure_ascii=False,
                                     sort_keys=True))

    # EL DESENLACE MANDA EL `rc`. Antes esta funcion salia 0 pasara lo que
    # pasara con la escritura: un APPLY que el gate BLOQUEO (0 operaciones,
    # grafo intacto) y uno que la admision RECHAZO salian igual que un APPLY
    # aplicado. Un runner desatendido leia exito donde no se escribio nada --
    # y la inconsistencia era interna, porque quitar `--operador` si daba 2.
    #
    # `exit_code_for_outcome` es la MISMA funcion que da la frase del acta
    # (`describe_outcome`), asi que texto y codigo no pueden divergir.
    rc = _rc_del_desenlace(report)

    if args.out_dir is not None:
        return rc

    if args.formato in ("json", "ambos"):
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if args.formato in ("markdown", "ambos"):
        print(acta)
    return rc


if __name__ == "__main__":  # pragma: no cover
    # H-1 (ronda 2): CLI que puede crear/escribir estado del servicio -> root se rechaza
    # (rc 4 + comando canonico) ANTES de tocar nada. Gate: test_h06_h08_cli_root.py.
    from ..service_state import reject_root_cli  # noqa: E402
    reject_root_cli('ingest')
    raise SystemExit(main())
