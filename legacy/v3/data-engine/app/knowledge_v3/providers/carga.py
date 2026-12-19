# -*- coding: utf-8 -*-
"""Senales de carga y decision PREVENTIVA de derivacion (Encargo D · docs/v3/17).

POR QUE EXISTE
--------------
Derivar solo cuando Ollama falla o agota el tiempo es llegar tarde: la carga
en frio de un modelo de varios GB es justo lo que pone a paginar al anfitrion,
y para cuando llega el timeout los vecinos ya lo han pagado. Aqui se decide
ANTES de mandar trabajo al local, con lo que el worker puede medir sin IPs
cableadas ni acceso al hipervisor (docs/v3/17 §5, roles y no direcciones):

* la PRESION de su propio sistema: `/proc/pressure/memory` e `io` (`some`
  avg60). Cuando el anfitrion pagina, el PSI de IO de los invitados se
  dispara: es la senal del `hypervisor` que llega hasta aqui;
* la memoria disponible (`/proc/meminfo`, `MemAvailable`);
* el estado del proveedor local: si el modelo esta cargado (`/api/ps` de
  Ollama; solo lista, no carga nada) y la latencia de sus ultimas llamadas;
* la cola pendiente de trabajos;
* el TAMANO del trabajo, medido con el planificador que ya existia
  (`external_processing.planner._select_mode`): LOCAL / HYBRID / BURST.

HISTERESIS: se entra en carga cuando una senal supera su umbral y solo se sale
cuando TODAS bajan de `umbral * factor_retorno` (la memoria libre, al reves).
El estado anterior viaja de un trabajo al siguiente en el almacen de
proveedores (`estado_carga`), asi que la decision no oscila trabajo a trabajo.

La carga NUNCA relaja la privacidad: esto solo dice «el local esta cargado».
Quien decide adonde va cada cosa es `cadena.py`, y lo reservado no tiene
ningun remoto entre sus candidatos.
"""
from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

#: Motivos estables (van al registro de decisiones y a la web).
PSI_MEMORIA = "PRESION_DE_MEMORIA"
PSI_IO = "PRESION_DE_DISCO"
MEMORIA_LIBRE = "MEMORIA_LIBRE_BAJA"
LATENCIA = "LATENCIA_LOCAL_ALTA"
COLA = "COLA_LARGA"
MODELO_FRIO = "MODELO_LOCAL_EN_FRIO_CON_PRESION"
TAMANO = "TRABAJO_GRANDE"
SATURADO_MANUAL = "LOCAL_MARCADO_SATURADO"


@dataclass(frozen=True)
class Senales:
    """Lo medido. `None` = no se pudo medir (no cuenta ni a favor ni en contra)."""

    psi_memoria: Optional[float] = None
    psi_io: Optional[float] = None
    memoria_disponible_mb: Optional[float] = None
    latencia_s: Optional[float] = None
    cola: Optional[int] = None
    modelo_cargado: Optional[bool] = None
    paginas: Optional[int] = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass(frozen=True)
class EstadoCarga:
    bajo_carga: bool
    motivos: tuple = ()
    #: El trabajo es tan grande que el planificador lo manda entero fuera
    #: (BURST): `bajo_carga` aunque las senales del sistema esten tranquilas.
    rafaga: bool = False
    senales: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"bajo_carga": self.bajo_carga, "motivos": list(self.motivos),
                "rafaga": self.rafaga, "senales": dict(self.senales)}


# ---------------------------------------------------------------------------
# Lectura de senales (inyectable: `raiz_proc` en las pruebas)
# ---------------------------------------------------------------------------

def leer_psi(recurso: str, raiz_proc: Path = Path("/proc")) -> Optional[float]:
    """`some avg60` de `/proc/pressure/<recurso>`, en %. `None` si no hay PSI."""
    try:
        texto = (raiz_proc / "pressure" / recurso).read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    for linea in texto.splitlines():
        if linea.startswith("some "):
            for campo in linea.split()[1:]:
                if campo.startswith("avg60="):
                    try:
                        return float(campo.split("=", 1)[1])
                    except ValueError:
                        return None
    return None


