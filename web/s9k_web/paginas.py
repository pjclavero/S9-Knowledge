"""La imagen de una página de un PDF de las bóvedas, para comprobar una cita sobre el original.

Quién puede verla lo decide `Consultas.pagina_de_la_cita`; aquí solo se dibuja, con `pdftoppm` (el mismo programa que usa la ingesta), de una
en una y con tope de tiempo, de memoria y de tamaño. Se dibuja desde una copia del PDF en un temporal sin nombre, que desaparece al cerrarse,
también si el servicio se cae: el del montaje podría cambiar entretanto. La imagen no se guarda."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import Future
from typing import BinaryIO

from s9k_integracion.lector_bovedas import LectorBovedas

from .errores import NoDisponible, NoEncontrado
from .vistas import PaginaOriginal

#: Lo que mide el lado mayor, en puntos: se lee bien y una página enorme no ocupa más.
LADO = 1500
PLAZO_S, PLAZO_COPIA_S, TURNO_S = 20, 15, 1
MEMORIA, PDF_MAXIMO, IMAGEN_MAXIMA = 2**30, 200 * 2**20, 8 * 2**20
#: Copias que pueden quedarse esperando a un montaje que no contesta. Con todas así no se empieza ninguna más hasta que alguna acabe.
COPIAS = 3


class Paginas:
    def __init__(self, lector: LectorBovedas) -> None:
        self._lector, self._turno, self._copias = lector, threading.BoundedSemaphore(1), threading.BoundedSemaphore(COPIAS)

    def hay(self, x: PaginaOriginal | None) -> bool:
        """Sin mirar el fichero: con el montaje caído, la cita tiene que verse igual."""
        return x is not None and x.ruta.lower().endswith(".pdf") and all(map(shutil.which, ("prlimit", "pdftoppm"))) \
            and self._lector.leido(x.vault_id, x.ruta, x.source_hash) is not None

    def imagen(self, x: PaginaOriginal) -> bytes:
        """En JPEG. `NoEncontrado` si el fichero ya no es el que se leyó o no se puede dibujar; `NoDisponible` si hay otra dibujándose."""
        if not self.hay(x):
            raise NoEncontrado
        if not self._turno.acquire(timeout=TURNO_S):
            raise NoDisponible
        try:
            with self._copia(x) as pdf:
                return dibujar(pdf, x.pagina)
        except OSError:
            raise NoEncontrado from None
        finally:
            self._turno.release()

    def _copia(self, x: PaginaOriginal) -> BinaryIO:
        """En otro hilo: si el montaje no contesta, se queda él esperando, y no el turno."""
        if not self._copias.acquire(blocking=False):
            raise NoDisponible
        hecha: Future[BinaryIO | None] = Future()

        def copiar() -> None:
            pdf = tempfile.TemporaryFile()
            try:
                vale = self._lector.copiar_leido(x.vault_id, x.ruta, x.source_hash, pdf, PDF_MAXIMO)
                pdf.flush()
            except Exception:
                vale = False
            self._copias.release()
            esperan = hecha.set_running_or_notify_cancel()
            if not (vale and esperan):
                pdf.close()
            if esperan:
                hecha.set_result(pdf if vale else None)
        try:
            threading.Thread(target=copiar, name="s9k-pagina", daemon=True).start()
        except RuntimeError:                                  # no caben más hilos
            self._copias.release()
            raise NoDisponible from None
        try:
            pdf = hecha.result(timeout=PLAZO_COPIA_S)
        except TimeoutError:
            if hecha.cancel():
                raise NoDisponible from None
            pdf = hecha.result()                              # acabó justo ahora
        if pdf is None:
            raise NoEncontrado
        return pdf


def dibujar(pdf: BinaryIO, pagina: int) -> bytes:
    """Un PDF hecho para gastar memoria, tiempo o tamaño se corta. Sin las anotaciones, como en la ingesta."""
    fd = pdf.fileno()
    orden = ["prlimit", f"--as={MEMORIA}", f"--cpu={PLAZO_S}", "--", "pdftoppm", "-jpeg", "-hide-annotations", "-scale-to", str(LADO),
             "-f", str(pagina), "-l", str(pagina), "-singlefile", f"/proc/self/fd/{fd}"]
    p = subprocess.Popen(orden, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, pass_fds=(fd,))
    reloj = threading.Timer(PLAZO_S, p.kill)
    reloj.start()
    try:
        imagen = p.stdout.read(IMAGEN_MAXIMA + 1)              # type: ignore[union-attr]
        if len(imagen) > IMAGEN_MAXIMA or p.wait() != 0 or not imagen:
            raise OSError("no se ha podido dibujar la página")
        return imagen
    finally:
        reloj.cancel()
        p.kill()
        p.stdout.close()                                       # type: ignore[union-attr]
        p.wait()
