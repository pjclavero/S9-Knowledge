# -*- coding: utf-8 -*-
"""Codigos de rechazo del writer. Un rechazo sin codigo no existe.

Tres familias, por el orden en que se evaluan:

  ``PLAN_*``  admision — propiedades del documento; se evaluan SIEMPRE, tambien
              en dry-run, porque un plan inadmisible no debe ni simularse.
  ``GATE_*``  gate de operador — las nueve condiciones que exige una escritura
              real. Solo bloquean cuando se pide APPLY: el dry-run es seguro por
              construccion y no necesita permiso.
  ``EXEC_*``  ejecucion — lo que solo se sabe leyendo el grafo (concurrencia
              optimista, payload inejecutable, fallo del driver).

Los codigos son ESTABLES: entran en el registro de auditoria y en la tabla de
`docs/v3/09-writer.md`. Renombrar uno rompe el historico.
"""
from __future__ import annotations

# --- Admision -------------------------------------------------------------
#: El documento no valida contra el contrato congelado (incluye plan_hash,
#: decision_hash e idempotency_key recalculados por el validador).
PLAN_CONTRACT_INVALID = "PLAN_CONTRACT_INVALID"
#: `contract_version` mayor no soportada por este writer.
PLAN_CONTRACT_VERSION_UNSUPPORTED = "PLAN_CONTRACT_VERSION_UNSUPPORTED"
#: `local_approval.approved` no es true.
PLAN_NOT_APPROVED = "PLAN_NOT_APPROVED"
#: El firmante declarado no es el motor local.
PLAN_NOT_SIGNED_LOCALLY = "PLAN_NOT_SIGNED_LOCALLY"
#: La cadena de validadores esta vacia o tiene alguna entrada que no es PASS.
PLAN_VALIDATOR_CHAIN_NOT_PASS = "PLAN_VALIDATOR_CHAIN_NOT_PASS"
#: `plan_hash` o `decision_hash` no corresponden al contenido (plan manipulado).
PLAN_SIGNATURE_MISMATCH = "PLAN_SIGNATURE_MISMATCH"
#: Alguna `idempotency_key` no deriva de la operacion.
PLAN_IDEMPOTENCY_KEY_UNDERIVED = "PLAN_IDEMPOTENCY_KEY_UNDERIVED"
#: `expires_at` ya paso segun el reloj inyectado.
PLAN_EXPIRED = "PLAN_EXPIRED"
#: `expires_at` no es una fecha ISO-8601 UTC legible.
PLAN_EXPIRY_UNREADABLE = "PLAN_EXPIRY_UNREADABLE"
#: El workspace del plan no es el del writer (R3: un writer por workspace).
PLAN_WORKSPACE_MISMATCH = "PLAN_WORKSPACE_MISMATCH"
#: El `snapshot_id` del plan no es el snapshot vigente declarado (R2).
PLAN_SNAPSHOT_STALE = "PLAN_SNAPSHOT_STALE"
#: El operador no declaro ningun snapshot vigente contra el que contrastar.
PLAN_SNAPSHOT_UNDECLARED = "PLAN_SNAPSHOT_UNDECLARED"
#: Plan aprobado sin operaciones: no hay nada que escribir.
PLAN_NO_OPERATIONS = "PLAN_NO_OPERATIONS"
#: M3 (docs/v3/49 §2.4, Invariante 2): el ambito declarado por el plan
#: (`partida_id` raiz + bloque `scope`) es internamente incoherente, o cruza
#: capa juego/partida de forma indebida. Error duro, nunca warning: un plan
#: cuyo ambito no se sostiene a si mismo no se admite, ni siquiera a dry-run.
PLAN_SCOPE_CROSS_PARTIDA = "PLAN_SCOPE_CROSS_PARTIDA"
#: M4 (docs/v3/49 §2.5): una operacion CREATE_ASSERTION declara
#: `local_override_of` en su payload pero el plan entero es de capa juego
#: (sin `partida_id` efectivo). Solo una PARTIDA puede declarar una
#: divergencia local -- error duro, estructural, sin tocar Neo4j.
PLAN_LOCAL_OVERRIDE_FROM_GAME_LAYER = "PLAN_LOCAL_OVERRIDE_FROM_GAME_LAYER"

