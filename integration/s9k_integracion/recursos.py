"""Coordinador de recursos del producto: admisión de tareas pesadas por memoria, sin intervención humana.

Desarrollo nuevo (orden del propietario del 20-12, §4). Sustituye el cerrojo manual
(`flock pesado.lock`) por una cola con reservas de memoria declaradas por tipo de tarea:

- **Reserva por tipo** (`TIPOS`): cada tarea pesada declara cuánta memoria puede llegar a usar
  (medido, no supuesto) y, si carga Stanza, la ventana lingüística máxima con la que esa cifra
  se cumple.
- **Admisión** (dos condiciones, ambas necesarias):
  1. presupuesto estático: la suma de las reservas vivas más la nueva no supera la
     `capacidad_mib` asignada a las tareas pesadas (tabla del presupuesto de la máquina en
     `INFORME_B02_4.md`);
  2. memoria real: `MemAvailable` (``/proc/meminfo``) menos lo que las reservas vivas aún
     pueden crecer (reserva − RSS actual de sus procesos) menos un margen cubre la reserva nueva.
- **Cola sin inanición**: se admite por orden de llegada. Una tarea posterior puede adelantar
  a la primera de la cola mientras esta lleve esperando menos de `max_adelanto_s`; pasado ese
  tiempo nadie la adelanta, las reservas vivas terminan y entra.
- **Liberación automática**: una reserva pertenece a procesos concretos (pid + instante de
  arranque, para no confundir un pid reutilizado). Si todos han muerto (fallo, `kill -9`, OOM),
  la reserva se retira en la siguiente consulta; lo mismo con una petición en cola cuyo
  proceso ya no existe. Nadie tiene que limpiar a mano.
- **Varios procesos**: el estado vive en un directorio (fuera del repositorio) y se modifica
  bajo `fcntl.flock`, de modo que el worker, las evaluaciones y las comprobaciones de los
  equipos comparten una sola cola.

Uso desde línea de órdenes (sustituye a ``flock <cerrojo de tareas pesadas> orden…``):

    python -m s9k_integracion.recursos ejecutar --tipo evaluacion -- python -m s9k_integracion.comprobacion …
    python -m s9k_integracion.recursos estado          # JSON para la web: cola, reservas y límites
    python -m s9k_integracion.recursos tipos           # tabla de reservas

Directorio por defecto: ``S9K_RECURSOS_DIR`` (obligatorio fuera de pruebas; nunca dentro del repo).
"""
from __future__ import annotations

import argparse
import atexit
import contextlib
import ctypes
import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from .errores import ErrorIntegracion, ParadaFinal, RecursosInsuficientes


@dataclass(frozen=True)
class TipoTarea:
    reserva_mib: int
    descripcion_es: str
    #: Ventana lingüística máxima (caracteres) con la que la reserva se cumple; None si no carga Stanza.
    ventana_max: int | None = None
    #: Carga Stanza (con correferencia): excluyente con cualquier fase que use el modelo generativo.
    usa_stanza: bool = False
    #: Usa el modelo generativo de Ollama (fase LLM): excluyente con Stanza.
    usa_llm: bool = False
    #: Operación pesada: antes de admitirla se consulta la vigilancia (§4). Las ligeras no la esperan.
    pesada: bool = True


@dataclass(frozen=True)
class PresupuestoMaquina:
    """Presupuesto de memoria de la máquina del producto (8 GB, sin swap), en MiB.

    Lo residente fijo (sistema, Neo4j, visor y worker) se descuenta del objetivo; lo que queda es
    la capacidad de las tareas pesadas que admite el coordinador. Neo4j figura con su límite
    (`mem_limit`), no con su uso: puede crecer hasta él. 1280 (heap 640m) aplicado con autorización
    del propietario el 20-12 (antes 2048; uso medido ~750). Con 2048 la capacidad bajaría a 4140 y
    una reserva de Stanza de 4800 se rechazaría al pedirla (`ReservaImposible`), nunca en OOM.
    """

    total: int = 7880
    objetivo: int = 7300
    sistema: int = 600          # medido: 1424 usados en reposo − Neo4j (~750) − visor (~100)
    neo4j: int = 1280
    visor: int = 128
    worker: int = 384           # orquestación, lectura, fragmentación y escritura (sin modelos)

    @property
    def capacidad(self) -> int:
        return self.objetivo - self.sistema - self.neo4j - self.visor - self.worker

    def tabla(self) -> list[tuple[str, int]]:
        return [("sistema y servicios base", self.sistema), ("Neo4j (mem_limit)", self.neo4j), ("visor", self.visor),
                ("worker (sin modelos)", self.worker), ("tareas pesadas (capacidad del coordinador)", self.capacidad),
                ("objetivo", self.objetivo), ("sin asignar hasta la memoria total", self.total - self.objetivo)]


PRESUPUESTO = PresupuestoMaquina()

