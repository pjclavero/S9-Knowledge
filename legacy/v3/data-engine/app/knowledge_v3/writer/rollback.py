# -*- coding: utf-8 -*-
"""Rollback: lo que se deshace despues del commit.

Hay dos cosas distintas que la palabra «rollback» suele mezclar, y aqui NO se
mezclan:

* **Aborto a mitad** — lo resuelve la transaccion: si algo falla, no se escribe
  nada. No hace falta deshacer, porque no se hizo. Lo cubre `executor.py`.
* **Deshacer un plan YA confirmado** — eso ya no es transaccional: hay datos en
  el grafo. Esto es lo que genera este modulo.

Y lo genera como INSTRUCCIONES, no como ejecucion. El writer no borra por su
cuenta lo que escribio: deshacer es una decision de operador, y ademas las
instrucciones inversas incluyen borrados, que es exactamente lo que este
subsistema tiene prohibido hacer sin plan. Lo que sale de aqui es un documento
que un operador lee, aprueba y aplica — o convierte en un plan inverso que el
motor local vuelva a sellar.

Limite dicho sin adornos: el rollback de un cierre de vigencia solo puede
restaurar `version` y `state_hash`, que es lo que el writer leyo antes de
escribir. Las propiedades previas que no leyo no las puede devolver. Restaurar
un estado completo exigiria leerlo entero antes de cada cierre, y eso no esta
hecho.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from . import cypher as cypher_mod
from .apply_identity import APPLY_ID_FIELD, apply_id_for_view, is_apply_id
from .ownership_identity import (
    OWNERSHIP_ID_FIELD,
    is_ownership_id,
    ownership_id_for_view,
)
from .executor import AppliedOperation
from .view import SignedView

#: Acciones. Las tres primeras existian; las dos ultimas las anade este bloque.
ACTION_DELETE_NODE = "DELETE_NODE"
ACTION_DELETE_RELATIONSHIP = "DELETE_RELATIONSHIP"
ACTION_RESTORE_PROPERTIES = "RESTORE_PROPERTIES"
#: Purga la procedencia que sostenia lo borrado -- y SOLO la que se queda sin
#: ninguna referencia viva. Se ejecuta DESPUES del `DELETE_NODE` de la asercion.
ACTION_PURGE_PROVENANCE = "PURGE_PROVENANCE"
#: Retira la marca autoritativa de idempotencia (`V3AppliedOperation`) de la
#: operacion revertida. Sin esto, el grafo sigue afirmando que la operacion esta
#: aplicada cuando su conocimiento ya no existe, y el siguiente apply devuelve
#: un no-op limpio sobre un grafo vacio.
ACTION_FORGET_APPLIED = "FORGET_APPLIED_OPERATION"


@dataclass
class RollbackInstruction:
    """Una accion inversa. Descriptiva: nadie la ejecuta automaticamente."""

    operation_id: str
    action: str  # DELETE_NODE | DELETE_RELATIONSHIP | RESTORE_PROPERTIES
    target_id: str | None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "action": self.action,
            "target_id": self.target_id,
            "detail": dict(self.detail),
        }


@dataclass
class RollbackDocument:
    workspace: str
    snapshot_id: str
    plan_hash: str
    #: Identidad durable del apply que este documento revierte (peticion de
    #: 6B, tanda 5). Va en la RAIZ y no solo dentro del detalle de la
    #: instruccion de barrido: si el barrido no se emite --un apply sin
    #: procedencia, o sin identidad completa-- quien clasifica se quedaba sin
    #: `PX` medible y caia al radio POR NOMBRE, que es justo el defecto que
    #: esta tanda cerro. En la raiz esta siempre que se pueda componer.
    apply_id: Optional[str] = None
    #: PROPIEDAD durable de los efectos. Va tambien en la raiz y por la misma
    #: razon que `apply_id`. La diferencia: `apply_id` identifica el INTENTO
    #: --deriva de `plan_hash`, que cubre el reloj-- y `ownership_id` no
    #: cambia aunque el apply logico se reejecute o se replanifique tras un
    #: restore. Un documento emitido antes de este campo lo trae a `None`, y
    #: quien clasifica cae a `apply_id` como hasta ahora.
    ownership_id: Optional[str] = None
    instructions: list[RollbackInstruction] = field(default_factory=list)
    unrecoverable: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace": self.workspace,
            "snapshot_id": self.snapshot_id,
            "plan_hash": self.plan_hash,
            APPLY_ID_FIELD: self.apply_id,
            OWNERSHIP_ID_FIELD: self.ownership_id,
            "instructions": [i.to_dict() for i in self.instructions],
            "unrecoverable": list(self.unrecoverable),
        }


def build_rollback(
    view: SignedView, applied: Iterable[AppliedOperation]
) -> RollbackDocument:
    """Instrucciones para deshacer lo que ESTE writer escribio, en orden inverso.

    Orden inverso a proposito: las aristas se borran antes que los nodos que
    unen, o el borrado del nodo tropieza con la arista.
    """
    doc = RollbackDocument(
        workspace=view.workspace,
        snapshot_id=view.snapshot_id,
        plan_hash=view.plan_hash_value,
        # Del view FIRMADO, aqui, para que TODO documento lo lleve -- no solo
        # los que acaban emitiendo barrido de procedencia.
        apply_id=apply_id_for_view(view),
        ownership_id=ownership_id_for_view(view),
    )
    for op in reversed(list(applied)):
        if op.kind == "NODE":
            # Lo que el `DETACH DELETE` de este nodo se va a llevar por delante
            # SIN decirlo: las aristas de procedencia que apuntan a la asercion.
            # Se DECLARAN aqui, en el propio documento, en vez de descubrirlas
            # comparando censos despues.
            detaches = _provenance_edges_of(op)
            doc.instructions.append(
                RollbackInstruction(
                    operation_id=op.operation_id,
                    action=ACTION_DELETE_NODE,
                    target_id=op.target_id,
                    detail={
                        "created_id": op.created_id,
                        "workspace": view.workspace,
                        "label": op.node_label,
                        # INTEGRACION tanda 3: aqui chocaban R1 y R2. Gana la
                        # forma de R2 -- `op.partida_id` a secas -- porque es
                        # EXACTAMENTE lo que el executor estampo en el nodo
                        # (`executor.py`: `partida_id = view.partida_id`, y de
                        # ahi a `_estampar`). El `or view.partida_id` de R1 era
                        # equivalente en valor pero borraba la distincion que
                        # sostiene el fail-closed de R2: el campo AUSENTE no es
                        # el campo a `None`. `None` es la capa juego; la
                        # ausencia se deniega.
                        "partida_id": op.partida_id,
                        "idempotency_key": op.idempotency_key,
                        "detaches_provenance": detaches,
                    },
                )
            )
            if op.evidence_fragment_ids:
                # La purga va DESPUES del borrado del nodo, a proposito: solo
                # entonces la evidencia que sostenia queda (o no) sin referencias
                # vivas, y la cuenta de referencias mide lo que hay de verdad.
                doc.instructions.append(
                    RollbackInstruction(
                        operation_id=op.operation_id,
                        action=ACTION_PURGE_PROVENANCE,
                        target_id=op.target_id,
                        detail={
                            "workspace": view.workspace,
                            "partida_id": op.partida_id,
                            "assertion_id": op.target_id,
                            "fragment_ids": list(op.evidence_fragment_ids),
                            "idempotency_key": op.idempotency_key,
                        },
                    )
                )
        elif op.kind == "RELATIONSHIP":
            # `target_id` es el SUJETO (identidad de producto), no el
            # `elementId`. El `elementId` contiene el UUID de la base y se
            # regenera al restaurar un dump: una instruccion que dependiese de
            # el dejaria de ser ejecutable justo cuando hace falta. Va aparte,
            # como dato informativo del momento de la escritura, con un nombre
            # que dice lo que es.
            doc.instructions.append(
                RollbackInstruction(
                    operation_id=op.operation_id,
                    action=ACTION_DELETE_RELATIONSHIP,
                    target_id=op.subject_id or op.target_id,
                    detail={
                        "subject": op.subject_id or op.target_id,
                        "predicate": op.predicate,
                        "object": op.object_id,
                        "workspace": view.workspace,
                        "partida_id": op.partida_id,
                        "idempotency_key": op.idempotency_key,
                        "element_id_at_write": op.created_id,
                    },
                )
            )
            faltan = [
                nombre
                for nombre, valor in (
                    ("subject", op.subject_id or op.target_id),
                    ("predicate", op.predicate),
                    ("object", op.object_id),
                )
                if not valor
            ]
            if faltan:
                doc.unrecoverable.append(
                    f"{op.operation_id}: la relacion no quedo identificada por "
                    f"dominio (faltan {faltan})"
                )
        elif op.kind == "PROPERTIES":
            doc.instructions.append(
                RollbackInstruction(
                    operation_id=op.operation_id,
                    action=ACTION_RESTORE_PROPERTIES,
                    target_id=op.target_id,
                    detail={
                        "restore": op.previous_state or {},
                        "changed": dict(op.changed_props),
                        "workspace": view.workspace,
                        "label": op.node_label,
                        "partida_id": op.partida_id,
                        "idempotency_key": op.idempotency_key,
                    },
                )
            )
            missing = sorted(set(op.changed_props) - set(op.previous_state or {}))
            if missing:
                doc.unrecoverable.append(
                    f"{op.operation_id}: no se leyo el valor previo de {missing}"
                )
            # Carril E: las aristas proyectadas que este cierre modifico. Van
            # DESPUES del nodo en el documento (el orden entre restauraciones
            # es indiferente: ninguna borra). `idempotency_key` es la de la
            # OPERACION, no la de la arista: la arista conserva la suya de
            # alta, y si se pusiera aqui la familia de residuos la tomaria por
            # algo de este apply que deberia haber desaparecido.
            for proyeccion in getattr(op, "projections", None) or []:
                doc.instructions.append(
                    RollbackInstruction(
                        operation_id=op.operation_id,
                        action=ACTION_RESTORE_PROPERTIES,
                        target_id=proyeccion.get("subject"),
                        detail={
                            "kind": "RELATIONSHIP",
                            "subject": proyeccion.get("subject"),
                            "predicate": proyeccion.get("predicate"),
                            "object": proyeccion.get("object"),
                            "edge_idempotency_key": proyeccion.get("edge_idempotency_key"),
                            "restore": dict(proyeccion.get("restore") or {}),
                            "changed": dict(proyeccion.get("changed") or {}),
                            "workspace": view.workspace,
                            "partida_id": op.partida_id,
                            "idempotency_key": op.idempotency_key,
                        },
                    )
                )
        else:  # SIMULATED u otro: no escribio nada, no hay nada que deshacer.
            continue
        # La marca de idempotencia vive en el grafo (`V3AppliedOperation`) y es
        # lo que decide si el proximo apply reescribe o se declara no-op. Si el
        # rollback no la retira, el grafo afirma «esto ya esta aplicado» sobre
        # un conocimiento que acaba de borrar.
        doc.instructions.append(
            RollbackInstruction(
                operation_id=op.operation_id,
                action=ACTION_FORGET_APPLIED,
                target_id=op.idempotency_key,
                detail={
                    "workspace": view.workspace,
                    "idempotency_key": op.idempotency_key,
                    "plan_hash": view.plan_hash_value,
                },
            )
        )
    return doc


#: `operation_id` de la instruccion de barrido. Es una operacion del RUN, no de
#: una sola asercion: por eso no lleva el `operation_id` de ninguna.
SWEEP_OPERATION_ID = "provenance:sweep"


def add_provenance_sweep(
    doc: RollbackDocument,
    *,
    workspace: str,
    partida_id: Any,
    fragment_ids: Iterable[str] = (),
    apply_id: str | None = None,
    ownership_id: str | None = None,
) -> RollbackInstruction | None:
    """Anade al documento la procedencia que el RUN persistio, no solo la citada.

    POR QUE HACE FALTA (defecto medido)
    -----------------------------------
    `build_rollback` solo sabe de la procedencia que cada asercion CITA
    (`op.evidence_fragment_ids`). Pero el volcado de procedencia
    (`provenance.persist_provenance`) escribe TODOS los fragmentos y episodios
    de la corrida, los cite alguien o no. Medido en la ruta de operador: un
    apply creo 7 evidencias, 7 episodios y 1 fuente, y el documento de rollback
    llevaba UN solo `fragment_id`. Revertir con ese documento dejaba ~6
    evidencias y ~6 episodios huerfanos --con el literal de la fuente dentro--
    y el documento afirmaba haber deshecho el apply.

    QUE NO CAMBIA
    -------------
    El criterio de borrado sigue siendo el mismo y sigue viviendo DENTRO del
    `DELETE` (`rollback_provenance._delete_if_unreferenced`): cero referencias
    vivas. Este barrido amplia el CONJUNTO CANDIDATO, no relaja la condicion.
    Un fragmento que otra asercion viva sostenga se conserva igual, y se
    declara. Los episodios y la fuente salen del censo de antepasados POR EL
    CAMINO, asi que no hace falta enumerarlos aqui.

    Va al FINAL del documento a proposito: la cuenta de referencias vivas solo
    mide la verdad despues de que las aserciones revertidas ya no esten.

    EL RADIO: `apply`, NO `run` (segundo defecto medido, y el de fondo)
    -------------------------------------------------------------------
    La version anterior de esta funcion emitia ``scope: "run"`` con la lista
    ENTERA de fragmentos de la corrida. Medido: revertir un apply que solo
    habia creado UNA arista barrio 6 episodios y 6 evidencias que ese apply no
    creo, y dejo la ``V3Source`` con 1 de 7 episodios. Nada VIVO se perdio
    --la guarda de cero referencias vivas hizo su trabajo-- pero la fuente
    dejo de ser navegable: se borro P-noX, que es justo lo prohibido.

    Con `apply_id` el radio deja de ser la corrida y pasa a ser la operacion:
    el conjunto candidato NO se enumera aqui, se DESCUBRE en el grafo
    preguntando que nodos llevan esa marca de creacion
    (`rollback_provenance.owned_by_apply_query`). Por eso la instruccion con
    ``scope: "apply"`` no necesita `fragment_ids`: enumerarlos seria volver a
    fijar el radio en el documento, y el documento es justo lo que se
    equivocaba.

    Se conserva la forma ``scope: "run"`` para documentos ya emitidos que no
    llevan marca. NO es equivalente y no se finge que lo sea: es el radio
    antiguo, y el ejecutor lo trata como tal.
    """
    if ownership_id is not None and not is_ownership_id(ownership_id):
        raise ValueError(
            f"add_provenance_sweep: {OWNERSHIP_ID_FIELD}={ownership_id!r} no "
            "tiene forma admisible; un barrido con propiedad malformada "
            "borraria por una marca que no distingue nada"
        )
    if apply_id is not None:
        if not is_apply_id(apply_id):
            raise ValueError(
                f"add_provenance_sweep: {APPLY_ID_FIELD}={apply_id!r} no tiene "
                "forma admisible; un barrido con marca malformada borraria por "
                "una propiedad que no distingue nada"
            )
        instruction = RollbackInstruction(
            operation_id=SWEEP_OPERATION_ID,
            action=ACTION_PURGE_PROVENANCE,
            target_id=None,
            detail={
                "workspace": workspace,
                "partida_id": partida_id,
                APPLY_ID_FIELD: apply_id,
                OWNERSHIP_ID_FIELD: ownership_id,
                "scope": "apply",
            },
        )
        doc.instructions.append(instruction)
        return instruction

    fragments = [f for f in fragment_ids if f]
    if not fragments:
        return None
    instruction = RollbackInstruction(
        operation_id=SWEEP_OPERATION_ID,
        action=ACTION_PURGE_PROVENANCE,
        target_id=None,
        detail={
            "workspace": workspace,
            "partida_id": partida_id,
            "fragment_ids": sorted(set(fragments)),
            "scope": "run",
        },
    )
    doc.instructions.append(instruction)
    return instruction


def _provenance_edges_of(op: AppliedOperation) -> list[dict[str, Any]]:
    """Aristas de procedencia que cuelgan del nodo que se va a borrar.

    Se derivan de lo que el writer ESTAMPO en ese nodo (`evidence_fragment_ids`,
    sujeto y objeto), no de una lectura del grafo: el documento se construye en
    el APPLY y la procedencia se persiste despues, en su propia transaccion.
    Que existan o no en el momento del rollback lo dice la ejecucion; que el
    `DETACH DELETE` se las llevaria, lo dice esto.
    """
    edges: list[dict[str, Any]] = []
    for fragment_id in op.evidence_fragment_ids or []:
        edges.append({"type": "SUPPORTED_BY", "to_label": "V3Evidence", "to_id": fragment_id})
    if op.subject_id:
        edges.append({"type": "HAS_SUBJECT", "to_label": "V3Entity", "to_id": op.subject_id})
    if op.object_id:
        edges.append({"type": "HAS_OBJECT", "to_label": "V3Entity", "to_id": op.object_id})
    return edges


# --- Reconstruccion: de instruccion a consulta ------------------------------
@dataclass
class RollbackQuery:
    """Consulta de reversion. NO pasa por `cypher.Query` a proposito.

    `cypher.Query` prohibe `DELETE` porque el writer no borra. Deshacer SI
    borra, y por eso vive en otro tipo: quien ejecute esto esta ejercitando el
    camino de recuperacion, no el de escritura, y tiene que verse en el codigo.
    """

    cypher: str
    params: dict[str, Any] = field(default_factory=dict)


#: Ausencia de campo, distinguida de `None`. `None` es un ambito CONCRETO (la
#: capa juego); la ausencia del campo es un documento que no dice en que
#: ambito estaba lo que quiere borrar, y eso se deniega.
_AUSENTE = object()

#: Etiquetas que una consulta de reversion puede borrar, y por que propiedad
#: durable se localiza cada una. Es una lista blanca a proposito: sin etiqueta,
#: un `MATCH (n {workspace, idempotency_key})` alcanza cualquier nodo que
#: comparta clave, incluido el de otra partida.
#:
#: Ampliarla es el punto de extension previsto (por ejemplo `V3Evidence` con
#: `evidence_id`): una entrada aqui y la consulta sale ya acotada por
#: workspace, ambito y clave, sin tocar la generacion.
DELETABLE_NODE_LABELS: dict[str, str] = {
    cypher_mod.LABEL_ENTITY: "entity_id",
    cypher_mod.LABEL_ASSERTION: "assertion_id",
}


class RollbackNotReconstructible(ValueError):
    """La instruccion no trae identidad de dominio suficiente para ejecutarse."""


def _require(detail: dict[str, Any], campo: str, instruccion: RollbackInstruction) -> Any:
    valor = detail.get(campo)
    if not valor:
        raise RollbackNotReconstructible(
            f"{instruccion.operation_id}: falta {campo!r} en el detalle; la "
            "instruccion no se puede localizar por identidad durable"
        )
    return valor


def scope_clause(
    alias: str, partida_id: Any, params: dict[str, Any], *, contexto: str = "rollback"
) -> str:
    """UNICA definicion del filtro de ambito del camino de recuperacion.

    Escribe el parametro en `params` (si hace falta) y devuelve el predicado.
    Cualquier otro modulo del camino de recuperacion --por ejemplo el de
    procedencia-- debe llamar aqui en vez de escribir su propio criterio: dos
    definiciones que deben coincidir sin nada que lo verifique acaban
    divergiendo, y la que diverge borra de mas.

    `None` es la capa juego (`IS NULL`), nunca un comodin. Neo4j no compara
    `= null` como cierto, asi que esto va en `WHERE`, jamas en el patron de
    mapa.
    """
    if partida_id is None:
        return f"{alias}.partida_id IS NULL"
    if not isinstance(partida_id, str) or not partida_id.strip():
        raise RollbackNotReconstructible(
            f"{contexto}: 'partida_id' malformado ({partida_id!r}); ambito "
            "incoherente se deniega"
        )
    params["partida_id"] = partida_id
    return f"{alias}.partida_id = $partida_id"


def _scope_clause(
    alias: str, detail: dict[str, Any], instruccion: RollbackInstruction
) -> tuple[str, dict[str, Any]]:
    """Filtro de ambito, fail-closed. Nunca un comodin.

    Tres casos y solo tres:

    * campo ausente -> DENY. Un documento que no declara ambito no autoriza a
      borrar "donde sea": ambito ausente o incoherente se deniega.
    * `None` -> capa juego, y se exige `IS NULL`. Neo4j no compara `= null`
      como cierto, asi que esto va en `WHERE`, jamas en el patron de mapa.
    * cadena no vacia -> esa partida exacta.

    Cualquier otra cosa (cadena vacia, tipo raro) es un ambito malformado y
    tambien se deniega.
    """
    if detail.get("partida_id", _AUSENTE) is _AUSENTE:
        raise RollbackNotReconstructible(
            f"{instruccion.operation_id}: la instruccion no declara "
            "'partida_id'; sin ambito declarado no se borra (fail-closed)"
        )
    params: dict[str, Any] = {}
    clause = scope_clause(
        alias, detail["partida_id"], params, contexto=instruccion.operation_id
    )
    return clause, params


def delete_node_query(
    label: str,
    node_id: str,
    workspace: str,
    partida_id: Any,
    idempotency_key: str,
    *,
    contexto: str = "rollback",
) -> RollbackQuery:
    """Borrado de UN nodo por su clave durable completa.

    Punto de extension: registrar la etiqueta en `DELETABLE_NODE_LABELS` basta
    para que otra familia de nodos (por ejemplo `V3Evidence` por
    `fragment_id`) se pueda borrar por esta misma via, ya acotada por
    workspace, ambito y clave.
    """
    id_field = DELETABLE_NODE_LABELS.get(label)
    if id_field is None:
        raise RollbackNotReconstructible(
            f"{contexto}: etiqueta {label!r} no esta en la lista blanca de "
            "borrado; sin etiqueta conocida no se borra"
        )
    etiqueta = cypher_mod.safe_token(label, "label")
    params: dict[str, Any] = {"id": node_id, "ws": workspace, "key": idempotency_key}
    scope = scope_clause("n", partida_id, params, contexto=contexto)
    return RollbackQuery(
        f"MATCH (n:{etiqueta} {{{id_field}: $id, workspace: $ws, "
        "idempotency_key: $key}) "
        f"WHERE {scope} "
        "DETACH DELETE n RETURN count(*) AS borrados",
        params,
    )


def rollback_query(instruction: RollbackInstruction) -> RollbackQuery:
    """Traduce una instruccion a Cypher usando SOLO identidad durable.

    Ni una sola de estas consultas menciona `elementId`. Se localiza por la
    clave durable COMPLETA -- `workspace`, sujeto/predicado/objeto o
    identificador del nodo, etiqueta o tipo de relacion, `idempotency_key` y
    **ambito de partida** -- todo ello propiedades del grafo, que sobreviven a
    un restore.

    El ambito no es decorado: dos hechos semanticamente iguales, uno en capa
    juego y otro en `partida:otra`, comparten workspace, extremos, predicado y
    hasta `idempotency_key`. Sin el filtro de partida, deshacer uno se lleva el
    otro por delante. Y `partida_id: null` NO es comodin: es la capa juego.
    """
    detail = dict(instruction.detail)
    if instruction.action == "DELETE_RELATIONSHIP":
        subject = _require(detail, "subject", instruction)
        obj = _require(detail, "object", instruction)
        predicate = cypher_mod.safe_token(
            _require(detail, "predicate", instruction), "predicate"
        )
        workspace = _require(detail, "workspace", instruction)
        key = _require(detail, "idempotency_key", instruction)
        scope, scope_params = _scope_clause("r", detail, instruction)
        return RollbackQuery(
            f"MATCH (a:{cypher_mod.LABEL_ENTITY} {{entity_id: $subject, workspace: $ws}})"
            f"-[r:{predicate} {{workspace: $ws, idempotency_key: $key}}]->"
            f"(b:{cypher_mod.LABEL_ENTITY} {{entity_id: $object, workspace: $ws}}) "
            f"WHERE {scope} "
            "DELETE r RETURN count(*) AS borradas",
            {
                "subject": subject,
                "object": obj,
                "ws": workspace,
                "key": key,
                **scope_params,
            },
        )
    if instruction.action == "DELETE_NODE":
        node_id = detail.get("created_id") or instruction.target_id
        if not node_id:
            raise RollbackNotReconstructible(
                f"{instruction.operation_id}: sin identificador durable del nodo"
            )
        workspace = _require(detail, "workspace", instruction)
        key = _require(detail, "idempotency_key", instruction)
        label = _require(detail, "label", instruction)
        if detail.get("partida_id", _AUSENTE) is _AUSENTE:
            raise RollbackNotReconstructible(
                f"{instruction.operation_id}: la instruccion no declara "
                "'partida_id'; sin ambito declarado no se borra (fail-closed)"
            )
        return delete_node_query(
            label,
            node_id,
            workspace,
            detail["partida_id"],
            key,
            contexto=instruction.operation_id,
        )
    if instruction.action == ACTION_RESTORE_PROPERTIES:
        return restore_properties_query(instruction)
    raise RollbackNotReconstructible(
        f"{instruction.operation_id}: {instruction.action} no se traduce a "
        "consulta"
    )


def _restauracion(
    detail: dict[str, Any], instruction: RollbackInstruction, *, exige_version: bool
) -> tuple[dict[str, Any], dict[str, Any]]:
    """`(changed, restore)` validados, o `RollbackNotReconstructible`.

    Solo se restaura lo que se sabe restaurar: TODA propiedad cambiada tiene
    que traer su valor previo (aunque sea `None`, que es «no existia»), y
    tiene que estar en la lista blanca `cypher.RESTORABLE_PROPS`. Un documento
    que no lo cumple --por ejemplo uno emitido antes de que el executor leyera
    las previas, con `restore = {version, state_hash}`-- se declara no
    reconstruible en vez de restaurar a medias.
    """
    changed = detail.get("changed")
    restore = detail.get("restore")
    if not isinstance(changed, dict) or not isinstance(restore, dict) or not changed:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: la restauracion no trae que se cambio "
            "ni su valor previo"
        )
    if exige_version and "version" not in changed:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: la restauracion no trae la version que "
            "dejo el cambio; sin ella no se puede comprobar que nadie lo movio"
        )
    if "updated_at" not in changed:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: la restauracion no trae el sello "
            "`updated_at` del cambio"
        )
    faltan = sorted(set(changed) - set(restore))
    if faltan:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: no se leyo el valor previo de {faltan}"
        )
    ajenas = sorted(k for k in changed if k not in cypher_mod.RESTORABLE_PROPS)
    if ajenas:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: {ajenas} no son restaurables"
        )
    return changed, restore


def restore_properties_query(instruction: RollbackInstruction) -> RollbackQuery:
    """Carril E · G-1 de un cierre, una edicion, una fusion o un override.

    Vuelve a fijar el VALOR PREVIO de cada propiedad que el cambio fijo. Solo
    si el objeto sigue EXACTAMENTE como el cambio lo dejo (misma `version` y
    mismo `updated_at` en un nodo; mismo `updated_at` en una arista): si otra
    escritura lo movio despues, la consulta no casa ninguna fila, la
    reversion lo cuenta como no reconstruible (`INCOMPLETE`) y no pisa lo que
    escribio otro. Localizacion por identidad durable, nunca `elementId`.
    """
    detail = dict(instruction.detail)
    workspace = _require(detail, "workspace", instruction)
    if detail.get("kind") == "RELATIONSHIP":
        changed, restore = _restauracion(detail, instruction, exige_version=False)
        subject = _require(detail, "subject", instruction)
        obj = _require(detail, "object", instruction)
        predicate = cypher_mod.safe_token(
            _require(detail, "predicate", instruction), "predicate"
        )
        clave = _require(detail, "edge_idempotency_key", instruction)
        scope, params = _scope_clause("r", detail, instruction)
        sets = ", ".join(f"r.{k} = $r_{k}" for k in sorted(changed))
        params.update({f"r_{k}": restore.get(k) for k in changed})
        params.update({
            "subject": subject, "object": obj, "ws": workspace, "key": clave,
            "guard_updated_at": changed["updated_at"],
        })
        return RollbackQuery(
            f"MATCH (a:{cypher_mod.LABEL_ENTITY} {{entity_id: $subject, workspace: $ws}})"
            f"-[r:{predicate} {{workspace: $ws, idempotency_key: $key}}]->"
            f"(b:{cypher_mod.LABEL_ENTITY} {{entity_id: $object, workspace: $ws}}) "
            f"WHERE {scope} AND r.updated_at = $guard_updated_at "
            f"SET {sets} RETURN count(r) AS restauradas",
            params,
        )
    changed, restore = _restauracion(detail, instruction, exige_version=True)
    node_id = instruction.target_id
    if not node_id:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: sin identificador durable del nodo"
        )
    label = _require(detail, "label", instruction)
    id_field = DELETABLE_NODE_LABELS.get(label)
    if id_field is None:
        raise RollbackNotReconstructible(
            f"{instruction.operation_id}: etiqueta {label!r} fuera de la lista blanca"
        )
    etiqueta = cypher_mod.safe_token(label, "label")
    scope, params = _scope_clause("n", detail, instruction)
    sets = ", ".join(f"n.{k} = $r_{k}" for k in sorted(changed))
    params.update({f"r_{k}": restore.get(k) for k in changed})
    params.update({
        "id": node_id, "ws": workspace,
        "guard_version": changed["version"],
        "guard_updated_at": changed["updated_at"],
    })
    return RollbackQuery(
        f"MATCH (n:{etiqueta} {{{id_field}: $id, workspace: $ws}}) "
        f"WHERE {scope} AND n.version = $guard_version "
        "AND n.updated_at = $guard_updated_at "
        f"SET {sets} RETURN count(n) AS restauradas",
        params,
    )


__all__ = [
    "ACTION_DELETE_NODE",
    "ACTION_DELETE_RELATIONSHIP",
    "ACTION_RESTORE_PROPERTIES",
    "ACTION_PURGE_PROVENANCE",
    "ACTION_FORGET_APPLIED",
    "RollbackInstruction",
    "RollbackDocument",
    "build_rollback",
    "add_provenance_sweep",
    "SWEEP_OPERATION_ID",
    "RollbackQuery",
    "RollbackNotReconstructible",
    "rollback_query",
    "restore_properties_query",
    "DELETABLE_NODE_LABELS",
    "delete_node_query",
    "scope_clause",
]
