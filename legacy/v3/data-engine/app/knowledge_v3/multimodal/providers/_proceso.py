# -*- coding: utf-8 -*-
"""Lanzar un binario LOCAL del OCR (Tesseract, pdftoppm). Un solo sitio.

* Sin shell, con la lista de argumentos tal cual.
* Con PLAZO por llamada: al vencer, `subprocess.run` mata el proceso y se
  levanta `TimeoutExpired`, que el proveedor convierte en el diagnostico de
  ESA pagina (`OCR_TIEMPO_AGOTADO`).
* En el MISMO grupo de procesos que quien lo lanza, A PROPOSITO: el hijo del
  trabajo (`jobs/limites.ejecutar_aislado`) es lider de su grupo y, al
  cancelar o vencer el plazo del trabajo, el padre mata el GRUPO entero
  (`os.killpg`). Un binario con su propia sesion se escaparia de ese
  `killpg`; por eso aqui no hay `start_new_session` ni `setpgrp`.
"""
from __future__ import annotations

import subprocess
from typing import Mapping, Optional, Sequence


def ejecutar(argv: Sequence[str], *, timeout: float,
             env: Optional[Mapping[str, str]] = None) -> subprocess.CompletedProcess:
    """`subprocess.run(check=True, capture_output=True)` en bytes, con plazo.

    Levanta `subprocess.TimeoutExpired` (con el proceso ya muerto) o
    `subprocess.CalledProcessError`.
    """
    return subprocess.run(
        list(argv),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=timeout,
        env=dict(env) if env is not None else None,
    )


__all__ = ["ejecutar"]
