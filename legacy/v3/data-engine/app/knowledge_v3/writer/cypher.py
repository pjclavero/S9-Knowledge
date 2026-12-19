# -*- coding: utf-8 -*-
"""Construccion de consultas y guardia contra escrituras destructivas.

Reglas, heredadas de `review/ingest_approved.py` porque alli ya demostraron
servir:

* **CREATE-only** para lo nuevo. Nunca `MERGE`: un MERGE ciego crea o pisa segun
  el estado del grafo, y esa ambiguedad es justo la que un plan sellado viene a
  eliminar.
* **Nunca `SET n = $props` ni `SET n += $props`.** Las creaciones llevan las
  propiedades en el propio patron `CREATE (n:Label $props)`, de modo que no hay
  ni una asignacion masiva en todo el modulo.
* **Cierre de vigencia, no borrado.** Lo que deja de valer se marca; no
  desaparece. No hay un solo `DELETE`, `DETACH` ni `REMOVE`.
* **Etiquetas y tipos de relacion validados contra una expresion estricta.** Son
  lo unico que Cypher no admite parametrizado; todo lo demas viaja como
  parametro y no puede inyectar nada.

`assert_safe()` vuelve a leer la consulta ya construida y la bloquea si contiene
una construccion destructiva. Es redundante a proposito: es la red que atrapa al
proximo que anada un builder con prisa.
"""
from __future__ import annotations

import re

from knowledge_v3.writer.visibility import SIN_DECLARAR
from knowledge_v3.writer.visibility import stamp as stamp_visibility
from dataclasses import dataclass, field
from typing import Any

from ..ledger.supersession import LIVE_STATUSES as _LEDGER_LIVE_STATUSES
from . import codes
from .errors import WriterAbort
from .state import state_hash_value

#: Estados que una lectura "visible" puede devolver. Es el MISMO catalogo del
#: ledger (`ledger.supersession.LIVE_STATUSES`), no una copia a mano: quien
#: cambie alli la definicion de "sigue contando como conocimiento" cambia
#: tambien lo que este modulo muestra. `CONTRADICTED` entra (una contradiccion
#: marca, no destruye); `SUPERSEDED` y `RETRACTED` quedan fuera.
LIVE_STATUS_VALUES: tuple[str, ...] = tuple(
    sorted(getattr(s, "value", s) for s in _LEDGER_LIVE_STATUSES)
)

#: Etiqueta base de toda entidad escrita por el writer V3. Es la SUPERFICIE DE
#: ESCRITURA: todo el Cypher interno del writer (`_scoped_match`, `create_relation`,
#: `rollback.py`, los indices de `partida_id`) casa por ella y sigue casando.
LABEL_ENTITY = "V3Entity"
#: SUPERFICIE PUBLICA. La etiqueta que RESUELVE LA URL durable, y por tanto la
#: que el consumidor lee.
#:
#: NO SE ELIGE AQUI: se DERIVA de dos declaraciones que ya estaban en el arbol.
#:
#: 1. `schema.py` (`ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER`) instala la
#:    unicidad de `(workspace, entity_id)` --la identidad de producto-- sobre
#:    `:Entity`, y dice literalmente por que: «la restriccion tiene que caer
#:    sobre la etiqueta que RESUELVE LA URL, y el visor lee `(n:Entity)` en
#:    todo su Cypher. Una restriccion sobre `:V3Entity` seria correcta y no
#:    protegeria ni una sola URL durable». Esa restriccion es ademas
#:    OBLIGATORIA (`REQUIRED_CONSTRAINT_NAMES`) para que `--apply` arranque.
#: 2. Los otros dos productores de esa superficie (`ingest_rpg.py`,
#:    `review/ingest_approved.py`) escriben `:Entity` con el vocabulario que el
#:    proveedor consume.
#:
#: Hasta hoy el writer V3 no producia ni la etiqueta ni el vocabulario, de modo
#: que la restriccion obligatoria protegia CERO nodos y el visor leia una
#: superficie que el producto ya no alimentaba. No es un fallo del proveedor
#: (lee la etiqueta que el contrato le manda leer) ni del writer (escribe la
#: etiqueta que sus propias consultas necesitan): faltaba el punto de union.
#:
#: LAS DOS COEXISTEN, y esa es la razon contractual explicita: `schema.py`
#: declara y EXIGE una barrera de identidad durable sobre CADA UNA, nombrando
#: el papel de cada cual --`:Entity` la publica, `:V3Entity` «la superficie que
#: el writer si crea», gemela «para el dia que el visor la lea»--.
#:
#: LO QUE ESTO NO ES: no es una ACL, ni una relajacion. La autorizacion del
#: visor se decide por PROPIEDADES (`scope`, `visibility`, `known_by`,
#: `partida_id`, `workspace`), que este writer estampa via `stamp_visibility` y
#: que la etiqueta no toca. Un nodo secreto sigue siendo secreto con las dos
#: etiquetas puestas.
LABEL_ENTITY_PUBLICA = "Entity"
#: Etiqueta base de toda asercion escrita por el writer V3.
LABEL_ASSERTION = "V3Assertion"
#: Autoridad transaccional de idempotencia; no representa conocimiento.
LABEL_APPLIED_OPERATION = "V3AppliedOperation"

#: Etiquetas y tipos de relacion admisibles (lo unico interpolado en el texto).
#: `\Z` y no `$`: en Python `$` casa tambien antes de un `\n` final, de modo que
#: `"Character\n"` pasaria una validacion que aqui es la ultima defensa contra
#: la interpolacion. Con `\Z` no hay final que valga.
_SAFE_TOKEN = re.compile(r"^[A-Z][A-Za-z0-9_]{0,63}\Z")
#: Nombres de propiedad admisibles.
_SAFE_PROP = re.compile(r"^[a-z][a-z0-9_]{0,63}\Z")

#: Propiedades que una operacion de cierre de vigencia puede tocar. Nada mas.
#: Cualquier otra cosa seria una edicion encubierta del contenido ya escrito.
ALLOWED_UPDATE_PROPS = frozenset(
    {
        "status",
        "valid_to",
        "valid_from",
        "superseded_by",
        "reason_code",
        "updated_at",
        "version",
        "state_hash",
    }
)

