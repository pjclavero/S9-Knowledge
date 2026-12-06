# -*- coding: utf-8 -*-
"""Esquema mínimo del writer V3.

El bootstrap es explícito: nunca descubre una URI ni abre una conexión. Quien
administra una base inyecta el driver y decide dónde aplicar el esquema.
"""
from __future__ import annotations

from typing import Any

from . import provenance as _provenance
from .cypher import LABEL_APPLIED_OPERATION, LABEL_ASSERTION, LABEL_ENTITY

SCHEMA_VERSION = "writer-v3-3"
APPLIED_OPERATION_CONSTRAINT = "v3_applied_operation_unique"
APPLIED_OPERATION_CONSTRAINT_CYPHER = (
    f"CREATE CONSTRAINT {APPLIED_OPERATION_CONSTRAINT} IF NOT EXISTS "
    f"FOR (op:{LABEL_APPLIED_OPERATION}) "
    "REQUIRE (op.workspace, op.idempotency_key) IS UNIQUE"
)

#: M3 (docs/v3/49 §2.4): INDICE, no constraint de unicidad -- `partida_id`
#: es nullable y compartido por muchos nodos de la misma partida; la
#: unicidad de idempotencia sigue siendo (workspace, idempotency_key), que
#: ya cubre ambito porque `idempotency_key` deriva del plan completo
#: (incluido `scope`, cubierto gratis por `plan_hash`, ver docs/v3/49 §2.2).
ENTITY_PARTIDA_INDEX = "v3_entity_partida_id_index"
ENTITY_PARTIDA_INDEX_CYPHER = (
    f"CREATE INDEX {ENTITY_PARTIDA_INDEX} IF NOT EXISTS "
    f"FOR (n:{LABEL_ENTITY}) ON (n.partida_id)"
)
ASSERTION_PARTIDA_INDEX = "v3_assertion_partida_id_index"
ASSERTION_PARTIDA_INDEX_CYPHER = (
    f"CREATE INDEX {ASSERTION_PARTIDA_INDEX} IF NOT EXISTS "
    f"FOR (n:{LABEL_ASSERTION}) ON (n.partida_id)"
)

