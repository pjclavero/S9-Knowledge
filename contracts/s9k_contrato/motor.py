"""Interfaz del motor (A) y servicios que le presta B (v1 §5.1).

Frontera: B entrega SourceChunk y consume KnowledgeBatch. El motor no lee
Nextcloud, no escribe el grafo canónico y no recibe rutas, URLs ni secretos:
solo datos, configuración explícita y los servicios de este módulo.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, Sequence

from typing import Self

from pydantic import Field, model_validator

from enum import StrEnum

from .comun import AmbitoRef, Etiqueta, Modelo, NivelVisibilidad, ObjId, PrivacyClass, VaultId
from .conocimiento import Alias, Evidence, KnowledgeBatch
from .errores import CodigoError, ContratoInvalido, violacion
from .fuente import SourceChunk
from .ids import prefijo_de, vault_de
from .proveedores import ProviderSet


class RetrievalRoute(StrEnum):
    """Vía por la que la búsqueda de B encontró un candidato (1.1.0). Ordena, no prueba identidad."""

    nombre_exacto = "nombre_exacto"
    alias = "alias"
    semantica = "semantica"


class EntityCandidate(Modelo):
    """Entidad ya publicada en la bóveda, ofrecida al motor para resolver identidad.

    Desde 1.1.0 puede traer evidencias verificables (las mismas `Evidence`
    publicadas, con su cita y posición) para que el motor compare fuentes. Sin
    evidencias, el motor no puede confirmar una identidad por esa vía.
    """

    entity_id: ObjId
    preferred_label: str
    entity_type: Etiqueta
    aliases: list[Alias] = Field(default_factory=list)
    description_es: str | None = None
    blocked_merge_ids: list[ObjId] = Field(default_factory=list, description="Entidades que una persona separó de esta: no fusionar.")
    human_confirmed: bool = False
    evidences: list[Evidence] = Field(default_factory=list, max_length=20,
                                      description="Evidencias publicadas de la entidad, acotadas y ya filtradas por privacidad (1.1.0).")
    retrieved_by: list[RetrievalRoute] = Field(default_factory=list, description="Vías de recuperación (1.1.0).")
    similarity: float | None = Field(default=None, description="Puntuación de la búsqueda semántica: solo ordena; no es probabilidad de identidad (1.1.0).")
    # 1.2.0
    ambito_id: ObjId | None = Field(default=None, description="Ámbito de nacimiento de la entidad (amb).")
    nivel_visibilidad: NivelVisibilidad | None = Field(
        default=None, description="Nivel más permisivo de sus evidencias visibles en el alcance; None = pendiente_clasificacion. "
                                  "Con él el motor elige entre fusionar y equivalencia.")
    equivalent_entity_ids: list[ObjId] = Field(default_factory=list, description="Equivalencias visibles en el alcance.")
    privacy: PrivacyClass = Field(default=PrivacyClass.reservado,
                                  description="Privacidad de lo que se envía de esta candidata a un proveedor (por defecto, reservado).")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.ambito_id and prefijo_de(self.ambito_id) != "amb":
            raise ValueError("ambito_id debe ser un ámbito (amb)")
        if self.entity_id in self.equivalent_entity_ids:
            raise ValueError("una entidad no es equivalente de sí misma")
        return self


class EntityProfile(Modelo):
    """Perfil mínimo de una entidad candidata para la consulta contextual (1.1.0).

    Lo construye el motor con datos literales del fragmento; B lo compara con
    su índice de la bóveda (p. ej. con Sentence Transformers). No es un hecho
    publicado ni sustituye a las citas.
    """

    name: str = Field(min_length=1, description="Nombre literal, sin traducir.")
    entity_type: Etiqueta | None = None
    aliases: list[str] = Field(default_factory=list, max_length=20)
    context: list[str] = Field(default_factory=list, max_length=5, description="Frases literales de la fuente donde aparece.")
    description_es: str | None = Field(default=None, max_length=600)
    language: str = Field(default="und", pattern=r"^([a-z]{2,3}(-[A-Za-z0-9]{2,8})*|und)$")
    privacy: PrivacyClass


class AlcanceConsulta(Modelo):
    """Alcance de una consulta del motor a B (1.2.0). B devuelve solo lo de la cadena
    de ámbitos (nunca una partida hermana) visible al nivel del lote: los permisos
    se aplican antes de recuperar. Sin alcance: solo la raíz y `general`, nunca todo."""

    vault_id: VaultId
    ambito_id: ObjId
    cadena: list[ObjId] = Field(default_factory=list, max_length=8)
    nivel_lote: NivelVisibilidad | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        ids = [self.ambito_id, *self.cadena]
        if any(prefijo_de(i) != "amb" for i in ids):
            raise ValueError("el alcance solo contiene ids de ámbito (amb)")
        if any(vault_de(i) != self.vault_id for i in ids):
            raise ValueError("AISLAMIENTO_BOVEDA: el alcance mezcla bóvedas")
        return self

    @classmethod
    def de_ambito(cls, ambito: AmbitoRef, nivel_lote: NivelVisibilidad | None = None) -> "AlcanceConsulta":
        return cls(vault_id=ambito.vault_id, ambito_id=ambito.ambito_id, cadena=list(ambito.cadena),
                   nivel_lote=nivel_lote)


class CandidateLookup(Protocol):
    """Consulta de B sobre el grafo canónico, limitada a una bóveda.

    Implementación de B; nunca devuelve entidades de otra bóveda. El motor la
    usa para reconocer entidades ya conocidas sin reenviar documentos enteros.
    La bóveda y los permisos se aplican antes de recuperar, no filtrando después.
    """

    def find(self, vault_id: VaultId, names: Sequence[str], limit: int = 10, *,
             alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]: ...

    def get(self, vault_id: VaultId, entity_ids: Sequence[ObjId], *,
            alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]: ...

    def find_contextual(self, vault_id: VaultId, profile: EntityProfile, limit: int = 10, *,
                        alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        """Candidatos por nombre/alias exacto y por similitud del perfil (1.1.0); `alcance` desde 1.2.0."""
        ...


class EngineSettings(Modelo):
    """Ajustes del motor que la web puede mostrar. Sin secretos."""

    max_context_tokens: int = Field(default=8192, ge=1024)
    max_output_tokens: int = Field(default=2048, ge=64)
    ollama_concurrency: int = Field(default=1, ge=1, description="Presupuesto global único hacia Ollama.")
    max_retries_per_call: int = Field(default=2, ge=0)
    verification_enabled: bool = True


@dataclass
class EngineContext:
    """Contexto de una ejecución. Lo construye B."""

    vault_id: VaultId
    run_id: ObjId
    job_id: ObjId
    config_snapshot_id: str
    deadline_seconds: float
    providers: ProviderSet
    lookup: CandidateLookup
    settings: EngineSettings = field(default_factory=EngineSettings)
    #: 1.2.0: ámbito y clasificación de los fragmentos del lote. Los fija B y coinciden con los fragmentos.
    ambito: AmbitoRef | None = None
    nivel_lote: NivelVisibilidad | None = None


def comprobar_entrada(chunks: Sequence[SourceChunk], context: EngineContext) -> None:
    """Rechazo de entrada del motor (1.2.0, §5.4): todos los fragmentos de la bóveda y
    del ámbito del contexto. Fragmentos de ámbitos distintos entre sí o distintos del
    contexto se rechazan con `AISLAMIENTO_AMBITO`, igual que `AISLAMIENTO_BOVEDA`:
    nunca se parten en silencio. Un fragmento sin ámbito (1.1.0) solo es admisible si
    el contexto tampoco lo declara."""
    v = []
    if context.ambito is not None and context.ambito.vault_id != context.vault_id:
        v.append(violacion(CodigoError.AISLAMIENTO_BOVEDA, "context.ambito", context.ambito.ambito_id))
    esperado = context.ambito.ambito_id if context.ambito is not None else None
    for c in chunks:
        if c.vault_id != context.vault_id:
            v.append(violacion(CodigoError.AISLAMIENTO_BOVEDA, f"chunks[{c.chunk_id}]", c.vault_id))
        amb = getattr(c, "ambito", None)       # SourceChunk.ambito (fuente.py, B, 1.2.0)
        if (amb.ambito_id if amb is not None else None) != esperado:
            v.append(violacion(CodigoError.AISLAMIENTO_AMBITO, f"chunks[{c.chunk_id}].ambito",
                               f"{amb.ambito_id if amb is not None else None} != {esperado}"))
    if v:
        raise ContratoInvalido(v)


class KnowledgeEngine(Protocol):
    """Motor de conocimiento (A).

    Contrato de comportamiento:
    - Devuelve un único KnowledgeBatch de la misma bóveda que los fragmentos.
    - Si el plazo no alcanza, devuelve lo hecho con `outcome = parcial` y los
      pendientes en `chunk_ids_pending`; nunca trunca en silencio.
    - Un fragmento que no se pudo procesar va a `chunk_ids_failed` con su incidencia.
    - Ids y métricas los calcula el código, no el modelo.
    - No llama a servicios externos fuera de `ProviderSet`.
    """

    name: str
    version: str

    def process(self, chunks: Sequence[SourceChunk], context: EngineContext) -> KnowledgeBatch: ...
