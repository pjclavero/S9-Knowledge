# -*- coding: utf-8 -*-
"""Cliente de Ollama para el subsistema extractor V3.

Configurable por entorno, **sin IP cableada en el codigo**. La version
anterior decia eso mismo mientras mantenia la direccion real de la instalacion
en una "constante documentada": documentar un default no deja de publicarlo, y
este repositorio es PUBLICO. Desde EXP-1 **no hay default**: `S9K_OLLAMA_URL`
es OBLIGATORIA y sin ella `OllamaConfig.from_env()` falla cerrado.

    S9K_OLLAMA_URL      http://<host-ollama>:11434   OBLIGATORIA, sin default
    S9K_OLLAMA_MODEL    qwen2.5:7b                   (unico modelo instalado)
    S9K_OLLAMA_TIMEOUT  900                          (segundos; medido, ver DEFAULT_TIMEOUT)
    S9K_OLLAMA_RETRIES  1                            (reintentos de transporte)
    S9K_LIVE_OLLAMA     0                            (activa los tests de humo)

El transporte es **inyectable**: los tests unitarios no tocan la red nunca. El
transporte real usa `urllib` (sin dependencias nuevas) y pide `format=json` con
`temperature=0`, que es lo mas cerca de determinista que Ollama ofrece.

Fail-closed: cualquier error de red o de decodificacion levanta una excepcion de
esta familia. El extractor la convierte en ABSTENCION; jamas en un resultado.
"""
from __future__ import annotations

import json
import os
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

#: Nombre de la variable que da el endpoint. NO hay valor por defecto: el
#: servidor de esta instalacion es una maquina interna y cablear su direccion
#: aqui la publicaria (repositorio PUBLICO). Tampoco se sustituye por
#: `localhost`, porque seria mentira: el servidor no es local.
OLLAMA_URL_ENV_VAR = "S9K_OLLAMA_URL"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"

#: 900 s por LLAMADA. Historia de la cifra, toda medida contra qwen2.5:7b en el
#: servidor de la instalacion:
#:
#: * 60 s: se abstenia por timeout con el servidor vivo (una frase corta tardo
#:   ~190 s, 2026-07-27): el peor falso negativo, parece un fallo del modelo.
#: * 300 s: cubria la MEDIA (100-190 s por fragmento de texto real) pero no los
#:   PICOS medidos (589 s: respuesta conjunta larga, cerca de `num_predict`, con
#:   el modelo en frio). Cada pico perdido era un episodio entero sin extraer.
#: * 900 s: el pico medido con margen (x1.5). El plazo del TRABAJO
#:   (`S9K_INGEST_MAX_SECONDS`, 7200 s) y el circuito de `jobs.semantica` (que
#:   ya no se abre con un timeout aislado) acotan lo que un Ollama colgado
#:   puede costar en total.
DEFAULT_TIMEOUT = 900.0

#: CONTEXTO (`num_ctx`). El prompt del extractor semantico es GRANDE, y con un
#: `num_ctx` corto Ollama lo recorta por el principio: el modelo recibe el texto
#: sin la ontologia ni las instrucciones. La cuenta, con el perfil generico
#: efectivo (nucleo core-2.1.0) y el prompt 1.5.0, en caracteres:
#:
#:     sistema ~6k + ontologia, tarea, ejemplos y esquema ~20k
#:     + entidades de contexto <=3,5k (acotadas) + texto <=6k   = <=36k
#:     -> ~12k tokens estimados a lo alto + 3072 de respuesta + margen = <=16384
#:
#: `NUM_CTX_ESTABLE` es ese contexto: el defecto del almacen de proveedores y el
#: escalon al que se sube cuando el declarado no alcanza.
#:
#: POR QUE NO SE AMPLIA PETICION A PETICION: Ollama RECARGA el modelo cada vez
#: que cambia `num_ctx` (decenas de segundos, y se pierde la evaluacion del
#: prefijo). Por eso el contexto NO OSCILA: si una peticion no cabe en lo
#: declarado se sube, y ese valor queda como SUELO para todas las siguientes del
#: mismo servidor y modelo en este proceso (`contexto_estable`). Nunca se
#: reduce, y cada subida se registra.
#:
#: La estimacion es CONSERVADORA (3 caracteres por token: el espanol con el
#: tokenizador de qwen ronda 3,5-4) para que el error caiga del lado de ampliar.
CARACTERES_POR_TOKEN_ESTIMADOS = 3.0
MARGEN_DE_CONTEXTO_TOKENS = 256
NUM_CTX_ESTABLE = 16384
NUM_CTX_MAXIMO = 32768
_PASO_NUM_CTX = 2048


