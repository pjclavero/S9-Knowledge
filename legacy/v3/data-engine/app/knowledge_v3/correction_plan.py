# -*- coding: utf-8 -*-
"""Correccion de conocimiento YA APLICADO como PLAN SELLADO (carril E).

QUE RESUELVE
------------
El arbol ya se podia navegar en el tiempo, reevaluar y deshacer (G-1). Lo que
no existia era CORREGIR lo que ya esta escrito: editar el nombre, el tipo o
los alias de una entidad; retractar una entidad o un hecho; fusionar dos
entidades del mismo juego; y cambiar la visibilidad de algo con un
`EXPLICIT_VISIBILITY_OVERRIDE` auditado (docs/89 §3).

COMO, Y POR QUE ASI
-------------------
Una correccion NO edita Neo4j. Es un `graph-mutation-plan` corriente que:

* se CONSTRUYE aqui desde lo que se OBSERVO en el grafo (cada operacion lleva
  `expected_version` y `expected_hash` leidos del nodo: si el grafo se mueve
  entre la lectura y el apply, el writer aborta el plan entero);
* se SELLA con `seal_plan` (claves de idempotencia, `decision_hash`,
  `plan_hash`) y se VALIDA contra el contrato congelado
  (`GraphMutationPlan.from_dict`) antes de devolverlo;
* se APLICA por el camino normal (`apply_v3` -> `GraphWriter`): gate, admision,
  una transaccion, verificacion de efectos y documento de reversion;
* se DESHACE con G-1, porque cada cierre guarda el valor previo de lo que
  cambia y `rollback.restore_properties_query` sabe volver a ponerlo.

El modelo es el del ledger temporal (docs/v3/06): **nada se borra**. Retractar
es `status=RETRACTED` + `valid_to` + motivo de catalogo; fusionar es cerrar la
entidad absorbida con `superseded_by` y re-proyectar sus hechos sobre la
superviviente (aserciones NUEVAS, con su identidad derivada de la misma
funcion que el motor, y las viejas `SUPERSEDED` con `superseded_by`).

LO QUE docs/v3/06 PRESCRIBE Y LO QUE NO
---------------------------------------
docs/v3/06 legisla las AFIRMACIONES («una afirmacion nunca se muta»): por eso
retractar o re-anclar un hecho cierra el viejo y, si hace falta, crea otro.
Para las ENTIDADES no prescribe una supersesion por entidad nueva; la edicion
de nombre/tipo/alias es por tanto la MINIMA: un `UPDATE_ENTITY` en el sitio,
con motivo de catalogo `CORRECTED_EXTRACTION`, version avanzada, `state_hash`
recalculado y el valor previo guardado para G-1. El tipo cambia la PROPIEDAD
`entity_type` (la que lee el visor); la etiqueta Neo4j del alta no se toca
porque quitar una etiqueta exige `REMOVE`, que el writer prohibe.

AMBITO (docs/v3/49)
-------------------
El plan opera en el ambito DEL NODO (capa juego o su partida). Una fusion solo
entre dos entidades del MISMO juego y del MISMO ambito, y nunca si algun hecho
vivo de la absorbida esta en otro ambito: un plan no puede cruzar partidas
(`PLAN_SCOPE_CROSS_PARTIDA`) y mezclar seria exactamente eso.

Este modulo es PURO salvo por `leer`, el callable de LECTURA que le da quien
llama (el visor lo ata a una sesion de solo lectura). No escribe nada.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from .contracts.base import CONTRACT_VERSION, provider_step, seal_plan, sha256_hash
from .contracts.mutation_plan import GraphMutationPlan
from .engine.planner import PAYLOAD_FIELDS, assertion_identity
from .writer import cypher
from .writer import correction_reasons as motivos
from .writer.state import effective_state_hash
from .writer.visibility import NIVELES_INICIALES

__all__ = [
    "CorrectionError",
    "CorrectionBuild",
    "JOB_PREFIX",
    "es_job_de_correccion",
    "observar_entidad",
    "observar_asercion",
    "observar_hechos_de",
    "build_retract_entity",
    "build_retract_assertion",
    "build_edit_entity",
    "build_visibility_override",
    "build_merge",
    "EDITABLE_FIELDS",
]

STEP_SEAL = "correction.seal"
SEALER_NAME = "s9k.correction.seal"
SEALER_VERSION = "1"
PLAN_TTL_SECONDS = 86400

#: Prefijo del `job_id` con el que el almacen de planes guarda una correccion.
#: Una correccion no nace de una corrida de ingesta: su «corrida» es ella misma.
JOB_PREFIX = "correccion:"

REASON_LOCAL_APPROVED = "LOCAL_APPROVED"
REASON_HUMAN_APPROVED = "HUMAN_APPROVED"

ESTADOS_CERRADOS = frozenset({"SUPERSEDED", "RETRACTED"})

#: Campos que la edicion admite desde la web. `name` arrastra a
#: `canonical_name` (la proyeccion publica del writer) y, si la entidad lo
#: tenia, a `display_name`: las tres dicen lo mismo y el visor lee la primera
#: que haya.
EDITABLE_FIELDS = ("name", "entity_type", "aliases")

_STABLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")
_GAME_PROFILE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
_TOKEN = re.compile(r"^[A-Z][A-Za-z0-9_]{0,63}\Z")
_DIRECCIONES = frozenset({"SUBJECT_TO_OBJECT", "OBJECT_TO_SUBJECT", "UNDIRECTED"})
_MAX_FRAGMENTOS = 64
_MAX_ALIAS = 32
_MAX_TEXTO = 200


class CorrectionError(ValueError):
    """Una correccion que no se puede construir. `code` es estable."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass(frozen=True)
