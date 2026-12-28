"""Trazabilidad por llamada, presupuesto de inferencia y relevo de proveedores.

Desarrollo nuevo (§11, §14). Una sola capa envuelve a cada proveedor real:

- `Traza`: un registro por llamada con proveedor, tipo, modelo, versión,
  función, configuración efectiva (sin secretos ni direcciones), privacidad,
  tamaño y hash de la entrada, tokens, tiempos (inferencia, carga, cola y
  pared), `finish_reason`, error, reintentos y cambio de proveedor;
- `Presupuesto`: suma la inferencia real (Ollama: `prompt_eval_duration +
  eval_duration`; otros: tiempo de pared de la llamada), lleva la carga en
  frío (`load_duration`) aparte y, al llegar al tope, rechaza la llamada
  siguiente sin enviarla (`PresupuestoAgotado`). Antes de cada llamada
  comprueba también que el prellenado estimado de la entrada cabe en lo que
  queda, y acota el plazo de la llamada a lo restante más la carga máxima;
- `ProveedorTrazado`: aplica la política de salida, los reintentos de
  transporte configurados (`params.max_retries`, por defecto 0: una sola capa
  de reintentos) y el relevo ordenado **solo hacia proveedores locales**: no
  hay caída automática a un externo.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, GenerationResult, ProviderConfig

from .errores import EnvioNoPermitido, ErrorIntegracion, PresupuestoAgotado
from .recursos import GuardaEnEspera
from .politica import PoliticaSalida
from .uso import respuestas_en_curso

#: Parámetros de configuración que se registran (nunca secretos ni direcciones).
PARAMS_TRAZABLES = ("num_ctx", "keep_alive", "timeout_s", "temperature", "seed", "concurrency", "max_retries",
                    "version", "digest", "input_type", "protocolo", "formato_json", "estricto", "esfuerzo",
                    "tokens_razonamiento", "version_api")
#: Fallos de transporte que admiten reintento (no los de contenido: longitud, JSON, vacío).
_TRANSPORTE = ("plazo_agotado", "modelo_no_disponible", "proveedor_no_disponible")

RECHAZADA_POR_PRESUPUESTO = "rechazada_por_presupuesto"
RECHAZADA_POR_POLITICA = "rechazada_por_politica"
REUTILIZADA_DEL_PUNTO_DE_CONTROL = "reutilizada_del_punto_de_control"

#: Tarea de la llamada en curso (pasada E, pasada R, verificación…). El contrato
#: 1.1.0 tiene un único puerto de generación y `GenerationRequest` no lleva la
#: tarea (propuesta: `GenerationRequest.task`); mientras, quien orquesta la
#: marca con `con_tarea` y, si un día la petición la trae, prevalece la suya.
TAREA: ContextVar[str | None] = ContextVar("s9k_tarea_ia", default=None)


@contextmanager
def con_tarea(nombre: str) -> Iterator[None]:
    marca = TAREA.set(nombre)
    try:
        yield
    finally:
        TAREA.reset(marca)


@dataclass
class RegistroLlamada:
    n: int
    momento: str
    funcion: str
    tarea: str
    proveedor_id: str
    tipo: str
    local: bool
    modelo: str
    version: str | None
    configuracion: dict[str, Any]
    privacidad: str
    entrada_caracteres: int
    entrada_sha256: str
    max_tokens: int | None = None
    tokens_entrada: int = 0
    tokens_salida: int = 0
    inferencia_s: float = 0.0
    prellenado_s: float | None = None
    generacion_s: float | None = None
    carga_s: float = 0.0
    cola_s: float = 0.0
    pared_s: float = 0.0
    finish_reason: str | None = None
    error: str | None = None
    intento: int = 1
    reintentos: int = 0
    cambio_de_proveedor: str | None = None
    estado: str = "enviada"            # enviada | rechazada_por_presupuesto | rechazada_por_politica | error
    rechazo: str | None = None
    estimacion: dict[str, Any] | None = None   # números con los que el presupuesto la rechazó
    sistema_caracteres: int = 0
    salida: str | None = None
    #: Respuesta de Ollama sin transformar: prompt_eval_count, eval_count, prompt_eval_duration,
    #: eval_duration, load_duration y total_duration (ns). None si el proveedor no es Ollama.
    ollama: dict[str, Any] | None = None


class Traza:
    """Registro en memoria; `volcar` lo escribe como JSONL fuera del repositorio."""

    def __init__(self, *, guardar_salidas: bool = False, diario: Path | None = None, historial: Any = None) -> None:
        self.llamadas: list[RegistroLlamada] = []
        #: `uso.HistorialUso`: cada llamada deja además su fila de uso (sin textos), con la bóveda y quién.
        self.historial = historial
        self.guardar_salidas = guardar_salidas
        self._lock = threading.Lock()
        #: JSONL que se escribe llamada a llamada (sobrevive a un proceso interrumpido).
        self.diario = diario

    def anotar(self, *, cfg: ProviderConfig | None = None, **kw: Any) -> RegistroLlamada:
        r = self._anotar(**kw)
        if self.historial is not None and cfg is not None:
            self.historial.registrar(r, cfg)
        return r

    def _anotar(self, **kw: Any) -> RegistroLlamada:
        with self._lock:
            r = RegistroLlamada(n=len(self.llamadas) + 1, momento=datetime.now(timezone.utc).isoformat(), **kw)
            self.llamadas.append(r)
            if self.diario is not None:
                with self.diario.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
            return r

    def resumen(self, clave: str = "funcion") -> dict[str, Any]:
        """Por función del puerto (`funcion`) o por tarea (`tarea`): enviadas, rechazadas, tokens y tiempos."""
        por: dict[str, dict[str, float]] = {}
        for r in self.llamadas:
            d = por.setdefault(getattr(r, clave), {
                "llamadas": 0, "rechazadas": 0, "rechazadas_por_presupuesto": 0, "errores": 0, "tokens_entrada": 0,
                "tokens_salida": 0, "tokens_entrada_estimados_rechazadas": 0, "inferencia_s": 0.0, "carga_s": 0.0,
                "pared_s": 0.0})
            if r.estado == REUTILIZADA_DEL_PUNTO_DE_CONTROL:
                d["reutilizadas_del_punto_de_control"] = d.get("reutilizadas_del_punto_de_control", 0) + 1
                continue
            if r.rechazo:
                d["rechazadas"] += 1
                if r.estado == RECHAZADA_POR_PRESUPUESTO:
                    d["rechazadas_por_presupuesto"] += 1
                    d["tokens_entrada_estimados_rechazadas"] += int((r.estimacion or {}).get("tokens_entrada_estimados", 0))
                continue
            d["llamadas"] += 1
            d["errores"] += 1 if r.finish_reason != FinishReason.stop.value else 0
            d["tokens_entrada"] += r.tokens_entrada
            d["tokens_salida"] += r.tokens_salida
            d["inferencia_s"] += r.inferencia_s
            d["carga_s"] += r.carga_s
            d["pared_s"] += r.pared_s
        return por

    def volcar(self, ruta: Path) -> None:
        with ruta.open("w", encoding="utf-8") as f:
            for r in self.llamadas:
                f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")


@dataclass
class Presupuesto:
    """Tope de segundos de inferencia real de una ejecución (la carga en frío no cuenta)."""

    tope_s: float
    carga_max_s: float = 300.0
    tokens_por_s_entrada: float = 12.0
    caracteres_por_token: float = 3.0
    consumido_s: float = 0.0
    carga_s: float = 0.0
    llamadas: int = 0
    rechazadas: int = 0
    agotado: bool = False
    #: Libro persistente del presupuesto: varias ejecuciones (o una interrumpida y su continuación)
    #: comparten UN tope. Al empezar se carga lo ya consumido; el tope del libro manda y no se reinicia.
    libro: Path | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if self.libro is not None and self.libro.exists():
            d = json.loads(self.libro.read_text(encoding="utf-8"))
            self.tope_s = float(d["tope_s"])
            self.consumido_s = float(d["consumido_s"])
            self.carga_s = float(d.get("carga_s", 0.0))
            if d.get("en_curso_desde"):
                # La ejecución anterior murió con una llamada en curso: se carga su pared hasta ahora
                # (cota superior; incluye la espera hasta el relanzamiento). El tope cuenta todos los intentos.
                perdida = max(0.0, time.time() - float(d["en_curso_desde"]))
                self.consumido_s += perdida
                self.interrumpida_cargada_s = round(perdida, 3)
            self.agotado = self.consumido_s >= self.tope_s
        self._guardar()

    def _guardar(self) -> None:
        if self.libro is None:
            return
        previo = json.loads(self.libro.read_text(encoding="utf-8")) if self.libro.exists() else {}
        d = {"tope_s": self.tope_s, "consumido_s": round(self.consumido_s, 3), "carga_s": round(self.carga_s, 3),
             "llamadas_total": int(previo.get("llamadas_total", 0)) + (self.llamadas - getattr(self, "_contadas", 0)),
             "en_curso_desde": getattr(self, "_en_curso", None)}
        self._contadas = self.llamadas
        tmp = self.libro.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(self.libro)

    @property
    def restante_s(self) -> float:
        return max(0.0, self.tope_s - self.consumido_s)

    def prellenado_estimado_s(self, caracteres: int) -> float:
        return math.ceil(caracteres / self.caracteres_por_token) / self.tokens_por_s_entrada

    def reservar(self, caracteres: int) -> float:
        """Antes de llamar: rechaza si no queda presupuesto. Devuelve el plazo máximo de la llamada."""
        with self._lock:
            estimado = self.prellenado_estimado_s(caracteres)
            if self.agotado or self.consumido_s >= self.tope_s or estimado > self.restante_s:
                self.agotado = True
                self.rechazadas += 1
                estimacion = {
                    "caracteres": caracteres,
                    "tokens_entrada_estimados": math.ceil(caracteres / self.caracteres_por_token),
                    "prellenado_estimado_s": round(estimado, 3), "restante_s": round(self.restante_s, 3),
                    "consumido_s": round(self.consumido_s, 3), "tope_s": self.tope_s,
                    "caracteres_por_token": self.caracteres_por_token, "tokens_por_s_entrada": self.tokens_por_s_entrada}
                raise PresupuestoAgotado(
                    f"presupuesto de inferencia agotado: {self.consumido_s:.1f}/{self.tope_s:.1f} s; "
                    f"la entrada necesitaría ~{estimado:.0f} s de prellenado", estimacion=estimacion)
            self._en_curso = time.time()     # si el proceso muere ahora, el siguiente intento la cobra
            self._guardar()
            return self.restante_s + self.carga_max_s

    def cargar(self, inferencia_s: float, carga_s: float) -> None:
        with self._lock:
            self.llamadas += 1
            self._en_curso = None
            self.consumido_s += max(0.0, inferencia_s)
            self.carga_s += max(0.0, carga_s)
            if self.consumido_s >= self.tope_s:
                self.agotado = True
            self._guardar()

    def estado(self) -> dict[str, Any]:
        return {"tope_s": self.tope_s, "consumido_s": round(self.consumido_s, 3), "carga_s": round(self.carga_s, 3),
                "interrumpida_cargada_s": getattr(self, "interrumpida_cargada_s", 0.0),
                "restante_s": round(self.restante_s, 3), "llamadas": self.llamadas, "rechazadas": self.rechazadas,
                "agotado": self.agotado}


class RespuestasPersistentes:
    """Punto de control de B para continuar un trabajo interrumpido (la caché de A vive en su proceso).

    Guarda en disco cada respuesta terminada (`stop`, texto no vacío) bajo una clave que incluye el
    proveedor, el modelo, la configuración efectiva, la privacidad, el límite de salida y el SHA-256
    del sistema, el prompt y el esquema. Una continuación con la misma petición la reutiliza sin
    llamar ni consumir presupuesto. Solo vale para el mismo trabajo: el directorio es de la ejecución
    (fuera del repositorio) y nunca se comparte entre bóvedas.
    """

    def __init__(self, raiz: Path, contexto: Sequence[Any] = ()) -> None:
        """`contexto`: ámbito(s) y clasificación(es) del trabajo (1.2.0). Entra en la clave: una
        respuesta obtenida con otro ámbito o clasificación nunca se reutiliza."""
        self.raiz = raiz
        self.contexto = [list(x) if isinstance(x, (list, tuple)) else x for x in contexto]
        raiz.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(raiz, 0o700)
        self.aciertos = 0
        self.guardadas = 0

    def clave(self, cfg: ProviderConfig, req: GenerationRequest) -> str:
        h = hashlib.sha256()
        cabeza = [cfg.provider_id, cfg.model, configuracion_efectiva(cfg), PrivacyClass(req.privacy).value,
                  req.max_tokens, req.temperature]
        if self.contexto:   # sin contexto, la clave es la de antes (puntos de control previos siguen valiendo)
            cabeza.append(self.contexto)
        for parte in (json.dumps(cabeza, sort_keys=True, default=str), req.system or "", req.prompt,
                      json.dumps(req.json_schema, sort_keys=True) if req.json_schema else ""):
            h.update(parte.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def obtener(self, clave: str) -> GenerationResult | None:
        f = self.raiz / f"{clave}.json"
        if not f.exists():
            return None
        self.aciertos += 1
        return GenerationResult.model_validate_json(f.read_text(encoding="utf-8"))

    def guardar(self, clave: str, res: GenerationResult) -> None:
        if res.finish_reason != FinishReason.stop or not (res.text or "").strip():
            return
        destino = self.raiz / f"{clave}.json"
        if destino.exists():
            self.sobrescritas = getattr(self, "sobrescritas", 0) + 1     # una respuesta ya obtenida, pedida otra vez
        tmp = self.raiz / f"{clave}.tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(res.model_dump_json())
        tmp.replace(destino)
        self.guardadas += 1


def configuracion_efectiva(cfg: ProviderConfig) -> dict[str, Any]:
    return {k: cfg.params[k] for k in PARAMS_TRAZABLES if k in cfg.params}


@dataclass
class Opcion:
    """Un proveedor concreto (configuración + instancia del modelo) dentro de la lista de una función."""

    cfg: ProviderConfig
    modelo: Any


class ProveedorTrazado:
    """`GenerativeModel` del contrato: política, presupuesto, reintentos, relevo local y traza."""

    def __init__(self, funcion: str, opciones: Sequence[Opcion], *, politica: PoliticaSalida, traza: Traza,
                 presupuesto: Presupuesto | None = None, respuestas: RespuestasPersistentes | None = None) -> None:
        if not opciones:
            raise ValueError("sin proveedores")
        primaria, *resto = opciones
        # Relevo solo hacia locales: ninguna caída automática a un externo.
        self.opciones = [primaria, *[o for o in resto if o.cfg.local]]
        self.funcion = funcion
        self.politica = politica
        self.traza = traza
        self.presupuesto = presupuesto
        self.respuestas = respuestas

    @property
    def proveedor(self) -> ProviderConfig:
        return self.opciones[0].cfg

    def _anotar(self, o: Opcion, req: GenerationRequest, entrada: str, **kw: Any):
        tarea = getattr(req, "task", None) or TAREA.get() or self.funcion
        return self.traza.anotar(
            cfg=o.cfg, funcion=self.funcion, tarea=str(tarea), sistema_caracteres=len(req.system or ""), proveedor_id=o.cfg.provider_id, tipo=o.cfg.kind.value, local=o.cfg.local,
            modelo=o.cfg.model, version=o.cfg.params.get("version") or o.cfg.params.get("digest"),
            configuracion=configuracion_efectiva(o.cfg), privacidad=PrivacyClass(req.privacy).value,
            entrada_caracteres=len(entrada), entrada_sha256=hashlib.sha256(entrada.encode("utf-8")).hexdigest(),
            max_tokens=req.max_tokens, **kw)

    def generate(self, request: GenerationRequest) -> GenerationResult:
        entrada = (request.system or "") + "\n" + request.prompt
        ultimo: GenerationResult | None = None
        rechazos: list[str] = []
        anterior: str | None = None
        caido: ErrorIntegracion | None = None
        for o in self.opciones:
            motivo = self.politica.motivo_rechazo(request.privacy, o.cfg)
            if motivo:
                self._anotar(o, request, entrada, rechazo=motivo, estado=RECHAZADA_POR_POLITICA)
                rechazos.append(f"{o.cfg.provider_id}: {motivo}")
                continue
            cambio = f"{anterior}->{o.cfg.provider_id}" if anterior else None
            reintentos = int(o.cfg.params.get("max_retries", 0))
            for intento in range(1, reintentos + 2):
                try:
                    ultimo = self._una(o, request, entrada, intento, cambio)
                except ErrorIntegracion as exc:
                    # Un local caído (se declara pasajero, tras sus propios reintentos): relevo al siguiente local; si
                    # no queda ninguno que responda, sale la excepción y el trabajo espera en la cola. La guarda que
                    # deniega no es una caída: ningún otro local puede usarse en su lugar.
                    if isinstance(exc, GuardaEnEspera) or not (o.cfg.local and getattr(exc, "pasajero", False)):
                        raise
                    caido = exc
                    break
                err = getattr(o.modelo, "ultimo_error", None) or ""
                if (ultimo.finish_reason != FinishReason.error or not err.startswith(_TRANSPORTE)
                        or "autenticacion_rechazada" in err):
                    break
            if ultimo is not None and ultimo.finish_reason != FinishReason.error:
                return ultimo
            anterior = o.cfg.provider_id
        if caido is not None:
            # Ningún local respondió bien y alguno está caído: se espera (el trabajo vuelve a la cola) en vez de dar
            # por fallida la petición con el error del otro.
            raise caido
        if ultimo is None:
            raise EnvioNoPermitido("ningún proveedor admite esta petición: " + "; ".join(rechazos))
        return ultimo

    def _una(self, o: Opcion, req: GenerationRequest, entrada: str, intento: int, cambio: str | None) -> GenerationResult:
        # Las del conjunto o, si no tiene, las del trabajo en curso (el worker: una por trabajo y bóveda).
        respuestas = self.respuestas if self.respuestas is not None else respuestas_en_curso()
        clave = respuestas.clave(o.cfg, req) if respuestas is not None else None
        if clave is not None:
            previa = respuestas.obtener(clave)
            if previa is not None:   # continuación: ni llamada ni presupuesto
                self._anotar(o, req, entrada, tokens_entrada=previa.usage.prompt_tokens,
                             tokens_salida=previa.usage.completion_tokens, finish_reason=previa.finish_reason.value,
                             estado=REUTILIZADA_DEL_PUNTO_DE_CONTROL, intento=intento, reintentos=intento - 1)
                return previa
        if self.presupuesto is not None:
            try:
                plazo = self.presupuesto.reservar(len(entrada))
            except PresupuestoAgotado as exc:
                self._anotar(o, req, entrada, rechazo=f"{RECHAZADA_POR_PRESUPUESTO}: {exc}",
                             estado=RECHAZADA_POR_PRESUPUESTO, estimacion=exc.estimacion)
                raise
            if hasattr(o.modelo, "plazo_maximo_s"):
                o.modelo.plazo_maximo_s = plazo
        t0 = time.monotonic()
        try:
            res: GenerationResult = o.modelo.generate(req)
        except ErrorIntegracion as exc:
            pared = time.monotonic() - t0
            if self.presupuesto is not None:
                self.presupuesto.cargar(pared, 0.0)   # sin métricas: se cuenta la pared entera
            self._anotar(o, req, entrada, pared_s=pared, error=f"{exc.codigo}: {exc}", estado="error", intento=intento,
                         reintentos=intento - 1, cambio_de_proveedor=cambio)
            raise
        pared = time.monotonic() - t0
        m = getattr(o.modelo, "ultima_metrica", None) or {}
        inferencia = float(m.get("inferencia_s", res.usage.inference_seconds))
        carga = float(m.get("load_s", res.usage.cold_load_seconds))
        if not m and res.finish_reason == FinishReason.error and not res.usage.inference_seconds:
            inferencia = max(0.0, pared - carga)    # cortada sin métricas: cuenta lo que pudo inferir
        if self.presupuesto is not None:
            self.presupuesto.cargar(inferencia, carga)
        self._anotar(o, req, entrada, tokens_entrada=res.usage.prompt_tokens, tokens_salida=res.usage.completion_tokens,
                     inferencia_s=round(inferencia, 3), prellenado_s=m.get("prompt_eval_s"),
                     generacion_s=m.get("eval_s"), carga_s=round(carga, 3), cola_s=round(res.usage.queue_seconds, 3),
                     pared_s=round(pared, 3), finish_reason=res.finish_reason.value,
                     estado="enviada" if res.finish_reason == FinishReason.stop else "error",
                     error=getattr(o.modelo, "ultimo_error", None), intento=intento, reintentos=intento - 1,
                     cambio_de_proveedor=cambio, ollama=m.get("ollama"),
                     salida=res.text if self.traza.guardar_salidas else None)
        if clave is not None:
            respuestas.guardar(clave, res)
        return res


class EmbeddingsTrazados:
    """`EmbeddingModel` con política y traza. Sin relevo: no se mezclan espacios vectoriales."""

    def __init__(self, opcion: Opcion, *, politica: PoliticaSalida, traza: Traza) -> None:
        self.opcion = opcion
        self.politica = politica
        self.traza = traza

    @property
    def proveedor(self) -> ProviderConfig:
        return self.opcion.cfg

    def __getattr__(self, nombre: str) -> Any:     # `vectores`, `recurso`, `dimension`… del modelo local
        return getattr(self.opcion.modelo, nombre)

    def embed(self, texts: list[str], privacy: PrivacyClass):
        o = self.opcion
        entrada = "\n".join(texts)
        base = dict(cfg=o.cfg, funcion="embeddings", tarea=TAREA.get() or "embeddings", proveedor_id=o.cfg.provider_id, tipo=o.cfg.kind.value, local=o.cfg.local,
                    modelo=o.cfg.model, version=o.cfg.params.get("version"), configuracion=configuracion_efectiva(o.cfg),
                    privacidad=PrivacyClass(privacy).value, entrada_caracteres=len(entrada),
                    entrada_sha256=hashlib.sha256(entrada.encode("utf-8")).hexdigest())
        motivo = self.politica.motivo_rechazo(privacy, o.cfg)
        if motivo:
            self.traza.anotar(**base, rechazo=motivo, estado=RECHAZADA_POR_POLITICA)
            raise EnvioNoPermitido(f"{o.cfg.provider_id}: {motivo}")
        t0 = time.monotonic()
        try:
            res = o.modelo.embed(texts, privacy)
        except ErrorIntegracion as exc:
            self.traza.anotar(**base, pared_s=round(time.monotonic() - t0, 3), error=f"{exc.codigo}: {exc}", estado="error")
            raise
        self.traza.anotar(**base, tokens_entrada=res.usage.prompt_tokens, inferencia_s=round(res.usage.inference_seconds, 3),
                          carga_s=round(res.usage.cold_load_seconds, 3), pared_s=round(time.monotonic() - t0, 3),
                          finish_reason="stop")
        return res