#: Reservas declaradas. Con Stanza + correferencia el pico medido (`rss_pico_mib` del motor de A,
#: máquina de pruebas del Equipo B) fue 4640 MiB con ventanas de 1118 caracteres y 4878 con 1712;
#: A midió ~5,8 GB con ~1800 y ~7,2 GB con ~3500. 4800 con ventana 1200 es la cifra a confirmar
#: midiendo (informe); cambiarla exige medir de nuevo.
TIPOS: dict[str, TipoTarea] = {
    # Fase 1: lectura, OCR y Stanza con correferencia por grupos; nunca con el modelo generativo cargado.
    "stanza_coref": TipoTarea(4800, "Fase 1: análisis de Stanza con correferencia por grupos de fragmentos",
                              ventana_max=1200, usa_stanza=True),
    # Fase 2: pasadas LLM con el análisis guardado, Sentence Transformers, identidad y verificación.
    "fase_llm": TipoTarea(1280, "Fase 2: LangExtract y verificación con el análisis guardado (sin Stanza), "
                                "Sentence Transformers e identidad", ventana_max=1200, usa_llm=True),
    "modelos": TipoTarea(4800, "Proceso de modelos con Stanza residente (solo si no hay fase LLM)",
                         ventana_max=1200, usa_stanza=True),
    "evaluacion": TipoTarea(4800, "Evaluación que carga el motor completo en un proceso (Stanza y LLM)",
                            ventana_max=1200, usa_stanza=True, usa_llm=True),
    "pruebas_modelos": TipoTarea(4800, "Pruebas `-m modelos` (cargan Stanza y embeddings reales)",
                                 ventana_max=1200, usa_stanza=True),
    "sentence_transformers": TipoTarea(768, "Solo embeddings locales (multilingual-e5-small)"),
    "ocr": TipoTarea(640, "OCR con Tesseract (2 procesos) y orden de lectura"),
    "ingesta": TipoTarea(256, "Picos de lectura de documentos grandes fuera del proceso de modelos", pesada=False),
    "pruebas": TipoTarea(512, "Suite sin modelos", pesada=False),
}


MAX_RESPUESTA_OLLAMA = 1 << 20


class Ollama:
    """Estado del servidor de modelos por su interfaz oficial (`GET /api/ps`) y liberación de un modelo
    (`POST /api/generate` con `keep_alive: 0`, sin prompt: no genera). La URL viene del despliegue."""

    def __init__(self, url: str, plazo_s: float = 5.0, *, con_guarda: bool = True) -> None:
        self.url = url.rstrip("/")
        self.plazo_s = plazo_s
        #: False solo para la lectura de `/api/ps` que el modo de carga única hace tras consultar él la guarda.
        self.con_guarda = con_guarda

    def _pedir(self, ruta: str, cuerpo: dict | None = None) -> dict:
        import urllib.request

        from . import http_seguro
        from .vigilancia import exigir_guarda
        if self.con_guarda:
            exigir_guarda()      # guarda externa de IA: denegada = excepción; quien llama lo trata como «no se sabe»
        datos = None if cuerpo is None else json.dumps(cuerpo).encode()
        req = urllib.request.Request(self.url + ruta, data=datos, method="GET" if cuerpo is None else "POST",
                                     headers={"Content-Type": "application/json"})
        # Por la salida segura: solo a direcciones propias (IP real comprobada), sin proxies ni redirecciones.
        with http_seguro.abrir_local(req, timeout=self.plazo_s) as r:
            return json.loads(http_seguro.leer_acotado(r, MAX_RESPUESTA_OLLAMA, que="estado de Ollama") or b"{}")

    def cargados(self) -> list[dict]:
        """[{name, size, size_vram, context_length, expires_at}] de los modelos residentes."""
        return [{k: m.get(k) for k in ("name", "size", "size_vram", "context_length", "expires_at")}
                for m in self._pedir("/api/ps").get("models", [])]

    def liberar(self, modelo: str) -> None:
        self._pedir("/api/generate", {"model": modelo, "keep_alive": 0})


def instante_iso(iso: str) -> float:
    """Instante (epoch) de un `expires_at` de Ollama (con nanosegundos y zona)."""
    import re
    from datetime import datetime
    iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def motivo_no_residente(cargados: list[dict], modelo: str, num_ctx: int, *, margen_s: float = 60.0,
                        ahora: float | None = None) -> str | None:
    """Por qué usar ya `modelo` obligaría (o podría obligar) a cargarlo; None si está residente y sirve."""
    m = next((x for x in cargados if x.get("name") == modelo), None)
    if m is None:
        return f"modelo_no_residente: {modelo}"
    if m.get("context_length") != num_ctx:
        return f"contexto_distinto: residente {m.get('context_length')}, pedido {num_ctx}"
    if not m.get("expires_at"):
        return "vencimiento_desconocido"
    try:
        queda = instante_iso(m["expires_at"]) - (time.time() if ahora is None else ahora)
    except ValueError:
        return "vencimiento_ilegible"
    if queda < margen_s:
        return f"caduca_en_{max(0, round(queda))}_s"
    return None


class ReservaImposible(ValueError):
    """La reserva pedida no cabe nunca en la capacidad configurada: esperar sería eterno."""


class EsperaAgotada(TimeoutError):
    """Se superó la espera máxima pedida por quien solicitó la reserva."""


def inicio_proceso(pid: int) -> int | None:
    """Instante de arranque (campo 22 de /proc/<pid>/stat) o None si el proceso no existe."""
    try:
        datos = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    campos = datos[datos.rindex(")") + 2:].split()
    if campos[0] == "Z":     # zombi: ya no ocupa memoria
        return None
    return int(campos[19])


def padre_proceso(pid: int) -> int | None:
    """PPID (campo 4 de /proc/<pid>/stat) o None si el proceso no existe."""
    try:
        datos = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    return int(datos[datos.rindex(")") + 2:].split()[1])


def linaje(pid: int, max_niveles: int = 64) -> list[list[int]]:
    """[[pid, inicio], …] del proceso y sus antecesores (hasta init)."""
    out: list[list[int]] = []
    while pid and pid > 1 and len(out) < max_niveles:
        ini = inicio_proceso(pid)
        if ini is None:
            break
        out.append([pid, ini])
        pid = padre_proceso(pid) or 0
    return out


def memoria_disponible_mib() -> int:
    for linea in Path("/proc/meminfo").read_text().splitlines():
        if linea.startswith("MemAvailable:"):
            return int(linea.split()[1]) // 1024
    raise RuntimeError("sin MemAvailable en /proc/meminfo")


