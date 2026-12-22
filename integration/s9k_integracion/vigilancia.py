"""Vigilancia previa a cada operación pesada (orden del propietario del 20-12, §4).

Incidente de referencia: el 20-12 a las 20:03, cargar Qwen en el servidor de IA justo después de
Stanza en la máquina del producto llevó el hipervisor a un 44 % de PSI de memoria y provocó tres
bloqueos de otra máquina de producción. Las dos máquinas comparten el hipervisor.

Qué se puede leer de verdad desde la máquina del producto, sin credenciales del hipervisor:

- **Señales propias de la máquina** (`/proc`): PSI de memoria, E/S y CPU; la swap (no hay en esta
  máquina); el **tiempo robado** de CPU (`steal`, en `/proc/stat`), que sube cuando el hipervisor no
  da CPU a la máquina, y la espera de E/S (`iowait`). Son síntomas indirectos de la contención del
  hipervisor, no su estado.
- **Servidor de modelos**: los modelos cargados (`/api/ps`, en `recursos.Ollama`).
- **Liberación efectiva de Stanza**: ningún proceso de una reserva de Stanza vive (el coordinador
  los sigue por pid e instante de arranque) y la memoria disponible ha vuelto. Si el globo virtio
  negocia `free page reporting`, la memoria liberada vuelve al hipervisor (con retraso). Desde dentro
  solo se ve que la característica está negociada; que el hipervisor la recupere, no.
- **Hipervisor y producción**: solo a través de un **vigilante** externo, alguien con acceso al
  hipervisor (p. ej. prodguard), que escribe una señal JSON en un fichero que esta máquina lee
  (`S9K_VIGILANTE_FICHERO`). La señal caduca (`max_edad_s`). **Sin señal fresca no hay vigilancia.**
  Con la política por defecto (`suspender`) no se admite ninguna operación pesada como si la hubiera.

Política (con histéresis): una condición de suspensión bloquea la admisión. Solo se reanuda cuando
todas las señales están por debajo de su umbral de reanudación durante `estable_s` seguidos. Entre
la familia Stanza y la familia LLM hay un **enfriamiento** (`enfriamiento_s`): la fase LLM no empieza
hasta ese tiempo después de que muera el último proceso de Stanza, y Stanza no empieza hasta ese
tiempo después de que el modelo del producto se vea descargado. Es la corrección directa del
incidente de las 20:03.

Nada de esto descarga modelos de otros proyectos ni toca el hipervisor.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

#: Bit de `VIRTIO_BALLOON_F_REPORTING` en la cadena `features` del dispositivo virtio.
_BIT_FREE_PAGE_REPORTING = 5
_ID_BALLOON = "0x0005"


@dataclass
class Umbrales:
    """Suspender si se supera; reanudar si todo queda por debajo de `*_reanudar` durante `estable_s`."""

    psi_memoria_suspender: float = 10.0          # % some avg10 (hipervisor o máquina)
    psi_memoria_reanudar: float = 3.0
    psi_io_suspender: float = 25.0               # % full avg10 de la máquina; espera de E/S del hipervisor
    psi_io_reanudar: float = 8.0
    robo_cpu_suspender: float = 15.0             # % de steal en el intervalo
    robo_cpu_reanudar: float = 5.0
    swap_tendencia_suspender: float = 32.0       # MiB/min de swap del hipervisor creciendo
    swap_tendencia_reanudar: float = 4.0
    estable_s: float = 120.0
    enfriamiento_s: float = 120.0
    max_edad_s: float = 90.0                     # caducidad de la señal del vigilante


# ------------------------------------------------------------------ lecturas de /proc
def leer_psi(recurso: str, raiz: Path = Path("/proc/pressure")) -> dict[str, float]:
    """`{"some": avg10, "full": avg10}` de /proc/pressure/<recurso>."""
    out: dict[str, float] = {}
    for linea in (raiz / recurso).read_text().splitlines():
        partes = linea.split()
        out[partes[0]] = float(dict(p.split("=") for p in partes[1:])["avg10"])
    return out


def leer_cpu(ruta: Path = Path("/proc/stat")) -> tuple[int, int, int]:
    """(total, iowait, steal) en ticks acumulados."""
    v = [int(x) for x in ruta.read_text().splitlines()[0].split()[1:]]
    return sum(v[:8]), v[4], v[7]


def free_page_reporting(raiz: Path = Path("/sys/bus/virtio/devices")) -> bool | None:
    """¿Negocia el globo virtio la devolución de páginas libres al hipervisor? None si no hay globo."""
    for d in sorted(raiz.glob("virtio*")):
        try:
            if (d / "device").read_text().strip() == _ID_BALLOON:
                f = (d / "features").read_text().strip()
                return len(f) > _BIT_FREE_PAGE_REPORTING and f[_BIT_FREE_PAGE_REPORTING] == "1"
        except OSError:
            continue
    return None


@dataclass
class SenalesLocales:
    """Muestreo de la propia máquina; el robo de CPU y la espera de E/S se calculan entre dos lecturas."""

    psi: Callable[[str], dict[str, float]] = leer_psi
    cpu: Callable[[], tuple[int, int, int]] = leer_cpu
    pausa_s: float = 1.0
    _previa: tuple[int, int, int] | None = field(default=None, repr=False)

    def leer(self) -> dict[str, Any]:
        if self._previa is None:
            self._previa = self.cpu()
            time.sleep(self.pausa_s)
        actual = self.cpu()
        dt = max(1, actual[0] - self._previa[0])
        robo = 100.0 * (actual[2] - self._previa[2]) / dt
        espera = 100.0 * (actual[1] - self._previa[1]) / dt
        self._previa = actual
        mem, io = self.psi("memory"), self.psi("io")
        return {"psi_memoria_some": mem.get("some", 0.0), "psi_memoria_full": mem.get("full", 0.0),
                "psi_io_full": io.get("full", 0.0), "robo_cpu_pct": round(robo, 2), "iowait_pct": round(espera, 2)}


def leer_vigilante(ruta: str | os.PathLike | None, ahora: float, max_edad_s: float) -> dict[str, Any]:
    """Señal del vigilante externo. `fresca` es False si falta, no se puede leer, está mal o ha caducado."""
    if not ruta:
        return {"configurado": False, "fresca": False, "motivo": "vigilante_no_configurado"}
    try:
        s = json.loads(Path(ruta).read_text())
        edad = ahora - float(s["instante"])
    except Exception as exc:  # noqa: BLE001 - cualquier fallo es «sin vigilancia», nunca «todo bien»
        return {"configurado": True, "fresca": False, "motivo": f"senal_ilegible: {type(exc).__name__}"}
    if edad > max_edad_s or edad < -30:
        return {"configurado": True, "fresca": False, "motivo": f"senal_caducada: {round(edad)} s", "senal": s}
    return {"configurado": True, "fresca": True, "edad_s": round(edad, 1), "senal": s}


# ------------------------------------------------------------------ guarda externa de IA
#: Orden externa (variable `S9K_IA_GUARDA_CMD`, solo por entorno) cuya salida 0 significa «se permite cargar
#: o usar IA ahora»; cualquier otra salida, tiempo agotado u orden inexistente = denegado. La mantiene quien
#: vigila el hipervisor. Tarda segundos (más bajo presión): plazo por defecto 120 s (`S9K_IA_GUARDA_PLAZO_S`).
VARIABLE_GUARDA = "S9K_IA_GUARDA_CMD"
#: Expresiones regulares (configuración, no código) sobre la salida de una denegación:
#: emergencia = parada final inmediata; ambigua = una sola espera y, si persiste, parada final.
#: Sin coincidencia: denegación ordinaria (pausa acotada). Un tiempo agotado de la guarda es ambiguo.
VARIABLE_EMERGENCIA = "S9K_IA_GUARDA_EMERGENCIA"
VARIABLE_AMBIGUO = "S9K_IA_GUARDA_AMBIGUO"


def clasificar_denegacion(salida: str) -> str:
    for clase, variable in (("emergencia", VARIABLE_EMERGENCIA), ("ambigua", VARIABLE_AMBIGUO)):
        patron = os.environ.get(variable)
        if patron and re.search(patron, salida):
            return clase
    return "denegada"
PLAZO_GUARDA_S = 120.0
#: Vigencia de una respuesta en las consultas de estado (cola del coordinador, `/api/ps`): un permiso vale
#: 15 s y una denegación 60 s (sin reintentos agresivos). Las peticiones generativas consultan siempre.
VIGENCIA_PERMITIDO_S = 15.0
VIGENCIA_DENEGADO_S = 60.0
#: Pausa entre consultas mientras la guarda deniega o Ollama no responde (al menos 60 s).
PAUSA_S = 60.0
_VIGENTES: dict[str, tuple[float, dict[str, Any]]] = {}


class GuardaDenegada(OSError):
    """La guarda externa no permite ahora la petición (denegada, sin respuesta a tiempo o inexistente)."""


def _orden(orden: str | None) -> str | None:
    return os.environ.get(VARIABLE_GUARDA) if orden is None else orden


def _plazo() -> float:
    return float(os.environ.get("S9K_IA_GUARDA_PLAZO_S") or PLAZO_GUARDA_S)


def consultar_guarda(orden: str | None, plazo_s: float | None = None) -> dict[str, Any]:
    """`{"configurada", "permitido", "motivo"}`. Sin shell; cualquier cosa distinta de salida 0 es denegado."""
    if not orden:
        return {"configurada": False, "permitido": None, "motivo": "guarda_no_configurada"}
    try:
        args = shlex.split(orden)
        if not args:
            raise ValueError("orden vacía")
        proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              timeout=_plazo() if plazo_s is None else plazo_s, check=False)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        return {"configurada": True, "permitido": False, "motivo": "guarda_tiempo_agotado", "clase": "ambigua"}
    except (OSError, ValueError) as exc:     # orden inexistente, sin permiso o mal escrita
        return {"configurada": True, "permitido": False, "motivo": f"guarda_no_ejecutable: {type(exc).__name__}",
                "clase": "denegada"}
    if rc != 0:
        # La salida de la guarda no se registra; solo se clasifica con los patrones configurados.
        return {"configurada": True, "permitido": False, "motivo": f"guarda_denegada: salida {rc}",
                "clase": clasificar_denegacion((proc.stdout or "") + "\n" + (proc.stderr or ""))}
    return {"configurada": True, "permitido": True, "motivo": "guarda_permite"}


def consultar_guarda_vigente(orden: str | None, reloj: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Como `consultar_guarda`, reutilizando la última respuesta mientras esté vigente (consultas de estado)."""
    if not orden:
        return consultar_guarda(orden)
    previa = _VIGENTES.get(orden)
    if previa is not None:
        vigencia = VIGENCIA_PERMITIDO_S if previa[1]["permitido"] else VIGENCIA_DENEGADO_S
        if reloj() - previa[0] < vigencia:
            return previa[1]
    r = consultar_guarda(orden)
    _VIGENTES[orden] = (reloj(), r)
    return r


