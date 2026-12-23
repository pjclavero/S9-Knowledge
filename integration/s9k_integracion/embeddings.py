"""Embeddings locales en proceso con Sentence Transformers (`EmbeddingModel`).

Desarrollo nuevo de B02.4 (IMPLEMENTACION_MOTOR_INTEGRADO §5.3). Se usa la API
pública de la biblioteca (`SentenceTransformer.encode`), sin reimplementar nada:

- `device="cpu"`, `local_files_only=True`, `trust_remote_code=False` y la ruta
  local aprobada que fija la configuración del despliegue: nunca se descarga;
- prefijo E5 configurable (`query: ` para tareas simétricas, según la ficha del
  modelo) y normalización L2;
- sin truncamiento silencioso: si un texto supera `max_seq_length` tokens del
  propio tokenizador del modelo, se rechaza (`EntradaDemasiadoLarga`);
- registra dimensión, revisión y límite de entrada (`ModelResource`).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from s9k_contrato.comun import ModelRef, PrivacyClass, Usage
from s9k_contrato.proveedores import (
    Capability,
    EmbeddingResult,
    ModelResource,
    ProviderConfig,
    ProviderKind,
    puede_enviar,
)

from .errores import EntradaDemasiadoLarga, EnvioNoPermitido, ProveedorNoDisponible
from .recursos import carga_pesada


@dataclass
class ConfigEmbeddings:
    """Configuración del modelo local. `ruta_local` viene del despliegue, no del repositorio."""

    ruta_local: str
    modelo: str = "intfloat/multilingual-e5-small"
    revision: str | None = None
    prefijo: str = "query: "
    lote: int = 16
    hilos: int | None = None
    licencia: str | None = None


def _fabrica_por_defecto(cfg: ConfigEmbeddings) -> Any:
    import torch
    from sentence_transformers import SentenceTransformer

    if cfg.hilos:
        torch.set_num_threads(int(cfg.hilos))
    return SentenceTransformer(cfg.ruta_local, device="cpu", local_files_only=True,
                               trust_remote_code=False)


@dataclass
class EmbeddingsLocales:
    """`EmbeddingModel` del contrato. Carga perezosa: una sola vez por proceso."""

    proveedor: ProviderConfig
    config: ConfigEmbeddings
    fabrica: Callable[[ConfigEmbeddings], Any] = field(default=_fabrica_por_defecto, repr=False)
    _modelo: Any = field(default=None, init=False, repr=False)
    carga_s: float = field(default=0.0, init=False)
    _carga_informada: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.proveedor.kind != ProviderKind.local_en_proceso or Capability.embeddings not in self.proveedor.capabilities:
            raise ProveedorNoDisponible("los embeddings locales necesitan un proveedor 'local_en_proceso' con 'embeddings'")

    # ------------------------------------------------------------------ carga
    @property
    def modelo(self) -> Any:
        if self._modelo is None:
            with carga_pesada("embeddings", f"modelo de embeddings {self.config.modelo}"):
                t0 = time.monotonic()
                try:
                    self._modelo = self.fabrica(self.config)
                except OSError as exc:
                    raise ProveedorNoDisponible(f"modelo de embeddings no disponible localmente: {type(exc).__name__}") from exc
                self.carga_s = time.monotonic() - t0
        return self._modelo

    @property
    def dimension(self) -> int:
        m = self.modelo
        f = getattr(m, "get_embedding_dimension", None) or m.get_sentence_embedding_dimension
        return int(f())

    @property
    def max_tokens(self) -> int:
        return int(self.modelo.max_seq_length)

    def recurso(self, library_version: str | None = None) -> ModelResource:
        if library_version is None:
            # Versión por los metadatos del paquete: importar la biblioteca cargaría torch (carga pesada).
            from importlib.metadata import PackageNotFoundError, version
            try:
                library_version = version("sentence-transformers")
            except PackageNotFoundError:
                library_version = "desconocida"
        return ModelResource(provider_id=self.proveedor.provider_id, capability=Capability.embeddings,
                             library="sentence-transformers", library_version=library_version,
                             model=self.config.modelo, revision=self.config.revision,
                             dimension=self.dimension, max_input_tokens=self.max_tokens,
                             license=self.config.licencia)

    def ref(self) -> ModelRef:
        return ModelRef(provider_id=self.proveedor.provider_id, capability=Capability.embeddings.value,
                        model=self.config.modelo, digest=self.config.revision, context_tokens=self.max_tokens)

    # -------------------------------------------------------------- operación
    def _comprobar_longitud(self, textos: list[str]) -> None:
        tok = getattr(self.modelo, "tokenizer", None)
        if tok is None:
            raise ProveedorNoDisponible("el modelo no expone tokenizador: no se puede garantizar que no trunca")
        limite = self.max_tokens
        for i, t in enumerate(textos):
            n = len(tok(t, add_special_tokens=True, truncation=False)["input_ids"])
            if n > limite:
                raise EntradaDemasiadoLarga(f"texto {i}: {n} tokens > {limite}; no se trunca en silencio")

    def vectores(self, textos: list[str]):
        """Tensores normalizados (para `util.semantic_search`). Aplica prefijo y límites."""
        entradas = [self.config.prefijo + t for t in textos]
        self._comprobar_longitud(entradas)
        return self.modelo.encode(entradas, batch_size=self.config.lote, normalize_embeddings=True,
                                  convert_to_tensor=True, show_progress_bar=False)

    def embed(self, texts: list[str], privacy: PrivacyClass) -> EmbeddingResult:
        if not puede_enviar(privacy, self.proveedor):
            raise EnvioNoPermitido(f"{self.proveedor.provider_id}: proveedor deshabilitado")
        t0 = time.monotonic()
        v = self.vectores(list(texts))
        dur = time.monotonic() - t0
        filas = v.tolist() if hasattr(v, "tolist") else [list(map(float, x)) for x in v]
        carga = 0.0 if self._carga_informada else self.carga_s
        self._carga_informada = True
        return EmbeddingResult(vectors=filas, dimension=self.dimension, model=self.ref(),
                               usage=Usage(calls=1, inference_seconds=max(0.0, dur - carga),
                                           cold_load_seconds=carga))