def rss_mib(pids: Sequence[int]) -> int:
    total = 0
    for pid in pids:
        try:
            for linea in Path(f"/proc/{pid}/status").read_text().splitlines():
                if linea.startswith("VmRSS:"):
                    total += int(linea.split()[1]) // 1024
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass
    return total


@dataclass
class Entrada:
    ticket: int
    tipo: str
    mib: int
    procesos: list[list[int]]          # [[pid, inicio], …]
    desde: float
    etiqueta: str = ""
    admitida: float | None = None


@dataclass
class Coordinador:
    directorio: Path
    capacidad_mib: int = PRESUPUESTO.capacidad
    margen_mib: int = 384
    max_adelanto_s: float = 300.0
    intervalo_s: float = 2.0
    memoria: Callable[[], int] = memoria_disponible_mib
    rss: Callable[[Sequence[int]], int] = rss_mib
    reloj: Callable[[], float] = time.time
    vivo: Callable[[int, int], bool] = field(default=lambda pid, inicio: inicio_proceso(pid) == inicio)
    #: Modelos residentes en Ollama (`Ollama.cargados`); None: sin servidor de modelos configurado.
    ollama: Callable[[], list[dict]] | None = None
    #: Modelos que usa el producto. Con `bloquean_stanza="producto"` solo estos impiden la fase de Stanza;
    #: con "cualquiera", cualquier modelo residente (más prudente si el servidor de modelos comparte memoria).
    modelos_producto: tuple[str, ...] = ("qwen2.5:7b",)
    bloquean_stanza: str = "producto"
    #: Vigilancia previa a cada operación pesada (`vigilancia.Vigilancia`); None: sin comprobar (solo pruebas).
    vigilancia: Any = None

    def __post_init__(self) -> None:
        self.directorio = Path(self.directorio)
        self.directorio.mkdir(parents=True, exist_ok=True)

    # --- estado compartido -------------------------------------------------------------
    @contextlib.contextmanager
    def _estado(self) -> Iterator[dict]:
        with open(self.directorio / "cerrojo", "a+") as c:
            with contextlib.suppress(PermissionError):
                os.chmod(c.name, 0o660)      # cola compartida por grupo (worker y equipos)
            fcntl.flock(c, fcntl.LOCK_EX)
            ruta = self.directorio / "estado.json"
            e = json.loads(ruta.read_text()) if ruta.exists() else {"siguiente": 1, "cola": [], "reservas": []}
            e["cola"] = [Entrada(**x) for x in e["cola"]]
            e["reservas"] = [Entrada(**x) for x in e["reservas"]]
            e.setdefault("vigilancia", {})
            e.setdefault("fin_familia", {})      # {"stanza": instante, "llm": instante}
            self._purgar(e)
            yield e
            tmp = ruta.with_suffix(".tmp")
            tmp.write_text(json.dumps({"siguiente": e["siguiente"], "cola": [asdict(x) for x in e["cola"]],
                                       "reservas": [asdict(x) for x in e["reservas"]],
                                       "vigilancia": e["vigilancia"], "fin_familia": e["fin_familia"]}))
            os.chmod(tmp, 0o660)
            tmp.replace(ruta)

    def _viva(self, x: Entrada) -> bool:
        return any(self.vivo(pid, ini) for pid, ini in x.procesos)

    def _purgar(self, e: dict) -> None:
        """Retira reservas y peticiones cuyos procesos han muerto (liberación sin intervención)."""
        muertas = [x for x in e["reservas"] if not self._viva(x)]
        e["reservas"] = [x for x in e["reservas"] if x not in muertas]
        e["cola"] = [x for x in e["cola"] if self._viva(x)]
        for x in muertas:
            self._anotar_fin(e, x)

    def _anotar_fin(self, e: dict, x: Entrada) -> None:
        """Instante en que terminó la última reserva de cada familia (para el enfriamiento)."""
        t = TIPOS[x.tipo]
        for familia, usa in (("stanza", t.usa_stanza), ("llm", t.usa_llm)):
            if usa:
                e["fin_familia"][familia] = self.reloj()

    @staticmethod
    def _proceso(pid: int | None) -> list[int]:
        pid = pid or os.getpid()
        ini = inicio_proceso(pid)
        if ini is None:
            raise ProcessLookupError(pid)
        return [pid, ini]

    # --- operaciones ---------------------------------------------------------------------
    def solicitar(self, tipo: str, mib: int | None = None, *, pid: int | None = None, etiqueta: str = "") -> int:
        if tipo not in TIPOS:
            raise ValueError(f"tipo de tarea desconocido: {tipo!r}")
        mib = int(mib if mib is not None else TIPOS[tipo].reserva_mib)
        if mib > self.capacidad_mib:
            raise ReservaImposible(f"{tipo}: {mib} MiB no caben nunca en la capacidad de {self.capacidad_mib} MiB")
        with self._estado() as e:
            t = e["siguiente"]
            e["siguiente"] += 1
            e["cola"].append(Entrada(t, tipo, mib, [self._proceso(pid)], self.reloj(), etiqueta))
        return t

    def motivo_llm(self) -> str | None:
        """Por qué la fase de Stanza no puede empezar por el lado del servidor de modelos (o None)."""
        if self.ollama is None:
            return None
        try:
            cargados = self.ollama()
        except Exception as exc:  # noqa: BLE001 - sin poder saberlo, se espera (nunca se supone libre)
            return f"estado_de_ollama_desconocido: {type(exc).__name__}"
        bloquean = [m["name"] for m in cargados
                    if self.bloquean_stanza == "cualquiera" or m["name"] in self.modelos_producto]
        return f"modelo_generativo_cargado: {', '.join(bloquean)}" if bloquean else None

    def _excluido(self, e: dict, x: Entrada) -> bool:
        t = TIPOS[x.tipo]
        if t.usa_stanza and any(TIPOS[r.tipo].usa_llm for r in e["reservas"]):
            return True
        if t.usa_llm and any(TIPOS[r.tipo].usa_stanza for r in e["reservas"]):
            return True
        if t.usa_stanza and not t.usa_llm and self.motivo_llm():
            # El modelo sigue residente: el enfriamiento hacia Stanza empieza cuando se vea descargado.
            e["fin_familia"]["llm"] = self.reloj()
            return True
        return False

    def bloqueos_vigilancia(self, e: dict, x: Entrada) -> list[str]:
        """Motivos por los que la vigilancia no admite ahora la operación pesada `x` (vacío = admitible)."""
        t = TIPOS[x.tipo]
        if self.vigilancia is None or not t.pesada:
            return []
        ahora = self.reloj()
        bloqueos, resumen = self.vigilancia.evaluar(e["vigilancia"], ahora)
        e["vigilancia"]["resumen"] = resumen
        vigilada = resumen.get("vigilada", False)
        if not vigilada and any(TIPOS[r.tipo].pesada for r in e["reservas"]):
            bloqueos.append("sin_vigilancia: una operación pesada a la vez")
        enfr = self.vigilancia.enfriamiento_s(vigilada)
        if t.usa_llm and ahora - e["fin_familia"].get("stanza", float("-inf")) < enfr:
            bloqueos.append(f"enfriamiento_tras_stanza: {round(enfr - (ahora - e['fin_familia']['stanza']))} s")
        if t.usa_stanza:
            if ahora - e["fin_familia"].get("llm", float("-inf")) < enfr:
                bloqueos.append(f"enfriamiento_tras_llm: {round(enfr - (ahora - e['fin_familia']['llm']))} s")
        return bloqueos

    def _cabe(self, e: dict, x: Entrada) -> bool:
        if self._excluido(e, x):
            return False
        if self.bloqueos_vigilancia(e, x):
            return False
        if sum(r.mib for r in e["reservas"]) + x.mib > self.capacidad_mib:
            return False
        crecimiento = sum(max(0, r.mib - self.rss([p for p, _ in r.procesos])) for r in e["reservas"])
        return self.memoria() - crecimiento - self.margen_mib >= x.mib

    def intentar(self, ticket: int) -> bool:
        """Admite la petición si le toca y cabe. Devuelve True si queda reservada."""
        with self._estado() as e:
            if any(r.ticket == ticket for r in e["reservas"]):
                return True
            cola = sorted(e["cola"], key=lambda x: x.ticket)
            mia = next((x for x in cola if x.ticket == ticket), None)
            if mia is None:
                raise KeyError(f"la petición {ticket} no está en la cola (¿su proceso murió?)")
            cabeza = cola[0]
            if mia is not cabeza and self.reloj() - cabeza.desde >= self.max_adelanto_s:
                return False          # la primera lleva demasiado esperando: nadie la adelanta
            if not self._cabe(e, mia):
                return False
            mia.admitida = self.reloj()
            e["cola"] = [x for x in e["cola"] if x.ticket != ticket]
            e["reservas"].append(mia)
            return True

    def reserva_vigente(self, ticket: int, tipo: str, pid: int | None = None) -> bool:
        """La reserva `ticket` existe, está admitida, es del `tipo` y la sostiene el proceso o uno de sus
        antecesores (pid E instante de arranque: un pid reutilizado no cuenta)."""
        propios = {tuple(x) for x in linaje(pid or os.getpid())}
        with self._estado() as e:
            return any(r.ticket == ticket and r.tipo == tipo and any(tuple(p) in propios for p in r.procesos)
                       for r in e["reservas"])

    def anadir_proceso(self, ticket: int, pid: int) -> None:
        """Un proceso hijo comparte la reserva (la reserva vive mientras viva alguno)."""
        with self._estado() as e:
            for x in e["reservas"] + e["cola"]:
                if x.ticket == ticket:
                    x.procesos.append(self._proceso(pid))

    def liberar(self, ticket: int) -> None:
        with self._estado() as e:
            for x in e["reservas"]:
                if x.ticket == ticket:
                    self._anotar_fin(e, x)
            e["reservas"] = [x for x in e["reservas"] if x.ticket != ticket]
            e["cola"] = [x for x in e["cola"] if x.ticket != ticket]

    def esperar(self, ticket: int, espera_max_s: float | None = None) -> None:
        t0 = self.reloj()
        while not self.intentar(ticket):
            if espera_max_s is not None and self.reloj() - t0 >= espera_max_s:
                raise EsperaAgotada   # quien solicitó libera (los llamantes lo hacen en su finally)(f"reserva {ticket} sin admitir tras {espera_max_s} s")
            time.sleep(self.intervalo_s)

    @contextlib.contextmanager
    def reservar(self, tipo: str, mib: int | None = None, *, espera_max_s: float | None = None,
                 etiqueta: str = "") -> Iterator[int]:
        """Bloque con la reserva tomada; se libera al salir, también si el bloque falla."""
        t = self.solicitar(tipo, mib, etiqueta=etiqueta)
        try:
            self.esperar(t, espera_max_s)
            yield t
        finally:
            self.liberar(t)

    def hay_espera_bloqueada(self, ticket_propio: int) -> bool:
        """¿Hay alguien en cola que no cabe mientras exista la reserva `ticket_propio`?"""
        with self._estado() as e:
            otras = {**e, "reservas": [r for r in e["reservas"] if r.ticket != ticket_propio]}
            return any(not self._cabe(e, x) and self._cabe(otras, x) for x in e["cola"])

    def _resumen_vigilancia(self) -> dict:
        if self.vigilancia is None:
            return {"configurada": False, "nota_es": "sin comprobación previa (solo pruebas)"}
        with self._estado() as e:
            _, r = self.vigilancia.evaluar(e["vigilancia"], self.reloj())
            r["fin_familia"] = dict(e["fin_familia"])
        return r

    def estado(self) -> dict[str, Any]:
        """Lo que la web muestra: límites, reservas vivas y cola (sin rutas ni datos de documentos)."""
        with self._estado() as e:
            ahora = self.reloj()
            vivas = [{"ticket": r.ticket, "tipo": r.tipo, "reserva_mib": r.mib, "etiqueta": r.etiqueta,
                      "rss_mib": self.rss([p for p, _ in r.procesos]), "desde_s": round(ahora - (r.admitida or r.desde), 1)}
                     for r in e["reservas"]]
            cola = [{"ticket": x.ticket, "tipo": x.tipo, "reserva_mib": x.mib, "etiqueta": x.etiqueta,
                     "esperando_s": round(ahora - x.desde, 1)} for x in sorted(e["cola"], key=lambda x: x.ticket)]
        if self.ollama is None:
            llm = {"configurado": False}
        else:
            try:
                llm = {"configurado": True, "accesible": True, "cargados": self.ollama()}
            except Exception as exc:  # noqa: BLE001
                llm = {"configurado": True, "accesible": False, "error": type(exc).__name__}
            llm.update(modelos_producto=list(self.modelos_producto), bloquean_stanza=self.bloquean_stanza,
                       stanza_admitible=self.motivo_llm() is None)
        return {"limites": {"capacidad_mib": self.capacidad_mib, "margen_mib": self.margen_mib,
                            "max_adelanto_s": self.max_adelanto_s},
                "servidor_de_modelos": llm,
                # El hipervisor solo se ve a través del vigilante externo (`vigilancia.py`); sin él no se inventa.
                "vigilancia": self._resumen_vigilancia(),
                "memoria_disponible_mib": self.memoria(), "reservado_mib": sum(r["reserva_mib"] for r in vivas),
                "reservas": vivas, "cola": cola, "tipos": {k: asdict(v) for k, v in TIPOS.items()}}


