"""Proveedores compatibles con la API de OpenAI (`openai_compatible`).

Copiado y adaptado de `legacy/v3/data-engine/app/external_ai/openai_compatible.py@v3-archivada`
(`OpenAICompatibleProvider._post_chat`, clave obtenida en cada envío y nunca
guardada) y de `legacy/v3/data-engine/app/external_processing/providers/nvidia.py@v3-archivada`
(`_post` con transporte sin redirecciones, plazo de pared y tope de bytes;
`chat_json`, `embed` y `_map_http_error`; errores con texto propio y `from None`).

Sirve para cualquier servicio con `/chat/completions` y `/embeddings` de esa
interfaz: NVIDIA (NIM), un servidor local compatible, y también los puntos de
compatibilidad que publican otros servicios. No hay adaptadores propios de
Anthropic ni de Gemini: la V3 no los tenía y el contrato (`ProviderKind`) no
los contempla; si se usan, es por su interfaz compatible y como `openai_compatible`.

Cambios respecto a la V3:
- implementan `GenerativeModel` y `EmbeddingModel` del contrato;
- la política (`PoliticaSalida`, que incluye `puede_enviar`) se aplica antes
  de construir la petición: si no se permite, `EnvioNoPermitido` y ninguna conexión;
- la carga pasa por `asegurar_sin_secretos` antes de salir;
- sin reintentos ni segunda petición sin `response_format`: un fallo es un
  `GenerationResult` con `finish_reason=error` y el motivo en `ultimo_error`;
- `finish_reason` honesto (`length` -> length; cualquier otro distinto de `stop`, error);
- embeddings sin `truncate` (la V3 enviaba `truncate: END`, truncamiento silencioso):
  si la entrada no cabe, el servicio debe fallar y aquí se declara el error.
"""
from __future__ import annotations

import json
import math
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from s9k_contrato.comun import ModelRef, PrivacyClass, Usage
from s9k_contrato.proveedores import (
    Capability,
    EmbeddingResult,
    FinishReason,
    GenerationRequest,
    GenerationResult,
    ProviderConfig,
    ProviderKind,
)

from .credenciales import ResolutorCredenciales
from .errores import (
    ConfiguracionInvalida,
    CosteAgotado,
    CredencialNoDisponible,
    EnvioNoPermitido,
    ErrorIntegracion,
    ProveedorNoDisponible,
    SecretoEnCarga,
)
from .http_seguro import abrir_seguro, leer_acotado
from .politica import PoliticaSalida
from .seguridad import asegurar_sin_secretos

MAX_RESPUESTA_BYTES = 4 * 1024 * 1024


def validar_url_base(crudo: str) -> str:
    """http(s), con servidor, sin usuario/contraseña, parámetros ni fragmento (de `validar_endpoint` de la V3)."""
    t = (crudo or "").strip().rstrip("/")
    p = urlsplit(t)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ConfiguracionInvalida("la dirección del proveedor debe ser http(s) y nombrar un servidor")
    if p.username or p.password:
        raise ConfiguracionInvalida("la dirección no puede llevar credenciales: van en el almacén cifrado")
    if p.query or p.fragment or any(ord(c) < 33 for c in t):
        raise ConfiguracionInvalida("la dirección no puede llevar parámetros, fragmentos ni espacios")
    return t


#: Parámetros de `ProviderConfig.params` que declaran el límite de coste de un externo (obligatorios).
PARAMS_COSTE = ("coste_max_eur", "precio_entrada_eur_mtok", "precio_salida_eur_mtok")


