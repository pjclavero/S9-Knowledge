"""Tope de TIEMPO y de MEMORIA para un trabajo, que funciona aunque se cuelgue.

EL DEFECTO QUE CIERRA (P2-1)
----------------------------
El worker procesa los trabajos de uno en uno, en su hilo principal, y el latido
(`worker._Latido`) va en otro hilo. Un `extract_text` de pypdf colgado en un PDF
patologico --o cualquier bucle en codigo nativo que no suelte el GIL-- dejaba
la cola parada PARA SIEMPRE: el latido seguia diciendo «vivo», el reaper de
huerfanos no lo liberaba y nadie podia interrumpir el hilo. Y un libro enorme
podia agotar la memoria de una VM compartida con Neo4j.

COMO
----
El trabajo corre en un PROCESO HIJO (`fork`), y el padre espera el resultado
con un plazo:

* si el plazo vence, el padre MATA al hijo (`SIGKILL`) y levanta
  `TiempoAgotado`. Funciona aunque el hijo este bloqueado en codigo nativo con
  el GIL tomado: el que espera es otro proceso;
* el hijo nace con `RLIMIT_AS` = lo que ya ocupa + un PRESUPUESTO. Pasarse
  produce un `MemoryError` dentro del hijo, que vuelve como `RecursosAgotados`;
  el padre no se entera de mas memoria que la suya.

`fork` y no `spawn`: el hijo hereda el estado del proceso tal cual (modulos
importados, configuracion y, en las pruebas, los dobles instalados), y la
funcion no necesita poder serializarse.

Los REGISTROS (`logging`) que el hijo emite se capturan y el padre los
re-emite al terminar, en los mismos loggers: lo que el hijo dejaba en el log
del servidor sigue llegando al mismo sitio, una sola vez.

CONFIGURACION (entorno del worker, `worker.env`)
-----------------------------------------------
`S9K_INGEST_MAX_SECONDS`    plazo por trabajo, en segundos (defecto 3600).
`S9K_INGEST_MAX_MEMORY_MB`  presupuesto de memoria del hijo, en MB, por encima
                            de lo que ya ocupa al nacer (defecto 1536).
Un valor ausente, vacio, no entero o <= 0 usa el defecto y se avisa en el log:
no hay forma de APAGAR el tope desde la configuracion.
"""
from __future__ import annotations

import logging
import multiprocessing
import os
import resource
import traceback
from typing import Any, Callable, Optional

log = logging.getLogger("jobs.limites")

ENV_MAX_SEGUNDOS = "S9K_INGEST_MAX_SECONDS"
ENV_MAX_MEMORIA_MB = "S9K_INGEST_MAX_MEMORY_MB"

#: Una hora. Un manual de cientos de paginas se estima en minutos (no medido
#: aun con los PDF reales); una hora deja margen amplio y acota cuanto puede
#: quedar parada la cola, que tiene un solo worker.
DEFECTO_SEGUNDOS = 3600

#: 1,5 GB por encima de lo que ya ocupa el proceso. Cabe dentro del
#: `MemoryMax=2G` de la unidad (`s9-knowledge-worker.service`), de modo que el
#: tope propio salta ANTES que el del sistema: un `MemoryError` explicable en
#: vez de un `SIGKILL` del kernel.
DEFECTO_MEMORIA_MB = 1536

#: Cuantos registros del hijo se devuelven como mucho. Un trabajo que registra
#: sin control no puede convertir el canal de vuelta en el problema.
MAX_REGISTROS = 2000

_MB = 1024 * 1024


class TiempoAgotado(Exception):
    """El hijo no termino dentro del plazo. Se le ha matado."""

    def __init__(self, segundos: int):
        super().__init__(f"el trabajo supero el tiempo maximo de {segundos} s")
        self.segundos = segundos


class RecursosAgotados(Exception):
    """El hijo agoto la memoria o la pila (`MemoryError` / `RecursionError`),
    o murio por `SIGKILL` (el kernel lo mata asi al pasar `MemoryMax`)."""

    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


class FalloDelHijo(Exception):
    """Cualquier otra excepcion no prevista dentro del hijo, ya formateada."""


def _entero(nombre: str, defecto: int, env: Optional[dict]) -> int:
    crudo = (env if env is not None else os.environ).get(nombre)
    if crudo is None or not str(crudo).strip():
        return defecto
    try:
        valor = int(str(crudo).strip())
    except ValueError:
        valor = 0
    if valor <= 0:
        log.warning("%s=%r no es un entero positivo; se usa el defecto %s",
                    nombre, crudo, defecto)
        return defecto
    return valor


