"""Qué puede hacer QUIEN MIRA el árbol de conocimiento (`/graph`), ya resuelto.

Carril D, punto 4 («corrección del conocimiento desde la web»). La ficha de un
nodo enlaza las superficies de corrección QUE YA EXISTEN; este módulo no crea
ninguna. Cada enlace sale de resolver el NOMBRE de la ruta contra lo que está
montado de verdad (`chassis.route_index`), con el mismo filtro de rol que el
menú (`chassis._user_passes`) y quitando lo que vive en un hueco apagado: un
enlace que devolvería 403 o 404 sería fingir la acción.

Superficies existentes (y sólo éstas):

* revisión V3 (`v3_review_queue`): aprobar, rechazar o corregir una propuesta
  y deshacer una decisión (`/v3/review/undo`) — rol reviewer;
* panel de operaciones (`chassis_operations`, hueco B): sellar y aplicar el
  plan revisado y DESHACER una aplicación (G-1) — rol admin;
* altas de entidad y enlace con una existente (`chassis_operations_altas`,
  hueco B) — rol admin.

* reevaluar un documento: volver a pedir su ingesta (`reevaluacion_para`,
  capacidad `ingesta_de_fuente`) — rol admin, hueco B.

La navegación temporal vive en `app.graph_temporal`. Editar, fusionar y
retractar una entidad o un hecho YA APLICADO no tienen superficie web: el
motor no tiene todavía quien construya y selle esos planes (ver el informe
del carril D). No se fingen aquí: no aparecen.
"""
from __future__ import annotations

from typing import Any, Optional

from app import chassis

#: (clave, nombre de ruta, rol mínimo, hueco o None, etiqueta).
CORRECCIONES: tuple = (
    ("revision", "v3_review_queue", "reviewer", None,
     "Revisar propuestas: aprobar, rechazar, corregir o deshacer una decisión"),
    ("deshacer", "chassis_operations", "admin", "B",
     "Operaciones: sellar, aplicar o deshacer una aplicación"),
    ("altas", "chassis_operations_altas", "admin", "B",
     "Dar de alta una entidad o enlazarla con una existente"),
)


def _hueco(clave: Optional[str]):
    if clave is None:
        return None
    return next((s for s in chassis.FEATURE_SLOTS if s.key == clave), None)


def correcciones_para(app: Any, user: Any) -> list[dict]:
    """`[{clave, etiqueta, url}]` que ESTE usuario puede abrir ahora mismo."""
    if user is None:
        return []
    try:
        indice = chassis.route_index(app)
    except Exception:  # noqa: BLE001 - sin índice no se ofrece nada
        return []
    salida = []
    for clave, ruta, rol, hueco, etiqueta in CORRECCIONES:
        if ruta not in indice or not chassis._user_passes(user, rol):
            continue
        slot = _hueco(hueco)
        if hueco is not None and (slot is None or not chassis.slot_enabled(slot)):
            continue
        salida.append({"clave": clave, "etiqueta": etiqueta, "url": indice[ruta]})
    return salida


def reevaluacion_para(app: Any, user: Any, request: Any = None) -> Optional[dict]:
    """REEVALUAR un documento = volver a pedir su ingesta, por la capacidad que
    YA existe (`ingesta_de_fuente`, `POST /panel/operations/ingestas`, hueco B,
    admin, CSRF, auditada). `{url, csrf_token}` o `None` si no puede.
    """
    if user is None or not chassis._user_passes(user, "admin"):
        return None
    slot = _hueco("B")
    if slot is None or not chassis.slot_enabled(slot):
        return None
    try:
        url = app.url_path_for("chassis_operations_ingesta")
    except Exception:  # noqa: BLE001 - ruta no montada: no se ofrece
        return None
    token = ""
    if request is not None:
        from app.routers.chassis_operations import _csrf  # noqa: PLC0415

        token = _csrf(request)
    return {"url": str(url), "csrf_token": token}


def handles_de_documentos(workspace: str, nombres: list) -> dict:
    """`{nombre de documento: handle}` del catálogo del SERVIDOR, sólo si el
    nombre identifica UNA fuente de ese juego. Un nombre ambiguo no se ofrece:
    elegir una de dos sería reevaluar otro documento."""
    if not workspace or not nombres:
        return {}
    from app import sources_catalog  # noqa: PLC0415

    try:
        fuentes = sources_catalog.listar_fuentes()
    except Exception:  # noqa: BLE001 - sin catálogo no se ofrece reevaluar
        return {}
    buscados = {str(n) for n in nombres if n}
    vistos: dict[str, list] = {}
    for f in fuentes:
        nombre = getattr(getattr(f, "ruta", None), "name", None)
        ambito = getattr(f, "ambito", None)
        ws = getattr(ambito, "workspace", None)
        if nombre in buscados and (ws is None or ws == workspace):
            vistos.setdefault(nombre, []).append(f.handle)
    return {n: hs[0] for n, hs in vistos.items() if len(hs) == 1}


def ve_procedencia(user: Any) -> bool:
    """¿Puede pedir `/api/entities/{id}/procedencia`? Mismo rol que la ruta."""
    return bool(user is not None and chassis._user_passes(user, "reviewer"))


__all__ = ["CORRECCIONES", "correcciones_para", "handles_de_documentos",
           "reevaluacion_para", "ve_procedencia"]