@dataclass
class LimiteCoste:
    """Tope de gasto de un proveedor externo. Antes de enviar se reserva una estimación pesimista
    (entrada por caracteres, salida = `max_tokens`); si no cabe en lo que queda, no se envía. Después se
    cobra lo que declara el servicio (`usage`) o, sin ese dato, la estimación. Con `libro`, el gasto se
    conserva entre ejecuciones (el tope no se reinicia)."""

    tope_eur: float
    precio_entrada_eur_mtok: float
    precio_salida_eur_mtok: float
    libro: Path | None = None
    caracteres_por_token: float = 3.0
    gastado_eur: float = 0.0
    llamadas: int = 0
    rechazadas: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if min(self.tope_eur, self.precio_entrada_eur_mtok, self.precio_salida_eur_mtok) < 0:
            raise ConfiguracionInvalida("el límite de coste y los precios no pueden ser negativos")
        if self.libro is not None and self.libro.exists():
            self.gastado_eur = float(json.loads(self.libro.read_text(encoding="utf-8"))["gastado_eur"])

    def _coste(self, entrada_tokens: float, salida_tokens: float) -> float:
        return (entrada_tokens * self.precio_entrada_eur_mtok + salida_tokens * self.precio_salida_eur_mtok) / 1e6

    def reservar(self, caracteres: int, max_salida_tokens: int) -> float:
        with self._lock:
            estimado = self._coste(math.ceil(caracteres / self.caracteres_por_token), max_salida_tokens)
            if self.gastado_eur + estimado > self.tope_eur:
                self.rechazadas += 1
                raise CosteAgotado(f"tope de coste del proveedor: gastado {self.gastado_eur:.4f} de "
                                   f"{self.tope_eur:.4f} EUR; la petición podría costar {estimado:.4f} EUR")
            return estimado

    def cargar(self, entrada_tokens: int, salida_tokens: int, estimado: float) -> float:
        with self._lock:
            real = self._coste(entrada_tokens, salida_tokens) if (entrada_tokens or salida_tokens) else estimado
            self.gastado_eur += real
            self.llamadas += 1
            if self.libro is not None:
                tmp = self.libro.with_suffix(".tmp")
                tmp.write_text(json.dumps({"tope_eur": self.tope_eur, "gastado_eur": round(self.gastado_eur, 6)}),
                               encoding="utf-8")
                tmp.replace(self.libro)
            return real

    def estado(self) -> dict[str, Any]:
        return {"tope_eur": self.tope_eur, "gastado_eur": round(self.gastado_eur, 6), "llamadas": self.llamadas,
                "rechazadas": self.rechazadas}


def limite_desde_proveedor(cfg: ProviderConfig, libros: Path | None = None) -> LimiteCoste:
    """El límite de coste declarado en `params`; sin él, un externo no se puede usar (falla cerrado)."""
    faltan = [k for k in PARAMS_COSTE if k not in cfg.params]
    if faltan:
        raise ConfiguracionInvalida(f"{cfg.provider_id}: proveedor externo sin límite de coste declarado "
                                    f"(faltan {', '.join(faltan)})")
    try:
        valores = [float(cfg.params[k]) for k in PARAMS_COSTE]
    except (TypeError, ValueError):
        raise ConfiguracionInvalida(f"{cfg.provider_id}: límite de coste no numérico") from None
    return LimiteCoste(*valores, libro=(libros / f"coste-{cfg.provider_id}.json") if libros is not None else None)


def _error_http(codigo: int) -> str:
    if codigo in (401, 403):
        return f"autenticacion_rechazada (HTTP {codigo})"
    if codigo == 429:
        return "limite_de_peticiones (HTTP 429)"
    if codigo == 413:
        return "entrada_demasiado_grande (HTTP 413)"
    if codigo in (400, 404, 422):
        return f"peticion_no_admitida (HTTP {codigo})"
    return f"proveedor_no_disponible (HTTP {codigo})"


