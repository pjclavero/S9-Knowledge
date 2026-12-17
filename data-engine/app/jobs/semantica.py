# -*- coding: utf-8 -*-
"""El carril SEMANTICO de la ingesta real: Ollama, opcional, acotado y declarado.

QUE CIERRA
----------
El extractor semantico (`knowledge_v3.extraction.semantic`, medido en
`docs/v3/12`) solo estaba cableado en el BENCHMARK (`pipeline.runner`). La
ingesta del producto (`jobs/handlers/ingest_v3.py` -> `run_ingest`) no le
pasaba nunca un cliente, asi que un juego sin glosario daba, medido en el
host, 100 episodios y 0 menciones: el determinista solo conoce el glosario
(D-6).

COMO SE ACTIVA
--------------
Solo si el entorno del worker declara `S9K_OLLAMA_URL` (con, opcionalmente,
`S9K_OLLAMA_MODEL`, `S9K_OLLAMA_TIMEOUT` y `S9K_OLLAMA_RETRIES`, las mismas
variables que ya lee `OllamaConfig.from_env`). Sin la variable no se construye
nada y la corrida es exactamente la de siempre.

POLITICA DE PROVEEDORES (N-1)
-----------------------------
Ollama es el tier `OLLAMA` de `providers/policy.py`: LLM LOCAL, permitido sin
interruptor (el que esta apagado por defecto es el EXTERNO, y este carril no
lo usa nunca). El plazo de cada llamada no supera el que la politica fija para
ese tier (`RoutingPolicy.timeout_for(Tier.OLLAMA)`). Todo lo que el extractor
propone lleva `provider_trace` con proveedor y modelo, y sale con
`force_review`: va a revision humana, nunca a escritura.

QUE PASA SI OLLAMA NO CONTESTA
------------------------------
Ni se cuelga el trabajo ni se publica un cero mudo:

* CIRCUITO. `UMBRAL_DE_FALLOS_SEGUIDOS` fallos de transporte SEGUIDOS (caido,
  sin respuesta en plazo, respuesta que no es de Ollama) ABREN el circuito: los
  episodios siguientes no vuelven a llamar. Un timeout AISLADO no lo abre (un
  pico de latencia de `qwen2.5:7b` es normal: se han medido 589 s) y un exito
  pone la cuenta a cero. Sin circuito, un Ollama caido costaria `timeout x
  reintentos` POR EPISODIO; con el, como mucho el umbral.
* PRESUPUESTO. Las llamadas tienen un presupuesto de tiempo de PARED que es
  CASI TODO el plazo del trabajo (`FRACCION_DEL_PLAZO` de
  `S9K_INGEST_MAX_SECONDS`, 7200 s por defecto); cada llamada se acota a lo
  que quede. Agotado, el circuito se abre y el determinista, el motor y la
  cola de revision siguen con el resto del plazo. Con escritura progresiva
  (`knowledge_v3.pipeline.por_lotes`) el trabajo ademas deja de empezar
  fragmentos que no le daria tiempo a terminar y se CONTINUA en otro trabajo.
* DECLARADO. Cada episodio sin respuesta deja su diagnostico
  `PROVIDER_UNAVAILABLE`, el informe lo convierte en `OLLAMA_NO_DISPONIBLE` y
  el acuse del panel lo pinta. Este modulo lo dice ademas en
  `declaracion()`.

Todas las llamadas corren DENTRO del proceso hijo de `jobs/limites.py`: el
plazo del trabajo las mata con el resto si algo se escapa a lo de arriba, y la
cancelacion (cooperativa en este worker) descarta su resultado igual que el
de cualquier otra parte de la corrida.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Optional

from knowledge_v3.extraction import ollama_client as _oc
from knowledge_v3.extraction.ollama_client import (
    OLLAMA_URL_ENV_VAR,
    OllamaClient,
    OllamaConfig,
    OllamaModeloEnCarga,
    OllamaNoEnviada,
    OllamaTimeout,
    OllamaUnavailable,
)
from knowledge_v3.providers.policy import RoutingPolicy, Tier

log = logging.getLogger("jobs.semantica")

#: Fraccion del plazo del trabajo que pueden gastar las llamadas a Ollama. Era
#: 0,5: la mitad de cada trabajo se reservaba para lo que no depende del LLM,
#: que en la practica (normalizar, determinista, motor, exportar) son segundos
#: o pocos minutos. Con el LLM como cuello de botella (100-190 s por fragmento)
#: esa mitad se tiraba. 0,9 deja el 10 % (720 s con 7200 s) para el resto.
FRACCION_DEL_PLAZO = 0.9

#: Fallos de transporte SEGUIDOS que abren el circuito (el de la politica).
UMBRAL_DE_FALLOS_SEGUIDOS = RoutingPolicy().circuit_failure_threshold

#: CARGA EN FRIO. Lo mas que una corrida espera, EN TOTAL, a que Ollama termine
#: de cargar el modelo en memoria (acotado ademas por su presupuesto). Medido en
#: produccion: con el disco del hipervisor ocupado la carga paso de 20 minutos,
#: y Ollama aborta una carga a los 5 (`OLLAMA_LOAD_TIMEOUT`): se vuelve a pedir.
ESPERA_DE_CARGA_MAX_S = 2400.0
#: Cada cuanto se vuelve a mirar `/api/ps` mientras se espera.
SONDEO_DE_CARGA_S = 15.0

#: Motivos (codigos) por los que el circuito queda abierto.
SIN_RESPUESTA = "SIN_RESPUESTA"
PRESUPUESTO_AGOTADO = "PRESUPUESTO_AGOTADO"


def _techo_de_la_politica() -> float:
    """El plazo maximo por llamada que la politica fija para el tier OLLAMA."""
    try:
        politica = RoutingPolicy.from_env()
    except (TypeError, ValueError):
        # Una variable del carril EXTERNO mal escrita no apaga este: se usan
        # los plazos por defecto de la politica, que son los mismos.
        politica = RoutingPolicy()
    return float(politica.timeout_for(Tier.OLLAMA))


class CarrilSemantico:
    """El cliente de Ollama de UNA corrida, con circuito y presupuesto."""

    def __init__(
        self,
        config: OllamaConfig,
        *,
        presupuesto_s: float,
        transporte: Optional[Callable[[str, dict, float], dict]] = None,
        reloj: Callable[[], float] = time.monotonic,
        techo_por_llamada_s: Optional[float] = None,
        umbral_de_fallos: int = UMBRAL_DE_FALLOS_SEGUIDOS,
        modelo_cargado: Optional[Callable[[], Optional[bool]]] = None,
        dormir: Callable[[float], None] = time.sleep,
        espera_de_carga_max_s: float = ESPERA_DE_CARGA_MAX_S,
    ) -> None:
        self.config = config
        # El transporte REAL se busca en el modulo al construir, no al
        # importar: es el unico punto que abre un socket.
        self._base = transporte or _oc._urllib_transport
        self._reloj = reloj
        self._limite = reloj() + max(0.0, float(presupuesto_s))
        self._techo = float(techo_por_llamada_s if techo_por_llamada_s is not None
                            else _techo_de_la_politica())
        self._umbral = max(1, int(umbral_de_fallos))
        #: `None` = circuito cerrado (Ollama contesta). Si no, el motivo.
        self.caido: Optional[str] = None
        self.llamadas = 0
        #: Fallos de transporte seguidos (un exito la pone a cero).
        self.fallos_seguidos = 0
        # CARGA EN FRIO: `/api/ps` dice si el modelo esta en memoria. Con un
        # transporte inyectado (pruebas) no se mira nada salvo que se inyecte
        # tambien quien lo diga: `None` = no se sabe, y entonces nada cambia.
        if modelo_cargado is None and transporte is None:
            def modelo_cargado() -> Optional[bool]:
                from knowledge_v3.providers import carga  # noqa: PLC0415

                return carga.modelo_cargado_en_ollama(config.url, config.model)
        self._modelo_cargado = modelo_cargado
        self._dormir = dormir
        self._espera_restante = max(0.0, float(espera_de_carga_max_s))
        #: Veces que se espero a la carga del modelo, y cuanto.
        self.esperas_de_carga = 0
        self.espera_de_carga_ms = 0
        self.cliente = OllamaClient(config=config, transport=self._transporte)

    def _cargado(self) -> Optional[bool]:
        if self._modelo_cargado is None:
            return None
        try:
            return self._modelo_cargado()
        except Exception:  # noqa: BLE001 - una senal que no se mide no decide nada
            return None

    def _esperar_carga(self, url: str, payload: dict) -> Optional[tuple]:
        """Si `/api/ps` dice que el modelo NO esta en memoria, lo carga y espera.

        Devuelve `(ms esperados, cargado)`, o `None` si no hacia falta o no se
        sabe (sin `/api/ps` no se espera: lo de siempre). La carga se pide con
        la API nativa (`/api/generate` sin prompt, con el mismo `num_ctx` y
        `keep_alive`: otro `num_ctx` la repetiria). Si Ollama la aborta, se
        vuelve a pedir; el disco ya ha leido parte del modelo.
        """
        if not str(url).endswith("/api/generate"):
            return None
        if self._espera_restante <= 0 or self._cargado() is not False:
            return None
        inicio = self._reloj()
        fin = inicio + min(self._espera_restante, max(0.0, self._limite - inicio))
        opciones = payload.get("options") if isinstance(payload.get("options"), dict) else {}
        carga = {"model": payload.get("model"), "stream": False,
                 "options": {k: opciones[k] for k in ("num_ctx", "num_thread")
                             if k in opciones}}
        if payload.get("keep_alive") is not None:
            carga["keep_alive"] = payload["keep_alive"]
        log.warning("extractor semantico: el modelo no esta en memoria; se espera a "
                    "que Ollama lo cargue (hasta %.0f s)", fin - inicio)
        cargado = False
        while self._reloj() < fin:
            try:
                self._base(url, carga, max(1.0, fin - self._reloj()))
            except Exception:  # noqa: BLE001 - p. ej. Ollama aborta la carga: se repite
                pass
            if self._cargado():
                cargado = True
                break
            self._dormir(max(0.0, min(SONDEO_DE_CARGA_S, fin - self._reloj())))
        esperado = max(0.0, self._reloj() - inicio)
        self._espera_restante = max(0.0, self._espera_restante - esperado)
        self.esperas_de_carga += 1
        self.espera_de_carga_ms += int(esperado * 1000)
        log.warning("extractor semantico: espera de carga de %.0f s (%s)", esperado,
                    "cargado" if cargado else "sin cargar")
        return int(esperado * 1000), cargado

    def _transporte(self, url: str, payload: dict, timeout: float) -> dict:
        if self.caido is not None:
            raise OllamaNoEnviada(f"circuito abierto ({self.caido})")
        restante = self._limite - self._reloj()
        if restante <= 0:
            self.caido = PRESUPUESTO_AGOTADO
            log.warning("extractor semantico: presupuesto de tiempo agotado; "
                        "el resto de la fuente sigue solo con el determinista")
            raise OllamaNoEnviada("presupuesto de tiempo del extractor semantico agotado")
        # ANTES de enviar: si el modelo no esta en memoria, la llamada gastaria
        # su plazo entero esperando a la carga y el episodio se perderia.
        previa = self._esperar_carga(url, payload)
        restante = self._limite - self._reloj()
        if restante <= 0:
            self.caido = PRESUPUESTO_AGOTADO
            raise OllamaNoEnviada("presupuesto agotado esperando a que se cargara el modelo")
        self.llamadas += 1
        try:
            respuesta = self._base(url, payload, min(float(timeout), self._techo, restante))
        except Exception as exc:  # noqa: BLE001 - todo fallo de transporte CUENTA
            # ¿Fallo porque el modelo se estaba cargando? Si `/api/ps` dice que
            # no esta en memoria, se espera a la carga y la peticion se repite
            # (`OllamaModeloEnCarga`): no cuenta como fallo de Ollama. Con el
            # modelo cargado, o sin saberlo, todo sigue como siempre.
            espera = self._esperar_carga(url, payload)
            if espera is not None and espera[1]:
                fallo = OllamaModeloEnCarga(
                    f"el modelo se estaba cargando ({type(exc).__name__}); ya esta en memoria")
                fallo.espera_ms = espera[0]
                raise fallo from None
            self.fallos_seguidos += 1
            if self.fallos_seguidos >= self._umbral:
                self.caido = SIN_RESPUESTA
                log.warning("extractor semantico: Ollama no contesta (%s, %s fallos "
                            "seguidos); se abre el circuito y la corrida sigue con el "
                            "determinista", type(exc).__name__, self.fallos_seguidos)
            else:
                # UN FALLO AISLADO NO ABRE EL CIRCUITO: se reintenta (si el
                # cliente tiene reintentos) o pasa al episodio siguiente.
                log.warning("extractor semantico: Ollama no contesto esta llamada (%s, "
                            "%s de %s seguidos); el circuito sigue cerrado",
                            type(exc).__name__, self.fallos_seguidos, self._umbral)
            raise (OllamaTimeout if _oc.es_timeout(exc) else OllamaUnavailable)(
                f"sin respuesta de {_oc.redact_url(url)}: {type(exc).__name__}") from None
        self.fallos_seguidos = 0
        if previa is not None and isinstance(respuesta, dict):
            respuesta = {**respuesta, _oc.CAMPO_ESPERA_DE_CARGA: previa[0]}
        return respuesta

    def declaracion(self) -> dict:
        """Lo que el acuse publica: quien, con que modelo, y si contesto."""
        return {
            "proveedor": "ollama",
            "politica": "LLM local (tier OLLAMA): permitido; el externo no se usa",
            "modelo": self.config.model,
            "llamadas": self.llamadas,
            "disponible": self.caido is None,
            "motivo": self.caido,
        }


def carril_desde_entorno(*, presupuesto_s: float,
                         env: Optional[dict] = None) -> Optional[CarrilSemantico]:
    """El carril, si el worker declara `S9K_OLLAMA_URL`; si no, `None` (lo de siempre)."""
    entorno = os.environ if env is None else env
    if not str(entorno.get(OLLAMA_URL_ENV_VAR) or "").strip():
        return None
    if env is None:
        config = OllamaConfig.from_env()
    else:
        config = OllamaConfig(
            url=str(env[OLLAMA_URL_ENV_VAR]).strip().rstrip("/"),
            model=str(env.get("S9K_OLLAMA_MODEL") or _oc.DEFAULT_OLLAMA_MODEL),
            timeout=_num(env.get("S9K_OLLAMA_TIMEOUT"), _oc.DEFAULT_TIMEOUT, float),
            retries=_num(env.get("S9K_OLLAMA_RETRIES"), 1, int),
        )
    log.info("extractor semantico activo: ollama, modelo %s, %s", config.model,
             config.safe_url())
    return CarrilSemantico(config, presupuesto_s=presupuesto_s)


def _num(crudo: Any, defecto, tipo):
    try:
        return tipo(crudo) if crudo not in (None, "") else defecto
    except (TypeError, ValueError):
        return defecto


# ===========================================================================
# ENCARGO D: el carril sale del ALMACEN de proveedores, no de `worker.env`
# ===========================================================================
#
# `carril_para_la_ingesta` es lo que llama la ingesta del producto. Lee la
# configuracion que la web guarda (`knowledge_v3.proveedores_ia`), sembrada UNA
# vez desde `S9K_OLLAMA_*` si nunca se configuro (D10), y monta la cadena de la
# funcion `extraccion` (`knowledge_v3.providers.cadena`): varios proveedores con
# orden, recambio, opciones de recursos, techo de concurrencia, derivacion
# preventiva por carga y la marca de RESERVADO, que llega hasta el resolver.
# `carril_desde_entorno` se conserva tal cual para quien lo llame a mano.


class CarrilMultiproveedor:
    """La cadena de UNA corrida, con la misma cara que `CarrilSemantico`."""

    def __init__(self, cadena, *, almacen=None, estado_inicial=None) -> None:
        self.cadena = cadena
        #: Lo que viaja a `run_ingest` como `ollama_client`: un `ProviderPort`
        #: (`complete_json`), que el pipeline acepta tal cual.
        self.cliente = cadena
        self.almacen = almacen
        self.estado_inicial = estado_inicial

    @property
    def caido(self) -> Optional[str]:
        return self.cadena.caido

    @property
    def llamadas(self) -> int:
        return self.cadena.llamadas

    def declaracion(self) -> dict:
        datos = self.cadena.declaracion()
        hay_remoto = any("(remoto)" in c for c in datos["candidatos"])
        return {
            # «ollama» si toda la cadena es local (lo de siempre); si un remoto
            # puede contestar, se dice.
            "proveedor": "ollama + remoto" if hay_remoto else "ollama",
            "politica": ("local primero; remoto solo con contenido no reservado y la "
                         "politica de externos encendida en la web" if hay_remoto else
                         "solo proveedores locales"),
            "modelo": self.cadena.model,
            "llamadas": self.cadena.llamadas,
            "disponible": self.cadena.caido is None,
            "motivo": self.cadena.caido,
            "reservado": datos["reservado"],
            "candidatos": ", ".join(datos["candidatos"]) or "ninguno",
            "carga_al_empezar": ", ".join((self.estado_inicial or {}).get("motivos") or [])
            or "sin carga",
        }

    def decisiones(self) -> dict:
        return self.cadena.decisiones_publicables()

    def registrar(self, trabajo: Optional[str]) -> None:
        """Deja cada decision en el almacen (visible en la web). Nunca tumba nada."""
        if self.almacen is None:
            return
        filas = [{"funcion": "extraccion", "proveedor": None if n == "ninguno" else n,
                  "motivo": f"{m} x{v}", "reservado": self.cadena.resolucion.reservado}
                 for (n, m), v in sorted(self.cadena.decisiones.items())]
        try:
            self.almacen.registrar_decisiones(trabajo, filas)
            monitor = self.cadena.monitor
            if monitor is not None and monitor._ultimo is not None:
                self.almacen.guardar_estado_carga(monitor._ultimo.to_dict())
        except Exception:  # noqa: BLE001 - registrar no puede cambiar el desenlace
            log.warning("no se pudieron registrar las decisiones de enrutado", exc_info=True)


def hay_externo_configurado(configuracion) -> bool:
    """¿Hay algun proveedor REMOTO activo asignado a la extraccion?

    Es la condicion de la que depende que la carga pueda BLOQUEAR al local: si
    no hay ninguno, no hay alternativa a la que derivar o por la que esperar.
    Se mira la CONFIGURACION (lo que el operador dio de alta), no la
    resolucion de este trabajo: un remoto apagado por la politica o descartado
    por reservado sigue siendo un externo configurado, y con el se conserva el
    comportamiento de siempre (lo reservado espera y, si no baja, falla).
    """
    return any(getattr(p, "remoto", False) and getattr(p, "activo", False)
               for p, _modelo in configuracion.de_funcion("extraccion"))


def _cola_pendiente() -> Optional[int]:
    try:
        from jobs import job_store  # noqa: PLC0415

        cuentas = job_store.get_counts_by_status(db_path=job_store.resolve_db_path())
        return int(cuentas.get("pending", 0)) + int(cuentas.get("ready", 0))
    except Exception:  # noqa: BLE001 - una senal que no se mide no decide
        return None


def carril_para_la_ingesta(*, presupuesto_s: float, visibilidad: Optional[str],
                           tamano_bytes: Optional[int] = None,
                           env: Optional[dict] = None, almacen=None,
                           medir=None, fabrica=None,
                           dormir: Callable[[float], None] = time.sleep):
    """El carril semantico de UN trabajo, o `None` si no hay proveedor alguno.

    Levanta `cadena.SinProveedorLocal` si el contenido es RESERVADO y no queda
    ningun proveedor local admisible, y `cadena.LocalBajoCargaReservado` si el
    local sigue bajo carga tras la espera: lo reservado NUNCA se degrada a la
    nube. Con contenido publico, un local bajo carga deriva al siguiente
    permitido (si la web enciende los externos).

    SOLO OLLAMA (ningun proveedor externo configurado y activo para la
    extraccion): la carga NO bloquea el local. No hay espera preventiva ni
    `LocalBajoCargaReservado`: no hay a donde derivar, asi que el trabajo se
    hace en local, mas despacio si hace falta (orden del operador). La carga se
    sigue midiendo y publicando en el acuse.
    """
    from knowledge_v3 import proveedores_ia as pia  # noqa: PLC0415
    from knowledge_v3.providers import cadena as cad  # noqa: PLC0415
    from knowledge_v3.providers import carga  # noqa: PLC0415

    configuracion, alm = pia.configuracion_para_el_worker(env, almacen)
    if not configuracion.de_funcion("extraccion"):
        return None
    resolucion = cad.resolver(configuracion, "extraccion", visibilidad=visibilidad,
                              tamano_bytes=tamano_bytes)
    if not resolucion.candidatos:
        if resolucion.reservado and resolucion.descartado_por(cad.PRIVADO_SE_QUEDA):
            raise cad.SinProveedorLocal(
                "contenido reservado y ningun proveedor local admisible")
        log.warning("extractor semantico: ningun proveedor admisible (%s)",
                    ", ".join(f"{n}: {m}" for n, m in resolucion.descartes))
        return None
    if resolucion.reservado and not any(not c.remoto for c in resolucion.candidatos):
        raise cad.SinProveedorLocal("contenido reservado y ningun proveedor local admisible")

    techos = RoutingPolicy.desde_configuracion(configuracion)
    holder: dict = {}

    def _fabrica(c):
        from knowledge_v3.extraction.provider_port import OllamaProviderPort  # noqa: PLC0415

        techo = float(techos.timeout_for(c.tier))
        if c.remoto:
            return cad.puerto_real(c, techo_s=techo, env=env)
        # LOCAL: el MISMO `CarrilSemantico` de siempre (circuito al primer fallo
        # de transporte, presupuesto de pared y techo de la politica), ahora con
        # la configuracion del almacen (modelo y recursos). Su presupuesto es lo
        # que le queda a la cadena cuando se usa por primera vez.
        restante = holder["cadena"]._restante() if "cadena" in holder else presupuesto_s
        carril_local = CarrilSemantico(cad.config_ollama(c, techo_s=techo),
                                       presupuesto_s=max(0.0, restante),
                                       techo_por_llamada_s=techo)
        return OllamaProviderPort(carril_local.cliente)

    primer_local = next((c for c in resolucion.candidatos if not c.remoto), None)

    def _modelo_cargado() -> Optional[bool]:
        if primer_local is None:
            return None
        return carga.modelo_cargado_en_ollama(primer_local.proveedor.endpoint,
                                              primer_local.modelo)

    monitor = carga.MonitorDeCarga(
        umbrales=dict(configuracion.umbrales),
        medir=medir or carga.medidor_del_sistema(
            latencia=lambda: holder["cadena"].latencia_local_s() if "cadena" in holder
            else (configuracion.estado_carga.get("senales") or {}).get("latencia_s"),
            cola=_cola_pendiente,
            modelo_cargado=_modelo_cargado,
            paginas=carga.paginas_estimadas(tamano_bytes)),
        anterior=configuracion.estado_carga or None,
    )
    hay_externo = hay_externo_configurado(configuracion)
    cadena = cad.PuertoEnCadena(
        resolucion=resolucion, fabrica=fabrica or _fabrica, presupuesto_s=presupuesto_s,
        monitor=monitor,
        espera_reservado_s=(min(float(configuracion.umbral("espera_reservado_s") or 0),
                                max(0.0, float(presupuesto_s) * 0.25))
                            if hay_externo else 0.0),
        dormir=dormir,
        bloqueo_por_carga=hay_externo,
    )
    holder["cadena"] = cadena
    estado = monitor.estado()
    carril = CarrilMultiproveedor(cadena, almacen=alm, estado_inicial=estado.to_dict())
    # PREVENTIVO: lo reservado no empieza contra un local bajo carga; espera y,
    # si no baja, el trabajo falla con su codigo (reintentable mas tarde).
    try:
        cadena.esperar_si_reservado_bajo_carga()
    except cad.LocalBajoCargaReservado:
        carril.registrar(None)
        raise
    log.info("extractor semantico activo: %s (reservado=%s, carga=%s)",
             ", ".join(c.nombre for c in resolucion.candidatos), resolucion.reservado,
             ",".join(estado.motivos) or "no")
    return carril


__all__ = [
    "FRACCION_DEL_PLAZO", "PRESUPUESTO_AGOTADO", "SIN_RESPUESTA", "CarrilMultiproveedor",
    "CarrilSemantico", "UMBRAL_DE_FALLOS_SEGUIDOS", "carril_desde_entorno",
    "carril_para_la_ingesta", "hay_externo_configurado",
]
