"""Procedencia de una ENTIDAD del árbol de conocimiento (carril D).

Al pulsar un nodo de `/graph` (o abrir su ficha) se ve de dónde sale lo que el
sistema sabe de él: documento, página y fragmento citado. Es la MISMA política
que ya rige `/panel/resultado/.../hecho/...` (docs/v3/64 §2), aplicada a otra
puerta de entrada:

* La entidad tiene que ser visible para quien mira (`provider.entity`, el
  proveedor FILTRADO). Si no, `None` -> 404, indistinguible de inexistente.
* Un hecho —y por él su evidencia— se entrega **si y sólo si TODOS sus
  extremos de entidad son visibles** para quien mira.
* Sólo el fragmento que SOSTIENE el hecho (`fragments_supporting`), nunca el
  episodio entero; del episodio y de la fuente, sólo sus listas blancas.
* Sólo hechos VIGENTES (`neo4j_provider._ESTADOS_VIGENTES`).
* Sin lector de procedencia (fuente que no es Neo4j) -> `ProcedenciaNoDisponible`
  (503), nunca «sin procedencia».

No hay ninguna ACL nueva ni ninguna escritura.
"""
from __future__ import annotations

from typing import Any, Optional

from app.labels import relation_label
from app.providers.neo4j_provider import _ESTADOS_VIGENTES
from app.providers.provenance_reader import ProvenanceReader
from app.services.result_provenance import (
    ProcedenciaNoDisponible,
    PROVENANCE_READER_UNAVAILABLE,
    _entidad_visible,
    _workspace_autorizado,
)

#: Tope de hechos por ficha: la ficha lateral no es un volcado.
LIMITE_HECHOS = 30
#: Tope de fragmentos por hecho.
LIMITE_FRAGMENTOS = 5

__all__ = ["LIMITE_HECHOS", "LIMITE_FRAGMENTOS", "procedencia_de_entidad"]


def _nombre(nodo: Optional[dict]) -> str:
    return (nodo or {}).get("label") or ""


def procedencia_de_entidad(provider: Any, reader: Optional[ProvenanceReader],
                           entity_id: str) -> Optional[dict]:
    """`{"entity_id", "workspace", "estado", "hechos": [...]}` o `None` (404).

    `estado`: `DISPONIBLE` (hay hechos con su cita), `VACIO` (la entidad no
    tiene hechos vigentes visibles) o `ERROR` (la lectura falló: no se publica
    un cero que nadie ha medido).
    """
    nodo = _entidad_visible(provider, entity_id)
    if nodo is None:
        return None
    workspace = nodo.get("workspace") or ""
    if not workspace or not _workspace_autorizado(provider, workspace):
        return None
    if reader is None:
        raise ProcedenciaNoDisponible(PROVENANCE_READER_UNAVAILABLE)

    base = {"entity_id": entity_id, "workspace": workspace}
    try:
        aserciones = reader.assertions_of_entity(workspace, entity_id, LIMITE_HECHOS)
    except Exception:  # noqa: BLE001 - nada técnico cruza esta frontera
        return {**base, "estado": "ERROR", "hechos": []}

    visibles: dict[str, Optional[dict]] = {entity_id: nodo}

    def _visible(eid: Optional[str]) -> Optional[dict]:
        if not eid:
            return None
        if eid not in visibles:
            visibles[eid] = _entidad_visible(provider, eid)
        return visibles[eid]

    hechos = []
    for a in aserciones:
        if a.get("status") not in _ESTADOS_VIGENTES:
            continue
        sujeto = _visible(a.get("subject_entity_id"))
        if sujeto is None:
            continue
        objeto = None
        if a.get("object_entity_id"):
            objeto = _visible(a["object_entity_id"])
            if objeto is None:
                continue
        try:
            fragmentos = reader.fragments_supporting(workspace, a["assertion_id"])
        except Exception:  # noqa: BLE001
            fragmentos = None
        citas = []
        for fr in (fragmentos or [])[:LIMITE_FRAGMENTOS]:
            fuente = None
            if fr.get("source_asset_id"):
                try:
                    fuente = reader.source(workspace, fr["source_asset_id"])
                except Exception:  # noqa: BLE001
                    fuente = None
            pagina = fr.get("page")
            if pagina is None and fr.get("episode_id"):
                try:
                    episodio = reader.episode(workspace, fr["episode_id"])
                except Exception:  # noqa: BLE001
                    episodio = None
                pagina = (episodio or {}).get("page")
            citas.append({
                "documento": (fuente or {}).get("original_name"),
                "pagina": pagina,
                "cita": fr.get("literal_text"),
            })
        hechos.append({
            "assertion_id": a.get("assertion_id"),
            "sujeto": _nombre(sujeto),
            "predicado": relation_label(a.get("predicate") or ""),
            "objeto": _nombre(objeto) if objeto else None,
            "negado": a.get("negated") is True,
            # `None` = la lectura de fragmentos falló; `[]` = no consta cita.
            "citas": None if fragmentos is None else citas,
        })
    return {**base, "estado": "DISPONIBLE" if hechos else "VACIO", "hechos": hechos}
