# -*- coding: utf-8 -*-
"""El RESOLVER unico de proveedores y la cadena con recambio (Encargo D).

El worker ya no lee `S9K_OLLAMA_*` para decidir con quien habla: en cada
trabajo pide aqui la cadena de UNA funcion (`extraccion`, hoy la unica con
carril en el producto) a partir de la configuracion del almacen
(`knowledge_v3.proveedores_ia`). Lo que devuelve es un `ProviderPort` mas
(`complete_json`), asi que el extractor semantico no cambia: no sabe si detras
hay un Ollama, dos, o un Ollama con un remoto de recambio.

REUTILIZA, NO DUPLICA
---------------------
* Transporte local: `extraction.ollama_client.OllamaClient` (ahora con
  `num_ctx`, `num_thread`, `keep_alive`) envuelto en `OllamaProviderPort`.
* Transporte remoto (NVIDIA NIM y cualquier compatible con OpenAI):
  `external_processing.providers.nvidia.NvidiaProcessingProvider` con su
  `base_url` y su `api_key_getter` inyectados (sin redirects, lectura acotada,
  plazo de pared, errores sin la clave), envuelto en `NvidiaProviderPort`.
* Politica: `policy.RoutingPolicy.desde_configuracion` (local primero, externo
  apagado salvo que la web lo encienda, `PRIVATE_CONTENT_STAYS_LOCAL`).
* Carga: `providers.carga` (PSI, memoria, `/api/ps`, latencia, cola y el
  planificador de la rafaga externa) con histeresis.

LAS REGLAS, EN ORDEN
--------------------
1. Inactivo -> no se usa nunca (D9).
2. Contenido RESERVADO (visibilidad no publica o no declarada) -> ningun
   remoto entra en la cadena, ni como recambio ni bajo carga (D11). Si no
   queda ningun local: `SinProveedorLocal`, la ingesta falla con su codigo y
   no se degrada a la nube.
3. Remoto con contenido publico -> solo con la politica de externos encendida
   en la web, con credencial y si sus visibilidades (con TOPE en el codigo)
   admiten la del trabajo.
4. Local primero, siempre (`TIER_ORDER`); dentro de cada clase, el orden de
   la web, estable y determinista (D8).
5. «Solo bajo carga» -> fuera de la cadena si el local no esta bajo carga.
   «Solo como alternativa» -> detras de los demas: solo si fallan.
6. Bajo carga (preventivo, antes de llamar) -> el contenido publico salta los
   locales y va al siguiente permitido. El reservado ESPERA, con
   comprobaciones espaciadas, y si la carga no baja FALLA con su codigo.
7. Recambio ante fallo (transporte, 5xx, 429, timeout, 404 de modelo no
   habilitado, circuito abierto): siguiente candidato (D4-D6). Todos caidos:
   error claro con los motivos, nunca un resultado vacio (D7).

Cada decision (proveedor elegido y motivo) queda contada y se publica en el
trabajo y en el almacen (`ia_decisiones`), visible en la web.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional

from knowledge_v3.contracts import Provider
from knowledge_v3.extraction.provider_port import (
    ProviderPortError,
    ProviderRequest,
    ProviderReply,
    ProviderUnavailable,
)
from knowledge_v3.providers.carga import EstadoCarga, MonitorDeCarga, SATURADO_MANUAL
from knowledge_v3.providers.policy import TIER_ORDER, RoutingPolicy, Tier

log = logging.getLogger("knowledge_v3.providers.cadena")

# Motivos de DESCARTE (al resolver) — enumerables, nunca texto libre.
INACTIVO = "PROVIDER_INACTIVE"
PRIVADO_SE_QUEDA = "PRIVATE_CONTENT_STAYS_LOCAL"
EXTERNO_APAGADO = "EXTERNAL_DISABLED"
CAPACIDAD_NO_PERMITIDA = "EXTERNAL_CAPABILITY_NOT_ALLOWED"
SIN_CREDENCIAL = "CREDENTIAL_MISSING"
VISIBILIDAD_NO_ADMITIDA = "VISIBILITY_NOT_ALLOWED"
DEMASIADO_GRANDE = "JOB_TOO_LARGE_FOR_PROVIDER"

# Motivos de ENRUTADO (por llamada).
POR_ORDEN = "ELEGIDO_POR_ORDEN"
DERIVADO_POR_CARGA = "DERIVADO_POR_CARGA"
TRAS_FALLO = "RECAMBIO_TRAS_FALLO"
ALTERNATIVA = "ALTERNATIVA_TRAS_FALLO"
CONCURRENCIA = "CONCURRENCIA_COMPLETA"

# Estados del carril (como `jobs.semantica`).
SIN_RESPUESTA = "SIN_RESPUESTA"
PRESUPUESTO_AGOTADO = "PRESUPUESTO_AGOTADO"
LOCAL_BAJO_CARGA = "LOCAL_BAJO_CARGA"

CODIGO_SIN_LOCAL = "IA_RESERVADO_SIN_PROVEEDOR_LOCAL"
CODIGO_BAJO_CARGA_RESERVADO = "IA_LOCAL_BAJO_CARGA_RESERVADO"


class SinProveedorLocal(RuntimeError):
    """Contenido reservado y ningun proveedor LOCAL admisible: no se sale fuera."""

    codigo = CODIGO_SIN_LOCAL


class LocalBajoCargaReservado(RuntimeError):
    """Contenido reservado, local bajo carga y la carga no bajo en la espera."""

    codigo = CODIGO_BAJO_CARGA_RESERVADO


def es_reservado(visibilidad: Optional[str]) -> bool:
    """FAIL-CLOSED: solo `player` y `reference` son publicos; `None` es reservado."""
    from knowledge_v3.proveedores_ia import VISIBILIDADES_PUBLICAS  # noqa: PLC0415

    return visibilidad not in VISIBILIDADES_PUBLICAS


# ===========================================================================
# Resolucion (sin red)
# ===========================================================================


@dataclass(frozen=True)
class Candidato:
    proveedor: Any  # proveedores_ia.Proveedor
    modelo: str
    tier: Tier

    @property
    def remoto(self) -> bool:
        return self.tier is Tier.EXTERNAL

    @property
    def nombre(self) -> str:
        return self.proveedor.nombre


@dataclass(frozen=True)
class Resolucion:
    funcion: str
    reservado: bool
    candidatos: tuple
    descartes: tuple  # ((nombre, motivo), ...)
    politica: RoutingPolicy

    def descartado_por(self, motivo: str) -> list:
        return [n for n, m in self.descartes if m == motivo]


def resolver(configuracion, funcion: str, *, visibilidad: Optional[str],
             tamano_bytes: Optional[int] = None) -> Resolucion:
    """Los candidatos ADMISIBLES de una funcion para un trabajo, en orden."""
    from knowledge_v3.proveedores_ia import FUNCIONES  # noqa: PLC0415
    from knowledge_v3.providers.capability import V3Capability  # noqa: PLC0415

    reservado = es_reservado(visibilidad)
    politica = RoutingPolicy.desde_configuracion(configuracion)
    capacidad = V3Capability(FUNCIONES[funcion]["capacidad"])
    nivel = visibilidad if visibilidad is not None else "secret"
    admitidos, descartes = [], []
    for proveedor, modelo in configuracion.de_funcion(funcion):
        tier = Tier.EXTERNAL if proveedor.remoto else Tier.OLLAMA
        motivo = None
        if not proveedor.activo:
            motivo = INACTIVO
        elif tier is Tier.EXTERNAL and reservado:
            # Antes que la politica y sin parametro que lo cambie: lo reservado
            # no sale aunque el externo este encendido y el local caido.
            motivo = PRIVADO_SE_QUEDA
        elif tier is Tier.EXTERNAL and not politica.external_enabled:
            motivo = EXTERNO_APAGADO
        elif tier is Tier.EXTERNAL and capacidad not in politica.allow_external_for:
            motivo = CAPACIDAD_NO_PERMITIDA
        elif tier is Tier.EXTERNAL and not proveedor.tiene_credencial:
            motivo = SIN_CREDENCIAL
        elif nivel not in proveedor.visibilidades_admitidas():
            motivo = VISIBILIDAD_NO_ADMITIDA
        else:
            maximo_kb = proveedor.opcion("max_kb")
            if maximo_kb and tamano_bytes is not None and tamano_bytes > int(maximo_kb) * 1024:
                motivo = DEMASIADO_GRANDE
        if motivo:
            descartes.append((proveedor.nombre, motivo))
            continue
        admitidos.append(Candidato(proveedor, modelo, tier))
    # Local primero, siempre; dentro de la clase, el orden de la web (estable).
    admitidos.sort(key=lambda c: TIER_ORDER.index(c.tier))
    return Resolucion(funcion, reservado, tuple(admitidos), tuple(descartes), politica)


# ===========================================================================
# Puertos reales por candidato (conectores existentes)
# ===========================================================================

_SEMAFOROS: dict = {}
_SEMAFOROS_LOCK = threading.Lock()


def _semaforo(proveedor) -> threading.BoundedSemaphore:
    """Techo de concurrencia POR PROVEEDOR dentro del proceso."""
    techo = max(1, int(proveedor.opcion("concurrencia") or 1))
    clave = (proveedor.proveedor_id, techo)
    with _SEMAFOROS_LOCK:
        if clave not in _SEMAFOROS:
            _SEMAFOROS[clave] = threading.BoundedSemaphore(techo)
        return _SEMAFOROS[clave]


def _defecto(nombre: str):
    """El defecto del ALMACEN (`proveedores_ia.OPCIONES_POR_DEFECTO`), no otro."""
    from knowledge_v3.proveedores_ia import OPCIONES_POR_DEFECTO  # noqa: PLC0415

    return OPCIONES_POR_DEFECTO[nombre]


def config_ollama(candidato: Candidato, *, techo_s: float):
    """`OllamaConfig` de un candidato local: modelo, plazo y RECURSOS del almacen."""
    from knowledge_v3.extraction.ollama_client import OllamaConfig  # noqa: PLC0415

    proveedor = candidato.proveedor
    hilos = proveedor.opcion("num_thread")
    return OllamaConfig(
        url=proveedor.endpoint.rstrip("/"), model=candidato.modelo,
        timeout=float(min(float(proveedor.opcion("tiempo_max_s") or _defecto("tiempo_max_s")),
                          techo_s)),
        retries=int(proveedor.opcion("reintentos") or 0),
        num_ctx=int(proveedor.opcion("num_ctx") or _defecto("num_ctx")),
        num_thread=int(hilos) if hilos else None,
        keep_alive=str(proveedor.opcion("keep_alive") or "30m"),
    )


def puerto_real(candidato: Candidato, *, techo_s: float, transporte_ollama=None,
                urlopen_remoto=None, env: Optional[dict] = None):
    """El `ProviderPort` de un candidato, con el conector que ya existia."""
    proveedor = candidato.proveedor
    tiempo = float(min(float(proveedor.opcion("tiempo_max_s") or _defecto("tiempo_max_s")),
                       techo_s))
    if not candidato.remoto:
        from knowledge_v3.extraction.ollama_client import OllamaClient  # noqa: PLC0415
        from knowledge_v3.extraction.provider_port import OllamaProviderPort  # noqa: PLC0415

        config = config_ollama(candidato, techo_s=techo_s)
        return OllamaProviderPort(OllamaClient(config=config, transport=transporte_ollama))
    from external_processing.providers.nvidia import NvidiaProcessingProvider  # noqa: PLC0415
    from knowledge_v3.extraction.provider_port import NvidiaProviderPort  # noqa: PLC0415
    from knowledge_v3.proveedores_ia import descifrar_credencial  # noqa: PLC0415

    cliente = NvidiaProcessingProvider(
        Path("."), base_url=proveedor.endpoint,
        # POR DEMANDA: la clave se descifra en el momento de enviar y no se
        # guarda en ningun atributo (misma regla que `registry.get_api_key`).
        api_key_getter=lambda: descifrar_credencial(proveedor, env=env),
        timeout_seconds=int(max(1, tiempo)), chat_model=candidato.modelo,
        urlopen=urlopen_remoto,
    )
    return NvidiaProviderPort(client=cliente, model=candidato.modelo)


# ===========================================================================
# La cadena
# ===========================================================================


#: Fallos de transporte SEGUIDOS de un proveedor que abren SU circuito. Es el
#: umbral de la politica (`RoutingPolicy.circuit_failure_threshold`). Un
#: timeout AISLADO no abre nada: con `qwen2.5:7b` un pico de latencia es
#: normal, y abrir al primero dejaba el resto del documento sin extraer. Un
#: exito pone la cuenta a cero.
UMBRAL_DE_FALLOS_SEGUIDOS = RoutingPolicy().circuit_failure_threshold


@dataclass
class _Salud:
    abierto: Optional[str] = None
    latencia_ewma_s: Optional[float] = None
    fallos_seguidos: int = 0

    def exito(self, latencia_s: float) -> None:
        self.fallos_seguidos = 0
        self.latencia_ewma_s = (latencia_s if self.latencia_ewma_s is None
                                else 0.3 * latencia_s + 0.7 * self.latencia_ewma_s)

    def fallo(self, umbral: int) -> bool:
        """Cuenta un fallo de transporte. `True` si con el se abre el circuito."""
        self.fallos_seguidos += 1
        if self.fallos_seguidos >= max(1, int(umbral)):
            self.abierto = SIN_RESPUESTA
            return True
        return False


@dataclass
class PuertoEnCadena:
    """`ProviderPort` con recambio, derivacion por carga y techo de concurrencia.

    `bloqueo_por_carga=False` (lo fija `jobs.semantica` cuando NO hay ningun
    proveedor externo configurado): la carga del local no BLOQUEA nada. No hay
    a donde derivar, asi que lo reservado no espera ni falla por carga: el
    trabajo se hace en local, mas despacio si hace falta. La carga se sigue
    midiendo y publicando.
    """

    resolucion: Resolucion
    fabrica: Callable[[Candidato], Any]
    presupuesto_s: float = 1e9
    monitor: Optional[MonitorDeCarga] = None
    espera_reservado_s: float = 0.0
    intervalo_espera_s: float = 30.0
    reloj: Callable[[], float] = time.monotonic
    dormir: Callable[[float], None] = time.sleep
    caido: Optional[str] = None
    llamadas: int = 0
    decisiones: Counter = field(default_factory=Counter)
    umbral_de_fallos: int = UMBRAL_DE_FALLOS_SEGUIDOS
    bloqueo_por_carga: bool = True
    _puertos: dict = field(default_factory=dict)
    _salud: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._limite = self.reloj() + max(0.0, float(self.presupuesto_s))
        self.name = "s9k.extraction.port.cadena"
        candidatos = self.resolucion.candidatos
        # Atribucion CONSERVADORA: si un remoto puede contestar, la cadena se
        # declara externa (tope de confianza 0.6 del extractor). Nunca se
        # declara local algo que pudo salir fuera.
        self.provider = (Provider.EXTERNAL if any(c.remoto for c in candidatos)
                         else Provider.OLLAMA)
        self.model = candidatos[0].modelo if candidatos else ""

    # -- utilidades ---------------------------------------------------------
    def _puerto(self, c: Candidato):
        clave = c.proveedor.proveedor_id
        if clave not in self._puertos:
            self._puertos[clave] = self.fabrica(c)
        return self._puertos[clave]

    def _salud_de(self, c: Candidato) -> _Salud:
        return self._salud.setdefault(c.proveedor.proveedor_id, _Salud())

    def latencia_local_s(self) -> Optional[float]:
        """La latencia reciente de los LOCALES: una senal del monitor de carga."""
        valores = [self._salud_de(c).latencia_ewma_s for c in self.resolucion.candidatos
                   if not c.remoto and self._salud_de(c).latencia_ewma_s is not None]
        return max(valores) if valores else None

    def _estado(self) -> EstadoCarga:
        if self.monitor is None:
            return EstadoCarga(False)
        return self.monitor.estado()

    def _anotar(self, c: Optional[Candidato], motivo: str) -> None:
        self.decisiones[(c.nombre if c is not None else "ninguno", motivo)] += 1

    def _restante(self) -> float:
        return self._limite - self.reloj()

    def _orden(self, bajo_carga: bool) -> list:
        from knowledge_v3.proveedores_ia import USO_ALTERNATIVA, USO_BAJO_CARGA  # noqa: PLC0415

        primarios, alternativas = [], []
        for c in self.resolucion.candidatos:
            if c.proveedor.uso == USO_BAJO_CARGA and not bajo_carga:
                continue  # «solo bajo carga»: sin carga, no existe
            (alternativas if c.proveedor.uso == USO_ALTERNATIVA else primarios).append(c)
        return primarios + alternativas

    # -- espera del reservado ----------------------------------------------
    def esperar_si_reservado_bajo_carga(self) -> None:
        """Reservado + local bajo carga: espera espaciada; si no baja, falla.

        Sin ningun externo configurado (`bloqueo_por_carga=False`) no espera ni
        falla: no hay alternativa a la que esperar, y el local hace el trabajo.
        """
        if not self.resolucion.reservado or not self.bloqueo_por_carga:
            return
        estado = self._estado()
        restante = min(float(self.espera_reservado_s), max(0.0, self._restante()))
        while self._local_cargado(estado) and restante > 0:
            pausa = min(self.intervalo_espera_s, restante)
            self.dormir(pausa)
            restante -= pausa
            if self.monitor is not None:
                self.monitor.olvidar()
            estado = self._estado()
        if self._local_cargado(estado):
            self.caido = LOCAL_BAJO_CARGA
            self._anotar(None, CODIGO_BAJO_CARGA_RESERVADO)
            raise LocalBajoCargaReservado(
                "contenido reservado y el servidor local sigue bajo carga: no se "
                "envia fuera; se reintentara mas tarde")

    def _local_cargado(self, estado: EstadoCarga) -> bool:
        locales = [c for c in self.resolucion.candidatos if not c.remoto]
        if not locales:
            return False
        return estado.bajo_carga or all(c.proveedor.saturado for c in locales)

    # -- ProviderPort -------------------------------------------------------
    def complete_json(self, request: ProviderRequest) -> ProviderReply:
        if self.caido is not None:
            raise ProviderUnavailable(f"circuito abierto ({self.caido})")
        if self._restante() <= 0:
            self.caido = PRESUPUESTO_AGOTADO
            raise ProviderUnavailable("presupuesto de tiempo del extractor semantico agotado")
        estado = self._estado()
        bajo_carga = estado.bajo_carga
        if (self.bloqueo_por_carga and self.resolucion.reservado
                and self._local_cargado(estado)):
            try:
                self.esperar_si_reservado_bajo_carga()
            except LocalBajoCargaReservado as exc:
                raise ProviderUnavailable(f"{CODIGO_BAJO_CARGA_RESERVADO}: {exc}") from None
            bajo_carga = self._estado().bajo_carga
        orden = self._orden(bajo_carga)
        fallos: list = []
        #: Llamadas que SI se hicieron y fallaron en un candidato anterior: son
        #: coste de esta peticion aunque conteste otro.
        gastadas: list = []
        hubo_fallo = False
        for i, c in enumerate(orden):
            salud = self._salud_de(c)
            if salud.abierto is not None:
                fallos.append(f"{c.nombre}({salud.abierto})")
                hubo_fallo = True
                continue
            despues = [d for d in orden[i + 1:] if self._salud_de(d).abierto is None]
            # DERIVACION PREVENTIVA: local bajo carga (o marcado saturado en la
            # web) y contenido PUBLICO con un siguiente permitido -> se salta.
            # Lo reservado no tiene remotos en `orden`: nunca llega aqui con uno.
            cargado = not c.remoto and (bajo_carga or c.proveedor.saturado)
            if cargado and not self.resolucion.reservado and any(d.remoto for d in despues):
                self._anotar(c, SATURADO_MANUAL if c.proveedor.saturado and not bajo_carga
                             else DERIVADO_POR_CARGA)
                continue
            semaforo = _semaforo(c.proveedor)
            if not semaforo.acquire(blocking=False):
                if despues and not self.resolucion.reservado:
                    self._anotar(c, CONCURRENCIA)
                    continue
                if not semaforo.acquire(timeout=max(0.0, self._restante())):
                    fallos.append(f"{c.nombre}({CONCURRENCIA})")
                    continue
            try:
                restante = self._restante()
                if restante <= 0:
                    self.caido = PRESUPUESTO_AGOTADO
                    raise ProviderUnavailable(
                        "presupuesto de tiempo del extractor semantico agotado")
                inicio = self.reloj()
                try:
                    puerto = self._puerto(c)
                    cliente = getattr(puerto, "_client", None)
                    if c.remoto and cliente is not None:
                        # El plazo de cada llamada no supera lo que queda.
                        cliente.timeout_seconds = int(max(1, min(
                            float(c.proveedor.opcion("tiempo_max_s") or 180), restante)))
                        _bloquear_secretos(cliente, request)
                    self.llamadas += 1
                    reply = puerto.complete_json(request)
                except ProviderUnavailable as exc:
                    # UN FALLO AISLADO NO ABRE EL CIRCUITO: se cuenta, y solo
                    # `umbral_de_fallos` seguidos lo abren. ESTA peticion pasa
                    # al siguiente candidato igual (recambio).
                    abierto = salud.fallo(self.umbral_de_fallos)
                    hubo_fallo = True
                    fallos.append(f"{c.nombre}({type(exc).__name__})")
                    gastadas.extend(exc.llamadas)
                    log.warning("proveedor %s sin respuesta (%s seguidos%s); se prueba "
                                "el siguiente", c.nombre, salud.fallos_seguidos,
                                ", circuito abierto" if abierto else "")
                    continue
                salud.exito(max(0.0, self.reloj() - inicio))
            finally:
                semaforo.release()
            motivo = (ALTERNATIVA if hubo_fallo and _es_alternativa(c) else
                      TRAS_FALLO if hubo_fallo else
                      DERIVADO_POR_CARGA if c.remoto and bajo_carga else POR_ORDEN)
            self._anotar(c, motivo)
            if gastadas:
                reply = replace(reply, llamadas=tuple(gastadas) + tuple(reply.llamadas))
            return reply
        # D7: todos caidos (o sin candidato utilizable): error CLARO, nunca vacio.
        # La CADENA solo se da por caida cuando TODOS sus circuitos estan
        # abiertos (o no hay candidatos): una peticion que falla con circuitos
        # aun cerrados es un fallo de ESTA peticion, y la siguiente lo vuelve a
        # intentar.
        if self.caido is None and all(self._salud_de(c).abierto is not None
                                      for c in self.resolucion.candidatos):
            self.caido = SIN_RESPUESTA
        self._anotar(None, "TODOS_LOS_PROVEEDORES_FALLARON")
        raise ProviderUnavailable(
            "TODOS_LOS_PROVEEDORES_FALLARON: " + (", ".join(fallos) or "sin candidatos"),
            llamadas=gastadas)

    def declaracion(self) -> dict:
        return {
            "funcion": self.resolucion.funcion,
            "reservado": self.resolucion.reservado,
            "candidatos": [f"{c.nombre} ({'remoto' if c.remoto else 'local'})"
                           for c in self.resolucion.candidatos],
            "descartados": [f"{n}: {m}" for n, m in self.resolucion.descartes],
            "llamadas": self.llamadas,
            "disponible": self.caido is None,
            "motivo": self.caido,
        }

    def decisiones_publicables(self) -> dict:
        """`{"proveedor · motivo": veces}`: lo que pinta el acuse del panel."""
        return {f"{n} · {m}": v for (n, m), v in sorted(self.decisiones.items())}


def _es_alternativa(c: Candidato) -> bool:
    from knowledge_v3.proveedores_ia import USO_ALTERNATIVA  # noqa: PLC0415

    return c.proveedor.uso == USO_ALTERNATIVA


def _bloquear_secretos(cliente, request: ProviderRequest) -> None:
    """Guarda de `external_ai.security` ANTES de que salga un byte a un remoto."""
    comprobar = getattr(cliente, "_assert_safe_to_send", None)
    if comprobar is None:
        return
    try:
        comprobar({"system": request.system, "text": request.prompt})
    except Exception as exc:  # noqa: BLE001 - bloqueado = no se envia
        raise ProviderUnavailable(f"envio bloqueado ({type(exc).__name__})") from None


__all__ = [
    "ALTERNATIVA", "CODIGO_BAJO_CARGA_RESERVADO", "CODIGO_SIN_LOCAL", "CONCURRENCIA",
    "UMBRAL_DE_FALLOS_SEGUIDOS",
    "Candidato", "DERIVADO_POR_CARGA", "LocalBajoCargaReservado", "POR_ORDEN",
    "PuertoEnCadena", "Resolucion", "SinProveedorLocal", "TRAS_FALLO", "es_reservado",
    "puerto_real", "resolver",
]