def max_segundos(env: Optional[dict] = None) -> int:
    return _entero(ENV_MAX_SEGUNDOS, DEFECTO_SEGUNDOS, env)


def max_memoria_mb(env: Optional[dict] = None) -> int:
    return _entero(ENV_MAX_MEMORIA_MB, DEFECTO_MEMORIA_MB, env)


def _espacio_ocupado() -> int:
    """Bytes de espacio de direcciones que el proceso ya ocupa (`/proc/self/statm`)."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fichero:
            paginas = int(fichero.read().split()[0])
        return paginas * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0


class _Capturador(logging.Handler):
    """Guarda los registros del hijo en una forma que se puede enviar al padre."""

    def __init__(self, destino: list):
        super().__init__(logging.NOTSET)
        self.destino = destino

    def emit(self, record: logging.LogRecord) -> None:
        if len(self.destino) >= MAX_REGISTROS:
            return
        try:
            record.msg = record.getMessage()
            record.args = None
            if record.exc_info:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
                record.exc_info = None
            self.destino.append(record)
        except Exception:  # noqa: BLE001 - un registro roto no tumba el trabajo
            pass


def _hijo(funcion: Callable[[], Any], canal: Any, memoria_mb: int) -> None:
    registros: list = []
    raiz = logging.getLogger()
    for manejador in list(raiz.handlers):
        raiz.removeHandler(manejador)
    raiz.addHandler(_Capturador(registros))
    try:
        limite = _espacio_ocupado() + memoria_mb * _MB
        _, duro = resource.getrlimit(resource.RLIMIT_AS)
        if duro != resource.RLIM_INFINITY:
            limite = min(limite, duro)
        # Blando Y duro: el propio trabajo no puede volver a subirselo.
        resource.setrlimit(resource.RLIMIT_AS, (limite, limite))
        respuesta = ("ok", funcion())
    except (MemoryError, RecursionError) as exc:
        respuesta = ("recursos", type(exc).__name__)
    except BaseException as exc:  # noqa: BLE001 - todo vuelve al padre, con su tipo
        respuesta = ("fallo", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
    try:
        canal.send((respuesta[0], respuesta[1], registros))
    except BaseException:  # noqa: BLE001
        try:
            canal.send((respuesta[0], respuesta[1], []))
        except BaseException:  # noqa: BLE001 - sin canal, el codigo de salida habla
            os._exit(70)
    finally:
        canal.close()


def _reemitir(registros: list) -> None:
    for registro in registros:
        try:
            logging.getLogger(registro.name).handle(registro)
        except Exception:  # noqa: BLE001
            continue


def ejecutar_aislado(
    funcion: Callable[[], Any], *, segundos: int, memoria_mb: int
) -> Any:
    """Ejecuta `funcion()` en un hijo con plazo y tope de memoria. Devuelve su valor.

    Levanta `TiempoAgotado`, `RecursosAgotados` o `FalloDelHijo`. El valor de
    vuelta tiene que poder serializarse (`pickle`): que sea pequeno es cosa de
    quien llama.
    """
    contexto = multiprocessing.get_context("fork")
    lector, escritor = contexto.Pipe(duplex=False)
    proceso = contexto.Process(
        target=_hijo, args=(funcion, escritor, memoria_mb), name="s9k-trabajo"
    )
    proceso.start()
    escritor.close()
    try:
        if not lector.poll(segundos):
            log.error("trabajo sin terminar a los %s s: se detiene el proceso %s",
                      segundos, proceso.pid)
            proceso.kill()
            proceso.join(10)
            raise TiempoAgotado(segundos)
        try:
            tipo, carga, registros = lector.recv()
        except EOFError:
            proceso.join(10)
            codigo = proceso.exitcode
            log.error("el proceso del trabajo termino sin respuesta (codigo %s)", codigo)
            if codigo is not None and codigo < 0 and -codigo == 9:
                raise RecursosAgotados("SIGKILL")
            raise FalloDelHijo(f"el proceso del trabajo termino con codigo {codigo}")
    finally:
        lector.close()
        proceso.join(5)
        if proceso.is_alive():
            proceso.kill()
            proceso.join(10)
    _reemitir(registros)
    if tipo == "ok":
        return carga
    if tipo == "recursos":
        raise RecursosAgotados(str(carga))
    raise FalloDelHijo(str(carga))


__all__ = [
    "DEFECTO_MEMORIA_MB", "DEFECTO_SEGUNDOS", "ENV_MAX_MEMORIA_MB",
    "ENV_MAX_SEGUNDOS", "FalloDelHijo", "RecursosAgotados", "TiempoAgotado",
    "ejecutar_aislado", "max_memoria_mb", "max_segundos",
]
