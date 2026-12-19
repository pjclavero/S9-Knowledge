"""Publicación canónica y correcciones (v1 §5.7). Lo implementa el Equipo B.

Una única vía de publicación: el escritor canónico de B. El motor (A) y la
biblioteca que use (p. ej. Graphiti) nunca escriben hechos canónicos.

Reglas que el escritor garantiza:
- Publica solo lo que cumple `es_publicable` (sustentado y aceptado
  automáticamente o confirmado por una persona) y pasa `validar_lote`; lo
  sustentado sin aceptar queda en revisión pendiente y el resto, fuera del
  grafo canónico: nada de ello es visible como hecho en la web.
- Rechaza ids de otra bóveda (nunca resuelve ni deduplica entre bóvedas).
- Idempotencia por clave lógica (`clave_logica_afirmacion`): reprocesar no duplica.
- Integridad de extremos: no publica una afirmación cuyo sujeto u objeto no
  está publicado o en el mismo lote.
- Lote transaccional o checkpoint recuperable; tras un fallo se reanuda.
- Versiones documentales: una afirmación sostenida solo por una versión
  anterior del documento queda en estado `reemplazada` (PublishedState), no se
  borra; la historia se conserva.
- Las correcciones humanas prevalecen sobre el motor y se registran con autor
  y deshacer.
- Sin Cypher con etiquetas o predicados concatenados: el predicado se guarda
  como propiedad (código + etiqueta castellana).
- Espacio de nombres propio, distinto del de Graphiti (ESPACIO_CANONICO).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import Field

from .comun import Modelo, ObjId, SchemaVersion, VaultId
from .conocimiento import Claim, KnowledgeBatch

#: Etiquetas y tipos de relación que usa Graphiti 1.x en la misma base: el
#: grafo canónico no puede usarlos (ver docs/DECISIONES_TECNICAS.md, DT-12).
RESERVADOS_GRAPHITI = frozenset({
    "Entity", "Episodic", "Community", "Saga",
    "RELATES_TO", "MENTIONS", "HAS_MEMBER", "HAS_EPISODE", "NEXT_EPISODE",
})

#: Prefijo obligatorio de las etiquetas del grafo canónico. El esquema exacto
#: lo define B en B06 dentro de este espacio.
ESPACIO_CANONICO = "S9K"


def clave_logica_afirmacion(claim: Claim) -> str:
    """Clave de idempotencia: misma afirmación lógica => misma clave.

    No incluye el claim_id, la evidencia ni texto libre (`original_text`,
    `text_es`, `verb_es`): dos lotes que afirman lo mismo con distinta
    evidencia o redacción actualizan los apoyos, no duplican el hecho. En una
    relación simétrica el orden de los extremos no importa.
    """
    libre = {"original_text", "text_es"}

    def tiempo(t):
        return t.model_dump(mode="json", exclude=libre) if t else None

    sujeto: Any = claim.subject_id
    objeto: Any = claim.object_entity_id
    if objeto is None:
        objeto = claim.object_value.model_dump(mode="json", exclude=libre | {"temporal"})
        objeto["temporal"] = tiempo(claim.object_value.temporal)
    elif claim.symmetric:
        sujeto, objeto = sorted([sujeto, objeto])
    material = json.dumps({
        "s": sujeto,
        "p": claim.predicate.code,
        "o": objeto,
        "sym": claim.symmetric,
        "pol": claim.polarity.value,
        "mod": claim.modality.value,
        "attr": claim.attribution.model_dump(mode="json", exclude={"verb_es"}) if claim.attribution else None,
        "t": tiempo(claim.valid_time),
    }, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


class PublicationState(StrEnum):
    publicado = "publicado"
    parcial = "parcial"
    rechazado = "rechazado"


class Rejection(Modelo):
    object_id: str
    code: str
    message_es: str


class PublishedState(StrEnum):
    """Estado de un hecho ya publicado en el grafo canónico."""

    vigente = "vigente"
    reemplazada = "reemplazada"   # sostenida solo por una versión anterior del documento
    retractada = "retractada"     # retirada por una corrección humana (deshacer posible)


class PublicationReceipt(Modelo):
    """Recibo de escritura: lo que B confirma haber publicado. Base de los contadores de la web."""

    schema_version: SchemaVersion
    receipt_id: ObjId
    batch_id: ObjId
    vault_id: VaultId
    state: PublicationState
    entities_created: int = Field(ge=0)
    entities_updated: int = Field(ge=0)
    claims_written: int = Field(ge=0)
    claims_unchanged: int = Field(ge=0, description="Ya publicadas: idempotencia.")
    claims_superseded: int = Field(ge=0, description="Reemplazadas por una versión nueva del documento.")
    objects_pending_review: int = Field(ge=0, description="Sustentados sin aceptación automática ni confirmación humana.")
    objects_not_published: int = Field(ge=0, description="No sustentados: se conservan fuera del grafo canónico.")
    rejected: list[Rejection] = Field(default_factory=list)
    confirmed_chunk_ids: list[ObjId] = Field(default_factory=list, description="Fragmentos cuya escritura queda confirmada (para el checkpoint).")
    graph_revision: int = Field(ge=0)
    published_at: datetime


class CorrectionOp(StrEnum):
    editar = "editar"
    retractar = "retractar"
    fusionar = "fusionar"
    separar = "separar"
    cambiar_visibilidad = "cambiar_visibilidad"
    deshacer = "deshacer"


class Correction(Modelo):
    """Corrección desde la web. Prevalece sobre el motor y llega a A como contexto."""

    schema_version: SchemaVersion
    correction_id: ObjId
    vault_id: VaultId
    op: CorrectionOp
    target_ids: list[ObjId] = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    reason_es: str = Field(min_length=1)
    author: str = Field(min_length=1, description="Usuario de la web, nunca un secreto.")
    undo_of: ObjId | None = None
    created_at: datetime


class KnowledgeWriter(Protocol):
    """Escritor canónico único (B)."""

    def publish(self, batch: KnowledgeBatch) -> PublicationReceipt: ...

    def apply_correction(self, correction: Correction) -> PublicationReceipt: ...
