"""Entrada del motor: SourceChunk v1 (v1 §5.2). Lo produce el Equipo B.

Un mismo contrato para texto, PDF con texto, PDF escaneado, imágenes y dibujos.
Ningún campo depende de un juego, una obra o una ambientación.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import Field, field_validator, model_validator

from .comun import ConfigId, Modelo, ObjId, PrivacyClass, SchemaVersion, Sha256, VaultId
from .ids import vault_de


class SourceKind(StrEnum):
    text = "text"            # texto plano o marcado
    pdf_text = "pdf_text"    # PDF con capa de texto
    ocr = "ocr"              # texto obtenido por OCR (escaneado o imagen con texto)
    image = "image"          # imagen interpretada por un modelo de visión
    diagram = "diagram"      # dibujo, mapa o esquema interpretado por visión


class SourceRef(Modelo):
    """Referencia autorizada al original en Nextcloud. Nunca una ruta absoluta del servidor."""

    vault_path: str = Field(min_length=1, description="Ruta relativa a la raíz de la bóveda.")
    mime_type: str = Field(min_length=3)
    pages: list[int] | None = Field(default=None, description="Páginas (desde 1) que cubre el fragmento.")
    title: str | None = None

    @field_validator("vault_path")
    @classmethod
    def _relativa(cls, v: str) -> str:
        partes = v.replace("\\", "/").split("/")
        if v.startswith(("/", "~")) or ".." in partes or ":" in partes[0]:
            raise ValueError("vault_path debe ser relativa a la bóveda y sin '..'")
        return v

    @field_validator("pages")
    @classmethod
    def _paginas(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (not v or min(v) < 1):
            raise ValueError("pages empieza en 1 y no puede ir vacía")
        return v


class BBox(Modelo):
    """Caja normalizada 0-1 sobre la página o imagen."""

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class RegionOrigin(StrEnum):
    ocr = "ocr"
    vision_model = "vision_model"


class VisualRegion(Modelo):
    """Región de una página o imagen. Lo que describe un modelo de visión se marca como tal."""

    region_id: ObjId
    page: int | None = Field(default=None, ge=1)
    bbox: BBox | None = None
    extracted_text: str | None = Field(default=None, description="Texto leído en la región (OCR).")
    description: str | None = Field(default=None, description="Descripción generada; nunca se presenta como texto de la fuente.")
    origin: RegionOrigin
    model: str | None = None

    @model_validator(mode="after")
    def _contenido(self) -> Self:
        if not (self.extracted_text or self.description):
            raise ValueError("una región necesita extracted_text o description")
        if self.origin == RegionOrigin.vision_model and not self.model:
            raise ValueError("una descripción de visión debe identificar el modelo")
        return self


class OffsetSpan(Modelo):
    """Correspondencia de un tramo del texto del fragmento con su origen."""

    chunk_start: int = Field(ge=0, description="Posición en `text` del fragmento.")
    chunk_end: int = Field(gt=0)
    page: int | None = Field(default=None, ge=1)
    region_id: ObjId | None = None
    source_start: int | None = Field(default=None, ge=0, description="Posición en el texto original (antes de normalizar), si existe.")
    source_end: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.source_start is not None and self.source_end is not None and self.source_end < self.source_start:
            raise ValueError("source_end no puede ser menor que source_start")
        return self


class OcrInfo(Modelo):
    engine: str
    engine_version: str | None = None
    languages: list[str] = Field(min_length=1)
    mean_confidence: float | None = Field(default=None, ge=0, le=1)


class PriorContext(Modelo):
    """Contexto previo limitado de la misma bóveda; nunca el libro entero."""

    previous_chunk_ids: list[ObjId] = Field(default_factory=list, max_length=8)
    text: str | None = Field(default=None, max_length=8000)
    known_entity_ids: list[ObjId] = Field(default_factory=list, max_length=200)


class SourceChunk(Modelo):
    """Fragmento normalizado de un documento, con origen exacto y posiciones verificables."""

    schema_version: SchemaVersion
    vault_id: VaultId
    document_id: ObjId = Field(description="Estable para el mismo documento a lo largo de sus versiones.")
    source_hash: Sha256 = Field(description="Hash del contenido original: identifica la versión.")
    document_revision: int = Field(ge=1, description="Número de versión del documento dentro de la bóveda.")
    source_ref: SourceRef
    privacy: PrivacyClass = PrivacyClass.privado
    chunk_id: ObjId = Field(description="Determinista: documento + hash + versión de fragmentación + orden.")
    sequence: int = Field(ge=0)
    chunk_count: int | None = Field(default=None, ge=1, description="Total de fragmentos del documento, si se conoce.")
    chunking_version: str = Field(min_length=1)
    text: str = Field(description="Texto normalizado; puede ser vacío solo si el fragmento es puramente visual.")
    language: str = Field(pattern=r"^([a-z]{2,3}(-[A-Za-z0-9]{2,8})*|und)$", description="BCP 47 o 'und'.")
    char_start: int = Field(ge=0, description="Inicio en el texto normalizado del documento.")
    char_end: int = Field(ge=0)
    offset_map: list[OffsetSpan] = Field(default_factory=list, description="Vacío solo si text está vacío (fragmento puramente visual).")
    source_kind: SourceKind
    ocr: OcrInfo | None = None
    visual_regions: list[VisualRegion] = Field(default_factory=list)
    prior_context: PriorContext | None = None
    run_id: ObjId
    job_id: ObjId
    config_snapshot_id: ConfigId
    created_at: datetime

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.char_end - self.char_start != len(self.text):
            raise ValueError("char_end - char_start debe ser igual a la longitud de text")
        if self.chunk_count is not None and self.sequence >= self.chunk_count:
            raise ValueError("sequence debe ser menor que chunk_count")
        # El mapa de offsets cubre el texto de forma contigua y sin solapes.
        cursor = 0
        for span in self.offset_map:
            if span.chunk_start != cursor or span.chunk_end <= span.chunk_start:
                raise ValueError("offset_map debe cubrir text de forma contigua desde 0")
            cursor = span.chunk_end
        if cursor != len(self.text):
            raise ValueError("offset_map debe cubrir todo text")
        if self.source_ref.pages:
            fuera = [s.page for s in self.offset_map if s.page is not None and s.page not in self.source_ref.pages]
            fuera += [r.page for r in self.visual_regions if r.page is not None and r.page not in self.source_ref.pages]
            if fuera:
                raise ValueError(f"páginas fuera de source_ref.pages: {fuera}")
        if self.source_kind == SourceKind.ocr and self.ocr is None:
            raise ValueError("un fragmento OCR necesita ocr")
        if self.source_kind in (SourceKind.image, SourceKind.diagram) and not self.visual_regions:
            raise ValueError("un fragmento visual necesita visual_regions")
        if not self.text and not self.visual_regions:
            raise ValueError("un fragmento sin texto necesita regiones visuales")
        # Aislamiento: todo id del fragmento pertenece a su bóveda.
        ids = [self.document_id, self.chunk_id, self.run_id, self.job_id]
        ids += [r.region_id for r in self.visual_regions]
        ids += [s.region_id for s in self.offset_map if s.region_id]
        if self.prior_context:
            ids += self.prior_context.previous_chunk_ids + self.prior_context.known_entity_ids
        ajenos = [i for i in ids if vault_de(i) != self.vault_id]
        if ajenos:
            raise ValueError(f"AISLAMIENTO_BOVEDA: ids de otra bóveda: {ajenos}")
        return self