@dataclass
class _ClienteCompatible:
    proveedor: ProviderConfig
    base_url: str
    credenciales: ResolutorCredenciales | None = None
    politica: PoliticaSalida = field(default_factory=PoliticaSalida)
    timeout_s: float = 180.0
    abrir: Callable[..., Any] = field(default=abrir_seguro, repr=False)
    max_respuesta_bytes: int = MAX_RESPUESTA_BYTES
    #: Tope de gasto (obligatorio para externos al construir el conjunto de proveedores).
    coste: LimiteCoste | None = None
    ultimo_error: str | None = field(default=None, init=False)
    plazo_maximo_s: float | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if self.proveedor.kind != ProviderKind.openai_compatible:
            raise ProveedorNoDisponible(f"{self.proveedor.provider_id}: no es openai_compatible")
        self.base_url = validar_url_base(self.base_url)

    def _comprobar(self, privacy: PrivacyClass) -> None:
        motivo = self.politica.motivo_rechazo(privacy, self.proveedor)
        if motivo:
            raise EnvioNoPermitido(f"{self.proveedor.provider_id}: {motivo}")

    def _post(self, ruta: str, cuerpo: dict[str, Any]) -> dict[str, Any]:
        """POST autenticado, un intento. La credencial se resuelve aquí y no se guarda."""
        clave = None
        if self.proveedor.secret_ref:
            if self.credenciales is None:
                raise CredencialNoDisponible(f"{self.proveedor.provider_id}: sin almacén de credenciales")
            clave = self.credenciales.obtener(self.proveedor.secret_ref)
        asegurar_sin_secretos(cuerpo, credencial=clave)
        cab = {"Content-Type": "application/json", "Accept": "application/json"}
        if clave:
            cab["Authorization"] = f"Bearer {clave}"
        req = urllib.request.Request(self.base_url + ruta, data=json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
                                     headers=cab, method="POST")
        del clave
        plazo = self.timeout_s if self.plazo_maximo_s is None else max(1.0, min(self.timeout_s, self.plazo_maximo_s))
        limite = time.monotonic() + plazo
        try:
            with self.abrir(req, timeout=plazo) as resp:
                crudo = leer_acotado(resp, self.max_respuesta_bytes, deadline=limite, que="respuesta del proveedor")
        except urllib.error.HTTPError as exc:
            raise ProveedorNoDisponible(_error_http(exc.code)) from None
        except (socket.timeout, TimeoutError):
            raise ErrorIntegracion("tiempo agotado contra el proveedor", codigo="plazo_agotado") from None
        except urllib.error.URLError as exc:
            raise ProveedorNoDisponible(f"proveedor inalcanzable ({type(exc.reason).__name__})") from None
        try:
            datos = json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ErrorIntegracion("el proveedor devolvió algo que no es JSON", codigo="respuesta_invalida") from None
        if not isinstance(datos, dict):
            raise ErrorIntegracion("respuesta del proveedor sin objeto", codigo="respuesta_invalida")
        return datos