class CorrectionBuild:
    """El plan sellado y lo que la pantalla y la auditoria necesitan decir."""

    plan_doc: dict
    action: str
    reason_code: str
    target_id: str
    decision_id: str
    job_id: str
    partida_id: Optional[str]
    summary: dict = field(default_factory=dict)

    @property
    def plan_id(self) -> str:
        return self.plan_doc["plan_id"]

    @property
    def plan_hash(self) -> str:
        return self.plan_doc["plan_hash"]["value"]


def es_job_de_correccion(job_id: Any) -> bool:
    return isinstance(job_id, str) and job_id.startswith(JOB_PREFIX)


# --- Lectura (solo lectura, por el callable que da quien llama) ------------
Leer = Callable[[Any], list]


def _props(fila: Any, campo: str = "props") -> Optional[dict]:
    if fila is None:
        return None
    valor = fila.get(campo) if isinstance(fila, Mapping) else None
    if valor is None:
        return None
    return dict(valor)


def observar_entidad(leer: Leer, workspace: str, entity_id: str) -> Optional[dict]:
    filas = list(leer(cypher.read_entity_for_correction(entity_id, workspace)) or [])
    return _props(filas[0]) if filas else None


def observar_asercion(
    leer: Leer, workspace: str, assertion_id: str
) -> Optional[tuple[dict, int]]:
    filas = list(leer(cypher.read_assertion_for_correction(assertion_id, workspace)) or [])
    if not filas:
        return None
    props = _props(filas[0])
    if props is None:
        return None
    return props, int(filas[0].get("proyecciones") or 0)


def observar_hechos_de(leer: Leer, workspace: str, entity_id: str) -> list[tuple[dict, int]]:
    fuera = []
    for fila in leer(cypher.assertions_touching_entity_query(entity_id, workspace)) or []:
        props = _props(fila)
        if props is not None:
            fuera.append((props, int(fila.get("proyecciones") or 0)))
    return fuera


def _observar_existentes(leer: Leer, workspace: str, ids: Iterable[str]) -> dict:
    ids = sorted({i for i in ids if i})
    if not ids:
        return {}
    return {
        str(p.get("assertion_id")): p
        for p in (_props(f) for f in leer(cypher.read_assertions_by_id_query(ids, workspace)) or [])
        if p is not None
    }


