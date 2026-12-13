"""Rasterizador LOCAL de paginas de PDF (`pdftoppm`, de poppler-utils).

POR QUE EXISTE (F-3)
--------------------
Un PDF escaneado no tiene texto: cada pagina es una imagen. El adaptador PDF ya
marcaba esas paginas como pendientes (`NO_NATIVE_TEXT`), y nadie las consumia.
Para leerlas con el OCR local (Tesseract, carril `OCR_TEXT`) hay que convertir
cada pagina en una imagen; eso es lo unico que hace este modulo.

Es una dependencia del SISTEMA, igual que Tesseract: `poppler-utils` lo instala
el despliegue (`deploy/scripts/install.sh`) y lo vigilan el preflight y la
salud. No hay paquete de Python nuevo en el lock.

QUE NO HACE
-----------
No interpreta, no lee texto y no manda nada fuera de la maquina: entra un PDF y
sale un PNG de una pagina. Un fallo de una pagina (pdftoppm que no puede
dibujarla) es un fallo de ESA pagina: el adaptador la deja pendiente y sigue.

ESCRITURA TEMPORAL
------------------
`pdftoppm` lee un fichero y escribe otro: los dos viven en un directorio
temporal privado del proceso que se borra al terminar cada pagina (clase TMP
del inventario de escrituras, `deploy/tests/test_h06_h08_inventario_escrituras.py`).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

#: Resolucion de rasterizado. 300 ppp es la que Tesseract recomienda para texto
#: impreso de cuerpo normal; por debajo pierde letras pequenas.
DPI_POR_DEFECTO = 300

#: Plazo de una pagina. Una pagina normal tarda menos de un segundo.
SEGUNDOS_POR_PAGINA = 120.0

#: Variable con la que el despliegue puede fijar el binario (como
#: `S9K_TESSERACT_CMD` para Tesseract). Sin ella se busca en el `PATH`.
ENV_PDFTOPPM_CMD = "S9K_PDFTOPPM_CMD"


class RasterizerNotAvailable(RuntimeError):
    """`pdftoppm` (poppler-utils) no esta instalado en esta maquina."""


class PaginaNoRasterizable(RuntimeError):
    """`pdftoppm` no ha podido dibujar UNA pagina concreta."""


def find_pdftoppm(configured: Optional[str] = None) -> Optional[str]:
    for candidato in (configured, os.environ.get(ENV_PDFTOPPM_CMD), shutil.which("pdftoppm")):
        if candidato and Path(candidato).is_file():
            return str(Path(candidato))
    return None


class PdftoppmRasterizer:
    """Una pagina de PDF -> PNG en escala de grises, con `pdftoppm`."""

    name = "pdftoppm"
    provider_kind = "local"

    def __init__(self, executable: Optional[str] = None, *, dpi: int = DPI_POR_DEFECTO,
                 timeout_seconds: float = SEGUNDOS_POR_PAGINA) -> None:
        resuelto = find_pdftoppm(executable)
        if not resuelto:
            raise RasterizerNotAvailable(
                "pdftoppm (poppler-utils) no esta instalado; configura "
                f"{ENV_PDFTOPPM_CMD} o instala el paquete poppler-utils"
            )
        self.executable = resuelto
        self.dpi = int(dpi)
        self.timeout_seconds = timeout_seconds

    def rasterize(self, data: bytes, page: int) -> bytes:
        """PNG de la pagina `page` (desde 1). `PaginaNoRasterizable` si falla."""
        if page < 1:
            raise PaginaNoRasterizable(f"pagina {page} fuera de rango")
        with tempfile.TemporaryDirectory(prefix="s9k-raster-") as carpeta:
            entrada = Path(carpeta) / "fuente.pdf"
            entrada.write_bytes(data)
            raiz = Path(carpeta) / "pagina"
            try:
                subprocess.run(
                    # `-hide-annotations`: se lee la PAGINA, no las notas ni los
                    # campos de formulario que flotan encima (tampoco los lee la
                    # extraccion de texto nativo; un icono de nota no es texto).
                    [self.executable, "-png", "-gray", "-hide-annotations",
                     "-r", str(self.dpi),
                     "-f", str(page), "-l", str(page), "-singlefile",
                     str(entrada), str(raiz)],
                    check=True, capture_output=True, timeout=self.timeout_seconds,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise PaginaNoRasterizable(
                    f"pdftoppm no pudo dibujar la pagina {page}: {type(exc).__name__}"
                ) from exc
            salida = raiz.with_suffix(".png")
            if not salida.is_file():
                raise PaginaNoRasterizable(f"pdftoppm no produjo la pagina {page}")
            return salida.read_bytes()


__all__ = [
    "DPI_POR_DEFECTO",
    "ENV_PDFTOPPM_CMD",
    "PaginaNoRasterizable",
    "PdftoppmRasterizer",
    "RasterizerNotAvailable",
    "find_pdftoppm",
]
