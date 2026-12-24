"""Proveedores compatibles con la API de OpenAI (`openai_compatible`).

Copiado y adaptado de `legacy/v3/data-engine/app/external_ai/openai_compatible.py@v3-archivada`
(`OpenAICompatibleProvider._post_chat`, clave obtenida en cada envío y nunca
guardada) y de `legacy/v3/data-engine/app/external_processing/providers/nvidia.py@v3-archivada`
(`_post` con transporte sin redirecciones, plazo de pared y tope de bytes;
`chat_json`, `embed` y `_map_http_error`; errores con texto propio y `from None`).

Sirve para cualquier servicio con `/chat/completions` y `/embeddings` de esa
interfaz: OpenAI, NVIDIA y un servidor local compatible. Anthropic y Gemini
tienen adaptador propio en `nativos.py` (su punto compatible no basta) y
heredan de aquí la política, el coste, las credenciales y el transporte.

Las diferencias entre servicios compatibles son configuración (`params`), nunca nombres de modelo:
`formato_json` (`json_object`, `json_schema` o `ninguno`), `estricto`, `param_limite` (`max_tokens` o
`max_completion_tokens`), `enviar_temperatura`, `esfuerzo`, `sin_almacenar` y `tokens_razonamiento`
(margen que se suma al límite de salida cuando el modelo razona dentro de él; también se reserva).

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

import fcntl
import http.client
import json
import math
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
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

from . import http_seguro
from .credenciales import ResolutorCredenciales
from .errores import (
    ConfiguracionInvalida,
    CosteAgotado,
    CredencialNoDisponible,
    DestinoNoPermitido,
    EnvioNoPermitido,
    ErrorIntegracion,
    PlazoAgotado,
    ProveedorNoDisponible,
    SecretoEnCarga,
)
from .http_seguro import leer_acotado
from .politica import PoliticaSalida
from .uso import anotar_incidencia

#: Incidencia de un servidor local que rechaza la credencial (401/403): error de configuración.
CREDENCIAL_RECHAZADA = "credencial_rechazada"
from .seguridad import asegurar_sin_secretos, buscar_secretos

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


@dataclass(frozen=True)
class Reserva:
    entrada_eur: float
    salida_eur: float

    @property
    def total(self) -> float:
        return self.entrada_eur + self.salida_eur


@dataclass
class LimiteCoste:
    """Tope de gasto de un proveedor externo. Antes de enviar se anota el máximo que puede costar (un token
    por byte UTF-8 de entrada, salida = `max_tokens`); si no cabe en lo que queda, no se envía. Después se
    sustituye por lo que declara el servicio (`usage`); la parte que no declare se queda en su máximo. Lo
    reservado cuenta desde antes de enviar: dos llamadas simultáneas no caben por separado en el mismo
    hueco y una interrupción a mitad queda cobrada. `max_llamadas` limita además el número de peticiones
    (lo único que frena un servicio gratuito). Con `libro`, gasto y llamadas se conservan entre
    ejecuciones y se comparten entre procesos (los topes no se reinician)."""

    tope_eur: float
    precio_entrada_eur_mtok: float
    precio_salida_eur_mtok: float
    libro: Path | None = None
    max_llamadas: int | None = None
    gastado_eur: float = 0.0
    llamadas: int = 0
    rechazadas: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        valores = (self.tope_eur, self.precio_entrada_eur_mtok, self.precio_salida_eur_mtok)
        if not all(math.isfinite(v) for v in valores) or min(valores) < 0:
            raise ConfiguracionInvalida("el límite de coste y los precios deben ser números finitos no negativos")
        self._releer()

    def _releer(self) -> None:
        if self.libro is not None and self.libro.exists():
            try:
                d = json.loads(self.libro.read_text(encoding="utf-8"))
                gastado, llamadas = float(d["gastado_eur"]), int(d.get("llamadas", 0))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                gastado, llamadas = math.nan, 0
            if not (math.isfinite(gastado) and gastado >= 0 and llamadas >= 0):   # ilegible: nunca se da por cero
                raise ConfiguracionInvalida("el libro de coste del proveedor no se puede leer; no se envía nada")
            self.gastado_eur, self.llamadas = gastado, llamadas

    @contextmanager
    def _exclusivo(self):
        """Un solo escritor del gasto: entre hilos y, con libro, entre procesos."""
        with self._lock:
            if self.libro is None:
                yield
                return
            with self.libro.with_suffix(".cerrojo").open("a") as cerrojo:
                fcntl.flock(cerrojo, fcntl.LOCK_EX)
                self._releer()
                yield
                tmp = self.libro.with_suffix(".tmp")
                tmp.write_text(json.dumps({"tope_eur": self.tope_eur, "gastado_eur": round(self.gastado_eur, 12),
                                           "llamadas": self.llamadas}), encoding="utf-8")
                tmp.replace(self.libro)

    def coste(self, entrada_tokens: float, salida_tokens: float) -> float:
        return (entrada_tokens * self.precio_entrada_eur_mtok + salida_tokens * self.precio_salida_eur_mtok) / 1e6

    def reservar(self, bytes_entrada: int, max_salida_tokens: int) -> Reserva:
        with self._exclusivo():
            if self.max_llamadas is not None and self.llamadas >= self.max_llamadas:
                self.rechazadas += 1
                raise CosteAgotado(f"tope de llamadas del proveedor: {self.llamadas} de {self.max_llamadas}")
            r = Reserva(self.coste(bytes_entrada, 0), self.coste(0, max_salida_tokens))
            if self.gastado_eur + r.total > self.tope_eur:
                self.rechazadas += 1
                raise CosteAgotado(f"tope de coste del proveedor: gastado {self.gastado_eur:.4f} de "
                                   f"{self.tope_eur:.4f} EUR; la petición podría costar {r.total:.4f} EUR")
            self.gastado_eur += r.total
            self.llamadas += 1
            return r

    def cargar(self, entrada_tokens: int | None, salida_tokens: int | None, reserva: Reserva) -> float:
        """Sustituye lo reservado por lo real. `None`: el servicio no lo dijo y se queda lo reservado."""
        with self._exclusivo():
            real = ((reserva.entrada_eur if entrada_tokens is None else self.coste(entrada_tokens, 0))
                    + (reserva.salida_eur if salida_tokens is None else self.coste(0, salida_tokens)))
            self.gastado_eur = max(0.0, self.gastado_eur + real - reserva.total)
            return real

    def liberar(self, reserva: Reserva) -> None:
        """La petición no se envió o el servicio la rechazó (4xx): no cuesta."""
        with self._exclusivo():
            self.gastado_eur = max(0.0, self.gastado_eur - reserva.total)
            self.llamadas = max(0, self.llamadas - 1)

    def estado(self) -> dict[str, Any]:
        return {"tope_eur": self.tope_eur, "gastado_eur": round(self.gastado_eur, 6), "llamadas": self.llamadas,
                "max_llamadas": self.max_llamadas, "rechazadas": self.rechazadas}


def limite_desde_proveedor(cfg: ProviderConfig, libros: Path | None = None) -> LimiteCoste:
    """El límite de coste declarado en `params`; sin él, un externo no se puede usar (falla cerrado).
    Con algún precio a cero el tope de gasto no frena: se exige un tope explícito de llamadas."""
    faltan = [k for k in PARAMS_COSTE if k not in cfg.params]
    if faltan:
        raise ConfiguracionInvalida(f"{cfg.provider_id}: proveedor externo sin límite de coste declarado "
                                    f"(faltan {', '.join(faltan)})")
    maximo = cfg.params.get("max_llamadas")
    try:
        valores = [float(cfg.params[k]) for k in PARAMS_COSTE]
        maximo = None if maximo is None else int(maximo)
    except (TypeError, ValueError, OverflowError):
        raise ConfiguracionInvalida(f"{cfg.provider_id}: límite de coste no numérico") from None
    if maximo is None and not min(valores[1:]) > 0:
        raise ConfiguracionInvalida(f"{cfg.provider_id}: con un precio a cero hace falta un tope de llamadas (max_llamadas)")
    return LimiteCoste(*valores, libro=(libros / f"coste-{cfg.provider_id}.json") if libros is not None else None,
                       max_llamadas=maximo)


_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|(.))", re.DOTALL)


def repite_credencial(valor: Any, clave: str) -> bool:
    """¿Aparece la credencial en alguna cadena (o clave) de lo recibido, también escrita con escapes JSON?
    El texto del modelo puede ser a su vez JSON: se deshacen los escapes hasta que no quede ninguno."""
    pendientes = [valor]
    while pendientes:
        v = pendientes.pop()
        if isinstance(v, dict):
            pendientes += [*v.keys(), *v.values()]
        elif isinstance(v, list):
            pendientes += v
        elif isinstance(v, str):
            while True:
                if clave in v:
                    return True
                sin = _ESCAPE.sub(lambda m: chr(int(m[1], 16)) if m[1] else m[2], v)
                if sin == v:
                    break
                v = sin
    return False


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


def _entero(x: Any) -> int | None:
    """Recuento declarado por el servicio: ausente, extraño o negativo es «sin dato» (None), no cero."""
    return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else None


def _bytes(*textos: str | None) -> int:
    return sum(len((t or "").encode("utf-8", "replace")) for t in textos)


def _dic(x: Any) -> dict[str, Any]:
    return x if isinstance(x, dict) else {}


#: Forma de un nombre de modelo, en la configuración y en lo que declara el servicio.
MODELO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")


def modelo_declarado(modelo: Any, configurado: str) -> str:
    """El modelo que dice haber usado el servicio, si tiene forma de nombre de modelo; si no, el configurado."""
    return modelo if isinstance(modelo, str) and MODELO_RE.fullmatch(modelo) and not buscar_secretos(modelo) else configurado


@dataclass
class Respuesta:
    """Lo que se extrae de una respuesta, igual para todos los servicios. `motivo` None = no terminó bien."""

    texto: Any
    motivo: FinishReason | None
    crudo: Any = None           # motivo tal como lo da el servicio
    rechazo: str | None = None  # explicación propia si el servicio se negó a responder


@dataclass
class _ClienteCompatible:
    proveedor: ProviderConfig
    base_url: str
    credenciales: ResolutorCredenciales | None = None
    politica: PoliticaSalida = field(default_factory=PoliticaSalida)
    timeout_s: float = 180.0
    #: Transporte. Por defecto, el que corresponde a lo declarado (red propia o servicio público).
    abrir: Callable[..., Any] | None = field(default=None, repr=False)
    max_respuesta_bytes: int = MAX_RESPUESTA_BYTES
    #: Tope de gasto (obligatorio para externos al construir el conjunto de proveedores).
    coste: LimiteCoste | None = None
    ultimo_error: str | None = field(default=None, init=False)
    plazo_maximo_s: float | None = field(default=None, init=False)
    #: Pausa entre intentos con un servidor LOCAL caído (None: la de `generacion.PAUSA_CAIDO_S`).
    pausa_sin_conexion_s: float | None = None

    def __post_init__(self) -> None:
        if self.proveedor.kind != ProviderKind.openai_compatible:
            raise ProveedorNoDisponible(f"{self.proveedor.provider_id}: no es openai_compatible")
        self.base_url = validar_url_base(self.base_url)
        http_seguro.comprobar_destino(self.base_url, local=self.proveedor.local)
        if self.abrir is None:
            self.abrir = http_seguro.abrir_local if self.proveedor.local else http_seguro.abrir_externo

    def _cabeceras(self, clave: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {clave}"} if clave else {}

    @contextmanager
    def _con_coste(self, bytes_entrada: int, max_salida: int):
        """Reserva antes de enviar y liquida pase lo que pase. El cuerpo del `with` anota el uso con
        `cuenta(entrada, salida)`; lo que no anote se queda cobrado por su máximo. Solo se libera lo que no
        se llegó a enviar o el servicio rechazó con 4xx."""
        if self.coste is None:
            yield lambda entrada, salida: None
            return
        reserva = self.coste.reservar(bytes_entrada, max_salida)
        uso: list[int | None] = [None, None]
        try:
            yield lambda entrada, salida: uso.__setitem__(slice(None), [entrada, salida])
        except ErrorIntegracion as exc:           # sin `sin_coste` pudo consumir: queda cobrada entera
            if exc.sin_coste:
                self.coste.liberar(reserva)
            raise
        self.coste.cargar(*uso, reserva)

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
            clave = self.credenciales.obtener(self.proveedor.secret_ref, self.base_url)
        asegurar_sin_secretos(cuerpo, credencial=clave)
        cab = {"Content-Type": "application/json", "Accept": "application/json"}
        cab.update(self._cabeceras(clave))
        req = urllib.request.Request(self.base_url + ruta, data=json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
                                     headers=cab, method="POST")
        plazo = self.timeout_s if self.plazo_maximo_s is None else max(1.0, min(self.timeout_s, self.plazo_maximo_s))
        limite = time.monotonic() + plazo
        try:
            with self.abrir(req, timeout=plazo) as resp:
                crudo = leer_acotado(resp, self.max_respuesta_bytes, deadline=limite, que="respuesta del proveedor")
        except urllib.error.HTTPError as exc:
            error = ProveedorNoDisponible(_error_http(exc.code))
            error.sin_coste = 400 <= exc.code < 500     # con 5xx pudo haberse procesado y cobrado
            error.caida, error.del_fragmento = exc.code >= 500, exc.code >= 500
            raise error from None
        except (socket.timeout, TimeoutError, PlazoAgotado):
            error = ErrorIntegracion("tiempo agotado contra el proveedor", codigo="plazo_agotado")
            # El plazo recortado por el presupuesto que queda no es una caída del servidor.
            error.caida = error.del_fragmento = self.plazo_maximo_s is None or self.plazo_maximo_s >= self.timeout_s
            raise error from None
        except urllib.error.URLError as exc:
            error = ProveedorNoDisponible(f"proveedor inalcanzable ({type(exc.reason).__name__})")
            error.sin_coste = getattr(exc.reason, "s9k_sin_conexion", False)
            error.caida = True
            raise error from None
        except (OSError, http.client.HTTPException) as exc:     # ya enviado: pudo costar
            error = ErrorIntegracion(f"conexión cortada por el proveedor ({type(exc).__name__})", codigo="conexion_cortada")
            error.caida = True
            raise error from None
        try:
            datos = json.loads(crudo.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise ErrorIntegracion("el proveedor devolvió algo que no es JSON", codigo="respuesta_invalida") from None
        if clave and repite_credencial(datos, clave):     # no debe llegar a trazas, avisos ni documentos
            raise ErrorIntegracion("la respuesta del proveedor repite la credencial; se descarta", codigo="respuesta_invalida")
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

    def _caida_local(self, exc: ErrorIntegracion, intentos: int) -> GenerationResult | None:
        """Un servidor LOCAL compatible con OpenAI caído, como Ollama (`generacion`): se repite la petición unas
        pocas veces atendiendo pausa, cancelación y parada; después, si el servidor responde a lo barato y el fallo
        puede ser de la petición (plazo o 5xx), falla solo el fragmento; si no, sale `ServidorLocalCaido`
        (pasajera) y el trabajo espera. None = repetir."""
        from . import generacion
        motivo = None if intentos >= generacion.MAX_INTENTOS_CAIDO else generacion.esperar_caido(
            generacion.PAUSA_CAIDO_S if self.pausa_sin_conexion_s is None else self.pausa_sin_conexion_s,
            f"{self.proveedor.provider_id}: no disponible ({exc.codigo})")
        if intentos < generacion.MAX_INTENTOS_CAIDO and not motivo:
            return None
        sondeo = self._sondeo() if not motivo and getattr(exc, "del_fragmento", False) else "caido"
        if sondeo == "credencial":
            # 401/403 a lo barato: no es que «responda», es que la credencial no vale. Error de configuración,
            # con incidencia clara (sin la credencial), nunca un fragmento fallido.
            mensaje = (f"{self.proveedor.provider_id}: el servidor local rechaza la credencial (401/403); "
                       "revisa la credencial o la configuración del proveedor")
            anotar_incidencia(CREDENCIAL_RECHAZADA, mensaje)
            raise ConfiguracionInvalida(mensaje) from exc
        if sondeo == "responde":
            mensaje = f"el servidor responde, pero esta petición da {exc.codigo} tras {intentos} intentos"
            anotar_incidencia(generacion.FRAGMENTO_NO_PROCESABLE, mensaje)
            return self._fallo(f"{generacion.FRAGMENTO_NO_PROCESABLE}: {mensaje}",
                               usage=Usage(calls=intentos, failures=intentos))
        raise generacion.ServidorLocalCaido(f"{exc.codigo}: tras {intentos} intento(s)"
                                            f"{'; ' + motivo if motivo else ''}") from exc

    def _sondeo(self) -> str:
        """Consulta barata al servidor LOCAL (`GET /models`, un intento): «responde», «caido» o «credencial» (401 o
        403). La credencial va solo si se guardó para ESTE destino (el almacén la liga a la URL base: para otra
        dirección no se puede descifrar) y solo a un local; si no se puede obtener, la consulta va sin ella."""
        cab = {"Accept": "application/json"}
        if self.proveedor.local and self.proveedor.secret_ref and self.credenciales is not None:
            try:
                clave = self.credenciales.obtener(self.proveedor.secret_ref, self.base_url)
            except ErrorIntegracion:
                clave = None
            if clave:
                cab.update(self._cabeceras(clave))
        try:
            with self.abrir(urllib.request.Request(self.base_url + "/models", headers=cab, method="GET"),
                            timeout=10) as resp:
                codigo = resp.status
        except urllib.error.HTTPError as exc:
            codigo = exc.code
        except Exception:  # noqa: BLE001 - sin respuesta: caído
            return "caido"
        if codigo in (401, 403):
            return "credencial"
        return "responde" if codigo < 500 else "caido"

    def _fallo(self, motivo: str, texto: str = "", usage: Usage | None = None, modelo: str | None = None) -> GenerationResult:
        self.ultimo_error = motivo
        u = usage or Usage(calls=1, failures=1)
        if u.failures == 0:
            u = u.model_copy(update={"failures": 1})
        return GenerationResult(text=texto, parsed=None, finish_reason=FinishReason.error, model=self._ref(modelo), usage=u)

    # ---- lo que cambia de un servicio a otro (ver `nativos.py`) ----
    def _limite_salida(self, request: GenerationRequest) -> int:
        return request.max_tokens + int(self.proveedor.params.get("tokens_razonamiento", 0))

    def _peticion(self, request: GenerationRequest) -> tuple[str, dict[str, Any]]:
        p = self.proveedor.params
        mensajes = ([{"role": "system", "content": request.system}] if request.system else [])
        mensajes.append({"role": "user", "content": request.prompt})
        cuerpo: dict[str, Any] = {"model": self.proveedor.model, "messages": mensajes,
                                  p.get("param_limite", "max_tokens"): self._limite_salida(request), "stream": False}
        if p.get("enviar_temperatura", True):
            cuerpo["temperature"] = request.temperature
        if p.get("esfuerzo"):
            cuerpo["reasoning_effort"] = p["esfuerzo"]
        if p.get("sin_almacenar"):
            cuerpo["store"] = False
        formato = p.get("formato_json", "json_object")
        if request.json_schema is not None and formato == "json_schema":
            cuerpo["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "respuesta", "schema": request.json_schema, "strict": bool(p.get("estricto", False))}}
        elif request.json_schema is not None and formato == "json_object":
            cuerpo["response_format"] = {"type": "json_object"}
        return "/chat/completions", cuerpo

    def _uso(self, datos: dict[str, Any]) -> tuple[int | None, int | None]:
        u = _dic(datos.get("usage"))
        return _entero(u.get("prompt_tokens")), _entero(u.get("completion_tokens"))

    def _modelo(self, datos: dict[str, Any]) -> Any:
        return datos.get("model")

    def _extraer(self, datos: dict[str, Any]) -> Respuesta:
        eleccion = datos["choices"][0]
        mensaje, crudo = eleccion["message"], eleccion.get("finish_reason")
        return Respuesta(mensaje.get("content"), {"stop": FinishReason.stop, "length": FinishReason.length}.get(crudo),
                         crudo, "el modelo se negó a responder" if mensaje.get("refusal") else None)

    # ---- común a todos los servicios ----
    def generate(self, request: GenerationRequest) -> GenerationResult:
        self._comprobar(request.privacy)
        self.ultimo_error = None
        ruta, cuerpo = self._peticion(request)
        esquema = json.dumps(request.json_schema, ensure_ascii=False) if request.json_schema is not None else ""
        t0 = time.monotonic()
        intentos = 0
        while True:
            try:
                with self._con_coste(_bytes(request.prompt, request.system, esquema), self._limite_salida(request)) as cuenta:
                    datos = self._post(ruta, cuerpo)
                    entrada, salida = self._uso(datos)
                    cuenta(entrada or None, salida)     # una entrada de cero tokens no existe: es «sin dato»
            except (CosteAgotado, CredencialNoDisponible, SecretoEnCarga, DestinoNoPermitido, ConfiguracionInvalida):
                raise   # bloqueo de seguridad: explícito, nunca un resultado más
            except ErrorIntegracion as exc:
                if self.proveedor.local and getattr(exc, "caida", False):
                    intentos += 1
                    r = self._caida_local(exc, intentos)
                    if r is None:
                        continue
                    return r
                return self._fallo(f"{exc.codigo}: {exc}", usage=Usage(calls=1, failures=1,
                                                                       inference_seconds=time.monotonic() - t0))
            break
        usage = Usage(calls=1, prompt_tokens=entrada or 0, completion_tokens=salida or 0,
                      inference_seconds=time.monotonic() - t0)
        modelo = modelo_declarado(self._modelo(datos), self.proveedor.model)
        try:
            r = self._extraer(datos)
        except (KeyError, IndexError, TypeError, AttributeError):
            return self._fallo("estructura inesperada en la respuesta", usage=usage, modelo=modelo)
        texto = r.texto
        if r.rechazo:
            return self._fallo(r.rechazo, texto if isinstance(texto, str) else "", usage, modelo)
        if r.motivo == FinishReason.length:     # puede llegar sin texto: el límite se gastó en razonar
            self.ultimo_error = "salida cortada por max_tokens"
            return GenerationResult(text=texto if isinstance(texto, str) else "", parsed=None,
                                    finish_reason=FinishReason.length, model=self._ref(modelo), usage=usage)
        if not isinstance(texto, str):
            return self._fallo("respuesta sin contenido", usage=usage, modelo=modelo)
        if r.motivo != FinishReason.stop:
            # El motivo lo escribe el servicio: solo se repite si tiene forma de código.
            crudo = r.crudo if isinstance(r.crudo, str) and re.fullmatch(r"[A-Za-z_]{1,40}", r.crudo) else "desconocido"
            return self._fallo(f"finish_reason inesperado: {crudo!r}", texto, usage, modelo)
        if not texto.strip():
            return self._fallo("salida vacía anómala", texto, usage, modelo)
        parsed = None
        if request.json_schema is not None:
            try:
                parsed = json.loads(texto)
            except (json.JSONDecodeError, RecursionError):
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
        t0 = time.monotonic()
        with self._con_coste(_bytes(*texts), 0) as cuenta:
            datos = self._post("/embeddings", cuerpo)
            entrada = _entero(_dic(datos.get("usage")).get("prompt_tokens"))
            cuenta(entrada or None, 0)
        filas = datos.get("data")
        if not isinstance(filas, list) or len(filas) != len(texts):
            raise ErrorIntegracion("respuesta de embeddings sin un vector por texto", codigo="respuesta_invalida")
        vectores = []
        for f in filas:
            v = _dic(f).get("embedding")
            if not isinstance(v, list) or not v or not all(isinstance(x, (int, float)) for x in v):
                raise ErrorIntegracion("vector de embedding no numérico", codigo="respuesta_invalida")
            vectores.append([float(x) for x in v])
        if len({len(v) for v in vectores}) != 1:
            raise ErrorIntegracion("vectores de dimensión distinta en una respuesta", codigo="respuesta_invalida")
        return EmbeddingResult(vectors=vectores, dimension=len(vectores[0]),
                               model=ModelRef(provider_id=self.proveedor.provider_id, capability="embeddings",
                                              model=modelo_declarado(datos.get("model"), self.proveedor.model)),
                               usage=Usage(calls=1, prompt_tokens=entrada or 0,
                                           inference_seconds=time.monotonic() - t0))
