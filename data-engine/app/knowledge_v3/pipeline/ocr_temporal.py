# -*- coding: utf-8 -*-
"""El directorio temporal del OCR de UNA ingesta (F-1 / F-3).

QUE VA AQUI
-----------
Lo unico que el OCR escribe: la copia del PDF que dibuja `pdftoppm`, las
paginas dibujadas y la imagen de la region que lee Tesseract. Todo dentro de
UN directorio por ingesta, `s9k-ocr-<pid>-<azar>` (0700), bajo
`S9K_OCR_TMPDIR` o el temporal del sistema.

COMO SE BORRA, SIN DEPENDER DE QUE LA INGESTA TERMINE BIEN
--------------------------------------------------------
1. En el `finally` de la ingesta (`run_ingest`): termine bien o mal.
2. RED DE SEGURIDAD. Si al proceso lo matan (plazo agotado o trabajo
   cancelado: `jobs/limites` mata el grupo entero con `SIGKILL`) no llega a
   su `finally`. Por eso, antes de crear el directorio de la ingesta
   SIGUIENTE, se borran los HUERFANOS: los `s9k-ocr-<pid>-*` cuyo proceso ya
   no existe. El de un proceso vivo (otra ingesta en curso) no se toca.

Se crea SOLO si la ingesta necesita OCR: un Markdown no deja ni un directorio.
"""
from __future__ import annotations

import functools
import os
import shutil
import tempfile
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Optional

PREFIJO = "s9k-ocr-"


def _vivo(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # existe, aunque sea de otro usuario
    return True


def _borrar(ruta: Path) -> None:
    shutil.rmtree(ruta, ignore_errors=True)


def limpiar_huerfanos(base: Optional[str] = None) -> list[str]:
    """Borra los directorios de ingestas cuyo proceso ya no existe. Devuelve cuales."""
    raiz = Path(base or tempfile.gettempdir())
    borrados: list[str] = []
    try:
        candidatos = list(raiz.glob(f"{PREFIJO}*"))
    except OSError:
        return borrados
    for candidato in candidatos:
        partes = candidato.name[len(PREFIJO):].split("-", 1)
        if not candidato.is_dir() or not partes[0].isdigit():
            continue
        pid = int(partes[0])
        if pid == os.getpid() or _vivo(pid):
            continue
        _borrar(candidato)
        borrados.append(candidato.name)
    return borrados


class _Directorio:
    """El de la ingesta en curso. Se crea la primera vez que se pide."""

    def __init__(self, base: Optional[str]) -> None:
        self.base = base
        self.ruta: Optional[str] = None

    def pedir(self) -> str:
        if self.ruta is None:
            limpiar_huerfanos(self.base)
            self.ruta = tempfile.mkdtemp(prefix=f"{PREFIJO}{os.getpid()}-", dir=self.base)
        return self.ruta

    def cerrar(self) -> None:
        if self.ruta is not None:
            _borrar(Path(self.ruta))
            self.ruta = None


_EN_CURSO: ContextVar[Optional[_Directorio]] = ContextVar("s9k_ocr_temporal", default=None)


def directorio() -> Optional[str]:
    """El directorio temporal de la ingesta en curso (lo crea si hace falta).

    `None` fuera de una ingesta (`con_directorio_del_trabajo`): quien lo pide
    usa entonces el temporal del sistema, como antes.
    """
    actual = _EN_CURSO.get()
    return actual.pedir() if actual is not None else None


def con_directorio_del_trabajo(base: Callable[[], Optional[str]]) -> Callable:
    """Decorador: la funcion corre con SU directorio temporal y lo borra al salir.

    `base` se evalua en cada llamada (`S9K_OCR_TMPDIR` de la configuracion).
    Conserva la firma de la funcion (`functools.wraps`).
    """
    def decorar(funcion: Callable) -> Callable:
        @functools.wraps(funcion)
        def envoltura(*args: Any, **kwargs: Any) -> Any:
            if _EN_CURSO.get() is not None:  # anidada: usa el de fuera
                return funcion(*args, **kwargs)
            actual = _Directorio(base())
            token = _EN_CURSO.set(actual)
            try:
                return funcion(*args, **kwargs)
            finally:
                _EN_CURSO.reset(token)
                actual.cerrar()
        return envoltura
    return decorar


__all__ = ["PREFIJO", "con_directorio_del_trabajo", "directorio", "limpiar_huerfanos"]
