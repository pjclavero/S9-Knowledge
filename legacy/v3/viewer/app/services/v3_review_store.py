"""Multiprocess-safe SQLite authority for the V3 human-review workflow."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator


log = logging.getLogger(__name__)


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


SCHEMA = """
CREATE TABLE IF NOT EXISTS human_decisions (
  decision_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  proposal_id TEXT NOT NULL,
  request_id TEXT NOT NULL,
  record_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (workspace, request_id)
);
CREATE TABLE IF NOT EXISTS decision_audit (
  audit_seq INTEGER PRIMARY KEY AUTOINCREMENT,
  workspace TEXT NOT NULL,
  event_type TEXT NOT NULL,
  event_json TEXT NOT NULL,
  previous_hash TEXT,
  record_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS glossary_outbox (
  event_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  decision_id TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  processed_at TEXT,
  last_error TEXT,
  UNIQUE (workspace, decision_id)
);
CREATE TABLE IF NOT EXISTS glossary_candidates (
  workspace TEXT NOT NULL,
  candidate_id TEXT NOT NULL,
  candidate_json TEXT NOT NULL,
  candidate_hash TEXT NOT NULL,
  PRIMARY KEY (workspace, candidate_id)
);
CREATE TABLE IF NOT EXISTS sealed_plans (
  plan_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL,
  job_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  state TEXT NOT NULL,
  plan_json TEXT NOT NULL,
  plan_hash TEXT NOT NULL,
  decision_ids_json TEXT NOT NULL,
  proposal_ids_json TEXT NOT NULL,
  sealed_at TEXT NOT NULL,
  applied_at TEXT,
  apply_id TEXT,
  applied_operations INTEGER,
  apply_notes_json TEXT,
  provenance_json TEXT,
  altas_omitidas_json TEXT,
  projections_omitted_json TEXT,
  rollback_json TEXT,
  state_before_rollback TEXT,
  rolled_back_at TEXT,
  rollback_outcome_json TEXT,
  rollback_claimed_at TEXT,
  latido_at TEXT,
  reserva_token TEXT,

  existing_entities_json TEXT,
  insumos_json TEXT,
  UNIQUE (workspace, job_id, revision)
);
CREATE TABLE IF NOT EXISTS entity_altas (
  workspace TEXT NOT NULL,
  job_id TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  entity_type TEXT,
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  PRIMARY KEY (workspace, job_id, entity_id)
);
CREATE TABLE IF NOT EXISTS entity_enlaces (
  workspace TEXT NOT NULL,
  job_id TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  PRIMARY KEY (workspace, job_id, entity_id)
);
CREATE TABLE IF NOT EXISTS politica_ajustes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  clave TEXT NOT NULL,
  valor TEXT NOT NULL,
  quien TEXT NOT NULL,
  cuando TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS aceptacion_corridas (
  workspace TEXT NOT NULL,
  job_id TEXT NOT NULL,
  politica TEXT NOT NULL,
  estado TEXT NOT NULL,
  resumen_json TEXT,
  reclamada_at TEXT NOT NULL,
  procesada_at TEXT,
  PRIMARY KEY (workspace, job_id)
);
CREATE TABLE IF NOT EXISTS aceptacion_excepciones (
  workspace TEXT NOT NULL,
  job_id TEXT NOT NULL,
  proposal_id TEXT NOT NULL,
  grupo TEXT NOT NULL,
  etiqueta TEXT NOT NULL,
  motivos_json TEXT NOT NULL,
  PRIMARY KEY (workspace, job_id, proposal_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sealed_plan_vigente
  ON sealed_plans(workspace, job_id) WHERE state='sealed';
CREATE INDEX IF NOT EXISTS idx_sealed_plan_por_corrida
  ON sealed_plans(workspace, job_id, revision);
CREATE INDEX IF NOT EXISTS idx_review_active
  ON human_decisions(workspace, proposal_id, created_at);
CREATE INDEX IF NOT EXISTS idx_glossary_pending
  ON glossary_outbox(workspace, processed_at);
"""


def active_decision_ids(records: list, workspace: str) -> list[str]:
    """`decision_id` ACTIVOS de un workspace. LA derivación, sobre registros.

    POR QUÉ ES UNA FUNCIÓN PURA Y NO UN MÉTODO QUE LEE
    --------------------------------------------------
    B1. El sellado construía el plan con las decisiones leídas en t1 y pasaba
    como esperadas una SEGUNDA lectura en t2, en otra conexión. La guarda
    comparaba t2 contra t3 y NUNCA t1 contra t3, así que un cambio de decisión
    entre t1 y t2 era INVISIBLE: medido por el camino del producto, registrar
    un `REJECT` en esa ventana dejaba el plan `sealed` con la afirmación que el
    operador acababa de RECHAZAR, sin `SEAL_CONFLICT`. Y no hacía falta nada
    exótico: un admin sellando mientras alguien decide en `/panel/review` es el
    uso normal.

    Con la derivación aquí, el servicio la aplica a LA MISMA lista de registros
    con la que construyó el plan, y lo que la transacción compara es t1 contra
    t3. Que sea una sola definición es lo que impide que las dos lecturas usen
    semánticas distintas y produzcan conflictos fantasma o, peor, silencios.

    Semántica, idéntica a `_active_decisions` en `v3_review`: la última por
    propuesta gana, una supersedida no cuenta, y un `undo` devuelve la
    propuesta a pendiente.
    """
    ultima: dict[str, Any] = {}
    supersedidas: set[str] = set()
    for record in records:
        if str(record.get("workspace") or "") != workspace:
            continue
        if record.get("supersedes_decision_id"):
            supersedidas.add(str(record["supersedes_decision_id"]))
        identificador = str((record.get("proposal") or {}).get("proposal_id") or "")
        if identificador:
            ultima[identificador] = record
    activas = {
        str(record.get("decision_id") or "")
        for record in ultima.values()
        if str(record.get("decision_id") or "") not in supersedidas
        and not (record.get("correction") or {}).get("undo")
    }
    activas.discard("")
    return sorted(activas)


class AuditChainBroken(RuntimeError):
    """La cadena de auditoría del workspace no verifica.

    FALLA CERRADO: no se sella. Si el registro encadenado que sostiene la
    procedencia está roto, lo que se escriba encima no es auditable.
    """


class SealConflict(RuntimeError):
    """Las decisiones cambiaron entre leerlas y sellar el plan.

    FALLA CERRADO: no se sella nada. Sellar de todos modos produciría un plan
    que dice ser el snapshot de unas decisiones y es el de otras.
    """


def _review_paths():
    """El resolvedor CANONICO del motor (`knowledge_v3.review_paths`).

    Mismo puente que `app.services.v3_review._engine_review_paths` (visor ->
    motor por `sys.path`, nunca `app.*`); se repite aqui y no se importa de
    `v3_review` porque ese modulo importa este. Solo se llama al abrir con
    ``crear=False``: la herramienta de despliegue, que carga este fichero por
    ruta y abre con ``crear=True``, no lo necesita.
    """
    motor = Path(__file__).resolve().parents[3] / "data-engine" / "app"
    if str(motor) not in sys.path:
        sys.path.insert(0, str(motor))
    from knowledge_v3 import review_paths  # type: ignore  # noqa: PLC0415
    return review_paths


class SQLiteReviewStore:
    """Short SQLite transactions with WAL and database-enforced uniqueness."""

    def __init__(self, path: Path, *, crear: bool = True):
        """Abre el almacén.

        ``crear=True`` (defecto: costura de tests y herramienta de DESPLIEGUE,
        que es quien crea el fichero canónico) crea directorio y fichero si
        faltan. ``crear=False`` es el modo RUNTIME con la ruta declarada
        (C1 · H-04): NO hace `mkdir`, abre con ``mode=rw`` (SQLite no puede
        crear el fichero) y levanta si no existe. El runtime consume; no crea.
        """
        self.path = path
        self._crear = crear
        if crear:
            path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(60):
            try:
                with self.connection() as connection:
                    connection.execute("PRAGMA journal_mode=WAL")
                    connection.executescript(SCHEMA)
                    self._migrar(connection)
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 59:
                    raise
                time.sleep(0.05)

    #: Columnas que se ANADEN a una base ya creada. `CREATE TABLE IF NOT
    #: EXISTS` no las pone en una tabla que ya existe: sin esto, un despliegue
    #: con almacen previo arrancaba sin la columna y el primer `INSERT` la
    #: reventaba en produccion, no aqui. Es una lista, no un `try/except`
    #: suelto, para que anadir la siguiente no sea inventarse el patron otra
    #: vez.
    _COLUMNAS_ANADIDAS = (
        ("sealed_plans", "provenance_json", "TEXT"),
        # LAS ALTAS APROBADAS QUE EL PLAN NO TRAE, CON SU MOTIVO.
        #
        # Se persiste con el plan, y no se recalcula al pintar, por la misma
        # razon que el resto del sellado: el motivo se decidio con las
        # propuestas y las aprobaciones de ESE instante, y recalcularlo mas
        # tarde podria dar otro --o ninguno-- sobre un almacen que ha
        # cambiado. Sin esta columna el dato existia, `sellar()` lo devolvia,
        # y no tenia ni un consumidor: el operador aprobaba seis altas, dos
        # llegaban al plan y el acuse no decia una palabra de las otras
        # cuatro. Eso es falsa confirmacion, no una omision menor.
        ("sealed_plans", "altas_omitidas_json", "TEXT"),
        # RC2-05 (H7). LAS RELACIONES APROBADAS QUE EL PLAN NO PROYECTA, con su
        # codigo. Se persiste con el plan por la misma razon que las altas
        # omitidas: antes solo iba al log y al acuse del sellado, y un plan
        # `applied` no decia que le faltaba una arista que el operador aprobo.
        ("sealed_plans", "projections_omitted_json", "TEXT"),
        # G-1 (H-14). DESHACER DESDE LA WEB. El documento de reversion que el
        # writer emite al aplicar (`salida.rollback`) moria en memoria: el panel
        # aplicaba y no podia deshacer. Se guarda con el plan, en la MISMA
        # transaccion que cierra el apply. Es una LISTA: un apply parcial que se
        # reconcilia escribe dos veces, y cada vez el writer documenta solo lo
        # que escribio en esa pasada.
        ("sealed_plans", "rollback_json", "TEXT"),
        # El estado al que se vuelve si la reversion no termina limpia (para
        # poder reintentarla), el momento en que se deshizo, y el acta del
        # ULTIMO intento, que es lo que la pantalla cuenta.
        ("sealed_plans", "state_before_rollback", "TEXT"),
        ("sealed_plans", "rolled_back_at", "TEXT"),
        ("sealed_plans", "rollback_outcome_json", "TEXT"),
        # Cuando se tomo para deshacer: es lo que permite dar por interrumpida
        # una reversion que se quedo en `rolling_back` (el proceso murio).
        ("sealed_plans", "rollback_claimed_at", "TEXT"),
        # El LATIDO de quien tiene la reserva (`applying` / `rolling_back`): una
        # reserva esta VIVA solo si su latido es reciente. Y el TOKEN de la
        # reserva de deshacer: el desenlace solo se escribe sobre la reserva
        # que lo produjo (revision de #310).
        ("sealed_plans", "latido_at", "TEXT"),
        ("sealed_plans", "reserva_token", "TEXT"),

        # RC2-05 (#301). LO QUE EL SELLADO VIO YA EN EL GRAFO (entidad,
        # origen, enlace aprobado) y LOS INSUMOS con los que se sello
        # (decisiones aprobadas, altas y enlaces). Lo primero lo pinta la
        # pantalla de entidades nuevas y sostiene la accion de enlazar; lo
        # segundo dice si, tras un APPLY, hay algo NUEVO que preparar.
        ("sealed_plans", "existing_entities_json", "TEXT"),
        ("sealed_plans", "insumos_json", "TEXT"),
    )

    def _migrar(self, connection: sqlite3.Connection) -> None:
        """Pone al dia una base anterior a este corte. Idempotente.

        Se comprueba lo que la tabla TIENE (`PRAGMA table_info`) en vez de
        intentar el `ALTER` y tragarse el error: un `OperationalError` tapado
        esconderia tambien los que no son "la columna ya existe".
        """
        for tabla, columna, tipo in self._COLUMNAS_ANADIDAS:
            presentes = {
                fila["name"]
                for fila in connection.execute(f"PRAGMA table_info({tabla})")
            }
            if not presentes or columna in presentes:
                continue
            connection.execute(f"ALTER TABLE {tabla} ADD COLUMN {columna} {tipo}")

    def connect(self) -> sqlite3.Connection:
        if self._crear:
            connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        else:
            # La URI la construye `review_paths.sqlite_uri`, la MISMA que usan
            # el motor y la inspeccion (P1-2): a mano, un `#`/`?` en la ruta
            # cortaba la URI, `mode=rw` se perdia y SQLite CREABA otro fichero.
            connection = sqlite3.connect(
                _review_paths().sqlite_uri(self.path, "rw"), uri=True, timeout=30,
                isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def decisions(self) -> list[dict[str, Any]]:
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT record_json FROM human_decisions ORDER BY created_at, decision_id"
            ).fetchall()
        return [json.loads(row["record_json"]) for row in rows]

    def append_decision_and_outbox(
        self,
        record: dict[str, Any],
        outbox_payload: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], bool]:
        """Atomically append a human decision and its candidate request."""
        with self.transaction() as connection:
            existing = connection.execute(
                """SELECT record_json FROM human_decisions
                   WHERE workspace=? AND request_id=?""",
                (record["workspace"], record["request_id"]),
            ).fetchone()
            if existing:
                return json.loads(existing["record_json"]), False
            connection.execute(
                """INSERT INTO human_decisions
                   (decision_id, workspace, proposal_id, request_id, record_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    record["decision_id"],
                    record["workspace"],
                    record["proposal_id"],
                    record["request_id"],
                    canonical(record),
                    record["timestamp"],
                ),
            )
            previous = connection.execute(
                """SELECT record_hash FROM decision_audit
                   WHERE workspace=? ORDER BY audit_seq DESC LIMIT 1""",
                (record["workspace"],),
            ).fetchone()
            audit = {
                "event": "HUMAN_DECISION_RECORDED",
                "decision_id": record["decision_id"],
                "request_id": record["request_id"],
                "proposal_id": record["proposal_id"],
            }
            previous_hash = previous["record_hash"] if previous else None
            record_hash = digest({"previous_hash": previous_hash, **audit})
            connection.execute(
                """INSERT INTO decision_audit
                   (workspace, event_type, event_json, previous_hash, record_hash)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    record["workspace"],
                    audit["event"],
                    canonical(audit),
                    previous_hash,
                    record_hash,
                ),
            )
            # UN PLAN SELLADO NO SOBREVIVE A UN CAMBIO DE DECISIÓN.
            #
            # Va DENTRO de esta transacción, la misma que graba la decisión.
            # Hacerlo después, en otro commit, dejaría una ventana en la que la
            # decisión ya cambió y el plan todavía se considera aplicable: un
            # Apply en esa ventana escribiría en el grafo algo que el operador
            # acababa de rectificar. El plan no se edita nunca; se INVALIDA.
            self._supersede_sealed(connection, record["workspace"])
            if outbox_payload:
                connection.execute(
                    """INSERT INTO glossary_outbox
                       (event_id, workspace, decision_id, payload_json)
                       VALUES (?, ?, ?, ?)""",
                    (
                        f"glossary-request:{record['decision_id']}",
                        record["workspace"],
                        record["decision_id"],
                        canonical(outbox_payload),
                    ),
                )
        return record, True


    # -----------------------------------------------------------------
    # PLANES SELLADOS. El artefacto que el operador revisó, inmutable.
    # -----------------------------------------------------------------
    #
    # POR QUÉ VIVEN AQUÍ Y NO EN UN FICHERO
    # -------------------------------------
    # Esta base YA es la autoridad efectiva de las decisiones (Corte 2).
    # Guardar el plan aprobado en otro sitio reabriría el problema de las dos
    # verdades: un fichero y una tabla capaces de contradecirse, con la
    # semántica dependiendo de que dos procesos vean bien un directorio — que
    # es exactamente el fallo que el invariante de `proposals/` ya costó.
    # Los ficheros pueden seguir siendo artefactos DERIVADOS (exportación,
    # diagnóstico); no determinan qué se aplica.
    #
    # LOS ESTADOS, Y QUÉ SIGNIFICA CADA UNO
    # -------------------------------------
    #   `sealed`      el plan vigente de esa corrida. Como máximo UNO, y lo
    #                 impone la BASE: `idx_sealed_plan_vigente` es un índice
    #                 único PARCIAL sobre (workspace, job_id) WHERE
    #                 state='sealed'. No es una comprobación en Python que
    #                 alguien pueda olvidarse de llamar.
    #   `applying`    RESERVADO y EN VUELO: alguien lo tomó y todavía no consta
    #                 qué pasó. NO es «aplicado».
    #   `applied`     se aplicó Y SE CONFIRMÓ. Queda INMUTABLE y ligado a su
    #                 `apply_id`, para procedencia y auditoría.
    #   `superseded`  no vale: una decisión cambió, o el apply no llegó a
    #                 escribir. El plan NO se modifica nunca: se invalida.
    #
    # B2. `applying` NACE DE UN FALSO ÉXITO MEDIDO. Antes, `claim_for_apply`
    # marcaba directamente `applied` con `apply_id` a NULL, y si el proceso
    # moría entre la reserva y la escritura `record_apply_result` no corría
    # jamás: la fila quedaba `applied`, la pantalla decía «ya forma parte del
    # conocimiento», el grafo estaba VACÍO y el camino para reintentarlo estaba
    # cerrado. El marcador de «en vuelo» existía —`applied` con `apply_id`
    # nulo— y NADIE LO MIRABA. Ahora es un estado con nombre, y quien lo lee no
    # puede confundirlo con un éxito.

    ESTADO_SELLADO = "sealed"
    ESTADO_EN_VUELO = "applying"
    ESTADO_APLICADO = "applied"
    #: L2 ESCRITO, pero ALGO de lo que el plan declaraba NO se materializo:
    #: una arista que no esta, una procedencia que no llego. NO es `applied`
    #: --anunciarlo como exito completo seria el falso exito que este carril
    #: cierra-- y NO es `superseded` --el conocimiento SI se escribio y volver
    #: a sellar no lo desharia--. Es un estado con NOMBRE, como `applying`, y
    #: es el unico desde el que la reconciliacion vuelve a intentarlo.
    ESTADO_PARCIAL = "partial"
    ESTADO_SUPERSEDIDO = "superseded"
    #: G-1. Se esta deshaciendo: tomado para la reversion, como `applying` lo
    #: es para el apply. Si el proceso muere aqui, nadie lo lee como deshecho.
    ESTADO_REVIRTIENDO = "rolling_back"
    #: G-1. Deshecho LIMPIO: el writer revirtio sin residuos. Se puede volver
    #: a preparar y a anadir (la reversion retira las marcas de idempotencia).
    ESTADO_REVERTIDO = "rolled_back"
    #: G-1. La reversion SE EJECUTO y no salio limpia (quedo algo, o una parte
    #: no se podia deshacer). No es `applied` --ya se borro algo-- ni
    #: `rolled_back`. Desde aqui se puede volver a intentar: es idempotente.
    ESTADO_REVERSION_INCOMPLETA = "rollback_incomplete"
    ESTADOS_REVERSIBLES = (ESTADO_APLICADO, ESTADO_PARCIAL, ESTADO_REVERSION_INCOMPLETA)

    def _supersede_sealed(self, connection: sqlite3.Connection, workspace: str) -> int:
        """Invalida el plan vigente de CADA corrida del workspace. Nunca lo edita.

        Se llama DENTRO de la transacción que registra la decisión, no después:
        si fuese un segundo commit, entre uno y otro existiría una ventana en
        la que hay un plan `sealed` que ya no corresponde a las decisiones
        confirmadas — y aplicar en esa ventana escribiría en el grafo lo que el
        operador acaba de rectificar.

        Sólo toca `sealed`. Un plan `applied` es historia: ya se escribió en el
        grafo y su inmutabilidad es lo que sostiene la procedencia.
        """
        cursor = connection.execute(
            """UPDATE sealed_plans SET state=?
               WHERE workspace=? AND state=?""",
            (self.ESTADO_SUPERSEDIDO, workspace, self.ESTADO_SELLADO),
        )
        return cursor.rowcount or 0

    def _active_decision_ids(
        self, connection: sqlite3.Connection, workspace: str
    ) -> list[str]:
        """Los `decision_id` ACTIVOS del workspace, LEÍDOS EN ESTA CONEXIÓN.

        Lee las filas y delega en `active_decision_ids`, que es LA derivación.
        Leerlas aquí y no fuera importa: dentro de `BEGIN IMMEDIATE` esto es el
        instante contra el que se compara.
        """
        rows = connection.execute(
            """SELECT record_json FROM human_decisions
               ORDER BY created_at, decision_id"""
        ).fetchall()
        return active_decision_ids(
            [json.loads(row["record_json"]) for row in rows], workspace
        )

    # -- ALTAS DE ENTIDAD: la SEGUNDA decision, en la MISMA autoridad --------
    #
    # POR QUE AQUI Y NO EN OTRO SITIO
    # -------------------------------
    # Aprobar el alta de una entidad es una decision humana durable que
    # DETERMINA QUE SE ESCRIBE en el grafo, exactamente como una decision de
    # propuesta. Ponerla en un fichero aparte --que es donde vive hoy la del
    # CLI, `entity_decisions` serializado a `decisiones.json`-- habria creado
    # la segunda verdad que el Corte 2 cerro: un fichero y una tabla capaces
    # de contradecirse sobre que se aplica.
    #
    # Y hay una razon mas fuerte que la simetria: un alta aprobada TIENE QUE
    # invalidar el plan sellado, igual que una decision de propuesta. Eso solo
    # es atomico si las dos viven en la misma base y se tocan en la misma
    # transaccion. Con el fichero por un lado y la tabla por otro existiria la
    # ventana en la que hay un plan `sealed` que ya no corresponde a las altas
    # aprobadas -- y aplicar en esa ventana escribiria (o dejaria de escribir)
    # una entidad contra la decision vigente.

    def approve_entity_alta(
        self,
        *,
        workspace: str,
        job_id: str,
        entity_id: str,
        entity_type: str | None,
        approved_by: str,
        approved_at: str,
    ) -> dict[str, Any]:
        """Aprueba UN alta, por su id. Sin comodines y sin «aprobar todas».

        IDEMPOTENTE, Y ESTE PARRAFO DICE DONDE DE VERDAD. Una version anterior
        afirmaba «por la base, no por una comprobacion en Python». Era FALSO y
        describia mal este mismo metodo: quien decide es el `SELECT` de abajo,
        DENTRO de `BEGIN IMMEDIATE`, y cuando la fila ya existe no se llega
        nunca al `INSERT`. La clave primaria `(workspace, job_id, entity_id)`
        esta, y es la red de seguridad -- sin ella dos escritores concurrentes
        podrian colarse-- pero no es la que produce el desenlace normal.

        La diferencia importa para quien venga a cambiarlo: quitar el `SELECT`
        creyendo que «la base ya lo impide» no daria un no-op, daria un
        `IntegrityError` que sale como `APPLY_FAILED`. Se midio exactamente
        eso al calibrar.

        Repetir la aprobacion no duplica la entidad ni reescribe la
        atribucion: el autor y el momento de la PRIMERA aprobacion se
        conservan, porque son los que de verdad ocurrieron.

        INVALIDA EL PLAN VIGENTE, y en la misma transaccion. Un plan sellado
        antes de esta aprobacion no la contiene: seguir ofreciendolo seria
        ofrecer un plan que no corresponde al conjunto de decisiones
        confirmadas. No se edita --los planes nunca se editan--: se supersede.
        Cuando la aprobacion ya existia no se invalida nada, porque nada ha
        cambiado.

        AUDITADA en la cadena encadenada del workspace, como el resto. Un acto
        que decide que nace en el grafo sin rastro auditable no cumple el
        contrato del chasis.
        """
        if not approved_by:
            raise ValueError("una aprobacion sin revisor no es una aprobacion")
        with self.transaction() as connection:
            self.verify_audit_chain(connection, workspace)
            existente = connection.execute(
                """SELECT * FROM entity_altas
                   WHERE workspace=? AND job_id=? AND entity_id=?""",
                (workspace, job_id, entity_id),
            ).fetchone()
            if existente is not None:
                return {"nuevo": False, "planes_invalidados": 0,
                        "alta": dict(existente)}
            connection.execute(
                """INSERT INTO entity_altas
                   (workspace, job_id, entity_id, entity_type, approved_by,
                    approved_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (workspace, job_id, entity_id, entity_type or None,
                 approved_by, approved_at),
            )
            cursor = connection.execute(
                """UPDATE sealed_plans SET state=?
                   WHERE workspace=? AND job_id=? AND state=?""",
                (self.ESTADO_SUPERSEDIDO, workspace, job_id, self.ESTADO_SELLADO),
            )
            invalidados = cursor.rowcount or 0
            self._audit(connection, workspace, {
                "event": "ENTITY_ALTA_APPROVED",
                "job_id": job_id,
                "entity_id": entity_id,
                "entity_type": entity_type or None,
                "approved_by": approved_by,
                "approved_at": approved_at,
                "planes_invalidados": invalidados,
            })
        return {"nuevo": True, "planes_invalidados": invalidados,
                "alta": {"workspace": workspace, "job_id": job_id,
                         "entity_id": entity_id, "entity_type": entity_type,
                         "approved_by": approved_by, "approved_at": approved_at}}

    def entity_altas_aprobadas(self, *, workspace: str, job_id: str) -> list[dict[str, Any]]:
        """Las altas APROBADAS de una corrida. Acotado por workspace Y corrida.

        Las dos claves, no solo la corrida: un `job_id` es opaco y la consulta
        que solo filtrara por el dejaria que una corrida homonima de otro
        workspace aportase altas a este plan.
        """
        with self.connection() as connection:
            filas = connection.execute(
                """SELECT * FROM entity_altas
                   WHERE workspace=? AND job_id=? ORDER BY entity_id""",
                (workspace, job_id),
            ).fetchall()
        return [dict(f) for f in filas]

    # -- ENLACE CON UNA ENTIDAD QUE YA EXISTE: la TERCERA decision ------------
    #
    # RC2-05 (#301). Al sellar se lee el grafo, y una entidad que esta ingesta
    # iba a dar de alta puede estar YA en el conocimiento porque la creo OTRA
    # corrida. Aprobar aqui el alta no es consentir que las relaciones de esta
    # ingesta se cuelguen de ese nodo ajeno: eso se aprueba aparte, por su id,
    # con el mismo patron que el alta (misma autoridad, misma cadena de
    # auditoria, invalida el plan sellado de la corrida). No hay «enlazar
    # todas» y no hay camino que lo revoque.

    def approve_entity_link(
        self,
        *,
        workspace: str,
        job_id: str,
        entity_id: str,
        approved_by: str,
        approved_at: str,
    ) -> dict[str, Any]:
        """Aprueba enlazar con UNA entidad existente, por su id. Idempotente."""
        if not approved_by:
            raise ValueError("una aprobacion sin revisor no es una aprobacion")
        with self.transaction() as connection:
            self.verify_audit_chain(connection, workspace)
            existente = connection.execute(
                """SELECT * FROM entity_enlaces
                   WHERE workspace=? AND job_id=? AND entity_id=?""",
                (workspace, job_id, entity_id),
            ).fetchone()
            if existente is not None:
                return {"nuevo": False, "planes_invalidados": 0,
                        "enlace": dict(existente)}
            connection.execute(
                """INSERT INTO entity_enlaces
                   (workspace, job_id, entity_id, approved_by, approved_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (workspace, job_id, entity_id, approved_by, approved_at),
            )
            cursor = connection.execute(
                """UPDATE sealed_plans SET state=?
                   WHERE workspace=? AND job_id=? AND state=?""",
                (self.ESTADO_SUPERSEDIDO, workspace, job_id, self.ESTADO_SELLADO),
            )
            invalidados = cursor.rowcount or 0
            self._audit(connection, workspace, {
                "event": "ENTITY_LINK_APPROVED",
                "job_id": job_id,
                "entity_id": entity_id,
                "approved_by": approved_by,
                "approved_at": approved_at,
                "planes_invalidados": invalidados,
            })
        return {"nuevo": True, "planes_invalidados": invalidados,
                "enlace": {"workspace": workspace, "job_id": job_id,
                           "entity_id": entity_id, "approved_by": approved_by,
                           "approved_at": approved_at}}

    def entity_enlaces_aprobados(self, *, workspace: str, job_id: str) -> list[dict[str, Any]]:
        """Los enlaces con entidad existente APROBADOS de una corrida."""
        with self.connection() as connection:
            filas = connection.execute(
                """SELECT * FROM entity_enlaces
                   WHERE workspace=? AND job_id=? ORDER BY entity_id""",
                (workspace, job_id),
            ).fetchall()
        return [dict(f) for f in filas]

    def plan_hashes(self, *, workspace: str, job_id: str) -> list[str]:
        """Los `plan_hash` de TODOS los planes de una corrida, en cualquier estado.

        Es como el sellado reconoce un nodo que escribio esta misma corrida: el
        writer estampa `written_by_plan_hash` en todo lo que crea, y un hash que
        esta en esta lista solo puede ser de un plan de esta corrida.
        """
        with self.connection() as connection:
            filas = connection.execute(
                """SELECT plan_hash FROM sealed_plans
                   WHERE workspace=? AND job_id=? ORDER BY revision""",
                (workspace, job_id),
            ).fetchall()
        return [str(f["plan_hash"]) for f in filas if f["plan_hash"]]

    def seal_plan(
        self,
        *,
        workspace: str,
        job_id: str,
        plan_id: str,
        plan_json: str,
        plan_hash: str,
        decision_ids: list,
        proposal_ids: list,
        sealed_at: str,
        expected_decision_ids: list,
        provenance_json: str | None = None,
        expected_alta_ids: list | None = None,
        altas_omitidas_json: str | None = None,
        projections_omitted_json: str | None = None,
        existing_entities_json: str | None = None,
        insumos_json: str | None = None,
        expected_link_ids: list | None = None,
    ) -> dict:
        """Sella un plan en la MISMA transacción que comprueba las decisiones.

        `expected_decision_ids` es el conjunto de decisiones activas que el
        llamante leyó para construir el plan. Se vuelve a leer AQUÍ, dentro de
        `BEGIN IMMEDIATE`, y si no coincide NO SE SELLA NADA: entre la lectura
        y el sellado alguien decidió, deshizo o corrigió, y el plan ya no es el
        snapshot de las decisiones confirmadas.

        Es la forma concreta de la propiedad que se pide: **no puede existir un
        plan considerado aplicable que no corresponda a un snapshot confirmado
        de las decisiones.** La transacción es de SQLite; no hay ventana.
        """
        with self.transaction() as connection:
            # La cadena, VERIFICADA antes de añadirle nada.
            self.verify_audit_chain(connection, workspace)
            activas = self._active_decision_ids(connection, workspace)
            if activas != sorted(set(expected_decision_ids)):
                raise SealConflict(
                    "las decisiones cambiaron entre la lectura y el sellado"
                )
            # LA MISMA GUARDA PARA LA SEGUNDA DECISION. Aprobar un alta
            # despues de sellar invalida el plan (`approve_entity_alta`); esto
            # cierra la ventana CONTRARIA -- aprobar un alta mientras se
            # componia el plan--, en la que el plan saldria `sealed` sin la
            # entidad que el operador acaba de aprobar y nadie lo notaria.
            # `None` significa "este llamante no leyo altas", y entonces no se
            # compara nada: no se convierte una ausencia en un cero.
            if expected_alta_ids is not None:
                presentes = sorted({
                    str(fila["entity_id"])
                    for fila in connection.execute(
                        """SELECT entity_id FROM entity_altas
                           WHERE workspace=? AND job_id=?""",
                        (workspace, job_id),
                    )
                })
                if presentes != sorted(set(str(x) for x in expected_alta_ids)):
                    raise SealConflict(
                        "las altas de entidad cambiaron entre la lectura y el sellado"
                    )
            # RC2-05 (#301). LA MISMA GUARDA PARA LOS ENLACES con entidad
            # existente: aprobar uno mientras se componia el plan no puede
            # dejar un plan `sealed` que no lo tiene en cuenta.
            if expected_link_ids is not None:
                enlazadas = sorted({
                    str(fila["entity_id"])
                    for fila in connection.execute(
                        """SELECT entity_id FROM entity_enlaces
                           WHERE workspace=? AND job_id=?""",
                        (workspace, job_id),
                    )
                })
                if enlazadas != sorted(set(str(x) for x in expected_link_ids)):
                    raise SealConflict(
                        "los enlaces con entidades existentes cambiaron entre la "
                        "lectura y el sellado"
                    )
            # Un sellado nuevo invalida el anterior de esa corrida ANTES de
            # insertar: el índice único parcial no admite dos vigentes, así que
            # sin esto el segundo sellado fallaría con un error de base en vez
            # de con la semántica correcta (el plan v1 queda SUPERSEDED).
            connection.execute(
                """UPDATE sealed_plans SET state=?
                   WHERE workspace=? AND job_id=? AND state=?""",
                (self.ESTADO_SUPERSEDIDO, workspace, job_id, self.ESTADO_SELLADO),
            )
            fila = connection.execute(
                "SELECT MAX(revision) AS r FROM sealed_plans WHERE workspace=? AND job_id=?",
                (workspace, job_id),
            ).fetchone()
            revision = int(fila["r"] if fila and fila["r"] is not None else 0) + 1
            connection.execute(
                """INSERT INTO sealed_plans
                   (plan_id, workspace, job_id, revision, state, plan_json,
                    plan_hash, decision_ids_json, proposal_ids_json, sealed_at,
                    provenance_json, altas_omitidas_json,
                    projections_omitted_json, existing_entities_json,
                    insumos_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    plan_id, workspace, job_id, revision, self.ESTADO_SELLADO,
                    plan_json, plan_hash, canonical(sorted(set(decision_ids))),
                    canonical(sorted(set(proposal_ids))), sealed_at,
                    provenance_json, altas_omitidas_json,
                    projections_omitted_json, existing_entities_json,
                    insumos_json,
                ),
            )
            evento = {
                "event": "REVIEW_PLAN_SEALED",
                "plan_id": plan_id,
                "job_id": job_id,
                "revision": revision,
                "plan_hash": plan_hash,
            }
            # RC2-05 (#301). Lo que el sellado vio ya en el grafo, en el MISMO
            # evento y solo cuando lo hay: los eventos de siempre no cambian
            # ni un byte. `pending_link` son las entidades de otro origen con
            # las que nadie ha aprobado enlazar: lo que este plan deja fuera.
            existentes = self._existentes_de(existing_entities_json)
            if existentes:
                evento["existing_entities"] = sorted(
                    str(e.get("entity_id")) for e in existentes)
                evento["pending_link"] = sorted(
                    str(e.get("entity_id")) for e in existentes
                    if e.get("origin") != "THIS_RUN" and not e.get("linked"))
            self._audit(connection, workspace, evento)
        return self.sealed_plan(workspace=workspace, job_id=job_id)

    def sealed_plan(self, *, workspace: str, job_id: str):
        """El plan VIGENTE de una corrida, o `None`. Nunca uno supersedido."""
        with self.connection() as connection:
            row = connection.execute(
                """SELECT * FROM sealed_plans
                   WHERE workspace=? AND job_id=? AND state=?""",
                (workspace, job_id, self.ESTADO_SELLADO),
            ).fetchone()
        return dict(row) if row else None

    def last_plan(self, *, workspace: str, job_id: str):
        """El último plan de la corrida, sea cual sea su estado.

        Sirve para CONTAR LA VERDAD en pantalla: un plan ya aplicado y uno
        supersedido no son «no hay plan», y decirle al operador que no hay nada
        justo después de aplicar sería el mismo falso silencio de siempre.
        """
        with self.connection() as connection:
            row = connection.execute(
                """SELECT * FROM sealed_plans
                   WHERE workspace=? AND job_id=?
                   ORDER BY revision DESC LIMIT 1""",
                (workspace, job_id),
            ).fetchone()
        return dict(row) if row else None

    def claim_for_apply(self, *, plan_id: str, now: str) -> dict:
        """Toma el plan para aplicarlo. ATÓMICO: dos clics no aplican dos veces.

        El `UPDATE ... WHERE state='sealed'` es la reserva: quien consigue
        `rowcount == 1` es el único que va a llamar al writer. El segundo clic
        encuentra el plan ya en `applied` y recibe un desenlace EXPLÍCITO — no
        un segundo apply silencioso, y tampoco un error genérico.

        Se marca ANTES de escribir en el grafo a propósito: el orden inverso
        deja una ventana en la que un segundo clic aplicaría de verdad. Pero se
        marca `applying`, NO `applied`. Si el proceso muere aquí, la fila queda
        en un estado que NADIE puede leer como éxito, y la pantalla lo dice.
        """
        with self.transaction() as connection:
            # Se toma desde `sealed` Y desde `partial`. Lo segundo es la
            # RECONCILIACION: un apply que dejo L2 escrito y la proyeccion o
            # la procedencia sin materializar no se resuelve solo, y el unico
            # camino honesto para terminarlo es reejecutar EL MISMO plan
            # sellado -- que es idempotente por `idempotency_key` (las
            # operaciones ya aplicadas salen NOOP) y cuyo volcado de
            # procedencia comprueba la ausencia antes de crear. Volver a
            # `sealed` no serviria: `sealed` significa "todavia no se toco el
            # grafo", y aqui SI se toco.
            # Una reversion HUERFANA de este juego (su LATIDO caduco: el proceso
            # murio) no puede bloquear sus applies para siempre: se da por
            # interrumpida aqui mismo, en la transaccion de la reserva. Las que
            # quedan en `rolling_back` estan VIVAS, y esas si bloquean.
            fila_plan = connection.execute(
                "SELECT workspace FROM sealed_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if fila_plan is not None:
                self._liberar_huerfanas_en(
                    connection, now=now, workspace=fila_plan["workspace"])
            # G-1 (docs/v3/58 §4): NO se aplica en un juego mientras en ese
            # mismo juego se esta deshaciendo algo. La reversion comprueba sus
            # dependientes dentro de su transaccion, pero una afirmacion nueva
            # que nombre una entidad solo por propiedad no toma su cerrojo; esta
            # exclusion es la que cierra esa ventana. Misma transaccion
            # `IMMEDIATE` que la reserva: o se ve la reversion o se toma el plan.
            cursor = connection.execute(
                """UPDATE sealed_plans SET state=?, applied_at=?, latido_at=?
                   WHERE plan_id=? AND state IN (?, ?)
                     AND NOT EXISTS (
                       SELECT 1 FROM sealed_plans otro
                        WHERE otro.workspace = sealed_plans.workspace
                          AND otro.state = ?)""",
                (self.ESTADO_EN_VUELO, now, now, plan_id,
                 self.ESTADO_SELLADO, self.ESTADO_PARCIAL, self.ESTADO_REVIRTIENDO),
            )
            tomado = (cursor.rowcount or 0) == 1
            row = connection.execute(
                "SELECT * FROM sealed_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(plan_id)
            revirtiendo = False
            if tomado:
                self._audit(connection, row["workspace"], {
                    "event": "REVIEW_PLAN_APPLY_CLAIMED",
                    "plan_id": plan_id,
                    "job_id": row["job_id"],
                })
            else:
                revirtiendo = self._hay_en_estado(
                    connection, row["workspace"], self.ESTADO_REVIRTIENDO)
        return {"claimed": tomado, "plan": dict(row), "reversion_en_curso": revirtiendo}

    @staticmethod
    def _hay_en_estado(connection, workspace: str, estado: str,
                       salvo_plan: str | None = None) -> bool:
        fila = connection.execute(
            "SELECT 1 FROM sealed_plans WHERE workspace=? AND state=? AND plan_id<>? LIMIT 1",
            (workspace, estado, salvo_plan or ""),
        ).fetchone()
        return fila is not None

    # -- latido de las reservas (revision de #310) -----------------------------
    #
    # Una reserva (`applying`, `rolling_back`) dice «alguien esta escribiendo en
    # el grafo». Que ese alguien siga VIVO no lo dice el reloj de arranque (una
    # reversion lenta de verdad pasaria por muerta), sino su LATIDO: el proceso
    # que la tiene lo renueva cada `LATIDO_S` segundos desde un hilo aparte,
    # tambien mientras espera a Neo4j. Viva = latido de hace menos de
    # `LATIDO_VIVO_S` (3 latidos). Sin latido reciente, huerfana.

    #: Cada cuanto renueva su latido quien tiene una reserva.
    LATIDO_S = 10
    #: Una reserva esta viva si su latido tiene menos de esto (3 latidos).
    LATIDO_VIVO_S = 3 * LATIDO_S

    def _limite_de_vida(self, now: str, plazo_s: int | None = None) -> str | None:
        """La hora antes de la cual un latido ya no es de alguien vivo."""
        plazo = self.LATIDO_VIVO_S if plazo_s is None else plazo_s
        try:
            return (datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ")
                    - timedelta(seconds=plazo)).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            log.warning("hora ilegible al medir un latido: %r", now)
            return None

    def _hay_viva_en_estado(self, connection, workspace: str, estado: str, *,
                            now: str, salvo_plan: str | None = None) -> bool:
        """¿Hay en el juego una reserva en ``estado`` con latido RECIENTE?

        Una reserva huerfana (sin latido reciente) no cuenta: no hay nadie
        escribiendo. Con una hora ilegible no se puede medir: cuenta como viva
        (en la duda se espera, no se pisa).
        """
        limite = self._limite_de_vida(now)
        if limite is None:
            return self._hay_en_estado(connection, workspace, estado, salvo_plan)
        fila = connection.execute(
            "SELECT 1 FROM sealed_plans WHERE workspace=? AND state=? AND plan_id<>? "
            "AND coalesce(latido_at, '') >= ? LIMIT 1",
            (workspace, estado, salvo_plan or "", limite),
        ).fetchone()
        return fila is not None

    def reserva_viva(self, fila: dict, *, now: str) -> bool:
        """¿La reserva de ``fila`` (`applying`/`rolling_back`) tiene latido reciente?"""
        limite = self._limite_de_vida(now)
        latido = (fila.get("latido_at") if hasattr(fila, "get") else None) or ""
        return limite is None or latido >= limite

    def renovar_latido(self, *, plan_id: str, now: str, token: str | None = None) -> bool:
        """Renueva el latido de una reserva. `False` si ya no es de quien late.

        Con ``token`` (deshacer), solo la reserva con ese token; sin el (apply),
        la reserva `applying` del plan, que nadie mas libera.
        """
        with self.transaction() as connection:
            if token is not None:
                cursor = connection.execute(
                    "UPDATE sealed_plans SET latido_at=? WHERE plan_id=? AND state=? "
                    "AND reserva_token=?",
                    (now, plan_id, self.ESTADO_REVIRTIENDO, token))
            else:
                cursor = connection.execute(
                    "UPDATE sealed_plans SET latido_at=? WHERE plan_id=? AND state=?",
                    (now, plan_id, self.ESTADO_EN_VUELO))
            return (cursor.rowcount or 0) == 1

    def record_apply_result(
        self, *, plan_id: str, apply_id, ok: bool, now: str,
        applied_operations: int = 0, notes: list | None = None,
        complete: bool = True, rollback: dict | None = None,
    ) -> None:
        """Deja el desenlace REAL del apply sobre el plan EN VUELO.

        `applied_operations` es lo que el WRITER dijo haber escrito, y `notes`
        los códigos que emitió. Se persisten porque la pantalla tiene que poder
        contar lo que pasó DE VERDAD: derivar el recuento de
        `len(mutation_operations)` no distingue un apply hecho de uno abortado,
        y las notas del núcleo (`APPLY_PROVENANCE_NOT_PERSISTED`, entre otras)
        morían aquí sin llegar a nadie.

        SI EL WRITER NO APLICÓ, EL PLAN SE INVALIDA — no vuelve a `sealed`.
        Devolverlo a `sealed` con un `WHERE plan_id=?` a secas resucitaba un
        plan cuyas decisiones pudieron cambiar durante el apply, sin guarda de
        estado y sin revalidar nada. Preparar de nuevo cuesta un clic y vuelve
        a leer las decisiones; resucitar a ciegas no tiene arreglo.

        Los dos `UPDATE` llevan `AND state='applying'`: sólo se cierra lo que
        esta misma petición reservó.
        """
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM sealed_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(plan_id)
            if ok:
                # `ok` dice que el WRITER escribio. `complete` dice que lo
                # DECLARADO esta materializado y es trazable, y eso lo
                # contesta haber MIRADO el grafo, no el writer. Solo con las
                # dos cosas la fila puede decir `applied`.
                estado = (
                    self.ESTADO_APLICADO if complete else self.ESTADO_PARCIAL
                )
                connection.execute(
                    """UPDATE sealed_plans
                       SET state=?, apply_id=?, applied_at=?,
                           applied_operations=?, apply_notes_json=?
                       WHERE plan_id=? AND state=?""",
                    (estado, apply_id, now, int(applied_operations),
                     canonical(sorted(set(notes or ()))), plan_id,
                     self.ESTADO_EN_VUELO),
                )
                if rollback is not None:
                    # G-1. El documento de reversion, en la MISMA transaccion
                    # que el desenlace: no puede existir un `applied` sin lo
                    # necesario para deshacerlo, ni al reves.
                    self._anadir_reversion(connection, row, plan_id, rollback)
            else:
                connection.execute(
                    """UPDATE sealed_plans
                       SET state=?, applied_at=NULL, apply_id=NULL,
                           applied_operations=NULL, apply_notes_json=?
                       WHERE plan_id=? AND state=?""",
                    (self.ESTADO_SUPERSEDIDO, canonical(sorted(set(notes or ()))),
                     plan_id, self.ESTADO_EN_VUELO),
                )
            evento = {
                "event": (
                    ("REVIEW_PLAN_APPLIED" if complete else "REVIEW_PLAN_APPLY_PARTIAL")
                    if ok else "REVIEW_PLAN_APPLY_FAILED"
                ),
                "plan_id": plan_id,
                "job_id": row["job_id"],
                "apply_id": apply_id or "",
            }
            # RC2-05 (N3). «Aplicado con omisiones» se distingue de «aplicado»
            # en el MISMO evento, con un campo de detalle, y solo cuando las
            # hay: los eventos de siempre no cambian ni un byte.
            if ok:
                omitidas = self._omisiones_de(row)
                if omitidas:
                    evento["projections_omitted"] = len(omitidas)
                    evento["projections_omitted_codes"] = sorted(set(omitidas))
                # RC2-05 (#301). Y las ALTAS aprobadas que el plan no traia,
                # por id y codigo: «aplicado» dice que entro y que no.
                altas = self._altas_omitidas_de(row)
                if altas:
                    evento["altas_omitted"] = altas
            self._audit(connection, row["workspace"], evento)

    @staticmethod
    def _omisiones_de(row) -> list:
        """Los codigos de las relaciones aprobadas que el plan no proyecta.

        El hecho negado no cuenta: no es una relacion perdida. Una fila sin la
        columna (almacen anterior) o a NULL no dice nada: lista vacia.
        """
        try:
            crudo = row["projections_omitted_json"]
        except (KeyError, IndexError):
            return []
        if not crudo:
            return []
        try:
            entradas = json.loads(crudo)
        except (TypeError, ValueError):
            return []
        return [
            str(e["code"]) for e in entradas if isinstance(e, dict) and e.get("code")
            and e["code"] != "PROJECTION_NEGATED_FACT"
        ] if isinstance(entradas, list) else []

    # -- G-1 (H-14): deshacer lo aplicado ---------------------------------

    @staticmethod
    def documentos_de_reversion(row) -> list:
        """Los documentos de reversion guardados con el plan, en orden de apply.

        Lista vacia = NO CONSTA (plan aplicado antes de que se guardaran, o fila
        corrupta): la pantalla lo dice como ausencia, no como «nada que hacer».
        """
        try:
            crudo = row["rollback_json"]
        except (KeyError, IndexError):
            return []
        if not crudo:
            return []
        try:
            documentos = json.loads(crudo)
        except (TypeError, ValueError):
            return []
        if not isinstance(documentos, list):
            return []
        return [d for d in documentos if isinstance(d, dict)]

    def _anadir_reversion(self, connection, row, plan_id: str, rollback: dict) -> None:
        documentos = self.documentos_de_reversion(row)
        documentos.append(rollback)
        connection.execute(
            "UPDATE sealed_plans SET rollback_json=? WHERE plan_id=?",
            (canonical(documentos), plan_id),
        )

    def plan_por_apply_id(self, apply_id: str):
        """La fila del plan que produjo ``apply_id``, o `None`."""
        with self.connection() as connection:
            row = connection.execute(
                """SELECT * FROM sealed_plans WHERE apply_id=?
                   ORDER BY revision DESC LIMIT 1""",
                (apply_id,),
            ).fetchone()
        return dict(row) if row else None

    def claim_for_rollback(self, *, plan_id: str, now: str) -> dict:
        """Toma el plan para DESHACERLO. Atomico, como `claim_for_apply`.

        Solo desde `applied` o `partial`, y recordando desde cual: si la
        reversion no termina limpia se vuelve a ese estado y se puede
        reintentar (la reversion es idempotente: borra por clave durable).
        """
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM sealed_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(plan_id)
            previo = row["state"]
            tomado = False
            # G-1 (docs/v3/58 §4): no se deshace mientras en el MISMO juego hay
            # un apply en vuelo VIVO (su escritura podria apoyarse en lo que se
            # va a quitar). Es la otra mitad de la exclusion de `claim_for_apply`.
            # Un `applying` HUERFANO (sin latido reciente) no escribe nada: no
            # bloquea a OTROS planes del juego. El suyo sigue sin poder
            # deshacerse (no esta en un estado reversible; eso es G-2).
            aplicando = self._hay_viva_en_estado(
                connection, row["workspace"], self.ESTADO_EN_VUELO, now=now,
                salvo_plan=plan_id)
            token = secrets.token_hex(16)
            if previo in self.ESTADOS_REVERSIBLES and not aplicando:
                # Desde una reversion incompleta se conserva el estado de
                # ANTES de la primera: es el del apply, no el del intento.
                origen = (
                    row["state_before_rollback"] or self.ESTADO_APLICADO
                    if previo == self.ESTADO_REVERSION_INCOMPLETA else previo
                )
                cursor = connection.execute(
                    """UPDATE sealed_plans
                       SET state=?, state_before_rollback=?, rollback_claimed_at=?,
                           latido_at=?, reserva_token=?
                       WHERE plan_id=? AND state=?""",
                    (self.ESTADO_REVIRTIENDO, origen, now, now, token, plan_id, previo),
                )
                tomado = (cursor.rowcount or 0) == 1
            if tomado:
                self._audit(connection, row["workspace"], {
                    "event": "REVIEW_PLAN_ROLLBACK_CLAIMED",
                    "plan_id": plan_id,
                    "job_id": row["job_id"],
                    "apply_id": row["apply_id"] or "",
                    "at": now,
                })
        return {"claimed": tomado, "plan": dict(row), "previo": previo,
                "apply_en_curso": aplicando, "token": token if tomado else None}

    def record_rollback_result(
        self, *, plan_id: str, ok: bool, now: str, operator: str, acta: dict,
        token: str | None = None,
    ) -> bool:
        """Deja el desenlace REAL de la reversion sobre el plan tomado.

        Limpia -> `rolled_back`. Se ejecuto y no salio limpia ->
        `rollback_incomplete` (algo se borro: ya no es `applied`). No llego a
        borrar nada (sin permiso, sin auditoria, con dependientes, sin
        conexion) -> el estado previo. En todos los casos se guarda el acta del
        intento: la pantalla cuenta que se intento y que paso, y se puede
        volver a intentar.

        EL DESENLACE NO PISA A OTRO (revision de #310). Se escribe solo sobre la
        reserva que lo produjo: `state='rolling_back' AND reserva_token=?`. Si
        la reserva ya no es esa (se dio por huerfana y la tomo otro intento),
        el estado NO se toca y el desenlace real va a la cadena como
        `REVIEW_PLAN_ROLLBACK_RESULT_AFTER_RELEASE`, para que no se pierda.
        Devuelve si se escribio sobre la reserva.
        """
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM sealed_plans WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if row is None:
                raise KeyError(plan_id)
            try:
                anterior = json.loads(row["rollback_outcome_json"] or "{}")
            except (TypeError, ValueError):
                anterior = {}
            if not isinstance(anterior, dict):
                anterior = {}
            informe_previo = anterior.get("report") or anterior.get("previous_report")
            ya_borro = acta.get("report") is not None or informe_previo is not None
            acta = dict(acta)
            if acta.get("report") is None and informe_previo is not None:
                # Se conserva el informe del intento que SI borro: es lo que
                # explica por que el plan ya no esta como lo dejo el apply.
                acta["previous_report"] = informe_previo
            if ok:
                destino = self.ESTADO_REVERTIDO
            elif ya_borro or acta.get("borrado_incierto"):
                # Este intento, o uno anterior, llego a ejecutarse: el grafo ya
                # no es el del apply, aunque este intento no tocara nada. Y si
                # NO SE SABE cuanto se borro (la conexion cayo al confirmar),
                # tampoco se puede volver a `applied`: eso afirmaria que el
                # grafo esta intacto.
                destino = self.ESTADO_REVERSION_INCOMPLETA
            else:
                destino = row["state_before_rollback"] or self.ESTADO_APLICADO
            cursor = connection.execute(
                """UPDATE sealed_plans
                   SET state=?, rolled_back_at=?, rollback_outcome_json=?,
                       reserva_token=NULL
                   WHERE plan_id=? AND state=?
                     AND coalesce(reserva_token, '') = ?""",
                (destino, now if ok else row["rolled_back_at"], canonical(acta),
                 plan_id, self.ESTADO_REVIRTIENDO, token or ""),
            )
            if (cursor.rowcount or 0) != 1:
                # La reserva ya no era esta: NO se escribe el estado. El
                # desenlace REAL de Neo4j queda en la cadena.
                self._audit(connection, row["workspace"], {
                    "event": "REVIEW_PLAN_ROLLBACK_RESULT_AFTER_RELEASE",
                    "plan_id": plan_id,
                    "job_id": row["job_id"],
                    "apply_id": row["apply_id"] or "",
                    "operator": operator,
                    "ok": bool(ok),
                    "outcome": str(acta.get("outcome") or ""),
                    "hechos": acta.get("hechos") or {},
                    "borrado_incierto": bool(acta.get("borrado_incierto")),
                    "estado_encontrado": row["state"],
                    "at": now,
                })
                return False
            self._audit(connection, row["workspace"], {
                "event": "REVIEW_PLAN_ROLLED_BACK" if ok else "REVIEW_PLAN_ROLLBACK_FAILED",
                "plan_id": plan_id,
                "job_id": row["job_id"],
                "apply_id": row["apply_id"] or "",
                "operator": operator,
                "outcome": str(acta.get("outcome") or ""),
                "hechos": acta.get("hechos") or {},
                "dependents": len(acta.get("dependents") or ()),
                "borrado_incierto": bool(acta.get("borrado_incierto")),
                "at": now,
            })
        return True

    #: Sin latido durante esto, una reversion se da por interrumpida. NO es
    #: cuanto puede durar: una reversion lenta que sigue latiendo no se libera
    #: nunca (revision de #310); solo la que dejo de latir.
    PLAZO_REVERSION_HUERFANA_S = LATIDO_VIVO_S

    def liberar_reversiones_huerfanas(self, *, now: str, workspace: str | None = None,
                                      plazo_s: int | None = None) -> list[str]:
        """`rolling_back` HUERFANOS -> `rollback_incomplete`. Devuelve sus `plan_id`.

        Como el `running` huerfano de la cola: si el proceso que deshacia murio
        (reinicio, OOM), la fila se quedaria en `rolling_back` para siempre y
        la pantalla diria `ROLLBACK_IN_FLIGHT` sin fin. Cuando su LATIDO
        caduca (no cuando pasa un tiempo desde que empezo) se da
        por INTERRUMPIDA, y como no se sabe si llego a confirmar el borrado,
        va a `rollback_incomplete` con `borrado_incierto` (nunca de vuelta a
        `applied`): se puede reintentar, y repetirla no borra de mas.
        """
        with self.transaction() as connection:
            return self._liberar_huerfanas_en(
                connection, now=now, workspace=workspace, plazo_s=plazo_s)

    def _liberar_huerfanas_en(self, connection, *, now: str, workspace: str | None,
                              plazo_s: int | None = None) -> list[str]:
        """Lo mismo, DENTRO de una transaccion ya abierta (la de quien toma un plan)."""
        plazo = self.PLAZO_REVERSION_HUERFANA_S if plazo_s is None else plazo_s
        # Sin una hora legible no se puede medir el latido: no se libera nada
        # (liberar una reversion viva seria peor que esperar).
        limite = self._limite_de_vida(now, plazo)
        if limite is None:
            return []
        liberados: list[str] = []
        consulta = (
            "SELECT * FROM sealed_plans WHERE state=? "
            "AND coalesce(latido_at, rollback_claimed_at, '') < ?")
        parametros: list = [self.ESTADO_REVIRTIENDO, limite]
        if workspace is not None:
            consulta += " AND workspace=?"
            parametros.append(workspace)
        for row in connection.execute(consulta, parametros).fetchall():
            acta = {"ok": False, "outcome": "ERROR", "interrumpida": True,
                    "borrado_incierto": True}
            cursor = connection.execute(
                """UPDATE sealed_plans SET state=?, rollback_outcome_json=?,
                          reserva_token=NULL
                   WHERE plan_id=? AND state=?""",
                (self.ESTADO_REVERSION_INCOMPLETA, canonical(acta),
                 row["plan_id"], self.ESTADO_REVIRTIENDO),
            )
            if (cursor.rowcount or 0) != 1:
                continue
            liberados.append(row["plan_id"])
            self._audit(connection, row["workspace"], {
                "event": "REVIEW_PLAN_ROLLBACK_INTERRUPTED",
                "plan_id": row["plan_id"],
                "job_id": row["job_id"],
                "apply_id": row["apply_id"] or "",
                "claimed_at": row["rollback_claimed_at"] or "",
                "ultimo_latido": row["latido_at"] or "",
                "at": now,
            })
        return liberados

    def append_audit_event(self, workspace: str, event: dict) -> None:
        """Un evento suelto en la cadena encadenada, en su propia transaccion.

        Es el registro de auditoria del WRITER cuando revierte desde el panel
        (`v3_apply._AuditoriaDelAlmacen`): la misma cadena que la de la revision,
        no un fichero aparte que nadie mira.
        """
        with self.transaction() as connection:
            self._audit(connection, workspace, event)

    @staticmethod
    def _altas_omitidas_de(row) -> list:
        """`["<entity_id>:<code>", ...]` de las altas aprobadas que el plan no trae."""
        try:
            crudo = row["altas_omitidas_json"]
        except (KeyError, IndexError):
            return []
        try:
            entradas = json.loads(crudo) if crudo else []
        except (TypeError, ValueError):
            return []
        return sorted(
            f"{e.get('entity_id')}:{e.get('code')}" for e in entradas
            if isinstance(e, dict) and e.get("entity_id") and e.get("code")
        ) if isinstance(entradas, list) else []

    @staticmethod
    def _existentes_de(crudo) -> list:
        """Las entidades que el sellado vio ya en el grafo, o `[]` si no consta."""
        try:
            entradas = json.loads(crudo) if crudo else []
        except (TypeError, ValueError):
            return []
        return [e for e in entradas if isinstance(e, dict) and e.get("entity_id")] \
            if isinstance(entradas, list) else []

    # -- POLITICA DE ACEPTACION AUTOMATICA ------------------------------------
    #
    # Su interruptor y su acta viven AQUI, en la misma autoridad que las
    # decisiones que la politica registra, y cada cambio entra en la MISMA
    # cadena de auditoria encadenada. El interruptor es global (uno por
    # despliegue); sus eventos van a la cadena `AMBITO_POLITICA`, que no puede
    # confundirse con un workspace (un identificador de juego no lleva `*`).

    CLAVE_POLITICA = "aceptacion_automatica"
    AMBITO_POLITICA = "*"
    CORRIDA_EN_CURSO = "en_curso"

    def politica_estado(self, *, quien: str, ahora: str) -> dict[str, Any]:
        """Estado del interruptor. ACTIVO por omision, y la omision se ANOTA.

        La primera vez que se pregunta sin ningun ajuste, se registra la
        activacion por omision (con su autor y su momento, auditada): «activa
        desde» no puede ser un valor inventado al leer, tiene que constar. Solo
        se procesan las corridas terminadas desde ese instante: lo que ya
        esperaba revision antes de existir la politica no se toca solo.
        """
        with self.transaction() as connection:
            fila = connection.execute(
                """SELECT valor, quien, cuando FROM politica_ajustes
                   WHERE clave=? ORDER BY seq DESC LIMIT 1""",
                (self.CLAVE_POLITICA,),
            ).fetchone()
            if fila is None:
                self.verify_audit_chain(connection, self.AMBITO_POLITICA)
                connection.execute(
                    """INSERT INTO politica_ajustes (clave, valor, quien, cuando)
                       VALUES (?, '1', ?, ?)""",
                    (self.CLAVE_POLITICA, quien, ahora),
                )
                self._audit(connection, self.AMBITO_POLITICA, {
                    "event": "AUTO_ACCEPTANCE_POLICY_ENABLED",
                    "por_omision": True,
                    "quien": quien,
                    "cuando": ahora,
                })
                return {"activa": True, "desde": ahora, "quien": quien, "cuando": ahora}
        activa = fila["valor"] == "1"
        return {
            "activa": activa,
            "desde": fila["cuando"] if activa else None,
            "quien": fila["quien"],
            "cuando": fila["cuando"],
        }

    def fijar_politica(self, *, activa: bool, quien: str, ahora: str) -> dict[str, Any]:
        """Enciende o apaga la politica. Auditado; append-only."""
        if not quien:
            raise ValueError("un cambio de politica sin autor no es un cambio")
        with self.transaction() as connection:
            self.verify_audit_chain(connection, self.AMBITO_POLITICA)
            connection.execute(
                """INSERT INTO politica_ajustes (clave, valor, quien, cuando)
                   VALUES (?, ?, ?, ?)""",
                (self.CLAVE_POLITICA, "1" if activa else "0", quien, ahora),
            )
            self._audit(connection, self.AMBITO_POLITICA, {
                "event": ("AUTO_ACCEPTANCE_POLICY_ENABLED" if activa
                          else "AUTO_ACCEPTANCE_POLICY_DISABLED"),
                "por_omision": False,
                "quien": quien,
                "cuando": ahora,
            })
        return {"activa": activa, "desde": ahora if activa else None,
                "quien": quien, "cuando": ahora}

    def reclamar_corrida(self, *, workspace: str, job_id: str, politica: str,
                         ahora: str) -> bool:
        """Toma UNA corrida para la politica. `False` si ya la tomo alguien.

        La clave primaria hace que dos procesos del visor no la procesen dos
        veces. Una corrida tomada no se vuelve a tomar sola: si el proceso
        muere a medias queda `en_curso` y se ve en la pantalla de
        administracion, en vez de reintentarse a ciegas.
        """
        with self.transaction() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO aceptacion_corridas
                   (workspace, job_id, politica, estado, reclamada_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (workspace, job_id, politica, self.CORRIDA_EN_CURSO, ahora),
            )
            return bool(cursor.rowcount)

    def cerrar_corrida(
        self,
        *,
        workspace: str,
        job_id: str,
        estado: str,
        resumen: dict[str, Any],
        excepciones: list,
        ahora: str,
    ) -> None:
        """El acta de la corrida, sus excepciones y su evento de auditoria.

        En UNA transaccion: o queda todo, o nada. `excepciones` son tuplas
        `(proposal_id, grupo, etiqueta, motivos)`.
        """
        with self.transaction() as connection:
            self.verify_audit_chain(connection, workspace)
            connection.execute(
                """UPDATE aceptacion_corridas
                   SET estado=?, resumen_json=?, procesada_at=?
                   WHERE workspace=? AND job_id=?""",
                (estado, canonical(resumen), ahora, workspace, job_id),
            )
            for proposal_id, grupo, etiqueta, motivos in excepciones:
                connection.execute(
                    """INSERT OR REPLACE INTO aceptacion_excepciones
                       (workspace, job_id, proposal_id, grupo, etiqueta, motivos_json)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (workspace, job_id, proposal_id, grupo, etiqueta,
                     canonical(list(motivos))),
                )
            self._audit(connection, workspace, {
                "event": "AUTO_ACCEPTANCE_RUN",
                "job_id": job_id,
                "estado": estado,
                "resumen": resumen,
                "cuando": ahora,
            })

    def corridas_de_politica(self, *, limite: int = 50) -> list[dict[str, Any]]:
        with self.connection() as connection:
            filas = connection.execute(
                """SELECT * FROM aceptacion_corridas
                   ORDER BY reclamada_at DESC, job_id LIMIT ?""",
                (int(limite),),
            ).fetchall()
        salida = []
        for fila in filas:
            datos = dict(fila)
            try:
                datos["resumen"] = json.loads(datos.pop("resumen_json") or "{}")
            except (TypeError, ValueError):  # pragma: no cover - fila corrupta
                datos["resumen"] = {}
            salida.append(datos)
        return salida

    def corrida_reclamada(self, *, workspace: str, job_id: str) -> bool:
        with self.connection() as connection:
            fila = connection.execute(
                "SELECT 1 FROM aceptacion_corridas WHERE workspace=? AND job_id=?",
                (workspace, job_id),
            ).fetchone()
        return fila is not None

    def excepciones_de_politica(self, workspace: str) -> dict[str, dict[str, Any]]:
        """`proposal_id -> {grupo, etiqueta, motivos}` del workspace."""
        with self.connection() as connection:
            filas = connection.execute(
                """SELECT proposal_id, grupo, etiqueta, motivos_json
                   FROM aceptacion_excepciones WHERE workspace=?
                   ORDER BY job_id, proposal_id""",
                (workspace,),
            ).fetchall()
        salida: dict[str, dict[str, Any]] = {}
        for fila in filas:
            try:
                motivos = json.loads(fila["motivos_json"] or "[]")
            except (TypeError, ValueError):  # pragma: no cover - fila corrupta
                motivos = []
            salida[str(fila["proposal_id"])] = {
                "grupo": fila["grupo"], "etiqueta": fila["etiqueta"], "motivos": motivos,
            }
        return salida

    def _audit(self, connection: sqlite3.Connection, workspace: str, event: dict) -> None:
        """Una entrada en la MISMA cadena de auditoría encadenada que ya existe.

        No se crea un registro nuevo: `decision_audit` ya es append-only y
        encadenada por hash, y meter los eventos de plan en otra tabla haría
        que la historia de una revisión hubiera que leerla en dos sitios.
        """
        previous = connection.execute(
            """SELECT record_hash FROM decision_audit
               WHERE workspace=? ORDER BY audit_seq DESC LIMIT 1""",
            (workspace,),
        ).fetchone()
        previous_hash = previous["record_hash"] if previous else None
        record_hash = digest({"previous_hash": previous_hash, **event})
        connection.execute(
            """INSERT INTO decision_audit
               (workspace, event_type, event_json, previous_hash, record_hash)
               VALUES (?, ?, ?, ?, ?)""",
            (workspace, event["event"], canonical(event), previous_hash, record_hash),
        )

    def audit_events(self, workspace: str) -> list:
        """La cadena de auditoría del workspace, ENTERA y en orden.

        Es el ÚNICO lector de `decision_audit`. Reusar esa tabla para los
        eventos de plan fue el argumento para no crear un registro nuevo; si
        nadie la leyera, ese argumento no sostendría nada y la cadena sería de
        sólo escritura.
        """
        with self.connection() as connection:
            rows = connection.execute(
                """SELECT event_type, event_json, previous_hash, record_hash
                   FROM decision_audit WHERE workspace=? ORDER BY audit_seq""",
                (workspace,),
            ).fetchall()
        return [
            {
                "event_type": row["event_type"],
                "previous_hash": row["previous_hash"],
                "record_hash": row["record_hash"],
                **json.loads(row["event_json"]),
            }
            for row in rows
        ]

    def verify_audit_chain(self, connection: sqlite3.Connection, workspace: str) -> None:
        """RECOMPUTA la cadena encadenada por hash. Levanta si no verifica.

        Se llama DENTRO de la transacción del sellado, y ése es el punto: la
        cadena deja de ser un adorno que se escribe y nadie mira, y pasa a ser
        una precondición del acto que más importa. Si está rota, no se sella:
        lo que se escribiera encima no sería auditable.
        """
        rows = connection.execute(
            """SELECT event_type, event_json, previous_hash, record_hash
               FROM decision_audit WHERE workspace=? ORDER BY audit_seq""",
            (workspace,),
        ).fetchall()
        anterior = None
        for indice, row in enumerate(rows):
            if row["previous_hash"] != anterior:
                raise AuditChainBroken(
                    f"cadena rota en la entrada {indice + 1} del registro"
                )
            cuerpo = json.loads(row["event_json"])
            esperado = digest({"previous_hash": anterior, **cuerpo})
            if row["record_hash"] != esperado:
                raise AuditChainBroken(
                    f"hash no corresponde al contenido en la entrada {indice + 1}"
                )
            anterior = row["record_hash"]

    def audit_stale(self, event: dict[str, Any]) -> None:
        with self.transaction() as connection:
            previous = connection.execute(
                """SELECT record_hash FROM decision_audit
                   WHERE workspace=? ORDER BY audit_seq DESC LIMIT 1""",
                (event["workspace"],),
            ).fetchone()
            previous_hash = previous["record_hash"] if previous else None
            record_hash = digest({"previous_hash": previous_hash, **event})
            connection.execute(
                """INSERT INTO decision_audit
                   (workspace, event_type, event_json, previous_hash, record_hash)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    event["workspace"],
                    event["event"],
                    canonical(event),
                    previous_hash,
                    record_hash,
                ),
            )

    def project_outbox(self, workspace: str, now: str) -> int:
        """Idempotently materialise candidates and mark events in one commit."""
        projected = 0
        with self.transaction() as connection:
            rows = connection.execute(
                """SELECT event_id, payload_json FROM glossary_outbox
                   WHERE workspace=? AND processed_at IS NULL ORDER BY event_id""",
                (workspace,),
            ).fetchall()
            for row in rows:
                payload = json.loads(row["payload_json"])
                for candidate in payload.get("candidates") or []:
                    candidate_id = candidate["candidate_id"]
                    existing = connection.execute(
                        """SELECT candidate_json FROM glossary_candidates
                           WHERE workspace=? AND candidate_id=?""",
                        (workspace, candidate_id),
                    ).fetchone()
                    item = json.loads(existing["candidate_json"]) if existing else candidate
                    if existing:
                        item["source_ids"] = sorted(
                            set(item["source_ids"]) | set(candidate["source_ids"])
                        )
                        item["episode_ids"] = sorted(
                            set(item["episode_ids"]) | set(candidate["episode_ids"])
                        )
                        item["evidence"] = sorted(
                            {
                                canonical(value): value
                                for value in item["evidence"] + candidate["evidence"]
                            }.values(),
                            key=canonical,
                        )
                        item["origin"]["human_decision_ids"] = sorted(
                            set(item["origin"]["human_decision_ids"])
                            | set(candidate["origin"]["human_decision_ids"])
                        )
                        item["origin"]["proposal_ids"] = sorted(
                            set(item["origin"]["proposal_ids"])
                            | set(candidate["origin"]["proposal_ids"])
                        )
                    item["occurrence_count"] = len(item["origin"]["human_decision_ids"])
                    item["source_count"] = len(item["source_ids"])
                    item["candidate_hash"] = digest(
                        {key: value for key, value in item.items() if key != "candidate_hash"}
                    )
                    connection.execute(
                        """INSERT INTO glossary_candidates
                           (workspace, candidate_id, candidate_json, candidate_hash)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(workspace, candidate_id) DO UPDATE SET
                             candidate_json=excluded.candidate_json,
                             candidate_hash=excluded.candidate_hash""",
                        (
                            workspace,
                            candidate_id,
                            canonical(item),
                            item["candidate_hash"],
                        ),
                    )
                connection.execute(
                    "UPDATE glossary_outbox SET processed_at=?, last_error=NULL WHERE event_id=?",
                    (now, row["event_id"]),
                )
                projected += 1
        return projected

    def candidates(self, workspace: str) -> list[dict[str, Any]]:
        with self.connection() as connection:
            rows = connection.execute(
                """SELECT candidate_json FROM glossary_candidates
                   WHERE workspace=? ORDER BY candidate_id""",
                (workspace,),
            ).fetchall()
        return [json.loads(row["candidate_json"]) for row in rows]

    #: P3 · A47 — los dos desenlaces que puede tener un candidato de glosario.
    #: Hasta aquí todo candidato nacía y se quedaba `PROPOSED`; ahora un
    #: ADMINISTRADOR puede incorporarlo al glosario del juego o descartarlo.
    #: La decisión NO borra ni reescribe la historia del candidato: cambia su
    #: `status`, añade `resolution` y deja un evento en la MISMA cadena de
    #: auditoría encadenada (`decision_audit`) que ya usan las decisiones.
    ESTADOS_RESUELTOS = ("PROMOTED", "DISCARDED")

    def resolve_glossary_candidate(
        self,
        workspace: str,
        candidate_id: str,
        *,
        status: str,
        expected_hash: str,
        actor: str,
        now: str,
        detail: dict[str, Any],
    ) -> dict[str, Any]:
        """Marca el candidato como incorporado o descartado, UNA sola vez.

        Concurrencia optimista: `expected_hash` es el `candidate_hash` que vio
        quien decide. Si el candidato cambió (otra corrección lo amplió) o ya
        está resuelto, se levanta y no se toca nada.
        """
        if status not in self.ESTADOS_RESUELTOS:
            raise ValueError("estado de candidato no admitido")
        with self.transaction() as connection:
            fila = connection.execute(
                "SELECT candidate_json, candidate_hash FROM glossary_candidates "
                "WHERE workspace = ? AND candidate_id = ?",
                (workspace, candidate_id),
            ).fetchone()
            if fila is None:
                raise GlossaryCandidateNotFound(candidate_id)
            item = json.loads(fila["candidate_json"])
            if item.get("status", "PROPOSED") != "PROPOSED":
                raise GlossaryCandidateAlreadyResolved(str(item.get("status")))
            if fila["candidate_hash"] != expected_hash:
                raise GlossaryCandidateChanged(candidate_id)
            previo = fila["candidate_hash"]
            item["status"] = status
            item["resolution"] = {"status": status, "by": actor, "at": now, **detail}
            item["candidate_hash"] = digest(
                {key: value for key, value in item.items() if key != "candidate_hash"}
            )
            connection.execute(
                "UPDATE glossary_candidates SET candidate_json = ?, candidate_hash = ? "
                "WHERE workspace = ? AND candidate_id = ?",
                (canonical(item), item["candidate_hash"], workspace, candidate_id),
            )
            self._audit(connection, workspace, {
                "event": "GLOSSARY_CANDIDATE_" + status,
                "workspace": workspace,
                "candidate_id": candidate_id,
                "previous_candidate_hash": previo,
                "candidate_hash": item["candidate_hash"],
                "actor": actor,
                "timestamp": now,
                "detail": detail,
            })
        return item


class GlossaryCandidateNotFound(LookupError):
    """El candidato no existe en ese workspace."""


class GlossaryCandidateAlreadyResolved(RuntimeError):
    """El candidato ya se incorporó o se descartó: no se decide dos veces."""


class GlossaryCandidateChanged(RuntimeError):
    """El candidato cambió desde que se leyó (huella distinta)."""