#: Orden de evaluacion de la admision (documentado y probado).
ADMISSION_CODES = (
    PLAN_CONTRACT_INVALID,
    PLAN_CONTRACT_VERSION_UNSUPPORTED,
    PLAN_NOT_APPROVED,
    PLAN_NOT_SIGNED_LOCALLY,
    PLAN_VALIDATOR_CHAIN_NOT_PASS,
    PLAN_SIGNATURE_MISMATCH,
    PLAN_IDEMPOTENCY_KEY_UNDERIVED,
    PLAN_EXPIRY_UNREADABLE,
    PLAN_EXPIRED,
    PLAN_WORKSPACE_MISMATCH,
    PLAN_SCOPE_CROSS_PARTIDA,
    PLAN_LOCAL_OVERRIDE_FROM_GAME_LAYER,
    PLAN_SNAPSHOT_UNDECLARED,
    PLAN_SNAPSHOT_STALE,
    PLAN_NO_OPERATIONS,
)

# --- Gate de operador (9 condiciones) -------------------------------------
#: `S9K_ALLOW_REAL_INGEST` no vale exactamente "1".
GATE_ENV_NOT_ALLOWED = "GATE_ENV_NOT_ALLOWED"
#: No se pidio APPLY explicitamente. El modo por defecto es dry-run.
GATE_APPLY_NOT_REQUESTED = "GATE_APPLY_NOT_REQUESTED"
#: Falta `operator_id`.
GATE_OPERATOR_MISSING = "GATE_OPERATOR_MISSING"
#: `operator_id` presente pero con forma no admisible.
GATE_OPERATOR_INVALID = "GATE_OPERATOR_INVALID"
#: El operador no confirmo el `plan_hash`, o el que confirmo no coincide.
GATE_PLAN_HASH_NOT_CONFIRMED = "GATE_PLAN_HASH_NOT_CONFIRMED"
#: El plan trae mas operaciones que el limite configurado.
GATE_OPERATION_LIMIT_EXCEEDED = "GATE_OPERATION_LIMIT_EXCEEDED"
#: `S9K_WRITER_WORKSPACE` ausente: el workspace no se declaro dos veces.
GATE_WORKSPACE_NOT_DECLARED = "GATE_WORKSPACE_NOT_DECLARED"
#: El workspace del entorno y el del argumento no coinciden.
GATE_WORKSPACE_DECLARATION_MISMATCH = "GATE_WORKSPACE_DECLARATION_MISMATCH"
#: No hay registro de auditoria utilizable: sin rastro no se escribe.
GATE_AUDIT_UNAVAILABLE = "GATE_AUDIT_UNAVAILABLE"

#: Las nueve condiciones del gate, en orden de evaluacion.
GATE_CODES = (
    GATE_ENV_NOT_ALLOWED,
    GATE_APPLY_NOT_REQUESTED,
    GATE_OPERATOR_MISSING,
    GATE_OPERATOR_INVALID,
    GATE_PLAN_HASH_NOT_CONFIRMED,
    GATE_OPERATION_LIMIT_EXCEEDED,
    GATE_WORKSPACE_NOT_DECLARED,
    GATE_WORKSPACE_DECLARATION_MISMATCH,
    GATE_AUDIT_UNAVAILABLE,
)

# --- Ejecucion ------------------------------------------------------------
#: La version leida del destino no es la esperada (concurrencia optimista).
EXEC_VERSION_MISMATCH = "EXEC_VERSION_MISMATCH"
#: El hash de estado leido del destino no es el esperado.
EXEC_HASH_MISMATCH = "EXEC_HASH_MISMATCH"
#: La operacion apunta a algo que no existe en el grafo.
EXEC_TARGET_MISSING = "EXEC_TARGET_MISSING"
#: La operacion crea algo que ya existe con esa identidad (CREATE-only estricto).
EXEC_TARGET_ALREADY_EXISTS = "EXEC_TARGET_ALREADY_EXISTS"
#: M3 (docs/v3/49 §2.4): el objetivo existe, pero en OTRO ambito de partida
#: que el declarado por el plan. Drift/carrera detectado en lectura, no en
#: admision: aborta el plan entero, nunca una aplicacion parcial.
EXEC_SCOPE_MISMATCH = "EXEC_SCOPE_MISMATCH"

