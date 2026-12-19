"""Proveedores de IA (v1 §3.8, §5.5.2). B los implementa y configura desde la web; A los consume.

Ollama local es la primera opción. Los externos son alternativas que se
habilitan desde la web y nunca reciben documentos `reservado`. Ningún modelo
concreto es una dependencia de la arquitectura: el perfil inicial (Qwen 2.5 7B,
8 vCPU en ia-server, 7200 s por trabajo) es configuración.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol

from pydantic import Field

from .comun import ModelRef, Modelo, PrivacyClass, Usage


class Capability(StrEnum):
    generacion = "generacion"
    embeddings = "embeddings"
    vision = "vision"
    verificacion = "verificacion"   # comprobación focalizada de soporte; usa un modelo generativo
    reranking = "reranking"         # solo si se demuestra necesario


class ProviderKind(StrEnum):
    ollama = "ollama"
    openai_compatible = "openai_compatible"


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