#: Carril E (correccion desde la web). EDICION MINIMA de una entidad ya
#: aplicada: nombre, tipo y alias. NO entran en `ALLOWED_UPDATE_PROPS` --un
#: cierre de vigencia sigue sin poder tocarlas-- sino en una lista APARTE que
#: el executor solo admite en un `UPDATE_ENTITY` cuyo motivo es
#: `CORRECTED_EXTRACTION` (docs/v3/06 §5.6). Asi la edicion no es «encubierta»:
#: lleva su motivo de catalogo, avanza la version, recalcula el `state_hash` y
#: guarda el valor previo de cada campo para que G-1 lo restaure.
#:
#: `entity_type` es la PROPIEDAD que el visor lee (`n.entity_type`); la
#: etiqueta Neo4j que el alta puso no se cambia (cambiarla exigiria `REMOVE`,
#: que la guardia de este modulo prohibe sin excepcion).
ALLOWED_EDIT_PROPS = frozenset(
    {"name", "canonical_name", "display_name", "aliases", "entity_type"}
)

#: Carril E. `EXPLICIT_VISIBILITY_OVERRIDE` (docs/89 §3): la UNICA via por la
#: que cambia la visibilidad de algo ya escrito. Son propiedades RESERVADAS
#: --un payload no puede fijarlas-- y por eso no salen del payload: el executor
#: las compone desde `visibility_override` y estampa `visibility_source`.
ALLOWED_OVERRIDE_PROPS = frozenset({"visibility", "visibility_source"})

#: `visibility_source` que deja un override explicito. Distinto de `explicit`
#: (la visibilidad inicial declarada al escribir) y de `default_fail_closed`.
VISIBILITY_SOURCE_OVERRIDE = "explicit_override"

#: Todo lo que una restauracion de G-1 puede volver a escribir. Ni una mas: la
#: restauracion devuelve lo que un cierre, una edicion o un override cambiaron.
RESTORABLE_PROPS = ALLOWED_UPDATE_PROPS | ALLOWED_EDIT_PROPS | ALLOWED_OVERRIDE_PROPS

#: Propiedades que el writer fija el mismo y que un payload no puede sobrescribir.
#: M3: `partida_id` se une a `workspace` -- el ambito lo estampa el writer
#: desde el `SignedView`, nunca el payload (docs/v3/49 §2.4).
RESERVED_PROPS = frozenset(
    {
        "workspace",
        "partida_id",
        # Las de visibilidad/ambito/revelacion tambien: las estampa `visibility`,
        # nunca el payload. Estaban solo en VISIBILITY_PROPS, y dos listas que
        # deben coincidir sin nada que lo verifique acaban divergiendo -- ademas
        # de que colar `scope` abortaba con un codigo que hablaba de revelacion.
        "scope",
        "visibility",
        "visibility_contract",
        "visibility_source",
        "known_by",
        "known_by_characters",
        "known_from_session",
        "entity_id",
        "assertion_id",
        "version",
        "state_hash",
        "written_by_plan_hash",
        "written_snapshot_id",
        "written_by_operator",
        "written_at",
        "idempotency_key",
        # M5b-1: la visibilidad la estampa el writer desde un contrato
        # validado, nunca el payload (docs/53, contracts/knowledge-visibility).
        "visibility",
        "known_by",
        "visibility_contract",
        "visibility_source",
    }
)

#: Construcciones prohibidas en cualquier consulta que salga de aqui.
_DESTRUCTIVE = (
    re.compile(r"\bDETACH\b", re.I),
    re.compile(r"\bDELETE\b", re.I),
    re.compile(r"\bREMOVE\b", re.I),
    re.compile(r"\bMERGE\b", re.I),
    re.compile(r"\bDROP\b", re.I),
    re.compile(r"\bCALL\b", re.I),
    re.compile(r"\bLOAD\s+CSV\b", re.I),
    re.compile(r"SET\s+\w+\s*\+?=\s*\$"),  # SET n = $props / SET n += $props
)


@dataclass
class Query:
    """Una consulta lista para el driver."""

    cypher: str
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        assert_safe(self.cypher)


def assert_safe(cypher: str) -> None:
    """Bloquea la consulta si contiene una construccion destructiva."""
    for pattern in _DESTRUCTIVE:
        if pattern.pattern == r"\bMERGE\b" and (
            f"MERGE (op:{LABEL_APPLIED_OPERATION}" in cypher
        ):
            continue
        if pattern.search(cypher):
            raise WriterAbort(
                codes.EXEC_DESTRUCTIVE_QUERY_BLOCKED,
                f"consulta bloqueada por la guardia: coincide con {pattern.pattern!r}",
                {"cypher": cypher},
            )


def safe_token(value: Any, what: str) -> str:
    """Valida una etiqueta o tipo de relacion. Es lo unico que se interpola."""
    if not isinstance(value, str) or not _SAFE_TOKEN.match(value):
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            f"{what} no admisible: {value!r}",
            {"value": value},
        )
    return value


def safe_props(payload: dict[str, Any]) -> dict[str, Any]:
    """Filtra el payload a propiedades escribibles.

    Rechaza nombres raros y cualquier intento de fijar una propiedad reservada
    del writer: la procedencia la escribe el writer, no el plan.
    """
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if key in RESERVED_PROPS:
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                f"el payload intenta fijar una propiedad reservada del writer: {key!r}",
                {"property": key},
            )
        if not _SAFE_PROP.match(key):
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                f"nombre de propiedad no admisible: {key!r}",
                {"property": key},
            )
        if isinstance(value, (dict, set)):
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                f"valor no escalar en la propiedad {key!r}: Neo4j no lo admite",
                {"property": key},
            )
        if isinstance(value, list):
            out[key] = [v for v in value]
        else:
            out[key] = value
    return out