# --- UNICIDAD DE LA IDENTIDAD DURABLE (barrera 1 de 2) ---------------------
#
# DE DONDE SALE LA CLAVE (no se fija de memoria: se DERIVA de la regla que el
# writer YA aplica en cada escritura)
# --------------------------------------------------------------------------
# `writer/executor.py::_assert_absent` es la puerta por la que pasan TODAS las
# creaciones (`CREATE_ENTITY` y `CREATE_ASSERTION` la invocan antes de tocar el
# grafo), y dice literalmente:
#
#     "Deliberadamente SIN filtro de partida (`*_any_scope`): la identidad de
#      un `entity_id`/`assertion_id` es unica en todo el workspace, cruzando
#      capa juego y todas sus partidas -- dos ambitos jamas comparten el mismo
#      id."
#
# y lo comprueba con `read_entity_state_any_scope(target_id, workspace)`, que
# es `MATCH (n {entity_id: $id, workspace: $ws})`. La clave del writer es, por
# tanto, **(workspace, entity_id)**. Ni mas ni menos.
#
# POR QUE `partida_id` NO ESTA EN LA CLAVE (correccion de la primera version)
# --------------------------------------------------------------------------
# La primera version de este bloque usaba la terna `(workspace, entity_id,
# partida_id)` apoyandose en `cypher._scoped_match` y en docs/v3/49 §2.5. Las
# dos citas eran malas:
#
# * `_scoped_match` responde a "¿donde opero?" (precondicion de AMBITO de una
#   operacion sobre un objetivo concreto), no a "¿que hace unico a un objeto?".
#   Quien responde lo segundo es `_assert_absent`, y responde otra cosa.
# * §2.5 describe la divergencia local de ASERCIONES (`local_override_of` sobre
#   `fact-assertion`, que NO muta el hecho de capa juego). No describe --ni
#   autoriza-- duplicar NODOS DE ENTIDAD por partida.
#
# La terna era ademas ESTRICTAMENTE MAS LAXA que el writer: admitia que capa
# juego y `partida:Y` compartieran `entity_id`, un estado que `_assert_absent`
# rechaza y que el resolver del visor --que no filtra por `partida_id`-- leeria
# como ambiguo y cerraria en falso. Dos barreras normando cosas distintas.
# Con `(workspace, entity_id)` ambas norman LO MISMO.
#
# Y hay un efecto colateral que importa: las dos propiedades de la clave estan
# SIEMPRE presentes en un nodo direccionable, asi que la restriccion cubre
# tambien la capa juego. La terna no la cubria (Neo4j no aplica una compuesta a
# un nodo al que le falta una propiedad, y el lore se escribe con
# `partida_id: None`, que Neo4j guarda como ausencia).
#
# LO QUE ESTA RESTRICCION SIGUE SIN CUBRIR -- Y POR QUE HAY UNA SEGUNDA BARRERA
# ----------------------------------------------------------------------------
# EL PASADO. Una restriccion impide crear estado invalido desde el instante en
# que existe; no dice nada de lo ya escrito, de una restauracion defectuosa, de
# una importacion anterior ni de un retro-relleno de `entity_id` cuya
# derivacion colisione. Y no es hipotetico: el preflight de solo lectura midio
# que la base real NO TIENE NI UNA restriccion, que `entity_id` no existe alli
# (0/199 nodos) y que `canonical_name` YA colisiona (4 claves, mayor grupo 3,
# 9 nodos). Un retro-relleno derivado del nombre CREARIA la colision. Por eso
# la barrera del resolver (`Neo4jGraphProvider.entity`, fail-closed con 2+) no
# es opcional: es la unica que cubre ese escenario.
ENTITY_DURABLE_IDENTITY_CONSTRAINT = "entity_identidad_durable_unique"
#: OJO A LA ETIQUETA: `:Entity`, no `:V3Entity`. La restriccion tiene que caer
#: sobre la etiqueta que RESUELVE LA URL, y el visor lee `(n:Entity)` en todo
#: su Cypher (`viewer/app/providers/neo4j_provider.py`). Una restriccion sobre
#: `:V3Entity` seria correcta y no protegeria ni una sola URL durable.
ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER = (
    f"CREATE CONSTRAINT {ENTITY_DURABLE_IDENTITY_CONSTRAINT} IF NOT EXISTS "
    "FOR (n:Entity) "
    "REQUIRE (n.workspace, n.entity_id) IS UNIQUE"
)

#: Gemela para la superficie de ESCRITURA del writer V3. Hoy el visor no lee
#: `:V3Entity`, asi que ninguna URL durable depende de ella; se declara igual
#: para que la superficie que el writer si crea no quede sin barrera el dia
#: que el visor la lea.
V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT = "v3_entity_identidad_durable_unique"
V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER = (
    f"CREATE CONSTRAINT {V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT} IF NOT EXISTS "
    f"FOR (n:{LABEL_ENTITY}) "
    "REQUIRE (n.workspace, n.entity_id) IS UNIQUE"
)

#: Aserciones: la MISMA regla de `_assert_absent`, que no distingue entre
#: `entity_id` y `assertion_id`, con el campo de identidad que les toca.
V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT = "v3_assertion_identidad_durable_unique"
V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT_CYPHER = (
    f"CREATE CONSTRAINT {V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT} IF NOT EXISTS "
    f"FOR (n:{LABEL_ASSERTION}) "
    "REQUIRE (n.workspace, n.assertion_id) IS UNIQUE"
)

# --- PROCEDENCIA NAVEGABLE (docs/v3/54) ------------------------------------
#: La MISMA regla, aplicada a la cadena de procedencia: la identidad de una
#: fuente, un episodio o un fragmento es `(workspace, <id del contrato>)`, y
#: el `elementId` de Neo4j no es identidad de nada. Sin estas restricciones,
#: repetir un volcado tras una restauracion podria dejar dos nodos con el
#: mismo `fragment_id` y el recorrido devolveria la evidencia por duplicado.
#: El campo de identidad sale de `provenance.IDENTITY_FIELD`, no de una copia
#: a mano: una sola fuente normativa.
PROVENANCE_IDENTITY_CONSTRAINTS: tuple[tuple[str, str, str, str], ...] = tuple(
    (
        label,
        label,
        _provenance.IDENTITY_FIELD[label],
        f"CREATE CONSTRAINT v3_{label.lower()}_identidad_durable_unique IF NOT EXISTS "
        f"FOR (n:{label}) "
        f"REQUIRE (n.workspace, n.{_provenance.IDENTITY_FIELD[label]}) IS UNIQUE",
    )
    for label in _provenance.PROVENANCE_LABELS
)