def leer_memoria_disponible_mb(raiz_proc: Path = Path("/proc")) -> Optional[float]:
    try:
        texto = (raiz_proc / "meminfo").read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    for linea in texto.splitlines():
        if linea.startswith("MemAvailable:"):
            try:
                return int(linea.split()[1]) / 1024.0
            except (IndexError, ValueError):
                return None
    return None


def modelo_cargado_en_ollama(endpoint: str, modelo: str, *, urlopen=None,
                             tiempo_s: float = 3.0) -> Optional[bool]:
    """`/api/ps`: modelos EN MEMORIA ahora. Solo lectura; no carga nada."""
    from external_processing.http_safe import read_bounded, safe_urlopen  # noqa: PLC0415

    abrir = urlopen or safe_urlopen
    req = urllib.request.Request(endpoint.rstrip("/") + "/api/ps", method="GET")
    try:
        with abrir(req, timeout=tiempo_s) as resp:
            crudo = read_bounded(resp, 512 * 1024, deadline=time.monotonic() + tiempo_s,
                                 what="respuesta de /api/ps")
        datos = json.loads(crudo.decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 - una senal que no se mide no decide nada
        return None
    nombres = {str(m.get("name") or m.get("model") or "")
               for m in (datos.get("models") or []) if isinstance(m, dict)}
    return modelo in nombres or (":" not in modelo and f"{modelo}:latest" in nombres)


def paginas_estimadas(tamano_bytes: Optional[int]) -> Optional[int]:
    """Paginas equivalentes de un trabajo (~3 KB de texto por pagina)."""
    if tamano_bytes is None:
        return None
    return max(1, int(tamano_bytes) // 3000 + (1 if int(tamano_bytes) % 3000 else 0))


def modo_del_planificador(paginas: Optional[int], umbrales: dict) -> tuple:
    """El planificador de la rafaga externa, con los umbrales del almacen.

    Se REUTILIZA `_select_mode` del planificador (`external_processing.
    seleccion_de_modo`, que `planner` reexporta): mismo criterio
    (LOCAL / HYBRID / BURST) y mismos reason_codes que el orquestador de
    rafaga; solo cambian los umbrales, que aqui salen de la web y no del
    entorno.
    """
    from external_processing.models import ProcessingMode  # noqa: PLC0415
    from external_processing.seleccion_de_modo import PlannerConfig, SourceLoad, _select_mode  # noqa: PLC0415

    if paginas is None:
        return ProcessingMode.LOCAL, ("SIZE_UNKNOWN",)
    cfg = PlannerConfig()
    cfg.mode = ProcessingMode.AUTO
    cfg.local_max_pdf_pages = int(umbrales.get("paginas_local_max", 20))
    cfg.burst_min_pdf_pages = int(umbrales.get("paginas_rafaga_min", 60))
    carga = SourceLoad()
    carga.pdf_pages = int(paginas)
    modo, motivos = _select_mode(carga, cfg)
    return modo, tuple(motivos)


# ---------------------------------------------------------------------------
# Decision con histeresis
# ---------------------------------------------------------------------------

def evaluar(senales: Senales, umbrales: dict, anterior: Optional[dict] = None) -> EstadoCarga:
    """¿Esta el local bajo carga? Con histeresis respecto a `anterior`."""
    from external_processing.models import ProcessingMode  # noqa: PLC0415

    previo = bool((anterior or {}).get("bajo_carga"))
    retorno = float(umbrales.get("factor_retorno", 0.7))
    # Al estar ya en carga, el listón para SEGUIR en carga es el de retorno:
    # solo se sale cuando todo baja de ahí.
    escala = retorno if previo else 1.0
    motivos = []

    def _supera(valor, umbral, motivo):
        if valor is not None and umbral is not None and float(valor) > float(umbral) * escala:
            motivos.append(motivo)

    _supera(senales.psi_memoria, umbrales.get("psi_memoria_some_avg60"), PSI_MEMORIA)
    _supera(senales.psi_io, umbrales.get("psi_io_some_avg60"), PSI_IO)
    _supera(senales.latencia_s, umbrales.get("latencia_max_s"), LATENCIA)
    _supera(senales.cola, umbrales.get("cola_max"), COLA)
    minimo = umbrales.get("memoria_disponible_min_mb")
    if senales.memoria_disponible_mb is not None and minimo:
        # Memoria al reves: se entra por DEBAJO del minimo y se sale por encima
        # de `minimo / retorno`.
        limite = float(minimo) / retorno if previo else float(minimo)
        if senales.memoria_disponible_mb < limite:
            motivos.append(MEMORIA_LIBRE)
    if (senales.modelo_cargado is False and umbrales.get("modelo_frio_con_presion", True)):
        # Una carga en frio solo cuenta si ya hay ALGO de presion (por encima
        # del nivel de retorno): con el sistema tranquilo, cargar es barato.
        algo = any(
            v is not None and u and float(v) > float(u) * retorno
            for v, u in ((senales.psi_memoria, umbrales.get("psi_memoria_some_avg60")),
                         (senales.psi_io, umbrales.get("psi_io_some_avg60"))))
        if algo:
            motivos.append(MODELO_FRIO)
    modo, _razones = modo_del_planificador(senales.paginas, umbrales)
    # Solo BURST cuenta como carga: el planificador dice que el trabajo NO cabe
    # en local. HYBRID («parte fuera») se registra pero no deriva por si solo.
    rafaga = modo is ProcessingMode.BURST
    if rafaga:
        motivos.append(TAMANO)
    medidas = senales.to_dict()
    medidas["modo_planificador"] = getattr(modo, "value", str(modo))
    return EstadoCarga(bajo_carga=bool(motivos), motivos=tuple(motivos), rafaga=rafaga,
                       senales=medidas)


@dataclass
class MonitorDeCarga:
    """Mide y decide, con cache de `intervalo_s` para no medir en cada episodio."""

    umbrales: dict
    medir: Callable[[], Senales]
    anterior: Optional[dict] = None
    intervalo_s: float = 30.0
    reloj: Callable[[], float] = time.monotonic
    _ultimo: Optional[EstadoCarga] = None
    _cuando: float = -1e18

    def estado(self) -> EstadoCarga:
        ahora = self.reloj()
        if self._ultimo is None or ahora - self._cuando >= self.intervalo_s:
            previo = self._ultimo.to_dict() if self._ultimo is not None else self.anterior
            self._ultimo = evaluar(self.medir(), self.umbrales, previo)
            self._cuando = ahora
        return self._ultimo

    def olvidar(self) -> None:
        """La proxima consulta vuelve a medir (tras una espera)."""
        self._cuando = -1e18


def medidor_del_sistema(*, raiz_proc: Path = Path("/proc"),
                        latencia: Callable[[], Optional[float]] = lambda: None,
                        cola: Callable[[], Optional[int]] = lambda: None,
                        modelo_cargado: Callable[[], Optional[bool]] = lambda: None,
                        paginas: Optional[int] = None) -> Callable[[], Senales]:
    def _medir() -> Senales:
        return Senales(
            psi_memoria=leer_psi("memory", raiz_proc),
            psi_io=leer_psi("io", raiz_proc),
            memoria_disponible_mb=leer_memoria_disponible_mb(raiz_proc),
            latencia_s=latencia(),
            cola=cola(),
            modelo_cargado=modelo_cargado(),
            paginas=paginas,
        )
    return _medir


__all__ = [
    "COLA", "EstadoCarga", "LATENCIA", "MEMORIA_LIBRE", "MODELO_FRIO", "MonitorDeCarga",
    "PSI_IO", "PSI_MEMORIA", "SATURADO_MANUAL", "Senales", "TAMANO", "evaluar",
    "leer_memoria_disponible_mb", "leer_psi", "medidor_del_sistema", "modelo_cargado_en_ollama",
    "modo_del_planificador", "paginas_estimadas",
]
