# -*- coding: utf-8 -*-
"""F-2. Servir el RECORTE de la region de un fragmento, y nada mas.

El recorte lo escribe la ingesta (`knowledge_v3.recortes`) junto al paquete de
revision. Este modulo NO decide quien lo ve: lo deciden las rutas que lo
llaman, con la MISMA politica que el fragmento (la propuesta de revision o la
asercion del resultado). Aqui solo se resuelve la ruta (la UNICA derivacion,
`review_paths.ruta_del_recorte`) y se leen los bytes con sus comprobaciones:

* el fichero tiene que ser un PNG (firma) y pequeno (`TAMANO_MAXIMO`);
* ningun valor de la peticion llega a la ruta: el nombre es un hash del juego
  y del fragmento;
* la respuesta no se cachea fuera (`private, no-store`) ni se reinterpreta
  (`nosniff`).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode

#: Un recorte guardado mide unas decenas de KB; esto es un techo, no un objetivo.
TAMANO_MAXIMO = 2 * 1024 * 1024
FIRMA_PNG = b"\x89PNG\r\n\x1a\n"


def _review_paths():
    """El resolvedor CANONICO de rutas del motor (`knowledge_v3.review_paths`).

    Mismo puente que `app.services.v3_review._engine_review_paths`, sin pasar
    por el servicio de revision: la ficha del resultado usa este modulo y NO
    puede alcanzar el almacen de revision ni el estado del plan (ver
    `test_LIMITE_esta_superficie_no_puede_ver_el_estado_del_plan`). Solo
    resuelve rutas; no lee propuestas.
    """
    data_engine_app_dir = Path(__file__).resolve().parents[2] / "data-engine" / "app"
    if str(data_engine_app_dir) not in sys.path:
        sys.path.insert(0, str(data_engine_app_dir))
    from knowledge_v3 import review_paths  # type: ignore

    return review_paths


def almacen() -> Optional[Path]:
    """Donde la ingesta deja los recortes (el almacen de propuestas), o `None`.

    UNICA derivacion: `review_paths.default_proposals_dir` del motor. Sin motor
    montado no hay recortes, no una ruta inventada.
    """
    try:
        return Path(_review_paths().default_proposals_dir())
    except (ImportError, RuntimeError):  # pragma: no cover - entorno sin data-engine
        return None


def ruta(base: Path, workspace: str, fragment_id: str) -> Path:
    return _review_paths().ruta_del_recorte(Path(base), workspace, fragment_id)


def fragmento_con_region(evidencia: Any) -> Optional[str]:
    """El `fragment_id` de una evidencia CON caja, o `None`."""
    from app.evidence_region import region_en_porcentaje

    if not isinstance(evidencia, dict):
        return None
    fragment_id = evidencia.get("fragment_id")
    if not isinstance(fragment_id, str) or not fragment_id:
        return None
    if region_en_porcentaje(evidencia.get("bbox")) is None:
        return None
    return fragment_id


def leer(base: Path, workspace: str, fragment_id: str) -> Optional[bytes]:
    """Los bytes del recorte, o `None` si no hay (o no es un PNG acotado)."""
    try:
        fichero = ruta(base, workspace, fragment_id)
        if not fichero.is_file() or fichero.stat().st_size > TAMANO_MAXIMO:
            return None
        datos = fichero.read_bytes()
    except OSError:
        return None
    return datos if datos.startswith(FIRMA_PNG) else None


def existe(base: Path, workspace: str, fragment_id: str) -> bool:
    try:
        fichero = ruta(base, workspace, fragment_id)
        return fichero.is_file() and fichero.stat().st_size <= TAMANO_MAXIMO
    except OSError:
        return False


def respuesta(datos: bytes) -> "Response":
    # FastAPI se importa AQUI, no arriba: el servicio de revision importa este
    # modulo y el motor (sin FastAPI) importa ese servicio en sus pruebas.
    from fastapi.responses import Response

    return Response(
        content=datos,
        media_type="image/png",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def url_de_revision(workspace: str, proposal_id: str) -> str:
    return "/v3/review/recorte?" + urlencode(
        {"workspace": workspace, "proposal_id": proposal_id})


def url_de_resultado(apply_id: str, assertion_id: str, fragment_id: str,
                     workspace: str) -> str:
    return (f"/panel/resultado/{quote(apply_id, safe='')}/hecho/"
            f"{quote(assertion_id, safe='')}/recorte?"
            + urlencode({"fragmento": fragment_id, "workspace": workspace}))


__all__ = [
    "TAMANO_MAXIMO", "existe", "fragmento_con_region", "leer", "respuesta", "ruta",
    "url_de_resultado", "url_de_revision",
]