#: RC2-05 (H3). Una arista anclada al `CREATE_ENTITY` del plan (sin version
#: esperada) cuyo alta NO se ejecuto en este apply porque ya estaba aplicada
#: (no-op por clave de idempotencia): el nodo pudo cambiar y no hay estado
#: esperado contra el que comprobarlo. Aborta el plan entero.
EXEC_ANCHOR_NOT_CREATED_HERE = "EXEC_ANCHOR_NOT_CREATED_HERE"

#: T2 -- contenido de partida sin sesion de revelacion declarada, o con una
#: invalida. Tiene codigo propio porque salir como EXEC_DRIVER_FAILURE es un
#: diagnostico enganoso: no ha fallado el driver, ha faltado una declaracion.
EXEC_REVELACION_NO_DECLARADA = "EXEC_REVELACION_NO_DECLARADA"
#: EQUIPO 5A. Las restricciones que el writer da por instaladas NO estan en el
#: servidor. Fail-closed ANTES de escribir: sin ellas, la unicidad de
#: `(workspace, entity_id)` y la de `(workspace, idempotency_key)` son una
#: creencia de este repo, no una propiedad del grafo -- y sobre esa creencia
#: descansaban argumentos de seguridad ya escritos. Se comprueba preguntando
#: al servidor con `SHOW CONSTRAINTS`, no leyendo `schema.py`.
#:
#: NO es un gate: no juzga permisos ni intencion del operador. Es una
#: PRECONDICION FISICA del grafo, del mismo genero que `EXEC_TARGET_MISSING`.
#: Se sale de ella con el mando de esquema (`writer/schema_cli.py ensure`),
#: no con una autorizacion.
EXEC_SCHEMA_CONSTRAINTS_MISSING = "EXEC_SCHEMA_CONSTRAINTS_MISSING"
#: Tipo de operacion no soportado por este writer.
EXEC_UNSUPPORTED_OPERATION = "EXEC_UNSUPPORTED_OPERATION"
#: El payload no permite construir una escritura segura (campos, tipos, tokens).
EXEC_UNSUPPORTED_PAYLOAD = "EXEC_UNSUPPORTED_PAYLOAD"
#: Cierre de vigencia sin `reason_code` (R1 del ledger).
EXEC_REASON_CODE_MISSING = "EXEC_REASON_CODE_MISSING"
#: El driver fallo. El plan entero se aborta.
EXEC_DRIVER_FAILURE = "EXEC_DRIVER_FAILURE"
#: La misma clave del workspace pertenece a otro plan u operación.
EXEC_IDEMPOTENCY_CONFLICT = "EXEC_IDEMPOTENCY_CONFLICT"
#: Guardia interna: la consulta generada contenia una construccion destructiva.
EXEC_DESTRUCTIVE_QUERY_BLOCKED = "EXEC_DESTRUCTIVE_QUERY_BLOCKED"
#: M4 (docs/v3/49 §2.5): una operacion CREATE_ASSERTION con `local_override_of`
#: apunta a un `assertion_id` que no existe en NINGUN ambito de este workspace.
EXEC_LOCAL_OVERRIDE_TARGET_MISSING = "EXEC_LOCAL_OVERRIDE_TARGET_MISSING"
#: M4: el `assertion_id` apuntado por `local_override_of` existe, pero NO es
#: de capa juego (`partida_id IS NULL`) -- pertenece a una partida (la propia
#: u otra). Cubre a la vez "partida->juego indebido" (el objetivo es de
#: partida, no de juego) y "cruce cross-partida" (el objetivo es de OTRA
#: partida): en ambos casos el objetivo no es capa juego, mismo codigo.
EXEC_LOCAL_OVERRIDE_TARGET_NOT_GAME_LAYER = "EXEC_LOCAL_OVERRIDE_TARGET_NOT_GAME_LAYER"
#: M4: `local_override_of` presente sin el `reason_code` canonico
#: `LOCAL_DIVERGENCE` (R1 del ledger, catalogo compartido con
#: `ledger.supersession.CANONICAL_REASONS[ASSERT]`).
EXEC_LOCAL_OVERRIDE_REASON_INVALID = "EXEC_LOCAL_OVERRIDE_REASON_INVALID"
#: M4 (rework): la MISMA partida ya declaro una divergencia local sobre ese
#: mismo hecho de capa juego. Unicidad estricta `(workspace, partida_id,
#: local_override_of)`: el segundo intento es un CONFLICTO, no una fusion ni
#: una cadena -- mismo criterio CREATE-only que `EXEC_TARGET_ALREADY_EXISTS`.
EXEC_LOCAL_OVERRIDE_ALREADY_DECLARED = "EXEC_LOCAL_OVERRIDE_ALREADY_DECLARED"

