"""Contraseñas con `hashlib.scrypt`.

La política (longitud mínima y no coincidir con el nombre) y la comparación en tiempo constante vienen de
`legacy/v3/viewer/app/auth/passwords.py@v3-archivada`. No se hereda la elección de algoritmo según lo que
haya instalado: hay uno solo, de la biblioteca estándar."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import threading

MINIMO, MAXIMO = 12, 1024
#: (log2 de N, r, p): 32 MiB por cálculo y unas décimas de segundo.
COSTE = (15, 8, 3)


class _Turnos:
    """Cálculos a la vez: acota la memoria que puede consumir quien envía muchos inicios de sesión. Pasa antes el ÚLTIMO en
    llegar: con una avalancha en cola, quien entra ahora no la espera entera."""

    def __init__(self, libres: int) -> None:
        self._libres, self._cerrojo, self._espera = libres, threading.Lock(), []

    def __enter__(self) -> None:
        with self._cerrojo:
            if self._libres:
                self._libres -= 1
                return
            yo = threading.Event()
            self._espera.append(yo)
        yo.wait()

    def __exit__(self, *_: object) -> None:
        with self._cerrojo:
            if self._espera:
                self._espera.pop().set()                      # le cede su turno
            else:
                self._libres += 1


_TURNOS = _Turnos(2)


def _calcular(contrasena: str, sal: bytes, coste: tuple[int, int, int]) -> bytes:
    n, r, p = coste
    with _TURNOS:
        return hashlib.scrypt(contrasena.encode("utf-8"), salt=sal, n=1 << n, r=r, p=p, maxmem=256 * r * (1 << n), dklen=32)


def cifrar(contrasena: str) -> str:
    sal = os.urandom(16)
    b = lambda x: base64.b64encode(x).decode("ascii")  # noqa: E731
    return "$".join(["scrypt", *map(str, COSTE), b(sal), b(_calcular(contrasena, sal, COSTE))])


def comprobar(contrasena: str, guardada: str) -> bool:
    try:
        nombre, n, r, p, sal, esperada = guardada.split("$")
        if nombre != "scrypt" or len(contrasena) > MAXIMO:
            return False
        return hmac.compare_digest(_calcular(contrasena, base64.b64decode(sal), (int(n), int(r), int(p))),
                                   base64.b64decode(esperada))
    except (ValueError, binascii.Error):
        return False


def desfasada(guardada: str) -> bool:
    return guardada.split("$")[1:4] != [str(x) for x in COSTE]


def problemas(contrasena: str, nombre: str) -> list[str]:
    res = []
    if not MINIMO <= len(contrasena) <= MAXIMO:
        res.append(f"La contraseña debe tener entre {MINIMO} y {MAXIMO} caracteres.")
    if contrasena.strip().casefold() == nombre.strip().casefold():
        res.append("La contraseña no puede ser igual al nombre.")
    return res
