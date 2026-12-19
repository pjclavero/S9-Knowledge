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
* si a pesar de eso el OOM del cgroup (`MemoryMax` de la unidad) mata al hijo,
  el padre ve un codigo de salida -9 y levanta tambien `RecursosAgotados`. Para
  que el padre SIGA VIVO y pueda decirlo, la unidad declara
  `OOMPolicy=continue` (con el defecto de systemd, `stop`, el OOM de un hijo
  detiene la unidad entera, padre incluido, y el trabajo se queda «running»).

`fork` y no `spawn`: el hijo hereda el estado del proceso tal cual (modulos
importados, configuracion y, en las pruebas, los dobles instalados), y la
funcion no necesita poder serializarse.

LOS REGISTROS DEL HIJO
----------------------
Van por DOS caminos:

* en memoria, y se devuelven al padre con el resultado: el padre los re-emite
  en los mismos loggers, una sola vez, como si los hubiera emitido el;
* a un FICHERO, linea a linea (cada registro se vuelca al escribirse). Si el
  hijo muere sin responder --plazo agotado o `SIGKILL`--, el padre lee las
  ULTIMAS LINEAS de ese fichero y las deja en su propio log, de modo que el
  log del trabajo dice que estaba haciendo cuando se le paro. El fichero es
  privado (0600) y se borra siempre al terminar.

CONFIGURACION (entorno del worker, `worker.env`)
-----------------------------------------------
`S9K_INGEST_MAX_SECONDS`    plazo por trabajo, en segundos (defecto 7200).
`S9K_INGEST_MAX_MEMORY_MB`  presupuesto de memoria del hijo, en MB, por encima
                            de lo que ya ocupa al nacer (defecto 1024).