#: Las tres, en el orden en que se aplican. Tenerlas en UNA lista es lo que
#: permite que el arnes de calibracion y la suite las recorran sin copiar la
#: definicion: una sola fuente normativa, no dos que puedan divergir.
DURABLE_IDENTITY_CONSTRAINTS: tuple[tuple[str, str, str, str], ...] = (
    # (nombre, etiqueta, campo de identidad, DDL)
    ("entity", "Entity", "entity_id", ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER),
    (LABEL_ENTITY, LABEL_ENTITY, "entity_id", V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER),
    (LABEL_ASSERTION, LABEL_ASSERTION, "assertion_id",
     V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT_CYPHER),
)
#: DELIBERADAMENTE FUERA de la tupla de arriba. `viewer/tests/
#: test_neo4j_integration_authz.py::con_constraints` APLICA
#: `DURABLE_IDENTITY_CONSTRAINTS` entera y luego RETIRA solo las tres por
#: nombre; anadir aqui las de procedencia las dejaria puestas al salir --
#: exactamente el "una barrera que se queda puesta" que esa fixture existe
#: para evitar. Las aplica `bootstrap_writer_schema`, que es quien administra
#: la base de verdad.


# --- LO QUE `--apply` EXIGE ENCONTRAR PUESTO (EQUIPO 5A) -------------------
#
# EL DEFECTO QUE ESTE BLOQUE CIERRA
# --------------------------------------------------------------------------
# Todo lo de arriba estaba DEFINIDO y no INSTALADO. `SHOW CONSTRAINTS` sobre un
# grafo con un apply real completo devolvia CERO (solo los dos indices LOOKUP
# que Neo4j crea solo). `bootstrap_writer_schema` existia, pero ningun camino
# de operador lo llamaba: se exportaba y se importaba, nada mas. Y sobre esa
# propiedad PRESUPUESTA descansaba el argumento de que `FORGET_APPLIED` no era
# una fuga.
#
# La leccion, escrita donde se cometio: un fichero que declara una restriccion
# no es una restriccion. Solo `SHOW CONSTRAINTS` sabe cuales hay, asi que la
# comprobacion PREGUNTA AL SERVIDOR y no se cree este modulo.
REQUIRED_CONSTRAINT_NAMES: tuple[str, ...] = (
    APPLIED_OPERATION_CONSTRAINT,
    ENTITY_DURABLE_IDENTITY_CONSTRAINT,
    V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT,
    V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT,
) + tuple(
    f"v3_{label.lower()}_identidad_durable_unique"
    for label in _provenance.PROVENANCE_LABELS
)

REQUIRED_INDEX_NAMES: tuple[str, ...] = (
    ENTITY_PARTIDA_INDEX,
    ASSERTION_PARTIDA_INDEX,
)


#: Codigo estable del fallo de AUTORIZACION de esquema (RC2-02). Distinto de
#: «esquema incompleto» (faltan restricciones) y de «credencial inutilizable»
#: (el fichero del secreto no sirve): aqui el servidor autentico a la cuenta y
#: le nego una operacion de esquema.
SCHEMA_PRIVILEGE_MISSING = "SCHEMA_PRIVILEGE_MISSING"

#: Codigo de error de Neo4j cuando la cuenta autenticada no tiene un privilegio.
#: OJO: Neo4j usa este MISMO codigo para otras denegaciones (p. ej. falta de
#: `ACCESS` a la base). Por eso el mensaje dice QUE OPERACION denego el servidor
#: y cual es el privilegio que HABITUALMENTE falta, no que falte ese con certeza.
NEO4J_FORBIDDEN_CODE = "Neo.ClientError.Security.Forbidden"