# --- Ambito (M3: docs/v3/49 §2.4) ------------------------------------------
#: Neo4j no compara `= null` como verdadero (siempre `NULL`, nunca `true`):
#: por eso el filtrado de capa juego (`partida_id IS NULL`) va en `WHERE`,
#: nunca en el patron de mapa `{partida_id: $valor}`. Disciplina del diseno:
#: el filtrado de ambito vive en Cypher, jamas en Python.
def _scoped_match(
    label: str, id_field: str, id_value: str, workspace: str, partida_id: str | None,
    *, alias: str = "n",
) -> tuple[str, dict[str, Any]]:
    """MATCH exacto de un nodo en SU propio ambito declarado.

    `partida_id=None` exige capa juego (`IS NULL`); `partida_id="partida:Y"`
    exige esa partida exacta. Nunca un comodin: esto es la precondicion de
    una operacion sobre un objetivo concreto, no una vista de visibilidad.
    """
    params: dict[str, Any] = {"id": id_value, "ws": workspace}
    if partida_id is None:
        pattern = (
            f"MATCH ({alias}:{label} {{{id_field}: $id, workspace: $ws}}) "
            f"WHERE {alias}.partida_id IS NULL"
        )
    else:
        params["partida_id"] = partida_id
        pattern = (
            f"MATCH ({alias}:{label} "
            f"{{{id_field}: $id, workspace: $ws, partida_id: $partida_id}})"
        )
    return pattern, params


def _visible_predicate(alias: str, partida_id: str | None) -> str:
    """Predicado de VISIBILIDAD (capa juego + partida propia), no de identidad.

    Se usa para los extremos de una relacion: un plan de partida Y puede
    enlazar tanto entidades de capa juego como de su propia partida (M2,
    misma direccion unica del Invariante 1), nunca de otra partida.
    """
    if partida_id is None:
        return f"{alias}.partida_id IS NULL"
    return f"({alias}.partida_id IS NULL OR {alias}.partida_id = $partida_id)"


# --- Lecturas (concurrencia optimista) ------------------------------------
def read_entity_state(entity_id: str, workspace: str, partida_id: str | None = None) -> Query:
    pattern, params = _scoped_match(LABEL_ENTITY, "entity_id", entity_id, workspace, partida_id)
    return Query(
        f"{pattern} RETURN n.version AS version, n.state_hash AS state_hash",
        params,
    )


def read_assertion_state(
    assertion_id: str, workspace: str, partida_id: str | None = None
) -> Query:
    pattern, params = _scoped_match(
        LABEL_ASSERTION, "assertion_id", assertion_id, workspace, partida_id
    )
    return Query(
        f"{pattern} RETURN n.version AS version, n.state_hash AS state_hash",
        params,
    )


def read_entity_props(entity_id: str, workspace: str, partida_id: str | None = None) -> Query:
    """TODAS las propiedades del nodo. Para recalcular su `state_hash`.

    Un cierre de vigencia cambia el estado, asi que el hash que lo describia
    deja de describirlo. Recalcularlo exige el mapa COMPLETO -- el que se va a
    quedar escrito, no el trozo que la operacion toca -- y de ahi esta lectura,
    que ocurre dentro de la MISMA transaccion que la escritura.
    """
    pattern, params = _scoped_match(LABEL_ENTITY, "entity_id", entity_id, workspace, partida_id)
    return Query(f"{pattern} RETURN properties(n) AS props", params)


def read_entity_state_visible(
    entity_id: str, workspace: str, partida_id: str | None = None
) -> Query:
    """Estado de una entidad REFERENCIADA, con el ambito de VISIBILIDAD.

    No es una variante laxa de `read_entity_state`: responde a otra pregunta.
    `read_entity_state` (via `_scoped_match`) es la precondicion de una
    operacion que MUTA ese nodo, y por eso exige el ambito exacto -- una
    partida no cierra la vigencia de un hecho del lore (docs/v3/49 §2.5: "el
    lore intacto"). Esta lectura es la precondicion de una operacion que
    solo REFERENCIA el nodo (los extremos de una relacion), y ahi el ambito
    que manda es el mismo `_visible_predicate` que la propia
    `create_relation` aplica a sus dos extremos: capa juego + la partida
    propia, NUNCA otra partida (docs/v3/49 §0 y §2.3).

    Sin esto, la precondicion contradice a la consulta de la que es
    precondicion: `create_relation` acepta un extremo de capa juego desde un
    plan de partida y la lectura previa lo rechazaba, haciendo la herencia
    juego->partida estructuralmente imposible en escritura.

    El ambito ausente NO se convierte en capa juego por defecto:
    `partida_id=None` es un plan de CAPA JUEGO y `_visible_predicate` lo
    traduce a `IS NULL`, que es exactamente lo que ya exigia `_scoped_match`
    para ese caso. La diferencia solo existe cuando el plan declara partida.
    """
    params: dict[str, Any] = {"id": entity_id, "ws": workspace}
    if partida_id is not None:
        params["partida_id"] = partida_id
    return Query(
        f"MATCH (n:{LABEL_ENTITY} {{entity_id: $id, workspace: $ws}}) "
        f"WHERE {_visible_predicate('n', partida_id)} "
        "RETURN n.version AS version, n.state_hash AS state_hash",
        params,
    )


def read_entity_state_any_scope(entity_id: str, workspace: str) -> Query:
    """Existencia SIN filtro de ambito: solo para diagnosticar un drift.

    No se usa para decidir si una operacion se aplica -- eso siempre pasa por
    la lectura acotada de arriba. Sirve unicamente para distinguir, cuando la
    lectura acotada no encuentra nada, "no existe" de "existe en otra
    partida" (`EXEC_TARGET_MISSING` vs `EXEC_SCOPE_MISMATCH`).
    """
    return Query(
        f"MATCH (n:{LABEL_ENTITY} {{entity_id: $id, workspace: $ws}}) "
        "RETURN n.version AS version, n.state_hash AS state_hash, "
        "n.visibility AS visibility",
        {"id": entity_id, "ws": workspace},
    )


def read_assertion_state_any_scope(assertion_id: str, workspace: str) -> Query:
    """Gemela de `read_entity_state_any_scope` para aserciones.

    P4: las dos devuelven tambien la `visibility` del nodo. Es lo que deja al
    executor distinguir «ya existe» de «ya existe con OTRA visibilidad» (la
    misma fuente reingerida desde otra carpeta), que tienen remedios distintos.
    """
    return Query(
        f"MATCH (n:{LABEL_ASSERTION} {{assertion_id: $id, workspace: $ws}}) "
        "RETURN n.version AS version, n.state_hash AS state_hash, "
        "n.visibility AS visibility",
        {"id": assertion_id, "ws": workspace},
    )


