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
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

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

#: CONTEXTO (`num_ctx`). El prompt del extractor semantico es GRANDE: sistema
#: (~4,6k caracteres) + ontologia (3-6k) + ejemplos (~4,6k) + esquema y tarea
#: (~3k) + el texto del episodio (hasta 6000, `ontology_prompt.DEFAULT_MAX_CHARS`)
#: = ~22-24k caracteres, ~6-8k tokens; y la respuesta reserva `num_predict`
#: (3072, `semantic.DEFAULT_MAX_TOKENS`). Con el `num_ctx=4096` que se enviaba
#: por defecto NO CABIA: Ollama recorta el prompt por el principio y el modelo
#: recibia el texto sin la ontologia ni las instrucciones. Dos defensas:
#:
#: * el defecto del almacen de proveedores pasa a 8192 (no mas: el host va justo
#:   de memoria; `proveedores_ia.OPCIONES_POR_DEFECTO`);
#: * `OllamaClient.generate` ESTIMA lo que necesita cada peticion y, si no cabe
#:   en el `num_ctx` declarado, lo amplia SOLO para esa peticion (multiplo de
#:   2048, con techo `NUM_CTX_MAXIMO`, el contexto nativo de qwen2.5) y lo
#:   cuenta en `contexto_ampliado`. Nunca lo reduce.
#:
#: La estimacion es CONSERVADORA (3 caracteres por token: el espanol con el
#: tokenizador de qwen ronda 3,5-4) para que el error caiga del lado de ampliar.
CARACTERES_POR_TOKEN_ESTIMADOS = 3.0
MARGEN_DE_CONTEXTO_TOKENS = 256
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

_HOST_RE = re.compile(r"//[^/\s]+")


class OllamaError(RuntimeError):
    """Fallo de comunicacion con Ollama. Fail-closed: nunca devuelve datos."""


class OllamaUnavailable(OllamaError):
    """No se pudo contactar con el servidor (red, timeout, 5xx)."""


class OllamaBadResponse(OllamaError):
    """El servidor respondio algo que no es una respuesta de Ollama."""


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
    #: fija SIEMPRE (defectos conservadores: `num_ctx=8192`, `keep_alive="30m"`),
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
        raise OllamaUnavailable(f"sin respuesta de {redact_url(url)}: {type(exc).__name__}") from None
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
        #: Peticiones cuyo `num_ctx` se amplio porque el declarado no bastaba.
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
        # QUE QUEPA (ver `contexto_necesario`): un prompt que no cabe en el
        # `num_ctx` declarado se recortaria en silencio por el principio.
        necesario = contexto_necesario(prompt, system, prediccion)
        contexto = contexto_para(necesario, self.config.num_ctx)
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

        last: Optional[Exception] = None
        started = time.monotonic()
        for attempt in range(1, max(1, self.config.retries + 1) + 1):
            self.calls += 1
            try:
                raw = self._transport(self.config.generate_endpoint, payload, self.config.timeout)
            except OllamaError as exc:
                last = exc
                continue
            except Exception as exc:  # transporte inyectado que falla de otro modo
                last = OllamaUnavailable(f"{type(exc).__name__}")
                continue
            if not isinstance(raw, dict) or "response" not in raw:
                last = OllamaBadResponse("la respuesta no trae el campo 'response'")
                continue
            return OllamaResponse(
                text=str(raw.get("response") or ""),
                model=str(raw.get("model") or self.config.model),
                latency_ms=int((time.monotonic() - started) * 1000),
                attempts=attempt,
                raw=raw,
            )
        raise last or OllamaUnavailable("sin intentos ejecutados")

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
    "DEFAULT_OLLAMA_MODEL",
    "NUM_CTX_MAXIMO",
    "OLLAMA_URL_ENV_VAR",
    "DEFAULT_TIMEOUT",
    "contexto_necesario",
    "contexto_para",
    "OllamaBadResponse",
    "OllamaClient",
    "OllamaConfig",
    "OllamaError",
    "OllamaResponse",
    "OllamaUnavailable",
    "redact_url",
]
