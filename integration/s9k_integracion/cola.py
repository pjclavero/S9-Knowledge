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
  queda DETENIDA (tabla `parada`, persistente): ningún worker reclama nada, tampoco tras relanzarlo, hasta que
  una persona la levante con autor y motivo (`levantar_parada`). Solo `reanudar()` crea la continuación;
- páginas no leídas (sin texto, OCR fallido, ilegibles): cuentan como fragmentos fallidos del trabajo
  (`paginas_sin_leer`), que nunca se declara completo con ellas.

La base vive fuera del repositorio y fuera de las bóvedas (la ruta la da el despliegue).
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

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
CREATE TABLE IF NOT EXISTS parada (
    id INTEGER PRIMARY KEY CHECK (id = 1),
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
"""
COLUMNAS_NUEVAS = {"paginas_sin_leer": "INTEGER NOT NULL DEFAULT 0"}
TERMINALES = {JobState.completo, JobState.completo_sin_hechos, JobState.fallido, JobState.cancelado,
              JobState.parcial}
CONTADORES = ("entities_extracted", "entities_written", "claims_extracted", "claims_written")


def _iso(t: float | None) -> datetime | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc)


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
                max_intentos: int = 3, document_id: str | None = None) -> str:
        """Idempotente: la misma versión del mismo documento (o la misma continuación) no se encola dos veces.
        `document_id`: el que asignó el inventario (estable al renombrar); sin él, el trabajo lo deriva de la ruta."""
        clave = "|".join([operacion.value, vault_id, directorio, ruta, source_hash, continuacion_de or ""])
        job_id = derive_id("job", vault_id, clave)
        ahora = self.reloj()
        with self._con() as c:
            c.execute("INSERT OR IGNORE INTO trabajos (job_id, clave, vault_id, directorio, ruta, source_hash, operacion,"
                      " estado, etapa, continuacion_de, max_intentos, creado, actualizado, document_id)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (job_id, clave, vault_id, directorio, ruta, source_hash, operacion.value,
                       JobState.pendiente.value, Stage.en_cola.value, continuacion_de, max_intentos, ahora, ahora,
                       document_id))
        return job_id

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
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                if c.execute("SELECT 1 FROM parada").fetchone():      # cola detenida: nadie reclama nada
                    c.execute("COMMIT")
                    return None
                f = c.execute("SELECT job_id FROM trabajos WHERE estado=? AND cancelacion_pedida=0 AND"
                              " requiere_decision=0 ORDER BY creado, job_id LIMIT 1",
                              (JobState.pendiente.value,)).fetchone()
                if f is None:
                    c.execute("COMMIT")
                    return None
                c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=?, latido=?, actualizado=?,"
                          " iniciado=COALESCE(iniciado, ?) WHERE job_id=? AND estado=?",
                          (JobState.ejecutando.value, Stage.leyendo.value, worker_id, ahora, ahora, ahora,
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
            filas = c.execute("SELECT job_id, intentos, max_intentos, incidencias_json FROM trabajos"
                              " WHERE estado=? AND latido < ?", (JobState.ejecutando.value, ahora - plazo_s)).fetchall()
            for f in filas:
                intentos = f["intentos"] + 1
                if intentos < f["max_intentos"]:
                    c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, latido=NULL, intentos=?,"
                              " actualizado=? WHERE job_id=?",
                              (JobState.pendiente.value, Stage.en_cola.value, intentos, ahora, f["job_id"]))
                else:
                    inc = json.loads(f["incidencias_json"]) + [{"code": "worker_sin_latido",
                                                                "message_es": "worker sin latido y sin intentos"}]
                    c.execute("UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, intentos=?, actualizado=?,"
                              " terminado=?, incidencias_json=? WHERE job_id=?",
                              (JobState.fallido.value, Stage.terminado.value, intentos, ahora, ahora,
                               json.dumps(inc), f["job_id"]))
                afectados.append(f["job_id"])
            c.execute("COMMIT")
        return afectados

    # ------------------------------------------------------------------ cancelación
    def pedir_cancelacion(self, job_id: str) -> str:
        """Pendiente: se cancela ya. En ejecución: el worker para entre fragmentos (lo confirmado se queda)."""
        ahora = self.reloj()
        with self._con() as c:
            cur = c.execute("UPDATE trabajos SET estado=?, etapa=?, terminado=?, actualizado=? WHERE job_id=? AND estado=?",
                            (JobState.cancelado.value, Stage.terminado.value, ahora, ahora, job_id,
                             JobState.pendiente.value))
            if cur.rowcount:
                return JobState.cancelado.value
            c.execute("UPDATE trabajos SET cancelacion_pedida=1, actualizado=? WHERE job_id=?", (ahora, job_id))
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
        inc = json.loads(t["incidencias_json"]) + list(incidencias or [])
        with self._con() as c:
            return self._del_dueno(c, job_id, worker_id,
                                   "UPDATE trabajos SET estado=?, etapa=?, bloqueado_por=NULL, terminado=?, actualizado=?,"
                                   " requiere_decision=?, incidencias_json=?",
                                   (estado.value, Stage.terminado.value, ahora, ahora, int(requiere_decision),
                                    json.dumps(inc, ensure_ascii=False)))

    # ------------------------------------------------------------------ parada global
    def detener(self, job_id: str | None, worker_id: str, motivo: str) -> None:
        """Parada de emergencia: en UNA transacción, el trabajo queda parcial y pendiente de decisión (si sigue
        siendo de este worker) y la cola queda detenida para todos hasta que una persona la levante."""
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                c.execute("INSERT OR IGNORE INTO parada (id, motivo, job_id, momento) VALUES (1,?,?,?)",
                          (motivo, job_id, ahora))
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

    def parada(self) -> dict[str, Any] | None:
        with self._con() as c:
            f = c.execute("SELECT motivo, job_id, momento FROM parada").fetchone()
        return dict(f) if f else None

    def levantar_parada(self, *, autor: str, motivo: str) -> dict[str, Any] | None:
        """Decisión humana: la cola vuelve a admitir reclamaciones. Queda en `historial_paradas` con autor y motivo."""
        autor, motivo = (autor or "").strip(), (motivo or "").strip()
        if not autor or not motivo:
            raise ValueError("levantar la parada exige autor y motivo")
        ahora = self.reloj()
        with self._con() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                f = c.execute("SELECT motivo, job_id, momento FROM parada").fetchone()
                if f is not None:
                    c.execute("INSERT INTO historial_paradas (motivo, job_id, momento, levantada, autor, motivo_decision)"
                              " VALUES (?,?,?,?,?,?)", (f["motivo"], f["job_id"], f["momento"], ahora, autor, motivo))
                    c.execute("DELETE FROM parada")
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return dict(f) if f else None

    def reanudar(self, job_id: str) -> str:
        """Decisión expresa (p. ej. tras una parada de emergencia): continuación con lo que falte."""
        t = self.trabajo(job_id)
        if t["estado"] not in (JobState.parcial.value, JobState.fallido.value):
            raise ValueError(f"solo se reanuda un trabajo parcial o fallido (está {t['estado']})")
        return self.encolar(t["vault_id"], t["directorio"], t["ruta"], t["source_hash"],
                            operacion=JobOperation.reanudar, continuacion_de=job_id, document_id=t["document_id"])

    def resolver_decision(self, job_id: str) -> bool:
        """La persona ya decidió (p. ej. reanudar): el trabajo deja de estar pendiente de decisión."""
        with self._con() as c:
            return c.execute("UPDATE trabajos SET requiere_decision=0, actualizado=? WHERE job_id=?",
                             (self.reloj(), job_id)).rowcount > 0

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
                       severity=Severidad.error, message_es=x["message_es"], document_id=t["document_id"],
                       retryable=x.get("retryable", False))
                 for i, x in enumerate(json.loads(t["incidencias_json"]))]
        completos = int(estado in (JobState.completo, JobState.completo_sin_hechos))
        return JobProgress(
            schema_version=CONTRACT_VERSION, job_id=job_id, vault_id=t["vault_id"],
            operation=JobOperation(t["operacion"]), state=estado, stage=Stage(t["etapa"]),
            continuation_of=t["continuacion_de"], documents_detected=1, documents_completed=completos,
            documents=docs, chunks_total=total, chunks_processed=n_hechos, chunks_pending=pendientes,
            chunks_failed=n_fall, deadline_seconds=PLAZO_POR_TRABAJO_S, issues=incid,
            checkpoints=[Checkpoint(document_id=t["document_id"], source_hash=t["source_hash"],
                                    chunking_version=t["chunking_version"], completed_chunk_ids=sorted(hechos))]
            if t["document_id"] else [],
            wall_seconds=max(0.0, (t["terminado"] or self.reloj()) - (t["iniciado"] or t["creado"])),
            started_at=_iso(t["iniciado"]), updated_at=_iso(t["actualizado"]), finished_at=_iso(t["terminado"]),
            **cont)