def read_existing_assertion_ids(assertion_ids: Any, workspace: str) -> Query:
    """Cuales de estas afirmaciones YA estan escritas. Solo lectura.

    Sin filtro de partida, como `read_assertion_state_any_scope` y por lo mismo:
    la identidad es unica en el workspace y lleva dentro su ambito.
    """
    return Query(
        f"MATCH (n:{LABEL_ASSERTION} {{workspace: $ws}}) "
        "WHERE n.assertion_id IN $ids RETURN n.assertion_id AS assertion_id",
        {"ids": sorted({str(i) for i in (assertion_ids or ()) if i}), "ws": workspace},
    )


def claim_applied_operation(
    workspace: str,
    idempotency_key: str,
    plan_hash: str,
    operation_id: str,
    applied_at: str,
    claim_token: str,
    partida_id: str | None = None,
    apply_id: str | None = None,
    ownership_id: str | None = None,
) -> Query:
    """Reclama la clave dentro de la misma transacción que la mutación.

    `apply_id` se GUARDA en la marca (peticion de 6B, tanda 5). Antes la marca
    solo traia `plan_hash`, asi que atribuir una `V3AppliedOperation` colgante
    a su apply habia que hacerlo por ahi -- y eso es MEDIA identidad: dos
    applies del mismo plan sobre snapshots o ambitos distintos comparten
    `plan_hash` y se confunden. Con `apply_id` la marca lleva la MISMA
    identidad que los nodos de procedencia, asi que la clasificacion del
    rollback atribuye por un solo campo en todo el grafo.

    NO cambia ninguna condicion de borrado: es un campo mas en la marca. Y va
    en `ON CREATE SET`, como los demas: una marca reclamada antes conserva el
    `apply_id` de quien la creo, que es la pregunta que el rollback hace.

    `partida_id` se GUARDA en la marca porque es el unico campo de ambito que
    la `idempotency_key` deja fuera (`IDEMPOTENCY_KEY_FIELDS` en el validador
    congelado). Sin el, el executor no tiene con que distinguir "la misma
    operacion logica, repetida" de "otra partida que colisiona en la clave",
    que es justo lo que la nota del contrato dice que el writer debe atajar.

    `ownership_id` se GUARDA junto a `apply_id` y por la misma via (`ON CREATE
    SET`), pero contesta a otra pregunta. `apply_id` deriva de `plan_hash`, que
    cubre `created_at`/`expires_at`: identifica el INTENTO, y cambia si el
    mismo apply logico se reejecuta o se replanifica tras un restore.
    `ownership_id` se compone de workspace + ambito + snapshot_id + las
    `idempotency_key` selladas, asi que NO cambia. La marca lleva las dos: la
    auditoria quiere saber que intento escribio, y el rollback quiere saber a
    que apply logico pertenece lo escrito.
    """
    return Query(
        f"MERGE (op:{LABEL_APPLIED_OPERATION} "
        "{workspace: $ws, idempotency_key: $key}) "
        "ON CREATE SET op.plan_hash = $plan_hash, "
        "op.operation_id = $operation_id, op.applied_at = $applied_at, "
        "op.claim_token = $claim_token, op.partida_id = $partida_id, "
        "op.apply_id = $apply_id, op.ownership_id = $ownership_id "
        "RETURN op.plan_hash AS plan_hash, op.operation_id AS operation_id, "
        "op.partida_id AS partida_id, op.apply_id AS apply_id, "
        "op.ownership_id AS ownership_id, "
        "op.claim_token = $claim_token AS created",
        {
            "ws": workspace,
            "key": idempotency_key,
            "plan_hash": plan_hash,
            "operation_id": operation_id,
            "applied_at": applied_at,
            "claim_token": claim_token,
            "partida_id": partida_id,
            "apply_id": apply_id,
            "ownership_id": ownership_id,
        },
    )


# --- Escrituras -----------------------------------------------------------
#: Vocabulario de la SUPERFICIE PUBLICA, con el nombre interno del que se
#: deriva cada campo. No se inventa ni un dato: cada valor YA esta en el nodo,
#: escrito por el propio writer, y aqui solo se publica bajo el nombre que el
#: consumidor lee.
#:
#: DE DONDE SALE CADA UNO
#: ----------------------
#: `canonical_name`  el proveedor lo lee para ordenar y buscar
#:                   (`ORDER BY n.canonical_name`, `search()`) y
#:                   `_node_to_dict` lo usa como etiqueta visible. El writer lo
#:                   escribe como `name`. Sin la proyeccion la ficha sale sin
#:                   nombre y la busqueda no encuentra nada.
#: `source_document` el proveedor agrupa las fuentes por el
#:                   (`list_sources`, `source_detail`) y es el ASA de la
#:                   fuente en la URL. Se deriva de `source_asset_id`, NO de
#:                   la ruta: `test_el_asa_de_una_fuente_es_estable_y_no_es_la_ruta`
#:                   exige exactamente eso --un asa estable que no publique
#:                   una ruta de servidor--, y `source_asset_id` es un id
#:                   derivado del contenido, estable entre corridas.
#:
#: NUNCA PISA lo que el plan traiga: si el plan ya declaro el campo publico, se
#: respeta. La proyeccion RELLENA, no decide.
PROYECCION_PUBLICA: tuple[tuple[str, str], ...] = (
    ("canonical_name", "name"),
    ("source_document", "source_asset_id"),
)


def _proyeccion_publica(props: dict) -> dict:
    """Campos publicos derivados de los que el writer ya persiste.

    Se aplica ANTES de calcular `state_hash` a proposito: el hash es «el estado
    REALMENTE PERSISTIDO» (`state.py`), asi que un campo que queda escrito y no
    entra en el hash haria irrecomputable el hash desde el grafo.
    """
    derivados = {}
    for publico, interno in PROYECCION_PUBLICA:
        if props.get(publico) is None and props.get(interno) is not None:
            derivados[publico] = props[interno]
    return derivados


