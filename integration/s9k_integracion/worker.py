"""Worker de ingesta: un handler único documento → fragmentos → motor → lote → escritor, sobre la cola.

Adaptado del worker de la V3 (`legacy/v3/data-engine/app/jobs/worker.py@v3-archivada`): bucle de reclamación,
latido en un hilo aparte y recuperación de huérfanos antes de cada reclamación. Lo nuevo:

- el motor (`KnowledgeEngine`) y el escritor (`KnowledgeWriter`) se inyectan; el motor se obtiene UNA vez por
  proceso con `fabrica_motor` (por defecto `comprobacion.cargar_motor`, que pasa por `recursos.carga_pesada`);
  la lectura (OCR incluido) también pasa por el punto único;
- progreso por fragmento: cada lote de `lote_fragmentos` fragmentos se publica y solo lo confirmado en el
  recibo entra en el checkpoint de la cola. Un reinicio en cualquier punto retoma lo no confirmado: nada se
  pierde, y lo que se publicó sin llegar a confirmarse se vuelve a publicar UNA vez, que el escritor absorbe
  por idempotencia (contrato: `claims_unchanged`);
- límites: plazo por trabajo (lo que no cabe queda pendiente y se encola su continuación), intentos y tamaño
  máximo del documento;
- parada de emergencia (`ParadaFinal`, también durante la lectura o el OCR): el trabajo queda `parcial`,
  reanudable y con `requiere_decision`, y la cola queda DETENIDA para todos los workers (persistente: tampoco
  tras relanzar el proceso) hasta una decisión humana; el worker termina (salida 7);
- páginas sin texto, con OCR fallido o ilegibles: una incidencia por página y el trabajo `parcial`
  (`fallido` si no se leyó nada); nunca `completo` ni `completo_sin_hechos`.
"""
from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.ejecucion import PLAZO_POR_TRABAJO_S, JobOperation, JobState, Stage
from s9k_contrato.ids import config_id, derive_id, sha256_de
from s9k_contrato.motor import EngineContext, EngineSettings

from .administracion_proveedores import NO_ES_EVALUACION
from .cola import Cola
from .errores import ConfiguracionInvalida, ParadaFinal
from .politica import EVALUACIONES

SALIDA_PARADA = 7
CHUNKING_VERSION = "b-fragmentacion-1"


def hash_fichero(ruta: Path) -> str:
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for bloque in iter(lambda: f.read(1 << 20), b""):
            h.update(bloque)
    return "sha256:" + h.hexdigest()


def ruta_segura(raiz: Path, directorio: str, ruta: str) -> Path:
    """La ruta del documento siempre dentro de la raíz montada (nunca se sigue `..` ni un enlace hacia fuera)."""
    base = Path(raiz).resolve()
    p = (base / directorio / ruta).resolve()
    if base not in p.parents:
        raise ValueError("ruta fuera de la raíz de bóvedas")
    return p


class _Latido(threading.Thread):
    def __init__(self, cola: Cola, job_id: str, worker_id: str, cada_s: float) -> None:
        super().__init__(daemon=True)
        self.cola, self.job_id, self.worker_id, self.cada_s = cola, job_id, worker_id, cada_s
        self.parar = threading.Event()
        self.perdido = False

    def run(self) -> None:
        while not self.parar.wait(self.cada_s):
            if not self.cola.latido(self.job_id, self.worker_id):
                self.perdido = True          # liberado o cancelado por otro: el trabajo ya no es nuestro
                return