Un valor ausente, vacio, no entero o <= 0 usa el defecto y se avisa en el log:
no hay forma de APAGAR el tope desde la configuracion.
"""
from __future__ import annotations

import fnmatch
import logging
import multiprocessing
import os
import resource
import signal
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("jobs.limites")

ENV_MAX_SEGUNDOS = "S9K_INGEST_MAX_SECONDS"
ENV_MAX_MEMORIA_MB = "S9K_INGEST_MAX_MEMORY_MB"

#: DOS HORAS (orden del operador). Era una hora, estimada cuando la ingesta
#: no tenia LLM: con el extractor semantico local (`qwen2.5:7b`, 100-190 s por
#: fragmento, picos de 589 s) una hora son ~20-30 fragmentos, y la mitad se
#: reservaba para lo demas. Con 7200 s, y el semantico usando casi todo
#: (`jobs.semantica.FRACCION_DEL_PLAZO`), un trabajo hace ~40-60 fragmentos;
#: un documento mas largo no falla: escribe lo hecho segun avanza y se CONTINUA
#: en otro trabajo (`knowledge_v3.pipeline.por_lotes`). Sigue acotando cuanto
#: puede quedar parada la cola, que tiene un solo worker.
DEFECTO_SEGUNDOS = 7200

#: Presupuesto del hijo POR ENCIMA de lo que ya ocupa al nacer. 1 GB.
#:
#: LA CUENTA QUE LO FIJA. El cgroup del servicio (`MemoryHigh`/`MemoryMax` de
#: `s9-knowledge-worker.service`) cuenta mas cosas que las que ve `RLIMIT_AS`:
#:
#:   * lo que el HIJO reserva de nuevo ............ <= este presupuesto;
#:   * la cache de paginas del fichero leido ...... <= el tope de tamano de
#:     fuente (`S9K_INGEST_MAX_FILE_MB`, 256 MB por defecto);
#:   * el PADRE y las paginas que el hijo COPIA al escribir sobre lo heredado
#:     del fork (invisibles para `RLIMIT_AS`, que ya las contaba como ocupadas)
#:     .......................................... <= `RESERVA_PADRE_MB`.
#:
#: Presupuesto + fichero (1280 MB) cabe bajo `MemoryHigh` (1792M): en una
#: ingesta normal el kernel no tiene que frenar al servicio. Y presupuesto +
#: fichero + reserva (1792 MB) cabe bajo `MemoryMax` (2G): el `MemoryError` del
#: propio tope salta ANTES que el `SIGKILL` del cgroup. Una prueba comprueba
#: estas dos desigualdades leyendo la unidad. Subir el tope de tamano de fuente
#: o este presupuesto obliga a rehacer la cuenta.
DEFECTO_MEMORIA_MB = 1024

#: Lo que se reserva para el proceso PADRE del worker y para las copias que el
#: hijo hace de paginas heredadas: el worker con el motor importado ronda unos
#: cientos de MB de residente, y en el peor caso el hijo copia todo lo que
#: hereda. Es una estimacion, no una medida en la VM; se deja explicita para
#: que la cuenta de arriba se pueda revisar con un numero real.
RESERVA_PADRE_MB = 512

#: Cuantos registros del hijo se devuelven como mucho. Un trabajo que registra
#: sin control no puede convertir el canal de vuelta en el problema.
MAX_REGISTROS = 2000

#: Cuantas lineas del fichero de registro del hijo se rescatan cuando muere sin
#: responder, y cuantos bytes del final se leen como mucho para buscarlas.
LINEAS_RESCATADAS = 40
BYTES_RESCATADOS = 16 * 1024

_MB = 1024 * 1024
_FORMATO_FICHERO = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class TiempoAgotado(Exception):
    """El hijo no termino dentro del plazo. Se le ha matado."""

    def __init__(self, segundos: int):
        super().__init__(f"el trabajo supero el tiempo maximo de {segundos} s")
        self.segundos = segundos


class RecursosAgotados(Exception):
    """El hijo agoto la memoria o la pila (`MemoryError` / `RecursionError`),
    o murio por `SIGKILL` (el OOM del cgroup lo mata asi al pasar `MemoryMax`)."""

    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


class FalloDelHijo(Exception):
    """Cualquier otra excepcion no prevista dentro del hijo, ya formateada."""


class TrabajoCancelado(Exception):
    """Una persona cancelo el trabajo mientras corria (J-1). Se ha detenido al hijo.

    No es un fallo del trabajo: quien la recibe NO escribe desenlace (el estado
    `cancelled` ya lo escribio la cancelacion).
    """


#: J-1. Cada cuanto mira el padre si le han pedido parar, en segundos. El plazo
#: se sigue respetando: se espera en tramos de esta longitud hasta agotarlo.
TRAMO_DE_ESPERA = 1.0

#: Cuanto se deja al hijo para terminar tras `SIGTERM` antes del `SIGKILL`.
GRACIA_AL_DETENER = 5.0

#: La senal de cancelacion del trabajo EN CURSO en este proceso. La registra el
#: worker (`worker._Latido`) mientras dura el trabajo; fuera de el es `None` y
#: no hay nada que cancelar. Un `threading.Event`: la pone el hilo que vigila la
#: cola y la lee este, que es el que espera al hijo.
_cancelacion = None


def registrar_cancelacion(evento) -> None:
    """Registra (o retira, con `None`) la senal de cancelacion del trabajo en curso."""
    global _cancelacion
    _cancelacion = evento


def _cancelado() -> bool:
    evento = _cancelacion
    return bool(evento is not None and evento.is_set())


def _recogido(proceso) -> bool:
    """¿El padre ya RECOGIO al hijo (`waitpid`)? Sin preguntarle al sistema.

    `Process.exitcode` y `is_alive()` llaman a `waitpid` y RECOGEN al hijo si ha
    muerto: no sirven para mirar sin tocar. Se lee el `returncode` que el
    `Popen` de `multiprocessing` ya guardo; sin `Popen` legible se responde
    «recogido», que es lo que impide la senal (falla cerrado).
    """
    popen = getattr(proceso, "_popen", None)
    if popen is None:
        return True
    return getattr(popen, "returncode", None) is not None


def _senal_al_grupo(proceso, senal: int) -> None:
    """`senal` al GRUPO del hijo (el y sus nietos), SOLO mientras no se ha recogido.

    El hijo es lider de su grupo (`os.setpgrp()` al nacer, y el padre lo fija
    tambien con `os.setpgid` para no depender de quien llegue antes). Un nieto
    -- `tesseract`, `pdftoppm` -- hereda el grupo, asi que `killpg` lo alcanza
    aunque el hijo ya haya muerto y el nieto haya quedado huerfano.

    EL ORDEN ES LA GARANTIA (revision de #309). El pgid es el pid del hijo.
    Mientras el hijo no se ha recogido, aunque haya muerto, su pid sigue
    ocupado (zombi) y nadie puede crear un grupo con ese numero: `killpg` solo
    alcanza a ESTE grupo. Una vez recogido, si el grupo quedo vacio el numero
    se puede reutilizar y `killpg` alcanzaria a un grupo AJENO. Por eso: se
    mata al grupo ANTES de recoger, y sobre un hijo ya recogido no se envia
    nada. `ProcessLookupError` es «ya no habia nadie», no un error.
    """
    pid = proceso.pid
    if not pid:
        return
    if _recogido(proceso):
        log.warning("senal %s NO enviada: el proceso %s ya se recogio y su numero "
                    "de grupo puede ser de otro", senal, pid)
        return
    try:
        os.killpg(pid, senal)
    except ProcessLookupError:
        pass  # ni hijo ni nietos en ese grupo: ya no habia nadie
    except PermissionError:  # pragma: no cover - el grupo no es nuestro
        log.warning("no se pudo enviar la senal %s al grupo %s", senal, pid)


def _esperar_sin_recoger(proceso, segundos: float) -> bool:
    """¿Termino el hijo antes del plazo? Lo mira SIN recogerlo (`WNOWAIT`).

    Deja al hijo zombi -- su pid, que es el numero del grupo, sigue reservado
    -- para que el `killpg` que viene despues no pueda alcanzar a nadie mas.
    """
    return _desenlace_sin_recoger(proceso, segundos) is not False


def _desenlace_sin_recoger(proceso, segundos: float):
    """El codigo de salida del hijo (negativo = senal) SIN recogerlo.

    `False` si no termino en el plazo; `None` si termino y no se pudo leer como
    (ya recogido, o el sistema no lo dice). Es lo que permite saber de que
    murio el hijo sin `join`, que lo recogeria y liberaria su pid.
    """
    pid = proceso.pid
    if not pid or _recogido(proceso):
        return None
    limite = time.monotonic() + segundos
    while True:
        try:
            info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return None
        if info is not None:
            if info.si_code == os.CLD_EXITED:
                return info.si_status
            return -info.si_status
        if time.monotonic() >= limite:
            return False
        time.sleep(0.05)


def _detener(proceso) -> str:
    """Para al hijo y a SUS NIETOS: `SIGTERM` al grupo, una gracia, `SIGKILL` al grupo.

    Devuelve la senal que lo termino (`"SIGTERM"` o `"SIGKILL"`) para el log.
    El `SIGKILL` final va al GRUPO aunque el hijo ya haya muerto con el
    `SIGTERM`: un nieto que ignore el `SIGTERM` tambien tiene que morir.
    """
    termino = False
    try:
        _senal_al_grupo(proceso, signal.SIGTERM)
        termino = _esperar_sin_recoger(proceso, GRACIA_AL_DETENER)
    finally:
        # Primero el grupo; al hijo lo RECOGE despues `ejecutar_aislado`, tras
        # retirar sus temporales (ver `_senal_al_grupo`).
        _senal_al_grupo(proceso, signal.SIGKILL)
        _esperar_sin_recoger(proceso, 10)
    final = "SIGTERM" if termino else "SIGKILL"
    log.warning("proceso %s del trabajo detenido con %s (y su grupo con SIGKILL)",
                proceso.pid, final)
    return final


#: Marcador del PID del dueno en el patron de un temporal (`.review-{pid}-*.tmp`).
MARCA_PID = "{pid}"


def _temporales_de(temporales, pid) -> dict:
    """`{ruta: pid_del_dueno}` de los ficheros que casan con cada patron.

    El patron lleva `{pid}`: con ``pid`` entero, solo los de ESE proceso; con
    ``pid=None``, los de cualquiera, leyendo el pid de cada nombre. Un patron
    SIN `{pid}` no identifica al dueno y no casa con nada: nunca se borra lo que
    no se sabe de quien es.
    """
    hallados: dict = {}
    for directorio, patron in temporales:
        if MARCA_PID not in patron:
            continue
        antes, _, despues = patron.partition(MARCA_PID)
        for entrada in _entradas(directorio):
            nombre = entrada.name
            if not (nombre.startswith(antes) and entrada.is_file(follow_symlinks=False)):
                continue
            cifras = nombre[len(antes):].split("-", 1)[0]
            if not cifras.isdigit():
                continue
            dueno = int(cifras)
            if pid is not None and dueno != pid:
                continue
            if fnmatch.fnmatch(nombre, antes + str(dueno) + despues):
                hallados[os.path.join(str(directorio), nombre)] = dueno
    return hallados


def _entradas(directorio):
    try:
        return list(os.scandir(directorio))
    except OSError:
        return []


def _vive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # existe, aunque no sea nuestro
    return True


def _retirar(rutas, motivo: str) -> None:
    for ruta in sorted(rutas):
        try:
            os.unlink(ruta)
            log.warning("%s: %s", motivo, os.path.basename(ruta))
        except OSError:
            log.warning("no se pudo retirar el temporal %s", ruta, exc_info=True)


def _limpiar_temporales(temporales, pid: int) -> None:
    """Borra los temporales que dejo ESTE hijo, identificado por su PID.

    El hijo los borra el mismo al terminar bien (`review_export` usa
    `try/finally`), pero un `SIGTERM` con la accion por defecto o un `SIGKILL`
    no ejecuta ningun `finally`: el `.review-<pid>-*.tmp` a medio escribir se
    queda en el directorio de propuestas. Solo se borran los que llevan el PID
    de este hijo, y se hace ANTES de recogerlo: mientras es zombi su PID no
    puede ser de otro proceso. El temporal de otro exportador no se toca nunca.
    """
    _retirar(_temporales_de(temporales, pid), "temporal del trabajo detenido retirado")


def _retirar_temporales_de_muertos(temporales) -> None:
    """Al ARRANCAR una corrida: los temporales cuyo dueno (por PID) ya no existe.

    Son los de un hijo que murio sin que nadie limpiara (el worker cayo con el).
    Un PID vivo -- aunque ya sea de otro proceso -- se respeta: en la duda no
    se borra.
    """
    muertos = [r for r, dueno in _temporales_de(temporales, None).items()
               if not _vive(dueno)]
    _retirar(muertos, "temporal de una corrida muerta retirado")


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


def _hijo(funcion: Callable[[], Any], canal: Any, memoria_mb: int,
          registro_en_fichero: Optional[str]) -> None:
    # LO PRIMERO, ANTES DE NADA MAS (J-1). El hijo nace por `fork` y hereda los
    # manejadores del worker: en `--loop`, el de SIGTERM/SIGINT solo pone una
    # bandera de «termina tras el trabajo en curso». Heredado aqui, el SIGTERM
    # de CANCELAR no paraba nada y habia que esperar al SIGKILL. Se restablece
    # la accion POR DEFECTO (morir), y el hijo pasa a ser lider de su propio
    # grupo para que el padre pueda parar tambien a sus nietos con `killpg`.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        os.setpgrp()
    except OSError:  # pragma: no cover - el padre lo intenta tambien
        pass
    registros: list = []
    raiz = logging.getLogger()
    for manejador in list(raiz.handlers):
        raiz.removeHandler(manejador)
    # El fichero va PRIMERO: si el capturador rompe un registro, la linea del
    # fichero ya esta escrita. `FileHandler` vuelca cada registro al emitirlo.
    if registro_en_fichero:
        try:
            en_fichero = logging.FileHandler(registro_en_fichero, encoding="utf-8")
            en_fichero.setFormatter(logging.Formatter(_FORMATO_FICHERO))
            raiz.addHandler(en_fichero)
        except OSError:
            pass  # sin fichero se pierde el rescate, no el trabajo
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


def ultimas_lineas(ruta: str, lineas: int = LINEAS_RESCATADAS,
                   maximo: int = BYTES_RESCATADOS) -> list[str]:
    """Las ultimas `lineas` del fichero de registro del hijo (como mucho `maximo` bytes)."""
    try:
        with open(ruta, "rb") as fichero:
            fichero.seek(0, os.SEEK_END)
            tamano = fichero.tell()
            fichero.seek(max(0, tamano - maximo))
            cola = fichero.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [linea for linea in cola.splitlines() if linea.strip()][-lineas:]


def _rescatar(ruta: Optional[str], motivo: str) -> None:
    """Deja en el log del padre lo ultimo que el hijo registro antes de morir."""
    if not ruta:
        return
    cola = ultimas_lineas(ruta)
    if cola:
        log.error("%s; ultimas lineas registradas por el trabajo:\n%s",
                  motivo, "\n".join(cola))
    else:
        log.error("%s; el trabajo no llego a registrar nada", motivo)


def _esperar(lector, segundos: float) -> bool:
    """¿Hay respuesta del hijo antes del plazo? Corta antes si cancelan (J-1).

    Se espera en TRAMOS (`TRAMO_DE_ESPERA`) y no de una vez: entre tramo y
    tramo se mira la senal de cancelacion. Devuelve False por plazo agotado O
    por cancelacion; quien llama distingue con `_cancelado()`.
    """
    limite = time.monotonic() + segundos
    while True:
        if _cancelado():
            return False
        quedan = limite - time.monotonic()
        if quedan <= 0:
            return False
        if lector.poll(min(TRAMO_DE_ESPERA, quedan)):
            return True


def ejecutar_aislado(
    funcion: Callable[[], Any], *, segundos: int, memoria_mb: int,
    temporales: Iterable[tuple] = (),
) -> Any:
    """Ejecuta `funcion()` en un hijo con plazo y tope de memoria. Devuelve su valor.

    Levanta `TiempoAgotado`, `RecursosAgotados`, `FalloDelHijo` o
    `TrabajoCancelado`. El valor de vuelta tiene que poder serializarse
    (`pickle`): que sea pequeno es cosa de quien llama.

    `temporales`: pares `(directorio, patron)` de ficheros que el hijo crea y
    borra el mismo al terminar bien. El patron lleva `{pid}` (el del proceso
    que los escribe). Si el hijo MUERE (cancelado, plazo, sin responder), el
    padre retira SOLO los que llevan el pid de ESE hijo (`_limpiar_temporales`);
    al arrancar, los de un dueno que ya no existe
    (`_retirar_temporales_de_muertos`). Nunca el de otro exportador vivo.

    PARAR ES PARAR AL GRUPO (J-1). Al cancelar Y al vencer el plazo, el padre
    manda `SIGTERM` al grupo del hijo, deja una gracia y manda `SIGKILL` al
    grupo: los nietos mueren con el.
    """
    temporales = tuple((Path(d), p) for d, p in temporales)
    _retirar_temporales_de_muertos(temporales)
    try:
        descriptor, ruta = tempfile.mkstemp(prefix="s9k-trabajo-", suffix=".log")
        os.close(descriptor)
    except OSError:
        ruta = None
    contexto = multiprocessing.get_context("fork")
    lector, escritor = contexto.Pipe(duplex=False)
    proceso = contexto.Process(
        target=_hijo, args=(funcion, escritor, memoria_mb, ruta), name="s9k-trabajo"
    )
    murio = False
    try:
        proceso.start()
        # El padre fija tambien el grupo: asi no depende de que el hijo haya
        # llegado ya a su `os.setpgrp()` cuando haya que pararlo.
        try:
            os.setpgid(proceso.pid, proceso.pid)
        except OSError:
            pass
        escritor.close()
        try:
            if not _esperar(lector, segundos):
                murio = True
                if _cancelado():
                    _detener(proceso)
                    _rescatar(ruta, f"trabajo detenido por cancelacion "
                                    f"(proceso {proceso.pid})")
                    raise TrabajoCancelado()
                _detener(proceso)
                _rescatar(ruta, f"trabajo detenido al agotar el plazo de {segundos} s "
                                f"(proceso {proceso.pid})")
                raise TiempoAgotado(segundos)
            try:
                tipo, carga, registros = lector.recv()
            except EOFError:
                murio = True
                # Los nietos de un hijo que murio solo siguen vivos: al grupo,
                # ANTES de recoger al hijo (si no, el numero del grupo podria
                # ser ya de otro). Su codigo se lee SIN recogerlo.
                salida = _desenlace_sin_recoger(proceso, 10)
                _senal_al_grupo(proceso, signal.SIGKILL)
                # Si no habia salido, el SIGKILL es nuestro: no es su codigo.
                codigo = None if salida is False else salida
                _rescatar(ruta, f"el proceso del trabajo termino sin responder "
                                f"(codigo de salida {codigo})")
                if codigo is not None and codigo < 0 and -codigo == 9:
                    raise RecursosAgotados("SIGKILL")
                raise FalloDelHijo(f"el proceso del trabajo termino con codigo {codigo}")
        finally:
            lector.close()
            if not _esperar_sin_recoger(proceso, 5):
                murio = True
                _senal_al_grupo(proceso, signal.SIGKILL)
                _esperar_sin_recoger(proceso, 10)
            if murio:
                # ANTES de recoger: el hijo es zombi y su PID solo es suyo.
                _limpiar_temporales(temporales, proceso.pid)
            proceso.join(10)
    finally:
        if ruta:
            try:
                os.unlink(ruta)
            except OSError:
                pass
    _reemitir(registros)
    if tipo == "ok":
        return carga
    if tipo == "recursos":
        raise RecursosAgotados(str(carga))
    raise FalloDelHijo(str(carga))


__all__ = [
    "DEFECTO_MEMORIA_MB", "DEFECTO_SEGUNDOS", "ENV_MAX_MEMORIA_MB",
    "ENV_MAX_SEGUNDOS", "FalloDelHijo", "RESERVA_PADRE_MB", "RecursosAgotados",
    "TrabajoCancelado", "registrar_cancelacion",
    "TiempoAgotado", "ejecutar_aislado", "max_memoria_mb", "max_segundos",
    "ultimas_lineas",
]