def create_entity(
    entity_id: str,
    workspace: str,
    label: str | None,
    props: dict,
    partida_id: str | None = None,
    known_from_session=SIN_DECLARAR,
    visibility: Any = None,
) -> Query:
    """CREATE-only. Sin MERGE y sin una sola asignacion masiva.

    M5c: el ambito se DECLARA. `partida_id=None` significa "lore de juego
    compartido" y ahora se escribe como `scope="juego"`, no como la ausencia de
    la propiedad. Antes el lector tenia que deducir el ambito de un hueco, y un
    hueco no distingue "compartido a proposito" de "se perdio por el camino".

    M5b-1: `visibility` se estampa desde un contrato validado. Omitirlo no
    deja el nodo sin visibilidad -- lo deja en `secret`, que es lo que evita
    que un olvido publique un hecho.
    """
    labels = f":{LABEL_ENTITY_PUBLICA}:{LABEL_ENTITY}"
    if label:
        labels += f":{safe_token(label, 'entity_type')}"
    persistidas = {
        **stamp_visibility(props, visibility, partida_id=partida_id,
                           known_from_session=known_from_session),
        "entity_id": entity_id,
        "workspace": workspace,
        "partida_id": partida_id,
    }
    persistidas.update(_proyeccion_publica(persistidas))
    # El `state_hash` se calcula AQUI, sobre el mapa ya completo, y no antes:
    # es el unico punto donde se sabe todo lo que va a quedar escrito -- la
    # visibilidad estampada incluida. Calcularlo en el executor, sobre el
    # payload, produciria un hash de algo que no es el nodo.
    persistidas["state_hash"] = state_hash_value(persistidas)
    return Query(
        f"CREATE (n{labels} $props) RETURN n.entity_id AS id",
        {"props": persistidas},
    )


def create_assertion(
    assertion_id: str,
    workspace: str,
    props: dict,
    partida_id: str | None = None,
    known_from_session=SIN_DECLARAR,
    visibility: Any = None,
) -> Query:
    return Query(
        f"CREATE (n:{LABEL_ASSERTION} $props) RETURN n.assertion_id AS id",
        {
            "props": {
                **stamp_visibility(props, visibility, partida_id=partida_id,
                               known_from_session=known_from_session),
                "assertion_id": assertion_id,
                "workspace": workspace,
                "partida_id": partida_id,
            }
        },
    )


def create_relation(
    predicate: str,
    subject_id: str,
    object_id: str,
    workspace: str,
    props: dict,
    partida_id: str | None = None,
    known_from_session=SIN_DECLARAR,
    visibility: Any = None,
) -> Query:
    """Arista nueva entre dos entidades que ya existen. Nunca las crea.

    Los extremos se exigen VISIBLES desde el ambito del plan (capa juego +
    la propia partida, nunca otra) -- mismo criterio de direccion unica que
    el resolutor (M2): un plan de capa juego solo enlaza capa juego; un plan
    de partida Y enlaza capa juego o su propia partida.
    """
    rel = safe_token(predicate, "predicate")
    params: dict[str, Any] = {
        "subject": subject_id,
        "object": object_id,
        "ws": workspace,
        "props": {
            **stamp_visibility(props, visibility, partida_id=partida_id,
                               known_from_session=known_from_session),
            "workspace": workspace,
            "partida_id": partida_id,
        },
    }
    if partida_id is not None:
        params["partida_id"] = partida_id
    where = f"WHERE {_visible_predicate('a', partida_id)} AND {_visible_predicate('b', partida_id)}"
    return Query(
        f"MATCH (a:{LABEL_ENTITY} {{entity_id: $subject, workspace: $ws}}) "
        f"MATCH (b:{LABEL_ENTITY} {{entity_id: $object, workspace: $ws}}) "
        f"{where} "
        f"CREATE (a)-[r:{rel} $props]->(b) "
        "RETURN elementId(r) AS id",
        params,
    )


def _set_clause(
    alias: str, props: dict[str, Any], extra_allowed: frozenset = frozenset()
) -> tuple[str, dict[str, Any]]:
    """`SET x.a = $set_a, x.b = $set_b`, propiedad a propiedad y con whitelist.

    `extra_allowed` (carril E) amplia la whitelist SOLO para quien la pasa: el
    executor la usa en una edicion (`ALLOWED_EDIT_PROPS`) o en un override de
    visibilidad (`ALLOWED_OVERRIDE_PROPS`), con su motivo de catalogo ya
    comprobado. Nunca acepta una propiedad fuera de `RESTORABLE_PROPS`.
    """
    permitidas = ALLOWED_UPDATE_PROPS | (frozenset(extra_allowed) & RESTORABLE_PROPS)
    parts: list[str] = []
    params: dict[str, Any] = {}
    for key in sorted(props):
        if key not in permitidas or not _SAFE_PROP.match(key):
            raise WriterAbort(
                codes.EXEC_UNSUPPORTED_PAYLOAD,
                f"propiedad {key!r} fuera de la whitelist de cierre de vigencia",
                {"property": key, "allowed": sorted(permitidas)},
            )
        parts.append(f"{alias}.{key} = $set_{key}")
        params[f"set_{key}"] = props[key]
    if not parts:
        raise WriterAbort(
            codes.EXEC_UNSUPPORTED_PAYLOAD,
            "cierre de vigencia sin ninguna propiedad que fijar",
        )
    return "SET " + ", ".join(parts), params


def close_entity_validity(
    entity_id: str, workspace: str, props: dict, partida_id: str | None = None,
    *, extra_allowed: frozenset = frozenset(),
) -> Query:
    """Cierre/edicion de una entidad. Devuelve tambien sus propiedades PREVIAS.

    `properties(n)` se evalua en el `WITH`, ANTES del `SET`: es un mapa
    (un valor), no una referencia al nodo, asi que lo que vuelve es el estado
    de antes. G-1 lo necesita para restaurar exactamente lo que se cambio.
    """
    clause, params = _set_clause("n", props, extra_allowed)
    pattern, match_params = _scoped_match(LABEL_ENTITY, "entity_id", entity_id, workspace, partida_id)
    return Query(
        f"{pattern} WITH n, properties(n) AS previas {clause} "
        "RETURN n.entity_id AS id, previas AS previous",
        {**match_params, **params},
    )