def recordar_guarda(orden: str | None, r: dict[str, Any], reloj: Callable[[], float] = time.monotonic) -> None:
    """Una consulta fresca también vale para las consultas de estado inmediatas (no se repite la guarda)."""
    if orden:
        _VIGENTES[orden] = (reloj(), r)


def exigir_guarda(orden: str | None = None) -> None:
    """Antes de una consulta de estado a Ollama: sin guarda no hace nada; denegada lanza `GuardaDenegada`
    (quien llama lo trata como «estado desconocido»: Stanza espera y no se descarga nada)."""
    r = consultar_guarda_vigente(_orden(orden))
    if r["configurada"] and not r["permitido"]:
        raise GuardaDenegada(r["motivo"])


def _avisar(texto: str) -> None:
    print(texto, file=sys.stderr, flush=True)


def esperar_guarda(orden: str | None = None, *, intervalo_s: float | None = None,
                   dormir: Callable[[float], None] | None = None) -> float:
    """Antes de una petición generativa o de cargar Stanza: si la guarda deniega, se pausa (el progreso ya
    guardado se conserva) y se vuelve a consultar cada `intervalo_s` hasta que permita. Devuelve la pausa (s)."""
    intervalo = PAUSA_S if intervalo_s is None else intervalo_s
    pausa, aviso = 0.0, None
    while True:
        r = consultar_guarda(_orden(orden))
        if not r["configurada"] or r["permitido"]:
            if aviso:
                _avisar(f"guarda: reanudado tras {round(pausa)} s")
            return pausa
        if r["motivo"] != aviso:
            _avisar(f"guarda: pausa ({r['motivo']})")
            aviso = r["motivo"]
        (dormir or time.sleep)(intervalo)
        pausa += intervalo


