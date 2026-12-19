"""Ejecución y progreso de trabajos (v1 §5.6, §5.7). Lo produce el Equipo B.

Un documento incompleto nunca aparece como procesado correctamente. El plazo
de 2 h es por trabajo: lo que no cabe queda pendiente y una continuación
reanuda desde el checkpoint sin repetir lo hecho.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from .comun import Issue, Modelo, ObjId, Sha256, Usage, VaultId

PLAZO_POR_TRABAJO_S = 7200


class JobState(StrEnum):
    pendiente = "pendiente"
    ejecutando = "ejecutando"
    parcial = "parcial"
    completo = "completo"
    completo_sin_hechos = "completo_sin_hechos"
    fallido = "fallido"
    cancelado = "cancelado"


class JobOperation(StrEnum):
    procesar = "procesar"
    reanudar = "reanudar"         # continúa solo lo pendiente
    reprocesar = "reprocesar"     # repite sobre una versión ya procesada; idempotente
    cancelar = "cancelar"


class Stage(StrEnum):
    en_cola = "en_cola"
    detectando = "detectando"
    leyendo = "leyendo"
    fragmentando = "fragmentando"
    extrayendo = "extrayendo"
    resolviendo = "resolviendo"
    publicando = "publicando"
    terminado = "terminado"


class Checkpoint(Modelo):
    """Punto de reanudación por versión de documento y fragmento."""

    document_id: ObjId
    source_hash: Sha256
    chunking_version: str
    completed_chunk_ids: list[ObjId] = Field(default_factory=list, description="Procesados Y con escritura confirmada.")


class JobProgress(Modelo):
    """Estado observable de un trabajo, tal como lo muestra la web."""

    job_id: ObjId
    vault_id: VaultId
    operation: JobOperation
    state: JobState
    stage: Stage
    continuation_of: ObjId | None = Field(default=None, description="Trabajo anterior que este continúa.")
    documents_detected: int = Field(default=0, ge=0)
    documents_completed: int = Field(default=0, ge=0)
    chunks_total: int | None = Field(default=None, ge=0, description="None mientras no se conoce: no se inventa un porcentaje.")
    chunks_processed: int = Field(default=0, ge=0)
    chunks_pending: int = Field(default=0, ge=0)
    chunks_failed: int = Field(default=0, ge=0)
    usage: Usage = Field(default_factory=Usage)
    wall_seconds: float = Field(default=0, ge=0)
    deadline_seconds: int = Field(default=PLAZO_POR_TRABAJO_S, ge=1, le=PLAZO_POR_TRABAJO_S)
    entities_extracted: int = Field(default=0, ge=0)
    entities_written: int = Field(default=0, ge=0)
    claims_extracted: int = Field(default=0, ge=0)
    claims_written: int = Field(default=0, ge=0)
    discarded_by_reason: dict[str, int] = Field(default_factory=dict)
    issues: list[Issue] = Field(default_factory=list)
    checkpoints: list[Checkpoint] = Field(default_factory=list)
    started_at: datetime | None = None
    updated_at: datetime
    finished_at: datetime | None = None

    @property
    def percent(self) -> float | None:
        """Porcentaje solo si el total se conoce."""
        if not self.chunks_total:
            return None
        return round(100 * self.chunks_processed / self.chunks_total, 1)

    @model_validator(mode="after")
    def _honesto(self) -> Self:
        terminal = {JobState.completo, JobState.completo_sin_hechos, JobState.fallido, JobState.cancelado, JobState.parcial}
        if self.state in (JobState.completo, JobState.completo_sin_hechos):
            if self.chunks_total is None or self.chunks_pending or self.chunks_failed or self.chunks_processed != self.chunks_total:
                raise ValueError("ESTADO_INCOHERENTE: 'completo' exige todos los fragmentos procesados, sin pendientes ni fallidos")
        if self.state == JobState.completo_sin_hechos and self.claims_written:
            raise ValueError("ESTADO_INCOHERENTE: 'completo_sin_hechos' no puede haber escrito afirmaciones")
        if self.state == JobState.parcial and not (self.chunks_pending or self.chunks_failed):
            raise ValueError("ESTADO_INCOHERENTE: 'parcial' exige pendientes o fallidos")
        if self.state in terminal and self.finished_at is None:
            raise ValueError("un trabajo terminado necesita finished_at")
        if self.claims_written > self.claims_extracted or self.entities_written > self.entities_extracted:
            raise ValueError("no se puede escribir más de lo extraído")
        if self.chunks_total is not None and self.chunks_processed + self.chunks_pending + self.chunks_failed != self.chunks_total:
            raise ValueError("todos los fragmentos deben estar contabilizados")
        return self
