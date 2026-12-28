"""B5: comprobación conjunta `documento → SourceChunk → motor real de A → KnowledgeBatch`.

No es un extractor: carga el motor de A (`s9k_engine:crear_motor`; si
`S9K_ENGINE_SRC` está definida, se importa desde esa ruta) y le entrega
fragmentos, proveedores y búsqueda de candidatos de B. No hay escritor ni
Neo4j: cada lote se valida con `validar_lote` y la contabilidad propia de B.

Registra por etapa, en un directorio de resultados FUERA del repositorio:
salida de Stanza, extracciones de LangExtract por pasada, consultas y
candidatos de Sentence Transformers, decisiones de identidad, lote final,
conocimiento validado, errores, pérdidas entre etapas, tiempos, tokens y RSS.
La observación envuelve objetos y funciones del motor en tiempo de ejecución
para mirar sus entradas y salidas; no cambia lo que devuelven.

Inferencia: Ollama local con `num_ctx=8192` (otro contexto obliga a recargar el modelo) y
`keep_alive` de 30 min, ampliable con `--keep-alive` o `S9K_KEEP_ALIVE`; sin guarda de recursos
(`S9K_IA_GUARDA_CMD`) se recorta a 5 min, y con la guarda en rojo no se empieza (PR #335, sin un
segundo módulo de guarda: se usa `vigilancia.consultar_guarda`). Presupuesto (`--presupuesto-s`)
obligatorio en modo real: suma `prompt_eval_duration + eval_duration`, separa
`load_duration` y, al agotarse, rechaza las llamadas siguientes sin enviarlas;
el motor recibe el error, cierra el lote (fragmentos fallidos, nada sustentado
sin verificación) y la ejecución termina con código 3.

Uso (sin secretos en la línea de órdenes; la URL de Ollama va en `S9K_OLLAMA_URL`):

    flock <cerrojo de procesos pesados> python -m s9k_integracion.comprobacion \\
        --boveda comprobacion-b5 --idioma es --privacidad publico \\
        --documento docs/a.txt=<fichero a> --documento docs/b.txt=<fichero b> \\
        --resultados <directorio nuevo> --presupuesto-s 1000 [--simulado]
"""
from __future__ import annotations

import argparse
import dataclasses
import importlib
import json
import os
import resource
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from s9k_contrato.comun import NivelVisibilidad, PrivacyClass, combinar_restrictivo, comparar_restriccion
from s9k_contrato.conocimiento import BatchOutcome, KnowledgeBatch, es_publicable
from s9k_contrato.errores import Violacion
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, config_id, derive_id, sha256_de
from s9k_contrato.motor import EngineContext, EngineSettings, EntityCandidate, KnowledgeEngine
from s9k_contrato.proveedores import ProviderConfig
from s9k_contrato.validacion import PendienteEscritor, pendientes_del_escritor, validar_lote

from .busqueda import BusquedaCandidatos
from .documentos import exigir_pdftotext, leer_fuente
from .embeddings import ConfigEmbeddings
from .errores import AislamientoBoveda, ConfiguracionInvalida, MotorNoDisponible, ParadaFinal, RecursosInsuficientes
from .fragmentacion import fragmentar
from .politica import PoliticaSalida, mas_restrictiva
from .proveedores import construir_proveedores
from .recursos import GuardaEnEspera, carga_pesada
from .simulacion import GenerativoSimulado
from . import fases as fases_mod
from . import vigilancia as vigilancia_mod
from .trazas import RECHAZADA_POR_PRESUPUESTO, Presupuesto, RespuestasPersistentes, Traza, con_tarea

MOTOR_POR_DEFECTO = "s9k_engine:crear_motor"
NUM_CTX = 8192
KEEP_ALIVE = "30m"
#: Sin guarda de recursos no hay señal de margen: el modelo no se queda residente más de esto.
KEEP_ALIVE_SIN_GUARDA = "5m"
RAIZ_REPO = Path(__file__).resolve().parents[2]
SALIDA_PRESUPUESTO_AGOTADO = 3
#: Fase LLM sin el análisis de la fase 1 de algún grupo: se niega en vez de suplirlo con Stanza.
SALIDA_SIN_ANALISIS = 4


#: SIGTERM en la fase LLM: se cierra la petición en curso, lo completado queda guardado y se sale en pausa.
SALIDA_PAUSA = 5
#: Carga única: parada final (`parada_emergencia`); lo completado queda guardado y no se reintenta nada.
SALIDA_PARADA = 7
_EN_CURSO: dict[str, Path | None] = {"salida": None, "pid": None}


class PausaSolicitada(BaseException):
    """SIGTERM recibido: BaseException para atravesar cualquier `except Exception` del motor."""


def _pausar(signum: int, _frame: Any) -> None:
    raise PausaSolicitada(signal.Signals(signum).name)


def _cerrar_en_pausa(exc: PausaSolicitada) -> None:
    """Deja constancia de la pausa en los resultados (lo completado ya está en el punto de control)."""
    if _EN_CURSO["salida"] is not None:
        _escribir(_EN_CURSO["salida"] / "pausa.json",
                  {"estado": "pausado", "senal": str(exc), "instante": datetime.now(timezone.utc).isoformat(),
                   "reanudar": "relanzar la misma fase con el mismo almacén: lo completado no se repite"})


def _cerrar_en_parada(exc: ParadaFinal | GuardaEnEspera) -> None:
    if _EN_CURSO["salida"] is not None:
        _escribir(_EN_CURSO["salida"] / "parada.json",
                  {"estado": "parada_emergencia", "motivo": str(exc), "instante": datetime.now(timezone.utc).isoformat(),
                   "reanudar": "no automáticamente: lo completado está guardado; relanzar solo con decisión expresa"})


def _quitar_pid() -> None:
    if _EN_CURSO["pid"] is not None:
        _EN_CURSO["pid"].unlink(missing_ok=True)


class AnalisisAusente(ConfiguracionInvalida):
    """La fase LLM necesita el análisis guardado de la fase 1 para todos sus grupos."""

    codigo = "analisis_ausente"
CARACTERES_POR_TOKEN = 3.0


# ------------------------------------------------------------------ motor
def cargar_motor(especificacion: str = MOTOR_POR_DEFECTO, *, familia: str = "stanza", **opciones: Any) -> KnowledgeEngine:
    """`modulo:objeto`. Si el objeto es invocable y no es ya un motor, se invoca con `opciones`.

    La importación y la construcción del motor (que carga Stanza) pasan por `recursos.carga_pesada`. `familia`:
    "stanza" salvo en la fase LLM ("llm"), que trabaja con el análisis guardado y nunca carga Stanza."""
    src = os.environ.get("S9K_ENGINE_SRC")
    if src and src not in sys.path:
        sys.path.insert(0, src)
    modulo, _, nombre = especificacion.partition(":")
    with carga_pesada(familia, f"motor {especificacion}"):
        try:
            mod = importlib.import_module(modulo)
        except ImportError as exc:
            raise MotorNoDisponible(f"motor de A no instalado ({modulo}): no hay sustituto") from exc
        obj = getattr(mod, nombre or "crear_motor", None)
        if obj is None:
            raise MotorNoDisponible(f"{modulo} no expone {nombre!r}")
        motor = obj if hasattr(obj, "process") and not isinstance(obj, type) else obj(**opciones)
    if not hasattr(motor, "process"):
        raise MotorNoDisponible(f"{especificacion} no produce un KnowledgeEngine")
    return motor


@dataclass
class ResultadoComprobacion:
    batch: KnowledgeBatch
    violaciones: list[Violacion]
    contabilidad: list[str]
    segundos: float
    #: Lo que no invalida el lote pero impide publicar cada elemento hasta que el escritor (B06) lo
    #: resuelva (`pendientes_del_escritor`). Viaja con el lote y sale en el informe: nunca se descarta.
    pendientes: list[PendienteEscritor] = dataclasses.field(default_factory=list)

    @property
    def valido(self) -> bool:
        return not self.violaciones and not self.contabilidad

    def pendientes_json(self) -> list[dict[str, Any]]:
        return [x.model_dump(mode="json") for x in self.pendientes]