@dataclass
class OpenAICompatibleGenerativo(_ClienteCompatible):
    """`GenerativeModel` sobre `/chat/completions`."""

    capability: Capability = Capability.generacion

    def _ref(self, modelo: str | None = None) -> ModelRef:
        return ModelRef(provider_id=self.proveedor.provider_id, capability=self.capability.value,
                        model=modelo or self.proveedor.model, digest=self.proveedor.params.get("version"),
                        context_tokens=self.proveedor.params.get("num_ctx"))

    def _fallo(self, motivo: str, texto: str = "", usage: Usage | None = None, modelo: str | None = None) -> GenerationResult:
        self.ultimo_error = motivo
        u = usage or Usage(calls=1, failures=1)
        if u.failures == 0:
            u = u.model_copy(update={"failures": 1})
        return GenerationResult(text=texto, parsed=None, finish_reason=FinishReason.error, model=self._ref(modelo), usage=u)

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self._comprobar(request.privacy)
        self.ultimo_error = None
        mensajes = ([{"role": "system", "content": request.system}] if request.system else [])
        mensajes.append({"role": "user", "content": request.prompt})
        cuerpo: dict[str, Any] = {"model": self.proveedor.model, "messages": mensajes, "temperature": request.temperature,
                                  "max_tokens": request.max_tokens, "stream": False}
        if request.json_schema is not None:
            cuerpo["response_format"] = {"type": "json_object"}
        estimado = (self.coste.reservar(len(request.prompt) + len(request.system or ""), request.max_tokens)
                    if self.coste is not None else 0.0)
        t0 = time.monotonic()
        try:
            datos = self._post("/chat/completions", cuerpo)
        except ErrorIntegracion as exc:
            if isinstance(exc, (CredencialNoDisponible, SecretoEnCarga)):
                raise   # bloqueo de seguridad: explícito, nunca un resultado más
            if self.coste is not None and not isinstance(exc, ProveedorNoDisponible):
                self.coste.cargar(0, 0, estimado)     # pudo consumir (p. ej. tiempo agotado): se cobra lo estimado
            return self._fallo(f"{exc.codigo}: {exc}", usage=Usage(calls=1, failures=1,
                                                                   inference_seconds=time.monotonic() - t0))
        dur = time.monotonic() - t0
        u = datos.get("usage") or {}
        if self.coste is not None:
            self.coste.cargar(int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), estimado)
        usage = Usage(calls=1, prompt_tokens=int(u.get("prompt_tokens") or 0),
                      completion_tokens=int(u.get("completion_tokens") or 0), inference_seconds=dur)
        modelo = datos.get("model") or self.proveedor.model
        try:
            eleccion = datos["choices"][0]
            texto = eleccion["message"]["content"]
            motivo = eleccion.get("finish_reason")
        except (KeyError, IndexError, TypeError):
            return self._fallo("estructura inesperada en la respuesta", usage=usage, modelo=modelo)
        if not isinstance(texto, str):
            return self._fallo("respuesta sin contenido", usage=usage, modelo=modelo)
        if motivo == "length":
            self.ultimo_error = "salida cortada por max_tokens"
            return GenerationResult(text=texto, parsed=None, finish_reason=FinishReason.length,
                                    model=self._ref(modelo), usage=usage)
        if motivo != "stop":
            return self._fallo(f"finish_reason inesperado: {motivo!r}", texto, usage, modelo)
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


@dataclass
class OpenAICompatibleEmbeddings(_ClienteCompatible):
    """`EmbeddingModel` sobre `/embeddings`. Sin truncamiento: el servicio debe rechazar lo que no cabe."""

    def embed(self, texts: list[str], privacy: PrivacyClass) -> EmbeddingResult:
        self._comprobar(privacy)
        cuerpo: dict[str, Any] = {"model": self.proveedor.model, "input": list(texts), "encoding_format": "float"}
        if self.proveedor.params.get("input_type"):
            cuerpo["input_type"] = self.proveedor.params["input_type"]
        estimado = self.coste.reservar(sum(len(t) for t in texts), 0) if self.coste is not None else 0.0
        t0 = time.monotonic()
        datos = self._post("/embeddings", cuerpo)
        if self.coste is not None:
            self.coste.cargar(int((datos.get("usage") or {}).get("prompt_tokens") or 0), 0, estimado)
        filas = datos.get("data")
        if not isinstance(filas, list) or len(filas) != len(texts):
            raise ErrorIntegracion("respuesta de embeddings sin un vector por texto", codigo="respuesta_invalida")
        vectores = []
        for f in filas:
            v = (f or {}).get("embedding")
            if not isinstance(v, list) or not v or not all(isinstance(x, (int, float)) for x in v):
                raise ErrorIntegracion("vector de embedding no numérico", codigo="respuesta_invalida")
            vectores.append([float(x) for x in v])
        if len({len(v) for v in vectores}) != 1:
            raise ErrorIntegracion("vectores de dimensión distinta en una respuesta", codigo="respuesta_invalida")
        u = datos.get("usage") or {}
        return EmbeddingResult(vectors=vectores, dimension=len(vectores[0]),
                               model=ModelRef(provider_id=self.proveedor.provider_id, capability="embeddings",
                                              model=datos.get("model") or self.proveedor.model),
                               usage=Usage(calls=1, prompt_tokens=int(u.get("prompt_tokens") or 0),
                                           inference_seconds=time.monotonic() - t0))
