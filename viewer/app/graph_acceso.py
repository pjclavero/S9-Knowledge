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

La navegación temporal vive en `app.graph_temporal`.

Carril E: editar, retractar, fusionar y cambiar la visibilidad de una entidad
o un hecho YA APLICADO tienen ya superficie web (`correccion_web_para` y
`ficha_de_correccion`): cinco capacidades declaradas del hueco B
(`/panel/operations/correcciones/*`, admin, CSRF, auditadas) que construyen un
PLAN SELLADO (`knowledge_v3.correction_plan`) y lo aplican por el apply de
siempre; se deshacen con G-1. Se ofrecen sólo si las cinco rutas están
montadas, el hueco B encendido y quien mira es admin.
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


# ---------------------------------------------------------------------------
# Carril E: CORREGIR desde la ficha (entidad y árbol)
# ---------------------------------------------------------------------------

#: (clave del formulario, nombre de ruta). Las cinco o ninguna.
RUTAS_DE_CORRECCION: tuple = (
    ("editar", "chassis_operations_correccion_editar"),
    ("retractar", "chassis_operations_correccion_retractar"),
    ("fusionar", "chassis_operations_correccion_fusionar"),
    ("visibilidad", "chassis_operations_correccion_visibilidad"),
    ("aplicar", "chassis_operations_correccion_aplicar"),
)

#: Techo de lo que la ficha ofrece (hechos que se pueden corregir uno a uno y
#: entidades candidatas a fusionar). No es un límite de seguridad.
MAX_HECHOS_EN_FICHA = 50
MAX_CANDIDATAS_DE_FUSION = 200


def correccion_web_para(app: Any, user: Any, request: Any = None) -> Optional[dict]:
    """`{urls, csrf_token, niveles, motivos_retractar, motivo_retractar}` o None.

    Mismo criterio que `reevaluacion_para`: admin, hueco B encendido y las
    rutas montadas de verdad (resueltas por NOMBRE). Si falta una, no se
    ofrece ninguna: un formulario que daría 404 sería fingir la acción.
    """
    if user is None or not chassis._user_passes(user, "admin"):
        return None
    slot = _hueco("B")
    if slot is None or not chassis.slot_enabled(slot):
        return None
    urls = {}
    for clave, nombre in RUTAS_DE_CORRECCION:
        try:
            urls[clave] = str(app.url_path_for(nombre))
        except Exception:  # noqa: BLE001 - ruta no montada: no se ofrece nada
            return None
    try:
        urls["deshacer"] = str(app.url_path_for("chassis_operations_deshacer_confirmar"))
    except Exception:  # noqa: BLE001
        urls["deshacer"] = None
    token = ""
    if request is not None:
        from app.routers.chassis_operations import _csrf  # noqa: PLC0415

        token = _csrf(request)
    from app.services import v3_correccion  # noqa: PLC0415

    return {"urls": urls, "csrf_token": token, **v3_correccion.catalogo()}


#: Avisos que la ficha sabe pintar tras una corrección: SOLO los del catálogo.
def _aviso_de_correccion(codigo: Optional[str]) -> Optional[dict]:
    if not codigo:
        return None
    from app import panel_errors  # noqa: PLC0415

    frase = panel_errors.CATALOGO.get(str(codigo))
    if frase is None:
        return None
    tipo = "ok" if codigo in ("CORRECTION_APPLIED", "CORRECTION_PENDING") else "error"
    return {"tipo": tipo, "code": str(codigo), "message": frase}


def ficha_de_correccion(request: Any, user: Any, provider: Any, node: dict) -> Optional[dict]:
    """Lo que la ficha de UNA entidad necesita para pintar los formularios.

    Todo sale de lo que ESTE lector ve (`provider` es el filtrado): los hechos
    son los visibles de la entidad y las candidatas a fusión son las entidades
    visibles del MISMO juego y el MISMO ámbito. El servidor lo vuelve a
    comprobar al recibir el formulario; aquí sólo se decide qué ofrecer.
    """
    base = correccion_web_para(getattr(request, "app", None), user, request)
    if base is None or not isinstance(node, dict):
        return None
    workspace = str(node.get("workspace") or "")
    entity_id = str(node.get("entity_id") or node.get("id") or "")
    if not workspace or not entity_id:
        return None
    hechos = []
    try:
        crudos = provider.list_assertions(workspace, subject_entity_id=entity_id)
    except Exception:  # noqa: BLE001 - sin hechos se ofrece lo demás
        crudos = []
    nombres: dict = {}
    for a in list(crudos or [])[:MAX_HECHOS_EN_FICHA]:
        objeto = a.get("object_entity_id")
        if objeto not in nombres:
            try:
                otro = provider.entity(objeto) if objeto else None
            except Exception:  # noqa: BLE001
                otro = None
            nombres[objeto] = (otro or {}).get("label") or str(objeto or "?")
        hechos.append({
            "id": a.get("assertion_id"),
            "texto": " ".join(filter(None, [
                str(node.get("label") or entity_id),
                "no" if a.get("negated") else "",
                str(a.get("predicate") or "?"),
                nombres[objeto],
            ])),
            "nivel": a.get("visibility"),
        })
    candidatas = []
    try:
        items, _total = provider.list_entities(
            workspace, limit=MAX_CANDIDATAS_DE_FUSION, offset=0)
    except Exception:  # noqa: BLE001
        items = []
    for n in items or []:
        nid = n.get("entity_id") or n.get("id")
        if not nid or nid == entity_id:
            continue
        if n.get("partida_id") != node.get("partida_id"):
            continue
        candidatas.append({"id": nid, "nombre": n.get("label") or nid,
                           "tipo": n.get("type") or ""})
    candidatas.sort(key=lambda c: (str(c["nombre"]).lower(), str(c["id"])))
    consulta = getattr(request, "query_params", {}) or {}
    apply_id = str(consulta.get("apply") or "")
    pendiente = str(consulta.get("pendiente") or "")
    return {
        **base,
        "entidad": {
            "id": entity_id,
            "nombre": node.get("label") or entity_id,
            "tipo": node.get("type") or "",
            "alias": ", ".join(str(x) for x in (node.get("aliases") or [])),
            "nivel": node.get("visibility"),
        },
        # Retractada o absorbida: ya no hay nada vigente que corregir; la
        # ficha sólo enseña el aviso y el enlace para deshacer.
        "cerrada": str(node.get("status") or "") in ("RETRACTED", "SUPERSEDED"),
        "hechos": hechos,
        "candidatas": candidatas,
        "aviso": _aviso_de_correccion(consulta.get("correccion")),
        "apply_id": apply_id if apply_id.startswith("apply:") else "",
        "pendiente": pendiente if pendiente.startswith("correccion:") else "",
    }


__all__ = ["CORRECCIONES", "RUTAS_DE_CORRECCION", "correccion_web_para",
           "correcciones_para", "ficha_de_correccion", "handles_de_documentos",
           "reevaluacion_para", "ve_procedencia"]