#: Operaciones de esquema (lo que se envia al servidor) y el privilegio de
#: Neo4j 5 que habitualmente las habilita (`GRANT <privilegio> ON DATABASE`).
OP_SHOW_CONSTRAINTS = "SHOW CONSTRAINTS"
OP_SHOW_INDEXES = "SHOW INDEXES"
OP_CREATE_CONSTRAINT = "CREATE CONSTRAINT"
OP_CREATE_INDEX = "CREATE INDEX"
PRIVILEGE_SHOW_CONSTRAINT = "SHOW CONSTRAINT"
PRIVILEGE_SHOW_INDEX = "SHOW INDEX"
PRIVILEGE_CREATE_CONSTRAINT = "CREATE CONSTRAINT"
PRIVILEGE_CREATE_INDEX = "CREATE INDEX"
#: Operacion -> privilegio habitual. Una sola tabla: el mensaje y los tests la leen.
PRIVILEGIO_HABITUAL: dict[str, str] = {
    OP_SHOW_CONSTRAINTS: PRIVILEGE_SHOW_CONSTRAINT,
    OP_SHOW_INDEXES: PRIVILEGE_SHOW_INDEX,
    OP_CREATE_CONSTRAINT: PRIVILEGE_CREATE_CONSTRAINT,
    OP_CREATE_INDEX: PRIVILEGE_CREATE_INDEX,
}
#: Operaciones de LECTURA de esquema (las unicas que pide `verify`).
OPERACIONES_DE_LECTURA: tuple[str, ...] = (OP_SHOW_CONSTRAINTS, OP_SHOW_INDEXES)


class SchemaPrivilegeError(RuntimeError):
    """El servidor denego una operacion de esquema. Sin secretos ni texto del servidor.

    `operation` es lo que se envio y el servidor denego (dato observado);
    `privilege` es el privilegio que HABITUALMENTE la habilita (inferido, no
    observado: el mismo codigo de Neo4j cubre otras denegaciones).
    """

    code = SCHEMA_PRIVILEGE_MISSING

    def __init__(self, operation: str):
        self.operation = operation
        self.privilege = PRIVILEGIO_HABITUAL[operation]
        super().__init__(
            f"el servidor denego {operation} a la cuenta de conexion; el "
            f"privilegio que habitualmente falta es {self.privilege}"
        )


def is_forbidden(exc: BaseException) -> bool:
    """`True` si `exc` trae el codigo de denegacion de Neo4j. Solo el CODIGO.

    No se mira el nombre de la clase ni el texto: una excepcion cualquiera que
    se llame `Forbidden` no es una denegacion del servidor.
    """
    return getattr(exc, "code", None) == NEO4J_FORBIDDEN_CODE


# --- LAS TRES IDENTIDADES DE NEO4J: UNA SOLA AUTORIDAD (RC2-02) -------------
#: Privilegios EXACTOS de cada rol, en Cypher de administracion de Neo4j 5
#: Enterprise (`{db}` y `{role}` se sustituyen). Es una LISTA BLANCA: lo que no
#: esta aqui no se concede. `deploy/README.md` reproduce estos bloques y un
#: test exige igualdad exacta; la prueba contra Neo4j real crea los roles DE
#: AQUI (`viewer/tests/test_corte5_credencial_solo_lectura_neo4j_real.py`).
#:
#: * lector (worker): lee grafo y esquema. Ninguna escritura ni DDL.
#: * esquema (operador, `writer-schema ensure`): lista y crea restricciones e
#:   indices. Ninguna escritura de datos. Sin `DROP`: `GRANT INDEX` / `GRANT
#:   CONSTRAINT` sin `MANAGEMENT` incluirian borrar, por eso se nombran las
#:   capacidades una a una. MEDIDO contra Neo4j 5.26 Enterprise: en una base
#:   recien creada `CREATE CONSTRAINT` se DENIEGA si la cuenta no puede crear
#:   la etiqueta y el nombre de propiedad que la restriccion menciona y que aun
#:   no existen; de ahi `CREATE NEW NODE LABEL` y `CREATE NEW PROPERTY NAME`
#:   (no tipos de relacion: el esquema no los nombra).
#: * escritor (APPLY del panel y `writer`): lee y escribe datos, crea nombres
#:   nuevos (etiquetas, tipos, propiedades: `WRITE` no los incluye) y lista
#:   restricciones (el writer pregunta `SHOW CONSTRAINTS` antes de escribir y,
#:   si no puede, no escribe). Ningun DDL.
READER_ROLE_NAME = "s9k_observador"
SCHEMA_ROLE_NAME = "s9k_esquema"
WRITER_ROLE_NAME = "s9k_escritor"

