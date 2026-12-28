"""`ProviderSet` de B: un único puerto de proveedores para el motor de A (§11).

Adaptación de la idea de `legacy/v3/data-engine/app/knowledge_v3/extraction/provider_port.py@v3-archivada`
y de las asignaciones por función de `legacy/v3/data-engine/app/knowledge_v3/proveedores_ia.py@v3-archivada`
(`Asignacion`, `ConfiguracionIA.de_funcion`: lista ordenada de proveedores por función).

Reglas:
- tipos implementados: `ollama` (`OllamaGenerativo`), `openai_compatible`
  (`OpenAICompatibleGenerativo` / `OpenAICompatibleEmbeddings`; NVIDIA y otros
  servicios con esa interfaz) y `local_en_proceso` (Sentence Transformers).
  Anthropic y Gemini usan su adaptador nativo (`params.protocolo`, `nativos.py`);
- selección por función (`Funcion`): entidades, relaciones, atributos,
  eventos y cronología, verificación, visión, embeddings y reranking. Sin
  selección explícita, cada función toma los proveedores habilitados que
  declaran su capacidad, por prioridad;
- el contrato 1.1.0 tiene un solo puerto `generation` para las cuatro
  funciones generativas: si la selección les asigna proveedores distintos, la
  configuración se rechaza (no se usa en silencio otro proveedor del pedido);
- un externo solo entra si la política del despliegue habilita externos; el
  relevo en tiempo de ejecución es solo hacia locales (sin caída a externos);
- embeddings: un único proveedor, sin relevo (no se mezclan espacios vectoriales);
- visión y reranking: `None` (no hay modelo autorizado); el motor lo declara;
- cada proveedor queda envuelto en `ProveedorTrazado`/`EmbeddingsTrazados`
  (política, presupuesto, reintentos de una sola capa y traza por llamada).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from s9k_contrato.proveedores import (
    Capability,
    EmbeddingModel,
    GenerativeModel,
    ProviderConfig,
    ProviderKind,
    Reranker,
    VisionModel,
)

from . import http_seguro
from .credenciales import ResolutorCredenciales
from .embeddings import ConfigEmbeddings, EmbeddingsLocales
from .errores import ConfiguracionInvalida, DestinoNoPermitido, ProveedorNoDisponible
from .externos import OpenAICompatibleEmbeddings, limite_desde_proveedor
from .generacion import OllamaGenerativo, config_desde_proveedor, exigir_nombre_local
from .nativos import GENERATIVOS, protocolo_de
from .politica import PoliticaSalida
from .trazas import EmbeddingsTrazados, Opcion, Presupuesto, ProveedorTrazado, RespuestasPersistentes, Traza


class Funcion(StrEnum):
    entidades = "entidades"
    relaciones = "relaciones"
    atributos = "atributos"
    eventos_cronologia = "eventos_cronologia"
    verificacion = "verificacion"
    vision = "vision"
    embeddings = "embeddings"
    reranking = "reranking"


CAPACIDAD = {Funcion.entidades: Capability.generacion, Funcion.relaciones: Capability.generacion,
             Funcion.atributos: Capability.generacion, Funcion.eventos_cronologia: Capability.generacion,
             Funcion.verificacion: Capability.verificacion, Funcion.vision: Capability.vision,
             Funcion.embeddings: Capability.embeddings, Funcion.reranking: Capability.reranking}
FUNCIONES_GENERATIVAS = (Funcion.entidades, Funcion.relaciones, Funcion.atributos, Funcion.eventos_cronologia)

#: provider_id -> fábrica(cfg, capacidad) para inyectar una instancia (pruebas, modo simulado).
Fabricas = Mapping[str, Callable[[ProviderConfig, Capability], Any]]


@dataclass
class ConjuntoProveedores:
    """Implementación de `ProviderSet`. `notas` explica cada capacidad no disponible o descartada."""

    generation: GenerativeModel
    embeddings: EmbeddingModel | None = None
    vision: VisionModel | None = None
    verification: GenerativeModel | None = None
    reranker: Reranker | None = None
    notas: list[str] = field(default_factory=list)
    por_funcion: dict[str, Any] = field(default_factory=dict)
    traza: Traza | None = None
    presupuesto: Presupuesto | None = None
    politica: PoliticaSalida = field(default_factory=PoliticaSalida)

    def para_funcion(self, funcion: Funcion | str) -> Any:
        return self.por_funcion.get(Funcion(funcion).value)

    def liberar_modelos(self) -> None:
        """Suelta los modelos que este conjunto tenga cargados en el proceso (hoy, los embeddings)."""
        liberar = getattr(self.embeddings, "liberar", None)
        if liberar is not None:
            liberar()

    @property
    def externos_activos(self) -> bool:
        """¿Algún proveedor externo puede recibir datos en esta ejecución? (lo usa el lookup para filtrar)."""
        for p in self.por_funcion.values():
            opciones = getattr(p, "opciones", None) or [getattr(p, "opcion", None)]
            if any(o is not None and not o.cfg.local for o in opciones):
                return True
        return False


def _candidatos(configs: Sequence[ProviderConfig], f: Funcion, seleccion: Mapping[str, Sequence[str]] | None,
                notas: list[str]) -> list[ProviderConfig]:
    cap = CAPACIDAD[f]
    por_id = {c.provider_id: c for c in configs}
    if seleccion and f.value in seleccion:
        out = []
        for pid in seleccion[f.value]:
            c = por_id.get(pid)
            if c is None:
                raise ConfiguracionInvalida(f"función {f.value}: proveedor {pid!r} no configurado")
            if cap not in c.capabilities:
                raise ConfiguracionInvalida(f"función {f.value}: {pid} no declara la capacidad {cap.value}")
            if not c.enabled:
                notas.append(f"{f.value}: {pid} deshabilitado; no se usa")
                continue
            out.append(c)
        return out
    return sorted((c for c in configs if c.enabled and cap in c.capabilities), key=lambda c: (c.priority, c.provider_id))


def construir_proveedores(configs: Sequence[ProviderConfig], *, endpoints: Mapping[str, str],
                          embeddings: ConfigEmbeddings | None = None,
                          politica: PoliticaSalida | None = None,
                          seleccion: Mapping[str, Sequence[str]] | None = None,
                          credenciales: ResolutorCredenciales | None = None,
                          traza: Traza | None = None, presupuesto: Presupuesto | None = None,
                          fabricas: Fabricas | None = None,
                          respuestas: RespuestasPersistentes | None = None,
                          libros_coste: Path | None = None) -> ConjuntoProveedores:
    """`endpoints`: provider_id -> URL base, de la configuración del despliegue (nunca del repositorio).
    `libros_coste`: directorio (del despliegue) donde se conserva el gasto de cada externo entre ejecuciones."""
    politica = politica or PoliticaSalida()
    traza = traza or Traza()
    fabricas = fabricas or {}
    notas: list[str] = []
    instancias: dict[tuple[str, str], Any] = {}
    limites: dict[str, Any] = {}       # un tope por proveedor, compartido por sus capacidades

    def instancia(c: ProviderConfig, cap: Capability) -> Any | None:
        clave = (c.provider_id, cap.value)
        if clave in instancias:
            return instancias[clave]
        m = None
        if c.provider_id in fabricas:
            m = fabricas[c.provider_id](c, cap)
        elif c.kind == ProviderKind.local_en_proceso:
            if cap == Capability.embeddings and embeddings is not None:
                m = EmbeddingsLocales(c, embeddings)
            else:
                notas.append(f"{c.provider_id}: {cap.value} en proceso sin modelo configurado")
        elif c.provider_id not in endpoints:
            notas.append(f"{c.provider_id}: sin endpoint en la configuración del despliegue")
        elif c.kind == ProviderKind.ollama:
            if not c.local:       # Ollama no lleva credencial ni límite de coste: solo en la red propia
                notas.append(f"{c.provider_id}: Ollama solo se admite como servicio local; no se usa")
            elif cap in (Capability.generacion, Capability.verificacion):
                m = OllamaGenerativo(c, config_desde_proveedor(c, endpoints[c.provider_id]), capability=cap,
                                     politica=politica)
            else:
                notas.append(f"{c.provider_id}: {cap.value} por Ollama no implementado en B02.4")
        elif c.kind == ProviderKind.openai_compatible:
            coste = None
            if not c.local:      # un externo sin límite de coste declarado no se usa (falla cerrado)
                try:
                    coste = limites.setdefault(c.provider_id, limite_desde_proveedor(c, libros_coste))
                except ConfiguracionInvalida as exc:
                    notas.append(f"{exc}; no se usa")
                    instancias[clave] = None
                    return None
            try:
                http_seguro.comprobar_destino(endpoints[c.provider_id], local=c.local)
                protocolo = protocolo_de(c)
                if c.local:       # un servidor compatible propio puede ser el mismo Ollama
                    exigir_nombre_local(c.model)
            except (ConfiguracionInvalida, DestinoNoPermitido) as exc:
                notas.append(f"{c.provider_id}: {exc}; no se usa")
                instancias[clave] = None
                return None
            comunes = dict(base_url=endpoints[c.provider_id], credenciales=credenciales, politica=politica,
                           timeout_s=float(c.params.get("timeout_s", 180)), coste=coste)
            if cap in (Capability.generacion, Capability.verificacion):
                m = GENERATIVOS[protocolo](c, capability=cap, **comunes)
            elif cap == Capability.embeddings and protocolo == "openai":
                m = OpenAICompatibleEmbeddings(c, **comunes)
            else:
                notas.append(f"{c.provider_id}: {cap.value} compatible con OpenAI no implementado")
        instancias[clave] = m
        return m

    def opciones(f: Funcion) -> list[Opcion]:
        out: list[Opcion] = []
        for c in _candidatos(configs, f, seleccion, notas):
            if politica.bloqueado_por_evaluacion(c):
                notas.append(f"{f.value}: {c.provider_id} es externo y es una evaluación local; no se usa")
                continue
            if not c.local and not politica.externos_permitidos:
                notas.append(f"{f.value}: {c.provider_id} es externo y el despliegue no habilita externos; no se usa")
                continue
            if out and not c.local:   # único punto de la regla: ProveedorTrazado (aquí solo se anota y no se instancia)
                notas.append(f"{f.value}: {c.provider_id} externo no entra como relevo (sin caída automática a externos)")
                continue
            m = instancia(c, CAPACIDAD[f])
            if m is not None:
                out.append(Opcion(c, m))
        return out

    por_funcion: dict[str, Any] = {}
    primarias = {}
    for f in FUNCIONES_GENERATIVAS + (Funcion.verificacion,):
        ops = opciones(f)
        if ops:
            por_funcion[f.value] = ProveedorTrazado(f.value, ops, politica=politica, traza=traza, presupuesto=presupuesto,
                                                 respuestas=respuestas)
            primarias[f] = [o.cfg.provider_id for o in por_funcion[f.value].opciones]
    gen_listas = {f: primarias.get(f) for f in FUNCIONES_GENERATIVAS}
    if len({tuple(v) if v else None for v in gen_listas.values()}) > 1:
        raise ConfiguracionInvalida(
            "el contrato 1.1.0 tiene un solo puerto de generación: entidades, relaciones, atributos y "
            f"eventos/cronología deben usar los mismos proveedores ({ {k.value: v for k, v in gen_listas.items()} })")
    gen = por_funcion.get(Funcion.entidades.value)
    if gen is None:
        raise ProveedorNoDisponible("no hay proveedor de generación disponible: " + "; ".join(notas))
    ver = por_funcion.get(Funcion.verificacion.value)
    if ver is None:
        notas.append("verificación no disponible: el motor debe dejar las afirmaciones como no comprobadas")

    emb = None
    ops_emb = opciones(Funcion.embeddings)
    if ops_emb:
        emb = EmbeddingsTrazados(ops_emb[0], politica=politica, traza=traza)
        por_funcion[Funcion.embeddings.value] = emb
        if len(ops_emb) > 1:
            notas.append("embeddings: un solo proveedor, sin relevo (no se mezclan espacios vectoriales)")
    else:
        notas.append("embeddings no disponibles: el lookup solo usa la vía textual")
    for f in (Funcion.vision, Funcion.reranking):
        if _candidatos(configs, f, seleccion, notas):
            notas.append(f"{f.value}: configurado pero sin adaptador en B02.4; no disponible")
    notas.append("visión no disponible: no hay modelo de visión autorizado")
    return ConjuntoProveedores(generation=gen, embeddings=emb, vision=None, verification=ver, reranker=None,
                               notas=notas, por_funcion=por_funcion, traza=traza, presupuesto=presupuesto,
                               politica=politica)
