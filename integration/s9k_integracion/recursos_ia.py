"""Guarda de recursos del servidor de IA antes de inferir, y `keep_alive` condicionado.

La memoria libre del servidor de IA no basta: comparte hipervisor con producción y
puede sobrarle memoria mientras el hipervisor ya está paginando. Por eso la señal
la pone el despliegue con `S9K_IA_GUARDA_CMD`: una orden que devuelve 0 si se
puede cargar un modelo y otra cosa si no. Sin salida válida, no se infiere.

- Guarda configurada y en verde: se usa el `keep_alive` pedido.
- Guarda configurada y en rojo, caducada o ilegible: `RecursosInsuficientes`.
- Sin guarda: no hay señal; el `keep_alive` se recorta a `SIN_SENAL` (basta para que
  el modelo siga cargado entre llamadas seguidas de un trabajo).
"""
from __future__ import annotations

import os
import shlex
import subprocess

from .errores import ConfiguracionInvalida
from .fases import segundos_keep_alive

VARIABLE = "S9K_IA_GUARDA_CMD"
SIN_SENAL = "5m"
PLAZO_GUARDA_S = 120.0


class RecursosInsuficientes(ConfiguracionInvalida):
    """El servidor de IA no admite ahora una carga."""

    codigo = "recursos_insuficientes"


def preparar(keep_alive: str, *, orden: str | None = None, plazo_s: float = PLAZO_GUARDA_S) -> tuple[str, str]:
    """Devuelve (keep_alive efectivo, decisión). Se llama antes de la primera inferencia."""
    orden = os.environ.get(VARIABLE, "") if orden is None else orden
    if not orden.strip():
        recortado = SIN_SENAL if segundos_keep_alive(keep_alive) > segundos_keep_alive(SIN_SENAL) else keep_alive
        return recortado, "sin_guarda"
    try:
        rc = subprocess.run(shlex.split(orden), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=plazo_s, check=False).returncode
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise RecursosInsuficientes(f"la guarda de recursos no respondió ({type(exc).__name__})") from exc
    if rc != 0:
        raise RecursosInsuficientes(f"la guarda de recursos rechaza la carga (código {rc})")
    return keep_alive, "guarda_en_verde"