READER_ROLE_PRIVILEGES: tuple[str, ...] = (
    "GRANT ACCESS ON DATABASE {db} TO {role}",
    "GRANT MATCH {*} ON GRAPH {db} NODES * TO {role}",
    "GRANT MATCH {*} ON GRAPH {db} RELATIONSHIPS * TO {role}",
    "GRANT SHOW CONSTRAINT ON DATABASE {db} TO {role}",
    "GRANT SHOW INDEX ON DATABASE {db} TO {role}",
)
SCHEMA_ROLE_PRIVILEGES: tuple[str, ...] = (
    "GRANT ACCESS ON DATABASE {db} TO {role}",
    "GRANT SHOW CONSTRAINT ON DATABASE {db} TO {role}",
    "GRANT SHOW INDEX ON DATABASE {db} TO {role}",
    "GRANT CREATE CONSTRAINT ON DATABASE {db} TO {role}",
    "GRANT CREATE INDEX ON DATABASE {db} TO {role}",
    "GRANT CREATE NEW NODE LABEL ON DATABASE {db} TO {role}",
    "GRANT CREATE NEW PROPERTY NAME ON DATABASE {db} TO {role}",
)
WRITER_ROLE_PRIVILEGES: tuple[str, ...] = (
    "GRANT ACCESS ON DATABASE {db} TO {role}",
    "GRANT MATCH {*} ON GRAPH {db} NODES * TO {role}",
    "GRANT MATCH {*} ON GRAPH {db} RELATIONSHIPS * TO {role}",
    "GRANT WRITE ON GRAPH {db} TO {role}",
    "GRANT NAME MANAGEMENT ON DATABASE {db} TO {role}",
    "GRANT SHOW CONSTRAINT ON DATABASE {db} TO {role}",
)

#: Rol -> el UNICO usuario documentado que lo recibe. El README se compara con
#: esto: conceder el rol de escritura a la cuenta lectora seria escritura.
READER_ROLE_USER = "s9k_worker_lector"
SCHEMA_ROLE_USER = "s9k_esquema_operador"
WRITER_ROLE_USER = "s9k_writer"
ROLE_USERS: dict[str, str] = {
    READER_ROLE_NAME: READER_ROLE_USER,
    SCHEMA_ROLE_NAME: SCHEMA_ROLE_USER,
    WRITER_ROLE_NAME: WRITER_ROLE_USER,
}

#: Rol -> privilegios. La autoridad que leen README, tests y fixture.
ROLE_PRIVILEGES: dict[str, tuple[str, ...]] = {
    READER_ROLE_NAME: READER_ROLE_PRIVILEGES,
    SCHEMA_ROLE_NAME: SCHEMA_ROLE_PRIVILEGES,
    WRITER_ROLE_NAME: WRITER_ROLE_PRIVILEGES,
}


def role_grants(canonical: str, role: str | None = None, db: str = "neo4j") -> list[str]:
    """Las sentencias GRANT del rol `canonical`, emitidas para `role` y `db`."""
    destino = role or canonical
    return [
        g.replace("{db}", db).replace("{role}", destino)
        for g in ROLE_PRIVILEGES[canonical]
    ]


def reader_role_grants(role: str = READER_ROLE_NAME, db: str = "neo4j") -> list[str]:
    """Las sentencias GRANT del rol lector, con rol y base ya sustituidos."""
    return role_grants(READER_ROLE_NAME, role, db)


def _show(driver: Any, cypher: str, operation: str) -> set[str]:
    try:
        with driver.session() as session:
            return {
                row["name"] for row in session.run(cypher) if row.get("name")
            }
    except Exception as exc:
        if is_forbidden(exc):
            raise SchemaPrivilegeError(operation) from exc
        raise


def observed_constraint_names(driver: Any) -> set[str]:
    """Los nombres que el SERVIDOR dice tener. Observado, no presupuesto."""
    return _show(
        driver, "SHOW CONSTRAINTS YIELD name RETURN name", OP_SHOW_CONSTRAINTS
    )


def observed_index_names(driver: Any) -> set[str]:
    return _show(driver, "SHOW INDEXES YIELD name RETURN name", OP_SHOW_INDEXES)