# --- Auditoria ------------------------------------------------------------
#: El sink se declaro disponible pero `append` fallo. No impide que lo ya
#: aplicado este aplicado: avisa de que se aplico SIN dejar esa linea de rastro.
AUDIT_APPEND_FAILED = "AUDIT_APPEND_FAILED"

AUDIT_CODES = (AUDIT_APPEND_FAILED,)

EXECUTION_CODES = (
    EXEC_VERSION_MISMATCH,
    EXEC_HASH_MISMATCH,
    EXEC_TARGET_MISSING,
    EXEC_TARGET_ALREADY_EXISTS,
    EXEC_SCOPE_MISMATCH,
    EXEC_ANCHOR_NOT_CREATED_HERE,
    EXEC_SCHEMA_CONSTRAINTS_MISSING,
    EXEC_UNSUPPORTED_OPERATION,
    EXEC_UNSUPPORTED_PAYLOAD,
    EXEC_REASON_CODE_MISSING,
    EXEC_DRIVER_FAILURE,
    EXEC_IDEMPOTENCY_CONFLICT,
    EXEC_DESTRUCTIVE_QUERY_BLOCKED,
    EXEC_LOCAL_OVERRIDE_TARGET_MISSING,
    EXEC_LOCAL_OVERRIDE_TARGET_NOT_GAME_LAYER,
    EXEC_LOCAL_OVERRIDE_REASON_INVALID,
    EXEC_LOCAL_OVERRIDE_ALREADY_DECLARED,
)

# --- Marcas de revision ---------------------------------------------------
# NO son rechazos: viajan en el RESULTADO de una escritura que SI se aplico,
# para que la auditoria pueda encontrarlas sin conocer la forma interna del
# grafo (sin tener que buscar `local_override_of IS NOT NULL`).
#: M4 (rework): la operacion escribio una divergencia local del lore. No
#: bloquea nada -- el circuito de aprobacion humana es M5; esto es solo la
#: senal explicita y consultable de que hay algo que un humano debe revisar.
LOCAL_DIVERGENCE_PENDING_REVIEW = "LOCAL_DIVERGENCE_PENDING_REVIEW"

REVIEW_MARK_CODES = (LOCAL_DIVERGENCE_PENDING_REVIEW,)

# --- Verdad del desenlace --------------------------------------------------
#: Una operacion se declaro NO-OP («esta clave ya se aplico») pero en el grafo
#: no queda NADA con esa `idempotency_key`: la marca de aplicacion sobrevivio a
#: un borrado del conocimiento que sostenia. Un APPLY que devolviese
#: APPLIED/rc=0 en ese estado estaria afirmando que el conocimiento esta,
#: cuando no esta. No es un gate: se mide DESPUES de la transaccion y no impide
#: ninguna escritura; solo impide MENTIR sobre el resultado.
EXEC_NOOP_WITHOUT_GRAPH_EVIDENCE = "EXEC_NOOP_WITHOUT_GRAPH_EVIDENCE"
#: El rollback dejo residuos de la operacion que decia deshacer.
ROLLBACK_RESIDUE = "ROLLBACK_RESIDUE"
#: Un nodo de procedencia NO se borro porque sigue sostiendo conocimiento vivo.
#: Es conservacion deliberada, y se declara: forma parte de lo que ese apply
#: creo y que este rollback NO revierte.
ROLLBACK_RETAINED_SHARED = "ROLLBACK_RETAINED_SHARED"

TRUTH_CODES = (
    EXEC_NOOP_WITHOUT_GRAPH_EVIDENCE,
    ROLLBACK_RESIDUE,
    ROLLBACK_RETAINED_SHARED,
)