def close_assertion_validity(
    assertion_id: str, workspace: str, props: dict, partida_id: str | None = None,
    *, extra_allowed: frozenset = frozenset(),
) -> Query:
    """Gemela de `close_entity_validity` para aserciones (mismas previas)."""
    clause, params = _set_clause("n", props, extra_allowed)
    pattern, match_params = _scoped_match(
        LABEL_ASSERTION, "assertion_id", assertion_id, workspace, partida_id
    )
    return Query(
        f"{pattern} WITH n, properties(n) AS previas {clause} "
        "RETURN n.assertion_id AS id, previas AS previous",
        {**match_params, **params},
    )


def read_assertion_props(
    assertion_id: str, workspace: str, partida_id: str | None = None
) -> Query:
    """TODAS las propiedades de una asercion, con su ambito EXACTO.

    Carril E. Las aserciones que crea el writer no guardan `state_hash`
    (`create_assertion` no lo calcula). Para que una operacion que las
    modifica pueda llevar el `expected_hash` que el contrato exige, su hash
    EFECTIVO se recalcula desde el grafo (`state.effective_state_hash`), y para
    eso hace falta el mapa completo. Solo lectura.
    """
    pattern, params = _scoped_match(
        LABEL_ASSERTION, "assertion_id", assertion_id, workspace, partida_id
    )
    return Query(f"{pattern} RETURN properties(n) AS props", params)


def close_projection_query(
    predicate: str,
    subject_id: str,
    object_id: str,
    workspace: str,
    decision_id: str,
    props: dict,
    partida_id: str | None = None,
    *,
    extra_allowed: frozenset = frozenset(),
) -> Query:
    """Carril E. Aplica a la ARISTA proyectada de una asercion el mismo cambio.

    Una asercion es el objeto de conocimiento durable y su arista es su
    PROYECCION (`create_relation`). Retractar el hecho o cambiar su
    visibilidad sin tocar la arista dejaria el arbol dibujando lo que el
    conocimiento ya no sostiene. La arista se identifica por DOMINIO, nunca
    por `elementId`: extremos, predicado, workspace, ambito y la `decision_id`
    que comparte con su asercion (la misma decision emite `CREATE_ASSERTION` y
    `PROJECT_RELATION`). Solo las VIGENTES: una ya cerrada no se vuelve a
    cerrar. Devuelve, por arista, su `idempotency_key` y sus propiedades
    PREVIAS, para que G-1 la restaure.
    """
    rel = safe_token(predicate, "predicate")
    clause, params = _set_clause("r", props, extra_allowed)
    params.update({
        "subject": subject_id,
        "object": object_id,
        "ws": workspace,
        "decision": decision_id,
        "cerrados": ["SUPERSEDED", "RETRACTED"],
    })
    if partida_id is None:
        ambito = "r.partida_id IS NULL"
    else:
        params["partida_id"] = partida_id
        ambito = "r.partida_id = $partida_id"
    return Query(
        f"MATCH (a:{LABEL_ENTITY} {{entity_id: $subject, workspace: $ws}})"
        f"-[r:{rel}]->(b:{LABEL_ENTITY} {{entity_id: $object, workspace: $ws}}) "
        f"WHERE r.workspace = $ws AND r.decision_id = $decision AND {ambito} "
        "AND (r.status IS NULL OR NOT r.status IN $cerrados) "
        f"WITH r, properties(r) AS previas {clause} "
        "RETURN r.idempotency_key AS clave, previas AS previous",
        params,
    )


# --- Lecturas de la correccion desde la web (carril E) ----------------------
def read_entity_for_correction(entity_id: str, workspace: str) -> Query:
    """Una entidad COMPLETA para construir un plan de correccion. Solo lectura.

    Sin filtro de partida a proposito: la correccion opera en el ambito DEL
    NODO (que se devuelve), y quien construye el plan lo declara como ambito
    del plan. Lo que si se exige es el workspace: un juego nunca lee otro.
    """
    return Query(
        f"MATCH (n:{LABEL_ENTITY} {{entity_id: $id, workspace: $ws}}) "
        "RETURN properties(n) AS props, labels(n) AS labels",
        {"id": entity_id, "ws": workspace},
    )


def read_assertion_for_correction(assertion_id: str, workspace: str) -> Query:
    """Una asercion COMPLETA y cuantas aristas VIGENTES la proyectan. Solo lectura."""
    return Query(
        f"MATCH (n:{LABEL_ASSERTION} {{assertion_id: $id, workspace: $ws}}) "
        f"OPTIONAL MATCH (:{LABEL_ENTITY} {{entity_id: n.subject_entity_id, workspace: $ws}})"
        f"-[r]->(:{LABEL_ENTITY} {{entity_id: n.object_entity_id, workspace: $ws}}) "
        "WHERE type(r) = n.predicate AND r.decision_id = n.decision_id "
        "AND r.workspace = $ws "
        "AND (r.status IS NULL OR NOT r.status IN $cerrados) "
        "RETURN properties(n) AS props, count(r) AS proyecciones",
        {"id": assertion_id, "ws": workspace, "cerrados": ["SUPERSEDED", "RETRACTED"]},
    )


def assertions_touching_entity_query(entity_id: str, workspace: str) -> Query:
    """Toda asercion del workspace que nombra a la entidad como sujeto u objeto.

    En TODOS los estados y ambitos: quien fusiona tiene que saber tambien lo
    que no puede re-anclar (otro ambito) para decirlo, no para ignorarlo. Con
    sus aristas vigentes contadas, igual que `read_assertion_for_correction`.
    Solo lectura.
    """
    return Query(
        f"MATCH (n:{LABEL_ASSERTION} {{workspace: $ws}}) "
        "WHERE n.subject_entity_id = $id OR n.object_entity_id = $id "
        f"OPTIONAL MATCH (:{LABEL_ENTITY} {{entity_id: n.subject_entity_id, workspace: $ws}})"
        f"-[r]->(:{LABEL_ENTITY} {{entity_id: n.object_entity_id, workspace: $ws}}) "
        "WHERE type(r) = n.predicate AND r.decision_id = n.decision_id "
        "AND r.workspace = $ws "
        "AND (r.status IS NULL OR NOT r.status IN $cerrados) "
        "RETURN properties(n) AS props, count(r) AS proyecciones "
        "ORDER BY n.assertion_id",
        {"id": entity_id, "ws": workspace, "cerrados": ["SUPERSEDED", "RETRACTED"]},
    )


