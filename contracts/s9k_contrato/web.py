"""Modelos de lectura para la web (v1 §5.7). B los sirve desde el grafo canónico.

Solo hechos publicados (sustentados). Todo lo visible lleva etiqueta castellana;
los nombres propios y las citas se muestran en original.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import Field

from .comun import Etiqueta, Modelo, ObjId, TemporalValue, TypedValue, VaultId
from .conocimiento import Alias, Attribution, Modality, Polarity
from .ejecucion import JobProgress


class VaultSummary(Modelo):
    vault_id: VaultId
    name: str = Field(description="Nombre visible elegido en la web.")
    documents: int = Field(ge=0)
    entities: int = Field(ge=0)
    claims: int = Field(ge=0)
    last_job: JobProgress | None = None


class EvidenceView(Modelo):
    evidence_id: ObjId
    document_title: str
    vault_path: str
    page: int | None = None
    quote: str
    char_start: int
    char_end: int


class ClaimView(Modelo):
    claim_id: ObjId
    subject_id: ObjId
    subject_label: str
    predicate: Etiqueta
    object_entity_id: ObjId | None = None
    object_label: str | None = None
    object_value: TypedValue | None = None
    polarity: Polarity
    modality: Modality
    attribution: Attribution | None = None
    valid_time: TemporalValue | None = None
    evidences: list[EvidenceView] = Field(min_length=1)
    decided_by: str
    corrected: bool = False


class EntityCard(Modelo):
    """Ficha de entidad: identidad, alias, tipo, atributos, relaciones, eventos y evidencias."""

    entity_id: ObjId
    vault_id: VaultId
    preferred_label: str
    entity_type: Etiqueta
    is_event: bool = False
    description_es: str | None = None
    aliases: list[Alias] = Field(default_factory=list)
    attributes: list[ClaimView] = Field(default_factory=list)
    outgoing: list[ClaimView] = Field(default_factory=list)
    incoming: list[ClaimView] = Field(default_factory=list)
    events: list[ObjId] = Field(default_factory=list)


class GraphNode(Modelo):
    entity_id: ObjId
    label: str
    entity_type: Etiqueta


class GraphEdge(Modelo):
    claim_id: ObjId
    source: ObjId
    target: ObjId
    predicate: Etiqueta
    directed: bool = True
    polarity: Polarity = Polarity.afirmativa


class GraphView(Modelo):
    vault_id: VaultId
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = Field(default=False, description="True si se recortó: la web lo dice, no lo oculta.")


class TreeNode(Modelo):
    """Árbol de conocimiento: agrupación por tipo (o por la jerarquía documentada)."""

    key: str
    label_es: str
    count: int = Field(ge=0)
    entity_id: ObjId | None = None
    children: list["TreeNode"] = Field(default_factory=list)


class TimelineItem(Modelo):
    """Elemento de la navegación temporal: tiempo del mundo, no de ingesta."""

    time: TemporalValue
    event_id: ObjId | None = None
    claim_id: ObjId | None = None
    label_es: str


class AuditEntry(Modelo):
    """Corrección, fusión, retractación o deshacer visible en la web."""

    correction_id: ObjId
    op: str
    author: str
    reason_es: str
    created_at: datetime
    undone: bool = False