def desde_entorno(**kw: Any) -> Coordinador:
    d = os.environ.get("S9K_RECURSOS_DIR")
    if not d:
        raise SystemExit("S9K_RECURSOS_DIR no está definido (directorio de la cola, fuera del repositorio)")
    for clave, var in (("capacidad_mib", "S9K_RECURSOS_CAPACIDAD_MIB"), ("margen_mib", "S9K_RECURSOS_MARGEN_MIB"),
                       ("max_adelanto_s", "S9K_RECURSOS_MAX_ADELANTO_S")):
        if os.environ.get(var):
            kw.setdefault(clave, float(os.environ[var]) if clave.endswith("_s") else int(os.environ[var]))
    if os.environ.get("S9K_OLLAMA_URL") and "ollama" not in kw:
        kw["ollama"] = Ollama(os.environ["S9K_OLLAMA_URL"]).cargados
    if os.environ.get("S9K_MODELOS_PRODUCTO"):
        kw.setdefault("modelos_producto", tuple(x.strip() for x in os.environ["S9K_MODELOS_PRODUCTO"].split(",") if x.strip()))
    if os.environ.get("S9K_BLOQUEAN_STANZA"):
        kw.setdefault("bloquean_stanza", os.environ["S9K_BLOQUEAN_STANZA"])
    if "vigilancia" not in kw:                  # en producción la vigilancia es obligatoria
        from . import vigilancia
        kw["vigilancia"] = vigilancia.desde_entorno()
    return Coordinador(Path(d), **kw)


