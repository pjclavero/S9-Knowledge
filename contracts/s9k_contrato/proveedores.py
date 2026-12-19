"""Proveedores de IA (v1 §3.8, §5.5.2). B los implementa y configura desde la web; A los consume.

Ollama local es la primera opción. Los externos son alternativas que se
habilitan desde la web y nunca reciben documentos `reservado`. Ningún modelo
concreto es una dependencia de la arquitectura: el perfil inicial (Qwen 2.5 7B,
8 vCPU en ia-server, 7200 s por trabajo) es configuración.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol, Self

from pydantic import Field, model_validator

from .comun import ModelRef, Modelo, PrivacyClass, Sha256, Usage


class Capability(StrEnum):
    generacion = "generacion"
    embeddings = "embeddings"
    vision = "vision"
    verificacion = "verificacion"   # comprobación focalizada de soporte; usa un modelo generativo
    reranking = "reranking"         # solo si se demuestra necesario


class ProviderKind(StrEnum):
    ollama = "ollama"
    openai_compatible = "openai_compatible"
    #: Biblioteca cargada en el mismo proceso (p. ej. Sentence Transformers con
    #: pesos locales aprobados). Sin URL, sin red y sin credenciales (1.1.0).
    local_en_proceso = "local_en_proceso"


#: Capacidades que un proveedor en proceso puede declarar. La generación y la
#: verificación siguen pasando por el servidor de IA (Ollama) con su cola única.
CAPACIDADES_EN_PROCESO = frozenset({Capability.embeddings, Capability.reranking})


class ProviderConfig(Modelo):
    """Configuración de un proveedor tal como la guarda la web. Sin secretos en claro."""

    provider_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,40}$")
    kind: ProviderKind
    local: bool = Field(description="True si el servicio está dentro de la infraestructura propia.")
    enabled: bool = True
    capabilities: list[Capability] = Field(min_length=1)
    model: str = Field(min_length=1)
    priority: int = Field(default=100, ge=0, description="Menor = preferente.")
    allows_private_data: bool = Field(default=False, description="Solo relevante para externos; nunca habilita 'reservado'.")
    params: dict[str, Any] = Field(default_factory=dict, description="num_ctx, temperature, timeout_s, keep_alive…")
    secret_ref: str | None = Field(default=None, description="Nombre de la credencial en el almacén cifrado; nunca el valor.")

    @model_validator(mode="after")
    def _en_proceso(self) -> Self:
        if self.kind == ProviderKind.local_en_proceso:
            if not self.local:
                raise ValueError("un proveedor en proceso es local por definición")
            if self.secret_ref is not None:
                raise ValueError("un proveedor en proceso no usa credenciales")
            ajenas = [c for c in self.capabilities if c not in CAPACIDADES_EN_PROCESO]
            if ajenas:
                raise ValueError(f"capacidades no admitidas en proceso: {ajenas}")
            if any(k in self.params for k in ("base_url", "url", "endpoint")):
                raise ValueError("un proveedor en proceso no tiene URL")
        return self


class ModelResource(Modelo):
    """Recurso de modelo realmente cargado: manifiesto reproducible (1.1.0).

    Registra qué biblioteca, versión, modelo, revisión y ficheros de pesos se
    usaron en una ejecución, para no comparar vectores de modelos distintos ni
    medir con un recurso distinto del declarado. Sin rutas del servidor.
    """

    provider_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,40}$")
    capability: Capability
    library: str = Field(min_length=1, description="p. ej. 'sentence-transformers' o 'stanza'.")
    library_version: str = Field(min_length=1)
    model: str = Field(min_length=1, description="Nombre público del modelo o paquete.")
    revision: str | None = Field(default=None, description="Commit o versión de recursos del modelo.")
    language: str | None = Field(default=None, pattern=r"^([a-z]{2,3}(-[A-Za-z0-9]{2,8})*|und)$")
    files_sha256: dict[str, Sha256] = Field(default_factory=dict, description="Fichero relativo -> hash de sus bytes.")
    dimension: int | None = Field(default=None, ge=1, description="Dimensión de los vectores, si es un modelo de embeddings.")
    max_input_tokens: int | None = Field(default=None, ge=1, description="Entrada máxima sin truncar.")
    license: str | None = None
    device: str = "cpu"


#: Configuración inicial aprobada (DO-04 y orden del 17-12-2026). Es un perfil, no una dependencia.
PERFIL_INICIAL = {
    "generacion": {"kind": "ollama", "model": "qwen2.5:7b", "local": True},
    "cpu_ia_server": 8,
    "plazo_por_trabajo_s": 7200,
    "concurrencia_ollama": 1,
    "contexto_tokens_por_defecto": 8192,
}


def puede_enviar(privacy: PrivacyClass, proveedor: ProviderConfig) -> bool:
    """Política de salida de datos: el único punto que la decide."""
    if not proveedor.enabled:
        return False
    if proveedor.local:
        return True
    if privacy == PrivacyClass.reservado:
        return False
    if privacy == PrivacyClass.privado:
        return proveedor.allows_private_data
    return True


class GenerationRequest(Modelo):
    system: str | None = None
    prompt: str
    json_schema: dict[str, Any] | None = Field(default=None, description="Salida estructurada, si se pide.")
    max_tokens: int = Field(ge=1)
    temperature: float = Field(default=0, ge=0, le=2)
    privacy: PrivacyClass


class FinishReason(StrEnum):
    stop = "stop"
    length = "length"        # truncada: el llamador subdivide o reanuda, no la da por buena
    error = "error"


class GenerationResult(Modelo):
    text: str
    parsed: Any | None = None
    finish_reason: FinishReason
    model: ModelRef
    usage: Usage


class EmbeddingResult(Modelo):
    vectors: list[list[float]]
    dimension: int = Field(ge=1)
    model: ModelRef
    usage: Usage


class VisionResult(Modelo):
    description: str
    extracted_text: str | None = None
    model: ModelRef
    usage: Usage


class GenerativeModel(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResult: ...


class EmbeddingModel(Protocol):
    def embed(self, texts: list[str], privacy: PrivacyClass) -> EmbeddingResult: ...


class VisionModel(Protocol):
    def describe(self, image: bytes, mime_type: str, instruction: str, privacy: PrivacyClass) -> VisionResult: ...


class Reranker(Protocol):
    def rerank(self, query: str, documents: list[str], privacy: PrivacyClass) -> list[float]: ...


class ProviderSet(Protocol):
    """Lo que B entrega a A: proveedores ya resueltos, con la política de datos aplicada.

    `None` en una capacidad significa no disponible: el motor lo declara como
    incidencia (p. ej. una imagen sin modelo de visión), nunca finge éxito.
    """

    generation: GenerativeModel
    embeddings: EmbeddingModel | None
    vision: VisionModel | None
    verification: GenerativeModel | None
    reranker: Reranker | None