def read_assertions_by_id_query(assertion_ids: Any, workspace: str) -> Query:
    """Que aserciones de esa lista EXISTEN ya (cualquier ambito). Solo lectura."""
    return Query(
        f"MATCH (n:{LABEL_ASSERTION} {{workspace: $ws}}) "
        "WHERE n.assertion_id IN $ids "
        "RETURN properties(n) AS props ORDER BY n.assertion_id",
        {"ids": sorted({str(i) for i in (assertion_ids or ()) if i}), "ws": workspace},
    )


# --- Unicidad de la divergencia local (M4 rework, P1 del dictamen) --------
def find_local_override(workspace: str, partida_id: str, target_id: str) -> Query:
    """La divergencia local de ESTA partida sobre ESE hecho de lore, si existe.

    Unicidad estricta `(workspace, partida_id, local_override_of)`: una
    partida declara su divergencia sobre un hecho del lore UNA vez. Se lee
    igual que `_assert_absent` lee la identidad antes de crear -- una consulta
    acotada, en Cypher, `LIMIT 1` -- y el segundo intento se trata como
    conflicto (`EXEC_LOCAL_OVERRIDE_ALREADY_DECLARED`), nunca como fusion ni
    como cadena.
    """
    return Query(
        f"MATCH (n:{LABEL_ASSERTION}) WHERE n.workspace = $ws "
        "AND n.partida_id = $partida_id AND n.local_override_of = $override_target "
        "RETURN n.assertion_id AS id LIMIT 1",
        {"ws": workspace, "partida_id": partida_id, "override_target": target_id},
    )


# --- Lectura con enmascarado de supersesion LOCAL (M4: docs/v3/49 §2.5) ----
def list_visible_assertions_query(
    workspace: str,
    partida_id: str | None,
    *,
    subject_entity_id: str | None = None,
) -> Query:
    """Aserciones VISIBLES desde `partida_id`, con el override de M4 aplicado.

    Visibilidad = capa juego + partida propia (`_visible_predicate`, el mismo
    criterio que ya usan los dos extremos de `create_relation` en M3).
    Enmascarado: una asercion de capa juego se OCULTA de esta lista si, en el
    mismo ambito de lectura, existe una asercion de la PROPIA partida con
    `local_override_of` apuntando a ella. El nodo de capa juego no se toca en
    absoluto: sigue existiendo, intacto, y sigue apareciendo en cualquier
    lectura que no sea la de esa partida (otra partida, o la propia capa
    juego).

    VIGENCIA (M4 rework, P1 del dictamen): "visible" incluye AHORA el filtro
    de estado (`n.status IN $live_statuses`, el catalogo `LIVE_STATUSES` del
    ledger). Antes la funcion prometia "visible" y devolvia tambien lo
    SUPERSEDED/RETRACTED, es decir, hechos ya superados presentados como
    vigentes. El filtro va en el WHERE, con el resto: mismo criterio de que
    la visibilidad se resuelve en Cypher y nunca en Python.

    SEMANTICA DEL ENMASCARADO CON UN OVERRIDE NO VIGENTE (decision explicita,
    probada): el `NOT EXISTS` mira el PUNTERO, no el `status` del override.
    Un override SUPERSEDED sigue enmascarando el hecho de lore al que apunta.
    Se elige asi -- y no "solo enmascara un override vigente" -- porque es lo
    unico coherente con la unicidad estricta de `find_local_override`: la
    partida declara su divergencia sobre ese hecho de lore UNA vez y para
    siempre; lo que evoluciona despues es el CONTENIDO de esa divergencia,
    por el ciclo de vida normal de la afirmacion de partida (supersesion
    temporal A->B dentro de la partida). Si el enmascarado dependiera del
    status, supersedir A haria REAPARECER el lore junto a B -- dos hechos del
    mismo sujeto en la misma vista -- y ademas no habria forma de volver a
    ocultarlo, porque la unicidad impide declarar un segundo override sobre
    el mismo objetivo. Con la semantica elegida, esa partida ve B y solo B.

    DECISION DE COSTE (explicita, no implicita): el enmascarado se resuelve
    con un `WHERE NOT EXISTS { ... }` correlacionado por fila, en Cypher,
    acotado a `workspace` + `partida_id` -- los mismos dos campos que ya
    indexa `schema.py` para `_scoped_match`. Se descarta la alternativa de
    traer todo el conjunto visible a Python y filtrar ahi (el patron que ya
    usa `PolicyFilteredProvider` en el visor, con su propio comentario de
    coste conocido, `_ALL = 10_000_000`): esa alternativa duplica en Python
    una regla de visibilidad que el propio Cypher ya expresa, y multiplica el
    trafico de red por cada asercion candidata. La subconsulta de esta
    funcion es barata porque el volumen esperado de overrides POR PARTIDA es
    pequeno frente al volumen del ambito (una partida diverge del lore en
    puntos concretos, no en bloque) -- si eso deja de ser cierto, el punto de
    escalar es anadir un indice compuesto sobre
    `(workspace, partida_id, local_override_of)`, no cambiar de sitio el
    filtro.

    No se usa por `execute_plan` ni por `admission.py`: es una lectura de
    solo consulta (ver `writer/reads.py`), no una decision de escritura.
    """
    where = [
        _visible_predicate("n", partida_id),
        "n.workspace = $ws",
        "n.status IN $live_statuses",
    ]
    params: dict[str, Any] = {"ws": workspace, "live_statuses": list(LIVE_STATUS_VALUES)}
    if subject_entity_id is not None:
        where.append("n.subject_entity_id = $subject")
        params["subject"] = subject_entity_id
    if partida_id is not None:
        # Solo una PARTIDA puede tener declarado un `local_override_of`
        # (Invariante 2, M4): la capa juego (`partida_id=None`) nunca
        # necesita enmascarar nada, y por eso el `NOT EXISTS` solo se anade
        # cuando la lectura es de una partida concreta.
        params["partida_id"] = partida_id
        mask = (
            f"NOT EXISTS {{ MATCH (o:{LABEL_ASSERTION}) WHERE o.workspace = $ws "
            "AND o.partida_id = $partida_id AND o.local_override_of = n.assertion_id }"
        )
        where.append(mask)
    return Query(
        f"MATCH (n:{LABEL_ASSERTION}) WHERE {' AND '.join(where)} "
        "RETURN n.assertion_id AS assertion_id, n AS props "
        "ORDER BY n.assertion_id",
        params,
    )


