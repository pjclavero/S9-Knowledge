# -*- coding: utf-8 -*-
"""EL PLAN QUE EL OPERADOR REVISO, sellado como snapshot inmutable.

EL HUECO QUE ESTE MODULO CIERRA
-------------------------------
Hasta aqui NO EXISTIA un plan aprobado durable. Medido sobre `main`:

  * `Pipeline.write()` aplica INLINE, dentro de la misma corrida;
  * `run.plan` / `run.review_plan` viven en memoria y mueren con el job;
  * `ingest_v3.py` persiste SOLO un resumen curado;
  * `plan.json` lo escribe UNICAMENTE el CLI, y solo con `--out-dir`;
  * `review_export.py` exporta PROPUESTAS, no un plan.

Y `apply_v3(...)` --la unica definicion de «aplicar V3»-- estaba completa con
CERO llamadores desde `viewer/`. Es decir: el operador podia revisar y aprobar,
y no habia ningun artefacto que aplicar.

LA DECISION ARQUITECTONICA QUE ESTE MODULO IMPLEMENTA
-----------------------------------------------------
No se reejecuta el pipeline para obtener el plan en el momento de Apply.
Aunque el pipeline fuese determinista hoy, aplicar un plan RECALCULADO seria
aplicar algo distinto de lo que la persona reviso. El plan se deriva
EXCLUSIVAMENTE de:

  * las PROPUESTAS PERSISTIDAS de la corrida (el almacen de propuestas), y
  * las DECISIONES EFECTIVAS ya persistidas (`human_decisions`, Corte 2).

Este modulo es la funcion pura que hace esa derivacion. No lee el reloj, no
abre ficheros, no toca SQLite y no habla con Neo4j: recibe datos y devuelve un
documento de plan sellado. Quien lo persiste es el visor
(`app.services.v3_review_store`), en la MISMA base que ya es autoridad de las
decisiones, para no reabrir el problema de las dos verdades.

DE DONDE SALE CADA PIEZA -- Y POR QUE NINGUNA SE INVENTA
--------------------------------------------------------
Un `graph-mutation-plan/v3-internal-v1` exige mas de lo que una propuesta
contiene (`snapshot_id`, `source_hash`, `collection_id`, `game_profile`,
`evidence_fragment_ids`...). Nada de eso se fabrica aqui: viaja en el SOBRE del
paquete de propuestas, bloque `plan_context`, que la propia corrida escribe a
partir de su plan de revision (`run.review_plan`). Es el mismo almacen, escrito
por el mismo acto, y por eso no es una segunda autoridad: es el resto del
artefacto que la corrida ya producia y tiraba.

Lo que el operador REVISO manda sobre lo que el motor dedujo en un unico punto,
y esta declarado: la IDENTIDAD de sujeto y objeto sale de `resolution` de la
propuesta --el par de entidades que se le enseno en pantalla-- y no de la
decision del motor, que para una propuesta en REVIEW puede traerlas a `null`
(`ENTITY_RESOLUTION_DEFERRED`) precisamente porque decidio no resolverlas.

QUE SE EMITE, Y BAJO QUE CONDICION OBSERVADA
---------------------------------------------
Este modulo emitia SOLO `CREATE_ASSERTION`. La razon declarada era que
`PROJECT_RELATION` compara `expected_version`/`expected_hash` contra el estado
observado y que ese estado "no esta en lo que el operador reviso". La primera
mitad es cierta; la segunda era una carencia de PLOMERIA, no una imposibilidad:
esos dos valores salen del SNAPSHOT DE LA CORRIDA --`engine/planner.py` los
copia de `context.snapshot.entity(...)`-- que es EXACTAMENTE la misma
procedencia que `snapshot_id` y `source_hash`, ya publicados en el sobre. El
snapshot se construia en `run_source`, se usaba y se tiraba. Ahora se conserva
(`SourceRun.snapshot`) y sus anclas viajan en el sobre, igual que el resto.

Con eso, la regla pasa a ser una PROPIEDAD OBSERVADA por propuesta, no una
renuncia global:

  * se emite `PROJECT_RELATION` cuando cada extremo tiene ancla OBSERVADA en el
    sobre (y ninguno esta `pending_creation`), o cuando el extremo es una
    ENTIDAD NUEVA cuyo alta APROBADA entra en este mismo plan (RC2-05). La
    version y el hash de un extremo que ya existe se COPIAN de su ancla: no se
    rellenan con un valor plausible. Un extremo que crea este plan no tiene
    estado previo: su ancla es el `CREATE_ENTITY` del plan (`expected_state`
    `WOULD_CREATE`, sin version ni hash), que el executor reconfirma sobre el
    plan firmado y que va por delante dentro de la misma transaccion.
  * NO se emite --y se dice, con codigo enumerable de `PROJECTION_CODES`--
    cuando falta ancla, cuando un extremo nuevo no tiene su alta en el plan
    (nadie la aprobo, o el plan la deja fuera) o cuando el hecho es NEGATIVO.
    Aprobar una propuesta de revision NO es aprobar el alta de una entidad, y
    esa frontera la cruza una persona, no este modulo.

La omision de una proyeccion NO es un silencio: viaja en `projections_omitted`
y el apply la cuenta. Lo que NO puede pasar --y es lo que este carril cierra--
es que un apply anuncie exito completo habiendo declarado una arista que no
materializo.

LA IDENTIDAD DEL PLAN NO CAMBIA
-------------------------------
`_plan_id` se compone de workspace, corrida, revision, `snapshot_id` y
decisiones: ninguno de sus insumos cambia por emitir mas operaciones. El
`plan_hash` es un hash de CONTENIDO y por tanto distingue --como debe-- un plan
con proyeccion de uno sin ella; el algoritmo (`contracts.base.seal_plan`) no se
toca. No se altera ningun esquema de identidad durable.

LA PROCEDENCIA VIAJA EN EL SOBRE
--------------------------------
`apply_v3` solo persiste procedencia si se le da el PAQUETE (los documentos de
fuente, episodios y fragmentos). Ese paquete lo produce la corrida y moria con
ella: por la ruta de la UI, aplicar dejaba siempre
`APPLY_PROVENANCE_NOT_PERSISTED` y aserciones citando fragmentos inexistentes.
Ahora el sobre publica ese material --acotado a los fragmentos que las
propuestas exportadas CITAN, no la corrida entera-- y `provenance_from_context`
lo devuelve en la forma que `ProvenanceBundle.from_dict` admite.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence

from .contracts.assertion import FactAssertion
from .contracts.base import (
    CONTRACT_VERSION,
    V3ContractError,
    provider_step,
    seal_plan,
    sha256_hash,
)
from .contracts.mutation_plan import GraphMutationPlan
from .engine.planner import PAYLOAD_FIELDS, assertion_identity

__all__ = [
    "ALTAS_KEY",
    "ALTA_CODES",
    "ANCHORS_KEY",
    "PLAN_CONTEXT_KEY",
    "PROVENANCE_KEY",
    "PROJECTION_CODES",
    "SEAL_CODES",
    "SESION_KEY",
    "VISIBILIDAD_KEY",
    "ReviewPlanError",
    "SealedPlanBuild",
    "ExcludedProposal",
    "OmittedProjection",
    "OmittedAlta",
    "ORIGIN_ELSEWHERE",
    "ORIGIN_THIS_RUN",
    "identidades_previstas",
    "observation_request",
    "plan_context_from_run",
    "provenance_from_context",
    "seal_review_plan",
]

#: Nombre del bloque del SOBRE del paquete de propuestas donde la corrida deja
#: lo que un plan necesita y una propuesta no contiene. Se nombra una sola vez.
PLAN_CONTEXT_KEY = "plan_context"

#: Anclas de estado POR ENTIDAD dentro de `plan_context`. Es lo que
#: `engine/planner.py` copia a `expected_version`/`expected_hash`, con la misma
#: procedencia que `snapshot_id`: el snapshot de la corrida.
ANCHORS_KEY = "entity_anchors"

#: Los DOCUMENTOS de procedencia dentro de `plan_context`: lo que el plan NO
#: lleva dentro y sin lo cual `apply_v3` no puede persistir procedencia.
PROVENANCE_KEY = "provenance"

#: Las ALTAS DE ENTIDAD que la corrida dejo pendientes, dentro de
#: `plan_context`. Es la PREGUNTA, no la respuesta: quien contesta es una
#: persona y su respuesta vive en el almacen de revision, no aqui. Un sobre
#: sin esta clave significa "esta corrida no publico altas", que no es lo
#: mismo que "no hay ninguna": la distincion la sostiene la AUSENCIA de la
#: clave frente a un diccionario vacio.
ALTAS_KEY = "entity_altas"

#: P4. Lo que la corrida DECLARO para todo lo que escriba y que el plan
#: sellado tiene que llevar en el payload de cada operacion, igual que el plan
#: del motor: la SESION DE REVELACION (solo con partida) y la VISIBILIDAD
#: INICIAL que la carpeta de origen asigna a la fuente (docs/89 §3). Mismos
#: nombres que la clave del payload que el writer lee, a proposito.
SESION_KEY = "known_from_session"
VISIBILIDAD_KEY = "visibility"

#: Paso declarado como productor del plan sellado. NO es `engine.plan`: no lo
#: produjo el planificador del motor sobre una corrida, lo produjo la revision
#: humana sobre propuestas ya persistidas. Atribuirselo al motor falsearia la
#: procedencia del documento.
STEP_SEAL = "review.seal"

#: Nombre del productor, para `approved_by.name`. El `provider` es `local` por
#: contrato congelado.
SEALER_NAME = "s9k.review.seal"
SEALER_VERSION = "1"

#: Codigo de razon que se ANADE a la decision para que el documento diga, por
#: enumeracion y no por prosa, que esta operacion existe porque una persona la
#: aprobo. Cumple el patron `reason_code` del contrato congelado.
REASON_HUMAN_APPROVED = "HUMAN_APPROVED"

#: Lo mismo cuando quien aprobo NO es una persona sino la politica de
#: aceptacion automatica (`knowledge_v3.aceptacion`). Decir `HUMAN_APPROVED`
#: de algo que ninguna persona miro falsearia el documento.
REASON_POLICY_APPROVED = "POLICY_AUTO_APPROVED"

#: Eslabon de la cadena de validacion que dice que la politica aprobo.
VALIDATOR_POLICY = "acceptance_policy"

#: Razones CANONICAS de un `ACCEPT` segun el contrato congelado
#: (`contracts/knowledge-v3/v1/validator.py::CANONICAL_REASON_CODES`). El
#: validador rechaza un `ACCEPT` que no lleve una de las dos: sin ella la
#: decision del dosier 11.7 no es reconstruible.
#:
#: Cual de las dos se emite NO es cosmetico. Si el motor habia mandado la
#: reclamacion a revision -- que es el caso normal aqui, porque es justamente lo
#: que el operador revisa -- sus reservas siguen siendo ciertas y viajan en
#: `reason_codes`: entonces la aprobacion es CON ADVERTENCIAS, y decir
#: `LOCAL_APPROVED` a secas ocultaria que se aprobo algo que el motor no daba
#: por bueno. `LOCAL_APPROVED` limpio solo cuando el motor tampoco tenia nada
#: que objetar.
REASON_LOCAL_APPROVED = "LOCAL_APPROVED"
REASON_LOCAL_APPROVED_WITH_WARNINGS = "LOCAL_APPROVED_WITH_WARNINGS"

#: Vida del plan sellado, en segundos. Es el mismo valor que el motor usa para
#: sus planes (`EngineConfig.plan_ttl_seconds`): un plan sellado no es mas
#: eterno que uno del pipeline, y si caduca el writer lo rechaza con su propio
#: codigo en vez de aplicar algo revisado hace una semana.
PLAN_TTL_SECONDS = 86400

#: Motivos ENUMERABLES por los que una propuesta aprobada NO entra en el plan.
#: Son codigos estables: la pantalla los convierte en frases, y ninguna
#: exclusion puede ocurrir en silencio.
SEAL_CODES = {
    "PROPOSAL_WITHOUT_RUN_CONTEXT": (
        "la corrida que produjo esta propuesta no dejo el contexto de plan "
        "(paquete anterior a este corte)"
    ),
    "PROPOSAL_WITHOUT_DECISION": (
        "la corrida no dejo decision de motor para esta propuesta"
    ),
    "PROPOSAL_IDENTITY_UNRESOLVED": (
        "la propuesta no tiene sujeto y objeto resueltos a entidades"
    ),
    "PROPOSAL_PREDICATE_UNKNOWN": (
        "la propuesta no declara un predicado o una direccion aplicables"
    ),
    "PROPOSAL_WITHOUT_EVIDENCE": (
        "la propuesta no cita ningun fragmento de evidencia"
    ),
    "PROPOSAL_NOT_REPRESENTABLE": (
        "la afirmacion derivada no valida contra el contrato congelado"
    ),
}

#: Motivos ENUMERABLES por los que una propuesta INCLUIDA en el plan no trae
#: ademas su arista proyectada. No es lo mismo que `SEAL_CODES`: alli la
#: propuesta queda FUERA del plan; aqui su afirmacion entra y lo que falta es
#: la proyeccion. Confundirlos diria que no se escribio nada cuando si se
#: escribio la afirmacion.
PROJECTION_CODES = {
    # LA CAUSA HABITUAL NO ES UN PAQUETE VIEJO. Las anclas salen del snapshot
    # de la corrida (`review_export.run_entity_anchors`), y una entidad que no
    # estaba en el grafo al ingerir --la primera ingesta de una instalacion, o
    # un alta aprobada en esta misma revision-- no tiene ancla.
    #
    # RC2-05: un extremo cuyo alta APROBADA entra en ESTE plan ya no cae aqui:
    # su ancla es el `CREATE_ENTITY` del propio plan (ver `_proyeccion`). Lo que
    # sigue llegando a este codigo es un extremo ausente del grafo cuyo alta ni
    # siquiera esta declarada por la corrida, o un paquete anterior a este
    # corte. NO se promete remedio: el texto dice lo que pasa y nada mas.
    "PROJECTION_NO_ANCHOR": (
        "la corrida no dejo ancla de estado para algun extremo de este hecho: "
        "no estaba en el grafo cuando se ingirio la fuente y su alta no forma "
        "parte de este plan, o el paquete es anterior a este corte. La "
        "afirmacion entra; su arista no se proyecta"
    ),
    # RC2-05. El extremo es una entidad NUEVA que la corrida declara como alta
    # pendiente, y el alta no entra en el plan (nadie la aprobo, la aprobo
    # alguien de otro ambito, o el plan la deja fuera por su propio motivo de
    # `ALTA_CODES`). Sin la entidad no hay a que colgar la arista: se dice
    # aparte para que quien lee no confunda "falta una aprobacion" con "falta
    # un ancla".
    "PROJECTION_ALTA_NOT_IN_PLAN": (
        "alguno de los extremos es una entidad nueva cuyo alta no entra en este "
        "plan (no esta aprobada o el plan la deja fuera): la afirmacion entra; "
        "su arista no se proyecta sin esa entidad"
    ),
    "PROJECTION_ANCHOR_NOT_OBSERVED": (
        "el estado de los extremos viene de un catalogo declarado en fichero, "
        "no leido del grafo: no hay con que anclar la arista sin presumir una "
        "version que nadie ha observado"
    ),
    "PROJECTION_ENTITY_NOT_IN_GRAPH": (
        "alguno de los dos extremos no existe todavia en el grafo: su alta es "
        "una decision aparte que nadie ha aprobado"
    ),
    "PROJECTION_NEGATED_FACT": (
        "el hecho es negativo: el grafo no aprende una relacion que el texto "
        "niega"
    ),
    # RC2-05 (#301). Al SELLAR se lee el grafo (`observed_entities`) y uno de
    # los extremos YA esta en el conocimiento, pero no lo creo esta ingesta y
    # nadie ha aprobado EN ESTA INGESTA enlazar con el. Aprobar aqui el alta
    # de una entidad nueva no es consentir que la relacion se cuelgue de un
    # nodo que creo otra corrida: esa es una decision aparte, con su propia
    # accion de revision (`enlace_con_entidad_existente`).
    "PROJECTION_EXISTING_NOT_CONFIRMED": (
        "alguno de los extremos ya esta en el conocimiento (no lo creo esta "
        "ingesta) y nadie ha aprobado en esta ingesta enlazar con esa entidad "
        "existente: la afirmacion entra; su arista no se proyecta hasta que se "
        "apruebe ese enlace"
    ),
}


#: Motivos ENUMERABLES por los que un alta APROBADA por una persona no llega a
#: producir un `CREATE_ENTITY` en el plan. Ninguno de los tres es un silencio:
#: los tres significan que alguien aprobo algo y el plan no lo trae.
ALTA_CODES = {
    "ALTA_NOT_DECLARED_IN_RUN": (
        "la corrida no declaro esta alta en su sobre, asi que el plan no sabe "
        "con que tipo ni con que nombre habria que crearla"
    ),
    "ALTA_NOT_REFERENCED": (
        "ninguna de las afirmaciones que entran en el plan menciona esta "
        "entidad: crearla dejaria un nodo suelto que nada sostiene"
    ),
    "ALTA_WITHOUT_TYPE": (
        "el alta no declara tipo de entidad, y el tipo no se inventa: quien "
        "aprueba tiene que declararlo"
    ),
    # RC2-05 (#301). Al sellar se vio que la entidad YA esta en el
    # conocimiento y no la creo esta ingesta: no se crea otra vez (el writer
    # abortaria el plan entero). Enlazar con ella exige aprobarlo aparte.
    "ALTA_ALREADY_IN_GRAPH": (
        "la entidad ya esta en el conocimiento y no la creo esta ingesta: no "
        "se crea otra vez, y enlazar con ella exige aprobarlo aparte"
    ),
}

#: RC2-05 (#301). De donde viene una entidad que el sellado VIO en el grafo.
#: `THIS_RUN`: la escribio un plan de esta misma corrida (un APPLY anterior);
#: `ELSEWHERE`: otra corrida u otro origen (incluido un nodo sin procedencia).
ORIGIN_THIS_RUN = "THIS_RUN"
ORIGIN_ELSEWHERE = "ELSEWHERE"


class OmittedAlta:
    """Un alta APROBADA que no produce `CREATE_ENTITY`. Y por que.

    Mismo patron y misma razon que `ExcludedProposal` y `OmittedProjection`:
    la enumeracion esta CERRADA por construccion, asi que no se puede emitir
    un motivo que la pantalla no sepa traducir. Y no se confunde con las
    otras dos: aqui lo que falta no es una propuesta ni una arista, sino la
    entidad, y decir "se excluyo una propuesta" cuando lo que falta es un
    nodo mandaria a mirar al sitio equivocado.
    """

    __slots__ = ("entity_id", "code")

    def __init__(self, entity_id: str, code: str):
        if code not in ALTA_CODES:
            raise ReviewPlanError(
                "ALTA_CODE_NOT_DECLARED",
                f"motivo de omision no declarado en ALTA_CODES: {code}",
            )
        self.entity_id = entity_id
        self.code = code

    def to_dict(self) -> dict[str, str]:
        return {"entity_id": self.entity_id, "code": self.code}

    def __repr__(self) -> str:  # pragma: no cover - diagnostico
        return f"OmittedAlta({self.entity_id!r}, {self.code!r})"


class OmittedProjection:
    """Una afirmacion que SI entra en el plan y cuya arista NO. Y por que.

    Existe por la misma razon que `ExcludedProposal`: para que la diferencia
    entre "se escribio la afirmacion" y "se escribio ademas la arista" sea una
    frase que el producto pueda decir, y no una ausencia que nadie nota. El
    motivo se valida contra `PROJECTION_CODES` al construirlo, asi que la
    enumeracion esta CERRADA por construccion.
    """

    __slots__ = ("proposal_id", "code")

    def __init__(self, proposal_id: str, code: str):
        if code not in PROJECTION_CODES:
            raise ReviewPlanError(
                "PROJECTION_CODE_NOT_DECLARED",
                f"motivo de omision no declarado en PROJECTION_CODES: {code}",
            )
        self.proposal_id = proposal_id
        self.code = code

    def to_dict(self) -> dict[str, str]:
        return {"proposal_id": self.proposal_id, "code": self.code}

    def __repr__(self) -> str:  # pragma: no cover - diagnostico
        return f"OmittedProjection({self.proposal_id!r}, {self.code!r})"


#: Valor centinela que el exportador de propuestas usa cuando NO sabe algo. No
#: es un identificador: es la declaracion de una ausencia, y tratarlo como id
#: escribiria en el grafo un nodo llamado «not_available».
NOT_AVAILABLE = "not_available"

#: Lo que `direction`/`predicate` valen cuando el motor no pudo determinarlos.
UNKNOWN = "UNKNOWN"


class ReviewPlanError(RuntimeError):
    """No hay plan que sellar. Lleva un codigo estable, nunca una ruta."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class ExcludedProposal:
    """Una propuesta aprobada que NO entra en el plan, y por que.

    Existe para que «se aprobaron 3 y el plan trae 1» sea una frase que el
    producto puede decir, y no una diferencia que nadie nota.

    EL MOTIVO SE VALIDA CONTRA `SEAL_CODES` AL CONSTRUIRLO. Esa tabla estaba
    exportada y sin un solo llamador, es decir, era prosa: nada impedia emitir
    un motivo que no estuviera en ella, y un motivo que la pantalla no sabe
    traducir es una exclusion muda. Ahora la enumeracion esta CERRADA por
    construccion y el fallo es inmediato, no un hueco en la pantalla.
    """

    __slots__ = ("proposal_id", "code")

    def __init__(self, proposal_id: str, code: str):
        if code not in SEAL_CODES:
            raise ReviewPlanError(
                "SEAL_CODE_NOT_DECLARED",
                f"motivo de exclusion no declarado en SEAL_CODES: {code}",
            )
        self.proposal_id = proposal_id
        self.code = code

    def to_dict(self) -> dict[str, str]:
        return {"proposal_id": self.proposal_id, "code": self.code}

    def __repr__(self) -> str:  # pragma: no cover - diagnostico
        return f"ExcludedProposal({self.proposal_id!r}, {self.code!r})"


