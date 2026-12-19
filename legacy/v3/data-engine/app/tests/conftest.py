"""Config de pytest para data-engine: añade `data-engine/app` a sys.path.

Los paquetes del proyecto (`media`, `jobs`, `access`, `schemas`, ...) son top-level bajo
`data-engine/app`. Se calcula la ruta de forma portable (no rutas fijas de
despliegue) para que los tests corran igual en Windows y en VM105.
"""
import sys
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))


@pytest.fixture(autouse=True)
def _contexto_de_ollama_limpio():
    """El suelo de `num_ctx` vive en el proceso: que un test no lo herede de otro."""
    yield
    modulo = sys.modules.get("knowledge_v3.extraction.ollama_client")
    if modulo is not None:
        modulo.reiniciar_suelo_de_contexto()
