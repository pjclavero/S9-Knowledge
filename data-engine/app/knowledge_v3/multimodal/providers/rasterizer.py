"""Rasterizador LOCAL de paginas de PDF (`pdftoppm`, de poppler-utils).

POR QUE EXISTE (F-3)
--------------------
Un PDF escaneado no tiene texto: cada pagina es una imagen. Para leerla con el
OCR local (Tesseract, carril `OCR_TEXT`) hay que convertirla en imagen; eso es
lo unico que hace este modulo. No interpreta, no lee texto y no manda nada
fuera de la maquina.

Es una dependencia del SISTEMA, igual que Tesseract: `poppler-utils` lo
declara el despliegue y lo vigilan el preflight y la salud.

COSTE ACOTADO
-------------
* El PDF se escribe UNA vez por sesion (`SesionDeRasterizado`) y `pdftoppm`
  dibuja RANGOS de paginas (`-f`/`-l`) sobre ese mismo fichero, en lotes de
  `PAGINAS_POR_LOTE`. Nunca se reescribe el PDF por pagina.
* El tamano de cada pagina dibujada esta acotado: `-scale-to` fija el lado
  largo (`LADO_RASTER`, ~300 ppp en A4) sea cual sea el tamano declarado de la
  pagina; una pagina de diez metros no produce una imagen de diez metros.
* Si un lote falla, se reintenta pagina a pagina para que una pagina mala no
  se lleve a las demas; la que falla vuelve con su diagnostico
  (`OCR_PAGINA_NO_RASTERIZABLE`, `OCR_TIEMPO_AGOTADO`), no como «sin texto».
* Cada imagen se borra en cuanto se ha leido.

ESCRITURA TEMPORAL
------------------
El PDF y las imagenes viven en un `TemporaryDirectory` privado de la sesion,
que se borra al cerrarla (clase TMP del inventario de escrituras). En la
ingesta nace dentro del directorio temporal de ESA ingesta (`temp_dir`,
`pipeline/ocr_temporal`), que se borra en su `finally` y, si al proceso lo
mataron antes, al arrancar la ingesta siguiente.

`pdftoppm` corre en el MISMO grupo de procesos que la ingesta
(`providers/_proceso`): si se cancela el trabajo o vence su plazo, el
`killpg` de `jobs/limites` lo alcanza.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable, Iterator, Optional

from . import _proceso

#: Lado largo de la pagina dibujada, en pixeles. 3508 px es un A4 a 300 ppp,
#: la resolucion que Tesseract recomienda para texto impreso de cuerpo normal.
LADO_RASTER = 3508

#: Paginas que se dibujan en una sola llamada a `pdftoppm`.
PAGINAS_POR_LOTE = 8

#: Plazo de UNA pagina. Una pagina normal tarda menos de un segundo; el de un
#: lote es este por el numero de paginas del lote.
SEGUNDOS_POR_PAGINA = 120.0

#: Variable historica con la que el despliegue fija el binario. El producto
#: pasa la ruta ya resuelta por `ocr_config.ConfiguracionOcr`.
ENV_PDFTOPPM_CMD = "S9K_PDFTOPPM_CMD"

#: Diagnosticos de una pagina que no se pudo dibujar.
OCR_PAGINA_NO_RASTERIZABLE = "OCR_PAGINA_NO_RASTERIZABLE"
OCR_TIEMPO_AGOTADO = "OCR_TIEMPO_AGOTADO"


class RasterizerNotAvailable(RuntimeError):
    """`pdftoppm` (poppler-utils) no esta instalado en esta maquina."""


class PaginaNoRasterizable(RuntimeError):
    """`pdftoppm` no ha podido dibujar UNA pagina concreta."""


def find_pdftoppm(configured: Optional[str] = None) -> Optional[str]:
    """Ruta de pdftoppm. DECLARADA = solo esa; si no, la variable y el PATH."""
    if configured:
        return str(Path(configured)) if Path(configured).is_file() else None
    for candidato in (os.environ.get(ENV_PDFTOPPM_CMD), _which("pdftoppm")):
        if candidato and Path(candidato).is_file():
            return str(Path(candidato))
    return None


def _which(nombre: str) -> Optional[str]:
    import shutil

    return shutil.which(nombre)


def _rangos(paginas: Iterable[int], lote: int) -> list[tuple[int, int]]:
    """[1,2,3,7,8] -> [(1,3),(7,8)], cortando cada rango en lotes de `lote`."""
    rangos: list[tuple[int, int]] = []
    for pagina in sorted(set(paginas)):
        if rangos and pagina == rangos[-1][1] + 1 and pagina - rangos[-1][0] < lote:
            rangos[-1] = (rangos[-1][0], pagina)
        else:
            rangos.append((pagina, pagina))
    return rangos


_NUMERO = re.compile(r"-(\d+)\.png$")


class SesionDeRasterizado:
    """Un PDF escrito UNA vez y dibujado por rangos. Usar con `with`."""

    def __init__(self, rasterizador: "PdftoppmRasterizer", data: bytes) -> None:
        self._r = rasterizador
        self._data = data
        self._carpeta: Optional[tempfile.TemporaryDirectory] = None

    def __enter__(self) -> "SesionDeRasterizado":
        self._carpeta = tempfile.TemporaryDirectory(prefix="pdftoppm-", dir=self._r.temp_dir)
        self._pdf = Path(self._carpeta.name) / "fuente.pdf"
        self._pdf.write_bytes(self._data)
        return self

    def __exit__(self, *exc) -> None:
        if self._carpeta is not None:
            self._carpeta.cleanup()
            self._carpeta = None

    def _dibujar(self, primera: int, ultima: int) -> dict[int, Path]:
        raiz = Path(self._carpeta.name) / f"p{primera}"
        _proceso.ejecutar(
            # `-hide-annotations`: se lee la PAGINA, no las notas ni los campos
            # de formulario que flotan encima (tampoco los lee la extraccion de
            # texto nativo; un icono de nota no es texto).
            [self._r.executable, "-png", "-gray", "-hide-annotations",
             "-scale-to", str(self._r.lado),
             "-f", str(primera), "-l", str(ultima), str(self._pdf), str(raiz)],
            timeout=self._r.timeout_seconds * (ultima - primera + 1),
        )
        hechas: dict[int, Path] = {}
        for fichero in Path(self._carpeta.name).glob(f"{raiz.name}-*.png"):
            numero = _NUMERO.search(fichero.name)
            if numero:
                hechas[int(numero.group(1))] = fichero
        return hechas

    def paginas(self, paginas: Iterable[int]) -> Iterator[tuple[int, Optional[bytes], Optional[str]]]:
        """`(pagina, png, None)` o `(pagina, None, diagnostico)`, en orden.

        Es un generador: quien deja de pedir (porque ya encontro texto) no
        paga el dibujo del resto.
        """
        for primera, ultima in _rangos(paginas, self._r.lote):
            fallo_del_lote = OCR_PAGINA_NO_RASTERIZABLE
            try:
                hechas = self._dibujar(primera, ultima)
            except subprocess.TimeoutExpired:
                hechas, fallo_del_lote = None, OCR_TIEMPO_AGOTADO
            except (subprocess.CalledProcessError, OSError):
                hechas = None
            for pagina in range(primera, ultima + 1):
                if hechas is None and primera != ultima:
                    # El lote fallo entero: esta pagina, sola.
                    try:
                        sola = self._dibujar(pagina, pagina)
                    except subprocess.TimeoutExpired:
                        yield pagina, None, OCR_TIEMPO_AGOTADO
                        continue
                    except (subprocess.CalledProcessError, OSError):
                        yield pagina, None, OCR_PAGINA_NO_RASTERIZABLE
                        continue
                    fichero = sola.get(pagina)
                elif hechas is None:
                    yield pagina, None, fallo_del_lote
                    continue
                else:
                    fichero = hechas.get(pagina)
                if fichero is None or not fichero.is_file():
                    yield pagina, None, OCR_PAGINA_NO_RASTERIZABLE
                    continue
                png = fichero.read_bytes()
                fichero.unlink()
                yield pagina, png, None


class PdftoppmRasterizer:
    """Paginas de PDF -> PNG en escala de grises, con `pdftoppm`."""

    name = "pdftoppm"
    provider_kind = "local"

    def __init__(self, executable: Optional[str] = None, *, lado: int = LADO_RASTER,
                 timeout_seconds: float = SEGUNDOS_POR_PAGINA,
                 lote: int = PAGINAS_POR_LOTE, temp_dir: Optional[str] = None) -> None:
        resuelto = find_pdftoppm(executable)
        if not resuelto:
            raise RasterizerNotAvailable(
                "pdftoppm (poppler-utils) no esta instalado; configura "
                f"{ENV_PDFTOPPM_CMD} o instala el paquete poppler-utils"
            )
        self.executable = resuelto
        self.lado = int(lado)
        self.timeout_seconds = timeout_seconds
        self.lote = max(1, int(lote))
        #: Donde nace la sesion (el directorio de la ingesta, `pipeline/ocr_temporal`).
        self.temp_dir = temp_dir

    def sesion(self, data: bytes) -> SesionDeRasterizado:
        return SesionDeRasterizado(self, data)

    def rasterize(self, data: bytes, page: int) -> bytes:
        """PNG de UNA pagina (desde 1). `PaginaNoRasterizable` si falla."""
        if page < 1:
            raise PaginaNoRasterizable(f"pagina {page} fuera de rango")
        with self.sesion(data) as sesion:
            for _pagina, png, diagnostico in sesion.paginas([page]):
                if png is None:
                    raise PaginaNoRasterizable(
                        f"pdftoppm no pudo dibujar la pagina {page}: {diagnostico}")
                return png
        raise PaginaNoRasterizable(f"pdftoppm no produjo la pagina {page}")


__all__ = [
    "ENV_PDFTOPPM_CMD", "LADO_RASTER", "OCR_PAGINA_NO_RASTERIZABLE",
    "OCR_TIEMPO_AGOTADO", "PAGINAS_POR_LOTE", "PaginaNoRasterizable",
    "PdftoppmRasterizer", "RasterizerNotAvailable", "SesionDeRasterizado",
    "find_pdftoppm",
]
