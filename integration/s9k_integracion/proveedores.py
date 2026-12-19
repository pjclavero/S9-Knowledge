"""`ProviderSet` de B: un único puerto de proveedores para el motor de A.

Adaptación de la idea de `legacy/v3/data-engine/app/knowledge_v3/extraction/provider_port.py@v3-archivada`
y de la configuración de `external_processing/providers/ollama.py@v3-archivada`
(sin endpoint por defecto). Reglas:

- solo se construyen proveedores habilitados, por prioridad (menor = preferente);
- generación y verificación: Ollama local (`OllamaGenerativo`), con el mismo
  semáforo global por servidor (concurrencia 1 del perfil inicial);
- embeddings: biblioteca en proceso (`local_en_proceso`, Sentence Transformers);
- visión y reranking: `None` (no hay modelo autorizado); el motor lo declara;
- los proveedores externos (`openai_compatible`) no se implementan en B02.4: no
  hay alternativa externa por defecto ni caída silenciosa a otro proveedor;
- `puede_enviar` se aplica en cada petición dentro de cada proveedor.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

from s9k_contrato.proveedores import (
    Capability,
    EmbeddingModel,
    GenerativeModel,
    ProviderConfig,
    ProviderKind,
    Reranker,
    VisionModel,
)

from .embeddings import ConfigEmbeddings, EmbeddingsLocales
from .errores import ProveedorNoDisponible
from .generacion import OllamaGenerativo, config_desde_proveedor


@dataclass
class ConjuntoProveedores:
    """Implementación de `ProviderSet`. `notas` explica cada capacidad no disponible."""

    generation: GenerativeModel
    embeddings: EmbeddingModel | None = None
    vision: VisionModel | None = None
    verification: GenerativeModel | None = None
    reranker: Reranker | None = None
    notas: list[str] = field(default_factory=list)


def _por_capacidad(configs: Sequence[ProviderConfig], cap: Capability) -> list[ProviderConfig]:
    return sorted((c for c in configs if c.enabled and cap in c.capabilities), key=lambda c: (c.priority, c.provider_id))


def construir_proveedores(configs: Sequence[ProviderConfig], *, endpoints: Mapping[str, str],
                          embeddings: ConfigEmbeddings | None = None) -> ConjuntoProveedores:
    """`endpoints`: provider_id -> URL base, del despliegue (nunca del repositorio)."""
    notas: list[str] = []

    def generativo(cap: Capability) -> OllamaGenerativo | None:
        for c in _por_capacidad(configs, cap):
            if c.kind != ProviderKind.ollama:
                notas.append(f"{c.provider_id}: tipo {c.kind.value} no implementado en B02.4; no se usa")
                continue
            if not c.local:
                notas.append(f"{c.provider_id}: Ollama no local; no se usa sin autorización")
                continue
            if c.provider_id not in endpoints:
                notas.append(f"{c.provider_id}: sin endpoint en la configuración del despliegue")
                continue
            return OllamaGenerativo(c, config_desde_proveedor(c, endpoints[c.provider_id]), capability=cap)
        return None

    gen = generativo(Capability.generacion)
    if gen is None:
        raise ProveedorNoDisponible("no hay proveedor de generación local disponible: " + "; ".join(notas))
    ver = generativo(Capability.verificacion)
    if ver is None:
        notas.append("verificación no disponible: el motor debe dejar las afirmaciones como no comprobadas")

    emb = None
    for c in _por_capacidad(configs, Capability.embeddings):
        if c.kind == ProviderKind.local_en_proceso and embeddings is not None:
            emb = EmbeddingsLocales(c, embeddings)
            break
        notas.append(f"{c.provider_id}: embeddings de tipo {c.kind.value} no disponibles en B02.4")
    if emb is None:
        notas.append("embeddings no disponibles: el lookup solo usa la vía textual")
    notas.append("visión no disponible: no hay modelo de visión autorizado")
    return ConjuntoProveedores(generation=gen, embeddings=emb, vision=None, verification=ver,
                               reranker=None, notas=notas)
