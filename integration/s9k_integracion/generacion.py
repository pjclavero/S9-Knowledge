"""Proveedor generativo Ollama local (`GenerativeModel` del contrato).

Adaptado de `legacy/v3/data-engine/app/external_processing/providers/ollama.py@v3-archivada`
(`OllamaProcessingProvider._post` y `chat_json`): API nativa `/api/chat`, sin
endpoint por defecto (la dirección del servidor es configuración del despliegue y
nunca se versiona), transporte sin redirecciones y con tope de bytes y de tiempo.

Cambios respecto a la V3:

- implementa `GenerativeModel.generate(GenerationRequest) -> GenerationResult`;
- aplica `puede_enviar` antes de cualquier llamada;
- `num_ctx` es obligatorio y explícito (la V3 no lo fijaba y el servidor
  decidía el contexto efectivo);
- `finish_reason` honesto: `length` si el servidor cortó la salida, `error`
  ante fallo de red, salida vacía, JSON inválido cuando se pidió esquema o
  posible truncado de la entrada; nunca `stop` para algo incompleto;
- concurrencia global por servidor (un semáforo compartido por todas las
  instancias que apuntan al mismo servidor: generación y verificación);
- sin reintentos propios: los reintentos de transporte, si se configuran, los
  hace una sola capa (`trazas.ProveedorTrazado`), para no anidarlos;
- conserva las duraciones crudas de Ollama (`ultima_metrica`): la inferencia
  es `prompt_eval_duration + eval_duration` y la carga (`load_duration`) va
  aparte, que es lo que cuenta el presupuesto de inferencia;
- `plazo_maximo_s` permite acotar una llamada al presupuesto restante.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from s9k_contrato.comun import ModelRef, Usage
from s9k_contrato.proveedores import (
    Capability,
    FinishReason,
    GenerationRequest,
    GenerationResult,
    ProviderConfig,
    ProviderKind,
    puede_enviar,
)

from .errores import DestinoNoPermitido, EntradaDemasiadoLarga, EnvioNoPermitido, ErrorIntegracion, ParadaFinal, ProveedorNoDisponible
from .http_seguro import abrir_local, leer_acotado
from .politica import PoliticaSalida
from . import vigilancia as _vig
from .vigilancia import PAUSA_S, esperar_guarda

#: Modo de carga única (`S9K_CARGA_UNICA=1`): el modelo lo carga otro; este proceso no puede provocar una carga.
VARIABLE_CARGA_UNICA = "S9K_CARGA_UNICA"
#: Pausa total máxima por denegación de la guarda en carga única; después, parada final.
PAUSA_GUARDA_MAX_S = 20 * 60.0
_PAUSA_GUARDA = {"acumulada_s": 0.0}


class ErrorServidor(ProveedorNoDisponible):
    """Ollama respondió 5xx."""


def carga_unica() -> bool:
    return os.environ.get(VARIABLE_CARGA_UNICA) == "1"


class SinConexion(ProveedorNoDisponible):
    """Ollama no acepta o corta la conexión: se pausa y se repite la petición (no es un fallo de la llamada)."""

MAX_RESPUESTA_BYTES = 4 * 1024 * 1024
#: `/api/tags` no ejecuta nada: plazo propio y corto, y unos pocos reintentos (solo de esa consulta).
PLAZO_ETIQUETAS_S = 10.0
PAUSAS_ETIQUETAS_S = (1.0, 2.0)

#: Un Ollama propio puede reenviar la petición a ollama.com. Se reconoce por el nombre del modelo (`x:cloud`,
#: `x:120b-cloud`) y, si se le puso otro nombre, porque la API lo declara: `remote_model` y `remote_host` en
#: `/api/tags` (docs.ollama.com/api/tags) y en la respuesta de `/api/chat` (api/types.go del proyecto).
_NOMBRE_EN_LA_NUBE = re.compile(r"[:/-]cloud$", re.IGNORECASE)
_MOTIVO_NUBE = "ese modelo se ejecuta en la nube aunque el servidor sea propio: no es un proveedor local"


def exigir_nombre_local(modelo: str) -> None:
    if _NOMBRE_EN_LA_NUBE.search(modelo.strip()):
        raise DestinoNoPermitido(_MOTIVO_NUBE)


def exigir_modelo_local(modelo: str, etiquetas: Any) -> None:
    """`etiquetas`: respuesta de `/api/tags`. Falla cerrado si no tiene la forma esperada o si el modelo no
    figura en ella con ese mismo nombre. La única equivalencia es la etiqueta implícita (`x` = `x:latest`):
    Ollama entiende otras formas de escribir un nombre (`library/x`), y por ellas se colaría un alias remoto."""
    def norma(x: Any) -> str:
        t = x if isinstance(x, str) else ""
        return t if not t or ":" in t.rsplit("/", 1)[-1] else f"{t}:latest"
    exigir_nombre_local(modelo)
    lista = etiquetas.get("models") if isinstance(etiquetas, dict) else None
    if not isinstance(lista, list) or not all(isinstance(m, dict) for m in lista):
        raise ErrorIntegracion("Ollama no dice qué modelos tiene", codigo="respuesta_invalida")
    propias = [m for m in lista if norma(modelo) in (norma(m.get("name")), norma(m.get("model")))]
    if not propias:
        raise ErrorIntegracion("el modelo configurado no figura en la lista de modelos de Ollama con ese mismo nombre; "
                               "no se envía nada", codigo="modelo_no_listado")
    if any(m.get("remote_model") or m.get("remote_host") for m in propias):
        raise DestinoNoPermitido(_MOTIVO_NUBE)

_SEMAFOROS: dict[str, threading.BoundedSemaphore] = {}
_SEMAFOROS_LOCK = threading.Lock()


def semaforo_de(base_url: str, concurrencia: int) -> threading.BoundedSemaphore:
    """Semáforo único por servidor. La primera concurrencia registrada manda."""
    with _SEMAFOROS_LOCK:
        if base_url not in _SEMAFOROS:
            _SEMAFOROS[base_url] = threading.BoundedSemaphore(max(1, concurrencia))
        return _SEMAFOROS[base_url]


@dataclass
class ConfigOllama:
    """Parámetros efectivos de una conexión. `base_url` viene del despliegue, no del repositorio."""

    base_url: str
    model: str
    num_ctx: int
    timeout_s: float = 600.0
    concurrencia: int = 1
    keep_alive: str | None = None
    seed: int | None = 0
    digest: str | None = None
    max_respuesta_bytes: int = MAX_RESPUESTA_BYTES

    def __post_init__(self) -> None:
        self.base_url = (self.base_url or "").rstrip("/")
        if not self.base_url:
            raise ProveedorNoDisponible("Ollama sin endpoint configurado: no hay valor por defecto")
        if not self.base_url.startswith(("http://", "https://")):
            raise ProveedorNoDisponible("el endpoint de Ollama debe ser http(s)")
        exigir_nombre_local(self.model)
        if int(self.num_ctx) < 512:
            raise ProveedorNoDisponible("num_ctx debe fijarse explícitamente (>= 512)")


def config_desde_proveedor(cfg: ProviderConfig, base_url: str) -> ConfigOllama:
    """Construye la conexión desde la configuración de la web y el endpoint del despliegue."""
    if cfg.kind != ProviderKind.ollama:
        raise ProveedorNoDisponible(f"{cfg.provider_id}: tipo {cfg.kind} no es Ollama")
    p = cfg.params
    if "num_ctx" not in p:
        raise ProveedorNoDisponible(f"{cfg.provider_id}: falta params.num_ctx (debe ser explícito)")
    return ConfigOllama(
        base_url=base_url,
        model=cfg.model,
        num_ctx=int(p["num_ctx"]),
        timeout_s=float(p.get("timeout_s", 600)),
        concurrencia=int(p.get("concurrency", 1)),
        keep_alive=p.get("keep_alive"),
        seed=p.get("seed", 0),
        digest=p.get("digest"),
    )


@dataclass
class OllamaGenerativo:
    """`GenerativeModel` sobre Ollama local. Un `GenerationResult` por petición."""

    proveedor: ProviderConfig
    conexion: ConfigOllama
    capability: Capability = Capability.generacion
    abrir: Callable[..., Any] = field(default=abrir_local, repr=False)
    #: Se consulta antes de cada envío, también tras una pausa larga (ver `PoliticaSalida.revalidar`).
    politica: PoliticaSalida | None = field(default=None, repr=False)
    ultimo_error: str | None = field(default=None, init=False)
    ultima_metrica: dict[str, Any] | None = field(default=None, init=False)
    plazo_maximo_s: float | None = field(default=None, init=False)
    #: Pausa entre reintentos cuando Ollama no responde (al menos 60 s: sin reintentos agresivos).
    pausa_sin_conexion_s: float = PAUSA_S

    def _ref(self, modelo: str | None = None) -> ModelRef:
        return ModelRef(provider_id=self.proveedor.provider_id, capability=self.capability.value,
                        model=modelo or self.conexion.model, digest=self.conexion.digest,
                        context_tokens=self.conexion.num_ctx)

    def _fallo(self, motivo: str, texto: str = "", usage: Usage | None = None, modelo: str | None = None) -> GenerationResult:
        self.ultimo_error = motivo
        u = usage or Usage(calls=1, failures=1)
        if u.failures == 0:
            u = u.model_copy(update={"failures": 1})
        return GenerationResult(text=texto, parsed=None, finish_reason=FinishReason.error,
                                model=self._ref(modelo), usage=u)

    def generate(self, request: GenerationRequest) -> GenerationResult:
        if not puede_enviar(request.privacy, self.proveedor):
            raise EnvioNoPermitido(f"{self.proveedor.provider_id}: la política de privacidad impide el envío")
        if request.max_tokens >= self.conexion.num_ctx:
            raise EntradaDemasiadoLarga("max_tokens no deja contexto para la entrada (num_ctx)")
        self.ultimo_error = None
        self.ultima_metrica = None
        mensajes = ([{"role": "system", "content": request.system}] if request.system else [])
        mensajes.append({"role": "user", "content": request.prompt})
        opciones: dict[str, Any] = {"temperature": request.temperature, "num_ctx": self.conexion.num_ctx,
                                    "num_predict": request.max_tokens}
        if self.conexion.seed is not None:
            opciones["seed"] = self.conexion.seed
        cuerpo: dict[str, Any] = {"model": self.conexion.model, "messages": mensajes, "stream": False,
                                  "options": opciones}
        if request.json_schema is not None:
            cuerpo["format"] = request.json_schema
        if self.conexion.keep_alive is not None:
            cuerpo["keep_alive"] = self.conexion.keep_alive

        sem = semaforo_de(self.conexion.base_url, self.conexion.concurrencia)
        t_cola = time.monotonic()
        unica = carga_unica()
        with sem:
            while True:
                if unica:
                    self._antes_de_pedir_carga_unica()
                else:
                    esperar_guarda()  # guarda externa de IA: denegada = pausa antes de pedir (S9K_IA_GUARDA_CMD)
                espera = time.monotonic() - t_cola
                motivo = self.politica.motivo_rechazo(request.privacy, self.proveedor) if self.politica else None
                if motivo:
                    raise EnvioNoPermitido(f"{self.proveedor.provider_id}: {motivo}")
                try:
                    exigir_modelo_local(self.conexion.model, self._etiquetas())
                    datos = self._post("/api/chat", cuerpo)
                except (SinConexion, ErrorServidor) as exc:
                    if unica:     # conexión, 5xx o respuesta cortada: parada final, nunca otra carga
                        raise ParadaFinal(f"{type(exc).__name__}: {exc}") from exc
                    if isinstance(exc, ErrorServidor):
                        return self._fallo(f"{exc.codigo}: {exc}",
                                           usage=Usage(calls=1, failures=1, queue_seconds=espera))
                    # Ollama parado o cortado a mitad (p. ej. por el vigilante del hipervisor): pausa sin perder
                    # nada; lo ya respondido está guardado y esta petición se repite, nunca cuenta como fallo.
                    print(f"ollama: sin conexión ({exc}); pausa {self.pausa_sin_conexion_s:.0f} s",
                          file=sys.stderr, flush=True)
                    time.sleep(self.pausa_sin_conexion_s)
                    continue
                except ErrorIntegracion as exc:
                    return self._fallo(f"{exc.codigo}: {exc}", usage=Usage(calls=1, failures=1, queue_seconds=espera))
                break
        return self._interpretar(datos, request, espera)

    def _residencia(self) -> str | None:
        from .recursos import Ollama, motivo_no_residente
        try:
            cargados = Ollama(self.conexion.base_url, con_guarda=False).cargados()
        except Exception as exc:  # noqa: BLE001 - sin poder comprobarlo no se envía nada
            return f"estado_de_ollama_desconocido: {type(exc).__name__}"
        return motivo_no_residente(cargados, self.conexion.model, self.conexion.num_ctx)

    def _antes_de_pedir_carga_unica(self) -> None:
        """Guarda y residencia antes de cada petición en carga única; si no, parada final sin enviar nada.

        Denegación de emergencia: parada inmediata. Ambigua (o tiempo agotado de la guarda): una sola espera; si
        persiste, parada. Ordinaria: pausa acotada a 20 min en total. Tras cada espera, el modelo debe seguir
        residente con el mismo contexto y al menos 60 s de vida."""
        orden = os.environ.get(_vig.VARIABLE_GUARDA)
        ambigua_previa = False
        while True:
            r = _vig.consultar_guarda(orden)
            if not r["configurada"] or r["permitido"]:
                _vig.recordar_guarda(orden, r)
                break
            clase = r.get("clase", "denegada")
            if clase == "emergencia":
                raise ParadaFinal(f"guarda_emergencia: {r['motivo']}")
            if clase == "ambigua" and ambigua_previa:
                raise ParadaFinal(f"guarda_ambigua_persistente: {r['motivo']}")
            ambigua_previa = clase == "ambigua"
            if _PAUSA_GUARDA["acumulada_s"] + self.pausa_sin_conexion_s > PAUSA_GUARDA_MAX_S:
                raise ParadaFinal(f"guarda_denegada_mas_de_{PAUSA_GUARDA_MAX_S / 60:.0f}_min: {r['motivo']}")
            print(f"guarda: pausa ({r['motivo']}, {clase})", file=sys.stderr, flush=True)
            time.sleep(self.pausa_sin_conexion_s)
            _PAUSA_GUARDA["acumulada_s"] += self.pausa_sin_conexion_s
            motivo = self._residencia()       # tras cada espera, el modelo debe seguir residente
            if motivo:
                raise ParadaFinal(motivo)
        motivo = self._residencia()
        if motivo:
            raise ParadaFinal(motivo)

    def _etiquetas(self) -> dict[str, Any]:
        """Modelos del servidor. Un corte, un 5xx o un plazo agotado pasajeros se reintentan: preguntar no carga
        ningún modelo. El `/api/chat` nunca se reintenta aquí."""
        for pausa in (*PAUSAS_ETIQUETAS_S, None):
            try:
                return self._post("/api/tags", None, PLAZO_ETIQUETAS_S)
            except ErrorIntegracion as exc:
                if pausa is None or not (isinstance(exc, (SinConexion, ErrorServidor)) or exc.codigo == "plazo_agotado"):
                    raise
                time.sleep(pausa)
        raise AssertionError("inalcanzable")

    def _post(self, ruta: str, cuerpo: dict[str, Any] | None, tope_s: float | None = None) -> dict[str, Any]:
        """POST, o GET si no hay cuerpo."""
        req = urllib.request.Request(self.conexion.base_url + ruta,
                                     data=None if cuerpo is None else json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="GET" if cuerpo is None else "POST")
        plazo = self.conexion.timeout_s if tope_s is None else min(self.conexion.timeout_s, tope_s)
        if self.plazo_maximo_s is not None:
            plazo = max(1.0, min(plazo, float(self.plazo_maximo_s)))
        limite = time.monotonic() + plazo
        try:
            with self.abrir(req, timeout=plazo) as resp:
                crudo = leer_acotado(resp, self.conexion.max_respuesta_bytes, deadline=limite,
                                     que="respuesta de Ollama")
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                raise ErrorServidor(f"Ollama HTTP {exc.code}") from exc
            raise ProveedorNoDisponible(f"Ollama HTTP {exc.code}") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise ErrorIntegracion("tiempo agotado contra Ollama", codigo="plazo_agotado") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ConnectionError):
                raise SinConexion(f"Ollama inalcanzable ({type(exc.reason).__name__})") from exc
            raise ProveedorNoDisponible(f"Ollama inalcanzable ({type(exc.reason).__name__})") from exc
        except (ConnectionError, http.client.HTTPException) as exc:     # cortado a mitad de la respuesta
            raise SinConexion(f"conexión con Ollama cortada ({type(exc).__name__})") from exc
        try:
            datos = json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ErrorIntegracion("Ollama devolvió algo que no es JSON", codigo="respuesta_invalida") from exc
        if not isinstance(datos, dict):
            raise ErrorIntegracion("respuesta de Ollama sin objeto", codigo="respuesta_invalida")
        return datos

    def _interpretar(self, datos: dict[str, Any], request: GenerationRequest, espera: float) -> GenerationResult:
        ns = 1e-9
        carga = float(datos.get("load_duration") or 0) * ns
        total = float(datos.get("total_duration") or 0) * ns
        prefill = float(datos.get("prompt_eval_duration") or 0) * ns
        salida = float(datos.get("eval_duration") or 0) * ns
        p_tok = int(datos.get("prompt_eval_count") or 0)
        c_tok = int(datos.get("eval_count") or 0)
        inferencia = prefill + salida if (prefill or salida) else max(0.0, total - carga)
        # Lo que Ollama devuelve, tal cual (ns y recuentos): con esto se ve si la caché de prompt
        # funciona (un prefijo reutilizado da un `prompt_eval_count` pequeño).
        crudo = {k: datos.get(k) for k in ("prompt_eval_count", "eval_count", "prompt_eval_duration",
                                           "eval_duration", "load_duration", "total_duration")}
        self.ultima_metrica = {"load_s": carga, "prompt_eval_s": prefill, "eval_s": salida, "total_s": total,
                               "prompt_eval_count": p_tok, "eval_count": c_tok, "inferencia_s": inferencia,
                               "ollama": crudo}
        usage = Usage(calls=1, prompt_tokens=p_tok, completion_tokens=c_tok,
                      inference_seconds=inferencia, cold_load_seconds=carga, queue_seconds=espera)
        modelo = datos.get("model") or self.conexion.model
        if datos.get("remote_model") or datos.get("remote_host"):     # ya salió: que no pase inadvertido
            return self._fallo(f"destino_no_permitido: {_MOTIVO_NUBE}", usage=usage)
        if "error" in datos:
            return self._fallo(f"error del servidor: {str(datos['error'])[:200]}", usage=usage, modelo=modelo)
        texto = (datos.get("message") or {}).get("content")
        if not isinstance(texto, str):
            return self._fallo("respuesta sin contenido", usage=usage, modelo=modelo)
        if not datos.get("done", False):
            return self._fallo("respuesta no terminada", texto, usage, modelo)
        motivo = datos.get("done_reason")
        if motivo == "length":
            self.ultimo_error = "salida cortada por num_predict"
            return GenerationResult(text=texto, parsed=None, finish_reason=FinishReason.length,
                                    model=self._ref(modelo), usage=usage)
        if motivo != "stop":
            return self._fallo(f"done_reason inesperado: {motivo!r}", texto, usage, modelo)
        if p_tok + request.max_tokens > self.conexion.num_ctx:
            # Ollama recorta la entrada que no cabe sin avisar: si la entrada
            # contada llena el contexto, no se puede afirmar que llegó entera.
            return self._fallo("posible truncado de la entrada: prompt_eval_count + max_tokens > num_ctx",
                               texto, usage, modelo)
        if not texto.strip():
            return self._fallo("salida vacía anómala", texto, usage, modelo)
        parsed = None
        if request.json_schema is not None:
            try:
                parsed = json.loads(texto)
            except json.JSONDecodeError:
                return self._fallo("la salida no es JSON válido", texto, usage, modelo)
        return GenerationResult(text=texto, parsed=parsed, finish_reason=FinishReason.stop,
                                model=self._ref(modelo), usage=usage)
