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
  (`fallido` si no se leyó nada); nunca `completo` ni `completo_sin_hechos`;
- revisión real del documento (la del inventario) en los fragmentos y en la clave del checkpoint, junto con el
  tamaño de fragmento (`version_fragmentos`);
- fallos pasajeros (origen o escritor no disponibles) → `Cola.aplazar` (espera creciente, sin gastar intentos);
- continuaciones solo con progreso, con tope (`MAX_CONTINUACIONES`) y con `dir_reanudacion`;
- todas las operaciones del dueño usan el identificador de SU reclamación; un fallo del latido es pérdida;
- ámbito y nivel vigentes: los publicados (`escritor.ambito_y_nivel`), leídos antes de cada lote; el escritor los
  comprueba al publicarlo y, si una persona los cambió entre medias, el lote se rehace. Un documento nuevo va a la
  raíz y queda pendiente de clasificación;
- otra parada de emergencia, de cualquier worker, se mira entre fragmentos: el trabajo vuelve a la cola como estaba;
- la PAUSA (global o de su bóveda, `Cola.pausar`) también se mira entre fragmentos: el trabajo cede y vuelve a la
  cola sin gastar intento ni pedir decisión; lo confirmado se queda y no se repite al quitar la pausa;
- un fallo del código (al consultar el escritor, trocear o preparar la búsqueda) es un `error_interno`, nunca un
  documento ilegible, y no deja el trabajo a medias en la cola;
- contadores acumulados entre ejecuciones y continuaciones: el cierre no depende de lo hecho en la última;
- el motor trabaja dentro de `uso.con_uso` (quién, bóveda y trabajo): la política exige que un externo esté
  autorizado para esa bóveda y el historial de uso la anota. Si el proveedor (local) no está disponible, el
  trabajo ESPERA (`Cola.aplazar`, `proveedor_no_disponible`) y, agotado el tope, falla pendiente de decisión:
  nunca se pasa a otro proveedor que no estuviera elegido, y menos a uno externo.

Stanza y el modelo generativo NUNCA en el mismo proceso (orden del propietario del 20-12; corrección del 28-12):
con `motor_spec` (lo pone `orden_worker`; también sin `fabrica_motor`), antes de la primera petición al modelo de un
trabajo, un PROCESO HIJO (`python -m s9k_integracion.worker analizar`, reserva `stanza_coref` del coordinador si está
configurado) analiza con `motor.analizar` los fragmentos pendientes en los MISMOS lotes que después recibe `process`,
y guarda el análisis en `fases.Almacen` junto a las respuestas guardadas del trabajo (misma retención). Al morir el
hijo, la memoria de Stanza vuelve de verdad. El worker carga el motor con `familia="llm"` y SIN `S9K_STANZA_DIR`, y
cada lote va con `analisis_precalculado`: el proceso del worker no carga Stanza nunca. Lo analizado y guardado no se
repite al reanudar. Durante el análisis siguen vivos el latido, la cancelación, la pausa, la parada y la guarda; si el
hijo muere, el trabajo se aplaza con su incidencia (`analisis_interrumpido`) y lo analizado se conserva.

Lotes: ventanas lingüísticas COMPLETAS (contiguas hasta `max_caracteres_ventana`), al menos `lote_fragmentos`
fragmentos por lote; cada lote se publica y se confirma en cuanto termina. Valores por defecto = los de la medición
con er9 (comprobación conjunta): fragmentos y ventana de 1200 caracteres (la ventana medida de la reserva de Stanza) y
3072 tokens de salida.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import re
import logging
import subprocess
import sys
import tempfile
import threading
import traceback
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.ejecucion import PLAZO_POR_TRABAJO_S, JobOperation, JobState, Stage
from s9k_contrato.ids import config_id, derive_id, sha256_de
from s9k_contrato.motor import EngineContext, EngineSettings
from s9k_contrato.publicacion import PublicationState

from .administracion_proveedores import NO_ES_EVALUACION
from .cola import Cola
from .errores import ConfiguracionInvalida, ErrorIntegracion, OrigenNoDisponible, ParadaFinal, es_pasajero
from .errores import ProveedorNoDisponible, RecursosInsuficientes
from .errores import EsquemaIncompleto
from .politica import EVALUACIONES
from .uso import con_uso

SALIDA_PARADA = 7
#: Código con el que el escritor rechaza un lote construido con un ámbito o un nivel que ya no son los del documento.
CLASIFICACION_CAMBIADA = "CLASIFICACION_CAMBIADA"
#: Veces que se intenta el mismo lote si alguien reclasifica el documento cada vez que está en el motor.
MAX_CAMBIOS_DE_CLASIFICACION = 3
log = logging.getLogger(__name__)
CHUNKING_VERSION = "b-fragmentacion-2"
#: Continuaciones encadenadas como mucho por plazo agotado (después, decisión humana).
MAX_CONTINUACIONES = 20
#: Valores de la medición con er9 (comprobación conjunta de B, INFORME_B02_4): fragmento y ventana lingüística de
#: 1200 caracteres (la ventana con la que se midió la reserva `stanza_coref`) y 3072 tokens de salida.
MAX_CARACTERES_MEDIDO = 1200
VENTANA_MEDIDA = 1200
MAX_SALIDA_MEDIDA = 3072
MOTOR_POR_DEFECTO = "s9k_engine:crear_motor"
#: Salidas del proceso hijo de análisis.
HIJO_OK, HIJO_SIN_MOTOR, HIJO_CON_FALLOS, HIJO_PARADA, HIJO_EN_ESPERA = 0, 3, 4, 7, 8
#: Lo que devuelve `una_vuelta` cuando la guarda deniega: no se reclama ningún trabajo; se vuelve a preguntar luego.
EN_ESPERA_GUARDA = "guarda_en_espera"


class ProveedoresInvalidos(ConfiguracionInvalida):
    """La configuración de proveedores (la web) no sirve: sin proveedor activo, o uno que el coordinador no vería.
    No es culpa del documento: el trabajo vuelve a la cola sin gastar nada y el worker se detiene (código 2)."""

    codigo = "proveedores_no_validos"


def es_espera_del_entorno(exc: BaseException) -> bool:
    """La guarda deniega más allá de su tope (`recursos.GuardaEnEspera`): se espera, no es fallo del documento."""
    return getattr(exc, "codigo", None) == "guarda_en_espera"
#: Cada cuánto mira el worker latido, cancelación, pausa, parada y guarda mientras el hijo analiza o espera turno.
INTERVALO_VIGIA_ANALISIS_S = 5.0
#: Tope por defecto de la espera del turno de Stanza.
ESPERA_ANALISIS_MAX_S = 1800.0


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
    def __init__(self, cola: Cola, job_id: str, reclamacion: str, cada_s: float) -> None:
        super().__init__(daemon=True)
        self.cola, self.job_id, self.reclamacion, self.cada_s = cola, job_id, reclamacion, cada_s
        self.parar = threading.Event()
        self.perdido = False

    def run(self) -> None:
        while not self.parar.wait(self.cada_s):
            try:
                vivo = self.cola.latido(self.job_id, self.reclamacion)
            except Exception:  # noqa: BLE001 - sin latido no hay propiedad: se trata como pérdida
                vivo = False
            if not vivo:
                self.perdido = True          # liberado, cancelado o sin poder latir: el trabajo ya no es nuestro
                return


def _nombre_seguro(x: str) -> str:
    """Componente de ruta seguro (sin «/», «:», «..» ni vacío): el propio texto o su SHA-256."""
    return x if re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}", x) else hashlib.sha256(x.encode()).hexdigest()