# ------------------------------------------------------------------ punto único de carga pesada
# Toda carga pesada del producto (modelo generativo, Stanza vía el motor, OCR y embeddings) pasa por
# `carga_pesada`. Ahí se aplican, en este orden: parada definitiva del proceso, exclusión Stanza/LLM dentro del
# proceso, guarda externa (pausa acotada o parada) y reserva del coordinador. La prueba
# `tests/test_carga_pesada.py` comprueba por AST que ningún sumidero queda fuera de un `with carga_pesada(...)`.

#: Tipos de reserva que ya cubren cada familia si el proceso los tiene (`S9K_RESERVA_TIPO`, lo pone `ejecutar`).
CUBREN: dict[str, frozenset[str]] = {
    "llm": frozenset({"fase_llm", "evaluacion"}),
    "stanza": frozenset({"stanza_coref", "modelos", "evaluacion", "pruebas_modelos"}),
    "ocr": frozenset({"ocr", "stanza_coref", "modelos", "evaluacion", "pruebas_modelos"}),
    "embeddings": frozenset({"sentence_transformers", "fase_llm", "modelos", "evaluacion", "pruebas_modelos"}),
}
#: Reserva que se pide al coordinador cuando la del proceso no cubre la familia.
TIPO_DE_FAMILIA = {"llm": "fase_llm", "stanza": "stanza_coref", "ocr": "ocr", "embeddings": "sentence_transformers"}
#: Familias que quedan residentes en el proceso una vez cargadas: su reserva dura lo que dura el proceso.
#: El OCR (Tesseract y pdftoppm, procesos hijos) libera la suya al salir del bloque.
RESIDENTES = frozenset({"llm", "stanza", "embeddings"})
#: Lo que se espera a la guarda antes de UNA carga; después, `GuardaEnEspera`. No se acumula entre cargas: un proceso
#: que lleva días en marcha tendría gastada la espera y aplazaría a la primera denegación.
PAUSA_GUARDA_MAX_S = 20 * 60.0


