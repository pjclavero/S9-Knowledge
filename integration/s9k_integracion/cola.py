"""Cola de trabajos de ingesta en SQLite: reclamación, latido, huérfanos, cancelación, límites y checkpoint.

Adaptado de la cola de la V3 (`legacy/v3/data-engine/app/jobs/job_store.py@v3-archivada`): reclamación atómica
con `BEGIN IMMEDIATE`, guarda de propietario (solo el dueño vivo cierra su trabajo), latido que no revive un
trabajo ya liberado y recuperación de huérfanos que GASTA un intento (morir a mitad de un trabajo es un intento).
Lo nuevo respecto a la V3:

- estados y etapas del contrato (`s9k_contrato.ejecucion`): el progreso se publica como `JobProgress`, que
  valida que nada se declare completo sin serlo;
- checkpoint por fragmento (`fragmentos_hechos`): un fragmento cuenta como hecho solo con la escritura
  confirmada en el recibo del escritor. No depende del trabajo: una continuación o un reintento no repite lo
  confirmado;
- parada de emergencia: el trabajo queda `parcial`, reanudable y marcado `requiere_decision`, y la cola entera
  queda DETENIDA (tabla `paradas`, persistente): ningún worker reclama nada, tampoco tras relanzarlo, hasta que
  una persona la levante con autor y motivo (`levantar_parada`). Solo `reanudar()` crea la continuación. Se guardan
  TODAS las paradas en pie y solo se levantan si quien lo decide las ha visto todas;
- páginas no leídas (sin texto, OCR fallido, ilegibles): cuentan como fragmentos fallidos del trabajo
  (`paginas_sin_leer`), que nunca se declara completo con ellas;
- revisión del documento (la del inventario, que es la `document_revision` del escritor): forma parte de la
  clave del trabajo y del checkpoint, así que A→B→A o una baja seguida de un regreso se reprocesan;
- cada reclamación lleva su propio identificador (`bloqueado_por`): un worker viejo con el mismo nombre no
  puede latir ni cerrar el trabajo que otro reclamó después;
- fallo PASAJERO (origen o escritor no disponibles): el trabajo vuelve a la cola con una espera creciente
  (`no_antes`) SIN gastar intentos, con un tope visible (`MAX_REINTENTOS_PASAJEROS`); al agotarlo, `fallido`
  y pendiente de decisión;
- un trabajo con la cancelación pedida cuyo worker muere queda `cancelado`, no vuelve a la cola;
- las decisiones sobre la cola (reanudar, resolver, levantar la parada, pausar y quitar la pausa) se registran con
  autor y motivo en la MISMA transacción que las aplica (tabla `decisiones_cola`, sin UPDATE ni DELETE);
- PAUSA (tabla `pausas`), distinta de la parada de emergencia: la decide una persona, global o por bóveda; nadie
  reclama un trabajo en pausa y el que está en marcha cede entre fragmentos (vuelve a la cola sin gastar intento ni
  pedir decisión; lo confirmado se queda). Quitar la pausa no levanta ninguna parada, ni al revés;
- un documento entra en la cola una sola vez por revisión (`encolar_documento`): pedir procesarlo otra vez, o la
  bóveda entera, no duplica nada; `resumenes` da su progreso real (fragmentos confirmados en el checkpoint).

La base vive fuera del repositorio y fuera de las bóvedas (la ruta la da el despliegue).
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable

from s9k_contrato.comun import Issue, Severidad
from s9k_contrato.ejecucion import (PLAZO_POR_TRABAJO_S, Checkpoint, DocumentProgress, JobOperation, JobProgress,
                                    JobState, Stage)
from s9k_contrato.ids import derive_id
from s9k_contrato.version import CONTRACT_VERSION

ESQUEMA = """
CREATE TABLE IF NOT EXISTS trabajos (
    job_id TEXT PRIMARY KEY,
    clave TEXT NOT NULL UNIQUE,
    vault_id TEXT NOT NULL,
    directorio TEXT NOT NULL,
    ruta TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    operacion TEXT NOT NULL,
    estado TEXT NOT NULL,
    etapa TEXT NOT NULL,
    continuacion_de TEXT,
    intentos INTEGER NOT NULL DEFAULT 0,
    max_intentos INTEGER NOT NULL DEFAULT 3,
    bloqueado_por TEXT,
    latido REAL,
    cancelacion_pedida INTEGER NOT NULL DEFAULT 0,
    requiere_decision INTEGER NOT NULL DEFAULT 0,
    document_id TEXT,
    chunking_version TEXT,
    fragmentos_total INTEGER,
    fallidos_json TEXT NOT NULL DEFAULT '[]',
    paginas_sin_leer INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    no_antes REAL,
    reintentos INTEGER NOT NULL DEFAULT 0,
    incidencias_json TEXT NOT NULL DEFAULT '[]',
    contadores_json TEXT NOT NULL DEFAULT '{}',
    creado REAL NOT NULL,
    iniciado REAL,
    actualizado REAL NOT NULL,
    terminado REAL
);
CREATE TABLE IF NOT EXISTS fragmentos_hechos (
    vault_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    chunking_version TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    confirmado REAL NOT NULL,
    PRIMARY KEY (vault_id, document_id, source_hash, chunking_version, chunk_id)
);
CREATE TABLE IF NOT EXISTS paradas (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    motivo TEXT NOT NULL,
    job_id TEXT,
    momento REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS historial_paradas (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    motivo TEXT NOT NULL,
    job_id TEXT,
    momento REAL NOT NULL,
    levantada REAL NOT NULL,
    autor TEXT NOT NULL,
    motivo_decision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pausas (
    ambito TEXT PRIMARY KEY,
    autor TEXT NOT NULL,
    motivo TEXT NOT NULL,
    momento REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisiones_cola (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    momento REAL NOT NULL,
    autor TEXT NOT NULL,
    accion TEXT NOT NULL,
    objeto TEXT NOT NULL,
    motivo TEXT NOT NULL,
    resultado TEXT NOT NULL,
    detalle TEXT NOT NULL DEFAULT '{}'
);
CREATE TRIGGER IF NOT EXISTS decisiones_cola_sin_cambios BEFORE UPDATE ON decisiones_cola
BEGIN SELECT RAISE(ABORT, 'el registro de decisiones no se modifica'); END;
CREATE TRIGGER IF NOT EXISTS decisiones_cola_sin_borrado BEFORE DELETE ON decisiones_cola
BEGIN SELECT RAISE(ABORT, 'el registro de decisiones no se borra'); END;
"""
COLUMNAS_NUEVAS = {"paginas_sin_leer": "INTEGER NOT NULL DEFAULT 0", "revision": "INTEGER NOT NULL DEFAULT 1",
                   "no_antes": "REAL", "reintentos": "INTEGER NOT NULL DEFAULT 0"}
#: Fallos pasajeros: espera creciente (base · 2ⁿ, con techo) y tope de reintentos sin gastar intentos.
ESPERA_PASAJERO_S, ESPERA_PASAJERO_MAX_S, MAX_REINTENTOS_PASAJEROS = 30.0, 3600.0, 12
#: Espera del entorno (guarda que deniega, sin turno para Stanza): vuelve a la cola tras este tiempo, sin contar.
ESPERA_ENTORNO_S = 120.0
TERMINALES = {JobState.completo, JobState.completo_sin_hechos, JobState.fallido, JobState.cancelado,
              JobState.parcial}
#: El dueño devuelve el trabajo a la cola; si pidieron cancelarlo, queda cancelado (nadie lo reclamaría). Un parámetro: ahora.
DE_VUELTA = (f"estado=CASE WHEN cancelacion_pedida=1 THEN '{JobState.cancelado.value}' ELSE '{JobState.pendiente.value}' END,"
             f" etapa=CASE WHEN cancelacion_pedida=1 THEN '{Stage.terminado.value}' ELSE '{Stage.en_cola.value}' END,"
             " terminado=CASE WHEN cancelacion_pedida=1 THEN ? END")
CONTADORES = ("entities_extracted", "entities_written", "claims_extracted", "claims_written")
#: Ámbito de la pausa global en la tabla `pausas` (un id de bóveda nunca lo es).
PAUSA_GLOBAL = "*"
#: Un trabajo en pausa no se reclama: ni con la pausa global ni con la de su bóveda.
SIN_PAUSA = f"NOT EXISTS (SELECT 1 FROM pausas WHERE pausas.ambito IN ('{PAUSA_GLOBAL}', trabajos.vault_id))"


def _iso(t: float | None) -> datetime | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc)


class ParadasSinVer(ValueError):
    """Hay paradas en pie que quien quiere levantarlas no ha visto: no se levanta ninguna."""

    def __init__(self, paradas: list[dict[str, Any]]) -> None:
        super().__init__("hay otra parada más reciente sin ver: no se levanta ninguna")
        self.paradas = paradas


def sumar_incidencias(previas: list[dict], nuevas: list[dict] | None) -> list[dict]:
    """Las previas y, detrás, las nuevas que no consten ya (una reanudación o un reintento no las repiten)."""
    out = list(previas)
    for x in nuevas or ():
        if x not in out:
            out.append(x)
    return out


class Cola:
    def __init__(self, ruta: str | Path, reloj=time.time) -> None:
        self.ruta = Path(ruta)
        self.reloj = reloj
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        with self._con() as c:
            c.executescript(ESQUEMA)
            hay = {f[1] for f in c.execute("PRAGMA table_info(trabajos)")}
            for col, tipo in COLUMNAS_NUEVAS.items():
                if col not in hay:
                    c.execute(f"ALTER TABLE trabajos ADD COLUMN {col} {tipo}")
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='parada'").fetchone():
                c.execute("BEGIN IMMEDIATE")                 # la tabla de antes solo guardaba una: sigue en pie
                c.execute("INSERT INTO paradas (motivo, job_id, momento) SELECT motivo, job_id, momento FROM parada")
                c.execute("DELETE FROM parada")
                c.execute("COMMIT")

    @contextlib.contextmanager
    def _con(self):
        """Conexión en modo autocommit (las transacciones se abren con BEGIN IMMEDIATE), cerrada al salir."""
        c = sqlite3.connect(self.ruta, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            yield c
        finally:
            c.close()

    # ------------------------------------------------------------------ alta
    def encolar(self, vault_id: str, directorio: str, ruta: str, source_hash: str, *,
                operacion: JobOperation = JobOperation.procesar, continuacion_de: str | None = None,
                max_intentos: int = 3, document_id: str | None = None, revision: int = 1) -> str:
        """Idempotente: la misma revisión del mismo documento (o la misma continuación) no se encola dos veces.
        `document_id`: el que asignó el inventario (estable al renombrar); sin él, el trabajo lo deriva de la ruta.
        `revision`: la del inventario; con ella, volver a un contenido anterior es un trabajo nuevo."""
        with self._con() as c:
            return self._encolar(c, vault_id, directorio, ruta, source_hash, operacion, continuacion_de,
                                 max_intentos, document_id, revision)

    def _encolar(self, c, vault_id: str, directorio: str, ruta: str, source_hash: str, operacion: JobOperation,
                 continuacion_de: str | None, max_intentos: int, document_id: str | None, revision: int) -> str:
        identidad = document_id or f"{directorio}/{ruta}"
        clave = "|".join([operacion.value, vault_id, identidad, source_hash, f"r{int(revision)}", continuacion_de or ""])
        job_id = derive_id("job", vault_id, clave)
        ahora = self.reloj()
        # Una continuación hereda los contadores de lo ya hecho: el cierre se decide sobre el trabajo entero.
        previo = (c.execute("SELECT contadores_json FROM trabajos WHERE job_id=?", (continuacion_de,)).fetchone()
                  if continuacion_de else None)
        c.execute("INSERT OR IGNORE INTO trabajos (job_id, clave, vault_id, directorio, ruta, source_hash, operacion,"
                  " estado, etapa, continuacion_de, max_intentos, creado, actualizado, document_id, revision,"
                  " contadores_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, clave, vault_id, directorio, ruta, source_hash, operacion.value,
                   JobState.pendiente.value, Stage.en_cola.value, continuacion_de, max_intentos, ahora, ahora,
                   document_id, int(revision), previo["contadores_json"] if previo else "{}"))
        return job_id

    def actualizar_ruta(self, vault_id: str, document_id: str, ruta: str, source_hash: str | None = None,
                        revision: int | None = None) -> int:
        """Renombrado: los trabajos aún no terminados del documento, y los que esperan una decisión (su
        reanudación leerá de ahí), leen la ruta nueva. Con `source_hash` (el contenido movido), un trabajo de ese
        mismo contenido y revisión que falló con `documento_cambiado` porque otro documento ocupó su ruta vuelve a la cola:
        su contenido no cambió, solo se movió."""
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                n = c.execute("UPDATE trabajos SET ruta=?, actualizado=? WHERE vault_id=? AND document_id=? AND"
                              " (estado IN (?,?) OR requiere_decision=1)",
                              (ruta, ahora, vault_id, document_id,
                               JobState.pendiente.value, JobState.ejecutando.value)).rowcount
                if source_hash is not None and revision is not None:
                    n += c.execute(
                        "UPDATE trabajos SET ruta=?, estado=?, etapa=?, terminado=NULL, actualizado=?, no_antes=NULL"
                        " WHERE vault_id=? AND document_id=? AND source_hash=? AND revision=? AND estado=? AND cancelacion_pedida=0"
                        " AND json_extract(incidencias_json, '$[#-1].code')='documento_cambiado'"
                        " AND NOT EXISTS (SELECT 1 FROM trabajos o WHERE o.vault_id=trabajos.vault_id AND"
                        " o.document_id=trabajos.document_id AND o.estado IN (?,?))",
                        (ruta, JobState.pendiente.value, Stage.en_cola.value, ahora, vault_id, document_id,
                         source_hash, int(revision), JobState.fallido.value, JobState.pendiente.value,
                         JobState.ejecutando.value)).rowcount
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return n

    def baja_documento(self, vault_id: str, document_id: str, retirar: Callable[[], Any]) -> tuple[bool, Any]:
        """Baja de un documento sin carreras con los workers. Con la cola BLOQUEADA para escribir (ningún worker
        reclama, late ni confirma mientras tanto):
        - si algún trabajo del documento está en marcha, no se toca NADA y se devuelve (False, n.º en marcha):
          la baja se repite cuando termine (cancelar lo que hay en marcha o lo pendiente sin haber retirado la
          fuente dejaría el documento sin procesar si vuelve con el mismo contenido);
        - si no, se llama a `retirar()` (el escritor); si falla, no se toca nada; si va bien, los trabajos
          pendientes del documento quedan cancelados y los que esperaban decisión dejan de esperarla, y se
          devuelve (True, lo que devolvió `retirar`)."""
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                n = c.execute("SELECT COUNT(*) FROM trabajos WHERE vault_id=? AND document_id=? AND estado=?",
                              (vault_id, document_id, JobState.ejecutando.value)).fetchone()[0]
                if n:
                    c.execute("ROLLBACK")
                    return False, n
                r = retirar()
                c.execute("UPDATE trabajos SET estado=?, etapa=?, terminado=?, actualizado=?, incidencias_json="
                          "json_insert(incidencias_json, '$[#]', json(?)) WHERE vault_id=? AND document_id=? AND estado=?",
                          (JobState.cancelado.value, Stage.terminado.value, ahora, ahora,
                           json.dumps({"code": "cancelado_por_baja", "message_es": "documento dado de baja"}),
                           vault_id, document_id, JobState.pendiente.value))
                c.execute("UPDATE trabajos SET requiere_decision=0, actualizado=? WHERE vault_id=? AND document_id=?"
                          " AND requiere_decision=1", (ahora, vault_id, document_id))
                c.execute("COMMIT")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
        return True, r

    def continuaciones(self, job_id: str) -> int:
        """Cuántas continuaciones lleva la cadena que termina en `job_id`."""
        n, actual = 0, self.trabajo(job_id)["continuacion_de"]
        while actual is not None and n < 10_000:
            n += 1
            actual = self.trabajo(actual)["continuacion_de"]
        return n

    def trabajo(self, job_id: str) -> dict[str, Any]:
        with self._con() as c:
            f = c.execute("SELECT * FROM trabajos WHERE job_id=?", (job_id,)).fetchone()
        if f is None:
            raise KeyError(job_id)
        return dict(f)

    def trabajos(self, *, estado: JobState | None = None, requiere_decision: bool | None = None) -> list[dict[str, Any]]:
        sql, params = "SELECT * FROM trabajos WHERE 1=1", []
        if estado is not None:
            sql, params = sql + " AND estado=?", [*params, JobState(estado).value]
        if requiere_decision is not None:
            sql, params = sql + " AND requiere_decision=?", [*params, int(requiere_decision)]
        with self._con() as c:
            return [dict(f) for f in c.execute(sql + " ORDER BY creado, job_id", params)]

    # ------------------------------------------------------------------ reclamación y latido (V3)
    def reclamar(self, worker_id: str) -> dict[str, Any] | None:
        """Cada reclamación tiene identificador propio (`bloqueado_por` = worker + sufijo aleatorio): las
        operaciones del dueño se hacen con él, no con el nombre del worker."""
        ahora = self.reloj()
        reclamacion = f"{worker_id}#{uuid.uuid4().hex[:16]}"
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                if c.execute("SELECT 1 FROM paradas").fetchone():      # cola detenida: nadie reclama nada
                    c.execute("COMMIT")
                    return None
                f = c.execute("SELECT job_id FROM trabajos WHERE estado=? AND cancelacion_pedida=0 AND"
                              f" requiere_decision=0 AND (no_antes IS NULL OR no_antes <= ?) AND {SIN_PAUSA}"
                              " ORDER BY creado, job_id LIMIT 1", (JobState.pendiente.value, ahora)).fetchone()
                if f is None:
                    c.execute("COMMIT")
                    return None
                c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=?, latido=?, actualizado=?,"
                          " iniciado=COALESCE(iniciado, ?) WHERE job_id=? AND estado=?",
                          (JobState.ejecutando.value, Stage.leyendo.value, reclamacion, ahora, ahora, ahora,
                           f["job_id"], JobState.pendiente.value))
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return self.trabajo(f["job_id"])

    def _del_dueno(self, c, job_id: str, worker_id: str, sql: str, params: tuple) -> bool:
        cur = c.execute(sql + " WHERE job_id=? AND estado=? AND bloqueado_por=?",
                        (*params, job_id, JobState.ejecutando.value, worker_id))
        return cur.rowcount > 0

    def latido(self, job_id: str, worker_id: str) -> bool:
        """Solo si el trabajo sigue siendo de este worker: un worker viejo no revive un trabajo liberado."""
        ahora = self.reloj()
        with self._con() as c:
            return self._del_dueno(c, job_id, worker_id, "UPDATE trabajos SET latido=?, actualizado=?", (ahora, ahora))

    def sigue_siendo_de(self, job_id: str, worker_id: str) -> bool:
        t = self.trabajo(job_id)
        return t["estado"] == JobState.ejecutando.value and t["bloqueado_por"] == worker_id

    def liberar_huerfanos(self, plazo_s: float) -> list[str]:
        """Trabajos `ejecutando` sin latido desde hace `plazo_s`: gastan un intento y vuelven a la cola, o fallan
        si no les quedan. Nunca se pierde un trabajo: o vuelve a la cola o queda en un estado terminal."""
        ahora = self.reloj()
        afectados = []
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            filas = c.execute("SELECT job_id, intentos, max_intentos, incidencias_json, cancelacion_pedida FROM"
                              " trabajos WHERE estado=? AND latido < ?",
                              (JobState.ejecutando.value, ahora - plazo_s)).fetchall()
            for f in filas:
                intentos = f["intentos"] + 1
                if f["cancelacion_pedida"]:       # pidieron cancelarlo y su worker murió: cancelado, no a la cola
                    inc = json.loads(f["incidencias_json"]) + [{"code": "cancelado",
                                                                "message_es": "cancelado a petición (worker sin latido)"}]
                    c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, actualizado=?, terminado=?,"
                              " incidencias_json=? WHERE job_id=?",
                              (JobState.cancelado.value, Stage.terminado.value, ahora, ahora,
                               json.dumps(inc, ensure_ascii=False), f["job_id"]))
                elif intentos < f["max_intentos"]:
                    c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, latido=NULL, intentos=?,"
                              " actualizado=? WHERE job_id=?",
                              (JobState.pendiente.value, Stage.en_cola.value, intentos, ahora, f["job_id"]))
                else:
                    inc = json.loads(f["incidencias_json"]) + [{"code": "worker_sin_latido",
                                                                "message_es": "worker sin latido y sin intentos"}]
                    # Sin intentos: fallido y pendiente de decisión (que no se pierda de la lista de una persona).
                    c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, intentos=?, actualizado=?,"
                              " terminado=?, requiere_decision=1, incidencias_json=? WHERE job_id=?",
                              (JobState.fallido.value, Stage.terminado.value, intentos, ahora, ahora,
                               json.dumps(inc), f["job_id"]))
                afectados.append(f["job_id"])
            c.execute("COMMIT")
        return afectados

    # ------------------------------------------------------------------ cancelación
    def pedir_cancelacion(self, job_id: str) -> str:
        """Pendiente: se cancela ya. En ejecución: el worker para entre fragmentos (lo confirmado se queda). Terminado: no hay
        nada que cancelar y no se toca."""
        ahora = self.reloj()
        with self._con() as c:
            cur = c.execute("UPDATE trabajos SET estado=?, etapa=?, terminado=?, actualizado=? WHERE job_id=? AND estado=?",
                            (JobState.cancelado.value, Stage.terminado.value, ahora, ahora, job_id,
                             JobState.pendiente.value))
            if cur.rowcount:
                return JobState.cancelado.value
            c.execute("UPDATE trabajos SET cancelacion_pedida=1, actualizado=? WHERE job_id=? AND estado=?",
                      (ahora, job_id, JobState.ejecutando.value))
        return self.trabajo(job_id)["estado"]

    def cancelacion_pedida(self, job_id: str) -> bool:
        return bool(self.trabajo(job_id)["cancelacion_pedida"])

    # ------------------------------------------------------------------ progreso y checkpoint
    def anotar(self, job_id: str, worker_id: str, **campos: Any) -> bool:
        ahora = self.reloj()
        sets = ", ".join(f"{k}=?" for k in campos)
        with self._con() as c:
            return self._del_dueno(c, job_id, worker_id, f"UPDATE trabajos SET {sets}, actualizado=?",
                                   (*campos.values(), ahora))

    def confirmar_fragmentos(self, job_id: str, vault_id: str, document_id: str, source_hash: str,
                             chunking_version: str, chunk_ids: Iterable[str]) -> None:
        ahora = self.reloj()
        with self._con() as c:
            c.executemany("INSERT OR IGNORE INTO fragmentos_hechos VALUES (?,?,?,?,?,?,?)",
                          [(vault_id, document_id, source_hash, chunking_version, x, job_id, ahora) for x in chunk_ids])

    def hechos(self, vault_id: str, document_id: str, source_hash: str, chunking_version: str) -> set[str]:
        with self._con() as c:
            return {f[0] for f in c.execute("SELECT chunk_id FROM fragmentos_hechos WHERE vault_id=? AND document_id=?"
                                            " AND source_hash=? AND chunking_version=?",
                                            (vault_id, document_id, source_hash, chunking_version))}

    def terminar(self, job_id: str, worker_id: str, estado: JobState, *, requiere_decision: bool = False,
                 incidencias: list[dict] | None = None) -> bool:
        ahora = self.reloj()
        t = self.trabajo(job_id)
        inc = sumar_incidencias(json.loads(t["incidencias_json"]), incidencias)
        with self._con() as c:
            return self._del_dueno(c, job_id, worker_id,
                                   "UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, terminado=?, actualizado=?,"
                                   " requiere_decision=?, incidencias_json=?",
                                   (estado.value, Stage.terminado.value, ahora, ahora, int(requiere_decision),
                                    json.dumps(inc, ensure_ascii=False)))

    def aplazar(self, job_id: str, reclamacion: str, codigo: str, mensaje: str,
                incidencias: list[dict] | None = None, *, cuenta: bool = True) -> JobState:
        """Fallo PASAJERO: vuelve a la cola tras una espera creciente, sin gastar un intento. Con el tope de
        reintentos agotado: `fallido`, reintentable y pendiente de decisión (nunca un bucle infinito).
        `cuenta=False`: espera del ENTORNO (guarda, turno de Stanza), no del documento: no suma reintentos, no
        lleva a decisión humana y vuelve tras `ESPERA_ENTORNO_S`.
        `incidencias`: lo que el intento dejó (fragmentos fallidos, avisos de lectura); se conservan, sin repetir
        las que ya constan."""
        ahora = self.reloj()
        t = self.trabajo(job_id)
        n = int(t["reintentos"]) + (1 if cuenta else 0)
        previas = sumar_incidencias(json.loads(t["incidencias_json"]), incidencias)
        if cuenta and n > MAX_REINTENTOS_PASAJEROS:
            inc = previas + [{
                "code": "reintentos_agotados", "retryable": True,
                "message_es": f"{mensaje}; {MAX_REINTENTOS_PASAJEROS} reintentos sin éxito: pendiente de decisión"}]
            with self._con() as c:
                self._del_dueno(c, job_id, reclamacion,
                                "UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, terminado=?, actualizado=?,"
                                " requiere_decision=1, incidencias_json=?",
                                (JobState.fallido.value, Stage.terminado.value, ahora, ahora,
                                 json.dumps(inc, ensure_ascii=False)))
            return JobState.fallido
        espera = min(ESPERA_PASAJERO_S * 2 ** (n - 1), ESPERA_PASAJERO_MAX_S) if cuenta else ESPERA_ENTORNO_S
        detalle = (f"reintento {n} de {MAX_REINTENTOS_PASAJEROS} en {int(espera)} s" if cuenta else
                   f"espera del entorno, sin gastar reintentos; de nuevo en {int(espera)} s")
        inc = [x for x in previas if x.get("code") != codigo] + [{
            "code": codigo, "retryable": True, "message_es": f"{mensaje}; {detalle}"}]
        with self._con() as c:
            self._del_dueno(c, job_id, reclamacion,
                            f"UPDATE trabajos SET {DE_VUELTA}, bloqueado_por=NULL, latido=NULL, actualizado=?,"
                            " no_antes=?, reintentos=?, incidencias_json=?",
                            (ahora, ahora, ahora + espera, n,
                             json.dumps(inc, ensure_ascii=False)))
        return JobState.pendiente

    # ------------------------------------------------------------------ parada global
    def detener(self, job_id: str | None, worker_id: str, motivo: str) -> None:
        """Parada de emergencia: en UNA transacción, el trabajo queda parcial y pendiente de decisión (si sigue
        siendo de este worker) y la cola queda detenida para todos hasta que una persona la levante."""
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                c.execute("INSERT INTO paradas (motivo, job_id, momento) VALUES (?,?,?)", (motivo, job_id, ahora))
                if job_id is not None:
                    f = c.execute("SELECT incidencias_json FROM trabajos WHERE job_id=? AND bloqueado_por=? AND estado=?",
                                  (job_id, worker_id, JobState.ejecutando.value)).fetchone()
                    if f is not None:
                        inc = json.loads(f["incidencias_json"]) + [{
                            "code": "parada_emergencia",
                            "message_es": f"{motivo}; reanudable solo con decisión expresa"}]
                        c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, terminado=?, actualizado=?,"
                                  " requiere_decision=1, incidencias_json=? WHERE job_id=?",
                                  (JobState.parcial.value, Stage.terminado.value, ahora, ahora,
                                   json.dumps(inc, ensure_ascii=False), job_id))
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def ceder(self, job_id: str, reclamacion: str) -> bool:
        """Otro worker ha detenido la cola, o una persona ha pausado el trabajo: este lo deja donde iba (lo confirmado se
        queda), sin gastar intento ni pedir decisión. Nadie lo reclama hasta que se levante la parada o la pausa."""
        with self._con() as c:
            return self._del_dueno(c, job_id, reclamacion, f"UPDATE trabajos SET {DE_VUELTA}, bloqueado_por=NULL, latido=NULL,"
                                   " actualizado=?", (self.reloj(), self.reloj()))

    def paradas(self) -> list[dict[str, Any]]:
        """Todas las que siguen en pie, de la más antigua a la más reciente: `n` (su número), motivo, trabajo y momento."""
        with self._con() as c:
            return [dict(f) for f in c.execute("SELECT n, motivo, job_id, momento FROM paradas ORDER BY n")]

    def parada(self) -> dict[str, Any] | None:
        """¿Está detenida la cola? La primera de las que siguen en pie."""
        return next(iter(self.paradas()), None)

    def levantar_parada(self, *, autor: str, motivo: str, vistas: Collection[int]) -> list[dict[str, Any]]:
        """Decisión humana: la cola vuelve a admitir reclamaciones. `vistas`: los números (`n`) de las paradas que ha visto
        quien decide. Si hay en pie alguna otra, no se levanta ninguna (`ParadasSinVer`, con todas). Cada una queda en
        `historial_paradas` y en el registro de decisiones, con autor y motivo, en la misma transacción. Devuelve las
        levantadas; ninguna, si la cola no estaba detenida."""
        autor, motivo = (autor or "").strip(), (motivo or "").strip()
        if not autor or not motivo:
            raise ValueError("levantar la parada exige autor y motivo")
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                en_pie = [dict(f) for f in c.execute("SELECT n, motivo, job_id, momento FROM paradas ORDER BY n")]
                if {f["n"] for f in en_pie} - set(vistas):
                    raise ParadasSinVer(en_pie)
                for f in en_pie:
                    c.execute("INSERT INTO historial_paradas (motivo, job_id, momento, levantada, autor, motivo_decision)"
                              " VALUES (?,?,?,?,?,?)", (f["motivo"], f["job_id"], f["momento"], ahora, autor, motivo))
                    self._registrar(c, autor, "levantar_parada", f["job_id"] or "cola", motivo, parada=f["motivo"])
                c.execute("DELETE FROM paradas")
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return en_pie

    # ------------------------------------------------------------------ pausa (decisión humana; no es una parada)
    def pausar(self, *, autor: str, motivo: str, vault_id: str | None = None) -> bool:
        """Pausa global (sin `vault_id`) o de una bóveda. Lo pendiente no se reclama y lo que está en marcha cede entre
        fragmentos. Registrada con autor y motivo en la misma transacción. False si ya estaba en pausa."""
        return self._pausa(autor, motivo, vault_id, poner=True)

    def quitar_pausa(self, *, autor: str, motivo: str, vault_id: str | None = None) -> bool:
        """Quita la pausa global (sin `vault_id`) o la de una bóveda; no quita la otra ni levanta ninguna parada de
        emergencia. Registrada con autor y motivo. False si no había esa pausa."""
        return self._pausa(autor, motivo, vault_id, poner=False)

    def _pausa(self, autor: str, motivo: str, vault_id: str | None, *, poner: bool) -> bool:
        ambito = PAUSA_GLOBAL if vault_id is None else str(vault_id)
        if vault_id is not None and (not ambito.strip() or ambito == PAUSA_GLOBAL):
            raise ValueError("bóveda no válida para una pausa")
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                if poner:
                    n = c.execute("INSERT OR IGNORE INTO pausas (ambito, autor, motivo, momento) VALUES (?,?,?,?)",
                                  (ambito, (autor or "").strip(), (motivo or "").strip(), self.reloj())).rowcount
                else:
                    n = c.execute("DELETE FROM pausas WHERE ambito=?", (ambito,)).rowcount
                self._registrar(c, autor, "pausar" if poner else "quitar_pausa",
                                "cola" if vault_id is None else ambito, motivo, cambio=bool(n))
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return n > 0

    def pausas(self) -> list[dict[str, Any]]:
        """Las pausas en pie: `vault_id` (None si es la global), autor, motivo y momento."""
        with self._con() as c:
            return [{"vault_id": None if f["ambito"] == PAUSA_GLOBAL else f["ambito"], "autor": f["autor"],
                     "motivo": f["motivo"], "momento": f["momento"]}
                    for f in c.execute("SELECT * FROM pausas ORDER BY momento, ambito")]

    def en_pausa(self, vault_id: str) -> bool:
        """¿Está en pausa esta bóveda, por la suya o por la global?"""
        with self._con() as c:
            return c.execute("SELECT 1 FROM pausas WHERE ambito IN (?, ?)", (PAUSA_GLOBAL, vault_id)).fetchone() is not None

    # ------------------------------------------------------------------ por documento y por bóveda
    def encolar_documento(self, vault_id: str, directorio: str, ruta: str, source_hash: str, *, document_id: str,
                          revision: int, reabrir_cancelado: bool = True) -> tuple[str, bool]:
        """Una revisión de un documento entra en la cola UNA vez: si ya tiene algún trabajo (en cola, en marcha o
        terminado, o una continuación), devuelve (el último, False) y no encola nada; si no, (el nuevo, True).
        Cancelar no es terminar: si el último se canceló, pedirlo otra vez lo encola de nuevo, como continuación del
        cancelado (lo ya confirmado no se repite); con `reabrir_cancelado=False`, se devuelve el cancelado sin
        encolar nada (lo que una persona canceló no revive sin que se pida expresamente)."""
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                f = c.execute("SELECT job_id, estado FROM trabajos WHERE vault_id=? AND document_id=? AND"
                              " source_hash=? AND revision=? ORDER BY creado DESC, rowid DESC LIMIT 1",
                              (vault_id, document_id, source_hash, int(revision))).fetchone()
                if f is not None and (f["estado"] != JobState.cancelado.value or not reabrir_cancelado):
                    c.execute("COMMIT")
                    return f["job_id"], False
                job = self._encolar(c, vault_id, directorio, ruta, source_hash, JobOperation.procesar,
                                    f["job_id"] if f is not None else None, 3, document_id, revision)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return job, True

    def resumenes(self, vault_id: str, document_id: str | None = None) -> dict[tuple[str, str, int], dict[str, Any]]:
        """Progreso REAL de cada revisión de documento con trabajos, por (document_id, source_hash, revision): el
        estado y la etapa del último trabajo (una continuación incluida) y los fragmentos del checkpoint, que cuentan
        lo confirmado por el escritor en toda la cadena. Sin fragmentar aún: total y pendientes None."""
        sql, params = "SELECT * FROM trabajos WHERE vault_id=? AND document_id IS NOT NULL", [vault_id]
        if document_id is not None:
            sql, params = sql + " AND document_id=?", [*params, document_id]
        with self._con() as c:
            filas = [dict(f) for f in c.execute(sql + " ORDER BY creado, rowid", params)]
            hechos = {(f["document_id"], f["source_hash"], f["chunking_version"]): f["n"] for f in c.execute(
                "SELECT document_id, source_hash, chunking_version, COUNT(*) AS n FROM fragmentos_hechos WHERE vault_id=?"
                " GROUP BY document_id, source_hash, chunking_version", (vault_id,))}
        grupos: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        for f in filas:
            grupos.setdefault((f["document_id"], f["source_hash"], int(f["revision"])), []).append(f)
        out = {}
        for clave, fs in grupos.items():
            ultimo = fs[-1]
            # La última que llegó a fragmentar: la que dice el total, la versión del checkpoint y lo que falló.
            ref = next((f for f in reversed(fs) if f["chunking_version"] and f["fragmentos_total"] is not None), None)
            n_hechos = hechos.get((clave[0], clave[1], ref["chunking_version"]), 0) if ref else 0
            total = fallidos = pendientes = None
            if ref is not None:
                sin_leer = int(ref["paginas_sin_leer"] or 0)
                total = int(ref["fragmentos_total"]) + sin_leer
                fallidos = min(len(json.loads(ref["fallidos_json"])), max(0, total - sin_leer - n_hechos)) + sin_leer
                pendientes = max(0, total - n_hechos - fallidos)
            inc = json.loads(ultimo["incidencias_json"])
            out[clave] = {"document_id": clave[0], "source_hash": clave[1], "revision": clave[2],
                          "job_id": ultimo["job_id"], "ruta": ultimo["ruta"], "estado": ultimo["estado"],
                          "etapa": ultimo["etapa"], "requiere_decision": bool(ultimo["requiere_decision"]),
                          "ultima_incidencia": inc[-1]["code"] if inc else None, "trabajos": len(fs),
                          "fragmentos_total": total, "fragmentos_confirmados": n_hechos,
                          "fragmentos_fallidos": fallidos, "fragmentos_pendientes": pendientes}
        return out

    # ------------------------------------------------------------------ incidencias y métricas (solo lectura)
    @staticmethod
    def _ambito(vault_id: str | None, desde: float | None, hasta: float | None, col: str = "actualizado"
                ) -> tuple[str, list[Any]]:
        sql, params = " WHERE 1=1", []
        if vault_id is not None:
            sql, params = sql + " AND t.vault_id=?", [*params, vault_id]
        if desde is not None:
            sql, params = sql + f" AND t.{col}>=?", [*params, float(desde)]
        if hasta is not None:
            sql, params = sql + f" AND t.{col}<?", [*params, float(hasta)]
        return sql, params

    def incidencias(self, *, vault_id: str | None = None, codigo: str | None = None, desde: float | None = None,
                    hasta: float | None = None, limite: int = 100) -> list[dict[str, Any]]:
        """Cada incidencia de cada trabajo (la más reciente primero): trabajo, bóveda, documento, ruta, estado del
        trabajo, si pide decisión, código, severidad (`error` o `aviso`), mensaje y momento del trabajo."""
        sql, params = self._ambito(vault_id, desde, hasta)
        if codigo is not None:
            sql, params = sql + " AND json_extract(i.value, '$.code')=?", [*params, codigo]
        with self._con() as c:
            filas = c.execute(
                "SELECT t.job_id, t.vault_id, t.document_id, t.ruta, t.estado, t.requiere_decision, t.actualizado,"
                " json_extract(i.value, '$.code') AS code, COALESCE(json_extract(i.value, '$.severidad'), 'error')"
                " AS severidad, json_extract(i.value, '$.message_es') AS message_es"
                " FROM trabajos t, json_each(t.incidencias_json) i" + sql +
                " ORDER BY t.actualizado DESC, t.job_id, i.key DESC LIMIT ?", [*params, max(1, int(limite))]).fetchall()
        return [{**dict(f), "requiere_decision": bool(f["requiere_decision"])} for f in filas]

    def metricas(self, *, vault_id: str | None = None, desde: float | None = None,
                 hasta: float | None = None) -> dict[str, Any]:
        """Agregados de la cola (trabajos actualizados en [desde, hasta)): trabajos por estado, pendientes de
        decisión, errores y avisos por código, duraciones de los terminados (s) y fragmentos confirmados."""
        sql, params = self._ambito(vault_id, desde, hasta)
        with self._con() as c:
            por_estado = {f[0]: f[1] for f in c.execute(
                "SELECT t.estado, COUNT(*) FROM trabajos t" + sql + " GROUP BY t.estado", params)}
            decision = c.execute("SELECT COUNT(*) FROM trabajos t" + sql + " AND t.requiere_decision=1", params).fetchone()[0]
            por_codigo: dict[str, dict[str, int]] = {"error": {}, "aviso": {}}
            for f in c.execute(
                    "SELECT COALESCE(json_extract(i.value, '$.severidad'), 'error') AS sev, json_extract(i.value, '$.code'),"
                    " COUNT(*) FROM trabajos t, json_each(t.incidencias_json) i" + sql + " GROUP BY 1, 2", params):
                por_codigo.setdefault(f[0], {})[str(f[1])] = f[2]
            duraciones = sorted(f[0] for f in c.execute(
                "SELECT t.terminado - t.iniciado FROM trabajos t" + sql +
                " AND t.terminado IS NOT NULL AND t.iniciado IS NOT NULL", params))
            fsql, fparams = " WHERE 1=1", []
            if vault_id is not None:
                fsql, fparams = " WHERE vault_id=?", [vault_id]
            if desde is not None:
                fsql, fparams = fsql + " AND confirmado>=?", [*fparams, float(desde)]
            if hasta is not None:
                fsql, fparams = fsql + " AND confirmado<?", [*fparams, float(hasta)]
            confirmados = c.execute("SELECT COUNT(*) FROM fragmentos_hechos" + fsql, fparams).fetchone()[0]

        def percentil(q: float) -> float | None:
            if not duraciones:
                return None
            return round(duraciones[min(len(duraciones) - 1, int(q * (len(duraciones) - 1) + 0.5))], 3)
        return {"vault_id": vault_id, "trabajos": sum(por_estado.values()), "por_estado": por_estado,
                "requieren_decision": decision, "errores_por_codigo": por_codigo.get("error", {}),
                "avisos_por_codigo": por_codigo.get("aviso", {}),
                "duracion_s": {"terminados": len(duraciones),
                               "media": round(sum(duraciones) / len(duraciones), 3) if duraciones else None,
                               "p50": percentil(0.5), "p95": percentil(0.95),
                               "max": round(duraciones[-1], 3) if duraciones else None},
                "fragmentos_confirmados": confirmados}

    # ------------------------------------------------------------------ decisiones (atómicas, con autor)
    def _registrar(self, c, autor: str, accion: str, objeto: str, motivo: str, **detalle: Any) -> None:
        autor, motivo = (autor or "").strip(), (motivo or "").strip()
        if not autor or not motivo:
            raise ValueError("una decisión exige autor y motivo")
        c.execute("INSERT INTO decisiones_cola (momento, autor, accion, objeto, motivo, resultado, detalle)"
                  " VALUES (?,?,?,?,?,?,?)", (self.reloj(), autor, accion, objeto, motivo, "hecho",
                                              json.dumps(detalle, ensure_ascii=False)))

    def reanudar(self, job_id: str, *, autor: str, motivo: str) -> str:
        """Decisión expresa (tras una parada, un fallo o un parcial): continuación con lo que falte. La
        continuación, el fin de la espera de decisión y su registro van en UNA transacción."""
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                f = c.execute("SELECT * FROM trabajos WHERE job_id=?", (job_id,)).fetchone()
                if f is None:
                    raise KeyError(job_id)
                if f["estado"] not in (JobState.parcial.value, JobState.fallido.value):
                    raise ValueError(f"solo se reanuda un trabajo parcial o fallido (está {f['estado']})")
                nuevo = self._encolar(c, f["vault_id"], f["directorio"], f["ruta"], f["source_hash"],
                                      JobOperation.reanudar, job_id, f["max_intentos"], f["document_id"],
                                      f["revision"])
                c.execute("UPDATE trabajos SET requiere_decision=0, actualizado=? WHERE job_id=?", (self.reloj(), job_id))
                self._registrar(c, autor, "reanudar", job_id, motivo, continuacion=nuevo)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return nuevo

    def resolver_decision(self, job_id: str, *, autor: str, motivo: str) -> bool:
        """La persona decidió no continuar: el trabajo deja de estar pendiente de decisión (registrado)."""
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                n = c.execute("UPDATE trabajos SET requiere_decision=0, actualizado=? WHERE job_id=?",
                              (self.reloj(), job_id)).rowcount
                if n:
                    self._registrar(c, autor, "resolver_decision", job_id, motivo)
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return n > 0

    def registro_decisiones(self) -> list[dict[str, Any]]:
        with self._con() as c:
            return [{**dict(f), "detalle": json.loads(f["detalle"])}
                    for f in c.execute("SELECT * FROM decisiones_cola ORDER BY n")]

    def progreso(self, job_id: str) -> JobProgress:
        """Estado observable con las reglas de honestidad del contrato (lo valida `JobProgress`)."""
        t = self.trabajo(job_id)
        estado = JobState(t["estado"])
        total = t["fragmentos_total"]
        fallidos = set(json.loads(t["fallidos_json"]))
        hechos = (self.hechos(t["vault_id"], t["document_id"], t["source_hash"], t["chunking_version"])
                  if t["document_id"] else set())
        # Cada página no leída cuenta como un fragmento fallido: el texto que no se leyó no puede darse por hecho.
        sin_leer = int(t["paginas_sin_leer"] or 0)
        if total is not None:
            total += sin_leer
        n_hechos, n_fall = len(hechos), len(fallidos - hechos) + sin_leer
        # Sin total (parado antes de terminar de leer): el documento entero queda pendiente, no «nada pendiente».
        pendientes = (max(0, total - n_hechos - n_fall) if total is not None
                      else int(estado == JobState.parcial))
        cont = {k: json.loads(t["contadores_json"]).get(k, 0) for k in CONTADORES}
        docs = []
        if t["document_id"]:
            docs.append(DocumentProgress(document_id=t["document_id"], source_hash=t["source_hash"], state=estado,
                                         chunks_total=total, chunks_processed=n_hechos, chunks_failed=n_fall))
        incid = [Issue(issue_id=derive_id("iss", t["vault_id"], job_id, str(i), x["code"]), code=x["code"],
                       severity=Severidad(x.get("severidad", "error")), message_es=x["message_es"],
                       document_id=t["document_id"], chunk_id=x.get("chunk_id"),
                       retryable=x.get("retryable", False))
                 for i, x in enumerate(json.loads(t["incidencias_json"]))]
        completos = int(estado in (JobState.completo, JobState.completo_sin_hechos))
        return JobProgress(
            schema_version=CONTRACT_VERSION, job_id=job_id, vault_id=t["vault_id"],
            operation=JobOperation(t["operacion"]), state=estado, stage=Stage(t["etapa"]),
            continuation_of=t["continuacion_de"], documents_detected=1, documents_completed=completos,
            documents=docs, chunks_total=total, chunks_processed=n_hechos, chunks_pending=pendientes,
            chunks_failed=n_fall, deadline_seconds=PLAZO_POR_TRABAJO_S, issues=incid,
            # Sin versión de fragmentación (aún no se leyó: pendiente o cancelado antes de empezar) no hay checkpoint.
            checkpoints=[Checkpoint(document_id=t["document_id"], source_hash=t["source_hash"],
                                    chunking_version=t["chunking_version"], completed_chunk_ids=sorted(hechos))]
            if t["document_id"] and t["chunking_version"] else [],
            wall_seconds=max(0.0, (t["terminado"] or self.reloj()) - (t["iniciado"] or t["creado"])),
            started_at=_iso(t["iniciado"]), updated_at=_iso(t["actualizado"]), finished_at=_iso(t["terminado"]),
            **cont)