def missing_required_constraints(driver: Any) -> list[str]:
    """Restricciones requeridas que NO estan puestas, en orden estable.

    Un fallo de lectura NO se traga: si no se puede saber que hay, no se
    puede afirmar que esta todo, y quien llama debe fallar cerrado.
    """
    presentes = observed_constraint_names(driver)
    return [n for n in REQUIRED_CONSTRAINT_NAMES if n not in presentes]


def bootstrap_writer_schema(driver: Any) -> None:
    """Crea de forma idempotente las restricciones e indices requeridos.

    Todo el DDL es `IF NOT EXISTS`. MEDIDO contra Neo4j 5.26 Enterprise: sobre
    un objeto que YA existe el servidor no deniega a una cuenta sin `CREATE`
    (no hay nada que crear). Lo que una cuenta sin privilegio NO puede es
    crear lo que FALTA: esa denegacion sale como `SchemaPrivilegeError`
    nombrando la operacion denegada (`CREATE CONSTRAINT` o `CREATE INDEX`),
    no como fallo generico. Lo ya creado antes de la denegacion queda creado:
    quien llama no debe afirmar «no se creo nada», sino volver a mirar.
    """
    pasos: list[tuple[str, str]] = [
        (OP_CREATE_CONSTRAINT, APPLIED_OPERATION_CONSTRAINT_CYPHER),
        (OP_CREATE_INDEX, ENTITY_PARTIDA_INDEX_CYPHER),
        (OP_CREATE_INDEX, ASSERTION_PARTIDA_INDEX_CYPHER),
    ]
    pasos += [(OP_CREATE_CONSTRAINT, ddl) for _, _, _, ddl in DURABLE_IDENTITY_CONSTRAINTS]
    pasos += [(OP_CREATE_CONSTRAINT, ddl) for _, _, _, ddl in PROVENANCE_IDENTITY_CONSTRAINTS]
    with driver.session() as session:
        for operacion, ddl in pasos:
            try:
                session.run(ddl).consume()
            except Exception as exc:
                if is_forbidden(exc):
                    raise SchemaPrivilegeError(operacion) from exc
                raise


__all__ = [
    "SCHEMA_PRIVILEGE_MISSING",
    "SchemaPrivilegeError",
    "is_forbidden",
    "NEO4J_FORBIDDEN_CODE",
    "OP_SHOW_CONSTRAINTS",
    "OP_SHOW_INDEXES",
    "OP_CREATE_CONSTRAINT",
    "OP_CREATE_INDEX",
    "PRIVILEGIO_HABITUAL",
    "OPERACIONES_DE_LECTURA",
    "READER_ROLE_NAME",
    "SCHEMA_ROLE_NAME",
    "WRITER_ROLE_NAME",
    "READER_ROLE_PRIVILEGES",
    "SCHEMA_ROLE_PRIVILEGES",
    "WRITER_ROLE_PRIVILEGES",
    "ROLE_PRIVILEGES",
    "ROLE_USERS",
    "READER_ROLE_USER",
    "SCHEMA_ROLE_USER",
    "WRITER_ROLE_USER",
    "role_grants",
    "reader_role_grants",
    "APPLIED_OPERATION_CONSTRAINT",
    "DURABLE_IDENTITY_CONSTRAINTS",
    "PROVENANCE_IDENTITY_CONSTRAINTS",
    "ENTITY_DURABLE_IDENTITY_CONSTRAINT",
    "ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER",
    "V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT",
    "V3_ENTITY_DURABLE_IDENTITY_CONSTRAINT_CYPHER",
    "V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT",
    "V3_ASSERTION_DURABLE_IDENTITY_CONSTRAINT_CYPHER",
    "APPLIED_OPERATION_CONSTRAINT_CYPHER",
    "ENTITY_PARTIDA_INDEX",
    "ENTITY_PARTIDA_INDEX_CYPHER",
    "ASSERTION_PARTIDA_INDEX",
    "ASSERTION_PARTIDA_INDEX_CYPHER",
    "SCHEMA_VERSION",
    "bootstrap_writer_schema",
    "REQUIRED_CONSTRAINT_NAMES",
    "REQUIRED_INDEX_NAMES",
    "observed_constraint_names",
    "observed_index_names",
    "missing_required_constraints",
]