class GuardaEnEspera(ErrorIntegracion):
    """La guarda deniega (denegación ordinaria: memoria, swap…) más allá de `PAUSA_GUARDA_MAX_S`. Es espera del
    entorno, no fallo del documento ni emergencia: quien la recibe aplaza sin gastar reintentos."""

    codigo = "guarda_en_espera"
    pasajero = True


_CERROJO_CARGA = threading.RLock()
_PROCESO: dict[str, Any] = {"parada": None, "propias": {}, "usos": {}, "registradas": {}}
_COORDINADOR: dict[str, Coordinador | None] = {"c": None}


def usar_coordinador(coord: Coordinador | None) -> None:
    """Coordinador que usará `carga_pesada` en este proceso (pruebas); None: el de `desde_entorno()`."""
    _COORDINADOR["c"] = coord


def reiniciar_proceso() -> None:
    """Olvida la parada y las reservas propias del proceso (solo pruebas)."""
    _PROCESO.update(parada=None, propias={}, usos={}, registradas={})


def _aviso(texto: str) -> None:
    print(texto, file=sys.stderr, flush=True)


def tipos_del_proceso(*, temporales: bool = True) -> set[str]:
    """Reservas que este proceso ya tiene: la de `ejecutar` (entorno), las registradas y las tomadas aquí.
    `temporales=False` excluye las que se sueltan al salir de un bloque (OCR): no cubren a otro hilo."""
    temp = {TIPO_DE_FAMILIA[f] for f in CUBREN if f not in RESIDENTES}
    tipos = set(_PROCESO["registradas"]) | {t for t in _PROCESO["propias"] if temporales or t not in temp}
    env = os.environ.get("S9K_RESERVA_TIPO")
    if env in TIPOS and os.environ.get("S9K_RESERVA_TICKET"):
        _validar_reserva_heredada(env, os.environ["S9K_RESERVA_TICKET"])
        tipos.add(env)
    return tipos


def _validar_reserva_heredada(tipo: str, ticket: str) -> None:
    """El entorno solo dice qué reserva tenía el proceso que lo lanzó. Un nieto que sobrevive al hijo (o un
    proceso que copió el entorno) no la tiene: se comprueba contra el coordinador que la reserva sigue viva y
    que la sostiene este proceso o uno de sus antecesores. Si no, PARADA (grave: se cargaría sin reserva)."""
    try:
        n = int(ticket)
    except ValueError:
        raise ParadaFinal(f"reserva_perdida: el ticket heredado no es un número ({tipo})") from None
    c = _COORDINADOR["c"]
    if c is None:
        d = os.environ.get("S9K_RECURSOS_DIR")
        if not d:
            raise ParadaFinal(f"reserva_perdida: reserva heredada {tipo}#{n} sin coordinador con el que comprobarla")
        c = Coordinador(Path(d))
    if not c.reserva_vigente(n, tipo):
        raise ParadaFinal(f"reserva_perdida: la reserva heredada {tipo}#{n} ya no existe o no es de este proceso")


@contextlib.contextmanager
def reserva_del_proceso(tipo: str) -> Iterator[None]:
    """Declara que el proceso tiene la reserva `tipo` tomada por otra vía (p. ej. el proceso de modelos)."""
    if tipo not in TIPOS:
        raise ValueError(f"tipo de tarea desconocido: {tipo!r}")
    with _CERROJO_CARGA:
        _PROCESO["registradas"][tipo] = _PROCESO["registradas"].get(tipo, 0) + 1
    try:
        yield
    finally:
        with _CERROJO_CARGA:
            n = _PROCESO["registradas"].get(tipo, 1) - 1
            if n:
                _PROCESO["registradas"][tipo] = n
            else:
                _PROCESO["registradas"].pop(tipo, None)


def _conflicto(familia: str, que: str, propios: set[str]) -> None:
    """Stanza y el modelo generativo no conviven en un proceso salvo con una reserva que declare los dos."""
    if familia == "llm":
        choca = sorted(t for t in propios if TIPOS[t].usa_stanza and not TIPOS[t].usa_llm)
        if choca:
            raise ParadaFinal(f"exclusion_stanza_llm: {que} no puede usar el modelo generativo en un proceso con "
                              f"Stanza ({', '.join(choca)}); la fase LLM va en otro proceso (--fase llm) "
                              "o con la reserva `evaluacion`")
    if familia == "stanza":
        choca = sorted(t for t in propios if TIPOS[t].usa_llm and not TIPOS[t].usa_stanza)
        if choca:
            raise ParadaFinal(f"exclusion_stanza_llm: {que} no puede cargar Stanza en un proceso de la fase LLM "
                              f"({', '.join(choca)}); el análisis va en la fase 1 (--fase analisis)")