def contexto_necesario(prompt: str, system: Optional[str], num_predict: int) -> int:
    """Tokens que una peticion necesita en contexto (estimacion conservadora)."""
    caracteres = len(prompt or "") + len(system or "")
    entrada = int(caracteres / CARACTERES_POR_TOKEN_ESTIMADOS) + 1
    return entrada + int(num_predict) + MARGEN_DE_CONTEXTO_TOKENS


def contexto_para(necesario: int, declarado: Optional[int]) -> Optional[int]:
    """El `num_ctx` que hay que enviar: el declarado si cabe; si no, ampliado.

    `None` (configuracion a mano, sin recursos declarados) se respeta: quien no
    declara contexto usa el de Ollama, como siempre.
    """
    if declarado is None:
        return None
    if necesario <= int(declarado):
        return int(declarado)
    ampliado = -(-int(necesario) // _PASO_NUM_CTX) * _PASO_NUM_CTX
    return max(int(declarado), min(NUM_CTX_MAXIMO, ampliado))


#: Suelo de contexto por (servidor, modelo) de ESTE proceso. Solo sube.
_SUELO_DE_CONTEXTO: dict[tuple[str, str], int] = {}
_SUELO_LOCK = threading.Lock()


def contexto_estable(
    clave: tuple[str, str], necesario: int, declarado: Optional[int]
) -> Optional[int]:
    """El `num_ctx` que hay que enviar SIN que oscile entre peticiones.

    El mayor entre lo declarado y el suelo ya alcanzado con ese servidor y
    modelo. Si la peticion no cabe ahi, sube —como poco a `NUM_CTX_ESTABLE`— y el
    valor queda fijado para las siguientes. Lo que pide la web se respeta
    siempre como minimo.
    """
    if declarado is None:
        return None
    with _SUELO_LOCK:
        actual = max(int(declarado), _SUELO_DE_CONTEXTO.get(clave, 0))
        if necesario > actual:
            nuevo = max(contexto_para(necesario, actual) or 0, NUM_CTX_ESTABLE)
            if nuevo > actual:
                log.warning(
                    "num_ctx %d no alcanza (hacen falta ~%d tokens): se fija en %d "
                    "para este modelo. Declara ese valor en el proveedor.",
                    actual, necesario, nuevo)
                _SUELO_DE_CONTEXTO[clave] = actual = nuevo
        return actual


def reiniciar_suelo_de_contexto() -> None:
    """Olvida los suelos alcanzados. Solo para pruebas."""
    with _SUELO_LOCK:
        _SUELO_DE_CONTEXTO.clear()


_HOST_RE = re.compile(r"//[^/\s]+")


class OllamaError(RuntimeError):
    """Fallo de comunicacion con Ollama. Fail-closed: nunca devuelve datos."""

    #: Lo que costaron los intentos hechos (ver `uso_de_la_respuesta`).
    llamadas: tuple = ()


class OllamaUnavailable(OllamaError):
    """No se pudo contactar con el servidor (red, timeout, 5xx)."""


class OllamaTimeout(OllamaUnavailable):
    """El servidor no contesto dentro del tiempo maximo por llamada."""


class OllamaNoEnviada(OllamaUnavailable):
    """La peticion NO salio (circuito abierto, presupuesto agotado): no cuenta
    como llamada."""


class OllamaModeloEnCarga(OllamaUnavailable):
    """La llamada fallo porque el modelo AUN SE ESTABA CARGANDO, y ya esta en
    memoria: se puede repetir una vez sin gastar un reintento.

    La levanta el transporte de la corrida (`jobs.semantica.CarrilSemantico`),
    que es quien mira `/api/ps` y espera a la carga. `espera_ms` es lo que se
    espero.
    """

    espera_ms: int = 0


class OllamaBadResponse(OllamaError):
    """El servidor respondio algo que no es una respuesta de Ollama."""


def es_timeout(exc: BaseException) -> bool:
    """Plazo vencido, tambien cuando `urllib` lo envuelve en un `URLError`."""
    return isinstance(exc, (TimeoutError, OllamaTimeout)) or isinstance(
        getattr(exc, "reason", None), TimeoutError)


#: Clave que el transporte de la corrida anade a la respuesta cruda cuando tuvo
#: que esperar a que Ollama cargara el modelo antes de enviarla. No es de Ollama.
CAMPO_ESPERA_DE_CARGA = "_s9k_espera_de_carga_ms"


def uso_de_la_respuesta(raw: dict, *, num_ctx: Optional[int], latencia_ms: int) -> dict:
    """Lo que Ollama DICE que costo una llamada. Numeros y codigos, sin texto.

    `prompt_eval_count` hay que leerlo con cuidado: segun la version, Ollama
    cuenta el prompt entero o solo los tokens que ha tenido que evaluar, es
    decir, SIN el prefijo que ya tenia en cache. Un valor bajo con un prompt
    largo es cache aprovechada, no un prompt recortado; lo que lo distingue es
    `prompt_eval_ms`, que es tiempo real de evaluacion. Un prompt recortado se
    reconoce por `prompt_eval_count` pegado a `num_ctx` menos la respuesta.
    `done_reason = "length"`: la respuesta se corto por `num_predict`.
    """
    uso: dict[str, Any] = {"ok": True, "num_ctx": num_ctx, "latencia_ms": latencia_ms}
    for campo in ("prompt_eval_count", "eval_count"):
        if isinstance(raw.get(campo), int):
            uso[campo] = raw[campo]
    for campo, nombre in (("load_duration", "carga_ms"),
                          ("prompt_eval_duration", "prompt_eval_ms"),
                          ("eval_duration", "eval_ms")):
        if isinstance(raw.get(campo), (int, float)):
            uso[nombre] = int(raw[campo] / 1_000_000)  # Ollama mide en ns
    motivo = raw.get("done_reason")
    if isinstance(motivo, str) and re.fullmatch(r"[a-z_]{1,20}", motivo):
        uso["done_reason"] = motivo
    espera = raw.get(CAMPO_ESPERA_DE_CARGA)
    if isinstance(espera, int) and espera >= 0:
        # El transporte espero a que el modelo se cargara ANTES de esta llamada.
        uso["espera_de_carga_ms"] = espera
    return uso


def redact_url(url: str) -> str:
    """Oculta el host en los mensajes de error: no se filtran IPs internas."""
    return _HOST_RE.sub("//<host>", url or "")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class OllamaConfig:
    """Configuracion efectiva del cliente. Se lee del entorno en `from_env()`."""

    #: Sin default: una `OllamaConfig()` sin url es inutilizable a proposito y
    #: `from_env()` ni siquiera la construye.
    url: str = ""
    model: str = DEFAULT_OLLAMA_MODEL
    timeout: float = DEFAULT_TIMEOUT
    retries: int = 1
    temperature: float = 0.0
    num_predict: int = 1024
    #: OPCIONES DE RECURSOS (Encargo D). `None` = no se envian y Ollama usa las
    #: suyas, que es lo de siempre para quien construye la configuracion a mano
    #: (benchmark, CLI). La configuracion que sale del almacen de proveedores las
    #: fija SIEMPRE (defectos: `num_ctx=16384`, `keep_alive="30m"`),
    #: y entonces viajan en CADA peticion: `num_ctx` y `num_thread` dentro de
    #: `options`, `keep_alive` en la raiz, que es donde la API nativa los lee.
    num_ctx: Optional[int] = None
    num_thread: Optional[int] = None
    keep_alive: Optional[str] = None

    def opciones_de_peticion(self) -> dict:
        """`options` de la API nativa: lo de siempre mas los recursos declarados."""
        opciones: dict[str, Any] = {"temperature": self.temperature}
        if self.num_ctx is not None:
            opciones["num_ctx"] = int(self.num_ctx)
        if self.num_thread is not None:
            opciones["num_thread"] = int(self.num_thread)
        return opciones

    @classmethod
    def from_env(cls, **overrides: Any) -> "OllamaConfig":
        url = os.environ.get(OLLAMA_URL_ENV_VAR, "").strip().rstrip("/")
        if not url and "url" not in overrides:
            raise OllamaUnavailable(
                f"{OLLAMA_URL_ENV_VAR} no esta definida y no hay default: el "
                "endpoint de Ollama es configuracion obligatoria (p.ej. "
                "http://<host-ollama>:11434). Antes se usaba la direccion real "
                "de la instalacion como default, lo que la publicaba en un "
                "repositorio publico."
            )
        base = cls(
            url=url,
            model=os.environ.get("S9K_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
            timeout=_env_float("S9K_OLLAMA_TIMEOUT", DEFAULT_TIMEOUT),
            retries=_env_int("S9K_OLLAMA_RETRIES", 1),
        )
        if not overrides:
            return base
        data = {**base.__dict__, **overrides}
        return cls(**data)

    @property
    def generate_endpoint(self) -> str:
        return f"{self.url.rstrip('/')}/api/generate"

    @property
    def tags_endpoint(self) -> str:
        return f"{self.url.rstrip('/')}/api/tags"

    def safe_url(self) -> str:
        return redact_url(self.url)


@dataclass(frozen=True)
class OllamaResponse:
    """Respuesta cruda de Ollama. El texto NO se interpreta aqui."""

    text: str
    model: str
    latency_ms: int
    attempts: int = 1
    raw: dict = field(default_factory=dict)
    #: Una entrada por intento hecho, tambien los fallidos (`uso_de_la_respuesta`).
    llamadas: tuple = ()


def _urllib_transport(url: str, payload: dict, timeout: float) -> dict:
    """Transporte real. Unico punto del subsistema que abre un socket."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - url del operador
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # pragma: no cover - requiere servidor
        raise OllamaUnavailable(f"HTTP {exc.code} de {redact_url(url)}") from None
    except (urllib.error.URLError, OSError) as exc:  # pragma: no cover - requiere red
        raise (OllamaTimeout if es_timeout(exc) else OllamaUnavailable)(
            f"sin respuesta de {redact_url(url)}: {type(exc).__name__}") from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:  # pragma: no cover - requiere servidor raro
        raise OllamaBadResponse(f"respuesta no JSON de {redact_url(url)}: {exc}") from None


class OllamaClient:
    """Cliente minimo de la API nativa de Ollama (`/api/generate`).

    `transport` permite inyectar un doble en los tests: la suite unitaria del
    extractor NO depende de que haya un servidor Ollama vivo.
    """

    def __init__(
        self,
        config: Optional[OllamaConfig] = None,
        transport: Optional[Callable[[str, dict, float], dict]] = None,
    ) -> None:
        self.config = config or OllamaConfig.from_env()
        self._transport = transport or _urllib_transport
        self.calls: int = 0
        #: Peticiones enviadas con mas `num_ctx` del declarado en el proveedor.
        self.contexto_ampliado: int = 0

    def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        json_mode: bool = True,
        num_predict: Optional[int] = None,
    ) -> OllamaResponse:
        """Una generacion. Reintenta SOLO los fallos de transporte.

        `num_predict` se puede subir por llamada: la respuesta conjunta del
        extractor semantico (menciones + claims + abstenciones) no cabe en los
        1024 tokens del defecto, y una respuesta truncada llega como "JSON
        invalido" cuando en realidad es un limite nuestro. Se sube donde hace
        falta, no en la configuracion global.
        """
        prediccion = int(num_predict or self.config.num_predict)
        opciones = {**self.config.opciones_de_peticion(), "num_predict": prediccion}
        # QUE QUEPA Y QUE NO OSCILE (ver `NUM_CTX_ESTABLE`): un prompt que no cabe en el
        # `num_ctx` declarado se recortaria en silencio por el principio.
        necesario = contexto_necesario(prompt, system, prediccion)
        contexto = contexto_estable(
            (self.config.url, self.config.model), necesario, self.config.num_ctx)
        if contexto is not None and contexto != self.config.num_ctx:
            opciones["num_ctx"] = contexto
            self.contexto_ampliado += 1
        payload: dict[str, Any] = {
            "model": self.config.model,
            "prompt": prompt,
            "stream": False,
            "options": opciones,
        }
        if self.config.keep_alive is not None:
            payload["keep_alive"] = self.config.keep_alive
        if json_mode:
            payload["format"] = "json"
        if system:
            payload["system"] = system

        last: Optional[OllamaError] = None
        llamadas: list[dict] = []
        started = time.monotonic()
        intentos = max(1, self.config.retries + 1)
        repetida_por_carga = False
        attempt = 0
        while attempt < intentos:
            attempt += 1
            self.calls += 1
            inicio = time.monotonic()
            try:
                raw = self._transport(self.config.generate_endpoint, payload, self.config.timeout)
                if not isinstance(raw, dict) or "response" not in raw:
                    raise OllamaBadResponse("la respuesta no trae el campo 'response'")
            except OllamaNoEnviada as exc:
                last = exc
                continue
            except OllamaModeloEnCarga as exc:
                # EL MODELO NO ESTABA EN MEMORIA y el transporte ya espero a que
                # se cargara: el episodio no se pierde. Una sola vez por
                # peticion, y sin gastar un reintento.
                last = exc
                llamadas.append({
                    "ok": False, "num_ctx": contexto, "error": "MODELO_EN_CARGA",
                    "espera_de_carga_ms": int(exc.espera_ms or 0),
                    "latencia_ms": int((time.monotonic() - inicio) * 1000)})
                if not repetida_por_carga:
                    repetida_por_carga = True
                    intentos += 1
                continue
            except Exception as exc:  # tambien un transporte inyectado que falla de otro modo
                vencido = es_timeout(exc)
                last = exc if isinstance(exc, OllamaError) else (
                    OllamaTimeout if vencido else OllamaUnavailable)(type(exc).__name__)
                llamadas.append({
                    "ok": False, "num_ctx": contexto,
                    "error": ("TIMEOUT" if vencido else
                              "RESPUESTA_INVALIDA" if isinstance(exc, OllamaBadResponse) else
                              "SIN_RESPUESTA"),
                    "latencia_ms": int((time.monotonic() - inicio) * 1000)})
                continue
            fin = time.monotonic()
            llamadas.append(uso_de_la_respuesta(
                raw, num_ctx=contexto, latencia_ms=int((fin - inicio) * 1000)))
            return OllamaResponse(
                text=str(raw.get("response") or ""),
                model=str(raw.get("model") or self.config.model),
                latency_ms=int((fin - started) * 1000),
                attempts=attempt,
                raw=raw,
                llamadas=tuple(llamadas),
            )
        fallo = last or OllamaUnavailable("sin intentos ejecutados")
        fallo.llamadas = tuple(llamadas)
        raise fallo

    def list_models(self) -> list[str]:
        """Modelos instalados. Solo lectura; se usa en el test de humo."""
        raw = self._transport_get(self.config.tags_endpoint)
        return [str(m.get("name")) for m in raw.get("models", []) if isinstance(m, dict)]

    def _transport_get(self, url: str) -> dict:
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:  # noqa: S310
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # pragma: no cover - requiere red
            raise OllamaUnavailable(
                f"no se pudo listar modelos en {redact_url(url)}: {type(exc).__name__}"
            ) from None


__all__ = [
    "CARACTERES_POR_TOKEN_ESTIMADOS",
    "NUM_CTX_ESTABLE",
    "DEFAULT_OLLAMA_MODEL",
    "NUM_CTX_MAXIMO",
    "OLLAMA_URL_ENV_VAR",
    "DEFAULT_TIMEOUT",
    "contexto_estable",
    "contexto_necesario",
    "contexto_para",
    "es_timeout",
    "OllamaBadResponse",
    "OllamaClient",
    "OllamaConfig",
    "OllamaError",
    "OllamaModeloEnCarga",
    "CAMPO_ESPERA_DE_CARGA",
    "OllamaNoEnviada",
    "OllamaResponse",
    "OllamaTimeout",
    "OllamaUnavailable",
    "redact_url",
    "reiniciar_suelo_de_contexto",
    "uso_de_la_respuesta",
]
