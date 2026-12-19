# -*- coding: utf-8 -*-
"""Ejecucion del plan: todo o nada, con concurrencia optimista e idempotencia.

Tres invariantes, y ninguna es negociable:

1. **Transaccional.** Una sola transaccion para el plan entero. Cualquier fallo
   —driver, precondicion, payload— la aborta completa. No existe «se aplicaron
   3 de 5»: un plan a medias deja el grafo en un estado que ningun snapshot
   describe.
2. **Concurrencia optimista.** Cada operacion que toca algo existente comprueba
   `expected_version` y `expected_hash` contra lo que hay AHORA. Un solo
   desajuste aborta el plan entero, no solo esa operacion: si el grafo se movio
   bajo el plan, el resto de operaciones tampoco se calcularon sobre este
   estado.
3. **Idempotencia real.** Una `idempotency_key` ya registrada como aplicada es
   un no-op CONTABILIZADO, y ni siquiera llega al driver. Reaplicar el mismo
   plan no escribe dos veces.

El driver se INYECTA. Este modulo no importa `neo4j`, no lee variables de
conexion y no tiene ninguna URL por defecto.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from ..ledger.entries import LedgerOperation
from ..ledger.supersession import CANONICAL_REASONS as _LEDGER_CANONICAL_REASONS
from . import codes, cypher, state
from . import correction_reasons
from .apply_identity import apply_id_for_view
from .ownership_identity import ownership_id_for_view
from .admission import declares_local_override
from .errors import WriterAbort
from .idempotency import AppliedKeyStore
from .visibility import DEFAULT_LEVEL, SIN_DECLARAR, VisibilityStampError, nivel_inicial
from .view import SignedView

#: M4 (docs/v3/49 §2.5): catalogo COMPARTIDO con el ledger local -- una sola
#: fuente de verdad para los motivos canonicos de un ASSERT, en vez de
#: duplicar la lista aqui. `LOCAL_DIVERGENCE` es el unico motivo admisible
#: para una operacion que trae `local_override_of`: los otros tres motivos de
#: la misma familia (`INITIAL_ASSERTION`, `NEW_EVIDENCE`,
#: `REINSTATED_AFTER_REVIEW`) describen una asercion CORRIENTE, no una
#: divergencia local, y aceptarlos aqui confundiria las dos cosas.
_LOCAL_DIVERGENCE_REASON = "LOCAL_DIVERGENCE"
assert _LOCAL_DIVERGENCE_REASON in _LEDGER_CANONICAL_REASONS[LedgerOperation.ASSERT]

#: `\Z` y no `$`: `$` tambien casa antes de un `\n` final.
_REASON_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}\Z")

CREATING_TYPES = frozenset({"CREATE_ENTITY", "CREATE_ASSERTION"})
RELATION_TYPES = frozenset({"LINK_EXISTING", "PROJECT_RELATION"})
#: Operaciones que cierran una vigencia. Exigen `reason_code` (R1 del ledger).
CLOSING_TYPES = frozenset({"UPDATE_ENTITY", "SUPERSEDE_ASSERTION"})
SUPPORTED_TYPES = CREATING_TYPES | RELATION_TYPES | CLOSING_TYPES


@dataclass
class AppliedOperation:
    """Lo que una operacion escribio de verdad. Base del rollback."""

    operation_id: str
    operation_type: str
    idempotency_key: str
    kind: str  # NODE | RELATIONSHIP | PROPERTIES
    #: Lo que devolvio la escritura. Para nodos y aserciones es el identificador
    #: DURABLE (`entity_id`/`assertion_id`); para una relacion es el `elementId`
    #: de Neo4j, que NO es identidad durable: se regenera al restaurar un dump.
    #: Por eso el rollback de relaciones no lo usa (ver `predicate`/`object_id`).
    created_id: Optional[str] = None
    target_id: Optional[str] = None
    #: Identidad de dominio de una relacion escrita: sujeto (`target_id`),
    #: predicado y objeto, mas el ambito. Con esto la relacion se vuelve a
    #: localizar en cualquier base restaurada.
    subject_id: Optional[str] = None
    predicate: Optional[str] = None
    object_id: Optional[str] = None
    partida_id: Optional[str] = None
    #: Referencias de procedencia que ESTA operacion estampo en el nodo escrito
    #: (`evidence_fragment_ids` de la asercion). No son identidad: son lo que el
    #: rollback necesita saber para poder mirar la evidencia que sostiene lo que
    #: va a borrar ANTES de borrarlo, cuando las aristas todavia existen.
    evidence_fragment_ids: list[str] = field(default_factory=list)
    #: Etiqueta base del nodo escrito (`V3Entity`/`V3Assertion`). El rollback
    #: la necesita para no borrar por patron sin etiqueta: sin ella, una
    #: consulta de borrado alcanza cualquier nodo que comparta clave.
    node_label: Optional[str] = None
    previous_state: Optional[dict[str, Any]] = None
    changed_props: dict[str, Any] = field(default_factory=dict)
    #: M4 (rework): marcas de revision de ESTA operacion. No son rechazos: la
    #: operacion se aplico. Existen para que la auditoria encuentre lo que hay
    #: que mirar sin conocer la forma interna del grafo (sin tener que buscar
    #: `local_override_of IS NOT NULL` a mano).
    review_marks: list[dict[str, Any]] = field(default_factory=list)
    #: Carril E. Aristas PROYECTADAS que este cierre de asercion modifico
    #: tambien (`apply_to_projection`): por cada una, su identidad de dominio
    #: (sujeto, predicado, objeto, `idempotency_key` de la arista), lo que se
    #: le fijo y lo que tenia antes. G-1 las restaura con eso.
    projections: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "operation_type": self.operation_type,
            "idempotency_key": self.idempotency_key,
            "kind": self.kind,
            "created_id": self.created_id,
            "target_id": self.target_id,
            "subject_id": self.subject_id,
            "predicate": self.predicate,
            "object_id": self.object_id,
            "partida_id": self.partida_id,
            "evidence_fragment_ids": list(self.evidence_fragment_ids),
            "node_label": self.node_label,
            "previous_state": self.previous_state,
            "changed_props": dict(self.changed_props),
            "review_marks": [dict(m) for m in self.review_marks],
            "projections": [dict(p) for p in self.projections],
        }


@dataclass
class ExecutionContext:
    """Contexto de una ejecucion concreta. Nada de esto sale del plan."""

    operator_id: str
    written_at: str
    applied_keys: AppliedKeyStore


@dataclass
class ExecutionOutcome:
    applied: list[AppliedOperation] = field(default_factory=list)
    noop_keys: list[str] = field(default_factory=list)

    @property
    def created_ids(self) -> list[str]:
        return [a.created_id for a in self.applied if a.created_id]

    @property
    def review_marks(self) -> list[dict[str, Any]]:
        """Todo lo que esta ejecucion deja pendiente de mirar, ya resuelto.

        Cada marca lleva la operacion y el objetivo, para que un auditor no
        tenga que volver al grafo ni saber que campo mirar.
        """
        out: list[dict[str, Any]] = []
        for applied in self.applied:
            for mark in applied.review_marks:
                out.append(
                    {
                        "operation_id": applied.operation_id,
                        "assertion_id": applied.target_id,
                        **mark,
                    }
                )
        return out


# --- Utilidades de lectura del driver -------------------------------------
def _field(record: Any, name: str) -> Any:
    """Lee un campo de un registro del driver sin asumir su clase concreta."""
    if record is None:
        return None
    if isinstance(record, dict):
        return record.get(name)
    try:
        return record[name]
    except (KeyError, TypeError, IndexError):
        return getattr(record, name, None)


def _single(tx: Any, query: cypher.Query) -> Any:
    """Ejecuta y devuelve el unico registro, o None. Traduce fallos del driver."""
    try:
        result = tx.run(query.cypher, query.params)
        return result.single() if result is not None else None
    except WriterAbort:
        raise
    except Exception as exc:
        raise WriterAbort(
            codes.EXEC_DRIVER_FAILURE,
            f"el driver fallo ejecutando la consulta: {exc}",
            {"cypher": query.cypher},
        ) from exc


# --- Precondiciones -------------------------------------------------------
def _check_expected_state(
    tx: Any,
    op: dict,
    workspace: str,
    target_id: str,
    is_assertion: bool,
    partida_id: str | None = None,
    *,
    solo_referencia: bool = False,
    ancla_en_plan: bool = False,
) -> dict:
    """Concurrencia optimista. Un desajuste aborta el PLAN, no la operacion.

    M3 (docs/v3/49 §2.4): la lectura esta ACOTADA al ambito del plan
    (`partida_id`). Si no aparece nada ahi, se distingue -- con una segunda
    consulta, tambien en Cypher -- entre "no existe" (`EXEC_TARGET_MISSING`)
    y "existe, pero en otro ambito" (`EXEC_SCOPE_MISMATCH`, el Invariante 2
    violado en lectura: leer un nodo de otra partida y operarlo).

    `solo_referencia=True` cuando el objetivo NO se muta y solo se
    REFERENCIA (los extremos de una relacion). El ambito que manda entonces
    es el de VISIBILIDAD (`cypher.read_entity_state_visible`), el mismo que
    `cypher.create_relation` ya aplica a sus dos extremos: capa juego + la
    partida propia. No ensancha nada hacia otra partida -- un nodo de
    `partida:B` sigue sin ser visible desde `partida:A`, la segunda consulta
    lo encuentra y el aborto sigue siendo `EXEC_SCOPE_MISMATCH`.

    La distincion no es "mas laxo": es la unica lectura coherente con el
    modelo (docs/v3/49 §0, §2.3). Exigir igualdad exacta tambien para
    referenciar hacia el mando dice que una partida hereda el lore y a la vez
    hace esa herencia imposible de escribir.
    """
    if solo_referencia and not is_assertion:
        reader = cypher.read_entity_state_visible
    else:
        reader = cypher.read_assertion_state if is_assertion else cypher.read_entity_state
    record = _single(tx, reader(target_id, workspace, partida_id))
    if record is None:
        any_scope_reader = (
            cypher.read_assertion_state_any_scope
            if is_assertion
            else cypher.read_entity_state_any_scope
        )
        if _single(tx, any_scope_reader(target_id, workspace)) is not None:
            raise WriterAbort(
                codes.EXEC_SCOPE_MISMATCH,
                f"la operacion {op['operation_id']} apunta a {target_id!r}, que "
                "existe pero en otro ambito de partida que el declarado por el plan",
                {
                    "operation_id": op["operation_id"],
                    "target_id": target_id,
                    "declared_partida_id": partida_id,
                },
            )
        raise WriterAbort(
            codes.EXEC_TARGET_MISSING,
            f"la operacion {op['operation_id']} apunta a {target_id!r}, que no existe",
            {"operation_id": op["operation_id"], "target_id": target_id},
        )
    version = _field(record, "version")
    state_hash = _field(record, "state_hash")
    if (
        is_assertion
        and state_hash is None
        and (op.get("expected_hash") or {}).get("value") is not None
    ):
        # Carril E: las aserciones que crea el writer no guardan `state_hash`.
        # Su hash EFECTIVO se recalcula aqui desde el mapa completo, con la
        # MISMA funcion con la que quien construyo el plan lo observo. No es
        # relajar el control: un plan que traiga otro hash sigue abortando, y
        # el valor devuelto es el recalculado, no el del plan.
        props = _field(_single(tx, cypher.read_assertion_props(target_id, workspace, partida_id)),
                       "props")
        if props is not None and hasattr(props, "keys"):
            state_hash = state.effective_state_hash(dict(props))
    if ancla_en_plan:
        # El extremo lo ha creado el `CREATE_ENTITY` de ESTE apply, unas
        # operaciones mas arriba y dentro de esta misma transaccion (el llamante
        # ya ha comprobado que el plan lo trae Y que esta ejecucion lo creo: un
        # alta que salio no-op por clave de idempotencia no es un ancla). No hay
        # una version previa contra la que comparar.
        #
        # Lo que NO se salta: la lectura de arriba. Si el nodo no existe o
        # pertenece a otro ambito, esta funcion ya ha abortado con
        # `EXEC_TARGET_MISSING` o `EXEC_SCOPE_MISMATCH`. Se omite la
        # comparacion optimista, no la comprobacion de que el extremo esta ahi.
        return {"version": version, "state_hash": state_hash}
    if version != op["expected_version"]:
        raise WriterAbort(
            codes.EXEC_VERSION_MISMATCH,
            "la version leida no es la esperada: el grafo se movio bajo el plan",
            {
                "operation_id": op["operation_id"],
                "target_id": target_id,
                "expected_version": op["expected_version"],
                "actual_version": version,
            },
        )
    expected_hash = (op.get("expected_hash") or {}).get("value")
    # El plan trae el hash como `{algorithm, value}` (asi lo exige el contrato)
    # y el grafo lo devuelve como hexadecimal. Se comparan los DOS
    # hexadecimales: sin normalizar, un documento nunca es igual a una cadena y
    # el control optimista se volveria un rechazo constante, no una
    # comprobacion. No se relaja nada -- `None` sigue siendo `None` y un
    # hexadecimal distinto sigue abortando.
    if expected_hash is not None and state.hash_value(state_hash) != state.hash_value(
        expected_hash
    ):
        raise WriterAbort(
            codes.EXEC_HASH_MISMATCH,
            "el hash de estado leido no es el esperado",
            {
                "operation_id": op["operation_id"],
                "target_id": target_id,
                "expected_hash": expected_hash,
                "actual_hash": state_hash,
            },
        )
    return {"version": version, "state_hash": state_hash}


def _assert_absent(tx: Any, op: dict, workspace: str, target_id: str, is_assertion: bool) -> None:
    """CREATE-only estricto: crear algo que ya existe es un conflicto, no un update.

    Deliberadamente SIN filtro de partida (`*_any_scope`): la identidad de un
    `entity_id`/`assertion_id` es unica en todo el workspace, cruzando capa
    juego y todas sus partidas -- dos ambitos jamas comparten el mismo id.
    """
    reader = (
        cypher.read_assertion_state_any_scope
        if is_assertion
        else cypher.read_entity_state_any_scope
    )
    existente = _single(tx, reader(target_id, workspace))
    if existente is not None:
        detalle: dict[str, Any] = {"operation_id": op["operation_id"], "target_id": target_id}
        # P4. «YA EXISTE CON OTRA VISIBILIDAD» es otra causa que «ya existe»:
        # la misma identidad ya escrita con otra visibilidad -- lo normal, la
        # misma fuente reingerida tras mover el fichero de carpeta. El codigo
        # es el mismo (el writer sigue siendo CREATE-only y no cambia la
        # visibilidad de lo escrito); lo que cambia es que el DETALLE lo dice,
        # para que el acuse no culpe a «otra ingesta».
        previa = _field(existente, "visibility")
        pedida = (op.get("payload") or {}).get("visibility") or DEFAULT_LEVEL.value
        if isinstance(previa, str) and previa and previa != pedida:
            detalle.update({
                "otra_visibilidad": True,
                "visibilidad_existente": previa,
                "visibilidad_del_plan": pedida,
            })
        raise WriterAbort(
            codes.EXEC_TARGET_ALREADY_EXISTS,
            f"la operacion {op['operation_id']} crea {target_id!r}, que ya existe"
            + (f" con visibilidad {previa!r} (el plan pide {pedida!r})"
               if detalle.get("otra_visibilidad") else ""),
            detalle,
        )


#: Codigo de Neo4j cuando una escritura choca con una restriccion de unicidad.
#: Se reconoce por el CODIGO que el driver pone en la excepcion (`.code`), sin
#: importar el paquete `neo4j`: este modulo no lo conoce, a proposito.
_RESTRICCION_VIOLADA = "ConstraintValidationFailed"


def _es_restriccion_violada(exc: Optional[BaseException]) -> bool:
    """¿La causa es una violacion de unicidad del servidor? Por codigo, no por texto."""
    while exc is not None:
        if _RESTRICCION_VIOLADA in str(getattr(exc, "code", "") or ""):
            return True
        exc = exc.__cause__
    return False


def _carrera_de_creacion(exc: WriterAbort, op: dict, target_id: str) -> WriterAbort:
    """RC2-05 (#301). Dos APPLY a la vez creando la MISMA identidad.

    `_assert_absent` lee antes de crear, pero entre esa lectura y el `CREATE`
    otro APPLY puede confirmar el mismo nodo: el servidor lo para con su
    restriccion de unicidad y el driver lo entrega como un fallo cualquiera.
    Dicho como `EXEC_DRIVER_FAILURE`, el operador leeria «no se ha podido
    hablar con el conocimiento» cuando lo que paso es que ESO YA EXISTE: se
    traduce al mismo codigo que la lectura previa habria dado. Cualquier otro
    fallo del driver sigue saliendo tal cual.
    """
    if exc.code == codes.EXEC_DRIVER_FAILURE and _es_restriccion_violada(exc):
        return WriterAbort(
            codes.EXEC_TARGET_ALREADY_EXISTS,
            f"la operacion {op['operation_id']} crea {target_id!r}, que otro "
            "apply concurrente acaba de crear",
            {"operation_id": op["operation_id"], "target_id": target_id,
             "concurrente": True},
        )
    return exc


def _check_local_override(
    tx: Any, op: dict, payload: dict, workspace: str, partida_id: str | None = None
) -> list[dict[str, Any]]:
    """M4 (docs/v3/49 §2.5): el otro filo del Invariante 2 para `local_override_of`.

    `admission.py` (`_local_override_incoherence`) ya rechazo, sin tocar
    Neo4j, el caso estructural (capa juego declarando un override). Lo que
    solo se sabe leyendo el grafo es si el `assertion_id` apuntado es de
    verdad de CAPA JUEGO -- ni de la propia partida (una cadena de
    overrides), ni de otra partida (el cruce cross-partida). Ambos casos
    ilegitimos comparten un solo chequeo: leer el objetivo ACOTADO a capa
    juego (`partida_id=None`, la misma `_scoped_match` de M3) y, si no
    aparece ahi, distinguir "no existe en ningun ambito" de "existe, pero no
    es de capa juego" -- exactamente el mismo patron MISSING/SCOPE_MISMATCH
    que ya usa `_check_expected_state`.

    SEMANTICA DE CADENAS (decision explicita de M4): un override SIEMPRE
    apunta a capa juego, nunca a otro override. Overridear un override ya
    existente cae en la misma rama que overridear el hecho de otra partida:
    `EXEC_LOCAL_OVERRIDE_TARGET_NOT_GAME_LAYER`. Se elige "sin cadenas" y no
    "colapsar al original" ni "resolver al ultimo de la cadena" porque
    cualquiera de esas dos exigiria que el writer recorriera un grafo de
    punteros para decidir una escritura -- justo el tipo de logica que este
    modulo evita a proposito (fail-closed simple, sin inferencia). Quien
    quiera corregir una divergencia local ya escrita debe hacerlo sobre ESA
    afirmacion de partida (via el ciclo de vida normal: confirmar, contradecir
    o retractar), no encadenando un override sobre otro.

    UNICIDAD (rework, P1 del dictamen): dentro de `(workspace, partida_id)`
    solo puede haber UN `local_override_of` apuntando al mismo hecho de lore.
    El segundo intento es un conflicto duro
    (`EXEC_LOCAL_OVERRIDE_ALREADY_DECLARED`), con el mismo criterio CREATE-only
    de `_assert_absent`: ni se fusiona, ni se encadena, ni "gana el ultimo".
    Sin esto, la propia partida podia acabar viendo dos divergencias
    simultaneas del mismo hecho, sin desempate posible en lectura.

    Devuelve las MARCAS DE REVISION de la operacion (vacio si no declara
    ninguna divergencia): la escritura se aplica, pero deja constancia
    explicita en el resultado. El circuito de aprobacion humana es M5; aqui
    solo se garantiza que la divergencia no pase inadvertida.
    """
    if not declares_local_override(payload):
        return []
    target = payload["local_override_of"]
    reason = payload.get("reason_code")
    if reason != _LOCAL_DIVERGENCE_REASON:
        raise WriterAbort(
            codes.EXEC_LOCAL_OVERRIDE_REASON_INVALID,
            f"la operacion {op['operation_id']} declara local_override_of sin el "
            f"reason_code canonico {_LOCAL_DIVERGENCE_REASON!r} (R1 del ledger)",
            {"operation_id": op["operation_id"], "reason_code": reason},
        )
    # Acotado a capa juego (`partida_id=None`), NUNCA al ambito del plan: un
    # override siempre apunta al lore compartido, jamas a la propia partida
    # ni a otra.
    game_state = _single(tx, cypher.read_assertion_state(target, workspace, None))
    if game_state is not None:
        if partida_id is not None:
            existing = _single(tx, cypher.find_local_override(workspace, partida_id, target))
            if existing is not None:
                raise WriterAbort(
                    codes.EXEC_LOCAL_OVERRIDE_ALREADY_DECLARED,
                    f"la operacion {op['operation_id']} declara "
                    f"local_override_of={target!r}, pero la partida {partida_id!r} ya "
                    "tiene una divergencia local declarada sobre ese mismo hecho de "
                    "capa juego: una partida diverge de un hecho del lore UNA vez",
                    {
                        "operation_id": op["operation_id"],
                        "local_override_of": target,
                        "partida_id": partida_id,
                        "existing_assertion_id": _field(existing, "id"),
                    },
                )
        return [
            {
                "code": codes.LOCAL_DIVERGENCE_PENDING_REVIEW,
                "local_override_of": target,
                "partida_id": partida_id,
            }
        ]
    if _single(tx, cypher.read_assertion_state_any_scope(target, workspace)) is not None:
        raise WriterAbort(
            codes.EXEC_LOCAL_OVERRIDE_TARGET_NOT_GAME_LAYER,
            f"la operacion {op['operation_id']} declara local_override_of={target!r}, "
            "que existe pero no es de capa juego (pertenece a una partida, la "
            "propia u otra): un override solo puede apuntar al lore compartido",
            {"operation_id": op["operation_id"], "local_override_of": target},
        )
    raise WriterAbort(
        codes.EXEC_LOCAL_OVERRIDE_TARGET_MISSING,
        f"la operacion {op['operation_id']} declara local_override_of={target!r}, "
        "que no existe en ningun ambito de este workspace",
        {"operation_id": op["operation_id"], "local_override_of": target},
    )


def _require(value: Any, op: dict, what: str) -> Any:
    if not value:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            f"la operacion {op['operation_id']} ({op['operation_type']}) exige {what}",
            {"operation_id": op["operation_id"], "missing": what},
        )
    return value


def _reason_code(op: dict) -> str:
    """R1: el motivo viaja al grafo o no se escribe.

    El contrato congelado de `fact-assertion` no tiene campo de motivo, asi que
    `COPYRIGHT_TAKEDOWN` y `EXTRACTION_ERROR` dejarian el mismo nodo. El ledger
    lo puso por escrito como requisito de integracion: el writer transporta el
    `reason_code` del payload, y si no viene, no cierra nada.
    """
    value = (op.get("payload") or {}).get("reason_code")
    if not isinstance(value, str) or not _REASON_CODE.match(value):
        raise WriterAbort(
            codes.EXEC_REASON_CODE_MISSING,
            f"la operacion {op['operation_id']} cierra una vigencia sin reason_code valido "
            "(R1 del ledger): sin el, el grafo no distingue un takedown de un error",
            {"operation_id": op["operation_id"], "reason_code": value},
        )
    return value


def _validated_payload(op: dict) -> tuple[dict[str, Any], dict[str, Any]]:
    """Valida la parte ejecutable de una operacion sin consultar el grafo.

    Es deliberadamente comun a apply y dry-run: una simulacion no puede
    presentar como ejecutable un payload que el writer real rechazaria.
    """
    op_type = op["operation_type"]
    if op_type not in SUPPORTED_TYPES:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_OPERATION,
            f"tipo de operacion no soportado: {op_type}",
            {"operation_id": op["operation_id"], "operation_type": op_type},
        )
    payload = dict(op.get("payload") or {})
    # T2: la sesion de REVELACION viaja en el payload, que es el punto de
    # extension DOCUMENTADO del contrato (`additionalProperties: true`, por
    # depender del tipo de operacion y de la ontologia). No se anadio al
    # esquema del plan a proposito: los contratos v3 estan congelados en
    # 1.0.0 y hay una prueba que lo verifica byte a byte; ampliarlos sin
    # versionar seria colar un cambio de contrato por la puerta de atras.
    # Se retira antes de calcular `props` para que no acabe como propiedad
    # cruda del nodo: la estampa `visibility.stamp`, no el payload.
    payload.pop("known_from_session", None)
    # Carril E: banderas de la CORRECCION desde la web. No son propiedades del
    # nodo: `visibility_override` es un NIVEL (se valida aqui, comun a apply y
    # dry-run) y `apply_to_projection` dice si el cierre de una asercion
    # alcanza tambien a su arista proyectada. Solo en cierres de vigencia.
    override = payload.pop("visibility_override", None)
    proyeccion = payload.pop("apply_to_projection", None)
    if (override is not None or proyeccion is not None) and op_type not in CLOSING_TYPES:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            "visibility_override/apply_to_projection solo valen en un cierre de vigencia",
            {"operation_id": op["operation_id"], "operation_type": op_type},
        )
    if proyeccion is not None and (
        not isinstance(proyeccion, bool) or op_type != "SUPERSEDE_ASSERTION"
    ):
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            "apply_to_projection es un booleano y solo vale en SUPERSEDE_ASSERTION",
            {"operation_id": op["operation_id"]},
        )
    if override is not None:
        try:
            if nivel_inicial(override) is None:  # pragma: no cover - None filtrado arriba
                raise VisibilityStampError("override vacio")
        except VisibilityStampError as exc:
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                str(exc),
                {"operation_id": op["operation_id"]},
            ) from exc
    # P4: la VISIBILIDAD INICIAL viaja por el mismo punto de extension y por
    # la misma razon. Se retira antes de `safe_props` --que la rechazaria por
    # reservada-- y se valida AQUI, comun a apply y dry-run: un nivel que el
    # writer no admite no puede salir de la simulacion como ejecutable.
    try:
        nivel_inicial(payload.pop("visibility", None))
    except VisibilityStampError as exc:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            str(exc),
            {"operation_id": op["operation_id"]},
        ) from exc
    props = cypher.safe_props(payload)
    def _estampar(fn, *args, **kwargs):
        """Traduce un fallo de declaracion en un aborto con codigo propio."""
        try:
            return fn(*args, **kwargs)
        except VisibilityStampError as exc:
            raise WriterAbort(
                codes.EXEC_REVELACION_NO_DECLARADA,
                str(exc),
                {"operation_id": op.get("operation_id")},
            ) from exc

    if op_type == "CREATE_ENTITY":
        _require(op.get("target_entity_id"), op, "target_entity_id")
        cypher.safe_token(payload.get("entity_type"), "etiqueta")
    elif op_type == "CREATE_ASSERTION":
        _require(op.get("assertion_id"), op, "assertion_id")
    elif op_type in RELATION_TYPES:
        _require(payload.get("subject_entity_id"), op, "payload.subject_entity_id")
        _require(payload.get("object_entity_id"), op, "payload.object_entity_id")
        predicate = _require(payload.get("predicate"), op, "payload.predicate")
        cypher.safe_token(predicate, "tipo de relacion")
    else:
        _require(
            op.get("assertion_id")
            if op_type == "SUPERSEDE_ASSERTION"
            else op.get("target_entity_id"),
            op,
            "assertion_id" if op_type == "SUPERSEDE_ASSERTION" else "target_entity_id",
        )
        _correction_extras(op, props, _reason_code(op), override)
    return payload, props


def _correction_extras(
    op: dict, props: dict[str, Any], reason: str, override: Any
) -> tuple[dict[str, Any], frozenset]:
    """Carril E: lo que un cierre de vigencia fija ADEMAS de la vigencia.

    Devuelve `(extra, permitidas)`: las propiedades de edicion o de override
    que esta operacion escribe y la ampliacion de whitelist que eso exige.
    Cada ampliacion va atada a SU motivo de catalogo
    (`correction_reasons`): una edicion sin `CORRECTED_EXTRACTION` o un
    override sin `EXPLICIT_VISIBILITY_OVERRIDE` abortan. Asi ninguna de las
    dos puede viajar escondida en un cierre corriente.
    """
    extra: dict[str, Any] = {}
    permitidas: frozenset = frozenset()
    edicion = {k: v for k, v in props.items() if k in cypher.ALLOWED_EDIT_PROPS}
    if edicion:
        if op["operation_type"] != "UPDATE_ENTITY":
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                "nombre, tipo y alias solo se editan en una entidad (UPDATE_ENTITY)",
                {"operation_id": op["operation_id"], "properties": sorted(edicion)},
            )
        if reason not in correction_reasons.EDIT_REASONS:
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                f"editar {sorted(edicion)} exige un motivo de "
                f"{sorted(correction_reasons.EDIT_REASONS)}, no {reason!r}",
                {"operation_id": op["operation_id"], "reason_code": reason},
            )
        if "entity_type" in edicion:
            cypher.safe_token(edicion["entity_type"], "etiqueta")
        for clave in ("name", "canonical_name", "display_name"):
            if clave in edicion and (
                not isinstance(edicion[clave], str) or not edicion[clave].strip()
            ):
                raise WriterAbort(
                    codes.EXEC_UNSUPPORTED_PAYLOAD,
                    f"{clave} no puede quedar vacio",
                    {"operation_id": op["operation_id"], "property": clave},
                )
        if "aliases" in edicion and not (
            isinstance(edicion["aliases"], list)
            and all(isinstance(a, str) for a in edicion["aliases"])
        ):
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                "aliases es una lista de cadenas",
                {"operation_id": op["operation_id"], "property": "aliases"},
            )
        extra.update(edicion)
        permitidas |= cypher.ALLOWED_EDIT_PROPS
    es_override = reason in correction_reasons.VISIBILITY_REASONS
    if (override is not None) != es_override:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            "un cambio de visibilidad exige a la vez visibility_override y el motivo "
            f"{correction_reasons.EXPLICIT_VISIBILITY_OVERRIDE} (docs/89 §3)",
            {"operation_id": op["operation_id"], "reason_code": reason},
        )
    if override is not None:
        extra["visibility"] = override
        extra["visibility_source"] = cypher.VISIBILITY_SOURCE_OVERRIDE
        permitidas |= cypher.ALLOWED_OVERRIDE_PROPS
    return extra, permitidas


# --- Procedencia ----------------------------------------------------------
def _provenance(view: SignedView, op: dict, ctx: ExecutionContext) -> dict[str, Any]:
    """Lo que el writer estampa el mismo en todo lo que escribe.

    `written_snapshot_id` es el testigo externo de R2 dentro del propio grafo;
    `reason_codes` transporta las razones de la decision (R1).
    """
    decision = view.decision_by_id(op["decision_id"])
    return {
        "workspace": view.workspace,
        "partida_id": view.partida_id,
        "version": 0,
        "written_snapshot_id": view.snapshot_id,
        "written_by_plan_hash": view.plan_hash_value,
        "written_by_operator": ctx.operator_id,
        "written_at": ctx.written_at,
        "idempotency_key": op["idempotency_key"],
        "decision_id": op["decision_id"],
        "reason_codes": list(decision.get("reason_codes") or []),
        "evidence_fragment_ids": list(op.get("evidence_fragment_ids") or []),
        "source_asset_id": view.source_asset_id,
        "collection_id": view.collection_id,
        "engine_version": view.engine_version,
        "ontology_version": view.ontology_version,
        "game_profile": view.game_profile,
    }


# --- Una operacion --------------------------------------------------------
def execute_operation(
    tx: Any, op: dict, view: SignedView, ctx: ExecutionContext,
    creadas_aqui: frozenset = frozenset(),
) -> AppliedOperation:
    op_type = op["operation_type"]
    ws = view.workspace
    partida_id = view.partida_id
    payload, props = _validated_payload(op)
    prov = _provenance(view, op, ctx)
    # T2: la sesion de REVELACION se declara por OPERACION, no por plan: dos
    # hechos del mismo plan pueden revelarse en sesiones distintas. Ausente en
    # ambito de partida -> el estampado aborta antes de tocar Neo4j.
    desde = (op.get("payload") or {}).get("known_from_session", SIN_DECLARAR)
    # P4: la visibilidad INICIAL de esta operacion, ya validada arriba. `None`
    # (no declarada) deja que `stamp` aplique el defecto restrictivo, `secret`
    # con `visibility_source=default_fail_closed`, exactamente como antes.
    vis = nivel_inicial((op.get("payload") or {}).get("visibility"))

    def _estampar(fn, *args, **kwargs):
        """Traduce un fallo de declaracion en un aborto con codigo propio."""
        try:
            return fn(*args, **kwargs)
        except VisibilityStampError as exc:
            raise WriterAbort(
                codes.EXEC_REVELACION_NO_DECLARADA,
                str(exc),
                {"operation_id": op.get("operation_id")},
            ) from exc

    if op_type == "CREATE_ENTITY":
        entity_id = _require(op.get("target_entity_id"), op, "target_entity_id")
        _assert_absent(tx, op, ws, entity_id, is_assertion=False)
        label = payload.get("entity_type")
        try:
            record = _single(
                tx,
                _estampar(cypher.create_entity, entity_id, ws, label,
                          {**props, **prov}, partida_id, known_from_session=desde,
                          visibility=vis),
            )
        except WriterAbort as exc:
            raise _carrera_de_creacion(exc, op, entity_id) from exc
        return AppliedOperation(
            operation_id=op["operation_id"],
            operation_type=op_type,
            idempotency_key=op["idempotency_key"],
            kind="NODE",
            created_id=_field(record, "id") or entity_id,
            target_id=entity_id,
            partida_id=partida_id,
            node_label=cypher.LABEL_ENTITY,
        )

    if op_type == "CREATE_ASSERTION":
        assertion_id = _require(op.get("assertion_id"), op, "assertion_id")
        _assert_absent(tx, op, ws, assertion_id, is_assertion=True)
        marks = _check_local_override(tx, op, payload, ws, partida_id)
        try:
            record = _single(
                tx,
                _estampar(cypher.create_assertion, assertion_id, ws,
                          {**props, **prov}, partida_id, known_from_session=desde,
                          visibility=vis),
            )
        except WriterAbort as exc:
            raise _carrera_de_creacion(exc, op, assertion_id) from exc
        return AppliedOperation(
            operation_id=op["operation_id"],
            operation_type=op_type,
            idempotency_key=op["idempotency_key"],
            kind="NODE",
            created_id=_field(record, "id") or assertion_id,
            target_id=assertion_id,
            subject_id=payload.get("subject_entity_id"),
            object_id=payload.get("object_entity_id"),
            partida_id=partida_id,
            evidence_fragment_ids=list(prov.get("evidence_fragment_ids") or []),
            node_label=cypher.LABEL_ASSERTION,
            review_marks=marks,
        )

    if op_type in RELATION_TYPES:
        subject = _require(payload.get("subject_entity_id"), op, "payload.subject_entity_id")
        obj = _require(payload.get("object_entity_id"), op, "payload.object_entity_id")
        predicate = _require(payload.get("predicate"), op, "payload.predicate")
        target = op.get("target_entity_id") or subject
        # El objetivo de una relacion NO se muta: solo se referencia (la
        # escritura es la arista, que nace con el `partida_id` del plan). Por
        # eso la precondicion se lee con el ambito de VISIBILIDAD, el mismo
        # que `create_relation` exige abajo a sus dos extremos. Con el ambito
        # exacto, un plan de partida no podia enlazar el lore compartido.
        # Proyeccion anclada al alta del propio plan: `expected_state`
        # WOULD_CREATE y sin version esperada. Se reconfirma aqui, sobre el
        # plan FIRMADO, que ese alta existe de verdad: un plan que pidiera
        # saltarse el control optimista sin traer el `CREATE_ENTITY` del
        # extremo no es un plan anclado, y aborta.
        ancla_en_plan = (
            op.get("expected_state") == "WOULD_CREATE"
            and op.get("expected_version") is None
        )
        if ancla_en_plan:
            altas = {
                otra.get("target_entity_id")
                for otra in view.mutation_operations
                if otra["operation_type"] == "CREATE_ENTITY"
            }
            if target not in altas:
                raise WriterAbort(
                    codes.EXEC_TARGET_MISSING,
                    f"la operacion {op['operation_id']} dice anclarse al alta de "
                    f"{target!r} en este plan, pero el plan no trae ese CREATE_ENTITY",
                    {"operation_id": op["operation_id"], "target_id": target},
                )
            if target not in creadas_aqui:
                # EL PLAN TRAE EL ALTA, PERO ESTA EJECUCION NO LA HA HECHO: salio
                # no-op por su clave de idempotencia (el nodo lo creo un apply
                # anterior y pudo cambiar desde entonces). Sin version esperada
                # la arista se escribiria sin control optimista alguno, asi que
                # se aborta con codigo propio en vez de presumir el estado.
                raise WriterAbort(
                    codes.EXEC_ANCHOR_NOT_CREATED_HERE,
                    f"la operacion {op['operation_id']} se ancla al alta de "
                    f"{target!r}, pero esa alta no se ha ejecutado en este apply "
                    "(ya estaba aplicada): no hay version esperada contra la que "
                    "comprobar el nodo",
                    {"operation_id": op["operation_id"], "target_id": target},
                )
        previous = _check_expected_state(
            tx, op, ws, target, is_assertion=False, partida_id=partida_id,
            solo_referencia=True, ancla_en_plan=ancla_en_plan,
        )
        rel_props = {k: v for k, v in props.items() if k != "predicate"}
        record = _single(
            tx,
            _estampar(
                cypher.create_relation,
                predicate, subject, obj, ws, {**rel_props, **prov}, partida_id,
                known_from_session=desde, visibility=vis,
            ),
        )
        if record is None:
            raise WriterAbort(
                codes.EXEC_TARGET_MISSING,
                f"la operacion {op['operation_id']} enlaza con {obj!r}, que no es "
                "visible en el ambito del plan (no existe o pertenece a otra partida)",
                {"operation_id": op["operation_id"], "target_id": obj},
            )
        return AppliedOperation(
            operation_id=op["operation_id"],
            operation_type=op_type,
            idempotency_key=op["idempotency_key"],
            kind="RELATIONSHIP",
            created_id=_field(record, "id"),
            target_id=target,
            subject_id=subject,
            predicate=predicate,
            object_id=obj,
            partida_id=partida_id,
            previous_state=previous,
        )

    # Cierre de vigencia: UPDATE_ENTITY / SUPERSEDE_ASSERTION.
    is_assertion = op_type == "SUPERSEDE_ASSERTION"
    target = _require(
        op.get("assertion_id") if is_assertion else op.get("target_entity_id"),
        op,
        "assertion_id" if is_assertion else "target_entity_id",
    )
    reason = _reason_code(op)
    raw_payload = op.get("payload") or {}
    extra, permitidas = _correction_extras(
        op, props, reason, raw_payload.get("visibility_override")
    )
    previous = _check_expected_state(tx, op, ws, target, is_assertion=is_assertion, partida_id=partida_id)
    changed = {
        k: v for k, v in props.items() if k in cypher.ALLOWED_UPDATE_PROPS and k != "version"
    }
    changed.update(extra)
    changed["reason_code"] = reason
    changed["version"] = int(op["expected_version"]) + 1
    changed["updated_at"] = ctx.written_at
    if not is_assertion:
        # El estado cambia, asi que el hash que lo describia deja de hacerlo.
        # Se recalcula sobre el mapa RESULTANTE (lo leido + lo que se va a
        # fijar), dentro de la misma transaccion y despues de que
        # `_check_expected_state` haya comprobado que nadie se movio debajo.
        # Dejarlo sin tocar seria peor que no tenerlo: un hash que ya no
        # describe el nodo hace pasar una comprobacion que deberia fallar.
        actual = _single(tx, cypher.read_entity_props(target, ws, partida_id))
        previas = dict(_field(actual, "props") or {}) if actual is not None else {}
        changed["state_hash"] = state.state_hash_value({**previas, **changed})
    # Aserciones: su `state_hash` no se toca aqui (comportamiento previo). Las
    # que no lo guardan se comparan por su hash EFECTIVO, recalculado al leer
    # (`state.effective_state_hash`, carril E).
    writer_fn = (
        cypher.close_assertion_validity if is_assertion else cypher.close_entity_validity
    )
    record = _single(tx, writer_fn(target, ws, changed, partida_id, extra_allowed=permitidas))
    # G-1 (carril E): el VALOR PREVIO de cada propiedad cambiada, leido en la
    # misma sentencia que la cambia (`WITH n, properties(n) AS previas`). Una
    # propiedad que no existia vuelve como `None`, que es justo lo que hay que
    # restaurar (en Neo4j, `SET n.x = null` la quita). Si el driver no las
    # devuelve, el estado previo se queda en `{version, state_hash}` como
    # antes y el rollback lo declara irrecuperable en vez de inventarlo.
    anteriores = _field(record, "previous")
    if isinstance(anteriores, dict) or hasattr(anteriores, "keys"):
        anteriores = dict(anteriores)
        previous = {
            **previous,
            **{k: anteriores.get(k) for k in changed},
            "version": anteriores.get("version", previous.get("version")),
            "state_hash": anteriores.get("state_hash"),
        }
    else:
        anteriores = None
    proyecciones: list[dict[str, Any]] = []
    if is_assertion and raw_payload.get("apply_to_projection") is True:
        proyecciones = _cerrar_proyecciones(
            tx, op, ws, partida_id, target, anteriores, changed, permitidas
        )
    return AppliedOperation(
        operation_id=op["operation_id"],
        operation_type=op_type,
        idempotency_key=op["idempotency_key"],
        kind="PROPERTIES",
        target_id=target,
        partida_id=partida_id,
        node_label=cypher.LABEL_ASSERTION if is_assertion else cypher.LABEL_ENTITY,
        previous_state=previous,
        changed_props=changed,
        projections=proyecciones,
    )


#: Lo que un cierre de asercion traslada a su arista proyectada. NO la version
#: ni el hash (son de la asercion) ni `superseded_by` (la arista sucesora, si
#: la hay, la escribe su propio `PROJECT_RELATION`).
_PROPS_DE_PROYECCION = frozenset(
    {"status", "valid_to", "reason_code", "updated_at", "visibility", "visibility_source"}
)


def _cerrar_proyecciones(
    tx: Any,
    op: dict,
    ws: str,
    partida_id: Optional[str],
    assertion_id: str,
    anteriores: Optional[dict[str, Any]],
    changed: dict[str, Any],
    permitidas: frozenset,
) -> list[dict[str, Any]]:
    """Aplica a la(s) arista(s) proyectada(s) de la asercion el mismo cambio.

    La arista se identifica por DOMINIO desde la propia asercion (sus
    extremos, su predicado y su `decision_id`), leidos en la sentencia que la
    cerro. Sin eso no hay identidad y se aborta: cerrar el hecho dejando su
    arista dibujada es exactamente el arbol mentiroso que esto evita.
    """
    a = anteriores or {}
    faltan = [c for c in ("predicate", "subject_entity_id", "object_entity_id", "decision_id")
              if not a.get(c)]
    if faltan:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            f"la asercion {assertion_id!r} no permite localizar su proyeccion "
            f"(faltan {faltan})",
            {"operation_id": op["operation_id"], "assertion_id": assertion_id},
        )
    props = {k: v for k, v in changed.items() if k in _PROPS_DE_PROYECCION}
    query = cypher.close_projection_query(
        a["predicate"], a["subject_entity_id"], a["object_entity_id"], ws,
        a["decision_id"], props, partida_id, extra_allowed=permitidas,
    )
    try:
        resultado = tx.run(query.cypher, query.params)
        filas = list(resultado) if resultado is not None else []
    except WriterAbort:
        raise
    except Exception as exc:
        raise WriterAbort(
            codes.EXEC_DRIVER_FAILURE,
            f"el driver fallo cerrando la proyeccion: {exc}",
            {"cypher": query.cypher},
        ) from exc
    fuera: list[dict[str, Any]] = []
    for fila in filas:
        previas = _field(fila, "previous")
        previas = dict(previas) if previas is not None else {}
        fuera.append({
            "subject": a["subject_entity_id"],
            "predicate": a["predicate"],
            "object": a["object_entity_id"],
            "edge_idempotency_key": _field(fila, "clave"),
            "changed": dict(props),
            "restore": {k: previas.get(k) for k in props},
        })
    return fuera


# --- El plan entero -------------------------------------------------------
def execute_plan(driver: Any, view: SignedView, ctx: ExecutionContext) -> ExecutionOutcome:
    """Aplica el plan en UNA transaccion. Cualquier fallo la revierte entera.

    La marca autoritativa vive en Neo4j y se crea dentro de esta transaccion.
    El almacén inyectado se actualiza después sólo como caché compatible.
    """
    outcome = ExecutionOutcome()
    pending: list[AppliedOperation] = []

    try:
        session_cm = driver.session()
    except Exception as exc:
        raise WriterAbort(
            codes.EXEC_DRIVER_FAILURE, f"no se pudo abrir la sesion: {exc}"
        ) from exc

    with session_cm as session:
        try:
            tx = session.begin_transaction()
        except Exception as exc:
            raise WriterAbort(
                codes.EXEC_DRIVER_FAILURE, f"no se pudo abrir la transaccion: {exc}"
            ) from exc
        try:
            for op in view.mutation_operations:
                key = op["idempotency_key"]
                cached = ctx.applied_keys.is_applied(key)
                claimed = _single(
                    tx,
                    cypher.claim_applied_operation(
                        view.workspace,
                        key,
                        view.plan_hash_value,
                        op["operation_id"],
                        ctx.written_at,
                        uuid.uuid4().hex,
                        partida_id=view.partida_id,
                        # Del propio view FIRMADO, no de un parametro que
                        # alguna ruta pudiera olvidarse de pasar. `None` si el
                        # view no permite componerlo, que el camino de
                        # reversion lee como «propiedad desconocida».
                        apply_id=apply_id_for_view(view),
                        # PROPIEDAD durable, del mismo view firmado. `apply_id`
                        # dice que INTENTO; esto dice a que apply LOGICO
                        # pertenece la marca, y sobrevive al reloj y al restore.
                        ownership_id=ownership_id_for_view(view),
                    ),
                )
                existing_hash = _field(claimed, "plan_hash")
                existing_operation = _field(claimed, "operation_id")
                existing_partida = _field(claimed, "partida_id")
                created = _field(claimed, "created")
                # Compatibilidad con drivers falsos antiguos sin retorno tipado.
                if created is None and existing_hash is None:
                    created = not cached
                if not created:
                    # QUE HACE INCOMPATIBLE A UNA RECLAMACION REPETIDA
                    # ------------------------------------------------
                    # El esquema congelado deja `operation_id` FUERA de la
                    # clave a proposito, "para que la misma operacion logica
                    # calculada en dos planes distintos produzca la MISMA clave
                    # y el segundo apply sea un no-op". Exigir el mismo
                    # `plan_hash` hacia ese no-op IMPOSIBLE: medido contra
                    # Neo4j real, la segunda ingesta de la misma fuente produce
                    # un plan legitimamente distinto (ya puede proyectar la
                    # relacion) y abortaba con `EXEC_IDEMPOTENCY_CONFLICT`
                    # sobre una `CREATE_ASSERTION` identica -- misma clave,
                    # mismo `operation_id`, mismo `snapshot_id`.
                    #
                    # Lo que la nota del validador quiere impedir NO es eso,
                    # sino que dos PARTIDAS distintas compartan clave y se
                    # fusionen en silencio. `partida_id` es exactamente el
                    # campo que la clave omite, asi que se compara EL, que es
                    # el discriminante real, en lugar de `plan_hash`, que era
                    # un proxy que rechazaba de mas y no cubria de menos.
                    # `plan_hash` sigue viajando en el diagnostico.
                    if (
                        existing_operation != op["operation_id"]
                        or existing_partida != view.partida_id
                    ):
                        raise WriterAbort(
                            codes.EXEC_IDEMPOTENCY_CONFLICT,
                            "idempotency_key ya aplicada por un plan incompatible",
                            {
                                "workspace": view.workspace,
                                "idempotency_key": key,
                                "expected_plan_hash": view.plan_hash_value,
                                "actual_plan_hash": existing_hash,
                                "expected_operation_id": op["operation_id"],
                                "actual_operation_id": existing_operation,
                                "expected_partida_id": view.partida_id,
                                "actual_partida_id": existing_partida,
                            },
                        )
                    outcome.noop_keys.append(key)
                    continue
                # Las entidades que ESTA ejecucion ha creado hasta aqui: es lo
                # unico que puede anclar una arista sin version esperada.
                creadas_aqui = frozenset(
                    a.target_id for a in pending if a.operation_type == "CREATE_ENTITY"
                )
                pending.append(execute_operation(tx, op, view, ctx, creadas_aqui))
            try:
                tx.commit()
            except Exception as exc:
                # RC2-05 (#301). La misma carrera, si el servidor la detecta al
                # confirmar y no al crear: lo que se iba a crear ya existe.
                if _es_restriccion_violada(exc):
                    raise WriterAbort(
                        codes.EXEC_TARGET_ALREADY_EXISTS,
                        "al confirmar, el servidor rechazo crear algo que otro "
                        "apply concurrente acaba de crear",
                        {"concurrente": True},
                    ) from exc
                raise
        except Exception:
            try:
                tx.rollback()
            except Exception:  # pragma: no cover - rollback del rollback
                pass
            raise

    for applied in pending:
        try:
            ctx.applied_keys.record(
                applied.idempotency_key,
                {
                    "workspace": view.workspace,
                    "snapshot_id": view.snapshot_id,
                    "plan_hash": view.plan_hash_value,
                    "operation_id": applied.operation_id,
                    "operation_type": applied.operation_type,
                    "target_id": applied.target_id,
                    "created_id": applied.created_id,
                    "applied_at": ctx.written_at,
                    "operator_id": ctx.operator_id,
                    "authority": "neo4j",
                },
            )
        except Exception:
            # Una caché vacía o atrasada es segura: el reintento consulta Neo4j.
            pass
    outcome.applied = pending
    return outcome


def simulate_plan(view: SignedView, ctx: ExecutionContext) -> ExecutionOutcome:
    """Dry-run: clasifica sin tocar el driver.

    No recibe driver. No puede tocarlo aunque quisiera: no lo tiene.
    """
    outcome = ExecutionOutcome()
    for op in view.mutation_operations:
        key = op["idempotency_key"]
        if ctx.applied_keys.is_applied(key):
            outcome.noop_keys.append(key)
            continue
        payload, _props = _validated_payload(op)
        # El dry-run tambien anuncia la divergencia: quien simula antes de
        # aplicar tiene que poder ver que ESTE plan la trae, sin aplicarlo.
        marks = (
            [
                {
                    "code": codes.LOCAL_DIVERGENCE_PENDING_REVIEW,
                    "local_override_of": payload["local_override_of"],
                    "partida_id": getattr(view, "partida_id", None),
                }
            ]
            if op["operation_type"] == "CREATE_ASSERTION"
            and declares_local_override(payload)
            else []
        )
        outcome.applied.append(
            AppliedOperation(
                operation_id=op["operation_id"],
                operation_type=op["operation_type"],
                idempotency_key=key,
                kind="SIMULATED",
                target_id=op.get("target_entity_id") or op.get("assertion_id"),
                review_marks=marks,
            )
        )
    return outcome


__all__ = [
    "AppliedOperation",
    "ExecutionContext",
    "ExecutionOutcome",
    "execute_operation",
    "execute_plan",
    "simulate_plan",
    "SUPPORTED_TYPES",
]