def comprobar_contabilidad(batch: KnowledgeBatch, chunks: Sequence[SourceChunk]) -> list[str]:
    """Comprobación propia de B: ningún fragmento se pierde ni se declara completo sin serlo."""
    errores: list[str] = []
    esperados = {c.chunk_id for c in chunks}
    p, q, f = set(batch.chunk_ids_processed), set(batch.chunk_ids_pending), set(batch.chunk_ids_failed)
    if (p & q) or (p & f) or (q & f):
        errores.append("un fragmento figura en más de un estado")
    if p | q | f != esperados:
        errores.append(f"fragmentos no contabilizados: {sorted(esperados - (p | q | f))}; ajenos: {sorted((p | q | f) - esperados)}")
    if batch.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos) and (q or f):
        errores.append("lote declarado completo con fragmentos pendientes o fallidos")
    return errores


def estado_de_fase(batch: KnowledgeBatch | None, chunk_ids: Sequence[str], rechazadas_por_presupuesto: int) -> dict[str, Any]:
    """Estado del TRABAJO de una fase, decidido por B (orquestador), no copiado del `outcome` del motor.

    Si alguna llamada de la fase se rechazó por presupuesto, lo que dependía de
    ella no se hizo: la fase queda `parcial_continuable` y sus fragmentos se
    reintentan con presupuesto nuevo, aunque el motor haya cerrado el lote como
    completo (el contrato 1.1.0 no le dice al motor que el rechazo es reintentable
    si lo captura como un error genérico). Nunca `completo` ni definitivo.
    """
    if batch is None:
        return {"estado_trabajo": "no_iniciada", "motivo": "presupuesto_agotado", "reintentar": list(chunk_ids),
                "defectos_del_motor": []}
    if rechazadas_por_presupuesto:
        defectos = []
        if batch.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos):
            defectos.append(f"el motor declara «{batch.outcome.value}» con {rechazadas_por_presupuesto} llamada(s) "
                            "rechazada(s) por presupuesto")
        no_reint = sorted({i.code for i in batch.issues if not i.retryable and i.code.endswith("error_proveedor")})
        if no_reint:
            defectos.append("incidencias no reintentables por un rechazo de presupuesto: " + ", ".join(no_reint))
        return {"estado_trabajo": "parcial_continuable", "motivo": "presupuesto_agotado",
                "rechazadas_por_presupuesto": rechazadas_por_presupuesto, "reintentar": list(chunk_ids),
                "defectos_del_motor": defectos}
    pend = list(batch.chunk_ids_pending) + list(batch.chunk_ids_failed)
    if batch.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos) and not pend:
        return {"estado_trabajo": "completo", "reintentar": [], "defectos_del_motor": []}
    return {"estado_trabajo": "parcial" if batch.chunk_ids_processed else "fallido", "reintentar": pend,
            "defectos_del_motor": []}


def fragmentos_para_validar(batch: KnowledgeBatch, chunks: Sequence[SourceChunk],
                            contexto_previo: Mapping[str, SourceChunk] | None = None) -> dict[str, SourceChunk]:
    """Fragmentos que se pasan a `validar_lote` (1.2.0): los del lote y, de `contexto_previo`, los que el
    lote usa sin procesarlos (`prior_context.previous_chunk_ids` de sus fragmentos y `referenced_chunk_ids`).
    Un documento partido en varios lotes, o una reanudación que solo reprocesa lo pendiente, tienen su
    contexto en lotes anteriores: hay que pasarlo. Lo que no esté en `contexto_previo` no se inventa:
    `validar_lote` lo señala (AISLAMIENTO_AMBITO o REFERENCIA_ROTA)."""
    propios = {c.chunk_id: c for c in chunks}
    usados = set(batch.referenced_chunk_ids)
    for c in chunks:
        if c.prior_context is not None:
            usados.update(c.prior_context.previous_chunk_ids)
    previos = contexto_previo or {}
    return {**{i: previos[i] for i in sorted(usados - set(propios)) if i in previos}, **propios}


def _resumen_pendientes(resultados: list[dict[str, Any]]) -> dict[str, Any]:
    """Recuento visible de los pendientes del escritor de todas las fases (por código y por elemento)."""
    todos = [x for r in resultados for x in r.get("pendientes_escritor", [])]
    return {"total": len(todos), "por_codigo": dict(Counter(x["code"] for x in todos)),
            "elementos": sorted({x["elemento"] for x in todos})}


def ejecutar(motor: KnowledgeEngine, chunks: Sequence[SourceChunk], contexto: EngineContext,
             analisis_precalculado: Any = None,
             contexto_previo: Mapping[str, SourceChunk] | None = None) -> ResultadoComprobacion:
    bovedas = {c.vault_id for c in chunks}
    if bovedas != {contexto.vault_id}:
        raise AislamientoBoveda(f"fragmentos de bóvedas {sorted(bovedas)} para el contexto {contexto.vault_id}")
    t0 = time.monotonic()
    batch = (motor.process(list(chunks), contexto) if analisis_precalculado is None
             else motor.process(list(chunks), contexto, analisis_precalculado=analisis_precalculado))
    dur = time.monotonic() - t0
    if not isinstance(batch, KnowledgeBatch):
        batch = KnowledgeBatch.model_validate(batch)
    vistos = fragmentos_para_validar(batch, chunks, contexto_previo)
    viol = validar_lote(batch, vistos)
    return ResultadoComprobacion(batch, viol, comprobar_contabilidad(batch, chunks), dur,
                                 pendientes_del_escritor(batch, vistos))


