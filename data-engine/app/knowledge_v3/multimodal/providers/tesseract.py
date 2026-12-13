"""Local Tesseract OCR provider using its positional TSV output.

F-1. LO QUE ESTE PROVEEDOR HACE ANTES DE LEER
--------------------------------------------
* PAGINAS DE UNA IMAGEN. Un TIFF o un WebP pueden traer varios fotogramas:
  cada uno es una PAGINA. La peticion dice cual con `region.page` (desde 1);
  en una imagen de un solo fotograma la pagina no selecciona nada.
* ORIENTACION. Se aplica la orientacion EXIF (`ImageOps.exif_transpose`)
  ANTES de recortar y leer: la caja se mide sobre la imagen tal como se ve,
  que es la que el revisor tiene delante. Una foto de movil con
  `Orientation=6` se lee derecha.
* TAMANO. Por encima de `max_pixeles` (`S9K_OCR_MAX_MEGAPIXELES`) la imagen NO
  se abre: es una bomba de descompresion o un escaneo absurdo, y se dice con
  el diagnostico `OCR_IMAGEN_DEMASIADO_GRANDE`. Por debajo, si el lado largo
  pasa de `LADO_MAXIMO_OCR`, se REDUCE antes de leer; las cajas salen
  normalizadas [0,1] sobre lo que se leyo, asi que su proyeccion sobre la
  imagen original no cambia.
* FALLOS. Un Tesseract que falla o agota su plazo es un fallo de ESA pagina:
  vuelve como resultado sin texto con su diagnostico (`OCR_FALLIDO`,
  `OCR_TIEMPO_AGOTADO`), nunca como «no hay texto».

Cada resultado lleva en `metadata` el tamano de la pagina leida
(`image_width`, `image_height`, en pixeles y ya orientada): es el marco sobre
el que la ficha de revision pinta la region con su proporcion real.
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from ...ocr_config import (
    CODIGOS_DE_IDIOMA,
    DEFECTO_MAX_MEGAPIXELES,
    codigo_tesseract,
    idiomas_instalados,
)
from ..adapters.visual import (
    MODE_OCR,
    VisualRequest,
    VisualResult,
    VisualTextSpan,
)
from . import _proceso

#: Diagnosticos de una lectura sin texto. `OCR_NO_TEXT_DETECTED` es el UNICO que
#: significa «se leyo y no hay texto»; el resto son FALLOS de la lectura.
OCR_NO_TEXT_DETECTED = "OCR_NO_TEXT_DETECTED"
OCR_UNREADABLE_IMAGE = "OCR_UNREADABLE_IMAGE"
OCR_IMAGEN_DEMASIADO_GRANDE = "OCR_IMAGEN_DEMASIADO_GRANDE"
OCR_FALLIDO = "OCR_FALLIDO"
OCR_TIEMPO_AGOTADO = "OCR_TIEMPO_AGOTADO"

#: Lado largo maximo que se entrega a Tesseract. Un A4 a 300 ppp mide 3508 px;
#: por encima solo se gana tiempo y memoria, no letras.
LADO_MAXIMO_OCR = 5000



#: F-1, P3. ¿Hay en la imagen algo que NO es el texto leido (un dibujo, un
#: mapa, un sello)? Se mide, no se supone: la region se parte en una rejilla de
#: `REJILLA` x `REJILLA` celdas; una celda tiene TINTA si su pixel mas oscuro
#: baja de `UMBRAL_DE_TINTA`, y es tinta FUERA DEL TEXTO si no la toca ninguna
#: caja de palabra que el OCR haya leido. La fraccion de esas celdas va en
#: `metadata["non_text_ink"]`; el adaptador de imagen declara contenido visual
#: sin interpretar solo por encima de `visual.UMBRAL_CONTENIDO_NO_TEXTUAL`.
REJILLA = 32
UMBRAL_DE_TINTA = 128
#: Solo las palabras leidas con esta confianza cuentan como texto: lo que
#: Tesseract «lee» encima de un dibujo sale con confianza baja.
CONFIANZA_DE_TEXTO = 0.6


def _celdas_con_tinta(imagen: Any) -> set[tuple[int, int]]:
    gris = imagen.convert("L")
    ancho, alto = gris.size
    celdas: set[tuple[int, int]] = set()
    for fila in range(REJILLA):
        for columna in range(REJILLA):
            caja = (ancho * columna // REJILLA, alto * fila // REJILLA,
                    max(ancho * (columna + 1) // REJILLA, ancho * columna // REJILLA + 1),
                    max(alto * (fila + 1) // REJILLA, alto * fila // REJILLA + 1))
            minimo = gris.crop(caja).getextrema()[0]
            if minimo < UMBRAL_DE_TINTA:
                celdas.add((columna, fila))
    return celdas


def tinta_fuera_del_texto(celdas: set[tuple[int, int]], tokens: list["_Token"],
                          region_bbox: dict[str, Any]) -> float:
    """Fraccion de celdas con tinta que ninguna palabra leida toca (0..1)."""
    if not celdas:
        return 0.0
    rx, ry = float(region_bbox["x"]), float(region_bbox["y"])
    rw, rh = float(region_bbox["width"]), float(region_bbox["height"])
    cubiertas: set[tuple[int, int]] = set()
    for token in tokens:
        if token.confidence < CONFIANZA_DE_TEXTO:
            continue
        b = token.bbox
        c0 = int((float(b["x"]) - rx) / rw * REJILLA)
        c1 = int((float(b["x"]) + float(b["width"]) - rx) / rw * REJILLA)
        f0 = int((float(b["y"]) - ry) / rh * REJILLA)
        f1 = int((float(b["y"]) + float(b["height"]) - ry) / rh * REJILLA)
        for columna in range(max(0, c0), min(REJILLA - 1, c1) + 1):
            for fila in range(max(0, f0), min(REJILLA - 1, f1) + 1):
                cubiertas.add((columna, fila))
    return round(len(celdas - cubiertas) / float(REJILLA * REJILLA), 4)


class TesseractNotAvailable(RuntimeError):
    """The configured local Tesseract executable cannot be found."""


class _UnreadableImage(ValueError):
    pass


class _ImagenDemasiadoGrande(ValueError):
    pass


def find_tesseract(configured: str | os.PathLike[str] | None = None) -> str | None:
    """Ruta de Tesseract. DECLARADA = solo esa (no se sustituye en silencio).

    Sin declarar, la variable historica `S9K_TESSERACT_CMD` y el PATH. El
    producto declara siempre la ruta que resolvio `ocr_config.ConfiguracionOcr`.
    """
    if configured:
        return str(Path(configured)) if Path(configured).is_file() else None
    candidates = [
        os.environ.get("S9K_TESSERACT_CMD"),
        shutil.which("tesseract"),
        str(Path.cwd() / ".tools" / "Tesseract-OCR" / "tesseract.exe"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    return None


def _normalized_bbox(
    row: dict[str, str],
    width: int,
    height: int,
    region_bbox: dict[str, Any],
) -> dict[str, float]:
    local_x = int(row["left"]) / width
    local_y = int(row["top"]) / height
    local_width = int(row["width"]) / width
    local_height = int(row["height"]) / height
    region_x = float(region_bbox["x"])
    region_y = float(region_bbox["y"])
    region_width = float(region_bbox["width"])
    region_height = float(region_bbox["height"])
    return {
        "x": region_x + local_x * region_width,
        "y": region_y + local_y * region_height,
        "width": local_width * region_width,
        "height": local_height * region_height,
    }


@dataclass(frozen=True)
class _Token:
    text: str
    confidence: float
    bbox: dict[str, float]
    line_key: tuple[int, int, int, int]


def _tokens_from_tsv(
    tsv: str,
    *,
    image_width: int,
    image_height: int,
    region_bbox: dict[str, Any],
) -> list[_Token]:
    tokens: list[_Token] = []
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t")
    for row in reader:
        if row.get("level") != "5":
            continue
        text = (row.get("text") or "").strip()
        if not text:
            continue
        try:
            raw_confidence = float(row["conf"])
            bbox = _normalized_bbox(row, image_width, image_height, region_bbox)
            line_key = tuple(
                int(row[key]) for key in ("page_num", "block_num", "par_num", "line_num")
            )
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        if raw_confidence < 0:
            continue
        confidence = raw_confidence / 100.0
        tokens.append(_Token(text, confidence, bbox, line_key))
    return tokens


def _empty_result(region_id: str, version: str, diagnostic: str,
                  extra: dict[str, Any] | None = None) -> VisualResult:
    return VisualResult(
        mode=MODE_OCR,
        region_id=region_id,
        confidence=0.0,
        text="",
        provider="local",
        name="tesseract",
        version=version,
        model="tesseract-lstm",
        metadata={"diagnostic": diagnostic, "word_count": 0, **(extra or {})},
    )


def _result_from_tokens(tokens: list[_Token], *, region_id: str, version: str,
                        extra: dict[str, Any] | None = None) -> VisualResult:
    if not tokens:
        return _empty_result(region_id, version, OCR_NO_TEXT_DETECTED, extra)
    grouped: list[list[_Token]] = []
    for token in tokens:
        if not grouped or grouped[-1][0].line_key != token.line_key:
            grouped.append([token])
        else:
            grouped[-1].append(token)

    chunks: list[str] = []
    spans: list[VisualTextSpan] = []
    cursor = 0
    for line_tokens in grouped:
        separator = "" if not chunks else "\n"
        chunks.append(separator)
        cursor += len(separator)
        start = cursor
        line_text = " ".join(token.text for token in line_tokens)
        chunks.append(line_text)
        cursor += len(line_text)
        left = min(token.bbox["x"] for token in line_tokens)
        top = min(token.bbox["y"] for token in line_tokens)
        right = max(token.bbox["x"] + token.bbox["width"] for token in line_tokens)
        bottom = max(token.bbox["y"] + token.bbox["height"] for token in line_tokens)
        spans.append(
            VisualTextSpan(
                text=line_text,
                start=start,
                end=cursor,
                bbox={
                    "x": left,
                    "y": top,
                    "width": right - left,
                    "height": bottom - top,
                },
                confidence=sum(token.confidence for token in line_tokens) / len(line_tokens),
            )
        )
    return VisualResult(
        mode=MODE_OCR,
        region_id=region_id,
        confidence=sum(token.confidence for token in tokens) / len(tokens),
        text="".join(chunks),
        provider="local",
        name="tesseract",
        version=version,
        model="tesseract-lstm",
        spans=tuple(spans),
        metadata={
            "word_count": len(tokens),
            "line_count": len(grouped),
            "position_source": "tesseract-tsv",
            **(extra or {}),
        },
    )


def _pagina_orientada(request: VisualRequest, max_pixeles: int) -> Image.Image:
    """La pagina pedida, ya orientada (EXIF) y cargada. Comprueba el tamano ANTES.

    `_ImagenDemasiadoGrande` si declara mas pixeles que `max_pixeles` (se mira
    la cabecera, sin descomprimir) o si Pillow la tiene por bomba.
    """
    anterior = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_pixeles
    try:
        with warnings.catch_warnings():
            # Por encima del tope, el AVISO de Pillow es un error aqui.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(request.data))
            frames = int(getattr(image, "n_frames", 1) or 1)
            page = request.region.page
            if frames > 1 and isinstance(page, int) and not isinstance(page, bool):
                if not 1 <= page <= frames:
                    raise _UnreadableImage(f"la imagen no tiene pagina {page}")
                image.seek(page - 1)
            width, height = image.size
            if width * height > max_pixeles:
                raise _ImagenDemasiadoGrande(f"{width}x{height} pixeles")
            image.load()
            return ImageOps.exif_transpose(image)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise _ImagenDemasiadoGrande(str(exc)) from exc
    except (UnidentifiedImageError, OSError, EOFError, ValueError) as exc:
        if isinstance(exc, (_UnreadableImage, _ImagenDemasiadoGrande)):
            raise
        raise _UnreadableImage("fuente visual ilegible") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = anterior


class TesseractVisualProvider:
    """Literal OCR only; visual description and HTR remain unsupported."""

    provider_kind = "local"
    name = "tesseract"
    #: La MISMA tabla que usan la configuracion del worker y la salud.
    LANGUAGE_CODES = CODIGOS_DE_IDIOMA

    def __init__(
        self,
        executable: str | os.PathLike[str] | None = None,
        *,
        timeout_seconds: float = 30.0,
        default_language: str | None = None,
        max_pixels: int = DEFECTO_MAX_MEGAPIXELES * 1_000_000,
        temp_dir: str | None = None,
    ) -> None:
        resolved = find_tesseract(executable)
        if not resolved:
            raise TesseractNotAvailable(
                "Tesseract no está instalado; configura S9K_TESSERACT_CMD"
            )
        self.executable = resolved
        self.timeout_seconds = timeout_seconds
        #: F-1. Idioma que se usa cuando la peticion no trae `language_hint`.
        #: `None` conserva el comportamiento historico (ingles). El producto lo
        #: fija con la configuracion del worker (`ocr_config`).
        self.default_language = default_language
        self.max_pixels = int(max_pixels)
        #: Donde nace el PNG de cada llamada (el directorio de la ingesta,
        #: `pipeline/ocr_temporal`); `None` = el temporal del sistema.
        self.temp_dir = temp_dir
        self.version = self._version()

    def _run(self, argv: list[str]) -> subprocess.CompletedProcess:
        # Un solo hilo de OpenMP: cada hilo reserva su pila y su arena, y el
        # hijo del worker vive bajo `RLIMIT_AS` (`jobs/limites`), que cuenta
        # memoria VIRTUAL. Plazo por llamada y MISMO grupo de procesos que el
        # trabajo (para que su `killpg` lo alcance): `_proceso`.
        return _proceso.ejecutar(
            argv, timeout=self.timeout_seconds,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )

    def languages(self) -> frozenset[str]:
        """Idiomas instalados (`tesseract --list-langs`), p. ej. `{"spa", "eng"}`."""
        completed = self._run([self.executable, "--list-langs"])
        return idiomas_instalados(
            f"{completed.stdout.decode('utf-8', 'replace')}\n"
            f"{completed.stderr.decode('utf-8', 'replace')}"
        )

    def _version(self) -> str:
        completed = self._run([self.executable, "--version"])
        texto = (completed.stdout or completed.stderr).decode("utf-8", "replace")
        first_line = (texto.splitlines() or [""])[0]
        return first_line.removeprefix("tesseract ").strip() or "unknown"

    def _cropped_png(self, request: VisualRequest) -> tuple[bytes, int, int, dict[str, Any]]:
        image = _pagina_orientada(request, self.max_pixels)
        width, height = image.size
        frame = {"image_width": width, "image_height": height}
        bbox = request.region.bbox
        left = round(float(bbox["x"]) * width)
        top = round(float(bbox["y"]) * height)
        right = round((float(bbox["x"]) + float(bbox["width"])) * width)
        bottom = round((float(bbox["y"]) + float(bbox["height"])) * height)
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise _UnreadableImage("bbox de región fuera de la imagen")
        cropped = image.crop((left, top, right, bottom)).convert("RGB")
        if max(cropped.size) > LADO_MAXIMO_OCR:
            # Reducida, NO recortada: las cajas salen normalizadas sobre lo
            # leido y se proyectan igual sobre la imagen original.
            cropped.thumbnail((LADO_MAXIMO_OCR, LADO_MAXIMO_OCR))
            frame["reduced_for_ocr"] = True
        # La rejilla de tinta, sobre lo MISMO que lee Tesseract.
        frame["_celdas"] = _celdas_con_tinta(cropped)
        output = io.BytesIO()
        cropped.save(output, format="PNG")
        return output.getvalue(), cropped.width, cropped.height, frame

    def recognize(self, request: VisualRequest) -> VisualResult | None:
        if request.mode != MODE_OCR:
            return None
        region_id = request.region.region_id
        try:
            png, width, height, frame = self._cropped_png(request)
        except _ImagenDemasiadoGrande:
            return _empty_result(region_id, self.version, OCR_IMAGEN_DEMASIADO_GRANDE)
        except _UnreadableImage:
            return _empty_result(region_id, self.version, OCR_UNREADABLE_IMAGE)
        celdas = frame.pop("_celdas", set())
        language = "+".join(
            codigo_tesseract(parte)
            for parte in (request.language_hint or self.default_language or "en").split("+")
            if parte.strip()
        )
        # El PNG vive en un directorio temporal que se borra AL SALIR, se haya
        # terminado de escribir o no, dentro del directorio de la ingesta
        # (`temp_dir`, `pipeline/ocr_temporal`).
        try:
            with tempfile.TemporaryDirectory(prefix="tesseract-", dir=self.temp_dir) as carpeta:
                input_path = Path(carpeta) / "region.png"
                input_path.write_bytes(png)
                completed = self._run([
                    self.executable, str(input_path), "stdout",
                    "-l", language, "--psm", "6", "tsv",
                ])
        except subprocess.TimeoutExpired:
            return _empty_result(region_id, self.version, OCR_TIEMPO_AGOTADO, frame)
        except (subprocess.CalledProcessError, OSError):
            return _empty_result(region_id, self.version, OCR_FALLIDO, frame)
        tokens = _tokens_from_tsv(
            completed.stdout.decode("utf-8", errors="replace"),
            image_width=width,
            image_height=height,
            region_bbox=request.region.bbox,
        )
        frame["non_text_ink"] = tinta_fuera_del_texto(celdas, tokens, request.region.bbox)
        return _result_from_tokens(
            tokens,
            region_id=region_id,
            version=self.version,
            extra=frame,
        )


__all__ = [
    "LADO_MAXIMO_OCR", "OCR_FALLIDO", "OCR_IMAGEN_DEMASIADO_GRANDE",
    "OCR_NO_TEXT_DETECTED", "OCR_TIEMPO_AGOTADO", "OCR_UNREADABLE_IMAGE",
    "TesseractNotAvailable", "TesseractVisualProvider", "find_tesseract",
    "tinta_fuera_del_texto",
]
