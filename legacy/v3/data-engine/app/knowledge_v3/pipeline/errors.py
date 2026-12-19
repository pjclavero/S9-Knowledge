# -*- coding: utf-8 -*-
"""Errores del orquestador.

El orquestador NO decide. Cuando algo va mal, o bien deja que el error del
subsistema suba tal cual —porque el subsistema ya sabe decir lo que pasa— o
bien lo envuelve en `PipelineError` indicando la etapa. Nunca lo convierte en
un modo degradado silencioso: un tramo de la cadena que falla y sigue como si
nada es exactamente la clase de fallo que este bloque existe para detectar.
"""
from __future__ import annotations

from typing import Optional


class PipelineError(RuntimeError):
    """Fallo del orquestador, con la etapa en la que ocurrio.

    `code` es OPCIONAL y, cuando esta, es un codigo estable (MAYUSCULAS con
    guion bajo) que quien lo captura puede comparar sin leer la prosa. La
    prosa lleva rutas y nombres de fichero; el codigo no lleva nada.
    """

    def __init__(self, stage: str, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(f"[{stage}] {message}")
        self.stage = stage
        self.message = message
        self.code = code


__all__ = ["PipelineError"]