# ------------------------------------------------------------- observación
def rss_mib() -> dict[str, float]:
    actual = None
    try:
        for linea in Path("/proc/self/status").read_text().splitlines():
            if linea.startswith("VmRSS:"):
                actual = int(linea.split()[1]) / 1024
    except OSError:
        pass
    return {"rss_mib": round(actual, 1) if actual else None,
            "pico_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)}


def _plano(v: Any, prof: int = 0) -> Any:
    """Serialización acotada de objetos internos del motor (dataclasses, enums, tuplas)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if prof > 3:
        return repr(v)[:200]
    if isinstance(v, dict):
        return {str(k): _plano(x, prof + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_plano(x, prof + 1) for x in (sorted(v, key=repr) if isinstance(v, (set, frozenset)) else v)]
    if hasattr(v, "value") and type(v).__module__ != "builtins" and not dataclasses.is_dataclass(v):
        return getattr(v, "value")
    if dataclasses.is_dataclass(v):
        return {f.name: _plano(getattr(v, f.name), prof + 1) for f in dataclasses.fields(v)}
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    return repr(v)[:200]


def _extraccion(e: Any) -> dict[str, Any]:
    ci = getattr(e, "char_interval", None)
    return {"clase": getattr(e, "extraction_class", None), "texto": getattr(e, "extraction_text", None),
            "atributos": _plano(getattr(e, "attributes", None)),
            "intervalo": [ci.start_pos, ci.end_pos] if ci is not None else None,
            "alineacion": _plano(getattr(e, "alignment_status", None))}


class Observador:
    """Envuelve las etapas del motor y la búsqueda para registrar entradas, salidas, tiempos y RSS."""

    def __init__(self) -> None:
        self.etapas: dict[str, list[dict[str, Any]]] = {}
        self.notas: list[str] = []
        self.textos: dict[str, str] = {}        # texto del fragmento -> chunk_id
        self.fase = 0
        self.traza: Traza | None = None
        self._restaurar: list[tuple[Any, str, Any]] = []

    def anotar(self, etapa: str, datos: dict[str, Any]) -> None:
        datos = {"fase": self.fase, **datos, **rss_mib()}
        self.etapas.setdefault(etapa, []).append(datos)

    def instrumentar(self, motor: Any) -> None:
        an = getattr(motor, "analizador", None)
        if an is not None:
            motor.analizador = _AnalizadorObservado(an, self)
        else:
            self.notas.append("etapa Stanza no observable: el motor no expone `analizador`")
        mod = sys.modules.get(type(motor).__module__)
        for nombre, envolver in (("ejecutar_pasada", self._pasada), ("decidir", self._decidir),
                                 ("verificar", self._verificar)):
            f = getattr(mod, nombre, None) if mod else None
            if callable(f):
                setattr(mod, nombre, envolver(f))
                self._restaurar.append((mod, nombre, f))
            else:
                self.notas.append(f"etapa no observable: el motor no usa `{nombre}`")

    def restaurar(self) -> None:
        for mod, nombre, f in reversed(self._restaurar):
            setattr(mod, nombre, f)
        self._restaurar.clear()

    def _n_llamadas(self) -> int:
        return len(self.traza.llamadas) if self.traza is not None else 0

    def _pasada(self, f: Callable) -> Callable:
        def envuelta(etapa, texto, puente, **kw):
            t0, n0 = time.monotonic(), self._n_llamadas()
            with con_tarea(f"pasada_{etapa}"):
                r = f(etapa, texto, puente, **kw)
            ctx_c = len(kw.get("contexto") or "")
            llamadas = self.traza.llamadas[n0:] if self.traza is not None else []
            self.anotar("langextract", {
                "pasada": etapa, "chunk_id": self.textos.get(texto), "caracteres": len(texto),
                "contexto_caracteres": ctx_c, "segundos": round(time.monotonic() - t0, 3),
                "llamadas_ia": [x.n for x in llamadas],
                # Entrada fija = lo que no es el texto ni el contexto (instrucciones y ejemplos de LangExtract).
                "entrada_fija_caracteres": [max(0, x.entrada_caracteres - len(texto) - ctx_c) for x in llamadas],
                "ok": getattr(r, "ok", None), "fallo": _plano(getattr(r, "fallo", None)),
                "detalle": getattr(r, "detalle", None), "llamadas": getattr(r, "llamadas", None),
                "extracciones": [_extraccion(e) for e in getattr(r, "extracciones", [])]})
            return r
        return envuelta

    def _verificar(self, f: Callable) -> Callable:
        def envuelta(*a, **kw):
            with con_tarea("verificacion_identidad" if kw.get("identidad") else "verificacion_soporte"):
                return f(*a, **kw)
        return envuelta

    def _decidir(self, f: Callable) -> Callable:
        def envuelta(*a, **kw):
            t0 = time.monotonic()
            res = f(*a, **kw)
            ver_pub = a[3] if len(a) > 3 else kw.get("veredictos_pub")
            ver_lote = a[4] if len(a) > 4 else kw.get("veredictos_lote")
            filas = []
            for clave, r in (res or {}).items():
                g = getattr(r, "grupo", None)
                filas.append({"grupo": clave, "nombre": getattr(g, "nombre", None),
                              "menciones": [[m.texto, m.chunk_id, m.inicio, m.fin] for m in getattr(g, "menciones", [])],
                              **{k: _plano(getattr(r, k, None)) for k in
                                 ("publicada", "candidatas", "ambigua", "pendiente", "union_con", "motivo")}})
            self.anotar("identidad", {"segundos": round(time.monotonic() - t0, 3), "resoluciones": filas,
                                      "veredictos_publicadas": _plano({"|".join(k): v for k, v in (ver_pub or {}).items()}),
                                      "veredictos_lote": _plano({"|".join(k): v for k, v in (ver_lote or {}).items()})})
            return res
        return envuelta


class _AnalizadorObservado:
    """Mide la etapa Stanza: carga de Pipelines (delta de `carga_segundos` del analizador) y análisis, por separado.

    Expone `analizar_ventana` solo si el analizador real la tiene: el motor elige
    su camino con `hasattr` y la observación no debe cambiarlo.
    """

    def __init__(self, interno: Any, obs: Observador) -> None:
        self._interno, self._obs = interno, obs
        if hasattr(interno, "analizar_ventana"):
            self.analizar_ventana = self._analizar_ventana

    def __getattr__(self, nombre: str) -> Any:
        return getattr(self._interno, nombre)

    def _carga_total(self) -> float:
        c = getattr(self._interno, "carga_segundos", None)
        return float(sum(c.values())) if isinstance(c, dict) else 0.0

    def _medir(self, llamada: Callable[[], Any], ids: list[str]) -> tuple[Any, float, float]:
        c0, t0 = self._carga_total(), time.monotonic()
        try:
            r = llamada()
        except Exception as exc:
            self._obs.anotar("stanza", {"chunk_ids": ids, "error": type(exc).__name__,
                                        "segundos": round(time.monotonic() - t0, 3),
                                        "carga_s": round(self._carga_total() - c0, 3)})
            raise
        total = time.monotonic() - t0
        carga = max(0.0, self._carga_total() - c0)
        return r, total, carga

    def _analizar_ventana(self, chunks):
        ids = [c.chunk_id for c in chunks]
        res, total, carga = self._medir(lambda: self._interno.analizar_ventana(chunks), ids)
        self._obs.anotar("stanza_ventana", {"chunk_ids": ids, "caracteres": sum(len(c.text) for c in chunks),
                                            "segundos": round(total, 3), "carga_s": round(carga, 3),
                                            "analisis_s": round(max(0.0, total - carga), 3)})
        for cid, r in (res or {}).items():
            self._registrar(cid, r)
        return res

    def analizar(self, chunk: SourceChunk):
        r, total, carga = self._medir(lambda: self._interno.analizar(chunk), [chunk.chunk_id])
        self._obs.anotar("stanza_ventana", {"chunk_ids": [chunk.chunk_id], "caracteres": len(chunk.text),
                                            "segundos": round(total, 3), "carga_s": round(carga, 3),
                                            "analisis_s": round(max(0.0, total - carga), 3)})
        self._registrar(chunk.chunk_id, r)
        return r

    def _registrar(self, chunk_id: str, r: Any) -> None:
        menciones = getattr(r, "menciones", [])
        self._obs.anotar("stanza", {
            "chunk_id": chunk_id, "segundos_fragmento": getattr(r, "segundos", None),
            "carga_s": _plano(getattr(self._interno, "carga_segundos", None)),
            "sin_correferencia": _plano(getattr(self._interno, "sin_coref", None)),
            "palabras": getattr(r, "palabras", None), "degradaciones": _plano(getattr(r, "degradaciones", None)),
            "omitidas_no_entidad": getattr(r, "omitidas_no_entidad", None),
            "menciones": [{"texto": m.texto, "inicio": m.inicio, "fin": m.fin, "origen": _plano(m.origen),
                           "ner": m.tipo_ner, "cadena": m.cadena, "pronominal": m.pronominal} for m in menciones],
            "cadenas": [{"clave": c.clave, "representativo": c.representativo, "menciones": _plano(c.menciones),
                         "ceros": len(getattr(c, "ceros", []) or [])} for c in getattr(r, "cadenas", [])]})


class _BusquedaObservada:
    """`CandidateLookup` que registra cada consulta (perfil, vías, puntuaciones) y delega en B."""

    def __init__(self, interna: BusquedaCandidatos, obs: Observador) -> None:
        self._interna, self._obs = interna, obs

    def find(self, vault_id, names, limit=10, *, alcance=None):
        t0 = time.monotonic()
        out = self._interna.find(vault_id, names, limit, alcance=alcance)
        self._obs.anotar("candidatos", {"consulta": "find", "nombres": list(names), "alcance": _plano(alcance),
                                        "segundos": round(time.monotonic() - t0, 3),
                                        "resultados": [[c.entity_id, c.preferred_label, _plano(c.retrieved_by), c.similarity]
                                                       for c in out]})
        return out

    def get(self, vault_id, entity_ids, *, alcance=None):
        return self._interna.get(vault_id, entity_ids, alcance=alcance)

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        t0 = time.monotonic()
        aciertos = self._interna.find_contextual_detallado(vault_id, profile, limit, alcance=alcance)
        self._obs.anotar("candidatos", {
            "consulta": "find_contextual", "perfil": _plano(profile), "alcance": _plano(alcance),
            "segundos": round(time.monotonic() - t0, 3),
            "resultados": [{"entity_id": a.candidato.entity_id, "nombre": a.candidato.preferred_label, "via": a.via,
                            "puntuacion": a.puntuacion, "evidencias": len(a.candidato.evidences),
                            "filtrado_por_privacidad": a.filtrado} for a in aciertos]})
        return [a.candidato for a in aciertos]


# ---------------------------------------------------------------- informe
def embudo(batch: KnowledgeBatch, obs: Observador, fase: int) -> dict[str, Any]:
    """Pérdidas entre etapas de una fase (lo que entra en cada etapa y lo que llega al lote)."""
    st = [e for e in obs.etapas.get("stanza", []) if e["fase"] == fase and "menciones" in e]
    le = [e for e in obs.etapas.get("langextract", []) if e["fase"] == fase]
    pub = lambda xs: sum(1 for x in xs if es_publicable(x.decision))  # noqa: E731
    estados = Counter(c.decision.status.value for c in batch.claims)
    return {
        "fragmentos": {"recibidos": batch.metrics.chunks_received, "procesados": batch.metrics.chunks_processed,
                       "pendientes": batch.metrics.chunks_pending, "fallidos": batch.metrics.chunks_failed},
        "stanza": {"menciones": sum(len(e["menciones"]) for e in st),
                   "no_pronominales": sum(1 for e in st for m in e["menciones"] if not m["pronominal"]),
                   "cadenas": sum(len(e["cadenas"]) for e in st)},
        "langextract_E": {"ok": sum(1 for e in le if e["pasada"] == "E" and e["ok"]),
                          "fallidas": sum(1 for e in le if e["pasada"] == "E" and not e["ok"]),
                          "extracciones": sum(len(e["extracciones"]) for e in le if e["pasada"] == "E")},
        "langextract_R": {"ok": sum(1 for e in le if e["pasada"] == "R" and e["ok"]),
                          "fallidas": sum(1 for e in le if e["pasada"] == "R" and not e["ok"]),
                          "extracciones": sum(len(e["extracciones"]) for e in le if e["pasada"] == "R")},
        "lote": {"menciones": len(batch.mentions), "entidades": sum(1 for e in batch.entities if not e.is_event),
                 "eventos": len(batch.events), "afirmaciones": len(batch.claims), "evidencias": len(batch.evidences),
                 "operaciones_identidad": len(batch.identity_operations), "contradicciones": len(batch.contradictions)},
        "validado": {"entidades_publicables": pub([e for e in batch.entities if not e.is_event]),
                     "eventos_publicables": pub(batch.events), "afirmaciones_publicables": pub(batch.claims),
                     "afirmaciones_por_estado": dict(estados)},
        "descartes_del_motor": dict(batch.metrics.discarded_by_reason),
        "incidencias": [{"codigo": i.code, "severidad": i.severity.value, "chunk_id": i.chunk_id, "reintentable": i.retryable, "mensaje": i.message_es}
                        for i in batch.issues],
    }


def nivel_mas_permisivo(niveles: list) -> NivelVisibilidad | None:
    """El nivel de sus evidencias que no es más restrictivo que ninguna otra; si no lo hay (niveles
    incomparables), sin evidencias o alguna sin clasificar: None (pendiente_clasificacion)."""
    if not niveles or any(n is None for n in niveles):
        return None
    for n in niveles:
        if all(comparar_restriccion(n, m) in ("menor", "igual") for m in niveles):
            return n
    return None


def contexto_de_ambito(chunks: list) -> tuple[Any, NivelVisibilidad | None]:
    """Ámbito y nivel del lote para `EngineContext` (1.2.0): el ámbito común de los fragmentos y su
    clasificación combinada (lo más restrictivo; sin clasificar = pendiente)."""
    ambitos = {c.ambito.ambito_id for c in chunks if c.ambito is not None}
    if len(ambitos) > 1:
        raise ConfiguracionInvalida("AISLAMIENTO_AMBITO: un lote no mezcla ámbitos")
    # La cadena del lote es la de TODOS sus fragmentos (validar_lote 1.2.0): mismo ámbito con otra
    # cadena o nivel, o fragmentos con y sin ámbito, no se juntan en un lote.
    refs = {(c.ambito.ambito_id, c.ambito.nivel, tuple(c.ambito.cadena)) if c.ambito is not None else None
            for c in chunks}
    if len(refs) > 1:
        raise ConfiguracionInvalida("AISLAMIENTO_AMBITO: los fragmentos del lote no comparten la misma cadena de ámbitos")
    ambito = next((c.ambito for c in chunks if c.ambito is not None), None)
    nivel = combinar_restrictivo(*[c.visibilidad_documental for c in chunks]) if chunks else None
    return ambito, nivel


def candidatos_de_lote(batch: KnowledgeBatch, chunks: dict[str, SourceChunk],
                       solo_publicables: bool) -> tuple[list[EntityCandidate], dict[str, PrivacyClass]]:
    """Entidades del lote como candidatas de la búsqueda para la fase siguiente (sin escritor ni Neo4j)."""
    evs = {e.evidence_id: e for e in batch.evidences}
    priv: dict[str, PrivacyClass] = {}
    out = []
    for e in batch.entities:
        if e.is_event or (solo_publicables and not es_publicable(e.decision)):
            continue
        ids = list(dict.fromkeys(e.evidence_ids + [x for a in e.aliases for x in a.evidence_ids]))
        propias = [evs[i] for i in ids if i in evs][:20]
        for ev in propias:
            priv[ev.evidence_id] = chunks[ev.chunk_id].privacy if ev.chunk_id in chunks else PrivacyClass.reservado
        priv[e.entity_id] = mas_restrictiva(*[priv[ev.evidence_id] for ev in propias]) if propias else PrivacyClass.reservado
        niveles = [chunks[ev.chunk_id].visibilidad_documental if ev.chunk_id in chunks else None for ev in propias]
        ambito = batch.ambito.ambito_id if batch.ambito else ambito_raiz(batch.vault_id)
        out.append(EntityCandidate(entity_id=e.entity_id, preferred_label=e.preferred_label, entity_type=e.entity_type,
                                   aliases=e.aliases, evidences=propias, human_confirmed=False,
                                   ambito_id=ambito, nivel_visibilidad=nivel_mas_permisivo(niveles),
                                   privacy=priv[e.entity_id]))
    return out, priv


def _version(paquete: str) -> str:
    try:
        return metadata.version(paquete)
    except metadata.PackageNotFoundError:
        return "no_instalada"


def _commit(ruta: Path | None) -> str | None:
    if ruta is None:
        return None
    try:
        r = subprocess.run(["git", "-C", str(ruta), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        return (r.stdout.strip() or None) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _memoria_proceso() -> dict:
    """Pico de memoria residente del proceso (getrusage) y RSS actual: registro de memoria por fase."""
    import resource
    return {"rss_pico_proceso_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
            "rss_actual": rss_mib()}


class _TiempoEmbeddings:
    """Mide las llamadas al modelo de embeddings sin cambiar su resultado (la primera incluye la carga)."""

    def __init__(self, emb: Any) -> None:
        self.llamadas, self.textos, self.segundos, self.primera_s = 0, 0, 0.0, None
        original = emb.embed

        def embed(texts, privacy):
            t = time.monotonic()
            try:
                return original(texts, privacy)
            finally:
                d = time.monotonic() - t
                self.llamadas += 1
                self.textos += len(texts)
                self.segundos += d
                if self.primera_s is None:
                    self.primera_s = d
        emb.embed = embed

    def informe(self) -> dict:
        return {"llamadas": self.llamadas, "textos": self.textos, "segundos": round(self.segundos, 3),
                "primera_llamada_con_carga_s": None if self.primera_s is None else round(self.primera_s, 3)}


def _escribir(ruta: Path, datos: Any) -> None:
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _jsonl(ruta: Path, filas: list[dict[str, Any]]) -> None:
    with ruta.open("w", encoding="utf-8") as f:
        for x in filas:
            f.write(json.dumps(x, ensure_ascii=False, default=str) + "\n")


def entrada_fija(obs: Observador, traza: Traza) -> dict[str, Any]:
    """Tokens de entrada fijos estimados por tarea: lo que se paga en cada llamada sea cual sea el texto.

    Pasadas E/R: entrada − texto − contexto (instrucciones y ejemplos de
    LangExtract). Verificación: el mensaje de sistema (el esquema va como
    gramática de salida, no como texto de entrada). Tokens = caracteres/3 y, si
    hubo respuesta, también en proporción a los tokens reales de la llamada.
    """
    por_n = {x.n: x for x in traza.llamadas}
    filas: dict[str, list[tuple[int, Any]]] = {}
    for e in obs.etapas.get("langextract", []):
        for n, fijo in zip(e.get("llamadas_ia", []), e.get("entrada_fija_caracteres", [])):
            filas.setdefault(f"pasada_{e['pasada']}", []).append((fijo, por_n.get(n)))
    for x in traza.llamadas:
        if x.tarea.startswith("verificacion") or x.tarea == "verificacion":
            filas.setdefault(x.tarea, []).append((x.sistema_caracteres, x))
    out: dict[str, Any] = {}
    for tarea, xs in filas.items():
        fijos = [f for f, _ in xs]
        prop = [x.tokens_entrada * f / x.entrada_caracteres for f, x in xs
                if x is not None and x.tokens_entrada and x.entrada_caracteres]
        out[tarea] = {"llamadas": len(xs), "caracteres_fijos_medios": round(sum(fijos) / len(fijos)),
                      "tokens_fijos_estimados": round(sum(fijos) / len(fijos) / CARACTERES_POR_TOKEN),
                      "tokens_fijos_por_proporcion_real": round(sum(prop) / len(prop)) if prop else None}
    return out


# --------------------------------------------------------------------- CLI
def _argumentos(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Comprobación conjunta B5 (sin escritor ni Neo4j)")
    ap.add_argument("--boveda", required=True)
    ap.add_argument("--documento", action="append", required=True, metavar="RUTA_RELATIVA=FICHERO",
                    help="documento de la bóveda; el orden es el de procesamiento")
    ap.add_argument("--idioma", default="und")
    ap.add_argument("--privacidad", default="privado", choices=[p.value for p in PrivacyClass])
    ap.add_argument("--visibilidad-documental", default=None, choices=[n.value for n in NivelVisibilidad],
                    help="clasificación del conocimiento de los documentos (1.2.0); sin ella, pendiente_clasificacion")
    ap.add_argument("--resultados", required=True, type=Path)
    ap.add_argument("--fichero-pid", type=Path, default=None, help="dónde dejar el PID de este proceso")
    ap.add_argument("--carga-unica", action="store_true",
                    help="no provocar ninguna carga del modelo: sin él residente, o ante un corte, parada final")
    ap.add_argument("--simulado", action="store_true", help="sin Qwen: proveedor simulado local, nada aceptado")
    ap.add_argument("--presupuesto-s", type=float, default=None, help="tope de inferencia real (obligatorio sin --simulado)")
    ap.add_argument("--carga-max-s", type=float, default=300.0)
    ap.add_argument("--prellenado-tok-s", type=float, default=12.0,
                    help="velocidad de prellenado supuesta para rechazar antes de enviar (medida en real-01: ≈28)")
    ap.add_argument("--modelo", default="qwen2.5:7b")
    ap.add_argument("--keep-alive", default=None, help=f"por defecto S9K_KEEP_ALIVE o {KEEP_ALIVE}")
    ap.add_argument("--timeout-s", type=float, default=900.0)
    ap.add_argument("--max-caracteres", type=int, default=2000)
    ap.add_argument("--max-salida-tokens", type=int, default=2048)
    ap.add_argument("--plazo-s", type=float, default=7200.0)
    ap.add_argument("--un-lote", action="store_true", help="todos los documentos en una sola llamada al motor")
    ap.add_argument("--registrar", choices=["publicables", "todas"], default="publicables",
                    help="qué entidades de una fase pasan a candidatas de la siguiente")
    ap.add_argument("--motor", default=MOTOR_POR_DEFECTO)
    ap.add_argument("--hilos", type=int, default=None)
    ap.add_argument("--guardar-salidas", action="store_true", help="guarda la salida cruda del modelo por llamada")
    ap.add_argument("--ocr-idiomas", default=None, help="idiomas de Tesseract (p. ej. spa, spa+eng); por defecto, --idioma")
    ap.add_argument("--ocr-procesos", type=int, default=2, help="páginas OCR en paralelo (1-4)")
    ap.add_argument("--ocr-reanudacion", type=Path, default=None, help="directorio de reanudación del OCR por página")
    ap.add_argument("--fase", choices=("completa", "analisis", "llm"), default="completa",
                    help="analisis: lectura, OCR y Stanza por grupos, guardado en --almacen, sin modelo generativo; "
                         "llm: pasadas generativas con el análisis guardado, sin cargar Stanza")
    ap.add_argument("--almacen", type=Path, default=None,
                    help="almacén operativo del trabajo (intermedios temporales, fuera del repo; no es copia de seguridad)")
    ap.add_argument("--retener-intermedios-s", type=float, default=0.0,
                    help="al terminar bien la fase llm: 0 borra los intermedios ya; N los marca para borrar a los N s; "
                         "negativo los conserva")
    ap.add_argument("--liberar-llm", action="store_true",
                    help="al terminar la fase llm, liberar el modelo si lo cargó este trabajo y nadie lo usó después")
    ap.add_argument("--reanudacion", type=Path, default=None,
                    help="punto de control (fuera del repo): respuestas terminadas y diario de llamadas; "
                         "repetir la misma orden continúa sin repetir llamadas ya hechas")
    ap.add_argument("--presupuesto-libro", type=Path, default=None,
                    help="libro del presupuesto compartido entre ejecuciones (su tope manda y no se reinicia)")
    ap.add_argument("--sin-ocr", action="store_true", help="no leer con OCR: las páginas que lo necesitan quedan pendientes")
    return ap.parse_args(argv)


def _preparar_resultados(ruta: Path) -> Path:
    r = ruta.resolve()
    if r == RAIZ_REPO or RAIZ_REPO in r.parents:
        raise ConfiguracionInvalida("el directorio de resultados debe estar fuera del repositorio")
    if r.exists() and any(r.iterdir()):
        raise ConfiguracionInvalida("el directorio de resultados ya tiene contenido: usa uno nuevo")
    r.mkdir(parents=True, exist_ok=True)
    os.chmod(r, 0o700)
    return r


def keep_alive_y_guarda(pedido: str) -> tuple[str, str]:
    """(keep_alive efectivo, decisión) antes de la primera inferencia, con la guarda de `vigilancia`.

    - Sin guarda configurada: no hay señal de margen; el `keep_alive` se recorta a `KEEP_ALIVE_SIN_GUARDA`.
    - Guarda en rojo, sin respuesta a tiempo o no ejecutable: `RecursosInsuficientes` (no se empieza).
    - Guarda en verde: el `keep_alive` pedido; la respuesta vale para las consultas inmediatas.
    """
    orden = os.environ.get(vigilancia_mod.VARIABLE_GUARDA)
    r = vigilancia_mod.consultar_guarda(orden)
    if not r["configurada"]:
        corto = fases_mod.segundos_keep_alive(KEEP_ALIVE_SIN_GUARDA) < fases_mod.segundos_keep_alive(pedido)
        return (KEEP_ALIVE_SIN_GUARDA if corto else pedido), "sin_guarda"
    if not r["permitido"]:
        raise RecursosInsuficientes(f"la guarda de recursos no admite empezar ({r['motivo']}); no se ha escrito nada")
    vigilancia_mod.recordar_guarda(orden, r)
    return pedido, "guarda_en_verde"


#: La comprobación B5 se declara como la evaluación B02.4 (sin valor por defecto en quien construye).
EVALUACION = "B02.4"


def _proveedores(a: argparse.Namespace, traza: Traza, presupuesto: Presupuesto | None,
                 respuestas: RespuestasPersistentes | None = None):
    params = {"num_ctx": NUM_CTX, "keep_alive": a.keep_alive, "timeout_s": a.timeout_s, "seed": 0}
    configs = [ProviderConfig(provider_id="simulado" if a.simulado else "ollama-ia", kind="ollama", local=True,
                              capabilities=["generacion", "verificacion"],
                              model="simulado" if a.simulado else a.modelo, params=params)]
    e5 = os.environ.get("S9K_E5_DIR")
    emb = None
    if e5:
        configs.append(ProviderConfig(provider_id="st-local", kind="local_en_proceso", local=True,
                                      capabilities=["embeddings"], model="intfloat/multilingual-e5-small"))
        emb = ConfigEmbeddings(ruta_local=e5, revision=os.environ.get("S9K_E5_REVISION"), licencia="MIT", hilos=a.hilos)
    endpoints: dict[str, str] = {}
    fabricas = {}
    if a.simulado:
        fabricas["simulado"] = lambda c, cap: GenerativoSimulado(c, cap)
    else:
        url = os.environ.get("S9K_OLLAMA_URL")
        if not url:
            raise ConfiguracionInvalida("modo real sin S9K_OLLAMA_URL (la dirección no se versiona ni va en argumentos)")
        endpoints["ollama-ia"] = url
    # La comprobación B5 es una evaluación local: solo proveedores locales (orden del propietario, 20-12).
    return construir_proveedores(configs, endpoints=endpoints, embeddings=emb, traza=traza, presupuesto=presupuesto,
                                 fabricas=fabricas, politica=PoliticaSalida(modo_evaluacion=True, evaluacion=EVALUACION),
                                 respuestas=respuestas), configs


def _diagnostico_motor(motor: Any) -> Any:
    """Lo que el motor de A informa de sí mismo (llamadas y respuestas reutilizadas por etapa…)."""
    d = getattr(motor, "diagnostico", None)
    try:
        return json.loads(json.dumps(d() if callable(d) else d, default=str)) if d is not None else None
    except Exception:  # noqa: BLE001 - diagnóstico opcional; nunca rompe la comprobación
        return None


def _config_linguistica(motor: Any) -> tuple[int, bool]:
    """Ventana y correferencia del motor: forman parte de la clave del análisis guardado."""
    cfg = getattr(motor, "config", None)
    return int(getattr(cfg, "max_caracteres_ventana", 0) or 0), bool(getattr(cfg, "correferencia", True))


def _fase_analisis(a: argparse.Namespace, salida: Path, grupos: list[list[SourceChunk]], ventana: int | None,
                   t_inicio: float) -> int:
    """Fase 1: análisis de Stanza por grupos, guardado en el almacén; reanuda los grupos ya analizados."""
    opciones: dict[str, Any] = {"hilos": a.hilos} if a.hilos else {}
    if ventana:
        opciones["max_caracteres_ventana"] = ventana
    motor = cargar_motor(a.motor, **opciones)     # guarda, reserva y parada: recursos.carga_pesada
    if not hasattr(motor, "analizar"):
        raise MotorNoDisponible(f"{a.motor} no ofrece analizar(): no hay fase 1 separada")
    almacen = fases_mod.Almacen(a.almacen)
    vent, coref = _config_linguistica(motor)
    filas, codigo = [], 0
    for n, chunks in enumerate(grupos, start=1):
        if not chunks:
            continue
        ruta = almacen.ruta(chunks, vent, coref)
        if ruta.exists():
            filas.append({"grupo": n, "fragmentos": len(chunks), "estado": "reutilizado", "fichero": ruta.name})
            continue
        t = time.monotonic()
        try:
            doc = motor.analizar(chunks)
        except Exception as exc:  # noqa: BLE001 - el grupo queda sin análisis: la fase 2 lo dejará pendiente
            filas.append({"grupo": n, "fragmentos": len(chunks), "estado": "fallido", "error": type(exc).__name__})
            codigo = 1
            continue
        almacen.guardar(chunks, vent, coref, doc)
        filas.append({"grupo": n, "fragmentos": len(chunks), "caracteres": sum(len(c.text) for c in chunks),
                      "analizados": len(doc.get("fragmentos", {})), "ventanas": len(doc.get("ventanas", [])),
                      "estado": "analizado", "segundos": round(time.monotonic() - t, 2), "rss": rss_mib(),
                      "fichero": ruta.name})
    rss_antes = rss_mib()
    if hasattr(motor, "liberar_modelos"):
        motor.liberar_modelos()
    resumen = {"fase": "analisis", "codigo_salida": codigo, "grupos": filas, "ventana": vent, "correferencia": coref,
               "rss_antes_de_liberar": rss_antes, "rss_tras_liberar_en_proceso": rss_mib(),
               "diagnostico_motor": _diagnostico_motor(motor), "total_s": round(time.monotonic() - t_inicio, 2),
               "tiempos_documentales": getattr(a, "tiempos_documentales", None), "memoria": _memoria_proceso()}
    _escribir(salida / "resumen.json", resumen)
    print(json.dumps({k: resumen[k] for k in ("fase", "codigo_salida", "grupos", "rss_tras_liberar_en_proceso")},
                     ensure_ascii=False))
    return codigo


def _main(argv: list[str] | None = None) -> int:
    a = _argumentos(argv)
    exigir_pdftotext()          # dependencia de instalación: sin pdftotext, error claro antes de empezar
    if a.fase != "completa" and a.almacen is None:
        raise ConfiguracionInvalida(f"--fase {a.fase} necesita --almacen")
    if a.fase == "analisis":
        a.simulado = True          # la fase 1 no usa el modelo generativo: ningún proveedor real
    if a.fichero_pid:
        a.fichero_pid.parent.mkdir(parents=True, exist_ok=True)
        a.fichero_pid.write_text(f"{os.getpid()}\n")
        _EN_CURSO["pid"] = a.fichero_pid
    if a.carga_unica:
        os.environ["S9K_CARGA_UNICA"] = "1"      # cada petición comprueba antes que el modelo ya está residente
    if a.fase == "llm":
        os.environ.pop("S9K_STANZA_DIR", None)   # la fase 2 no puede cargar Stanza aunque quisiera
        signal.signal(signal.SIGTERM, _pausar)   # SIGTERM = pausa ordenada (cierra la petición en curso)
    if not a.simulado and (a.presupuesto_s is None or a.presupuesto_s <= 0):
        raise ConfiguracionInvalida("modo real: --presupuesto-s es obligatorio y positivo")
    keep_alive_pedido = a.keep_alive or os.environ.get("S9K_KEEP_ALIVE") or KEEP_ALIVE
    fases_mod.segundos_keep_alive(keep_alive_pedido)          # formato válido o error antes de empezar
    a.keep_alive, decision_recursos = keep_alive_pedido, "no_aplica"
    if not a.simulado:          # antes de escribir nada: con la guarda en rojo no se empieza
        a.keep_alive, decision_recursos = keep_alive_y_guarda(keep_alive_pedido)
        print(json.dumps({"recursos_ia": decision_recursos, "keep_alive_efectivo": a.keep_alive}), flush=True)
    salida = _preparar_resultados(a.resultados)
    _EN_CURSO["salida"] = salida
    t_inicio = time.monotonic()
    # 1.2.0: el punto de control se separa por ámbito (aquí, la raíz de la bóveda) y por clasificación.
    contexto = [(ambito_raiz(a.boveda), a.visibilidad_documental or NivelVisibilidad.pendiente_clasificacion.value)]
    respuestas = RespuestasPersistentes(a.reanudacion / "respuestas", contexto) if a.reanudacion else None
    if a.reanudacion:
        a.reanudacion.mkdir(parents=True, exist_ok=True)
    traza = Traza(guardar_salidas=a.guardar_salidas,
                  diario=(a.reanudacion / f"diario-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.jsonl") if a.reanudacion else None)
    presupuesto = None if a.simulado else Presupuesto(tope_s=a.presupuesto_s, carga_max_s=a.carga_max_s,
                                                       tokens_por_s_entrada=a.prellenado_tok_s,
                                                       libro=a.presupuesto_libro)
    provs, configs = _proveedores(a, traza, presupuesto, respuestas)

    ventana_reserva = int(os.environ["S9K_VENTANA_MAX"]) if os.environ.get("S9K_VENTANA_MAX") else None
    if ventana_reserva and a.max_caracteres > ventana_reserva:
        a.max_caracteres = ventana_reserva     # ningún fragmento mayor que la ventana medida
    documentos = []
    for spec in a.documento:
        rel, sep, fichero = spec.partition("=")
        if not sep:
            raise ConfiguracionInvalida("--documento espera RUTA_RELATIVA=FICHERO")
        datos = Path(fichero).read_bytes()
        documentos.append((rel, datos, sha256_de(datos)))
    priv = PrivacyClass(a.privacidad)
    config_publica = {"modo": "simulado" if a.simulado else "real", "num_ctx": NUM_CTX, "keep_alive": keep_alive_pedido,
                      "modelo": configs[0].model, "max_caracteres": a.max_caracteres, "ventana_reserva": ventana_reserva,
                      "max_salida_tokens": a.max_salida_tokens,
                      "registrar": a.registrar, "un_lote": a.un_lote, "motor": a.motor, "idioma": a.idioma,
                      "privacidad": priv.value, "embeddings": "e5-local" if provs.embeddings is not None else None,
                      "ocr": None if a.sin_ocr else {"idiomas": a.ocr_idiomas or a.idioma}}
    snapshot = config_id(json.dumps(config_publica, sort_keys=True))
    run_id = derive_id("run", a.boveda, snapshot, *[h for _, _, h in documentos])
    job_id = derive_id("job", a.boveda, run_id)

    motor_ocr = None
    if not a.sin_ocr:
        from .ocr import ConfigOcr, MotorOcr, idiomas_tesseract

        motor_ocr = MotorOcr.si_disponible(ConfigOcr(idiomas=idiomas_tesseract(a.ocr_idiomas or a.idioma),
                                                     procesos=a.ocr_procesos, dir_reanudacion=a.ocr_reanudacion))
    chunks_por_doc: list[list[SourceChunk]] = []
    leidos = []
    a.tiempos_documentales = {"documentos": []}
    for rel, datos, h in documentos:
        t_doc = time.monotonic()
        doc = leer_fuente(datos, nombre=Path(rel).name, ocr=motor_ocr)
        leidos.append(doc)
        ocr_s = sum(float(f.get("segundos") or 0) for f in (getattr(doc, "informe_paginas", None) or {}).values())
        a.tiempos_documentales["documentos"].append({
            "ruta": rel, "procesamiento_documental_s": round(time.monotonic() - t_doc, 3), "ocr_s": round(ocr_s, 3),
            "ocr_reanudado": any((f or {}).get("reanudada") for f in (getattr(doc, "informe_paginas", None) or {}).values())})
        chunks_por_doc.append(fragmentar(doc, vault_id=a.boveda, vault_path=rel, source_hash=h, document_revision=1,
                                         run_id=run_id, job_id=job_id, config_snapshot_id=snapshot, language=a.idioma,
                                         privacy=priv, max_caracteres=a.max_caracteres,
                                         visibilidad_documental=NivelVisibilidad(a.visibilidad_documental)
                                         if a.visibilidad_documental else None))
    todos = [c for cs in chunks_por_doc for c in cs]
    td = a.tiempos_documentales
    td["procesamiento_documental_s"] = round(sum(d["procesamiento_documental_s"] for d in td["documentos"]), 3)
    td["ocr_s"] = round(sum(d["ocr_s"] for d in td["documentos"]), 3)
    por_id = {c.chunk_id: c for c in todos}
    _jsonl(salida / "01_fragmentos.jsonl", [c.model_dump(mode="json") for c in todos])
    if a.fase == "analisis":
        return _fase_analisis(a, salida, chunks_por_doc if not a.un_lote else [todos], ventana_reserva, t_inicio)
    almacen_llm = fases_mod.Almacen(a.almacen) if a.fase == "llm" else None
    llm_al_inicio = fases_mod.modelos_cargados_al_inicio(a) if a.fase == "llm" else None

    tiempo_emb = _TiempoEmbeddings(provs.embeddings) if provs.embeddings is not None else None
    obs = Observador()
    obs.traza = traza
    obs.textos = {c.text: c.chunk_id for c in todos}
    opciones = {"hilos": a.hilos} if a.hilos else {}
    if ventana_reserva:   # la reserva del coordinador fija la ventana lingüística (pico dentro de la reserva)
        opciones["max_caracteres_ventana"] = ventana_reserva
    motor = cargar_motor(a.motor, familia="llm" if a.fase == "llm" else "stanza", **opciones)
    obs.instrumentar(motor)
    lookup = BusquedaCandidatos(provs.embeddings, filtrar_privacidad=provs.externos_activos)
    fases = [todos] if a.un_lote else chunks_por_doc
    if almacen_llm is not None:
        sin = [n for n, chunks in enumerate(fases, start=1)
               if chunks and almacen_llm.analisis(chunks, *_config_linguistica(motor)) is None]
        if sin:
            obs.restaurar()
            raise AnalisisAusente(f"falta el análisis de la fase 1 en {len(sin)} de {len(fases)} grupos "
                                  f"({sin[:10]}); ejecute antes la fase de análisis con el mismo almacén. "
                                  "No se carga Stanza en la fase LLM.")
    resultados: list[dict[str, Any]] = []
    codigo = 0
    try:
        for n, chunks in enumerate(fases, start=1):
            obs.fase = n
            ids = [c.chunk_id for c in chunks]
            if presupuesto is not None and presupuesto.agotado:
                # Sin presupuesto no se empieza otra fase: sus fragmentos quedan para continuar.
                resultados.append({"fase": n, "documentos": sorted({c.source_ref.vault_path for c in chunks}),
                                   "outcome": None, **estado_de_fase(None, ids, 0)})
                continue
            n0 = len(traza.llamadas)
            ambito, nivel_lote = contexto_de_ambito(chunks)
            ctx = EngineContext(vault_id=a.boveda, run_id=run_id, job_id=derive_id("job", a.boveda, run_id, str(n)),
                                ambito=ambito, nivel_lote=nivel_lote,
                                config_snapshot_id=snapshot, deadline_seconds=a.plazo_s, providers=provs,
                                lookup=_BusquedaObservada(lookup, obs),
                                settings=EngineSettings(max_context_tokens=NUM_CTX, max_output_tokens=a.max_salida_tokens))
            pre = almacen_llm.analisis(chunks, *_config_linguistica(motor)) if almacen_llm else None
            res = ejecutar(motor, chunks, ctx, analisis_precalculado=pre, contexto_previo=por_id)
            (salida / f"lote_fase{n}.json").write_text(res.batch.model_dump_json(indent=2), encoding="utf-8")
            _escribir(salida / f"lote_fase{n}.pendientes_escritor.json",
                      {"batch_id": res.batch.batch_id, "pendientes": res.pendientes_json()})
            rech = sum(1 for x in traza.llamadas[n0:] if x.estado == RECHAZADA_POR_PRESUPUESTO)
            resultados.append({"fase": n, "documentos": sorted({c.source_ref.vault_path for c in chunks}),
                               "outcome": res.batch.outcome.value, **estado_de_fase(res.batch, ids, rech),
                               "segundos": round(res.segundos, 3),
                               "violaciones": [v.model_dump(mode="json") for v in res.violaciones],
                               "pendientes_escritor": res.pendientes_json(),
                               "contabilidad": res.contabilidad, "embudo": embudo(res.batch, obs, n)})
            if not res.valido:
                codigo = 1
            cands, priv_c = candidatos_de_lote(res.batch, por_id, a.registrar == "publicables")
            lookup.registrar(a.boveda, cands, priv_c)
            obs.anotar("registro_candidatos", {"registradas": len(cands), "politica": a.registrar})
    finally:
        obs.restaurar()
        for etapa, filas in obs.etapas.items():
            _jsonl(salida / f"etapa_{etapa}.jsonl", filas)
        traza.volcar(salida / "llamadas_ia.jsonl")

    agotado = presupuesto is not None and presupuesto.agotado
    if agotado and codigo == 0:
        codigo = SALIDA_PRESUPUESTO_AGOTADO
    ventanas = obs.etapas.get("stanza_ventana", [])
    tiempos = {
        "total_s": round(time.monotonic() - t_inicio, 3),
        "stanza_s": round(sum(e.get("segundos", 0) for e in ventanas), 3),
        "stanza_carga_s": round(sum(e.get("carga_s", 0) for e in ventanas), 3),
        "stanza_analisis_s": round(sum(e.get("analisis_s", 0) for e in ventanas), 3),
        "langextract_s": round(sum(e["segundos"] for e in obs.etapas.get("langextract", [])), 3),
        "candidatos_s": round(sum(e["segundos"] for e in obs.etapas.get("candidatos", [])), 3),
        "identidad_s": round(sum(e["segundos"] for e in obs.etapas.get("identidad", [])), 3),
        "por_funcion_ia": traza.resumen(),
        "por_tarea_ia": traza.resumen("tarea"),
        "embeddings": tiempo_emb.informe() if tiempo_emb else None,
        "documental": getattr(a, "tiempos_documentales", None),
    }
    recursos = []
    if provs.embeddings is not None:
        try:
            recursos.append(provs.embeddings.recurso().model_dump(mode="json"))
        except Exception as exc:  # el manifiesto no debe tumbar el informe
            recursos.append({"error": type(exc).__name__})
    src = os.environ.get("S9K_ENGINE_SRC")
    manifiesto = {
        "fecha": datetime.now(timezone.utc).isoformat(), "config": config_publica, "config_snapshot_id": snapshot,
        "run_id": run_id, "boveda": a.boveda,
        "documentos": [{"ruta_relativa": rel, "source_hash": h, "bytes": len(d),
                        "fragmentos": len(cs), "caracteres": sum(len(c.text) for c in cs),
                        "fragmentos_por_modalidad": dict(Counter(c.source_kind.value for c in cs)),
                        "ocr": doc.ocr, "paginas": doc.paginas, "paginas_sin_texto": doc.paginas_sin_texto,
                        "paginas_ocr_fallidas": doc.paginas_ocr_fallidas, "extractor": doc.extractor,
                        "chunking_version": cs[0].chunking_version if cs else None,
                        "tipos_de_pagina": dict(Counter(v.get("tipo") for v in doc.informe_paginas.values()))}
                       for (rel, d, h), cs, doc in zip(documentos, chunks_por_doc, leidos)],
        "ocr": motor_ocr.descripcion if motor_ocr is not None else ("desactivado" if a.sin_ocr else "no_instalado"),
        "motor": {"nombre": getattr(motor, "name", None), "version": getattr(motor, "version", None),
                  "commit": os.environ.get("S9K_ENGINE_COMMIT") or (_commit(Path(src)) if src else None),
                  "fabrica": a.motor, "opciones": opciones},
        "integracion": {"commit": _commit(RAIZ_REPO)},
        "bibliotecas": {p: _version(p) for p in ("stanza", "langextract", "sentence-transformers", "torch",
                                                 "transformers", "peft", "pydantic")},
        "recursos_modelo": recursos, "notas_proveedores": provs.notas, "notas_observacion": obs.notas,
    }
    estados = [r["estado_trabajo"] for r in resultados]
    estado_trabajo = ("completo" if all(e == "completo" for e in estados)
                      else "parcial_continuable" if any(e in ("parcial_continuable", "no_iniciada") for e in estados)
                      else "parcial")
    resumen = {"codigo_salida": codigo, "estado_trabajo": estado_trabajo,
               "recursos_ia": {"decision": decision_recursos, "keep_alive_pedido": keep_alive_pedido,
                               "keep_alive_efectivo": a.keep_alive},
               "reintentar": [c for r in resultados for c in r["reintentar"]],
               "presupuesto": presupuesto.estado() if presupuesto else None,
               "rss": rss_mib(), "tiempos": tiempos,
               "llamadas_por_funcion": {k: v["llamadas"] + v["rechazadas"] for k, v in tiempos["por_funcion_ia"].items()},
               "llamadas_por_tarea": {k: {"enviadas": v["llamadas"], "rechazadas": v["rechazadas"]}
                                      for k, v in tiempos["por_tarea_ia"].items()},
               "entrada_fija_estimada": entrada_fija(obs, traza), "fases": resultados,
               "pendientes_escritor": _resumen_pendientes(resultados),
               "punto_de_control": ({"reutilizadas": respuestas.aciertos, "guardadas": respuestas.guardadas,
                                     "repetidas": getattr(respuestas, "sobrescritas", 0)}
                                    if respuestas else None),
               "diagnostico_motor": _diagnostico_motor(motor), "memoria": _memoria_proceso()}
    _escribir(salida / "manifiesto.json", manifiesto)
    if a.fase == "llm":
        resumen["cierre_fase_llm"] = fases_mod.tras_fase_llm(a, estado_trabajo, traza, llm_al_inicio)
    _escribir(salida / "resumen.json", resumen)
    print(json.dumps({"codigo_salida": codigo, "estado_trabajo": estado_trabajo, "presupuesto": resumen["presupuesto"],
                      "pendientes_escritor": resumen["pendientes_escritor"]["total"],
                      "fases": [{k: r.get(k) for k in ("fase", "outcome", "estado_trabajo", "segundos", "contabilidad",
                                                       "defectos_del_motor")}
                                | {"validado": r["embudo"]["validado"] if "embudo" in r else None} for r in resultados],
                      "llamadas_por_tarea": resumen["llamadas_por_tarea"],
                      "tiempos_s": {k: v for k, v in tiempos.items() if not k.startswith("por_")}},
                     ensure_ascii=False, indent=2))
    return codigo


if __name__ == "__main__":
    try:
        codigo_final = _main()
    except (ParadaFinal, GuardaEnEspera) as exc:       # aquí no hay cola a la que volver: relanzar lo decide una persona
        _cerrar_en_parada(exc)
        _quitar_pid()
        print(f"parada_emergencia: {exc}; lo completado queda guardado", file=sys.stderr, flush=True)
        os._exit(SALIDA_PARADA)
    except PausaSolicitada as exc:
        _cerrar_en_pausa(exc)
        _quitar_pid()
        print(f"pausa: {exc}; lo completado queda guardado", file=sys.stderr, flush=True)
        os._exit(SALIDA_PAUSA)       # sin esperar a hilos con la petición en curso: se cierra la conexión
    except (ConfiguracionInvalida, MotorNoDisponible) as exc:
        _quitar_pid()
        print(f"{exc.codigo}: {exc}", file=sys.stderr)
        sys.exit(SALIDA_SIN_ANALISIS if isinstance(exc, AnalisisAusente) else 2)
    _quitar_pid()
    sys.exit(codigo_final)
