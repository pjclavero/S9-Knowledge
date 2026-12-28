"""La imagen de una página de un PDF de las bóvedas, para comprobar una cita sobre el original.

Quién puede verla lo decide `Consultas.pagina_de_la_cita`; aquí solo se dibuja, con `pdftoppm` (el mismo programa que usa la ingesta), de una
en una y con un plazo. No se guarda ninguna."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from s9k_integracion.lector_bovedas import LectorBovedas

from .errores import NoDisponible, NoEncontrado
from .vistas import PaginaOriginal

#: Lo que mide el lado mayor, en puntos: se lee bien y una página enorme no ocupa más.
LADO, PLAZO_S, TURNO_S = 1500, 20, 10


class Paginas:
    def __init__(self, lector: LectorBovedas) -> None:
        self._lector, self._turno = lector, threading.BoundedSemaphore(1)

    def _fichero(self, x: PaginaOriginal) -> Path | None:
        return self._lector.fichero_leido(x.vault_id, x.ruta, x.source_hash) if x.ruta.lower().endswith(".pdf") else None

    def hay(self, x: PaginaOriginal | None) -> bool:
        return x is not None and shutil.which("pdftoppm") is not None and self._fichero(x) is not None

    def imagen(self, x: PaginaOriginal) -> bytes:
        """En JPEG. `NoEncontrado` si el fichero ya no es el que se leyó o no se puede dibujar."""
        p = self._fichero(x)
        if p is None:
            raise NoEncontrado
        if not self._turno.acquire(timeout=TURNO_S):
            raise NoDisponible
        try:
            return dibujar(p, x.pagina)
        except (OSError, subprocess.SubprocessError):
            raise NoEncontrado from None
        finally:
            self._turno.release()


def dibujar(pdf: Path, pagina: int) -> bytes:
    with tempfile.TemporaryDirectory(prefix="s9k-pagina-") as carpeta:
        salida = Path(carpeta) / "p"
        subprocess.run(["pdftoppm", "-jpeg", "-scale-to", str(LADO), "-f", str(pagina), "-l", str(pagina), "-singlefile", str(pdf), str(salida)],
                       stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=PLAZO_S)
        return salida.with_suffix(".jpg").read_bytes()