# ------------------------------------------------------------------ decisión
@dataclass
class Vigilancia:
    """Decide si se puede admitir una operación pesada ahora. Estado de histéresis en `estado` (persistido)."""

    fichero_vigilante: str | None = None
    #: "suspender": sin vigilancia no se admite nada pesado. "conservador": se admite con las señales
    #: locales en verde, de una en una y con el enfriamiento doble (decisión del propietario; queda registrado).
    sin_vigilancia: str = "suspender"
    umbrales: Umbrales = field(default_factory=Umbrales)
    locales: Callable[[], dict[str, Any]] = field(default_factory=lambda: SenalesLocales().leer)
    #: Guarda externa (`S9K_IA_GUARDA_CMD`): una condición más; denegada suspende como cualquier otra.
    guarda: str | None = None
    consultar: Callable[[str | None], dict[str, Any]] = field(default=consultar_guarda_vigente, repr=False)

    def _condiciones(self, loc: dict, vig: dict, nivel: str) -> list[str]:
        """Condiciones que superan el umbral de `nivel` ("suspender" o "reanudar")."""
        u = self.umbrales
        g = lambda n: getattr(u, f"{n}_{nivel}")  # noqa: E731
        c = []
        if loc.get("psi_memoria_some", 0) >= g("psi_memoria"):
            c.append(f"psi_memoria_maquina={loc['psi_memoria_some']}")
        if loc.get("psi_io_full", 0) >= g("psi_io"):
            c.append(f"psi_io_maquina={loc['psi_io_full']}")
        if loc.get("robo_cpu_pct", 0) >= g("robo_cpu"):
            c.append(f"robo_cpu={loc['robo_cpu_pct']}")
        if vig.get("fresca"):
            h = vig["senal"].get("hipervisor") or {}
            if h.get("psi_memoria_some_avg10", 0) >= g("psi_memoria"):
                c.append(f"psi_memoria_hipervisor={h['psi_memoria_some_avg10']}")
            if h.get("io_espera_pct", 0) >= g("psi_io"):
                c.append(f"io_espera_hipervisor={h['io_espera_pct']}")
            if h.get("swap_tendencia_mib_min", 0) >= g("swap_tendencia"):
                c.append(f"swap_hipervisor_creciendo={h['swap_tendencia_mib_min']}")
            prod = (vig["senal"].get("produccion") or {}).get("estado")
            if prod != "ok":
                c.append(f"produccion={prod}")
        return c

    def evaluar(self, estado: dict, ahora: float) -> tuple[list[str], dict]:
        """Bloqueos actuales (vacío = se puede admitir) y el resumen para la web. Actualiza `estado`."""
        u = self.umbrales
        try:
            loc = self.locales()
        except Exception as exc:  # noqa: BLE001
            loc, err = {}, f"senales_locales_ilegibles: {type(exc).__name__}"
        else:
            err = None
        vig = leer_vigilante(self.fichero_vigilante, ahora, u.max_edad_s)
        guarda = self.consultar(self.guarda)
        if guarda["configurada"] and not guarda["permitido"]:
            err = ", ".join(x for x in (err, guarda["motivo"]) if x)
        susp = self._condiciones(loc, vig, "suspender") + ([err] if err else [])
        reanudar = self._condiciones(loc, vig, "reanudar") + ([err] if err else [])
        if susp:
            estado["suspendido_desde"] = estado.get("suspendido_desde") or ahora
            estado["estable_desde"] = None
            estado["ultimo_motivo"] = susp
        elif estado.get("suspendido_desde"):
            if reanudar:
                estado["estable_desde"] = None
            else:
                estado["estable_desde"] = estado.get("estable_desde") or ahora
                if ahora - estado["estable_desde"] >= u.estable_s:
                    estado.update(suspendido_desde=None, estable_desde=None)
        bloqueos = list(susp)
        if estado.get("suspendido_desde") and not susp:
            falta = u.estable_s - (ahora - (estado.get("estable_desde") or ahora))
            bloqueos.append(f"reanudacion_pendiente: {round(max(0.0, falta))} s de estabilidad")
        # Fuentes de vigilancia: la señal (si `S9K_VIGILANTE_FICHERO` está definido, se exige fresca) y la guarda
        # (si está definida, se exige que permita). Basta una; si hay dos, se exigen las dos; sin ninguna, nada.
        if vig["configurado"]:
            vigilada = bool(vig["fresca"]) and (not guarda["configurada"] or bool(guarda["permitido"]))
            motivo = vig["motivo"] if not vig["fresca"] else guarda["motivo"]
        else:
            vigilada = bool(guarda["configurada"] and guarda["permitido"])
            motivo = guarda["motivo"] if guarda["configurada"] else vig["motivo"]
        if not vigilada and self.sin_vigilancia != "conservador":
            bloqueos.append(f"sin_vigilancia: {motivo}")
        resumen = {"politica_sin_vigilancia": self.sin_vigilancia, "umbrales": asdict(u), "locales": loc,
                   "vigilante": {k: v for k, v in vig.items() if k != "senal"}, "guarda": guarda,
                   "vigilada": vigilada,
                   "hipervisor": (vig.get("senal") or {}).get("hipervisor") if vig.get("fresca") else None,
                   "produccion": (vig.get("senal") or {}).get("produccion") if vig.get("fresca") else None,
                   "free_page_reporting": _seguro(free_page_reporting),
                   "suspendido_desde": estado.get("suspendido_desde"), "bloqueos": bloqueos}
        return bloqueos, resumen

    def enfriamiento_s(self, vigilada: bool) -> float:
        return self.umbrales.enfriamiento_s * (1 if vigilada or self.sin_vigilancia != "conservador" else 2)


def _seguro(f: Callable[[], Any]) -> Any:
    try:
        return f()
    except Exception:  # noqa: BLE001
        return None


def desde_entorno() -> Vigilancia:
    u = Umbrales()
    for campo in asdict(u):
        v = os.environ.get(f"S9K_VIGILANCIA_{campo.upper()}")
        if v:
            setattr(u, campo, float(v))
    return Vigilancia(fichero_vigilante=os.environ.get("S9K_VIGILANTE_FICHERO") or None,
                      sin_vigilancia=os.environ.get("S9K_SIN_VIGILANCIA", "suspender"), umbrales=u,
                      guarda=os.environ.get(VARIABLE_GUARDA) or None)