# --- Ruta de operador ------------------------------------------------------
#: El APPLY se pidio sin declarar como llegar al servidor (URI, usuario o el
#: CAMINO del fichero con la contrasena). Falla CERRADO: no se degrada a
#: dry-run, que seria decirle "ok" a quien pidio escribir.
CLI_DRIVER_CONFIG_MISSING = "CLI_DRIVER_CONFIG_MISSING"

#: Un fichero de rollback que YA existia iba a ser pisado por un documento sin
#: instrucciones (el no-op idempotente devuelve `instructions: []`). Repetir un
#: apply inocuo destruiria la unica poliza de recuperacion, asi que NO se pisa y
#: se dice. La poliza vieja queda intacta.
CLI_ROLLBACK_OUT_PRESERVED = "CLI_ROLLBACK_OUT_PRESERVED"
#: El operador pidio olvidar claves aplicadas y el almacen las retiro.
CLI_APPLIED_KEYS_FORGOTTEN = "CLI_APPLIED_KEYS_FORGOTTEN"

# --- Mando de reversion (`cli_rollback`) -----------------------------------
#: La reversion se pidio sin la declaracion de operador que exige el APPLY
#: (`S9K_ALLOW_REAL_INGEST=1` y `S9K_WRITER_WORKSPACE`). No se degrada a
#: dry-run silencioso: se dice que esta BLOQUEADA y el rc no es 0.
CLI_ROLLBACK_NOT_AUTHORIZED = "CLI_ROLLBACK_NOT_AUTHORIZED"
#: El `workspace` del documento no es el que el operador declaro en la linea de
#: mando. Borrar en otro workspace del que se autorizo es exactamente lo que la
#: doble declaracion existe para impedir.
CLI_ROLLBACK_WORKSPACE_MISMATCH = "CLI_ROLLBACK_WORKSPACE_MISMATCH"
#: La reversion se ejecuto y NO quedo nada: ni residuos ni instrucciones sin
#: revertir. Es el unico desenlace que puede salir con rc=0.
CLI_ROLLBACK_COMPLETE = "CLI_ROLLBACK_COMPLETE"
#: La reversion se ejecuto y quedo algo: residuos en el grafo, procedencia
#: conservada por compartida, o instrucciones no reconstruibles. El desenlace
#: humano lo dice y el rc NO es 0.
CLI_ROLLBACK_INCOMPLETE = "CLI_ROLLBACK_INCOMPLETE"
#: Simulacion: se leyo el documento y se enumero lo que haria. No toco nada.
CLI_ROLLBACK_DRY_RUN = "CLI_ROLLBACK_DRY_RUN"
#: El fichero del secreto no se pudo usar: no existe, esta vacio, o es legible
#: por el grupo u otros (0600 obligatorio). Codigo ESTABLE, para que nadie
#: tenga que reconocer este fallo leyendo la redaccion del mensaje. El mensaje
#: nunca lleva el secreto.
CLI_SECRET_FILE_UNUSABLE = "CLI_SECRET_FILE_UNUSABLE"

CLI_CODES = (
    CLI_DRIVER_CONFIG_MISSING,
    CLI_ROLLBACK_OUT_PRESERVED,
    CLI_APPLIED_KEYS_FORGOTTEN,
    CLI_ROLLBACK_NOT_AUTHORIZED,
    CLI_ROLLBACK_WORKSPACE_MISMATCH,
    CLI_ROLLBACK_COMPLETE,
    CLI_ROLLBACK_INCOMPLETE,
    CLI_ROLLBACK_DRY_RUN,
    CLI_SECRET_FILE_UNUSABLE,
)

ALL_CODES = (
    ADMISSION_CODES + GATE_CODES + AUDIT_CODES + EXECUTION_CODES
    + TRUTH_CODES + CLI_CODES
)

__all__ = [
    "ADMISSION_CODES",
    "GATE_CODES",
    "AUDIT_CODES",
    "EXECUTION_CODES",
    "TRUTH_CODES",
    "CLI_CODES",
    "REVIEW_MARK_CODES",
    "ALL_CODES",
] + [c for c in ALL_CODES] + [c for c in REVIEW_MARK_CODES]
