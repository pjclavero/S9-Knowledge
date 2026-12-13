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

Una pagina que el OCR tampoco lee (en blanco, ilegible, o pdftoppm no la
dibuja) sigue siendo un episodio pendiente `NO_NATIVE_TEXT`, ahora con el
diagnostico del OCR en `ocr_diagnostic`, y se sigue declarando en
`pdf_pages_pending_recognition`. Las paginas con texto nativo NO pasan por OCR.
Sin proveedor o sin rasterizador el adaptador hace exactamente lo de antes.
"""
from __future__ import annotations

import io
import subprocess
from dataclasses import dataclass
from typing import Any, Optional

from .. import errors
from ..base import (
    AdapterOutput,
    EpisodeDraft,
    IngestOptions,
    Provider,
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
)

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


@dataclass(frozen=True)
class NativeTextProbe:
    """Lo que una lectura previa sabe de un PDF antes de procesarlo.

    `first_page` es la primera pagina con texto nativo (desde 1) o `None`.
    `unreadable_pages` son las paginas que pypdf no pudo leer HASTA esa (si no
    hay ninguna con texto, todas las ilegibles). `text_outside_pages` solo se
    calcula cuando `first_page` es `None`.
    """

    first_page: Optional[int]
    pages: int
    unreadable_pages: tuple[int, ...] = ()
    text_outside_pages: bool = False


def probe_native_text(
    data: bytes, *, min_chars: int = MIN_NATIVE_CHARS, where: str = "PDF"
) -> NativeTextProbe:
    """Busca la primera pagina con texto nativo. Se PARA en cuanto la encuentra.

    Existe para que la ingesta pueda decir ANTES de gastar la corrida que un
    PDF no tiene texto: sin esto, un PDF escaneado recorria la cadena entera y
    terminaba «bien» con cero menciones. Con un PDF normal mira una o dos
    paginas; solo recorre el documento entero cuando no hay texto en ninguna.

    Mismo criterio y misma llamada que `PdfAdapter.extract` (`extract_text` y
    el umbral `min_chars`), y la misma tolerancia: una pagina que no se puede
    leer se anota y se sigue. Levanta `NormalizationError` si el PDF no se
    puede abrir (`CORRUPT_SOURCE`, `EMPTY_SOURCE`) o pide contrasena
    (`PASSWORD_REQUIRED`).
    """
    reader = _open_reader(data, where)
    total = len(reader.pages)
    if not total:
        raise errors.NormalizationError(errors.EMPTY_SOURCE, f"{where} no tiene paginas")
    ilegibles: list[int] = []
    for index in range(total):
        try:
            text = reader.pages[index].extract_text() or ""
        except SERVER_FAILURES:
            raise
        except Exception:  # noqa: BLE001 - la pagina, no el documento
            ilegibles.append(index + 1)
            continue
        if len(text.strip()) >= min_chars:
            return NativeTextProbe(index + 1, total, tuple(ilegibles))
    return NativeTextProbe(None, total, tuple(ilegibles), _text_outside_pages(reader))


def first_page_with_native_text(
    data: bytes, *, min_chars: int = MIN_NATIVE_CHARS, where: str = "PDF"
) -> Optional[int]:
    """Numero (desde 1) de la primera pagina con texto nativo, o `None`."""
    return probe_native_text(data, min_chars=min_chars, where=where).first_page


class PdfAdapter(SourceAdapter):
    """`PDF`: extraccion de texto por pagina; sin texto -> pendiente de OCR."""

    name = "knowledge_v3.multimodal.adapters.pdf"
    source_kinds = ("PDF",)
    mime_types = ("application/pdf",)
    extensions = (".pdf",)
    is_stub = False

    min_native_chars = MIN_NATIVE_CHARS

    def __init__(self, ocr_provider: Optional[Any] = None,
                 rasterizer: Optional[Any] = None) -> None:
        #: F-3. Los dos o ninguno: sin rasterizador no hay imagen que leer, y
        #: sin proveedor no hay quien la lea.
        self.ocr_provider = ocr_provider
        self.rasterizer = rasterizer

    @property
    def ocr_enabled(self) -> bool:
        return self.ocr_provider is not None and self.rasterizer is not None

    def _ocr_page(
        self, source: SourceInput, options: IngestOptions, page: int,
        results: list[VisualResult],
    ) -> tuple[Optional[EpisodeDraft], Optional[str]]:
        """Pagina sin texto nativo -> `(episodio OCR_TEXT, None)` o `(None, diagnostico)`.

        Un fallo de ESTA pagina (no se puede dibujar, el OCR falla o no ve
        texto) devuelve su diagnostico y el documento sigue. Los fallos del
        servidor y la violacion de politica suben.
        """
        try:
            png = self.rasterizer.rasterize(source.data, page)
        except SERVER_FAILURES:
            raise
        except Exception as exc:  # noqa: BLE001 - la pagina, no el documento
            return None, f"OCR_PAGINA_NO_RASTERIZABLE:{type(exc).__name__}"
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
        except (subprocess.SubprocessError, OSError) as exc:
            return None, f"OCR_FALLIDO:{type(exc).__name__}"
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
        episode = _episode_from_result(result, region)
        if not episode.text:
            return None, str(result.metadata.get("diagnostic") or "OCR_NO_TEXT_DETECTED")
        results.append(result)
        return episode, None

    @staticmethod
    def _ocr_step(results: list[VisualResult]) -> dict:
        first = results[0]
        provider = {
            "local": Provider.LOCAL,
            "ollama": Provider.OLLAMA,
        }.get(first.provider, Provider.EXTERNAL)
        return provider_step(
            STEP_VISION, provider, first.name, first.version,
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
        ocr_results: list[VisualResult] = []
        ocr_pages: list[int] = []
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

        episodes: list[EpisodeDraft] = []
        with_text = 0
        pending: list[int] = []
        unreadable: list[int] = []
        for index, page in enumerate(pages, start=1):
            try:
                text = page.extract_text() or ""
            except SERVER_FAILURES:
                raise
            except Exception as exc:  # noqa: BLE001 - la pagina, no el documento
                unreadable.append(index)
                episodes.append(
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
                )
                continue
            if len(text.strip()) >= self.min_native_chars:
                with_text += 1
                episodes.extend(episodes_from_text(join_wrapped_lines(text), page=index))
            else:
                ocr_diagnostic = None
                if self.ocr_enabled:
                    ocr_episode, ocr_diagnostic = self._ocr_page(
                        source, options, index, ocr_results)
                    if ocr_episode is not None:
                        ocr_pages.append(index)
                        episodes.append(ocr_episode)
                        continue
                pending.append(index)
                episodes.append(
                    EpisodeDraft(
                        modality="IMAGE",
                        text=None,
                        page=index,
                        bbox={**FULL_PAGE_BBOX, "page": index},
                        quality=pending_quality(NO_NATIVE_TEXT),
                        metadata={
                            "pending_reason": "NO_NATIVE_TEXT",
                            "next_adapters": ["OCR_TEXT", "HTR_TEXT", "IMAGE_DESCRIPTION"],
                            "native_characters": len(text.strip()),
                        },
                    )
                )
                if ocr_diagnostic is not None:
                    # El OCR SI se intento y no leyo nada: se dice por que,
                    # para no confundirla con una pagina que nadie miro.
                    episodes[-1].metadata["ocr_diagnostic"] = ocr_diagnostic

        if len(unreadable) == len(pages):
            # NI UNA pagina se pudo leer: eso ya no es «una pagina rota», es un
            # documento que no se puede leer, y se dice como tal.
            raise errors.NormalizationError(
                errors.CORRUPT_SOURCE,
                f"{source.original_name}: ninguna de sus {len(pages)} paginas se puede leer",
            )

        trace_steps = [self.local_step(["episodes", "text", "page", "evidence_fragments"])]
        report: dict[str, Any] = {
            "pdf_pages": len(pages),
            "pdf_pages_with_native_text": with_text,
            "pdf_pages_pending_recognition": pending,
            "pdf_pages_unreadable": unreadable,
        }
        if self.ocr_enabled:
            # Solo cuando habia OCR: sin el, el informe queda como antes.
            report["pdf_pages_ocr"] = ocr_pages
            if ocr_results:
                trace_steps.insert(0, self._ocr_step(ocr_results))
        return AdapterOutput(
            source_kind="PDF",
            mime_type="application/pdf",
            episodes=episodes,
            trace_steps=trace_steps,
            report=report,
        )