def guarda_acotada(que: str, *, vigente: bool = False, intervalo_s: float | None = None,
                   tras_pausa: Callable[[], None] | None = None,
                   dormir: Callable[[float], None] | None = None) -> float:
    """Consulta la guarda externa antes de `que`. Devuelve la pausa hecha (s).

    Permite o no está configurada: sigue. Emergencia: parada definitiva inmediata. Ambigua (o tiempo agotado):
    una sola espera y, si persiste, parada. Cualquier otra denegación (p. ej. presión de memoria o de la swap
    del hipervisor) es ordinaria: pausa, nueva consulta y, si la pausa de esta llamada supera `PAUSA_GUARDA_MAX_S`,
    `GuardaEnEspera` (se aplaza; no es parada). `vigente`: vale una respuesta reciente (consultas por página del OCR)."""
    from . import vigilancia as vig
    orden = os.environ.get(vig.VARIABLE_GUARDA)
    ambigua_previa, pausa = False, 0.0
    while True:
        r = (vig.consultar_guarda_vigente if vigente else vig.consultar_guarda)(orden)
        if not r["configurada"] or r["permitido"]:
            if not vigente:
                vig.recordar_guarda(orden, r)
            if pausa:
                _aviso(f"recursos: {que}: reanudado tras {round(pausa)} s de pausa")
            return pausa
        clase = r.get("clase", "denegada")
        if clase == "emergencia":
            raise ParadaFinal(f"guarda_emergencia: {r['motivo']} (antes de {que})")
        if clase == "ambigua" and ambigua_previa:
            raise ParadaFinal(f"guarda_ambigua_persistente: {r['motivo']} (antes de {que})")
        ambigua_previa = clase == "ambigua"
        intervalo = vig.PAUSA_S if intervalo_s is None else intervalo_s
        if pausa + intervalo > PAUSA_GUARDA_MAX_S:
            raise GuardaEnEspera(f"guarda_denegada_mas_de_{PAUSA_GUARDA_MAX_S / 60:.0f}_min: {r['motivo']} "
                                 f"(antes de {que})")
        _aviso(f"recursos: {que}: pausa por la guarda ({r['motivo']}, {clase})")
        (dormir or time.sleep)(intervalo)
        pausa += intervalo
        if vigente:
            vig._VIGENTES.pop(orden, None)    # tras la pausa se vuelve a preguntar de verdad
        if tras_pausa is not None:
            tras_pausa()


def parada_definitiva(motivo: str) -> ParadaFinal:
    """Registra la parada definitiva del proceso y devuelve la excepción para lanzarla."""
    _PROCESO["parada"] = _PROCESO["parada"] or motivo
    return ParadaFinal(motivo)


def _coordinador(que: str) -> Coordinador:
    c = _COORDINADOR["c"]
    if c is None:
        if not os.environ.get("S9K_RECURSOS_DIR"):
            raise RecursosInsuficientes(
                f"{que}: carga pesada sin coordinador de recursos; lanza el proceso con "
                "`python -m s9k_integracion.recursos ejecutar --tipo <tipo> -- …` o define S9K_RECURSOS_DIR")
        c = _COORDINADOR["c"] = desde_entorno()
    return c


def _tomar(familia: str, que: str) -> str | None:
    """Toma la reserva de la familia. Devuelve el tipo a soltar al salir del bloque (None si es residente)."""
    tipo = TIPO_DE_FAMILIA[familia]
    with _CERROJO_CARGA:
        if familia not in RESIDENTES:
            _PROCESO["usos"][tipo] = _PROCESO["usos"].get(tipo, 0) + 1
        if tipo in _PROCESO["propias"]:
            return None if familia in RESIDENTES else tipo
        for f in RESIDENTES - {familia}:
            # La que se pide ya cubre a otra propia (`fase_llm` a los embeddings): se cambia una por otra. Con las
            # dos, sin vigilancia solo cabe una pesada y el proceso se esperaría a sí mismo para siempre.
            if tipo in CUBREN[f]:
                soltar_residente(f)
        try:
            c = _coordinador(que)
            t = c.solicitar(tipo, etiqueta=que)
            try:
                c.esperar(t)
            except BaseException:
                c.liberar(t)
                raise
        except BaseException:
            if familia not in RESIDENTES:
                _PROCESO["usos"][tipo] -= 1
            raise
        _PROCESO["propias"][tipo] = (c, t)
        if familia in RESIDENTES:
            atexit.register(_liberar_al_salir, c, t)
            return None
        return tipo


def soltar_residente(familia: str) -> None:
    """Devuelve la reserva que `carga_pesada` tomó para una familia residente, cuando el proceso ya ha soltado el
    modelo o pasa a cubrirla otra reserva. Las heredadas y las registradas son de quien las tomó."""
    with _CERROJO_CARGA:
        propia = _PROCESO["propias"].pop(TIPO_DE_FAMILIA[familia], None)
    if propia is not None:
        c, t = propia
        c.liberar(t)


def _liberar_al_salir(c: Coordinador, t: int) -> None:
    """Al terminar el proceso; si no se puede, el coordinador la retira igual al ver muerto el proceso."""
    with contextlib.suppress(Exception):
        c.liberar(t)


def _soltar(tipo: str) -> None:
    with _CERROJO_CARGA:
        _PROCESO["usos"][tipo] -= 1
        if _PROCESO["usos"][tipo] <= 0 and tipo in _PROCESO["propias"]:
            c, t = _PROCESO["propias"].pop(tipo)
            c.liberar(t)


@contextlib.contextmanager
def carga_pesada(familia: str, que: str, *, vigente: bool = False, intervalo_s: float | None = None,
                 tras_pausa: Callable[[], None] | None = None,
                 dormir: Callable[[float], None] | None = None) -> Iterator[None]:
    """Único punto por el que pasa una carga pesada (`familia`: llm, stanza, ocr o embeddings).

    Una `ParadaFinal` (aquí o dentro del bloque) es definitiva para todo el proceso: ninguna carga posterior
    empieza. Sin reserva que cubra la familia se pide al coordinador; sin coordinador, `RecursosInsuficientes`."""
    if familia not in CUBREN:
        raise ValueError(f"familia de carga pesada desconocida: {familia!r}")
    if _PROCESO["parada"]:
        raise ParadaFinal(f"parada_definitiva_previa: {_PROCESO['parada']}; no se empieza {que}")
    soltar = None
    try:
        propios = tipos_del_proceso()
        _conflicto(familia, que, propios)
        guarda_acotada(que, vigente=vigente, intervalo_s=intervalo_s, tras_pausa=tras_pausa, dormir=dormir)
        if not tipos_del_proceso(temporales=False) & CUBREN[familia]:
            soltar = _tomar(familia, que)
        yield
    except ParadaFinal as exc:
        _PROCESO["parada"] = _PROCESO["parada"] or str(exc)
        _aviso(f"recursos: PARADA DEFINITIVA ({exc}); lo completado está guardado; relanzar solo con decisión expresa")
        raise
    finally:
        if soltar is not None:
            _soltar(soltar)


