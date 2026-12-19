"""Puente del visor hacia el almacén de proveedores de IA del motor (Encargo D).

El almacén y sus reglas (cifrado, tope de visibilidades de un remoto, prueba de
conexión) viven en `knowledge_v3.proveedores_ia`, el MISMO módulo que lee el
worker en cada trabajo: no hay una segunda autoridad en el visor. Mismo patrón
de importación que `app.services.v3_review._engine_review_paths`: se añade
`data-engine/app/` a `sys.path` (visor -> motor sí; motor -> visor no).
"""
from __future__ import annotations

import sys
from pathlib import Path


def modulo():
    data_engine_app_dir = Path(__file__).resolve().parents[3] / "data-engine" / "app"
    if str(data_engine_app_dir) not in sys.path:
        sys.path.insert(0, str(data_engine_app_dir))
    from knowledge_v3 import proveedores_ia  # type: ignore  # noqa: PLC0415

    return proveedores_ia
