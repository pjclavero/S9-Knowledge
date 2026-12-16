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

Editar, fusionar o eliminar una entidad ya aplicada, reevaluarla y la
navegación temporal NO tienen superficie web hoy (el panel G es de solo
lectura por diseño, docs/77). No se fingen aquí: no aparecen.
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


def ve_procedencia(user: Any) -> bool:
    """¿Puede pedir `/api/entities/{id}/procedencia`? Mismo rol que la ruta."""
    return bool(user is not None and chassis._user_passes(user, "reviewer"))


__all__ = ["CORRECCIONES", "correcciones_para", "ve_procedencia"]