class SealedPlanBuild:
    """El plan sellado y la cuenta completa de lo que entro y lo que no."""

    __slots__ = (
        "plan_doc", "included_proposal_ids", "excluded", "decision_ids",
        "projections_omitted", "altas_included", "altas_omitted",
        "existing_entities", "observed",
    )

    def __init__(
        self,
        plan_doc: dict[str, Any],
        included_proposal_ids: tuple[str, ...],
        excluded: tuple[ExcludedProposal, ...],
        decision_ids: tuple[str, ...],
        projections_omitted: tuple = (),
        altas_included: tuple = (),
        altas_omitted: tuple = (),
        existing_entities: tuple = (),
        observed: bool = False,
    ):
        #: RC2-05 (#301). Las entidades que el sellado VIO en el grafo y que
        #: la corrida no observo al ingerir: `{entity_id, origin, linked,
        #: version}`. Es lo que la pantalla necesita para decir «ya esta en el
        #: conocimiento» y ofrecer el enlace con la existente.
        self.existing_entities = existing_entities
        #: `True` si el sellado leyo el grafo. `False` = sellado sin
        #: observacion (llamada directa del motor, sin visor): AUSENCIA, no
        #: «no habia nada».
        self.observed = observed
        self.plan_doc = plan_doc
        self.included_proposal_ids = included_proposal_ids
        self.excluded = excluded
        self.decision_ids = decision_ids
        #: Afirmaciones INCLUIDAS cuya arista no se emitio, con su motivo.
        #: Distinto de `excluded`: alli la propuesta no entra en el plan.
        self.projections_omitted = projections_omitted
        #: Los `entity_id` que este plan DA DE ALTA, y los aprobados que no.
        self.altas_included = altas_included
        self.altas_omitted = altas_omitted