# --- Piezas comunes ---------------------------------------------------------
def _expira(now: str) -> str:
    momento = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (momento + timedelta(seconds=PLAN_TTL_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _vivo(props: Mapping[str, Any]) -> bool:
    return str(props.get("status") or "") not in ESTADOS_CERRADOS


def _version(props: Mapping[str, Any], que: str) -> int:
    version = props.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise CorrectionError(
            "CORRECTION_TARGET_UNVERSIONED",
            f"{que} no tiene version: no se puede corregir sin control optimista",
        )
    return version


def _hash(props: Mapping[str, Any]) -> dict:
    return {"algorithm": "sha256", "value": effective_state_hash(dict(props))}


def _ancla(props: Mapping[str, Any], que: str) -> dict:
    return {"version": _version(props, que), "state_hash": _hash(props)["value"]}


def _stable(valor: Any, defecto: str) -> str:
    texto = str(valor) if valor is not None else ""
    return texto if _STABLE_ID.match(texto) else defecto


def _texto(valor: Any, defecto: str, maximo: int = 64) -> str:
    texto = str(valor).strip() if valor is not None else ""
    return texto[:maximo] if texto else defecto


def _fragmentos(*nodos: Mapping[str, Any]) -> list[str]:
    vistos: list[str] = []
    for nodo in nodos:
        for f in nodo.get("evidence_fragment_ids") or []:
            f = str(f)
            if _STABLE_ID.match(f) and f not in vistos:
                vistos.append(f)
            if len(vistos) >= _MAX_FRAGMENTOS:
                return vistos
    return vistos


def _scope(workspace: str, partida_id: Optional[str]) -> dict:
    """Raiz `partida_id` + bloque `scope`, o nada. La misma regla que el sellado."""
    if partida_id is None:
        return {}
    return {
        "partida_id": partida_id,
        "scope": {"layer": "PARTIDA", "game_id": workspace, "partida_id": partida_id},
    }


def _contexto(nodo: Mapping[str, Any]) -> dict:
    """Versiones y coleccion del plan: las del nodo que se corrige."""
    perfil = str(nodo.get("game_profile") or "generic")
    return {
        "engine_version": _texto(nodo.get("engine_version"), "3.0.0"),
        "ontology_version": _texto(nodo.get("ontology_version"), "unknown"),
        "game_profile": perfil if _GAME_PROFILE.match(perfil) else "generic",
        "collection_id": _stable(nodo.get("collection_id"), "collection:correccion"),
    }


def _partida(nodo: Mapping[str, Any]) -> Optional[str]:
    valor = nodo.get("partida_id")
    if valor is None:
        return None
    if not isinstance(valor, str) or not _STABLE_ID.match(valor):
        raise CorrectionError(
            "CORRECTION_SCOPE_INVALID", "el ambito del nodo no es legible"
        )
    return valor


def _op(
    n: int,
    clave: str,
    tipo: str,
    decision_id: str,
    *,
    target: Optional[str] = None,
    assertion: Optional[str] = None,
    payload: Mapping[str, Any],
    fragmentos: Sequence[str],
    expected_state: str,
    ancla: Optional[Mapping[str, Any]],
) -> dict:
    return {
        "operation_id": f"op:{clave}:{n:03d}",
        "operation_type": tipo,
        "decision_id": decision_id,
        "target_entity_id": target,
        "assertion_id": assertion,
        "payload": dict(payload),
        "evidence_fragment_ids": list(fragmentos),
        "idempotency_key": "",  # la deriva `seal_plan`
        "expected_state": expected_state,
        "expected_version": None if ancla is None else ancla["version"],
        "expected_hash": None if ancla is None else {
            "algorithm": "sha256", "value": ancla["state_hash"]},
    }


def _sellar(
    *,
    accion: str,
    workspace: str,
    target_id: str,
    nodo: Mapping[str, Any],
    partida_id: Optional[str],
    motivo: str,
    cambios: Mapping[str, Any],
    observado: Mapping[str, Any],
    now: str,
    decision: Mapping[str, Any],
    construir_ops: Callable[[str, str, list], list],
    summary: Mapping[str, Any],
) -> CorrectionBuild:
    """Cuerpo comun: identidad, decision, operaciones, sellado y validacion."""
    semilla = {
        "accion": accion,
        "workspace": workspace,
        "partida_id": partida_id,
        "target": target_id,
        "motivo": motivo,
        "cambios": dict(cambios),
        "observado": dict(observado),
        "now": now,
    }
    h = sha256_hash(semilla)["value"]
    corto = h[:32]
    clave = f"correccion:{corto}"
    decision_id = f"decision:{clave}"
    fragmentos = list(decision.get("evidence_fragment_ids") or []) or [f"fragment:{clave}"]
    decisiones = [{
        "decision_id": decision_id,
        "claim_id": f"claim:{clave}",
        "decision": "ACCEPT",
        "predicate": decision["predicate"],
        "direction": decision["direction"],
        "subject_entity_id": decision["subject_entity_id"],
        "object_entity_id": decision["object_entity_id"],
        "epistemic_status": "ASSERTED",
        "negated": False,
        "confidence": 1.0,
        "reason_codes": sorted({REASON_LOCAL_APPROVED, REASON_HUMAN_APPROVED, motivo}),
        "evidence_fragment_ids": fragmentos,
    }]
    operaciones = construir_ops(clave, decision_id, fragmentos)
    if not operaciones:
        raise CorrectionError("CORRECTION_NOTHING_TO_DO", "la correccion no cambia nada")
    ctx = _contexto(nodo)
    cuerpo = {
        "contract_id": GraphMutationPlan.CONTRACT_ID,
        "contract_version": CONTRACT_VERSION,
        "workspace": workspace,
        "source_asset_id": f"correccion:{corto}",
        "source_hash": sha256_hash({"correccion": semilla}),
        "provider_trace": [
            provider_step(STEP_SEAL, "local", SEALER_NAME, SEALER_VERSION,
                          ["decisions", "mutation_operations"]),
        ],
        "produced_by_step": STEP_SEAL,
        "plan_id": f"plan:{clave}",
        "plan_hash": sha256_hash("placeholder"),
        # El ancla del plan es LO OBSERVADO: versiones y hashes de todo lo que
        # el plan toca. Dos correcciones sobre el mismo estado comparten ancla;
        # en cuanto algo cambia, es otra.
        "snapshot_id": "snapshot:correccion:" + sha256_hash(dict(observado))["value"][:32],
        **ctx,
        "created_at": now,
        **_scope(workspace, partida_id),
        "expires_at": _expira(now),
        "decisions": decisiones,
        "mutation_operations": operaciones,
        "local_approval": {
            "approved": True,
            "decision_hash": sha256_hash("placeholder"),
            # LA CADENA DICE SOLO LO QUE SE COMPROBO: el contrato (abajo) y una
            # persona que pidio esta correccion desde la web, con su rol y su
            # CSRF comprobados por quien llama.
            "validator_chain": [
                {"validator": "structural", "version": CONTRACT_VERSION, "result": "PASS"},
                {"validator": "human_review", "version": SEALER_VERSION, "result": "PASS",
                 "reason_codes": [REASON_HUMAN_APPROVED, motivo]},
            ],
            "created_at": now,
            "approved_by": {"provider": "local", "name": SEALER_NAME,
                            "version": SEALER_VERSION},
        },
    }
    sellado = seal_plan(cuerpo)
    GraphMutationPlan.from_dict(sellado)
    return CorrectionBuild(
        plan_doc=sellado,
        action=accion,
        reason_code=motivo,
        target_id=target_id,
        decision_id=decision_id,
        job_id=f"{JOB_PREFIX}{corto}",
        partida_id=partida_id,
        summary=dict(summary),
    )


def _cierre_de_asercion(
    props: Mapping[str, Any], proyecciones: int, *, status: Optional[str], motivo: str,
    now: str, sucesor: Optional[str] = None, visibilidad: Optional[str] = None,
) -> dict:
    payload: dict[str, Any] = {"reason_code": motivo}
    if status is not None:
        payload["status"] = status
        payload["valid_to"] = now
    if sucesor is not None:
        payload["superseded_by"] = sucesor
    if visibilidad is not None:
        payload["visibility_override"] = visibilidad
    if proyecciones > 0:
        payload["apply_to_projection"] = True
    return payload


def _entidad_viva(props: Optional[Mapping[str, Any]], que: str) -> dict:
    if props is None:
        raise CorrectionError("CORRECTION_TARGET_MISSING", f"{que} no existe en este juego")
    if not _vivo(props):
        raise CorrectionError("CORRECTION_TARGET_CLOSED", f"{que} ya esta cerrada")
    return dict(props)


# --- Retractar --------------------------------------------------------------
def build_retract_entity(
    *, leer: Leer, workspace: str, entity_id: str, now: str, reason: Optional[str] = None,
) -> CorrectionBuild:
    """Retracta una entidad y, en cascada, sus hechos vivos de SU ambito.

    Los hechos vivos que la nombran desde OTRO ambito no se pueden tocar en
    este plan (cruzaria partidas): se cuentan y se dicen. El arbol ya no los
    dibuja --una arista exige sus dos extremos vigentes-- pero siguen siendo
    conocimiento de su partida.
    """
    motivo = _motivo(motivos.ACTION_RETRACT, reason)
    entidad = _entidad_viva(observar_entidad(leer, workspace, entity_id), "la entidad")
    partida = _partida(entidad)
    hechos = [(p, n) for p, n in observar_hechos_de(leer, workspace, entity_id) if _vivo(p)]
    propios = [(p, n) for p, n in hechos if p.get("partida_id") == partida]
    ajenos = len(hechos) - len(propios)
    observado = {entity_id: _ancla(entidad, "la entidad")}
    for p, _n in propios:
        observado[str(p["assertion_id"])] = _ancla(p, "el hecho")

    def ops(clave, decision_id, fragmentos):
        fuera = []
        for p, n in propios:
            fuera.append(_op(
                len(fuera) + 1, clave, "SUPERSEDE_ASSERTION", decision_id,
                assertion=str(p["assertion_id"]),
                payload=_cierre_de_asercion(p, n, status="RETRACTED", motivo=motivo, now=now),
                fragmentos=_fragmentos(p) or fragmentos,
                expected_state="WOULD_SUPERSEDE", ancla=observado[str(p["assertion_id"])],
            ))
        fuera.append(_op(
            len(fuera) + 1, clave, "UPDATE_ENTITY", decision_id, target=entity_id,
            payload={"status": "RETRACTED", "valid_to": now, "reason_code": motivo},
            fragmentos=_fragmentos(entidad) or fragmentos,
            expected_state="WOULD_UPDATE", ancla=observado[entity_id],
        ))
        return fuera

    return _sellar(
        accion=motivos.ACTION_RETRACT, workspace=workspace, target_id=entity_id,
        nodo=entidad, partida_id=partida, motivo=motivo, cambios={"status": "RETRACTED"},
        observado=observado, now=now,
        decision={"predicate": "CORRECCION_RETRACTAR", "direction": "UNDIRECTED",
                  "subject_entity_id": entity_id, "object_entity_id": entity_id,
                  "evidence_fragment_ids": _fragmentos(entidad)},
        construir_ops=ops,
        summary={"entidad": entity_id, "hechos_retractados": len(propios),
                 "hechos_en_otro_ambito": ajenos},
    )


def build_retract_assertion(
    *, leer: Leer, workspace: str, assertion_id: str, now: str, reason: Optional[str] = None,
) -> CorrectionBuild:
    """Retracta UN hecho y su arista proyectada. Nada se borra."""
    motivo = _motivo(motivos.ACTION_RETRACT, reason)
    leido = observar_asercion(leer, workspace, assertion_id)
    if leido is None:
        raise CorrectionError("CORRECTION_TARGET_MISSING", "el hecho no existe en este juego")
    props, proyecciones = leido
    if not _vivo(props):
        raise CorrectionError("CORRECTION_TARGET_CLOSED", "el hecho ya esta cerrado")
    partida = _partida(props)
    observado = {assertion_id: _ancla(props, "el hecho")}

    def ops(clave, decision_id, fragmentos):
        return [_op(
            1, clave, "SUPERSEDE_ASSERTION", decision_id, assertion=assertion_id,
            payload=_cierre_de_asercion(props, proyecciones, status="RETRACTED",
                                        motivo=motivo, now=now),
            fragmentos=_fragmentos(props) or fragmentos,
            expected_state="WOULD_SUPERSEDE", ancla=observado[assertion_id],
        )]

    return _sellar(
        accion=motivos.ACTION_RETRACT, workspace=workspace, target_id=assertion_id,
        nodo=props, partida_id=partida, motivo=motivo, cambios={"status": "RETRACTED"},
        observado=observado, now=now, decision=_decision_de_hecho(props),
        construir_ops=ops,
        summary={"hecho": assertion_id, "aristas": proyecciones},
    )


def _decision_de_hecho(props: Mapping[str, Any]) -> dict:
    predicado = str(props.get("predicate") or "")
    direccion = str(props.get("direction") or "SUBJECT_TO_OBJECT")
    sujeto = str(props.get("subject_entity_id") or "")
    objeto = str(props.get("object_entity_id") or "")
    if not re.match(r"^[A-Z][A-Z0-9_]{0,63}\Z", predicado) or not (
        _STABLE_ID.match(sujeto) and _STABLE_ID.match(objeto)
    ):
        raise CorrectionError(
            "CORRECTION_TARGET_UNREADABLE",
            "el hecho no tiene predicado y extremos legibles",
        )
    return {
        "predicate": predicado,
        "direction": direccion if direccion in _DIRECCIONES else "SUBJECT_TO_OBJECT",
        "subject_entity_id": sujeto,
        "object_entity_id": objeto,
        "evidence_fragment_ids": _fragmentos(props),
    }


def _motivo(accion: str, pedido: Optional[str]) -> str:
    try:
        return motivos.reason_for(accion, pedido)
    except ValueError as exc:
        raise CorrectionError("CORRECTION_REASON_NOT_ALLOWED", str(exc)) from exc


# --- Editar -----------------------------------------------------------------
def _limpia_alias(valores: Iterable[Any]) -> list[str]:
    fuera: list[str] = []
    for v in valores or []:
        texto = " ".join(str(v).split())[:_MAX_TEXTO]
        if texto and texto not in fuera:
            fuera.append(texto)
    return fuera[:_MAX_ALIAS]


def build_edit_entity(
    *, leer: Leer, workspace: str, entity_id: str, now: str,
    name: Optional[str] = None, entity_type: Optional[str] = None,
    aliases: Optional[Sequence[str]] = None,
) -> CorrectionBuild:
    """Edicion MINIMA en el sitio: nombre, tipo y alias. Solo lo que cambia."""
    entidad = _entidad_viva(observar_entidad(leer, workspace, entity_id), "la entidad")
    partida = _partida(entidad)
    cambios: dict[str, Any] = {}
    if name is not None:
        nuevo = " ".join(str(name).split())[:_MAX_TEXTO]
        if not nuevo:
            raise CorrectionError("CORRECTION_NAME_EMPTY", "el nombre no puede quedar vacio")
        if nuevo != entidad.get("name") or nuevo != entidad.get("canonical_name"):
            cambios["name"] = nuevo
            cambios["canonical_name"] = nuevo
            if entidad.get("display_name") is not None:
                cambios["display_name"] = nuevo
    if entity_type is not None:
        tipo = str(entity_type).strip()
        if not _TOKEN.match(tipo):
            raise CorrectionError(
                "CORRECTION_TYPE_INVALID",
                "el tipo empieza por mayuscula y solo lleva letras, cifras y guion bajo",
            )
        if tipo != entidad.get("entity_type"):
            cambios["entity_type"] = tipo
    if aliases is not None:
        limpios = _limpia_alias(aliases)
        if limpios != list(entidad.get("aliases") or []):
            cambios["aliases"] = limpios
    if not cambios:
        raise CorrectionError("CORRECTION_NOTHING_TO_DO", "no hay ningun cambio que aplicar")
    motivo = motivos.CORRECTED_EXTRACTION
    observado = {entity_id: _ancla(entidad, "la entidad")}

    def ops(clave, decision_id, fragmentos):
        return [_op(
            1, clave, "UPDATE_ENTITY", decision_id, target=entity_id,
            payload={**cambios, "reason_code": motivo},
            fragmentos=_fragmentos(entidad) or fragmentos,
            expected_state="WOULD_UPDATE", ancla=observado[entity_id],
        )]

    return _sellar(
        accion=motivos.ACTION_EDIT, workspace=workspace, target_id=entity_id,
        nodo=entidad, partida_id=partida, motivo=motivo, cambios=cambios,
        observado=observado, now=now,
        decision={"predicate": "CORRECCION_EDITAR", "direction": "UNDIRECTED",
                  "subject_entity_id": entity_id, "object_entity_id": entity_id,
                  "evidence_fragment_ids": _fragmentos(entidad)},
        construir_ops=ops,
        summary={"entidad": entity_id, "campos": sorted(cambios)},
    )


# --- Visibilidad ------------------------------------------------------------
def build_visibility_override(
    *, leer: Leer, workspace: str, now: str, level: str,
    entity_id: Optional[str] = None, assertion_id: Optional[str] = None,
) -> CorrectionBuild:
    """`EXPLICIT_VISIBILITY_OVERRIDE` (docs/89 §3) sobre una entidad o un hecho.

    En un hecho alcanza tambien a su arista proyectada: la visibilidad que el
    visor filtra en el arbol es la de la arista.
    """
    if level not in NIVELES_INICIALES:
        raise CorrectionError(
            "CORRECTION_VISIBILITY_INVALID",
            f"nivel de visibilidad no admitido: elige uno de {sorted(NIVELES_INICIALES)}",
        )
    if (entity_id is None) == (assertion_id is None):
        raise CorrectionError("CORRECTION_TARGET_MISSING", "falta el objetivo")
    motivo = motivos.EXPLICIT_VISIBILITY_OVERRIDE
    if entity_id is not None:
        nodo = _entidad_viva(observar_entidad(leer, workspace, entity_id), "la entidad")
        objetivo, proyecciones = entity_id, 0
        decision = {"predicate": "CORRECCION_VISIBILIDAD", "direction": "UNDIRECTED",
                    "subject_entity_id": entity_id, "object_entity_id": entity_id,
                    "evidence_fragment_ids": _fragmentos(nodo)}
    else:
        leido = observar_asercion(leer, workspace, assertion_id)
        if leido is None:
            raise CorrectionError("CORRECTION_TARGET_MISSING", "el hecho no existe en este juego")
        nodo, proyecciones = leido
        if not _vivo(nodo):
            raise CorrectionError("CORRECTION_TARGET_CLOSED", "el hecho ya esta cerrado")
        objetivo = assertion_id
        decision = _decision_de_hecho(nodo)
    if nodo.get("visibility") == level:
        raise CorrectionError("CORRECTION_NOTHING_TO_DO", "ya tiene esa visibilidad")
    partida = _partida(nodo)
    observado = {objetivo: _ancla(nodo, "el objetivo")}

    def ops(clave, decision_id, fragmentos):
        if entity_id is not None:
            return [_op(
                1, clave, "UPDATE_ENTITY", decision_id, target=entity_id,
                payload={"visibility_override": level, "reason_code": motivo},
                fragmentos=_fragmentos(nodo) or fragmentos,
                expected_state="WOULD_UPDATE", ancla=observado[objetivo],
            )]
        return [_op(
            1, clave, "SUPERSEDE_ASSERTION", decision_id, assertion=assertion_id,
            payload=_cierre_de_asercion(nodo, proyecciones, status=None, motivo=motivo,
                                        now=now, visibilidad=level),
            fragmentos=_fragmentos(nodo) or fragmentos,
            expected_state="WOULD_SUPERSEDE", ancla=observado[objetivo],
        )]

    return _sellar(
        accion=motivos.ACTION_VISIBILITY, workspace=workspace, target_id=objetivo,
        nodo=nodo, partida_id=partida, motivo=motivo,
        cambios={"visibility": level, "antes": nodo.get("visibility")},
        observado=observado, now=now, decision=decision, construir_ops=ops,
        summary={"objetivo": objetivo, "antes": nodo.get("visibility"), "despues": level,
                 "aristas": proyecciones},
    )


# --- Fusionar ---------------------------------------------------------------
def build_merge(
    *, leer: Leer, workspace: str, absorbed_id: str, survivor_id: str, now: str,
) -> CorrectionBuild:
    """Fusiona `absorbed_id` EN `survivor_id`. Mismo juego y mismo ambito.

    Por cada hecho VIVO de la absorbida:

    * si tras la fusion seria un bucle (une las dos entidades), se cierra;
    * si no, se crea el hecho equivalente sobre la superviviente (identidad
      derivada con `assertion_identity`, la misma del motor) --o se reutiliza
      si ya existe vivo--, se re-proyecta su arista si la vieja estaba
      proyectada, y el viejo se cierra `SUPERSEDED` con `superseded_by`.

    Al final la absorbida se cierra `SUPERSEDED` con `superseded_by` =
    superviviente, y la superviviente gana como alias el nombre y los alias de
    la absorbida (para que se la siga encontrando por ellos). Todo en un plan,
    todo reversible con G-1.
    """
    if absorbed_id == survivor_id:
        raise CorrectionError("MERGE_SAME_ENTITY", "una entidad no se fusiona consigo misma")
    absorbida = _entidad_viva(observar_entidad(leer, workspace, absorbed_id),
                              "la entidad que se absorbe")
    superviviente = _entidad_viva(observar_entidad(leer, workspace, survivor_id),
                                  "la entidad que queda")
    partida = _partida(absorbida)
    if _partida(superviviente) != partida:
        raise CorrectionError(
            "MERGE_SCOPE_MIXED",
            "las dos entidades no estan en el mismo ambito (capa juego o partida)",
        )
    hechos = [(p, n) for p, n in observar_hechos_de(leer, workspace, absorbed_id) if _vivo(p)]
    if any(p.get("partida_id") != partida for p, _n in hechos):
        raise CorrectionError(
            "MERGE_SCOPE_MIXED",
            "la entidad que se absorbe tiene hechos vivos en otro ambito: "
            "fusionar los cruzaria",
        )
    ctx = _contexto(absorbida)
    planes = []  # (viejo, proyecciones, nuevo_id | None, nuevo_payload | None)
    for p, n in sorted(hechos, key=lambda x: str(x[0].get("assertion_id"))):
        sujeto = str(p.get("subject_entity_id") or "")
        objeto = str(p.get("object_entity_id") or "")
        s2 = survivor_id if sujeto == absorbed_id else sujeto
        o2 = survivor_id if objeto == absorbed_id else objeto
        if s2 == o2:
            planes.append((p, n, None, None))
            continue
        _decision_de_hecho(p)  # extremos y predicado legibles, o no se fusiona
        nuevo_id = assertion_identity(
            workspace=workspace,
            collection_id=str(p.get("collection_id") or ctx["collection_id"]),
            subject_entity_id=s2, object_entity_id=o2,
            predicate=p.get("predicate"), direction=p.get("direction"),
            negated=bool(p.get("negated", False)), partida_id=partida,
        )
        payload = {k: p[k] for k in PAYLOAD_FIELDS if p.get(k) is not None}
        payload.update({"subject_entity_id": s2, "object_entity_id": o2})
        payload.pop("valid_to", None)
        if p.get("visibility") in NIVELES_INICIALES:
            payload["visibility"] = p["visibility"]
        if partida is not None:
            sesion = p.get("known_from_session")
            if isinstance(sesion, bool) or not isinstance(sesion, int):
                raise CorrectionError(
                    "MERGE_SESSION_UNKNOWN",
                    "un hecho de partida no declara desde que sesion se revela",
                )
            payload["known_from_session"] = sesion
        planes.append((p, n, nuevo_id, payload))

    existentes = _observar_existentes(leer, workspace, [x[2] for x in planes if x[2]])
    sujetos_de_aristas = sorted({
        x[3]["subject_entity_id"] for x in planes
        if x[2] and x[1] > 0 and not x[3].get("negated")
    })
    anclas_sujetos = {}
    for eid in sujetos_de_aristas:
        nodo = superviviente if eid == survivor_id else observar_entidad(leer, workspace, eid)
        nodo = _entidad_viva(nodo, "un extremo de un hecho que se re-ancla")
        anclas_sujetos[eid] = _ancla(nodo, "un extremo")
    for _p, _n, nid, _pl in planes:
        if nid and nid in existentes and not _vivo(existentes[nid]):
            raise CorrectionError(
                "MERGE_FACT_CONFLICT",
                "un hecho equivalente sobre la entidad que queda ya existe y esta cerrado",
            )

    alias_nuevos = _limpia_alias(
        list(superviviente.get("aliases") or [])
        + [absorbida.get("name") or absorbida.get("canonical_name")]
        + list(absorbida.get("aliases") or [])
    )
    nombre_superviviente = superviviente.get("name") or superviviente.get("canonical_name")
    alias_nuevos = [a for a in alias_nuevos if a != nombre_superviviente]
    cambia_alias = alias_nuevos != list(superviviente.get("aliases") or [])

    observado: dict[str, Any] = {
        absorbed_id: _ancla(absorbida, "la entidad que se absorbe"),
        survivor_id: _ancla(superviviente, "la entidad que queda"),
    }
    for p, _n, _nid, _pl in planes:
        observado[str(p["assertion_id"])] = _ancla(p, "un hecho")
    for eid, ancla in anclas_sujetos.items():
        observado.setdefault(eid, ancla)
    motivo = motivos.CORRECTED_EXTRACTION

    def ops(clave, decision_id, fragmentos):
        fuera: list[dict] = []
        creados: set = set()

        def add(*args, **kwargs):
            fuera.append(_op(len(fuera) + 1, clave, *args, **kwargs))

        for p, n, nid, payload in planes:
            viejo = str(p["assertion_id"])
            frag = _fragmentos(p) or fragmentos
            if nid is not None and nid not in existentes and nid not in creados:
                add("CREATE_ASSERTION", decision_id, assertion=nid, payload=payload,
                    fragmentos=frag, expected_state="WOULD_CREATE", ancla=None)
                creados.add(nid)
                if n > 0 and not payload.get("negated"):
                    s2 = payload["subject_entity_id"]
                    add("PROJECT_RELATION", decision_id, target=s2, assertion=nid,
                        payload={k: payload.get(k) for k in (
                            "predicate", "direction", "subject_entity_id",
                            "object_entity_id", "negated") if k in payload}
                        | ({"visibility": payload["visibility"]}
                           if "visibility" in payload else {})
                        | ({"known_from_session": payload["known_from_session"]}
                           if "known_from_session" in payload else {}),
                        fragmentos=frag, expected_state="WOULD_UPDATE",
                        ancla=anclas_sujetos[s2])
            add("SUPERSEDE_ASSERTION", decision_id, assertion=viejo,
                payload=_cierre_de_asercion(p, n, status="SUPERSEDED", motivo=motivo,
                                            now=now, sucesor=nid),
                fragmentos=frag, expected_state="WOULD_SUPERSEDE",
                ancla=observado[viejo])
        add("UPDATE_ENTITY", decision_id, target=absorbed_id,
            payload={"status": "SUPERSEDED", "valid_to": now,
                     "superseded_by": survivor_id, "reason_code": motivo},
            fragmentos=_fragmentos(absorbida) or fragmentos,
            expected_state="WOULD_UPDATE", ancla=observado[absorbed_id])
        if cambia_alias:
            add("UPDATE_ENTITY", decision_id, target=survivor_id,
                payload={"aliases": alias_nuevos, "reason_code": motivo},
                fragmentos=_fragmentos(superviviente) or fragmentos,
                expected_state="WOULD_UPDATE", ancla=observado[survivor_id])
        return fuera

    return _sellar(
        accion=motivos.ACTION_MERGE, workspace=workspace, target_id=absorbed_id,
        nodo=absorbida, partida_id=partida, motivo=motivo,
        cambios={"absorbida": absorbed_id, "superviviente": survivor_id},
        observado=observado, now=now,
        decision={"predicate": "CORRECCION_FUSIONAR", "direction": "SUBJECT_TO_OBJECT",
                  "subject_entity_id": absorbed_id, "object_entity_id": survivor_id,
                  "evidence_fragment_ids": _fragmentos(absorbida, superviviente)},
        construir_ops=ops,
        summary={
            "absorbida": absorbed_id, "superviviente": survivor_id,
            "hechos_reanclados": sum(1 for x in planes if x[2]),
            "hechos_cerrados_por_bucle": sum(1 for x in planes if not x[2]),
            "alias_anadidos": cambia_alias,
        },
    )


def tiene_afirmaciones_nuevas(plan_doc: Mapping[str, Any]) -> bool:
    """¿Crea el plan aserciones? Solo entonces se enlaza su procedencia."""
    return any(
        o.get("operation_type") == "CREATE_ASSERTION"
        for o in plan_doc.get("mutation_operations") or []
    )


__all__.append("tiene_afirmaciones_nuevas")