def list_entities_query(workspace: str, partida_id: str | None = None) -> Query:
    """Entidades del workspace VISIBLES en el ambito de lectura declarado.

    Es la consulta que faltaba. Hasta ahora `cypher.py` solo sabia leer UN
    nodo por id (`read_entity_state`), porque el executor nunca necesita mas:
    opera sobre un objetivo concreto. Pero "que entidades existen ya" es una
    pregunta de LISTADO, y sin ella el catalogo del resolutor solo podia salir
    de un fichero — que es justamente el hueco de este carril: el fichero dice
    una cosa y el grafo otra, y nada los contrasta.

    AMBITO (misma disciplina que `_visible_predicate`, no una version propia):
    la capa juego (`partida_id IS NULL`) siempre entra, y una lectura de
    partida anade ademas las entidades nacidas en ESA partida. Nunca un
    comodin: sin el `WHERE`, dos `MATCH` sueltos o un filtrado posterior en
    Python devolverian entidades de otra partida o de otro workspace, que es
    exactamente el cruce que el aislamiento prohibe.

    SOLO LECTURA: `MATCH` + `RETURN`. Ni `CREATE`, ni `MERGE`, ni `SET`.

    Se devuelven `version` y `state_hash` TAL COMO ESTAN en el nodo, sin
    sustituirlos por un valor derivado: son lo que el control optimista del
    plan (`expected_version`/`expected_hash`) tendra que contrastar contra
    este mismo grafo, y un valor inventado aqui produciria un plan que aborta
    en el executor. Si el nodo no los trae, la fila los trae a `None` y quien
    construya el catalogo debera declararlo, no rellenarlo.
    """
    where = [_visible_predicate("n", partida_id), "n.workspace = $ws"]
    params: dict[str, Any] = {"ws": workspace}
    if partida_id is not None:
        params["partida_id"] = partida_id
    return Query(
        f"MATCH (n:{LABEL_ENTITY}) WHERE {' AND '.join(where)} "
        "RETURN n.entity_id AS entity_id, n.entity_type AS entity_type, "
        "n.name AS name, n.aliases AS aliases, "
        "n.version AS version, n.state_hash AS state_hash, "
        "n.partida_id AS partida_id, n.status AS status, labels(n) AS labels "
        "ORDER BY n.entity_id",
        params,
    )


def read_entities_for_seal(
    entity_ids: Any, workspace: str, partida_id: str | None = None
) -> Query:
    """El estado ACTUAL de las entidades que un plan de revision va a tocar.

    RC2-05 (#301). Lo usa el SELLADO del visor, una vez por sellado, para
    saber si las altas aprobadas y los extremos de las relaciones ya estan en
    el grafo --y con que version, que hash y que plan los escribio-- antes de
    decidir si emite un `CREATE_ENTITY` o ancla la arista en lo que ya existe.

    AMBITO, el mismo `_visible_predicate` que `create_relation` exige a sus dos
    extremos (capa juego + la partida del plan, nunca otra) y el mismo
    workspace. Lo que existe fuera de ese ambito NO se devuelve: para el
    sellado es «no visible», no «existe», y el sellado no puede hacer de
    oraculo sobre otro ambito.

    SOLO LECTURA: `MATCH` + `RETURN`. Se ejecuta en una sesion de lectura
    (`default_access_mode=READ`), en la que el servidor rechaza cualquier
    escritura.

    Devuelve `workspace` y `partida_id` del nodo para que quien lea pueda
    COMPROBAR otra vez el ambito en su lado (defensa en profundidad): un
    predicado que se perdiera aqui no dejaria pasar una fila de otro ambito.
    """
    params: dict[str, Any] = {
        "ids": sorted({str(i) for i in (entity_ids or ()) if i}),
        "ws": workspace,
    }
    if partida_id is not None:
        params["partida_id"] = partida_id
    return Query(
        f"MATCH (n:{LABEL_ENTITY} {{workspace: $ws}}) "
        f"WHERE n.entity_id IN $ids AND {_visible_predicate('n', partida_id)} "
        "RETURN n.entity_id AS entity_id, n.version AS version, "
        "n.state_hash AS state_hash, "
        "n.written_by_plan_hash AS written_by_plan_hash, "
        "n.workspace AS workspace, n.partida_id AS partida_id "
        "ORDER BY n.entity_id",
        params,
    )


def locate_entity_query(entity_id: str) -> Query:
    """En que workspace(s) consta un `entity_id`. Cerradura de aislamiento.

    Sin ambito de partida a proposito: la pregunta es de PROPIEDAD ("de que
    boveda es esta entidad"), igual que `InMemoryEntityCatalog.get`, y una
    vista recortada por partida respondera "no me consta" sobre una entidad
    que si existe — que es la respuesta que abre la puerta, no la que la
    cierra.
    """
    return Query(
        f"MATCH (n:{LABEL_ENTITY} {{entity_id: $id}}) "
        "RETURN DISTINCT n.workspace AS workspace ORDER BY workspace",
        {"id": entity_id},
    )


__all__ = [
    "Query",
    "assert_safe",
    "safe_token",
    "safe_props",
    "read_entity_state",
    "read_assertion_state",
    "read_entity_state_any_scope",
    "read_assertion_state_any_scope",
    "create_entity",
    "create_assertion",
    "create_relation",
    "close_entity_validity",
    "close_assertion_validity",
    "find_local_override",
    "list_visible_assertions_query",
    "list_entities_query",
    "read_entities_for_seal",
    "read_existing_assertion_ids",
    "locate_entity_query",
    "LIVE_STATUS_VALUES",
    "LABEL_ENTITY",
    "LABEL_ENTITY_PUBLICA",
    "PROYECCION_PUBLICA",
    "LABEL_ASSERTION",
    "ALLOWED_UPDATE_PROPS",
    "RESERVED_PROPS",
]