@dataclass
class Worker:
    cola: Cola
    raiz: Path                                  # montaje de las bóvedas, solo lectura
    escritor: Any                               # KnowledgeWriter
    #: Para qué evaluación trabaja (B02.4, H1, H2) o `NO_ES_EVALUACION`: viene de su configuración, sin defecto.
    evaluacion: str = field(kw_only=True)
    fabrica_motor: Callable[[], Any] | None = None
    proveedores: Any = None
    #: `AdministracionProveedores`: si no se inyecta `proveedores`, el conjunto se construye con `evaluacion`.
    administracion: Any = None
    lookup: Any = None
    worker_id: str = "worker"
    plazo_s: float = PLAZO_POR_TRABAJO_S
    latido_s: float = 30.0
    huerfanos_s: float = 300.0
    lote_fragmentos: int = 1
    max_bytes: int = 512 * 1024 * 1024
    max_caracteres: int = 4000
    reloj: Callable[[], float] = time.monotonic
    _motor: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.evaluacion != NO_ES_EVALUACION and self.evaluacion not in EVALUACIONES:
            raise ConfiguracionInvalida("el worker debe decir para qué evaluación es (B02.4, H1, H2) o que no es ninguna")

    def conjunto(self) -> Any:
        if self.proveedores is None and self.administracion is not None:
            self.proveedores = self.administracion.construir(evaluacion=self.evaluacion)
        return self.proveedores

    def motor(self) -> Any:
        if self._motor is None:
            if self.fabrica_motor is None:
                from .comprobacion import cargar_motor      # carga pesada: recursos.carga_pesada
                self._motor = cargar_motor()
            else:
                self._motor = self.fabrica_motor()
        return self._motor

    # ------------------------------------------------------------------ bucle
    def una_vuelta(self) -> str | None:
        p = self.cola.parada()
        if p is not None:
            raise ParadaFinal(f"cola detenida, pendiente de decisión: {p['motivo']}")
        self.cola.liberar_huerfanos(self.huerfanos_s)
        t = self.cola.reclamar(self.worker_id)
        if t is None:
            return None
        latido = _Latido(self.cola, t["job_id"], self.worker_id, self.latido_s)
        latido.start()
        try:
            return self.procesar(t, latido).value
        finally:
            latido.parar.set()

    def ejecutar(self, max_vueltas: int | None = None, espera_s: float = 5.0) -> int:
        """Hasta agotar `max_vueltas` (o la cola, si `espera_s` es 0). Con una parada de emergencia, salida 7."""
        n = 0
        while max_vueltas is None or n < max_vueltas:
            try:
                r = self.una_vuelta()
            except ParadaFinal:
                return SALIDA_PARADA
            n += 1
            if r is None:
                if not espera_s:
                    return 0
                time.sleep(espera_s)
        return 0

    # ------------------------------------------------------------------ handler único
    def _terminar(self, t: dict, estado: JobState, codigo: str | None = None, mensaje: str | None = None,
                  extra: list[dict] | None = None, **kw: Any) -> JobState:
        inc = ([{"code": codigo, "message_es": mensaje or codigo.replace("_", " ")}] if codigo else []) + list(extra or [])
        self.cola.terminar(t["job_id"], self.worker_id, estado, incidencias=inc, **kw)
        return estado

    def _detener(self, t: dict, exc: BaseException) -> None:
        self.cola.detener(t["job_id"], self.worker_id, str(exc))

    @staticmethod
    def paginas_no_leidas(doc: Any) -> list[dict]:
        """Una incidencia por página cuyo texto no se tiene (sin texto, OCR fallido o ilegible)."""
        inc: dict[int, dict] = {}
        for p in getattr(doc, "paginas_ilegibles", []) or []:
            inc[p] = {"code": "pagina_ilegible", "message_es": f"página {p}: ilegible", "pagina": p}
        for p, diag in (getattr(doc, "paginas_ocr_fallidas", {}) or {}).items():
            inc.setdefault(p, {"code": "pagina_ocr_fallido", "message_es": f"página {p}: OCR fallido ({diag})",
                               "pagina": p, "retryable": True})
        for p in getattr(doc, "paginas_sin_texto", []) or []:
            inc.setdefault(p, {"code": "pagina_sin_texto", "message_es": f"página {p}: sin texto leído", "pagina": p})
        return [inc[p] for p in sorted(inc)]

    def procesar(self, t: dict, latido: _Latido | None = None) -> JobState:
        from .comprobacion import NUM_CTX, contexto_de_ambito, ejecutar
        from .documentos import leer_fuente
        from .fragmentacion import fragmentar

        job, vault = t["job_id"], t["vault_id"]
        inicio = self.reloj()
        try:
            ruta = ruta_segura(self.raiz, t["directorio"], t["ruta"])
            if ruta.stat().st_size > self.max_bytes:
                return self._terminar(t, JobState.fallido, "documento_demasiado_grande")
            if hash_fichero(ruta) != t["source_hash"]:
                # La versión encolada ya no existe: el lector de bóvedas encolará la nueva.
                return self._terminar(t, JobState.fallido, "documento_cambiado")
            doc = leer_fuente(ruta, nombre=ruta.name)
            self.cola.anotar(job, self.worker_id, etapa=Stage.fragmentando.value)
            chunks = fragmentar(doc, vault_id=vault, vault_path=t["ruta"], source_hash=t["source_hash"],
                                document_revision=1, run_id=derive_id("run", vault, job), job_id=job,
                                config_snapshot_id=config_id("worker", CHUNKING_VERSION),
                                max_caracteres=self.max_caracteres, document_id=t["document_id"])
        except ParadaFinal as exc:
            self._detener(t, exc)          # también durante la lectura o el OCR
            raise
        except Exception as exc:  # noqa: BLE001 - documento ilegible: el trabajo falla con su motivo, sin inventar
            return self._terminar(t, JobState.fallido, "documento_ilegible", f"{type(exc).__name__}: {exc}")
        document_id = chunks[0].document_id if chunks else (t["document_id"] or derive_id("doc", vault, t["ruta"]))
        no_leidas = self.paginas_no_leidas(doc)
        self.cola.anotar(job, self.worker_id, document_id=document_id, chunking_version=CHUNKING_VERSION,
                         fragmentos_total=len(chunks), paginas_sin_leer=len(no_leidas), etapa=Stage.extrayendo.value)
        if not chunks:
            return self._terminar(t, JobState.fallido, "sin_texto_legible", "no se leyó texto del documento",
                                  extra=no_leidas)
        hechos = self.cola.hechos(vault, document_id, t["source_hash"], CHUNKING_VERSION)
        pendientes = [c for c in chunks if c.chunk_id not in hechos]
        todos = {c.chunk_id: c for c in chunks}
        fallidos: set[str] = set()
        cont = {"entities_extracted": 0, "entities_written": 0, "claims_extracted": 0, "claims_written": 0}
        try:
            for i in range(0, len(pendientes), self.lote_fragmentos):
                if latido is not None and latido.perdido:
                    return JobState.ejecutando          # ya no es nuestro: quien lo tenga lo cerrará
                if self.cola.cancelacion_pedida(job):
                    return self._terminar(t, JobState.cancelado, "cancelado", "cancelado a petición")
                if self.reloj() - inicio >= self.plazo_s:
                    self.cola.encolar(vault, t["directorio"], t["ruta"], t["source_hash"],
                                      operacion=JobOperation.reanudar, continuacion_de=job, document_id=document_id)
                    return self._terminar(t, JobState.parcial, "plazo_agotado",
                                          "plazo del trabajo agotado: lo pendiente sigue en una continuación")
                lote = pendientes[i:i + self.lote_fragmentos]
                ambito, nivel = contexto_de_ambito(lote)
                ctx = EngineContext(vault_id=vault, run_id=derive_id("run", vault, job), job_id=job,
                                    config_snapshot_id=config_id("worker", CHUNKING_VERSION),
                                    deadline_seconds=max(1.0, self.plazo_s - (self.reloj() - inicio)),
                                    providers=self.conjunto(), lookup=self.lookup, ambito=ambito, nivel_lote=nivel,
                                    settings=EngineSettings(max_context_tokens=NUM_CTX, max_output_tokens=2048))
                ids = {c.chunk_id for c in lote}
                previo = {k: v for k, v in todos.items() if k not in ids}
                res = ejecutar(self.motor(), lote, ctx, contexto_previo=previo)
                if not res.valido:
                    fallidos |= ids                      # un lote inválido no se publica: queda fallido
                    continue
                batch: KnowledgeBatch = res.batch
                cont["entities_extracted"] += len(batch.entities)
                cont["claims_extracted"] += len(batch.claims)
                self.cola.anotar(job, self.worker_id, etapa=Stage.publicando.value)
                recibo = self.escritor.publish(batch, {c.chunk_id: c for c in lote})
                confirmados = set(recibo.confirmed_chunk_ids) & set(batch.chunk_ids_processed)
                self.cola.confirmar_fragmentos(job, vault, document_id, t["source_hash"], CHUNKING_VERSION,
                                               sorted(confirmados))
                fallidos |= ids - confirmados
                cont["entities_written"] += recibo.entities_created + recibo.entities_updated
                cont["claims_written"] += recibo.claims_written
                import json as _json
                self.cola.anotar(job, self.worker_id, fallidos_json=_json.dumps(sorted(fallidos)),
                                 contadores_json=_json.dumps(cont), etapa=Stage.extrayendo.value)
        except ParadaFinal as exc:
            self._detener(t, exc)
            raise
        hechos = self.cola.hechos(vault, document_id, t["source_hash"], CHUNKING_VERSION)
        if len(hechos) == len(chunks) and no_leidas:
            return self._terminar(t, JobState.parcial, "paginas_sin_leer",
                                  f"{len(no_leidas)} páginas sin leer", extra=no_leidas)
        if len(hechos) == len(chunks):
            sin_hechos = cont["claims_extracted"] == 0 and cont["entities_extracted"] == 0
            return self._terminar(t, JobState.completo_sin_hechos if sin_hechos else JobState.completo)
        if not hechos:
            return self._terminar(t, JobState.fallido, "ningun_fragmento_confirmado", extra=no_leidas)
        return self._terminar(t, JobState.parcial, "fragmentos_fallidos",
                              f"{len(chunks) - len(hechos)} fragmentos sin confirmar", extra=no_leidas)