# ---------------------------------------------------------------------------
# Lado ESCRITOR: lo que la corrida deja en el sobre del paquete
# ---------------------------------------------------------------------------

#: Campos del plan de la corrida que el plan sellado NO puede deducir de una
#: propuesta y que, por tanto, tienen que viajar. Lista cerrada a proposito:
#: un campo nuevo del plan no se publica solo por aparecer.
CONTEXT_FIELDS = (
    "workspace",
    "source_asset_id",
    "source_hash",
    "snapshot_id",
    "collection_id",
    "game_profile",
    "ontology_version",
    "engine_version",
    "contract_version",
    "partida_id",
)


def plan_context_from_run(
    plan_doc: Optional[Mapping[str, Any]],
    decisions_by_claim: Mapping[str, Mapping[str, Any]],
    documents: Sequence[Mapping[str, Any]],
    *,
    entity_anchors: Optional[Mapping[str, Mapping[str, Any]]] = None,
    entity_altas: Optional[Mapping[str, Mapping[str, Any]]] = None,
    provenance: Optional[Mapping[str, Any]] = None,
    known_from_session: Optional[int] = None,
    visibility: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """El bloque `plan_context` del sobre, o `None` si la corrida no lo tiene.

    P4. `known_from_session` y `visibility` son lo que la corrida DECLARO y que
    no vive en la raiz del plan (el contrato esta congelado: viajan en el
    payload de cada operacion). Se publican en el sobre solo si se declararon,
    para que un sobre sin ellos siga siendo byte a byte el de antes, y el
    sellado los vuelve a poner en cada operacion del plan revisado.

    `plan_doc` es el plan que la corrida SI produjo (`run.review_plan`, o
    `run.plan` si aquel no existe): de ahi salen el `snapshot_id`, el
    `source_hash` y el resto de anclas que la propuesta no lleva dentro.

    `decisions_by_claim` son las decisiones del motor en forma de contrato,
    indexadas por `claim_id`. Se guarda la del claim de cada propuesta, y NO
    solo las de veredicto REVIEW: el paquete tambien exporta `ABSTAIN` y
    `REJECT_INVALID`, y si esas se quedaran sin decision, aprobarlas mas tarde
    no produciria nada y el operador no sabria por que.

    Devuelve `None` --y entonces el sobre no gana ninguna clave-- cuando la
    corrida no dejo plan: sin anclas no hay contexto que publicar, y publicar
    uno a medias seria peor que no publicarlo.
    """
    if not plan_doc:
        return None
    contexto: dict[str, Any] = {}
    for campo in CONTEXT_FIELDS:
        valor = plan_doc.get(campo)
        if valor is not None:
            contexto[campo] = valor
    if not contexto.get("workspace") or not contexto.get("snapshot_id"):
        return None
    por_propuesta: dict[str, Any] = {}
    for documento in documents:
        identificador = documento.get("proposal_id")
        decision = decisions_by_claim.get(str(documento.get("claim_id") or ""))
        if identificador and decision:
            por_propuesta[str(identificador)] = dict(decision)
    contexto["decisions"] = por_propuesta
    # P4. LO DECLARADO POR LA CORRIDA, solo si se declaro. La ausencia de la
    # clave es «no declarado», que no es lo mismo que un valor.
    if known_from_session is not None:
        contexto[SESION_KEY] = known_from_session
    if visibility is not None:
        contexto[VISIBILIDAD_KEY] = visibility
    # LAS ANCLAS Y LOS DOCUMENTOS DE PROCEDENCIA, si la corrida los trae.
    # Se publican por SEPARADO de `decisions` y solo si no estan vacios: un
    # bloque vacio diria "la corrida no tenia entidades" cuando lo que pasa es
    # que no se le paso el material, y esas dos cosas se distinguen.
    if entity_anchors:
        contexto[ANCHORS_KEY] = {
            str(k): dict(v) for k, v in entity_anchors.items() if isinstance(v, Mapping)
        }
    # LAS ALTAS PENDIENTES, si la corrida las declaro. Mismo criterio que las
    # anclas: solo si no esta vacio. Un bloque vacio diria "esta corrida no
    # necesita ningun alta" cuando lo que puede pasar es que nadie se lo
    # preguntara, y esas dos cosas se distinguen por la AUSENCIA de la clave.
    if entity_altas:
        contexto[ALTAS_KEY] = {
            str(k): dict(v) for k, v in entity_altas.items() if isinstance(v, Mapping)
        }
    if provenance and (
        provenance.get("source_asset")
        or provenance.get("episodes")
        or provenance.get("fragments")
    ):
        contexto[PROVENANCE_KEY] = {
            "source_asset": provenance.get("source_asset"),
            "episodes": [dict(e) for e in (provenance.get("episodes") or ())],
            "fragments": [dict(f) for f in (provenance.get("fragments") or ())],
        }
    return contexto


def provenance_from_context(contexto: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """El paquete de procedencia del sobre, en la forma que `apply_v3` admite.

    Devuelve EXACTAMENTE las tres claves que `ProvenanceBundle.from_dict`
    acepta --que rechaza cualquier otra-- o `None` si el sobre no trae
    material. `None` no es "no hay procedencia": es "esta corrida no publico
    ninguna", y quien llama tiene que decirlo, no taparlo.
    """
    if not isinstance(contexto, Mapping):
        return None
    bloque = contexto.get(PROVENANCE_KEY)
    if not isinstance(bloque, Mapping):
        return None
    paquete = {
        "source_asset": bloque.get("source_asset") or None,
        "episodes": [dict(e) for e in (bloque.get("episodes") or ())],
        "fragments": [dict(f) for f in (bloque.get("fragments") or ())],
    }
    if not (paquete["source_asset"] or paquete["episodes"] or paquete["fragments"]):
        return None
    return paquete


# ---------------------------------------------------------------------------
# Lado LECTOR: el sellado
# ---------------------------------------------------------------------------

def _identidad(valor: Any) -> Optional[str]:
    """Un id de entidad utilizable, o `None`. `not_available` NO es un id."""
    texto = str(valor or "").strip()
    if not texto or texto == NOT_AVAILABLE:
        return None
    return texto


def _resuelto(proposal: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """Sujeto y objeto TAL Y COMO SE LE ENSENARON al operador.

    Se lee `resolution` --el bloque que la pantalla pinta como identidad
    resuelta-- y, solo si falta, el par `proposal.subject`/`proposal.object`,
    que es de donde `review_export` lo copia cuando la resolucion existe.
    """
    resolucion = proposal.get("resolution") or {}
    cuerpo = proposal.get("proposal") or {}
    sujeto = _identidad(resolucion.get("subject")) or _identidad(cuerpo.get("subject"))
    objeto = _identidad(resolucion.get("object")) or _identidad(cuerpo.get("object"))
    return sujeto, objeto


def _fragmentos(decision: Mapping[str, Any]) -> list[str]:
    return [str(f) for f in (decision.get("evidence_fragment_ids") or []) if f]


def relation_label_of(cuerpo: Mapping[str, Any], predicate: str) -> Optional[str]:
    """`relation_label` de una relacion GENERICA aprobada, o `None`.

    Solo cuenta con el predicado generico: un predicado especifico ya ES el
    nombre de la relacion y no se le cuelga una segunda etiqueta.
    """
    from .generic_ontology import GENERIC_RELATION  # noqa: PLC0415

    if predicate != GENERIC_RELATION:
        return None
    valor = " ".join(str(cuerpo.get("relation_label") or "").split())[:64]
    return valor or None


def _con_etiqueta(payload: dict[str, Any], etiqueta: Optional[str]) -> dict[str, Any]:
    """El payload, con `relation_label` SOLO si hay etiqueta (forma de siempre si no)."""
    if etiqueta:
        payload["relation_label"] = etiqueta
    return payload


#: Campos de vigencia que el sellado acepta de la propuesta (los resolvio el
#: motor sobre el texto; `review_export._temporal_of`).
_VIGENCIA = ("valid_from", "valid_to", "event_time", "state", "calendar_id")


def _vigencia(proposal: Mapping[str, Any]) -> dict[str, Any]:
    temporal = (proposal.get("proposal") or {}).get("temporal")
    if not isinstance(temporal, Mapping):
        return {}
    return {
        k: str(temporal[k]) for k in _VIGENCIA
        if isinstance(temporal.get(k), str) and temporal.get(k)
    }


def _razones(decision: Mapping[str, Any], por_politica: bool = False) -> list[str]:
    """Los motivos del motor, CONSERVADOS, mas los de la aprobacion.

    No se limpian los `REVIEW_*`: son ciertos --el motor si tuvo esa duda-- y
    borrarlos convertiria el plan en un documento que no permite reconstruir
    por que existio la revision. Lo que se anade es lo que el contrato exige y
    lo que la aprobacion aporta: `HUMAN_APPROVED` si la aprobo una persona,
    `POLICY_AUTO_APPROVED` si la aprobo la politica de aceptacion automatica.
    """
    codigos = {str(c) for c in (decision.get("reason_codes") or []) if c}
    codigos.add(REASON_POLICY_APPROVED if por_politica else REASON_HUMAN_APPROVED)
    if str(decision.get("decision") or "") == "ACCEPT":
        codigos.add(REASON_LOCAL_APPROVED)
    else:
        codigos.add(REASON_LOCAL_APPROVED_WITH_WARNINGS)
    return sorted(codigos)


def _afirmacion(
    contexto: Mapping[str, Any],
    proposal: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    subject: str,
    object_: str,
    predicate: str,
    direction: str,
    now: str,
) -> FactAssertion:
    """La `FactAssertion` de una propuesta aprobada. Valida contra el contrato.

    La traza declara DOS pasos y ninguno miente: el del motor que produjo la
    reclamacion, si la decision lo trae, y el del sellado humano. Atribuir la
    afirmacion entera al motor ocultaria que la escribe una aprobacion.
    """
    negado = bool((proposal.get("proposal") or {}).get("negated", False))
    epistemico = str(decision.get("epistemic_status") or UNKNOWN)
    vigencia = _vigencia(proposal)
    if vigencia:
        # La VIGENCIA que el motor resolvio sobre el texto (desde/hasta/cuando)
        # viaja ahora con la propuesta. Si no cabe en el contrato, la
        # afirmacion se escribe SIN ella --como antes--, nunca se pierde entera.
        try:
            return _afirmacion_con(
                contexto, proposal, decision, subject=subject, object_=object_,
                predicate=predicate, direction=direction, now=now, negado=negado,
                epistemico=epistemico, vigencia=vigencia,
            )
        except (V3ContractError, TypeError, ValueError):
            pass
    return _afirmacion_con(
        contexto, proposal, decision, subject=subject, object_=object_,
        predicate=predicate, direction=direction, now=now, negado=negado,
        epistemico=epistemico, vigencia={},
    )


def _afirmacion_con(
    contexto: Mapping[str, Any],
    proposal: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    subject: str,
    object_: str,
    predicate: str,
    direction: str,
    now: str,
    negado: bool,
    epistemico: str,
    vigencia: Mapping[str, str],
) -> FactAssertion:
    documento = FactAssertion(
        contract_version=str(contexto.get("contract_version") or CONTRACT_VERSION),
        workspace=str(contexto["workspace"]),
        source_asset_id=str(contexto["source_asset_id"]),
        source_hash=dict(contexto["source_hash"]),
        provider_trace=[
            provider_step(
                STEP_SEAL,
                "local",
                SEALER_NAME,
                SEALER_VERSION,
                ["predicate", "direction", "subject_entity_id", "object_entity_id"],
            )
        ],
        produced_by_step=STEP_SEAL,
        assertion_id=assertion_identity(
            workspace=str(contexto["workspace"]),
            collection_id=str(contexto["collection_id"]),
            subject_entity_id=subject,
            object_entity_id=object_,
            predicate=predicate,
            direction=direction,
            negated=negado,
            partida_id=contexto.get("partida_id"),
            relation_label=relation_label_of(proposal.get("proposal") or {}, predicate),
        ),
        subject_entity_id=subject,
        object_entity_id=object_,
        predicate=predicate,
        direction=direction,
        # TEMPORALIDAD: no se inventa. Solo la que el MOTOR resolvio sobre el
        # texto y viaja en la propuesta (`proposal.temporal`); sin ella, `None`.
        # Una fecha plausible aqui seria una vigencia que nadie declaro.
        valid_from=vigencia.get("valid_from"),
        valid_to=vigencia.get("valid_to"),
        recorded_at=now,
        epistemic_status=epistemico,
        confidence=float(decision.get("confidence") or 0.0),
        status="ASSERTED" if epistemico == "ASSERTED" else "PROVISIONAL",
        state=vigencia.get("state") or UNKNOWN,
        event_time=vigencia.get("event_time"),
        negated=negado,
        collection_id=str(contexto["collection_id"]),
        game_profile=str(contexto["game_profile"]),
        engine_version=str(contexto["engine_version"]),
        ontology_version=str(contexto["ontology_version"]),
        evidence_fragment_ids=_fragmentos(decision),
        episode_ids=[str(proposal.get("episode_id") or "")],
        # SUPERSESION: este camino NO la ejerce. Cerrar la vigencia de otra
        # afirmacion es una decision aparte, con su propia operacion y su
        # propio motivo; deducirla de un «aprobar» seria decidir por el
        # operador algo que no se le pregunto.
        supersedes=None,
        superseded_by=None,
        calendar_id=vigencia.get("calendar_id"),
    )
    documento.validate()
    return documento


def _ancla(contexto: Mapping[str, Any], entity_id: str) -> Optional[Mapping[str, Any]]:
    """El ancla de estado de UNA entidad, o `None`. Nunca se fabrica una.

    Sin ancla no se proyecta: rellenar `expected_version` con un valor
    plausible seria presumir una version del grafo en vez de copiarla del
    snapshot, y el writer tiene razon en rechazar eso.
    """
    anclas = contexto.get(ANCHORS_KEY)
    if not isinstance(anclas, Mapping):
        return None
    ancla = anclas.get(entity_id)
    return ancla if isinstance(ancla, Mapping) else None


def _proyeccion(
    contexto: Mapping[str, Any],
    afirmacion: Any,
    decision: Mapping[str, Any],
    documento: Mapping[str, Any],
    altas_del_plan: frozenset[str] = frozenset(),
    bloqueos: Optional[Mapping[str, str]] = None,
    etiqueta: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """La arista de un hecho aprobado, o el CODIGO por el que no la hay.

    `etiqueta`: el `relation_label` de una relacion generica descubierta; la
    arista lo lleva como propiedad para que el grafo y el visor la nombren.

    Mismas reglas que `engine/planner.py`, no unas propias:

    * un hecho NEGADO no proyecta --el grafo no aprende una relacion que el
      texto niega--;
    * un extremo que NO esta en el grafo solo se proyecta si su alta APROBADA
      entra en este mismo plan (`altas_del_plan`, los `CREATE_ENTITY` ya
      decididos por `_altas_aprobadas`). Entonces el ancla no es una version
      del grafo --no existe--: es ese `CREATE_ENTITY`, que el executor
      reconfirma sobre el plan firmado y que va por delante en la misma
      transaccion. La identidad del extremo es la del alta (el `entity_id` que
      la persona aprobo), nunca un nombre parecido.
    * un extremo nuevo cuyo alta NO entra en el plan no se proyecta: emitir la
      arista solo conseguiria que el executor abortase con
      `EXEC_TARGET_MISSING`, es decir, cambiar un efecto que falta por un
      apply entero que revienta.

    La version y el hash de un extremo que YA existe se COPIAN del ancla del
    snapshot. Es la misma procedencia que `snapshot_id`, que este mismo sobre
    ya publicaba.
    """
    if documento.get("negated"):
        return None, "PROJECTION_NEGATED_FACT"
    sujeto = documento["subject_entity_id"]
    objeto = documento["object_entity_id"]
    # RC2-05 (#301). Lo que el SELLADO vio en el grafo y que impide anclar un
    # extremo: un nodo de otro origen sin enlace aprobado aqui. Se dice con su
    # codigo propio.
    for extremo in (sujeto, objeto):
        if bloqueos and extremo in bloqueos:
            return None, bloqueos[extremo]
    sujeto_nuevo = sujeto in altas_del_plan
    objeto_nuevo = objeto in altas_del_plan
    ancla_sujeto = None if sujeto_nuevo else _ancla(contexto, sujeto)
    ancla_objeto = None if objeto_nuevo else _ancla(contexto, objeto)
    existentes = [
        (e, a)
        for e, a, nuevo in (
            (sujeto, ancla_sujeto, sujeto_nuevo),
            (objeto, ancla_objeto, objeto_nuevo),
        )
        if not nuevo
    ]
    if any(a is None for _e, a in existentes):
        declaradas = contexto.get(ALTAS_KEY)
        declaradas = declaradas if isinstance(declaradas, Mapping) else {}
        if any(a is None and e in declaradas for e, a in existentes):
            return None, "PROJECTION_ALTA_NOT_IN_PLAN"
        return None, "PROJECTION_NO_ANCHOR"
    if any(a.get("pending_creation") for _e, a in existentes):
        return None, "PROJECTION_ENTITY_NOT_IN_GRAPH"
    # OBSERVADA, no declarada. Un catalogo en fichero da `version` por defecto
    # y un `state_hash` DERIVADO del propio id (`bridge.entities_from_catalog`),
    # que es plausible y falso: copiarlo a `expected_hash` seria presumir el
    # estado del grafo, y contra un nodo real da `EXEC_HASH_MISMATCH` --es
    # decir, cambiaria "falta una arista" por "el apply entero aborta".
    if not all(a.get("observed") for _e, a in existentes):
        return None, "PROJECTION_ANCHOR_NOT_OBSERVED"
    if sujeto_nuevo:
        # El sujeto lo crea este plan: no hay estado previo que esperar.
        version, state_hash = None, None
    else:
        version = ancla_sujeto.get("version")
        state_hash = ancla_sujeto.get("state_hash")
        if (
            version is None
            or not isinstance(state_hash, Mapping)
            or not state_hash.get("value")
        ):
            return None, "PROJECTION_NO_ANCHOR"
        state_hash = dict(state_hash)
    return (
        {
            "operation_id": f"op:{decision['claim_id']}:project",
            "operation_type": "PROJECT_RELATION",
            "decision_id": decision["decision_id"],
            "target_entity_id": sujeto,
            "assertion_id": afirmacion.assertion_id,
            "payload": _con_etiqueta({
                "predicate": documento["predicate"],
                "direction": documento["direction"],
                "subject_entity_id": sujeto,
                "object_entity_id": objeto,
                "negated": documento["negated"],
            }, etiqueta),
            "evidence_fragment_ids": documento["evidence_fragment_ids"],
            "idempotency_key": "",  # la deriva `seal_plan`
            "expected_state": (
                "WOULD_CREATE" if (sujeto_nuevo or objeto_nuevo) else "WOULD_UPDATE"
            ),
            "expected_version": version,
            "expected_hash": state_hash,
        },
        None,
    )


def _plan_id(
    contexto: Mapping[str, Any],
    job_id: str,
    revision: int,
    decision_ids: Sequence[str],
) -> str:
    """Identidad INTERNA del plan sellado. Nunca se le pide al operador.

    Distingue lo que tiene que distinguir: la corrida, la revision del plan
    dentro de esa corrida, el ancla de estado y el conjunto exacto de
    decisiones humanas que lo componen. Dos sellados del mismo conjunto en la
    misma corrida y con la misma revision son el mismo plan; en cuanto una
    decision cambia, es otro.
    """
    body = {
        "workspace": contexto.get("workspace"),
        "job_id": job_id,
        "revision": revision,
        "snapshot_id": contexto.get("snapshot_id"),
        "decision_ids": sorted(decision_ids),
    }
    if contexto.get("partida_id") is not None:
        body["partida_id"] = contexto["partida_id"]
    return "plan:" + sha256_hash(body)["value"][:32]


def _scope_fields(contexto: Mapping[str, Any]) -> dict[str, Any]:
    """Raiz `partida_id` + bloque `scope`, o nada. Misma regla que el motor.

    `writer/admission.py::_scope_incoherence` exige que los dos concuerden y
    rechaza si no, asi que se construyen juntos o no se construye ninguno.
    """
    partida = contexto.get("partida_id")
    if partida is None:
        return {}
    return {
        "partida_id": partida,
        "scope": {
            "layer": "PARTIDA",
            "game_id": contexto.get("workspace"),
            "partida_id": partida,
        },
    }


def _estampar_lo_declarado(
    contexto: Mapping[str, Any], operaciones: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Sesion de revelacion y visibilidad inicial en el payload de cada operacion.

    Misma regla que el motor: la sesion SOLO con ambito de partida (en capa
    juego el estampado la descartaria, y el motor ya rechaza declararla ahi);
    la visibilidad, siempre que la corrida la declarase. Lo que no se declaro no
    se inventa: sin sesion, un plan de partida sigue abortando en el writer con
    `EXEC_REVELACION_NO_DECLARADA`; sin visibilidad, el writer estampa `secret`.
    """
    extra: dict[str, Any] = {}
    if contexto.get("partida_id") is not None and contexto.get(SESION_KEY) is not None:
        extra[SESION_KEY] = contexto[SESION_KEY]
    if contexto.get(VISIBILIDAD_KEY) is not None:
        extra[VISIBILIDAD_KEY] = contexto[VISIBILIDAD_KEY]
    if not extra:
        return operaciones
    return [
        {**op, "payload": {**(op.get("payload") or {}), **extra}}
        for op in operaciones
    ]


def _expira(now: str) -> str:
    from datetime import datetime, timedelta, timezone

    momento = datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (momento + timedelta(seconds=PLAN_TTL_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _altas_aprobadas(
    contexto: Mapping[str, Any],
    approved_entities: Sequence[Mapping[str, Any]],
    decisiones: Sequence[Mapping[str, Any]],
    en_grafo: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], list[str], list[OmittedAlta]]:
    """Los `CREATE_ENTITY` de las altas APROBADAS. Ni uno mas.

    TRES CONDICIONES, Y LAS TRES SE COMPRUEBAN AQUI, en el servidor:

    1. **APROBADA.** Solo se mira lo que llega en `approved_entities`. Esta
       funcion no lee el sobre buscando altas que emitir: el sobre solo puede
       DECLARAR candidatas, y una candidata no aprobada no produce nada.
    2. **DECLARADA POR ESTA CORRIDA.** Un id que el sobre de esta corrida no
       declara no se crea, aunque venga aprobado. Es lo que hace que un alta
       de OTRO workspace --u otra corrida, o un id inventado-- no se cuele por
       el formulario: el sobre es de la corrida, y la corrida es del
       workspace. Se dice con `ALTA_NOT_DECLARED_IN_RUN`.
    3. **REFERENCIADA POR EL PLAN.** La entidad tiene que ser sujeto u objeto
       de alguna afirmacion que entra. Crear un nodo que ninguna afirmacion
       menciona seria escribir en el grafo algo que nadie reviso. La unica
       referencia que no es una afirmacion es la decision propia de un alta
       que la POLITICA aprobo sin relacion (C8, `_decisiones_de_altas`), con
       la evidencia literal del alta; un alta aprobada por una persona sin
       afirmacion sigue saliendo `ALTA_NOT_REFERENCED`.

    El `decision_id` de cada alta NO se inventa: es el de una decision REAL
    del plan que menciona esa entidad. El validador congelado exige que toda
    operacion tenga su decision asociada, y atarla a una decision que no la
    nombra falsearia la procedencia del nodo.
    """
    declaradas = contexto.get(ALTAS_KEY)
    declaradas = declaradas if isinstance(declaradas, Mapping) else {}
    por_entidad: dict[str, Mapping[str, Any]] = {}
    for decision in decisiones:
        for campo in ("subject_entity_id", "object_entity_id"):
            entity_id = str(decision.get(campo) or "")
            if entity_id:
                por_entidad.setdefault(entity_id, decision)
    ops: list[dict[str, Any]] = []
    incluidas: list[str] = []
    omitidas: list[OmittedAlta] = []
    vistas: set[str] = set()
    for alta in sorted(approved_entities, key=lambda a: str(a.get("entity_id") or "")):
        entity_id = str(alta.get("entity_id") or "")
        if not entity_id or entity_id in vistas:
            # REPETIR UNA APROBACION NO DUPLICA NADA. Dos veces el mismo id
            # producen UN `CREATE_ENTITY`; dos abortarian el apply entero con
            # `EXEC_TARGET_EXISTS`, que es el mismo motivo por el que el motor
            # tiene `_dedupe_altas`.
            continue
        vistas.add(entity_id)
        declarada = declaradas.get(entity_id)
        if not isinstance(declarada, Mapping):
            omitidas.append(OmittedAlta(entity_id, "ALTA_NOT_DECLARED_IN_RUN"))
            continue
        decision = por_entidad.get(entity_id)
        if decision is None:
            omitidas.append(OmittedAlta(entity_id, "ALTA_NOT_REFERENCED"))
            continue
        existente = (en_grafo or {}).get(entity_id)
        if existente is not None:
            # RC2-05 (#301). EL SELLADO LA VIO EN EL GRAFO: un `CREATE_ENTITY`
            # abortaria el apply entero (`EXEC_TARGET_ALREADY_EXISTS`). No se
            # emite. Si la creo esta misma ingesta (un APPLY anterior) o
            # alguien aprobo aqui enlazar con ella, no falta nada: las
            # aristas se anclan en el nodo que hay. Si no, se DICE.
            if not existente.get("consentida"):
                omitidas.append(OmittedAlta(entity_id, "ALTA_ALREADY_IN_GRAPH"))
            continue
        tipo = str(alta.get("entity_type") or declarada.get("entity_type") or "")
        if not tipo:
            omitidas.append(OmittedAlta(entity_id, "ALTA_WITHOUT_TYPE"))
            continue
        payload: dict[str, Any] = {
            "entity_type": tipo,
            "name": str(declarada.get("name") or entity_id),
        }
        alias = sorted({
            str(a) for a in (declarada.get("aliases") or ()) if str(a).strip()
        })
        if alias:
            # La clave se OMITE cuando no hay alias, igual que en
            # `engine/planner._payload_alta`: una lista vacia entraria en el
            # `state_hash` del nodo y haria distintos dos nodos iguales.
            payload["aliases"] = alias
        # TIPO DESCUBIERTO Y ATRIBUTOS (revision 1 del motor). El subtipo es
        # la clase fina que el texto da a la entidad ("Familia", "Religion",
        # o una etiqueta nueva que el nucleo no tenia); los atributos son
        # datos literales del texto ("edad: cuarenta anos"). Mismo criterio
        # que los alias: la clave se OMITE si no hay valor.
        subtipo = declarada.get("entity_subtype")
        if isinstance(subtipo, str) and subtipo.strip():
            payload["entity_subtype"] = subtipo.strip()[:64]
        atributos = [
            str(a) for a in (declarada.get("attributes") or ()) if str(a).strip()
        ]
        if atributos:
            payload["attributes"] = atributos
        ops.append({
            "operation_id": f"op:alta:{entity_id}",
            "operation_type": "CREATE_ENTITY",
            "decision_id": decision["decision_id"],
            "target_entity_id": entity_id,
            "payload": payload,
            "evidence_fragment_ids": list(decision.get("evidence_fragment_ids") or ()),
            "idempotency_key": "",  # la deriva `seal_plan`
            "expected_state": "WOULD_CREATE",
            "expected_version": None,
            "expected_hash": None,
        })
        incluidas.append(entity_id)
    return ops, incluidas, omitidas


#: Motivo de la decision de un alta que entra sin relacion (C8).
REASON_ENTITY_WITHOUT_RELATION = "ENTITY_WITHOUT_RELATION"
#: Predicado de la DECISION de un alta sin relacion. Solo da forma a la
#: decision (el contrato exige predicado, direccion y extremos para ACCEPT, y
#: solo ACCEPT genera escritura): el plan no escribe ninguna afirmacion ni
#: arista con el. Mismo patron que las correcciones (`CORRECCION_EDITAR`):
#: `UNDIRECTED` y la entidad en los dos extremos.
PREDICATE_ENTITY_ALTA = "ALTA_DE_ENTIDAD"


def _decisiones_de_altas(
    contexto: Optional[Mapping[str, Any]],
    sueltas: Sequence[str],
    decisiones: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """C8. Una decision por alta aprobada SIN relacion: la que ata su `CREATE_ENTITY`.

    El validador exige que toda operacion tenga su decision. Para una entidad
    que ninguna afirmacion nombra no se inventa una relacion: es la decision
    del motor sobre la mencion, aprobada por la politica: `ACCEPT` (solo ACCEPT
    genera escritura) con `PREDICATE_ENTITY_ALTA`, la entidad en los dos
    extremos, los motivos `REVIEW_ENTITY` (el extractor pidio revision) y
    `ENTITY_WITHOUT_RELATION`, y la evidencia del alta. Solo para altas que
    la corrida DECLARA con evidencia y que ninguna decision del plan nombra.
    """
    if contexto is None or not sueltas:
        return []
    declaradas = contexto.get(ALTAS_KEY)
    declaradas = declaradas if isinstance(declaradas, Mapping) else {}
    nombradas = {
        str(d.get(campo) or "")
        for d in decisiones for campo in ("subject_entity_id", "object_entity_id")
    }
    # (las sinteticas nombran la entidad en los dos extremos: se filtran por
    # `decision_id` en `seal_review_plan`.)
    salida: list[dict[str, Any]] = []
    for entity_id in sueltas:
        alta = declaradas.get(entity_id)
        if entity_id in nombradas or not isinstance(alta, Mapping):
            continue
        fragmentos = sorted({str(f) for f in (alta.get("evidence_fragment_ids") or ()) if f})
        if not fragmentos:
            continue
        try:
            confianza = min(1.0, max(0.0, float(alta.get("confidence") or 0.0)))
        except (TypeError, ValueError):
            confianza = 0.0
        salida.append({
            "decision_id": f"decision:alta:{entity_id}",
            "claim_id": f"claim:alta:{entity_id}",
            "decision": "ACCEPT",
            "predicate": PREDICATE_ENTITY_ALTA,
            "direction": "UNDIRECTED",
            "subject_entity_id": entity_id,
            "object_entity_id": entity_id,
            "epistemic_status": "ASSERTED",
            "negated": False,
            "confidence": confianza,
            "reason_codes": sorted([
                REASON_ENTITY_WITHOUT_RELATION, REASON_POLICY_APPROVED, "REVIEW_ENTITY",
                REASON_LOCAL_APPROVED_WITH_WARNINGS]),
            "evidence_fragment_ids": fragmentos,
        })
    return salida


def _con_contexto(approved: Sequence[Mapping[str, Any]], job_id: str):
    """Las propuestas, en el MISMO orden que el sellado, con su bloque de corrida."""
    for propuesta in sorted(approved, key=lambda p: str(p.get("proposal_id") or "")):
        bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id)
        if isinstance(bloque, Mapping) and bloque.get("snapshot_id"):
            yield propuesta, bloque


def identidades_previstas(
    approved: Sequence[Mapping[str, Any]], job_id: str
) -> dict[str, tuple[str, str]]:
    """`proposal_id -> (assertion_id, assertion_id de lo contrario)`.

    La identidad con la que el sellado escribiria cada propuesta (la misma
    `assertion_identity`) y la de la misma relacion con el signo cambiado. Con
    ellas, quien aplica puede preguntar al grafo ANTES de sellar si el hecho ya
    esta: el plan es CREATE-only y un hecho repetido lo aborta entero.
    """
    salida: dict[str, tuple[str, str]] = {}
    for propuesta, bloque in _con_contexto(approved, job_id):
        pid = str(propuesta.get("proposal_id") or "")
        decision = (bloque.get("decisions") or {}).get(pid)
        if not isinstance(decision, Mapping):
            continue
        cuerpo = propuesta.get("proposal") or {}
        sujeto, objeto = _resuelto(propuesta)
        predicado = str(cuerpo.get("predicate") or decision.get("predicate") or "")
        negado = bool(cuerpo.get("negated", False))
        salida[pid] = tuple(
            assertion_identity(
                workspace=str(bloque.get("workspace") or ""),
                collection_id=str(bloque.get("collection_id") or ""),
                subject_entity_id=sujeto,
                object_entity_id=objeto,
                predicate=predicado,
                direction=str(cuerpo.get("direction") or decision.get("direction") or ""),
                negated=signo,
                partida_id=bloque.get("partida_id"),
                relation_label=relation_label_of(cuerpo, predicado),
            )
            for signo in (negado, not negado)
        )
    return salida


def observation_request(
    approved: Sequence[Mapping[str, Any]],
    job_id: str,
    approved_entities: Sequence[Mapping[str, Any]] = (),
    run_context: Optional[Mapping[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """QUE tiene que leer quien sella del grafo, y en que ambito. Nada mas.

    RC2-05 (#301). El sellado necesita saber, antes de decidir entre
    `CREATE_ENTITY` y anclar en lo que ya hay, si las ALTAS APROBADAS y los
    EXTREMOS de las relaciones ya estan en el grafo. Esta funcion no lee nada
    (el modulo sigue siendo puro): devuelve la pregunta --los `entity_id`, el
    workspace y la partida del contexto de la corrida, con la MISMA regla que
    `seal_review_plan` usa para elegir el contexto-- y el visor la contesta
    con UNA lectura de solo lectura.

    `None` cuando ninguna propuesta trae contexto de esta corrida: entonces no
    hay plan que sellar y no hay nada que preguntar.
    """
    contexto = None
    ids: set[str] = set()
    for propuesta, bloque in _con_contexto(approved, job_id):
        if contexto is None:
            contexto = bloque
        for extremo in _resuelto(propuesta):
            if extremo:
                ids.add(extremo)
    if contexto is None and isinstance(run_context, Mapping) and run_context.get("snapshot_id"):
        # C8: un plan solo de entidades sin relacion no tiene propuesta aprobada
        # que aporte el contexto; lo aporta la corrida (`seal_review_plan`).
        contexto = run_context
    if contexto is None:
        return None
    for alta in approved_entities:
        entity_id = _identidad(alta.get("entity_id"))
        if entity_id:
            ids.add(entity_id)
    return {
        "workspace": str(contexto.get("workspace") or ""),
        "partida_id": contexto.get("partida_id"),
        "entity_ids": sorted(ids),
    }


def _hash_observado(valor: Any) -> Optional[dict[str, str]]:
    """El `state_hash` de un nodo en la forma del contrato, o `None`.

    El writer lo persiste como hexadecimal pelado; el plan lo exige como
    `{algorithm, value}`. Un nodo sin hash (sembrado por fuera del producto)
    sale `None`, y `_proyeccion` lo dice como falta de ancla: no se inventa.
    """
    if isinstance(valor, str) and valor:
        return {"algorithm": "sha256", "value": valor}
    if isinstance(valor, Mapping) and valor.get("value"):
        return {"algorithm": str(valor.get("algorithm") or "sha256"),
                "value": str(valor["value"])}
    return None


def _observacion_al_sellar(
    contexto: Mapping[str, Any],
    observacion: Mapping[str, Mapping[str, Any]],
    propias: frozenset,
    enlazadas: frozenset,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, str], tuple]:
    """Lo que el grafo dice AL SELLAR, traducido a anclas, bloqueos y altas.

    RC2-05 (#301). Devuelve `(contexto_efectivo, en_grafo, bloqueos,
    existentes)`:

    * Lo que la corrida OBSERVO al ingerir (ancla `observed`, no pendiente) NO
      se toca: su `expected_version`/`expected_hash` siguen siendo los de la
      ingesta, igual que en `main`. Si el nodo cambio entre la ingesta y el
      APPLY, el writer lo detecta (`EXEC_VERSION_MISMATCH`/`EXEC_HASH_MISMATCH`)
      y el plan no se aplica: un hecho extraido contra la version 7 no se
      aplica contra la 9 sin que nadie lo revise. Refrescarlas seria un cambio
      de contrato que nadie ha aprobado.
    * Lo que la corrida NO observo y el sellado SI ve (un alta que ya existe,
      o un extremo nuevo para la corrida) se clasifica por su ORIGEN:
        - `THIS_RUN` --lo escribio un plan de esta misma corrida, por su
          `written_by_plan_hash`--: se ancla en el nodo; es el caso «tras
          aplicar, anadir relaciones nuevas sobre lo que creo esta ingesta»;
        - `ELSEWHERE` con enlace APROBADO en esta corrida: se ancla igual;
        - `ELSEWHERE` sin enlace aprobado: NO se ancla
          (`PROJECTION_EXISTING_NOT_CONFIRMED`). DECISION CONSERVADORA,
          declarada en docs/92: aprobar aqui el alta de una entidad nueva no
          es consentir que la relacion se cuelgue de un nodo que creo otra
          corrida.
    * Las anclas que la corrida dejo sin observar o pendientes NO se tocan: su
      codigo lo sigue diciendo `_proyeccion`, igual que antes.

    `en_grafo` es lo que `_altas_aprobadas` necesita para no emitir un
    `CREATE_ENTITY` de algo que ya existe; `existentes`, lo que la pantalla
    necesita para decirlo y ofrecer el enlace.
    """
    crudas = contexto.get(ANCHORS_KEY)
    anclas = {
        str(k): dict(v) for k, v in (crudas.items() if isinstance(crudas, Mapping) else ())
        if isinstance(v, Mapping)
    }
    bloqueos: dict[str, str] = {}
    en_grafo: dict[str, dict[str, Any]] = {}
    existentes: list[dict[str, Any]] = []
    # SOLO se anclan en lo leido al sellar las entidades que la corrida NO
    # tenia ancladas: las que creo esta misma corrida (N1) y las que el
    # operador enlazo expresamente. Un ancla de la ingesta conserva su version.
    for entity_id in sorted(observacion):
        if entity_id in anclas and not anclas[entity_id].get("pending_creation"):
            continue
        vista = observacion[entity_id]
        escrito_por = str(vista.get("written_by_plan_hash") or "")
        origen = ORIGIN_THIS_RUN if escrito_por and escrito_por in propias else ORIGIN_ELSEWHERE
        enlazada = entity_id in enlazadas
        consentida = origen == ORIGIN_THIS_RUN or enlazada
        en_grafo[entity_id] = {"origen": origen, "consentida": consentida}
        existentes.append({
            "entity_id": entity_id,
            "origin": origen,
            "linked": enlazada,
            "version": vista.get("version"),
        })
        if consentida:
            anclas[entity_id] = {
                "version": vista.get("version"),
                "state_hash": _hash_observado(vista.get("state_hash")),
                "pending_creation": False,
                "observed": True,
            }
        else:
            bloqueos[entity_id] = "PROJECTION_EXISTING_NOT_CONFIRMED"
    efectivo = dict(contexto)
    efectivo[ANCHORS_KEY] = anclas
    return efectivo, en_grafo, bloqueos, tuple(existentes)


def seal_review_plan(
    *,
    workspace: str,
    job_id: str,
    revision: int,
    approved: Sequence[Mapping[str, Any]],
    decision_ids: Mapping[str, str],
    now: str,
    approved_entities: Sequence[Mapping[str, Any]] = (),
    observed_entities: Optional[Mapping[str, Mapping[str, Any]]] = None,
    own_plan_hashes: Iterable[str] = (),
    linked_entities: Iterable[str] = (),
    policy_approved: Iterable[str] = (),
    standalone_entities: Iterable[str] = (),
    run_context: Optional[Mapping[str, Any]] = None,
) -> SealedPlanBuild:
    """Sella el plan de UNA corrida desde sus propuestas APROBADAS.

    `policy_approved` son los `proposal_id` cuya aprobacion activa NO es de una
    persona sino de la politica de aceptacion automatica. Su decision lleva
    `POLICY_AUTO_APPROVED` en vez de `HUMAN_APPROVED`, y la cadena de
    validacion del plan lo dice con su propio eslabon (`acceptance_policy`).
    Vacio --el valor por omision-- es el plan de siempre, byte a byte.

    `approved` son las propuestas ya cargadas del almacen (el formato que
    devuelve `load_proposals`, con su `plan_context_by_run` puesto por el
    cargador) cuya decision humana ACTIVA es `APPROVE`. `decision_ids` ata cada
    `proposal_id` al `decision_id` de esa decision: es lo que hace que el plan
    quede ligado a UN conjunto concreto de decisiones y no a «las que hubiera».

    `approved_entities` son las ALTAS DE ENTIDAD que una persona aprobo, una a
    una y por su id, en la autoridad de revision. Es la SEGUNDA decision, y es
    la unica cosa que enciende un `CREATE_ENTITY` en este plan: sin ella se
    emiten exactamente cero, por muchas propuestas aprobadas que haya. La
    frontera que la cabecera de este modulo declara --aprobar una propuesta NO
    es aprobar un alta-- no se relaja: se le da su propio canal.

    Cada elemento es `{"entity_id": ..., "entity_type": ... opcional}`. El tipo
    declarado por quien aprueba MANDA sobre el que la corrida dedujo, porque en
    un grafo nuevo el resolutor no tiene contra que inferirlo y sale `None`;
    sin ninguno de los dos no se crea nada y se DICE (`ALTA_WITHOUT_TYPE`).

    `now` se INYECTA. Este modulo no lee el reloj: si lo leyera, sellar dos
    veces el mismo conjunto daria dos planes distintos y nada seria
    comparable.

    RC2-05 (#301). `observed_entities` es lo que quien sella LEYO del grafo
    para las entidades de `observation_request` (`{entity_id: {version,
    state_hash, written_by_plan_hash}}`, solo las visibles en el ambito del
    plan). `own_plan_hashes` son los `plan_hash` de los planes de ESTA
    corrida y `linked_entities` los enlaces con entidad existente que una
    persona aprobo en esta corrida. Con observacion: un alta que ya existe no
    produce `CREATE_ENTITY`, y la arista se ancla en el nodo cuando lo creo
    esta corrida o hay enlace aprobado (ver `_observacion_al_sellar`). `None`
    --el valor por omision-- es «no se observo», y el plan sale exactamente
    como antes de este corte. El `snapshot_id` NO cambia: entra en la
    `idempotency_key` de cada operacion, y moverlo haria que el resellado de
    una corrida ya aplicada volviera a crear lo que ya creo.

    Levanta `ReviewPlanError` cuando no hay nada aplicable. No devuelve un plan
    vacio: un plan con cero operaciones es un plan que el writer admitiria y
    que no escribiria nada, es decir, un exito que no hace nada.

    C8 (`aceptacion`). `standalone_entities` son altas que la POLITICA aprobo
    sin relacion: entidades que el texto ancla y que ninguna afirmacion del
    plan nombra. Cada una entra con su propia decision (`_decisiones_de_altas`,
    `ACCEPT` con `PREDICATE_ENTITY_ALTA`, aprobada por la politica, con la evidencia del
    alta) y su `CREATE_ENTITY`. `run_context` es el bloque de la corrida, para
    cuando no hay ninguna propuesta aprobada que lo aporte. Vacios --el valor
    por omision-- es el plan de siempre.
    """
    sueltas = sorted({str(e) for e in standalone_entities if e})
    if not approved and not (sueltas and isinstance(run_context, Mapping)):
        raise ReviewPlanError("NO_APPROVED_PROPOSALS", "no hay propuestas aprobadas")
    por_politica = frozenset(str(p) for p in policy_approved if p)
    hubo_politica = False
    hubo_persona = False

    contexto: Optional[dict[str, Any]] = None
    incluidas: list[str] = []
    excluidas: list[ExcludedProposal] = []
    operaciones: list[dict[str, Any]] = []
    omitidas: list[OmittedProjection] = []
    decisiones: list[dict[str, Any]] = []
    usadas: list[str] = []
    pendientes: list[tuple[str, Any, Mapping[str, Any], dict[str, Any], Optional[str]]] = []

    for propuesta in sorted(approved, key=lambda p: str(p.get("proposal_id") or "")):
        identificador = str(propuesta.get("proposal_id") or "")
        por_corrida = propuesta.get("plan_context_by_run") or {}
        bloque = por_corrida.get(job_id)
        if not isinstance(bloque, Mapping) or not bloque.get("snapshot_id"):
            excluidas.append(ExcludedProposal(identificador, "PROPOSAL_WITHOUT_RUN_CONTEXT"))
            continue
        if contexto is None:
            contexto = {k: v for k, v in bloque.items() if k != "decisions"}
        decision = (bloque.get("decisions") or {}).get(identificador)
        if not isinstance(decision, Mapping):
            excluidas.append(ExcludedProposal(identificador, "PROPOSAL_WITHOUT_DECISION"))
            continue
        sujeto, objeto = _resuelto(propuesta)
        if not sujeto or not objeto:
            excluidas.append(ExcludedProposal(identificador, "PROPOSAL_IDENTITY_UNRESOLVED"))
            continue
        cuerpo = propuesta.get("proposal") or {}
        predicado = str(cuerpo.get("predicate") or decision.get("predicate") or "")
        direccion = str(cuerpo.get("direction") or decision.get("direction") or "")
        if not predicado or predicado == UNKNOWN or not direccion or direccion == UNKNOWN:
            excluidas.append(ExcludedProposal(identificador, "PROPOSAL_PREDICATE_UNKNOWN"))
            continue
        if not _fragmentos(decision):
            excluidas.append(ExcludedProposal(identificador, "PROPOSAL_WITHOUT_EVIDENCE"))
            continue
        try:
            afirmacion = _afirmacion(
                contexto, propuesta, decision,
                subject=sujeto, object_=objeto,
                predicate=predicado, direction=direccion, now=now,
            )
        except (V3ContractError, KeyError, TypeError, ValueError):
            excluidas.append(ExcludedProposal(identificador, "PROPOSAL_NOT_REPRESENTABLE"))
            continue

        documento = afirmacion.to_dict()
        # LA DECISION QUE VIAJA EN EL PLAN ES LA HUMANA, no la del motor. Se
        # parte de la del motor para no perder su traza (`claim_id`, motivos,
        # confianza) y se sobreescribe lo que la persona resolvio: veredicto
        # ACCEPT, e identidad y predicado TAL Y COMO SE LE ENSENARON.
        decisiones.append({
            "decision_id": decision["decision_id"],
            "claim_id": decision["claim_id"],
            "decision": "ACCEPT",
            "predicate": predicado,
            "direction": direccion,
            "subject_entity_id": sujeto,
            "object_entity_id": objeto,
            "epistemic_status": documento["epistemic_status"],
            "negated": documento["negated"],
            "confidence": documento["confidence"],
            "reason_codes": _razones(decision, identificador in por_politica),
            "evidence_fragment_ids": documento["evidence_fragment_ids"],
        })
        if identificador in por_politica:
            hubo_politica = True
        else:
            hubo_persona = True
        etiqueta = relation_label_of(cuerpo, predicado)
        operaciones.append({
            "operation_id": f"op:{decision['claim_id']}:assert",
            "operation_type": "CREATE_ASSERTION",
            "decision_id": decision["decision_id"],
            "target_entity_id": None,
            "assertion_id": afirmacion.assertion_id,
            "payload": _con_etiqueta(
                {k: documento[k] for k in PAYLOAD_FIELDS if k in documento}, etiqueta),
            "evidence_fragment_ids": documento["evidence_fragment_ids"],
            "idempotency_key": "",  # la deriva `seal_plan`
            "expected_state": "WOULD_CREATE",
            "expected_version": None,
            "expected_hash": None,
        })
        # LA PROYECCION SE DECIDE MAS ABAJO, cuando ya se sabe que altas
        # entran en el plan: un extremo nuevo se ancla en SU alta (RC2-05).
        pendientes.append((identificador, afirmacion, decision, documento, etiqueta))
        incluidas.append(identificador)
        usadas.append(decision_ids.get(identificador, ""))

    if (contexto is None and sueltas and isinstance(run_context, Mapping)
            and run_context.get("snapshot_id")):
        contexto = {k: v for k, v in run_context.items() if k != "decisions"}
    sinteticas = _decisiones_de_altas(contexto, sueltas, decisiones)
    if contexto is None or not (operaciones or sinteticas):
        raise ReviewPlanError(
            "NO_APPLICABLE_PROPOSALS",
            "ninguna propuesta aprobada produce una operacion aplicable",
        )

    # LAS ALTAS DE ENTIDAD APROBADAS, y SOLO esas. Se emiten al final, cuando
    # ya se sabe que afirmaciones entran: un alta cuya entidad no menciona
    # ninguna afirmacion del plan crearia un nodo suelto.
    # RC2-05 (#301). LO QUE EL SELLADO VIO EN EL GRAFO, si lo miro.
    observado = observed_entities is not None
    if observado:
        contexto_proyeccion, en_grafo, bloqueos, existentes = _observacion_al_sellar(
            contexto,
            {str(k): v for k, v in (observed_entities or {}).items()
             if isinstance(v, Mapping)},
            frozenset(str(h) for h in own_plan_hashes if h),
            frozenset(str(e) for e in linked_entities if e),
        )
    else:
        contexto_proyeccion, en_grafo, bloqueos, existentes = contexto, None, None, ()

    decisiones.extend(sinteticas)
    altas_ops, altas_incluidas, altas_omitidas = _altas_aprobadas(
        contexto, approved_entities, decisiones, en_grafo,
    )
    operaciones.extend(altas_ops)
    if sinteticas:
        # La decision de un alta sin relacion que no entra (ya estaba en el
        # grafo, sin tipo...) no viaja: una decision sin operacion no es nada.
        creadas = frozenset(altas_incluidas)
        decisiones = [d for d in decisiones
                      if d not in sinteticas or d["subject_entity_id"] in creadas]
        hubo_politica = hubo_politica or any(
            d["subject_entity_id"] in creadas for d in sinteticas)
    if not operaciones:
        raise ReviewPlanError(
            "NO_APPLICABLE_PROPOSALS",
            "ninguna propuesta ni alta aprobada produce una operacion aplicable",
        )

    # LA PROYECCION, si hay con que anclarla. Reutiliza el tipo de operacion
    # que el writer YA sabe ejecutar: aqui no hay proyector nuevo ni segundo
    # grafo, solo una operacion mas en el mismo plan. Un extremo que no esta en
    # el grafo se ancla en el `CREATE_ENTITY` de ESTE plan (RC2-05): solo los
    # de `altas_incluidas`, es decir, los aprobados por una persona, declarados
    # por esta corrida y referenciados por una afirmacion que entra.
    en_plan = frozenset(altas_incluidas)
    ancladas_en_plan = False
    for identificador, afirmacion, decision, documento, etiqueta in pendientes:
        proyeccion, motivo = _proyeccion(
            contexto_proyeccion, afirmacion, decision, documento, en_plan, bloqueos,
            etiqueta=etiqueta,
        )
        if proyeccion is not None:
            operaciones.append(proyeccion)
            ancladas_en_plan = ancladas_en_plan or (
                proyeccion["expected_state"] == "WOULD_CREATE"
            )
        else:
            omitidas.append(OmittedProjection(identificador, motivo or ""))

    # Orden total antes de sellar. Sin el, el orden en que el almacen devuelva
    # las propuestas cambiaria el `plan_hash` de un plan identico.
    operaciones.sort(key=lambda op: op["operation_id"])
    if ancladas_en_plan:
        # El executor aplica en el orden del plan, en UNA transaccion: el alta
        # tiene que ir por delante de la arista que la usa. Con ids de claim
        # normales ("claim:...") el orden por `operation_id` ya lo cumple, pero
        # eso es una coincidencia de nombres y no una garantia, asi que se
        # impone. SOLO cuando hay una arista anclada en el plan: los planes que
        # no la tienen conservan su orden --y su `plan_hash`-- tal cual.
        operaciones = (
            [o for o in operaciones if o["operation_type"] == "CREATE_ENTITY"]
            + [o for o in operaciones if o["operation_type"] != "CREATE_ENTITY"]
        )
    # P4. LO QUE LA CORRIDA DECLARO, EN CADA OPERACION, como hace el plan del
    # motor (`engine/planner.py::_stampar_revelacion`/`_stampar_visibilidad`).
    # Va ANTES de sellar: la `idempotency_key` se deriva del payload, y la
    # misma afirmacion con otra sesion o con otra visibilidad es otra
    # declaracion. Sin declaracion en el sobre no se toca nada y el plan sale
    # como antes.
    operaciones = _estampar_lo_declarado(contexto, operaciones)
    decisiones.sort(key=lambda d: d["decision_id"])

    cuerpo = {
        "contract_id": GraphMutationPlan.CONTRACT_ID,
        "contract_version": str(contexto.get("contract_version") or CONTRACT_VERSION),
        "workspace": str(contexto["workspace"]),
        "source_asset_id": str(contexto["source_asset_id"]),
        "source_hash": dict(contexto["source_hash"]),
        "provider_trace": [
            provider_step(
                STEP_SEAL, "local", SEALER_NAME, SEALER_VERSION,
                ["decisions", "mutation_operations"],
            )
        ],
        "produced_by_step": STEP_SEAL,
        "plan_id": _plan_id(contexto, job_id, revision, [d["decision_id"] for d in decisiones]),
        "plan_hash": sha256_hash("placeholder"),
        "snapshot_id": str(contexto["snapshot_id"]),
        "engine_version": str(contexto["engine_version"]),
        "ontology_version": str(contexto["ontology_version"]),
        "game_profile": str(contexto["game_profile"]),
        "collection_id": str(contexto["collection_id"]),
        "created_at": now,
        **_scope_fields(contexto),
        "expires_at": _expira(now),
        "decisions": decisiones,
        "mutation_operations": operaciones,
        "local_approval": {
            "approved": True,
            "decision_hash": sha256_hash("placeholder"),
            # LA CADENA DICE SOLO LO QUE SE COMPROBO. No se copia la del motor:
            # aquella valido un plan con OTRAS operaciones, y arrastrarla aqui
            # seria firmar como verificado algo que nadie verifico en este
            # documento. `structural` es cierto porque `GraphMutationPlan.
            # from_dict` valida abajo contra el schema congelado, y
            # `human_review` es cierto porque hay decisiones `APPROVE`
            # persistidas que lo sostienen.
            # Con decisiones de la POLITICA, la cadena lo dice con su propio
            # eslabon, y `human_review` solo aparece si de verdad hay alguna
            # decision de una persona en el plan. Sin politica, la cadena es la
            # de siempre.
            "validator_chain": [
                {"validator": "structural", "version": CONTRACT_VERSION, "result": "PASS"},
                *(
                    [{"validator": "human_review", "version": SEALER_VERSION,
                      "result": "PASS"}]
                    if hubo_persona or not hubo_politica else []
                ),
                *(
                    [{"validator": VALIDATOR_POLICY, "version": SEALER_VERSION,
                      "result": "PASS", "reason_codes": [REASON_POLICY_APPROVED]}]
                    if hubo_politica else []
                ),
            ],
            "created_at": now,
            "approved_by": {
                "provider": "local",
                "name": SEALER_NAME,
                "version": SEALER_VERSION,
            },
        },
    }
    sellado = seal_plan(cuerpo)
    # VALIDACION, NO CONFIANZA: si el documento no valida, no se persiste nada
    # y no se ofrece ningun Apply. Un plan que el writer va a rechazar es mejor
    # descubrirlo aqui que delante del operador.
    GraphMutationPlan.from_dict(sellado)
    return SealedPlanBuild(
        plan_doc=sellado,
        included_proposal_ids=tuple(incluidas),
        excluded=tuple(excluidas),
        decision_ids=tuple(sorted({d for d in usadas if d})),
        projections_omitted=tuple(omitidas),
        altas_included=tuple(altas_incluidas),
        altas_omitted=tuple(altas_omitidas),
        existing_entities=existentes,
        observed=observado,
    )