def _morir_con_el_padre() -> None:
    """El hijo recibe SIGKILL si el envoltorio muere: la memoria no queda ocupada sin reserva. Y si a la máquina o al
    servicio les falta memoria, el sistema lo elige a él antes que a quien lo lanzó, que puede aplazar el trabajo."""
    try:
        with open("/proc/self/oom_score_adj", "w") as f:     # subirlo no necesita privilegios
            f.write("1000")
    except OSError:
        pass
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG
    except OSError:
        pass


#: Código con el que `ejecutar` informa de que abortó al hijo porque el vigía lo pidió (p. ej. guarda denegada).
SALIDA_ABORTADA_POR_VIGIA = 6


#: Separación mínima entre el INICIO de dos consultas del vigía: si la guarda responde casi al instante, no se
#: la llama en bucle cerrado (CPU y carga del vigilante). Con la guarda real (6-60 s) no añade espera.
ESPACIADO_MINIMO_VIGIA_S = 1.0


def _esperar_vigilando(hijo: subprocess.Popen, vigia: Callable[[], str | None], intervalo_s: float,
                       gracia_s: float, espaciado_min_s: float = ESPACIADO_MINIMO_VIGIA_S) -> int:
    """Espera al hijo preguntando al vigía. Con `intervalo_s=0` las consultas van seguidas (la siguiente empieza
    en cuanto termina la anterior, respetando `espaciado_min_s` entre inicios). Si el vigía da un motivo, termina
    al hijo (SIGTERM; SIGKILL tras `gracia_s`): su memoria se libera al morir."""
    while True:
        t0 = time.monotonic()
        rc = hijo.poll()
        if rc is not None:
            return rc
        motivo = vigia()
        if motivo and hijo.poll() is None:
            print(f"vigía: se aborta el proceso {hijo.pid} ({motivo})", file=sys.stderr, flush=True)
            hijo.terminate()
            try:
                hijo.wait(timeout=gracia_s)
            except subprocess.TimeoutExpired:
                hijo.kill()
                hijo.wait()
            return SALIDA_ABORTADA_POR_VIGIA
        resto = max(intervalo_s, espaciado_min_s - (time.monotonic() - t0))
        if resto > 0:
            try:
                return hijo.wait(timeout=resto)
            except subprocess.TimeoutExpired:
                pass


def ejecutar(coord: Coordinador, tipo: str, orden: Sequence[str], *, mib: int | None = None,
             espera_max_s: float | None = None, etiqueta: str = "", vigia: Callable[[], str | None] | None = None,
             intervalo_vigia_s: float = 0.0, gracia_s: float = 10.0) -> int:
    """Espera la reserva, ejecuta la orden como hijo y la libera al terminar (o al morir). Con `vigia`, el hijo
    se aborta en cuanto el vigía dé un motivo (`SALIDA_ABORTADA_POR_VIGIA`)."""
    t = coord.solicitar(tipo, mib, etiqueta=etiqueta)
    hijo = None
    try:
        coord.esperar(t, espera_max_s)
        # El hijo comprueba su reserva contra ESTE coordinador (`_validar_reserva_heredada`): se le dice dónde está.
        entorno = dict(os.environ, S9K_RESERVA_TICKET=str(t), S9K_RESERVA_TIPO=tipo,
                       S9K_RECURSOS_DIR=str(coord.directorio))
        if TIPOS[tipo].ventana_max:
            entorno.setdefault("S9K_VENTANA_MAX", str(TIPOS[tipo].ventana_max))
        hijo = subprocess.Popen(list(orden), env=entorno, preexec_fn=_morir_con_el_padre)
        coord.anadir_proceso(t, hijo.pid)
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda n, _f: hijo.send_signal(n))
        if vigia is not None:
            return _esperar_vigilando(hijo, vigia, intervalo_vigia_s, gracia_s)
        return hijo.wait()
    finally:
        if hijo is not None and hijo.poll() is None:
            hijo.kill()
        coord.liberar(t)


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Coordinador de recursos de S9-Knowledge")
    sub = ap.add_subparsers(dest="orden", required=True)
    ej = sub.add_parser("ejecutar", help="ejecuta una orden con reserva de memoria")
    ej.add_argument("--tipo", required=True, choices=sorted(TIPOS))
    ej.add_argument("--mib", type=int, default=None, help="reserva distinta de la del tipo (medida)")
    ej.add_argument("--espera-max-s", type=float, default=None)
    ej.add_argument("--etiqueta", default="")
    ej.add_argument("resto", nargs=argparse.REMAINDER)
    sub.add_parser("estado", help="cola, reservas y límites en JSON")
    sub.add_parser("tipos", help="reservas declaradas por tipo y presupuesto de la máquina")
    a = ap.parse_args(argv)
    if a.orden == "tipos":
        print(json.dumps({"tipos": {k: asdict(v) for k, v in TIPOS.items()}, "presupuesto_mib": dict(PRESUPUESTO.tabla())},
                         ensure_ascii=False, indent=2))
        return 0
    coord = desde_entorno()
    if a.orden == "estado":
        print(json.dumps(coord.estado(), ensure_ascii=False, indent=2))
        return 0
    orden = a.resto[1:] if a.resto[:1] == ["--"] else a.resto
    if not orden:
        ap.error("falta la orden tras --")
    return ejecutar(coord, a.tipo, orden, mib=a.mib, espera_max_s=a.espera_max_s, etiqueta=a.etiqueta)


if __name__ == "__main__":
    sys.exit(_main())