#: Forma de un código de incidencia (`CodigoSemantico` del contrato).
_CODIGO_AVISO = re.compile(r"[a-z][a-z0-9_]{1,63}")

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
    #: `crear_lookup(proveedores)`: la búsqueda sobre lo PUBLICADO (la da el escritor). Si se da, `lookup` sale de
    #: aquí la primera vez que se necesita.
    crear_lookup: Callable[[Any], Any] | None = None
    worker_id: str = "worker"
    plazo_s: float = PLAZO_POR_TRABAJO_S
    latido_s: float = 30.0
    huerfanos_s: float = 300.0
    #: Mínimo de fragmentos por lote; el lote se completa hasta cubrir ventanas lingüísticas enteras.
    lote_fragmentos: int = 1
    max_bytes: int = 512 * 1024 * 1024
    max_caracteres: int = MAX_CARACTERES_MEDIDO
    #: Ventana lingüística del motor (la misma en el análisis del hijo y en la fase LLM).
    max_caracteres_ventana: int = VENTANA_MEDIDA
    max_salida_tokens: int = MAX_SALIDA_MEDIDA
    #: `modulo:objeto` del motor. Con él (o sin `fabrica_motor`), análisis en proceso hijo y fase LLM sin Stanza.
    motor_spec: str | None = None
    python: str = sys.executable
    #: Coordinador de recursos para la reserva del análisis (pruebas); None: el de `S9K_RECURSOS_DIR`.
    coordinador: Any = None
    #: Tope de la espera del turno de Stanza (modelo aún residente, enfriamientos, memoria); después, se aplaza con
    #: el motivo del coordinador.
    espera_analisis_max_s: float = ESPERA_ANALISIS_MAX_S
    #: Dónde se guarda la lectura OCR ya hecha para que una continuación no la repita (fuera de las bóvedas).
    dir_reanudacion: Path | None = None
    reloj: Callable[[], float] = time.monotonic
    #: Retención de los intermedios con texto de documentos (respuestas guardadas, reanudación del OCR), con el mismo
    #: sentido que `--retener-intermedios-s` de las fases: al terminar bien, 0 = se borran ya, N = se borran N s
    #: después, <0 = se conservan. Nunca para siempre: lo que lleve `caducidad_intermedios_s` sin tocarse se borra.
    retener_intermedios_s: float = 0.0
    caducidad_intermedios_s: float = 7 * 24 * 3600.0
    #: Cada cuánto, como mucho, repasa la retención el propio worker (sin cron ni servicio).
    limpieza_cada_s: float = 300.0
    _motor: Any = field(default=None, init=False, repr=False)
    #: Huella de la configuración con la que se construyó el conjunto (None: inyectado, no se reconstruye).
    _huella_cfg: str | None = field(default=None, init=False, repr=False)
    _ultima_limpieza: float | None = field(default=None, init=False, repr=False)
    _firmas: dict = field(default_factory=dict, init=False, repr=False)
    _temporales: list = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.evaluacion != NO_ES_EVALUACION and self.evaluacion not in EVALUACIONES:
            raise ConfiguracionInvalida("el worker debe decir para qué evaluación es (B02.4, H1, H2) o que no es ninguna")
        if not self.caducidad_intermedios_s > 0:
            raise ConfiguracionInvalida("caducidad_intermedios_s debe ser positiva: los intermedios con texto de "
                                        "documentos no se conservan para siempre")

    def conjunto(self) -> Any:
        if self.proveedores is None and self.administracion is not None:
            self._huella_cfg = self.administracion.huella_configuracion()
            conjunto = self.administracion.construir(evaluacion=self.evaluacion)
            if self.motor_spec is not None or self.fabrica_motor is None:   # el motor real (con fase de Stanza)
                comprobar_modelo_visible(conjunto)
            self.proveedores = conjunto
        return self.proveedores

    def refrescar_conjunto(self) -> None:
        """Entre trabajos: si la configuración guardada (la web) cambió desde que se construyó el conjunto, se
        construye otra vez, y con él la búsqueda. Un conjunto inyectado no se toca."""
        if self.administracion is None or self._huella_cfg is None:
            return
        if self.administracion.huella_configuracion() != self._huella_cfg:
            liberar = getattr(self.proveedores, "liberar_modelos", None)
            if liberar is not None:      # el conjunto viejo suelta sus modelos (E5) antes de construir otro
                liberar()
            self.proveedores = None
            if self.crear_lookup is not None:
                self.lookup = None

    def _dejar_de_esperar(self, job: str, vault: str, latido: Any) -> str | None:
        """Lo que consulta un proveedor mientras espera a un servidor caído (`uso.interrupcion`)."""
        if latido is not None and latido.perdido:
            return "trabajo_perdido"
        if self.cola.cancelacion_pedida(job):
            return "cancelacion_pedida"
        if self.cola.parada() is not None:
            return "cola_detenida"
        if self.cola.en_pausa(vault):
            return "en_pausa"
        return None

    def _tras_proveedor_caido(self, t: dict, latido: Any, incidencias: list[dict] | None = None,
                              exc: BaseException | None = None) -> JobState:
        """El proveedor no está (o se dejó de esperarlo): cancelado, cedido por pausa o parada, o aplazado.
        Lo confirmado se queda; el fragmento en curso sigue pendiente (no se confirmó). Lo que el intento dejó
        (fragmentos fallidos, avisos de lectura) se conserva en el trabajo al aplazarlo o cancelarlo."""
        if latido is not None and latido.perdido:
            return JobState.ejecutando                   # ya no es nuestro
        if self.cola.cancelacion_pedida(t["job_id"]):
            return self._terminar(t, JobState.cancelado, "cancelado", "cancelado a petición", extra=incidencias)
        if self.cola.parada() is not None or self.cola.en_pausa(t["vault_id"]):
            self.cola.ceder(t["job_id"], t["bloqueado_por"])
            return JobState.pendiente
        if exc is not None and es_espera_del_entorno(exc):
            return self._aplazar(t, "guarda_en_espera", "la guarda de recursos sigue denegando; se espera",
                                 incidencias, cuenta=False)
        return self._aplazar(t, "proveedor_no_disponible", "el proveedor de IA no está disponible", incidencias)

    @staticmethod
    def _recoger(lote: list[Any], incid_lote: list[dict], avisos: list[dict]) -> None:
        """Lo que los proveedores dejaron para el trabajo (p. ej. un fragmento que agota el plazo con el servidor en
        pie): consta en sus incidencias, con el número del fragmento y sin su texto, una vez."""
        seq = min((c.sequence for c in lote), default=0)
        for x in incid_lote:
            entrada = {"code": x["code"], "severidad": "error", "message_es": f"fragmento {seq}: {x['message_es']}"}
            if entrada not in avisos:
                avisos.append(entrada)
        incid_lote.clear()

    def _recoger_rechazo(self, lote: list[Any], codigos: set[str], avisos: list[dict]) -> None:
        """Por qué el escritor no ha publicado nada de un lote: sus códigos. Su mensaje no, que podría nombrar algo del documento."""
        self._recoger(lote, [{"code": "lote_rechazado", "message_es": f"el escritor no ha publicado el lote ({c})"} for c in sorted(codigos)],
                      avisos)

    def busqueda(self) -> Any:
        if self.lookup is None and self.crear_lookup is not None:
            self.lookup = self.crear_lookup(self.conjunto())
        return self.lookup

    def fases_separadas(self) -> bool:
        """Análisis de Stanza en un proceso hijo y fase LLM sin Stanza: con el motor por defecto o con `motor_spec`,
        siempre que el motor ofrezca la fase de análisis (`analizar`). Un doble inyectado sin ella, como antes."""
        if self.motor_spec is None and self.fabrica_motor is not None:
            return False
        return hasattr(self.motor(), "analizar")

    def motor(self) -> Any:
        if self._motor is None:
            if self.fabrica_motor is None:
                self._motor = cargar_motor_llm(self.motor_spec or MOTOR_POR_DEFECTO, self.max_caracteres_ventana)
            else:
                self._motor = self.fabrica_motor()
            if (self.motor_spec is not None or self.fabrica_motor is None) and hasattr(self._motor, "analizar"):
                motor, self._motor = self._motor, None
                if getattr(motor, "analizador", None) is not None:
                    raise ParadaFinal("exclusion_stanza_llm: el motor de la fase LLM del worker trae Stanza; "
                                      "cárguese con cargar_motor_llm (familia llm, sin S9K_STANZA_DIR)")
                comprobar_ventana(self.max_caracteres, self.max_caracteres_ventana)
                ventana = getattr(getattr(motor, "config", None), "max_caracteres_ventana", None)
                if ventana != self.max_caracteres_ventana:
                    raise ParadaFinal(f"ventana_distinta: el motor trabaja con ventana {ventana} y el worker con "
                                      f"{self.max_caracteres_ventana}; el análisis no casaría con la fase LLM")
                self._motor = motor
        return self._motor

    def linguistica(self) -> tuple[int, bool, str | None]:
        """Ventana, correferencia y versión de conversión del análisis que acepta el motor de la fase LLM: un
        análisis guardado con otra cosa no cuenta como hecho y se rehace."""
        return _linguistica(self.motor())

    # ------------------------------------------------------------------ bucle
    def una_vuelta(self) -> str | None:
        p = self.cola.parada()
        if p is not None:
            raise ParadaFinal(f"cola detenida, pendiente de decisión: {p['motivo']}")
        self.cola.liberar_huerfanos(self.huerfanos_s)
        self._limpiar_si_toca()
        if self.guarda_deniega():
            self._soltar_modelos_del_padre()    # mientras se espera, el worker no retiene E5 ni la reserva del modelo
            return EN_ESPERA_GUARDA
        t = self.cola.reclamar(self.worker_id)
        if t is None:
            return None
        self.refrescar_conjunto()
        latido = _Latido(self.cola, t["job_id"], t["bloqueado_por"], self.latido_s)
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
            if r is None or r == EN_ESPERA_GUARDA:      # cola vacía o guarda denegando: se vuelve a preguntar luego
                if not espera_s:
                    return 0
                time.sleep(espera_s)
        return 0

    # ------------------------------------------------------------------ handler único
    def _terminar(self, t: dict, estado: JobState, codigo: str | None = None, mensaje: str | None = None,
                  extra: list[dict] | None = None, **kw: Any) -> JobState:
        inc = ([{"code": codigo, "message_es": mensaje or codigo.replace("_", " ")}] if codigo else []) + list(extra or [])
        self.cola.terminar(t["job_id"], t["bloqueado_por"], estado, incidencias=inc, **kw)
        d = self._dir_respuestas(t)
        if d is not None and d.is_dir():
            if estado == JobState.cancelado:
                shutil.rmtree(d, ignore_errors=True)     # cancelado por una persona: fuera ya
            elif estado in (JobState.completo, JobState.completo_sin_hechos):
                from .fases import cerrar_almacen        # la retención de los demás intermedios
                cerrar_almacen(d, self.retener_intermedios_s)
        return estado

    def limpiar_intermedios(self, ahora: float | None = None) -> dict[str, int]:
        """Retención de los intermedios con texto de documentos, en el propio worker. Borra las respuestas guardadas
        de una cadena cuyo último trabajo se canceló, cuyo documento se borró o cambió (otro hash), sin trabajo
        conocido, con la retención vencida o sin tocar desde hace `caducidad_intermedios_s`; y la reanudación del OCR
        caducada. Un montaje caído (el directorio de la bóveda no está) no cuenta como documento borrado. Devuelve
        cuántos se borraron por motivo (sin rutas ni nombres)."""
        if self.dir_reanudacion is None or not Path(self.dir_reanudacion).is_dir():
            return {}
        from .fases import MARCA_COMPLETADO
        ahora = time.time() if ahora is None else ahora
        base = Path(self.dir_reanudacion)
        borrados: dict[str, int] = {}
        trabajos = {x["job_id"]: x for x in self.cola.trabajos()}
        por_nombre = {_nombre_seguro(j): j for j in trabajos}
        hijos = {x["continuacion_de"]: x["job_id"] for x in trabajos.values() if x.get("continuacion_de")}
        hashes: dict[Path, str | None] = {}

        def caducado(d: Path) -> bool:
            ultimo = max([d.stat().st_mtime] + [f.stat().st_mtime for f in d.rglob("*")])
            return ahora - ultimo > self.caducidad_intermedios_s

        def motivo(d: Path) -> str | None:
            marca = d / MARCA_COMPLETADO
            if marca.exists():
                try:
                    vence = float(json.loads(marca.read_text())["borrar_desde"])
                except (ValueError, KeyError, TypeError):
                    return "marca_ilegible"
                return "retencion_vencida" if vence <= ahora else ("caducado" if caducado(d) else None)
            if caducado(d):
                return "caducado"
            t = trabajos.get(por_nombre.get(d.name, ""))
            if t is None:
                return "sin_trabajo"
            n = 0
            while t["job_id"] in hijos and n < 1000:
                t, n = trabajos[hijos[t["job_id"]]], n + 1
            if t["estado"] == JobState.cancelado.value:
                return "cancelado"
            if not (Path(self.raiz) / t["directorio"]).is_dir():
                return None                               # montaje caído: no se decide nada
            try:
                ruta = ruta_segura(self.raiz, t["directorio"], t["ruta"])
            except Exception:  # noqa: BLE001 - ruta que ya no es válida: como borrado
                return "documento_borrado"
            if not ruta.is_file():
                return "documento_borrado"
            if ruta not in hashes:
                hashes[ruta] = self._hash_si_cambio(ruta)
            if hashes[ruta] is not None and hashes[ruta] != t["source_hash"]:
                return "documento_sustituido"
            return None

        def borrar(d: Path, m: str) -> None:
            shutil.rmtree(d, ignore_errors=True)
            borrados[m] = borrados.get(m, 0) + 1

        resp = base / "respuestas"
        for bov in sorted(resp.iterdir()) if resp.is_dir() else []:
            for d in sorted(bov.iterdir()) if bov.is_dir() else []:
                if d.is_dir() and (m := motivo(d)):
                    borrar(d, m)
        for d in sorted(base.iterdir()):                  # reanudación del OCR: por antigüedad
            if d.is_dir() and d.name != "respuestas" and caducado(d):
                borrar(d, "ocr_caducado")
        self._firmas = {k: v for k, v in self._firmas.items() if k in hashes}     # solo lo que sigue en juego
        return borrados

    def _hash_si_cambio(self, ruta: Path) -> str | None:
        """Hash del documento para la retención: se recalcula solo si cambian su tamaño o su fecha (la limpieza pasa
        cada pocos minutos); por encima de `max_bytes`, no se calcula (None: no se decide por el hash)."""
        st = ruta.stat()
        firma = (st.st_size, st.st_mtime_ns)
        previa = self._firmas.get(ruta)
        if previa is not None and previa[0] == firma:
            return previa[1]
        h = hash_fichero(ruta) if st.st_size <= self.max_bytes else None
        self._firmas[ruta] = (firma, h)
        return h

    def _limpiar_si_toca(self) -> None:
        if self.dir_reanudacion is None:
            return
        if self._ultima_limpieza is not None and time.monotonic() - self._ultima_limpieza < self.limpieza_cada_s:
            return
        self._ultima_limpieza = time.monotonic()
        try:
            borrados = self.limpiar_intermedios()
        except OSError as exc:                            # la retención no para el trabajo: se repite más tarde
            log.warning("retención de intermedios: %s", type(exc).__name__)
            return
        if borrados:
            log.info("retención de intermedios: %s", borrados)

    def _dir_respuestas(self, t: dict) -> Path | None:
        """Respuestas guardadas de la cadena de continuaciones del trabajo, por bóveda (nunca compartidas entre
        bóvedas): `<dir_reanudacion>/respuestas/<vault_id>/<primer trabajo de la cadena>`. Sin `dir_reanudacion`, no
        se guardan."""
        if self.dir_reanudacion is None:
            return None
        raiz, n = t["job_id"], 0
        while n < 1000:
            previo = self.cola.trabajo(raiz).get("continuacion_de")
            if not previo:
                break
            raiz, n = previo, n + 1
        return Path(self.dir_reanudacion) / "respuestas" / _nombre_seguro(str(t["vault_id"])) / _nombre_seguro(str(raiz))

    def _respuestas(self, t: dict, ambito: Any, nivel: Any) -> Any:
        """Punto de control de respuestas del trabajo: una reanudación o un aplazamiento no repiten (ni vuelven a
        pagar) ninguna petición ya respondida. El ámbito y el nivel del lote entran en la clave."""
        d = self._dir_respuestas(t)
        if d is None:
            return None
        from .ocr import directorio_privado
        from .trazas import RespuestasPersistentes
        directorio_privado(Path(self.dir_reanudacion))
        for x in (d.parent.parent, d.parent):           # solo quien ejecuta el worker las lee
            directorio_privado(x)
        return RespuestasPersistentes(d, [(str(getattr(ambito, "ambito_id", ambito)), str(nivel))])

    def _detener(self, t: dict, exc: BaseException) -> None:
        self.cola.detener(t["job_id"], t["bloqueado_por"], str(exc))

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

    @staticmethod
    def avisos_de_lectura(doc: Any) -> list[dict]:
        """Avisos por página de la lectura (OCR: `pagina_confianza_baja`, `casillas_no_buscadas`…), con la forma de
        las incidencias y como avisos. Van en el trabajo del documento: solo los ve quien ve el documento."""
        out = []
        for x in getattr(doc, "avisos_paginas", ()) or ():
            codigo, mensaje = x.get("code"), x.get("message_es")
            # Lo que el progreso del contrato no admitiría (código no estable, mensaje vacío) no entra.
            if isinstance(codigo, str) and _CODIGO_AVISO.fullmatch(codigo) and isinstance(mensaje, str) and mensaje.strip():
                pagina = x.get("pagina") if isinstance(x.get("pagina"), int) else None
                out.append({"code": codigo, "severidad": "aviso", "pagina": pagina, "message_es": mensaje[:500]})
        return out

    @staticmethod
    def fragmentos_dudosos(doc: Any, chunks: list[Any]) -> list[dict]:
        """Un aviso por fragmento con texto OCR dudoso (tramos `dudoso` de una página de confianza baja), con su
        `chunk_id`: quien consume ese fragmento sabe que su texto requiere revisión humana."""
        dudosos = [(t.inicio, t.fin, t.pagina) for t in getattr(doc, "tramos", None) or () if getattr(t, "dudoso", False)]
        out = []
        for c in chunks if dudosos else ():
            paginas = sorted({p for a, b, p in dudosos if a < c.char_end and b > c.char_start and p is not None})
            if paginas:
                out.append({"code": "fragmento_texto_dudoso", "severidad": "aviso", "pagina": paginas[0],
                            "chunk_id": c.chunk_id,
                            "message_es": f"fragmento con texto OCR dudoso (página {', '.join(map(str, paginas))}): "
                                          "se conserva, requiere revisión humana"})
        return out

    def _avisos_una_vez(self, t: dict, avisos: list[dict]) -> list[dict]:
        """Sin repetir un aviso (código y página) que ya conste en este trabajo o en los anteriores de su cadena de
        continuaciones: reanudar o reintentar vuelve a leer el documento, pero el aviso se da una vez."""
        vistos: set[tuple] = set()
        job, n = t["job_id"], 0
        while job and n < 1000:
            tr = self.cola.trabajo(job)
            vistos |= {(x.get("code"), x.get("pagina"), x.get("chunk_id"))
                       for x in json.loads(tr.get("incidencias_json") or "[]")}
            job, n = tr.get("continuacion_de"), n + 1
        out = []
        for a in avisos:
            clave = (a["code"], a.get("pagina"), a.get("chunk_id"))
            if clave not in vistos:
                vistos.add(clave)
                out.append(a)
        return out

    def version_fragmentos(self, revision: int) -> str:
        """Clave del checkpoint: versión de la fragmentación, TAMAÑO de fragmento y revisión del documento. Otro
        tamaño u otra revisión (A→B→A, baja y regreso) no reaprovechan fragmentos confirmados de otra cosa."""
        return f"{CHUNKING_VERSION}+max{self.max_caracteres}@r{int(revision)}"

    def _opciones_lectura(self) -> dict[str, Any]:
        if self.dir_reanudacion is None:
            return {}
        from .ocr import ConfigOcr, MotorOcr
        return {"ocr": MotorOcr.si_disponible(ConfigOcr(dir_reanudacion=Path(self.dir_reanudacion)))}

    def _ambito(self, vault: str, document_id: str | None) -> tuple[Any, Any]:
        """Ámbito y nivel VIGENTES del documento: los publicados (el escritor los conoce). Documento nuevo: raíz de
        la bóveda y pendiente de clasificación (None, None), como decide `fragmentar`."""
        consultar = getattr(self.escritor, "ambito_y_nivel", None)
        if consultar is None or document_id is None:
            return None, None
        r = consultar(vault, document_id)
        return (r[0], r[1]) if r else (None, None)

    def _aplazar(self, t: dict, codigo: str, mensaje: str, incidencias: list[dict] | None = None, *,
                 cuenta: bool = True) -> JobState:
        """`cuenta=False`: espera del entorno (guarda, turno de Stanza), no del documento: no gasta reintentos."""
        if cuenta:
            return self.cola.aplazar(t["job_id"], t["bloqueado_por"], codigo, mensaje, incidencias=incidencias)
        return self.cola.aplazar(t["job_id"], t["bloqueado_por"], codigo, mensaje, incidencias=incidencias,
                                 cuenta=False)

    def _preparar_proveedores(self, t: dict) -> None:
        """El conjunto de proveedores, construido (o reconstruido tras un cambio en la web) antes del análisis. Si la
        configuración no sirve, el trabajo vuelve a la cola sin gastar nada y el worker se detiene con un motivo
        claro, en vez de fallar cada documento como error interno después de Stanza."""
        try:
            self.conjunto()
        except RecursosInsuficientes:
            return                                       # espera del servidor de IA: sigue su camino de siempre
        except (ConfiguracionInvalida, ProveedorNoDisponible) as exc:
            self.cola.ceder(t["job_id"], t["bloqueado_por"])
            raise ProveedoresInvalidos(f"proveedores_no_validos: {exc}; corríjase la configuración de proveedores en "
                                       "la web: el servicio vuelve a intentarlo solo cada minuto") from None

    def guarda_deniega(self) -> str | None:
        """Antes de reclamar un trabajo: con la guarda denegando no se reclama nada (es espera del entorno, no del
        documento); devuelve el motivo. Solo la emergencia que distingue la guarda es parada definitiva."""
        from . import vigilancia as vig
        from .recursos import parada_definitiva
        r = vig.consultar_guarda_vigente(os.environ.get(vig.VARIABLE_GUARDA))
        if not r["configurada"] or r["permitido"]:
            return None
        if r.get("clase") == "emergencia":
            motivo = f"guarda_emergencia: {r['motivo']} (antes de reclamar un trabajo)"
            self.cola.detener(None, self.worker_id, motivo)      # la web la enseña y una persona la levanta
            raise parada_definitiva(motivo)
        return str(r["motivo"])

    @staticmethod
    def guarda_permite() -> bool:
        """¿La guarda permite ahora (o no hay guarda)? Sin parar por nada: solo para clasificar una espera."""
        from . import vigilancia as vig
        r = vig.consultar_guarda_vigente(os.environ.get(vig.VARIABLE_GUARDA))
        return not r["configurada"] or bool(r["permitido"])

    @staticmethod
    def _mensaje_seguro(exc: BaseException) -> str:
        """Sin rutas absolutas ni texto del documento: solo el tipo y, si lo hay, el código declarado."""
        codigo = getattr(exc, "codigo", None)
        return f"documento ilegible ({type(exc).__name__}{': ' + codigo if codigo else ''})"

    # ------------------------------------------------------------------ fase 1 (Stanza) en un proceso hijo
    def lotes(self, pendientes: list[Any]) -> list[list[Any]]:
        """Lotes de ventanas lingüísticas COMPLETAS (las de `agrupar_ventanas` del motor: contiguas, mismo
        documento, revisión, hash e idioma, hasta `max_caracteres_ventana`), con al menos `lote_fragmentos`
        fragmentos. Un fragmento sin texto va solo."""
        ventanas: list[list[Any]] = []
        for c in pendientes:
            v = ventanas[-1] if ventanas else None
            if (c.text and v and v[-1].text and _contiguos(v[-1], c)
                    and sum(len(x.text) for x in v) + len(c.text) <= self.max_caracteres_ventana):
                v.append(c)
            else:
                ventanas.append([c])
        lotes: list[list[Any]] = []
        for v in ventanas:
            if lotes and len(lotes[-1]) < max(1, self.lote_fragmentos):
                lotes[-1].extend(v)
            else:
                lotes.append(list(v))
        return lotes

    def _dir_analisis(self, t: dict) -> tuple[Path, Path | None]:
        """Directorio del almacén de análisis: el de las respuestas guardadas del trabajo (misma retención y
        limpieza). Sin `dir_reanudacion`, uno temporal privado que se borra al terminar el trabajo."""
        d = self._dir_respuestas(t)
        if d is None:
            tmp = Path(tempfile.mkdtemp(prefix="s9k-analisis-"))
            return tmp, tmp
        from .ocr import directorio_privado
        for x in (Path(self.dir_reanudacion), d.parent.parent, d.parent, d):
            directorio_privado(x)
        return d, None

    def _vigia_analisis(self, t: dict, latido: _Latido | None) -> str | None:
        """Lo que obliga a abortar el análisis (o la espera de su turno): latido perdido, cancelación, parada,
        pausa o guarda que deniega."""
        if latido is not None and latido.perdido:
            return "latido_perdido"
        if self.cola.cancelacion_pedida(t["job_id"]):
            return "cancelado"
        if self.cola.parada() is not None:
            return "parada"
        if self.cola.en_pausa(t["vault_id"]):
            return "pausa"
        from .vigilancia import VARIABLE_GUARDA, consultar_guarda
        r = consultar_guarda(os.environ.get(VARIABLE_GUARDA))
        if r["configurada"] and not r["permitido"]:
            return "guarda: " + str(r["motivo"])
        return None

    def _soltar_modelos_del_padre(self) -> None:
        """Antes de CADA análisis (también tras un trabajo anterior): el worker suelta lo que tenga cargado (hoy, E5:
        `liberar_modelos` del conjunto, que libera los pesos, hace gc y malloc_trim y devuelve su reserva) y la
        reserva residente del modelo generativo. Mientras esta exista, el coordinador no admite Stanza (y el hijo
        esperaría para siempre); la siguiente petición al modelo la vuelve a pedir (y espera el enfriamiento tras
        Stanza). Un conjunto (o doble) sin `liberar_modelos` no suelta nada; el conjunto no se construye aquí."""
        liberar = getattr(self.proveedores, "liberar_modelos", None)
        if liberar is not None:
            liberar()
        from .recursos import soltar_residente
        soltar_residente("llm")

    def _ejecutar_hijo(self, orden: list[str], vigia: Callable[[], str | None]) -> int:
        """Ejecuta el análisis en un hijo; con coordinador, bajo una reserva `stanza_coref` (esperando su turno sin
        dejar de vigilar, como mucho `espera_analisis_max_s`: después, el vigía recibe `espera_agotada` con el motivo
        del coordinador). El hijo muere si muere el worker; si el vigía da un motivo, se le termina."""
        from .recursos import SALIDA_ABORTADA_POR_VIGIA, TIPOS, _esperar_vigilando, _morir_con_el_padre
        self._soltar_modelos_del_padre()
        if self.coordinador is None and not os.environ.get("S9K_RECURSOS_DIR"):
            hijo = subprocess.Popen(orden, stdin=subprocess.DEVNULL, preexec_fn=_morir_con_el_padre)
            try:
                return _esperar_vigilando(hijo, vigia, INTERVALO_VIGIA_ANALISIS_S, 10.0)
            finally:
                if hijo.poll() is None:
                    hijo.kill()
                    hijo.wait()
        heredada = os.environ.get("S9K_RESERVA_TIPO")
        if heredada in TIPOS and (TIPOS[heredada].usa_llm or TIPOS[heredada].usa_stanza):
            raise ParadaFinal(f"exclusion_stanza_llm: el worker se lanzó con la reserva {heredada}; se lanza sin "
                              "`recursos ejecutar` (toma sus reservas por fase)")
        from .recursos import desde_entorno
        coord = self.coordinador if self.coordinador is not None else desde_entorno()
        ticket = coord.solicitar("stanza_coref", etiqueta="worker: análisis lingüístico")
        hijo = None
        desde = time.monotonic()
        try:
            while not coord.intentar(ticket):        # p. ej. el modelo sigue residente: se espera, no conviven
                if vigia():
                    return SALIDA_ABORTADA_POR_VIGIA
                if time.monotonic() - desde >= self.espera_analisis_max_s:
                    vigia("espera_agotada: " + motivo_espera(coord))
                    return SALIDA_ABORTADA_POR_VIGIA
                time.sleep(INTERVALO_VIGIA_ANALISIS_S)
            entorno = dict(os.environ, S9K_RESERVA_TICKET=str(ticket), S9K_RESERVA_TIPO="stanza_coref",
                           S9K_RECURSOS_DIR=str(coord.directorio))
            entorno.setdefault("S9K_VENTANA_MAX", str(TIPOS["stanza_coref"].ventana_max))
            hijo = subprocess.Popen(orden, env=entorno, stdin=subprocess.DEVNULL, preexec_fn=_morir_con_el_padre)
            coord.anadir_proceso(ticket, hijo.pid)
            return _esperar_vigilando(hijo, vigia, INTERVALO_VIGIA_ANALISIS_S, 10.0)
        finally:
            if hijo is not None and hijo.poll() is None:
                hijo.kill()
                hijo.wait()
            coord.liberar(ticket)

    def _analizar_en_hijo(self, t: dict, latido: _Latido | None, lotes: list[list[Any]],
                          extra: list[dict]) -> Callable[[list[Any]], Any] | JobState:
        """Fase 1 del trabajo: los lotes sin análisis guardado y vigente se analizan en un proceso hijo. Devuelve con
        qué leer el análisis de cada lote al llegar a él (no todos a la vez) o el estado con que termina el trabajo
        si el análisis no se pudo hacer."""
        from .fases import Almacen
        from .recursos import SALIDA_ABORTADA_POR_VIGIA
        base, temporal = self._dir_analisis(t)
        if temporal is not None:
            self._temporales.append(temporal)
        almacen = Almacen(base)
        os.chmod(almacen.raiz / "analisis", 0o700)
        vent, coref, conversion = self.linguistica()

        def leer(g: list[Any]) -> Any:
            return analisis_vigente(almacen, g, vent, coref, conversion)

        faltan = [g for g in lotes if leer(g) is None]
        if faltan:
            self.cola.anotar(t["job_id"], t["bloqueado_por"], etapa=Stage.extrayendo.value)
            entrada = almacen.raiz / "analisis" / f"entrada-{os.getpid()}.jsonl"
            fd = os.open(entrada, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # fragmentos por fichero privado
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                for g in faltan:
                    f.write(json.dumps([c.model_dump(mode="json") for c in g], ensure_ascii=False) + "\n")
            motivo: list[str] = []

            def vigia(dado: str | None = None) -> str | None:
                m = dado or self._vigia_analisis(t, latido)
                if m:
                    motivo.append(m)
                return m
            orden = [self.python, "-m", "s9k_integracion.worker", "analizar", "--entrada", str(entrada),
                     "--almacen", str(almacen.raiz), "--motor", self.motor_spec or MOTOR_POR_DEFECTO,
                     "--ventana", str(self.max_caracteres_ventana)]
            try:
                rc = self._ejecutar_hijo(orden, vigia)
            finally:
                entrada.unlink(missing_ok=True)
            if rc == SALIDA_ABORTADA_POR_VIGIA:
                m = motivo[-1] if motivo else "vigia"
                if m == "latido_perdido":
                    return JobState.ejecutando           # ya no es nuestro: quien lo tenga lo cerrará
                if m == "cancelado":
                    return self._terminar(t, JobState.cancelado, "cancelado", "cancelado a petición")
                if m in ("parada", "pausa"):
                    self.cola.ceder(t["job_id"], t["bloqueado_por"])
                    return JobState.pendiente
                if m.startswith("espera_agotada"):
                    # Con la guarda denegando es espera del entorno; con la guarda permitiendo, SÍ cuenta: un turno
                    # que no llega nunca (p. ej. un modelo que no vence) acaba en decisión humana, no en espera sin fin.
                    return self._aplazar(t, "analisis_sin_turno", f"sin turno para el análisis lingüístico tras "
                                         f"{self.espera_analisis_max_s:.0f} s ({m[:240]})", extra,
                                         cuenta=self.guarda_permite())
                return self._aplazar(t, "analisis_en_espera", f"análisis lingüístico detenido ({m[:120]}); "
                                     "lo analizado se conserva", extra, cuenta=False)
            if rc == HIJO_PARADA:
                raise ParadaFinal("parada definitiva en el proceso de análisis lingüístico")
            if rc == HIJO_EN_ESPERA:
                return self._aplazar(t, "analisis_en_espera", "la guarda de recursos sigue denegando el análisis "
                                     "lingüístico; lo analizado se conserva", extra, cuenta=False)
            if rc == HIJO_SIN_MOTOR:
                return self._aplazar(t, "analisis_sin_motor", "el proceso de análisis no tiene motor con Stanza "
                                     "(¿S9K_STANZA_DIR?) o no obtuvo su reserva; lo analizado se conserva", extra)
            if rc not in (HIJO_OK, HIJO_CON_FALLOS):
                return self._aplazar(t, "analisis_interrumpido",
                                     f"el proceso de análisis lingüístico terminó con salida {rc}; lo analizado se "
                                     "conserva y se reanuda", extra)
        return leer

    def procesar(self, t: dict, latido: _Latido | None = None) -> JobState:
        try:
            return self._procesar(t, latido)
        finally:
            while self._temporales:
                shutil.rmtree(self._temporales.pop(), ignore_errors=True)

    def _procesar(self, t: dict, latido: _Latido | None = None) -> JobState:
        from .comprobacion import NUM_CTX, contexto_de_ambito, ejecutar
        from .documentos import leer_fuente
        from .fragmentacion import fragmentar
        from .idioma import detectar_idioma

        job, vault = t["job_id"], t["vault_id"]
        revision = int(t.get("revision") or 1)
        version = self.version_fragmentos(revision)
        inicio = self.reloj()
        try:
            try:
                ruta = ruta_segura(self.raiz, t["directorio"], t["ruta"])
            except ValueError:
                return self._terminar(t, JobState.fallido, "ruta_no_valida", "la ruta sale de la raíz de bóvedas")
            if not (Path(self.raiz) / t["directorio"]).is_dir():
                raise OrigenNoDisponible("la bóveda no está disponible (¿montaje caído?)")
            if not ruta.is_file():
                raise OrigenNoDisponible("el documento no está en su ruta (¿renombrado o montaje caído?)")
            if ruta.stat().st_size > self.max_bytes:
                return self._terminar(t, JobState.fallido, "documento_demasiado_grande")
            if hash_fichero(ruta) != t["source_hash"]:
                # La versión encolada ya no existe: el lector de bóvedas encolará la nueva.
                return self._terminar(t, JobState.fallido, "documento_cambiado")
            doc = leer_fuente(ruta, nombre=ruta.name, **self._opciones_lectura())
        except ParadaFinal as exc:
            self._detener(t, exc)          # también durante la lectura o el OCR
            raise
        except Exception as exc:  # noqa: BLE001 - documento ilegible: el trabajo falla con su motivo, sin inventar
            if es_espera_del_entorno(exc):              # p. ej. el OCR, con la guarda denegando: se espera
                return self._aplazar(t, "guarda_en_espera", "la guarda de recursos sigue denegando; se espera",
                                     cuenta=False)
            if es_pasajero(exc):
                codigo = "origen_no_disponible" if isinstance(exc, (OrigenNoDisponible, OSError)) else "escritor_no_disponible"
                return self._aplazar(t, codigo, str(exc) if isinstance(exc, OrigenNoDisponible) else codigo.replace("_", " "))
            if isinstance(exc, FileNotFoundError):
                return self._aplazar(t, "origen_no_disponible", "el documento no está en su ruta")
            return self._terminar(t, JobState.fallido, "documento_ilegible", self._mensaje_seguro(exc))

        def trocear(ambito: Any, nivel: Any) -> list[Any]:
            return fragmentar(doc, vault_id=vault, vault_path=t["ruta"], source_hash=t["source_hash"],
                              document_revision=revision, run_id=derive_id("run", vault, job), job_id=job,
                              config_snapshot_id=config_id("worker", version),
                              language=detectar_idioma(doc.texto),      # el análisis carga el modelo de ese idioma
                              max_caracteres=self.max_caracteres, document_id=t["document_id"],
                              ambito=ambito, visibilidad_documental=nivel)
        document_id = t["document_id"] or derive_id("doc", vault, t["ruta"])
        try:                                                 # el documento ya se leyó: lo que falle aquí no es culpa suya
            self.cola.anotar(job, t["bloqueado_por"], etapa=Stage.fragmentando.value)
            vigente = self._ambito(vault, t["document_id"])
            chunks = trocear(*vigente)
        except Exception as exc:  # noqa: BLE001
            return self._fallo_de_codigo(t, exc, document_id, version, [])
        document_id = chunks[0].document_id if chunks else document_id
        no_leidas = self.paginas_no_leidas(doc)
        avisos = [{"code": "regiones_sin_leer", "severidad": "aviso", "pagina": n,
                   "message_es": f"página {n}: {f['regiones_sin_leer']} regiones de imagen sin leer (tope por página)"}
                  for n, f in sorted((getattr(doc, "informe_paginas", {}) or {}).items())
                  if f.get("regiones_sin_leer")]
        avisos = self._avisos_una_vez(t, avisos + self.avisos_de_lectura(doc) + self.fragmentos_dudosos(doc, chunks))
        self.cola.anotar(job, t["bloqueado_por"], document_id=document_id, chunking_version=version,
                         fragmentos_total=len(chunks), paginas_sin_leer=len(no_leidas), etapa=Stage.extrayendo.value)
        if not chunks:
            return self._terminar(t, JobState.fallido, "sin_texto_legible", "no se leyó texto del documento",
                                  extra=no_leidas)
        hechos = self.cola.hechos(vault, document_id, t["source_hash"], version)
        n_al_empezar = len(hechos)
        pendientes = [c for c in chunks if c.chunk_id not in hechos]
        todos = {c.chunk_id: c for c in chunks}
        fallidos: set[str] = set()
        leer_analisis: Callable[[list[Any]], Any] | None = None
        try:
            if pendientes:
                self._preparar_proveedores(t)                  # ANTES de Stanza: una configuración rota no lo paga
            separadas = bool(pendientes) and self.fases_separadas()     # carga el motor de la fase LLM (sin Stanza)
            lotes = (self.lotes(pendientes) if separadas else
                     [pendientes[i:i + self.lote_fragmentos] for i in range(0, len(pendientes), self.lote_fragmentos)])
            if separadas and lotes:
                r = self._analizar_en_hijo(t, latido, lotes, no_leidas + avisos)
                if isinstance(r, JobState):
                    return r
                leer_analisis = r
                # El plazo es de la fase LLM: el análisis y las esperas de turno no se lo comen.
                inicio = self.reloj()
        except ParadaFinal as exc:
            self._detener(t, exc)
            raise
        except ProveedoresInvalidos:
            raise
        except Exception as exc:  # noqa: BLE001 - motor no disponible o fallo al preparar el análisis
            if es_pasajero(exc):
                return self._tras_proveedor_caido(t, latido, avisos, exc)
            return self._error_interno(t, exc, document_id, version, no_leidas + avisos)
        # Contadores ACUMULADOS (de este trabajo y, en una continuación, de los anteriores): el cierre se decide
        # sobre todo lo hecho, no sobre lo de esta ejecución.
        previos = json.loads(t.get("contadores_json") or "{}")
        cont = {k: int(previos.get(k, 0)) for k in ("entities_extracted", "entities_written", "claims_extracted",
                                                     "claims_written")}
        try:
            for i, grupo in enumerate(lotes):
                if latido is not None and latido.perdido:
                    return JobState.ejecutando          # ya no es nuestro: quien lo tenga lo cerrará
                if self.cola.cancelacion_pedida(job):
                    return self._terminar(t, JobState.cancelado, "cancelado", "cancelado a petición")
                if self.cola.parada() is not None:      # otro worker ha parado la cola: no se manda nada más al motor
                    self.cola.ceder(job, t["bloqueado_por"])
                    return JobState.pendiente
                if self.cola.en_pausa(vault):           # una persona lo ha pausado: cede, lo confirmado se queda
                    self.cola.ceder(job, t["bloqueado_por"])
                    return JobState.pendiente
                if i and self.reloj() - inicio >= self.plazo_s:     # al menos un lote por ejecución
                    return self._continuar(t, document_id, version, n_al_empezar, avisos)
                ids = {c.chunk_id for c in grupo}
                # Se lee al llegar al lote (no todos a la vez), con los fragmentos con que se analizó.
                pre = leer_analisis(grupo) if leer_analisis is not None else None
                if separadas and pre is None:
                    # Sin análisis guardado no se procesa: el worker nunca carga Stanza para suplirlo.
                    fallidos |= ids
                    avisos.append({"code": "analisis_ausente", "severidad": "error",
                                   "message_es": f"fragmento {min(c.sequence for c in grupo)}: sin análisis "
                                                 "lingüístico guardado; se reintentará"})
                    continue
                batch: KnowledgeBatch | None = None
                recibo = None
                for _ in range(MAX_CAMBIOS_DE_CLASIFICACION):
                    try:
                        hoy = self._ambito(vault, document_id)
                        if hoy != vigente:               # una persona lo ha reclasificado: los mismos fragmentos, donde estén hoy
                            todos, vigente = {c.chunk_id: c for c in trocear(*hoy)}, hoy
                        lote = [c for c in todos.values() if c.chunk_id in ids]
                        ambito_lote, nivel_lote = contexto_de_ambito(lote)
                        ctx = EngineContext(vault_id=vault, run_id=derive_id("run", vault, job), job_id=job,
                                            config_snapshot_id=config_id("worker", version),
                                            deadline_seconds=max(1.0, self.plazo_s - (self.reloj() - inicio)),
                                            providers=self.conjunto(), lookup=self.busqueda(), ambito=ambito_lote,
                                            nivel_lote=nivel_lote,
                                            settings=EngineSettings(max_context_tokens=NUM_CTX,
                                                                   max_output_tokens=self.max_salida_tokens))
                    except Exception as exc:  # noqa: BLE001
                        return self._fallo_de_codigo(t, exc, document_id, version, no_leidas + avisos)
                    previo = {k: v for k, v in todos.items() if k not in ids}
                    incid_lote: list[dict] = []
                    try:
                        with con_uso(quien=self.worker_id, vault_id=vault, job_id=job,
                                     interrumpir=lambda: self._dejar_de_esperar(job, vault, latido),
                                     respuestas=self._respuestas(t, *vigente),
                                     incidencias=incid_lote):
                            res = ejecutar(self.motor(), lote, ctx, analisis_precalculado=pre, contexto_previo=previo)
                    except Exception as exc:  # noqa: BLE001 - ParadaFinal no es Exception: sigue su camino
                        self._recoger(lote, incid_lote, avisos)
                        if es_pasajero(exc):             # proveedor caído: se espera; lo confirmado se queda
                            return self._tras_proveedor_caido(t, latido, avisos, exc)
                        return self._error_interno(t, exc, document_id, version, no_leidas + avisos)
                    self._recoger(lote, incid_lote, avisos)
                    batch = res.batch if res.valido else None
                    if batch is None:
                        break                            # un lote inválido no se publica: queda fallido
                    if self.cola.cancelacion_pedida(job) or (latido is not None and latido.perdido):
                        # Cancelado (p. ej. baja confirmada) o perdido mientras trabajaba el motor: no se publica.
                        return (self._terminar(t, JobState.cancelado, "cancelado", "cancelado a petición")
                                if not (latido is not None and latido.perdido) else JobState.ejecutando)
                    self.cola.anotar(job, t["bloqueado_por"], etapa=Stage.publicando.value)
                    try:
                        # Con el texto de toda la versión sabe el escritor si lo que alguien ocultó sigue en ella.
                        extra = {"version": todos} if getattr(self.escritor, "admite_version", False) else {}
                        if getattr(self.escritor, "admite_vigente", False) and None not in vigente:
                            extra["vigente"] = vigente
                        recibo = self.escritor.publish(batch, {c.chunk_id: c for c in lote}, **extra)
                    except EsquemaIncompleto as exc:         # tampoco se publicaría ningún otro: no se gasta más inferencia
                        raise ParadaFinal("esquema_incompleto: a Neo4j le faltan restricciones o índices del escritor "
                                          "(python -m s9k_integracion.escritor.preparar_esquema)") from exc
                    except Exception as exc:  # noqa: BLE001
                        if es_pasajero(exc):             # lo confirmado se queda; el resto, más tarde
                            return self._aplazar(t, "escritor_no_disponible", "el escritor no está disponible", avisos)
                        if not self.rechazo_declarado(exc):  # un fallo del código, no del contenido
                            return self._error_interno(t, exc, document_id, version, no_leidas + avisos)
                        self._recoger_rechazo(lote, {str(exc.codigo)}, avisos)                 # type: ignore[attr-defined]
                        break                            # rechazo declarado del escritor (con su código)
                    if CLASIFICACION_CAMBIADA not in {str(x.code) for x in recibo.rejected}:
                        break
                    recibo = None                        # se ha reclasificado mientras trabajaba el motor: otra vez, con lo de hoy
                else:
                    hechos = self.cola.hechos(vault, document_id, t["source_hash"], version)
                    return self._terminar(t, JobState.parcial if hechos else JobState.fallido, "clasificacion_cambiada",
                                          "el documento cambia de ámbito o de nivel mientras se procesa: pendiente de decisión",
                                          extra=no_leidas + avisos, requiere_decision=True)
                if batch is None or recibo is None:
                    fallidos |= ids
                    continue
                cont["entities_extracted"] += len(batch.entities)
                cont["claims_extracted"] += len(batch.claims)
                if recibo.state == PublicationState.rechazado:   # de lo publicado en parte no se dice: contaría lo que alguien retiró
                    self._recoger_rechazo(lote, {str(x.code) for x in recibo.rejected}, avisos)
                confirmados = set(recibo.confirmed_chunk_ids) & set(batch.chunk_ids_processed)
                self.cola.confirmar_fragmentos(job, vault, document_id, t["source_hash"], version, sorted(confirmados))
                fallidos |= ids - confirmados
                cont["entities_written"] += recibo.entities_created + recibo.entities_updated
                cont["claims_written"] += recibo.claims_written
                self.cola.anotar(job, t["bloqueado_por"], fallidos_json=json.dumps(sorted(fallidos)),
                                 contadores_json=json.dumps(cont), etapa=Stage.extrayendo.value)
        except ParadaFinal as exc:
            self._detener(t, exc)
            raise
        hechos = self.cola.hechos(vault, document_id, t["source_hash"], version)
        if len(hechos) == len(chunks) and no_leidas:
            return self._terminar(t, JobState.parcial, "paginas_sin_leer",
                                  f"{len(no_leidas)} páginas sin leer", extra=no_leidas + avisos)
        if len(hechos) == len(chunks):
            sin_hechos = not any(cont.values())
            return self._terminar(t, JobState.completo_sin_hechos if sin_hechos else JobState.completo, extra=avisos)
        if not hechos:
            return self._terminar(t, JobState.fallido, "ningun_fragmento_confirmado", extra=no_leidas + avisos)
        return self._terminar(t, JobState.parcial, "fragmentos_fallidos",
                              f"{len(chunks) - len(hechos)} fragmentos sin confirmar", extra=no_leidas + avisos)

    @staticmethod
    def rechazo_declarado(exc: BaseException) -> bool:
        """Un rechazo que el escritor DECLARA (lleva su código, p. ej. `NoAplicable`, o es un error de la
        integración) frente a un fallo del código (AttributeError, TypeError, KeyError...)."""
        return isinstance(exc, ErrorIntegracion) or isinstance(getattr(exc, "codigo", None), str)

    @staticmethod
    def punto_del_error(exc: BaseException) -> str:
        """Módulo y línea donde saltó la excepción (el último marco), sin rutas: `escritor:123`."""
        marcos = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ else []
        return f"{Path(marcos[-1].filename).stem}:{marcos[-1].lineno}" if marcos else "desconocido"

    def _fallo_de_codigo(self, t: dict, exc: Exception, document_id: str, version: str, extra: list[dict]) -> JobState:
        """Al preparar el trabajo o un lote: si el escritor (o su base) no responde, más tarde; si no, error interno."""
        if es_pasajero(exc):
            return self._aplazar(t, "escritor_no_disponible", "el escritor no está disponible", extra)
        return self._error_interno(t, exc, document_id, version, extra)

    def _error_interno(self, t: dict, exc: Exception, document_id: str, version: str,
                       extra: list[dict]) -> JobState:
        """Error interno (del motor, del escritor o de la integración): código propio, la CLASE de la excepción
        y el punto donde saltó, nunca su mensaje ni texto del documento; el detalle completo va al registro del
        operador. Pide decisión: no es un fallo de contenido y no se trata como tal."""
        clase, punto = type(exc).__name__, self.punto_del_error(exc)
        log.error("error interno en el trabajo %s: %s en %s", t["job_id"], clase, punto, exc_info=exc)
        hechos = self.cola.hechos(t["vault_id"], document_id, t["source_hash"], version)
        inc = {"code": "error_interno", "clase": clase, "punto": punto,
               "message_es": f"error interno ({clase} en {punto}): pendiente de decisión; detalle en el registro"}
        return self._terminar(t, JobState.parcial if hechos else JobState.fallido, extra=[inc] + list(extra),
                              requiere_decision=True)

    def _continuar(self, t: dict, document_id: str, version: str, n_al_empezar: int,
                   avisos: list[dict] | None = None) -> JobState:
        """Plazo agotado. Solo se encola la continuación si esta ejecución avanzó, si no se ha llegado al tope de
        continuaciones y si la relectura OCR se guarda (`dir_reanudacion`); si no, parcial y decisión humana."""
        job = t["job_id"]
        motivo = None
        if len(self.cola.hechos(t["vault_id"], document_id, t["source_hash"], version)) <= n_al_empezar:
            motivo = ("sin_progreso", "plazo agotado sin ningún fragmento nuevo confirmado")
        elif self.cola.continuaciones(job) >= MAX_CONTINUACIONES:
            motivo = ("tope_de_continuaciones", f"plazo agotado tras {MAX_CONTINUACIONES} continuaciones")
        elif self.dir_reanudacion is None:
            motivo = ("sin_reanudacion", "plazo agotado sin directorio de reanudación configurado")
        if motivo is not None:
            return self._terminar(t, JobState.parcial, motivo[0], f"{motivo[1]}: pendiente de decisión",
                                  extra=avisos, requiere_decision=True)
        self.cola.encolar(t["vault_id"], t["directorio"], t["ruta"], t["source_hash"],
                          operacion=JobOperation.reanudar, continuacion_de=job, document_id=document_id,
                          revision=int(t.get("revision") or 1))
        return self._terminar(t, JobState.parcial, "plazo_agotado",
                              "plazo del trabajo agotado: lo pendiente sigue en una continuación", extra=avisos)


# ------------------------------------------------------------------ motor sin Stanza y proceso hijo de análisis
def _contiguos(a: Any, b: Any) -> bool:
    """Como `stanza_adapter.contiguos` del motor (sin importarlo: el worker no importa Stanza)."""
    return (a.document_id == b.document_id and a.document_revision == b.document_revision
            and a.source_hash == b.source_hash and a.language == b.language
            and a.sequence + 1 == b.sequence and a.char_end == b.char_start)


def _linguistica(motor: Any) -> tuple[int, bool, str | None]:
    """Ventana y correferencia del motor y la versión de conversión de su análisis (la del motor de A ya importado;
    sin importar nada: un doble no la tiene)."""
    from .comprobacion import _config_linguistica
    ventana, coref = _config_linguistica(motor)
    adaptador = sys.modules.get("s9k_engine.stanza_adapter")
    return ventana, coref, getattr(adaptador, "VERSION_CONVERSION", None)


def analisis_vigente(almacen: Any, lote: list[Any], ventana: int, coref: bool, conversion: str | None) -> Any:
    """El análisis guardado del lote si es COMPATIBLE con la configuración y la versión actuales (lo mismo que
    comprueba `AnalisisPrecalculado.compatible` del motor); si no, None: se rehace en vez de dejar el lote pendiente."""
    doc = almacen.analisis(lote, ventana, coref)
    if doc is None:
        return None
    conf = doc.get("configuracion")
    if conf is not None and conf != {"correferencia": coref, "max_caracteres_ventana": ventana}:
        return None
    if conversion is not None and (doc.get("motor") or {}).get("version_conversion") != conversion:
        return None
    return doc


def comprobar_ventana(max_caracteres: int, ventana: int) -> None:
    """Ni el fragmento ni la ventana pueden superar la ventana con que se midió la reserva de Stanza."""
    from .recursos import TIPOS
    tope = TIPOS["stanza_coref"].ventana_max
    for nombre, valor in (("max_caracteres", max_caracteres), ("max_caracteres_ventana", ventana)):
        if int(valor) > tope:
            raise ConfiguracionInvalida(f"{nombre}={valor} supera la ventana medida de la reserva de Stanza ({tope})")


def _conexiones_ollama(conjunto: Any) -> list[Any]:
    """Conexiones a Ollama de los proveedores generativos del conjunto (directos o envueltos con sus opciones)."""
    out: list[Any] = []
    for p in (getattr(conjunto, "generation", None), getattr(conjunto, "verification", None),
              *(getattr(conjunto, "por_funcion", None) or {}).values()):
        if p is None:
            continue
        for o in getattr(p, "opciones", None) or [getattr(p, "opcion", None) or p]:
            c = getattr(getattr(o, "modelo", o), "conexion", None)
            if c is not None and getattr(c, "base_url", None) and all(c is not x for x in out):
                out.append(c)
    return out


def comprobar_modelo_visible(conjunto: Any) -> None:
    """Con coordinador, este tiene que VER residente el modelo del producto para no admitir Stanza a la vez: misma
    URL (`S9K_OLLAMA_URL`) y el modelo entre los del producto (`S9K_MODELOS_PRODUCTO`), salvo que cualquier modelo
    bloquee (`S9K_BLOQUEAN_STANZA=cualquiera`). Y sin `keep_alive` negativo: un modelo que no vence nunca dejaría a
    Stanza sin turno. Si no, ConfiguracionInvalida: no se empieza."""
    if not os.environ.get("S9K_RECURSOS_DIR"):
        return
    from .recursos import Coordinador
    url = (os.environ.get("S9K_OLLAMA_URL") or "").rstrip("/")
    productos = (tuple(x.strip() for x in os.environ["S9K_MODELOS_PRODUCTO"].split(",") if x.strip())
                 if os.environ.get("S9K_MODELOS_PRODUCTO")
                 else Coordinador.__dataclass_fields__["modelos_producto"].default)
    cualquiera = os.environ.get("S9K_BLOQUEAN_STANZA") == "cualquiera"
    for c in _conexiones_ollama(conjunto):
        if not url:
            raise ConfiguracionInvalida("S9K_OLLAMA_URL no está definida: el coordinador no vería el modelo residente "
                                        "y admitiría Stanza a la vez")
        if str(c.base_url).rstrip("/") != url:
            raise ConfiguracionInvalida("el proveedor activo usa otro servidor de modelos que S9K_OLLAMA_URL: el "
                                        "coordinador no vería su modelo residente")
        if not cualquiera and c.model not in productos:
            raise ConfiguracionInvalida(f"el modelo {c.model} no está en S9K_MODELOS_PRODUCTO: el coordinador no lo "
                                        "vería residente")
        if str(c.keep_alive or "").strip().startswith("-"):
            raise ConfiguracionInvalida(f"keep_alive {c.keep_alive} para {c.model}: el modelo no vencería nunca y "
                                        "Stanza no tendría turno")


def motivo_espera(coord: Any) -> str:
    """Por qué el coordinador no da turno a Stanza (sin rutas ni direcciones)."""
    partes: list[str] = []
    try:
        m = coord.motivo_llm()
        if m:
            partes.append(m)
        est = coord.estado()
        vivas = sorted({r["tipo"] for r in est["reservas"]})
        if vivas:
            partes.append("reservas vivas: " + ", ".join(vivas))
        partes += [str(b) for b in (est.get("vigilancia") or {}).get("bloqueos") or []]
        partes.append(f"memoria disponible {est['memoria_disponible_mib']} MiB")
    except Exception as exc:  # noqa: BLE001
        partes.append(f"estado del coordinador desconocido: {type(exc).__name__}")
    return "; ".join(partes)[:300]


def cargar_motor_llm(especificacion: str, ventana: int) -> Any:
    """Motor de la fase LLM: familia `llm` (exclusión con Stanza en `recursos`) y sin `S9K_STANZA_DIR`, para que
    no pueda construir el analizador aunque quisiera. La variable vuelve al entorno para el hijo de análisis."""
    from .comprobacion import cargar_motor
    guardado = os.environ.pop("S9K_STANZA_DIR", None)
    try:
        try:
            return cargar_motor(especificacion, familia="llm", max_caracteres_ventana=ventana)
        except TypeError:
            # Un doble sin la opción y SIN fase de análisis (el camino de antes). Un motor con fases que no la acepte
            # no sirve: `Worker.motor` comprueba la ventana tras cargarlo y para si no coincide.
            return cargar_motor(especificacion, familia="llm")
    finally:
        if guardado is not None:
            os.environ["S9K_STANZA_DIR"] = guardado


def _main_analisis(argv: list[str] | None = None) -> int:
    """Proceso hijo: `python -m s9k_integracion.worker analizar --entrada F --almacen D --motor M --ventana N`.
    Carga el motor CON Stanza (familia `stanza`, por `recursos.carga_pesada`), analiza cada lote que no esté ya
    guardado y lo guarda en el almacén. No hace ninguna petición al modelo generativo."""
    ap = argparse.ArgumentParser(prog="s9k_integracion.worker")
    sub = ap.add_subparsers(dest="orden", required=True)
    an = sub.add_parser("analizar")
    an.add_argument("--entrada", type=Path, required=True)
    an.add_argument("--almacen", type=Path, required=True)
    an.add_argument("--motor", default=MOTOR_POR_DEFECTO)
    an.add_argument("--ventana", type=int, default=VENTANA_MEDIDA)
    a = ap.parse_args(argv)
    from s9k_contrato.fuente import SourceChunk

    from .comprobacion import cargar_motor
    from .fases import Almacen
    lotes = [[SourceChunk.model_validate(x) for x in json.loads(linea)]
             for linea in a.entrada.read_text(encoding="utf-8").splitlines() if linea.strip()]
    try:
        motor = cargar_motor(a.motor, familia="stanza", max_caracteres_ventana=a.ventana)
        if getattr(motor, "analizador", None) is None:
            log.error("análisis lingüístico: el motor no tiene analizador (¿S9K_STANZA_DIR?)")
            return HIJO_SIN_MOTOR
        ventana, coref, conversion = _linguistica(motor)
        if ventana != a.ventana:
            log.error("análisis lingüístico: el motor no tomó la ventana pedida")
            return HIJO_SIN_MOTOR
        almacen = Almacen(a.almacen)
        codigo = HIJO_OK
        for lote in lotes:
            if analisis_vigente(almacen, lote, ventana, coref, conversion) is not None:
                continue
            try:
                doc = motor.analizar(lote)
            except Exception as exc:  # noqa: BLE001 - ese lote queda sin análisis: el worker no lo procesa
                log.error("análisis de un lote: %s", type(exc).__name__)
                codigo = HIJO_CON_FALLOS
                continue
            almacen.guardar(lote, ventana, coref, doc)
        return codigo
    except ParadaFinal:
        return HIJO_PARADA
    except Exception as exc:  # noqa: BLE001 - sin motor o sin reserva: el worker aplaza con esta salida
        if es_espera_del_entorno(exc):
            return HIJO_EN_ESPERA
        log.error("análisis lingüístico: %s", type(exc).__name__)
        return HIJO_SIN_MOTOR


if __name__ == "__main__":
    sys.exit(_main_analisis())
