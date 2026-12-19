# -*- coding: utf-8 -*-
"""Lista de comprobacion PREVIA al ensayo del recorrido real (RC). Solo lectura.

QUE ES ESTO
-----------
El ensayo RC recorre entero el camino del producto:

    subir fichero -> el escaner lo detecta -> mapping decide workspace/ambito/
    partida -> Source -> ingest_v3 -> progreso -> REVIEW -> plan sellado ->
    APPLY -> el worker OBSERVA Neo4j real -> proyecta -> resultado navegable
    -> procedencia -> evidencia literal

Las rondas anteriores midieron que ese recorrido no se rompe por codigo, sino
POR DESPLIEGUE: almacenes que escritor y lector resuelven distinto, un
directorio de fuentes vacio, un interruptor de panel escrito con el nombre del
hueco en vez de con su LETRA. Ninguno de esos fallos produce un error: producen
una pantalla vacia y un operador tranquilo. Este guion los convierte en
comprobaciones que se OBSERVAN antes de empezar.

DOCTRINA
--------
- **Fail closed.** Solo el codigo de salida 0 autoriza a empezar el ensayo.
- **AUSENCIA != CERO.** Una comprobacion que no pudo mirar devuelve PENDIENTE,
  nunca VERDE. PENDIENTE no autoriza nada.
- **Sin instrumental externo.** Solo biblioteca estandar: `jq` no esta
  instalado en el entorno de trabajo y un vigia que lo usaba giro en vacio sin
  emitir nada. Y la primera comprobacion que corre es el CANARIO: un sondeo
  que TIENE que salir en rojo. Si el canario sale verde, el instrumento no
  sirve y el guion aborta sin juzgar nada mas.
- **Ni un secreto por pantalla.** De las credenciales se observan existencia,
  modo y propietario. Nunca el valor, ni en salida, ni en errores, ni en
  `argv`.

QUE **NO** HACE
---------------
No despliega, no enciende maquinas, no escribe en el grafo, no arranca
servicios y no toca produccion. Lo unico que escribe es un fichero temporal
dentro del almacen de propuestas —la unica forma de saber si el escritor podra
escribir es escribir— y lo borra acto seguido.

USO
---
    python3 deploy/scripts/preflight_ensayo_rc.py --workspace <ws>

Codigos de salida:
    0 = todas VERDE          -> el ensayo puede empezar
    1 = alguna PENDIENTE     -> NO empezar: hay algo que no se pudo mirar
    2 = alguna ROJA          -> NO empezar: hay un requisito incumplido
    3 = instrumental invalido (el canario no dio rojo) o uso incorrecto
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

VERDE = "VERDE"
ROJO = "ROJO"
PENDIENTE = "PENDIENTE"

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Las LETRAS de los huecos del chasis que el ensayo necesita encendidos.
#: Con el nombre del hueco en vez de la letra no monta nada y la pantalla no
#: distingue «apagado» de «no autorizado»: por eso se comprueba la letra.
HUECOS_DEL_ENSAYO = {
    "B": "Operaciones (alta de fuente y lanzamiento de ingesta)",
    "C": "Review (cola de propuestas y decision humana)",
    "F": "Sources (catalogo de fuentes)",
    "G": "Entities (resultado navegable)",
}

#: Unicos valores que ENCIENDEN un hueco. Copiados del contrato del chasis
#: (`viewer/app/chassis.py::FLAG_ON_VALUES`): "si" o "yes" no encienden nada.
VALORES_ENCENDIDO = frozenset({"true", "1"})

#: Variables cuyo VALOR es un secreto: no se imprimen jamas, y estar en el
#: entorno del proceso ya es un defecto (el orden correcto es gestor de
#: secretos -> fichero 0600 -> stdin -> variable efimera).
SECRETOS_EN_ENTORNO = ("S9K_NEO4J_PASSWORD",)

#: Digitos hexadecimales minimos para que `S9K_ENSAYO_COMMIT` identifique UN
#: commit. Menos que esto es una puerta degenerada: casa por prefijo con
#: arboles que no son el declarado y sale verde sin verificar nada.
LONGITUD_MINIMA_DEL_COMMIT = 7


@dataclass(frozen=True)
class Resultado:
    """El desenlace de UNA comprobacion. `detalle` nunca lleva un secreto."""

    id: str
    estado: str
    detalle: str


@dataclass(frozen=True)
class Contexto:
    """Lo que las comprobaciones necesitan saber del ensayo.

    `modo` (C1): ``upgrade`` (defecto, ESTRICTO: el almacen de revision tiene
    que existir ya) o ``fresh`` (el almacen aun puede no existir: lo creara el
    despliegue). `usuario_servicio`: si se da, los permisos del almacen se
    evaluan para ESE usuario (por bits de modo), no para quien ejecuta.
    """

    env: dict
    workspace: str
    modo: str = "upgrade"
    usuario_servicio: Optional[str] = None
    grupo_servicio: Optional[str] = None


# ---------------------------------------------------------------------------
# Resolvedores CANONICOS del producto
# ---------------------------------------------------------------------------
# No se vuelve a derivar aqui ninguna ruta. Derivarla seria crear la segunda
# verdad que este guion existe para detectar: el motor escribiendo en una
# carpeta y el visor mirando otra, los dos «funcionando». Se cargan los
# modulos del producto por ruta (solo dependen de la biblioteca estandar) y si
# no se pueden cargar, la comprobacion sale PENDIENTE, nunca VERDE.

def _cargar(nombre: str, ruta: Path):
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    if spec is None or spec.loader is None:  # pragma: no cover - ruta inexistente
        raise ImportError(str(ruta))
    modulo = importlib.util.module_from_spec(spec)
    # Registrado ANTES de ejecutar: `@dataclass` del modulo cargado resuelve
    # sus anotaciones por `sys.modules[__module__]` y sin esto revienta.
    sys.modules[nombre] = modulo
    spec.loader.exec_module(modulo)
    return modulo


def _service_state(raiz: Path = REPO_ROOT):
    return _cargar("_s9k_service_state",
                   raiz / "data-engine" / "app" / "knowledge_v3" / "service_state.py")


def _review_paths(raiz: Path = REPO_ROOT):
    return _cargar(
        "_s9k_review_paths",
        raiz / "data-engine" / "app" / "knowledge_v3" / "review_paths.py",
    )


def _review_decisions(raiz: Path = REPO_ROOT):
    return _cargar(
        "_s9k_review_decisions",
        raiz / "data-engine" / "app" / "knowledge_v3" / "review_decisions.py",
    )


class VisorNoCargable(Exception):
    """El visor de ESTA release no se puede importar con este interprete.

    Su mensaje nombra la causa y el interprete que se esta usando, para que el
    operador sepa con cual repetir. Nunca se traduce en VERDE: la comprobacion
    que lo recibe sale PENDIENTE.
    """


def _preparar_visor(raiz: Path = REPO_ROOT) -> None:
    """Deja importable el paquete `app` DEL VISOR DE ESTA RELEASE.

    RC2-03. `viewer/app/sources_catalog.py` hace `from app import config`, y
    `app` solo existe si `<release>/viewer` esta en `sys.path`. Ejecutado como
    `python <release>/deploy/scripts/preflight_ensayo_rc.py` el `sys.path[0]`
    es `deploy/scripts`, asi que `app` no resolvia —ni siquiera con el
    interprete del venv del visor— y las comprobaciones salian PENDIENTE.

    El visor se localiza RELATIVO A ESTE FICHERO (`REPO_ROOT`), nunca por el
    directorio de trabajo ni por `PYTHONPATH`. Se pone el ULTIMO en el
    `sys.path` si no esta, y se comprueba que el `app` que acaba importado es
    el de esta release y no otro paquete homonimo.
    """
    visor = (raiz / "viewer").resolve()
    if not (visor / "app" / "__init__.py").is_file():
        raise VisorNoCargable(
            f"no hay visor en esta release ({visor / 'app'} no existe)")
    if str(visor) not in sys.path:
        sys.path.append(str(visor))
    try:
        modulo = importlib.import_module("app.config")
    except ImportError as exc:
        faltante = getattr(exc, "name", None) or type(exc).__name__
        raise VisorNoCargable(
            f"el interprete {sys.executable} no puede importar el visor de esta "
            f"release (falta `{faltante}`): repetir con el interprete del venv "
            "del visor (<release>/viewer/.venv/bin/python)") from exc
    origen = Path(getattr(modulo, "__file__", "") or "").resolve()
    # Estricto: el fichero EXACTO del visor. «Bajo `viewer/`» no basta: un `app`
    # instalado en `viewer/.venv/.../site-packages` tambien cuelga de ahi.
    esperado = (visor / "app" / "config.py").resolve()
    if origen != esperado:
        raise VisorNoCargable(
            f"`app` resuelve a OTRO paquete ({origen.parent}) y no al visor de "
            f"esta release ({visor / 'app'})")


def _sources_catalog(raiz: Path = REPO_ROOT):
    _preparar_visor(raiz)
    return _cargar(
        "_s9k_sources_catalog", raiz / "viewer" / "app" / "sources_catalog.py"
    )


# ---------------------------------------------------------------------------
# 0. CANARIO — el instrumento tiene que saber dar rojo
# ---------------------------------------------------------------------------

def canario(ctx: Contexto) -> Resultado:
    """Sondeo con la respuesta conocida: la condicion es falsa a proposito.

    Un vigia que gira en vacio y no emite nada se lee igual que uno que no
    encontro defectos. Antes de creerse ningun VERDE de abajo, este guion
    comprueba que su propia maquinaria sabe producir un ROJO.
    """
    condicion_falsa = Path("/s9k/no/existe/jamas").exists()
    if condicion_falsa:  # pragma: no cover - el sistema de ficheros no miente
        return Resultado("canario", VERDE, "imposible")
    return Resultado("canario", ROJO, "rojo esperado: el instrumento responde")


# ---------------------------------------------------------------------------
# 1. Almacen de propuestas — el invariante del Corte 3
# ---------------------------------------------------------------------------

def propuestas_declarada(ctx: Contexto) -> Resultado:
    crudo = ctx.env.get("S9K_V3_REVIEW_PROPOSALS_DIR")
    if not crudo:
        return Resultado(
            "propuestas.declarada", ROJO,
            "S9K_V3_REVIEW_PROPOSALS_DIR sin declarar: escritor y visor caerian "
            "cada uno en su defecto y la cola de revision saldria vacia sin error",
        )
    ruta = Path(crudo)
    if not ruta.is_absolute():
        return Resultado(
            "propuestas.declarada", ROJO,
            "ruta relativa: dos procesos con distinto directorio de trabajo "
            "resuelven dos almacenes distintos",
        )
    if _bajo(ruta, REPO_ROOT):
        return Resultado(
            "propuestas.declarada", ROJO,
            "el almacen esta DENTRO del arbol del codigo: un redespliegue lo "
            "sustituye y la cola de revision desaparece",
        )
    return Resultado("propuestas.declarada", VERDE, f"declarada: {ruta}")


def propuestas_utilizable(ctx: Contexto) -> Resultado:
    """Existe, se lee y se ESCRIBE. Apuntarla a algo inexistente daba consola muda."""
    crudo = ctx.env.get("S9K_V3_REVIEW_PROPOSALS_DIR")
    if not crudo:
        return Resultado("propuestas.utilizable", PENDIENTE,
                         "sin ruta declarada no hay nada que mirar")
    ruta = Path(crudo)
    if not ruta.is_dir():
        return Resultado("propuestas.utilizable", ROJO,
                         "el directorio declarado NO existe")
    if not os.access(ruta, os.R_OK | os.X_OK):
        return Resultado("propuestas.utilizable", ROJO,
                         "existe pero el visor no podria leerlo")
    # EL TESTIGO SE BORRA SIEMPRE. Sin `finally`, un fallo a mitad (medido:
    # un `OSError` en el `unlink`) deja `.s9k-preflight-testigo` residual en el
    # almacen que el operador va a mirar. El estado resultante es ROJO, asi que
    # no es un falso verde -- pero un guion de SOLO LECTURA no puede dejar
    # basura detras, y menos ahi.
    testigo = ruta / ".s9k-preflight-testigo"
    quedo = False
    try:
        testigo.write_text("", encoding="utf-8")
        # Se comprueba el EFECTO, no que la llamada no levantara: un montaje de
        # solo lectura con cache puede aceptar el `write` y no dejar nada.
        if not testigo.is_file():
            return Resultado("propuestas.utilizable", ROJO,
                             "la escritura no dejo el fichero: el almacen no es "
                             "escribible de verdad")
    except OSError as exc:
        return Resultado("propuestas.utilizable", ROJO,
                         f"el escritor no podria escribir: {exc.strerror}")
    finally:
        # SIEMPRE. Sin esto, cualquier salida entre el `write` y el borrado deja
        # `.s9k-preflight-testigo` residual en el almacen que el operador va a
        # mirar; el desenlace era ROJO --no un falso verde-- pero un guion de
        # solo lectura no deja basura, y menos ahi.
        try:
            testigo.unlink(missing_ok=True)
        except OSError:
            quedo = True
    if quedo:
        # No se pudo retirar: se dice, no se tapa.
        return Resultado("propuestas.utilizable", ROJO,
                         "quedo un fichero testigo en el almacen de propuestas")
    return Resultado("propuestas.utilizable", VERDE,
                     "existe, legible y escribible (comprobado escribiendo)")


def propuestas_derivacion_unica(ctx: Contexto) -> Resultado:
    """El resolvedor CANONICO del producto tiene que devolver ESA ruta."""
    crudo = ctx.env.get("S9K_V3_REVIEW_PROPOSALS_DIR")
    if not crudo:
        return Resultado("propuestas.derivacion_unica", PENDIENTE,
                         "sin ruta declarada no se puede comparar")
    try:
        resolvedor = _review_paths()
    except Exception as exc:  # noqa: BLE001 - se informa, no se traga
        return Resultado("propuestas.derivacion_unica", PENDIENTE,
                         f"no se pudo cargar el resolvedor del motor: {type(exc).__name__}")
    previo = os.environ.get("S9K_V3_REVIEW_PROPOSALS_DIR")
    os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"] = crudo
    try:
        obtenida = Path(resolvedor.default_proposals_dir())
    finally:
        if previo is None:
            os.environ.pop("S9K_V3_REVIEW_PROPOSALS_DIR", None)
        else:
            os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"] = previo
    if obtenida != Path(crudo):
        return Resultado("propuestas.derivacion_unica", ROJO,
                         "el resolvedor del producto devuelve OTRA ruta")
    return Resultado("propuestas.derivacion_unica", VERDE,
                     "el resolvedor canonico devuelve la ruta declarada")


# ---------------------------------------------------------------------------
# 2. review.sqlite3 — el invariante del Corte 2
# ---------------------------------------------------------------------------

def review_db_compartida(ctx: Contexto) -> Resultado:
    """Visor y motor tienen que resolver EL MISMO fichero.

    Si se separan los volumenes, el falso exito vuelve POR DESPLIEGUE: el
    operador decide, el motor no ve la decision, y nadie ve un error.

    C1: ya no hay tres derivaciones que comparar. La ruta sale de UNA funcion
    (`review_paths.default_review_db`), que visor y motor llaman. Lo que se
    comprueba aqui es que la DECLARACION es valida (no vacia, no relativa, no
    un directorio) y que el motor, resolviendo con ESE entorno, devuelve la
    ruta declarada.
    """
    base = ctx.env.get("S9K_V3_REVIEW_DATABASE_PATH")
    decisiones = ctx.env.get("S9K_V3_REVIEW_DECISIONS_PATH")
    if base is None and not decisiones:
        return Resultado(
            "review_db.compartida", ROJO,
            "ni S9K_V3_REVIEW_DATABASE_PATH ni S9K_V3_REVIEW_DECISIONS_PATH: "
            "cada proceso caeria en el defecto de SU arbol",
        )
    try:
        resolvedor = _review_paths()
        motor = _review_decisions()
    except Exception as exc:  # noqa: BLE001
        return Resultado("review_db.compartida", PENDIENTE,
                         f"no se pudo cargar el lector del motor: {type(exc).__name__}")
    if base is not None:
        # DECLARADA: su forma se juzga con la validacion canonica, y se dice
        # POR QUE (vacia != relativa != directorio).
        try:
            resolvedor.validar_declaracion(base)
        except resolvedor.ReviewDbConfigError as exc:
            return Resultado("review_db.compartida", ROJO,
                             f"S9K_V3_REVIEW_DATABASE_PATH invalida [{exc.causa}]: {exc}")
    guardado = {k: os.environ.get(k) for k in
                ("S9K_V3_REVIEW_DATABASE_PATH", "S9K_V3_REVIEW_DECISIONS_PATH")}
    for clave, valor in (("S9K_V3_REVIEW_DATABASE_PATH", base),
                         ("S9K_V3_REVIEW_DECISIONS_PATH", decisiones)):
        if valor is not None and (valor or clave.endswith("DATABASE_PATH")):
            os.environ[clave] = valor
        else:
            os.environ.pop(clave, None)
    try:
        del_motor = motor.default_decisions_db()
    except Exception as exc:  # noqa: BLE001
        return Resultado("review_db.compartida", ROJO,
                         f"el motor no resuelve la base: {exc}")
    finally:
        for clave, valor in guardado.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor
    if del_motor is None:
        return Resultado("review_db.compartida", ROJO,
                         "el motor no resuelve NINGUNA base de decisiones")
    esperada = Path(base) if base is not None else Path(decisiones).with_name("review.sqlite3")
    if Path(del_motor) != esperada:
        return Resultado("review_db.compartida", ROJO,
                         "visor y motor resuelven ficheros DISTINTOS")
    if not esperada.is_absolute():
        return Resultado("review_db.compartida", ROJO, "ruta relativa")
    if _bajo(esperada, REPO_ROOT):
        return Resultado("review_db.compartida", ROJO,
                         "review.sqlite3 bajo el arbol del codigo: un redespliegue "
                         "se lleva por delante las decisiones humanas")
    if not esperada.parent.is_dir():
        # En fresh el directorio lo crea el despliegue junto con el almacen.
        if ctx.modo == "fresh":
            return Resultado("review_db.compartida", VERDE,
                             f"visor y motor resuelven el mismo fichero: {esperada} "
                             "(el directorio lo creara el despliegue: fresh)")
        return Resultado("review_db.compartida", ROJO,
                         "el directorio de review.sqlite3 no existe")
    return Resultado("review_db.compartida", VERDE,
                     f"visor y motor resuelven el mismo fichero: {esperada}")


def review_db_existente(ctx: Contexto) -> Resultado:
    """C1 · H-04/H-18. El almacen de decisiones EXISTE y es el de revision.

    ESTE es el falso verde que se medio: en un upgrade con una ruta nueva bajo
    el state root el preflight decia «APTO: el estado sobrevive» mientras las
    decisiones quedaban huerfanas y el visor creaba una base vacia. La
    SUPERVIVENCIA del estado se observa: el fichero esta, abre y tiene
    `human_decisions`.

    * `upgrade` (defecto): AUSENTE es ROJO. Vacia (schema correcto, 0 filas)
      es VERDE: vacia != ausente.
    * `fresh`: AUSENTE es VERDE (lo crea el despliegue); lo que ya esta y no es
      valido (corrupto, ajeno, directorio, sin permisos) es ROJO igual.
    """
    base = ctx.env.get("S9K_V3_REVIEW_DATABASE_PATH")
    if base is None:
        return Resultado("review_db.existente", PENDIENTE,
                         "S9K_V3_REVIEW_DATABASE_PATH sin declarar: no hay "
                         "almacen que mirar")
    try:
        resolvedor = _review_paths()
        ruta = resolvedor.validar_declaracion(base)
    except resolvedor.ReviewDbConfigError as exc:
        return Resultado("review_db.existente", ROJO,
                         f"declaracion invalida [{exc.causa}]: {exc}")
    except Exception as exc:  # noqa: BLE001
        return Resultado("review_db.existente", PENDIENTE,
                         f"no se pudo cargar el resolvedor: {type(exc).__name__}")
    como = None
    if ctx.usuario_servicio:
        try:
            como = _como_servicio(ctx.usuario_servicio, ctx.grupo_servicio)
        except Exception as exc:  # noqa: BLE001
            return Resultado("review_db.existente", PENDIENTE,
                             f"usuario del servicio no resoluble: {type(exc).__name__}")
    ins = resolvedor.inspect_review_db(ruta, escritura=True, como=como)
    if ins.valido:
        return Resultado("review_db.existente", VERDE,
                         f"almacen existente, abre y tiene human_decisions "
                         f"({ins.decisiones} decision(es)), escribible")
    if ins.causa == resolvedor.CAUSA_NO_EXISTE and ctx.modo == "fresh":
        return Resultado("review_db.existente", VERDE,
                         "AUSENTE en modo fresh: lo creara el despliegue")
    return Resultado("review_db.existente", ROJO,
                     f"[{ins.causa}] {ins.detalle}")


def _como_servicio(usuario: str, grupo: Optional[str]):
    import grp  # noqa: PLC0415
    import pwd  # noqa: PLC0415

    uid = int(usuario) if usuario.isdigit() else pwd.getpwnam(usuario).pw_uid
    gids = set()
    if grupo:
        gids.add(int(grupo) if grupo.isdigit() else grp.getgrnam(grupo).gr_gid)
    try:
        info = pwd.getpwuid(uid)
        gids.add(info.pw_gid)
        gids.update(g.gr_gid for g in grp.getgrall() if info.pw_name in g.gr_mem)
    except KeyError:
        pass
    return uid, frozenset(gids)


def estado_persistente_sobrevive(ctx: Contexto) -> Resultado:
    """Almacen de propuestas y review.sqlite3 bajo el MISMO state root."""
    propuestas = ctx.env.get("S9K_V3_REVIEW_PROPOSALS_DIR")
    base = ctx.env.get("S9K_V3_REVIEW_DATABASE_PATH") or ctx.env.get(
        "S9K_V3_REVIEW_DECISIONS_PATH")
    raiz = ctx.env.get("S9K_STATE_ROOT")
    if not (propuestas and base):
        return Resultado("estado.persistente", PENDIENTE,
                         "faltan rutas por declarar: no se puede comparar")
    if not raiz:
        return Resultado("estado.persistente", ROJO,
                         "S9K_STATE_ROOT sin declarar: no hay un solo sitio del que "
                         "hablar al reiniciar ni al hacer copia")
    # PUERTA DEGENERADA. `S9K_STATE_ROOT=/` hace que TODO caiga "bajo el state
    # root" y la comprobacion salga verde sin comprobar nada: cualquier reparto
    # de rutas la satisface. Un state root es un directorio propio del
    # despliegue, no el sistema de ficheros entero.
    raiz_abs = Path(raiz)
    if not raiz_abs.is_absolute() or len(raiz_abs.resolve().parts) < 3:
        return Resultado("estado.persistente", ROJO,
                         "S9K_STATE_ROOT degenerado: tiene que ser un directorio "
                         "propio del despliegue, no la raiz del sistema")
    fuera = [n for n, p in (("propuestas", propuestas), ("review.sqlite3", base))
             if not _bajo(Path(p), Path(raiz))]
    if fuera:
        return Resultado("estado.persistente", ROJO,
                         f"fuera del state root: {', '.join(fuera)}")
    return Resultado("estado.persistente", VERDE,
                     "propuestas y review.sqlite3 bajo el state root declarado")


def reinicio_no_reprocesa(ctx: Contexto) -> Resultado:
    """Reiniciar NO debe reprocesarlo todo: el escaner recuerda lo ya visto.

    Requisito del ensayo, declarado ANTES de que exista el escaner. No hay
    marca de estado del escaner que mirar, asi que esto no puede salir verde:
    sale PENDIENTE y bloquea, que es lo contrario de darlo por bueno.
    """
    marca = ctx.env.get("S9K_SCANNER_STATE_PATH")
    if not marca:
        return Resultado(
            "reinicio.no_reprocesa", PENDIENTE,
            "el escaner no declara estado durable (S9K_SCANNER_STATE_PATH). "
            "Observacion exigida cuando exista: tras reiniciar, cero jobs "
            "nuevos para ficheros ya ingeridos y los ya vistos no cambian de id",
        )
    if not Path(marca).is_absolute() or _bajo(Path(marca), REPO_ROOT):
        return Resultado("reinicio.no_reprocesa", ROJO,
                         "estado del escaner relativo o bajo el arbol del codigo")
    if not Path(marca).parent.is_dir():
        return Resultado("reinicio.no_reprocesa", ROJO,
                         "el directorio del estado del escaner no existe")
    return Resultado("reinicio.no_reprocesa", VERDE,
                     "el escaner declara estado durable fuera de la release")


# ---------------------------------------------------------------------------
# 3. Fuentes — el paso 1 deja de ser usable SIN NINGUN ERROR
# ---------------------------------------------------------------------------

def _causa(exc: BaseException) -> str:
    """Causa legible: el mensaje propio si es del instrumento, si no el tipo."""
    return str(exc) if isinstance(exc, VisorNoCargable) else type(exc).__name__


def fuentes_pobladas(ctx: Contexto) -> Resultado:
    """Mide lo MISMO que vera el producto: `listar_fuentes(env)` del catalogo.

    RC2-04. Antes solo se pasaba `S9K_INGEST_SOURCES_DIR`, de modo que con
    `S9K_VAULT_ROOT` declarado el preflight miraba el catalogo PLANO y daba un
    rojo falso. La resolucion (boveda o plano, y que cuenta como «declarado»)
    es del catalogo del visor y NO se duplica: se le pasa el entorno entero.
    """
    try:
        catalogo = _sources_catalog()
    except Exception as exc:  # noqa: BLE001
        return Resultado("fuentes.pobladas", PENDIENTE,
                         f"no se pudo cargar el catalogo: {_causa(exc)}")
    env = dict(ctx.env)
    try:
        declarada = catalogo.ubicacion_declarada(env)
    except Exception as exc:  # noqa: BLE001
        return Resultado("fuentes.pobladas", PENDIENTE,
                         f"no se pudo consultar la declaracion: {type(exc).__name__}")
    if not declarada:
        return Resultado("fuentes.pobladas", ROJO,
                         "ni S9K_VAULT_ROOT ni S9K_INGEST_SOURCES_DIR declarados: "
                         "el catalogo caeria en los ejemplos del repositorio")
    try:
        fuentes = catalogo.listar_fuentes(env)
    except Exception as exc:  # noqa: BLE001
        return Resultado("fuentes.pobladas", ROJO,
                         f"el catalogo no se pudo consultar: {type(exc).__name__}")
    if not fuentes:
        return Resultado("fuentes.pobladas", ROJO,
                         "directorio de fuentes VACIO: el paso 1 deja de ser usable "
                         "sin dar ni un error")
    return Resultado("fuentes.pobladas", VERDE,
                     f"{len(fuentes)} fuente(s) elegible(s) segun el catalogo del producto")


# ---------------------------------------------------------------------------
# 4. Paneles — interruptor por LETRA, fail closed
# ---------------------------------------------------------------------------

def paneles_por_letra(ctx: Contexto) -> Resultado:
    apagados = []
    for letra, que_es in sorted(HUECOS_DEL_ENSAYO.items()):
        valor = ctx.env.get(f"S9K_PANEL_{letra}_ENABLED")
        encendido = valor is not None and valor.strip().lower() in VALORES_ENCENDIDO
        if not encendido:
            apagados.append(f"{letra} ({que_es})")
    if apagados:
        return Resultado("paneles.por_letra", ROJO,
                         "huecos sin encender: " + "; ".join(apagados))
    return Resultado("paneles.por_letra", VERDE,
                     "B, C, F y G encendidos por LETRA con un valor que el chasis acepta")


def paneles_sin_nombres(ctx: Contexto) -> Resultado:
    """Un interruptor escrito con el NOMBRE del hueco no enciende nada."""
    validas = {f"S9K_PANEL_{l}_ENABLED" for l in HUECOS_DEL_ENSAYO}
    validas.add("S9K_PANEL_RESULTADO_ENABLED")  # pantalla de resultado, no es hueco
    intrusas = sorted(
        k for k in ctx.env
        if k.startswith("S9K_PANEL_") and k.endswith("_ENABLED") and k not in validas
    )
    if intrusas:
        return Resultado("paneles.sin_nombres", ROJO,
                         "interruptores que el chasis no lee (¿nombre en vez de "
                         "letra?): " + ", ".join(intrusas))
    return Resultado("paneles.sin_nombres", VERDE,
                     "ningun interruptor de panel fuera del contrato por letra")


def resultado_navegable(ctx: Contexto) -> Resultado:
    valor = ctx.env.get("S9K_PANEL_RESULTADO_ENABLED")
    if valor is None or valor.strip().lower() not in VALORES_ENCENDIDO:
        return Resultado("resultado.navegable", ROJO,
                         "S9K_PANEL_RESULTADO_ENABLED apagado: el ultimo tramo del "
                         "recorrido (resultado -> procedencia -> evidencia) no se sirve")
    return Resultado("resultado.navegable", VERDE, "pantalla de resultado encendida")


# ---------------------------------------------------------------------------
# 5. APPLY — para que el boton exista
# ---------------------------------------------------------------------------

def apply_habilitado(ctx: Contexto) -> Resultado:
    """La MISMA declaracion que lee `v3_apply._habilitado`. Sin ella: APPLY_NOT_ENABLED."""
    permiso = ctx.env.get("S9K_ALLOW_REAL_INGEST")
    ws = ctx.env.get("S9K_WRITER_WORKSPACE")
    if permiso != "1":
        return Resultado("apply.habilitado", ROJO,
                         "S9K_ALLOW_REAL_INGEST no vale exactamente '1': la pantalla "
                         "NO ofrece el boton y el POST contesta APPLY_NOT_ENABLED")
    if not ws:
        return Resultado("apply.habilitado", ROJO, "S9K_WRITER_WORKSPACE sin declarar")
    if not _admite_escritura(ctx, ws):
        return Resultado("apply.habilitado", ROJO,
                         "S9K_WRITER_WORKSPACE no incluye el workspace del ensayo: el "
                         "boton no aparecera en la pantalla que se va a usar")
    return Resultado("apply.habilitado", VERDE,
                     "permiso de escritura declarado para el workspace del ensayo")


def _juegos_con_escritura(declarado) -> tuple:
    """M-6: la MISMA lectura que `viewer/app/services/v3_apply.juegos_con_escritura`.

    `S9K_WRITER_WORKSPACE` admite una lista de juegos separados por comas; cada
    elemento se compara con valor EXACTO. Un valor sin comas es un solo juego,
    como siempre. Se repite aqui (dos lineas) en vez de cargar `v3_apply`, que
    arrastra el motor entero: la prueba del preflight fija que las dos lecturas
    coinciden.
    """
    if not isinstance(declarado, str) or not declarado:
        return ()
    return tuple(j for j in declarado.split(",") if j)


def _admite_escritura(ctx: Contexto, declarado) -> bool:
    """¿Se puede escribir en el workspace del ensayo? Tambien con `*`.

    `*` = cualquier juego que la boveda reconozca, con la regla del producto
    (`boveda_juegos.carpeta_del_juego`). Sin boveda, o sin poder mirarla, no.
    """
    if declarado != "*":
        return ctx.workspace in _juegos_con_escritura(declarado)
    try:
        catalogo = _sources_catalog()
        raiz = catalogo.raiz_de_bovedas(dict(ctx.env))
        return raiz is not None and (
            catalogo.boveda_juegos.carpeta_del_juego(raiz, ctx.workspace) is not None)
    except Exception:  # noqa: BLE001 - no poder mirar no es estar habilitado
        return False


# ---------------------------------------------------------------------------
# 6. Neo4j — credencial minima, sin secretos por ninguna superficie
# ---------------------------------------------------------------------------

def credencial_por_fichero(ctx: Contexto) -> Resultado:
    for clave in SECRETOS_EN_ENTORNO:
        if ctx.env.get(clave):
            return Resultado("neo4j.credencial", ROJO,
                             f"{clave} esta en el entorno del proceso: el orden "
                             "correcto es gestor de secretos -> fichero 0600 -> "
                             "stdin -> variable efimera")
    crudo = ctx.env.get("S9K_NEO4J_PASSWORD_FILE")
    if not crudo:
        return Resultado("neo4j.credencial", ROJO,
                         "S9K_NEO4J_PASSWORD_FILE sin declarar: el worker no tendria "
                         "credencial y el apply debe fallar cerrado")
    ruta = Path(crudo)
    if not ruta.is_file():
        return Resultado("neo4j.credencial", ROJO, "el fichero de credencial no existe")
    if _bajo(ruta, REPO_ROOT):
        return Resultado("neo4j.credencial", ROJO,
                         "la credencial vive DENTRO del arbol del repositorio")
    # POLITICA SECRET de la AUTORIDAD (la misma que aplica el lector del motor y la que deja el
    # despliegue): propio usuario 0600, o root:<grupo de servicio> 0640. Solo metadatos.
    try:
        incumple = _service_state().inspect_secret_for_reading(ruta)
    except Exception as exc:  # noqa: BLE001 - sin autoridad no se da nada por bueno
        return Resultado("neo4j.credencial", PENDIENTE,
                         f"no se pudo cargar la politica SECRET de la autoridad: {type(exc).__name__}")
    if incumple:
        return Resultado("neo4j.credencial", ROJO,
                         "la credencial no cumple la politica SECRET: "
                         + "; ".join(v.detail for v in incumple))
    if ctx.env.get("S9K_NEO4J_USER", "") == "neo4j":
        return Resultado("neo4j.credencial", ROJO,
                         "S9K_NEO4J_USER=neo4j: el ensayo exige un usuario propio con "
                         "el minimo privilegio, no el administrador del servidor")
    if not ctx.env.get("S9K_NEO4J_USER"):
        return Resultado("neo4j.credencial", ROJO, "S9K_NEO4J_USER sin declarar")
    return Resultado("neo4j.credencial", VERDE,
                     "usuario propio y credencial en fichero que cumple la politica SECRET, fuera del repositorio "
                     "(valor NO leido)")


def neo4j_transporte(ctx: Contexto) -> Resultado:
    uri = ctx.env.get("S9K_NEO4J_URI")
    if not uri:
        return Resultado("neo4j.transporte", ROJO, "S9K_NEO4J_URI sin declarar")
    partes = urlsplit(uri)
    esquema = (partes.scheme or "").lower()
    host = (partes.hostname or "").lower()
    cifrado = esquema.endswith("+s") or esquema.endswith("+ssc")
    local = host in {"localhost", "127.0.0.1", "::1"}
    if not cifrado and not local:
        return Resultado("neo4j.transporte", ROJO,
                         f"esquema '{esquema}' sin cifrar contra un host remoto")
    if esquema.endswith("+ssc"):
        return Resultado("neo4j.transporte", ROJO,
                         "'+ssc' acepta certificados autofirmados sin verificar: es "
                         "una ruta de repuesto silenciosa")
    if cifrado:
        ca = ctx.env.get("S9K_NEO4J_CA_FILE")
        if not ca:
            return Resultado("neo4j.transporte", PENDIENTE,
                             "conexion cifrada sin CA declarada: no se puede observar "
                             "contra que se valida el certificado")
        if not Path(ca).is_file():
            return Resultado("neo4j.transporte", ROJO, "la CA declarada no existe")
        return Resultado("neo4j.transporte", VERDE, "cifrado con CA declarada y presente")
    return Resultado("neo4j.transporte", VERDE,
                     "conexion local sin salir de la maquina")


def worker_observa_el_grafo(ctx: Contexto) -> Resultado:
    """LA comprobacion nueva: el worker tiene que PODER OBSERVAR Neo4j real.

    El ensayo ya no puede validar solo volumenes compartidos. Lo que decide si
    el recorrido termina es si el worker, con SU credencial y SU contexto, ve el
    grafo. El camino de producto hasta el driver real lo esta construyendo el
    carril A; aqui se declara la dependencia y se deja la comprobacion, que
    hasta entonces sale PENDIENTE — que no autoriza nada.

    Cuando el carril A cierre, esto se observa asi (y no antes de tener su
    punto de entrada): con el entorno del ensayo, un sondeo de SOLO LECTURA que
    abra sesion contra el grafo, lea el workspace declarado y devuelva el
    recuento; una credencial ausente o sin permiso tiene que dar un fallo
    explicito, nunca cero nodos.
    """
    proveedor = (ctx.env.get("S9K_GRAPH_PROVIDER") or "").strip().lower()
    if proveedor != "neo4j":
        return Resultado("worker.observa_grafo", ROJO,
                         f"S9K_GRAPH_PROVIDER='{proveedor or 'ausente'}': el ensayo "
                         "exige el grafo real, un mock lo daria por bueno")
    presente, motivo = _camino_de_observacion_del_worker()
    if presente is None:
        return Resultado("worker.observa_grafo", PENDIENTE,
                         f"no se pudo mirar el camino de producto: {motivo}")
    if not presente:
        # REGRESION, y de la clase que este repositorio ya ha sufrido tres
        # veces: una capacidad completa y SIN LLAMADOR se lee desde el codigo
        # igual que una viva. Si el handler deja de construir el driver, el
        # ensayo mediria una ingesta que no mira el grafo y saldria bien.
        return Resultado("worker.observa_grafo", ROJO,
                         f"el camino de producto al driver de lectura NO esta: {motivo}")
    return Resultado(
        "worker.observa_grafo", PENDIENTE,
        f"camino de producto PRESENTE ({motivo}); falta la unica mitad que no se "
        "puede mirar sin el grafo vivo: que el worker, con SU credencial y SU "
        "contexto, abra sesion y lea el workspace. Se observa en el ensayo",
    )


# ---------------------------------------------------------------------------
# 7. Aislamiento por workspace / ambito / partida
# ---------------------------------------------------------------------------

def _head_del_arbol(raiz: Path = REPO_ROOT) -> Optional[str]:
    """El commit que ESTE arbol tiene desplegado, leido de `.git`.

    Sin `subprocess`: invocar `git` metería una herramienta externa en un guion
    que se apoya en no tener ninguna (y el test que lo garantiza se pondria
    rojo). Devuelve ``None`` cuando no se puede resolver: eso es PENDIENTE
    arriba, nunca un verde.
    """
    punto = raiz / ".git"
    try:
        if punto.is_file():
            # Arbol de trabajo enlazado (`git worktree`): apunta a su gitdir.
            crudo = punto.read_text(encoding="utf-8").strip()
            if not crudo.startswith("gitdir:"):
                return None
            gitdir = Path(crudo.split(":", 1)[1].strip())
        else:
            gitdir = punto
        cabeza = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if not cabeza.startswith("ref:"):
            return cabeza or None
        referencia = cabeza.split(":", 1)[1].strip()
        comun = gitdir
        enlace = gitdir / "commondir"
        if enlace.is_file():
            comun = (gitdir / enlace.read_text(encoding="utf-8").strip()).resolve()
        for candidato in (gitdir / referencia, comun / referencia):
            if candidato.is_file():
                return candidato.read_text(encoding="utf-8").strip() or None
        empaquetadas = comun / "packed-refs"
        if empaquetadas.is_file():
            for linea in empaquetadas.read_text(encoding="utf-8").splitlines():
                if linea.endswith(" " + referencia):
                    return linea.split(" ", 1)[0]
    except OSError:
        return None
    return None


#: El handler de la cola que el panel invoca. Es el UNICO sitio donde el camino
#: de producto abre el driver de lectura del grafo (Slice 2 · Corte 5).
HANDLER_DE_INGESTA = ("data-engine", "app", "jobs", "handlers", "ingest_v3.py")

#: La fabrica del driver, tal y como la nombra el motor. Si el handler deja de
#: llamarla, el worker ya no observa el grafo.
FABRICA_DEL_DRIVER = "build_driver_factory"


def _camino_de_observacion_del_worker(raiz: Path = REPO_ROOT):
    """¿Sigue existiendo el llamador que abre el driver de lectura?

    Se PARSEA el handler: se busca la funcion que construye el driver y, sobre
    todo, **que alguien la llame**. Una funcion que construye el driver y que
    nadie invoca es exactamente el patron que este repositorio ya ha sufrido
    tres veces --capacidad completa y sin llamador-- y desde el codigo se lee
    igual que una viva.

    Devuelve ``(True|False|None, motivo)``. ``None`` es "no se pudo mirar", que
    arriba es PENDIENTE y nunca verde.
    """
    fichero = raiz.joinpath(*HANDLER_DE_INGESTA)
    try:
        arbol = ast.parse(fichero.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        return None, f"{type(exc).__name__} al leer el handler"

    def nombre_llamado(nodo: ast.Call) -> Optional[str]:
        objetivo = nodo.func
        if isinstance(objetivo, ast.Attribute):
            return objetivo.attr
        if isinstance(objetivo, ast.Name):
            return objetivo.id
        return None

    constructoras = set()
    for definicion in ast.walk(arbol):
        if not isinstance(definicion, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for nodo in ast.walk(definicion):
            if isinstance(nodo, ast.Call) and nombre_llamado(nodo) == FABRICA_DEL_DRIVER:
                constructoras.add(definicion.name)
    if not constructoras:
        return False, f"nadie construye el driver ({FABRICA_DEL_DRIVER} sin uso)"

    for definicion in ast.walk(arbol):
        if not isinstance(definicion, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if definicion.name in constructoras:
            continue  # una constructora no se llama a si misma como llamador
        for nodo in ast.walk(definicion):
            if isinstance(nodo, ast.Call) and nombre_llamado(nodo) in constructoras:
                return True, f"{definicion.name}() llama a {nombre_llamado(nodo)}()"
    return False, ("el driver se construye pero NADIE lo llama: capacidad sin "
                   "llamador, que desde el codigo se lee como viva")


def arbol_declarado(ctx: Contexto) -> Resultado:
    """El ensayo corre sobre el arbol que dice, no sobre el que se supone.

    Se anade despues de un incidente REAL: un agente reanudado perdio su arbol
    de trabajo y siguio operando en otro que estaba 30 ficheros por detras de
    `main`, creyendo que era el suyo. "El proceso ejecuta el arbol que cree" es
    una propiedad OBSERVABLE, y hasta ahora nadie la miraba; un ensayo sobre el
    arbol equivocado da un veredicto sobre un producto que no es el que se va a
    desplegar, y no se distingue de uno bueno.
    """
    esperado = (ctx.env.get("S9K_ENSAYO_COMMIT") or "").strip().lower()
    if not esperado:
        return Resultado("arbol.declarado", PENDIENTE,
                         "S9K_ENSAYO_COMMIT sin declarar: no hay contra que "
                         "comparar el arbol desde el que se ejecuta")
    # LA MISMA PUERTA DEGENERADA QUE `S9K_STATE_ROOT=/`, y en el punto cuya
    # razon de ser es que el arbol no mienta: `S9K_ENSAYO_COMMIT='e'` casaba por
    # prefijo con cualquier arbol cuyo HEAD empiece por 'e' y salia VERDE sin
    # verificar nada. Se exige un prefijo que identifique de verdad.
    if len(esperado) < LONGITUD_MINIMA_DEL_COMMIT or any(
            c not in "0123456789abcdef" for c in esperado):
        return Resultado("arbol.declarado", ROJO,
                         "S9K_ENSAYO_COMMIT no es un commit: se exigen al menos "
                         f"{LONGITUD_MINIMA_DEL_COMMIT} digitos hexadecimales, y un "
                         "prefijo mas corto casaria con arboles que no son el declarado")
    obtenido = _head_del_arbol()
    if obtenido is None:
        return Resultado("arbol.declarado", PENDIENTE,
                         "no se pudo leer el HEAD de este arbol")
    if not obtenido.startswith(esperado):
        return Resultado("arbol.declarado", ROJO,
                         f"el arbol esta en {obtenido[:12]} y el ensayo declara "
                         f"{esperado[:12]}: se juzgaria otro producto")
    return Resultado("arbol.declarado", VERDE,
                     f"el arbol ejecuta el commit declarado ({obtenido[:12]})")


def _autoridad_workspace(raiz: Path = REPO_ROOT):
    _preparar_visor(raiz)
    return _cargar(
        "_s9k_autoridad_workspace",
        raiz / "viewer" / "app" / "authz" / "autoridad_workspace.py",
    )


def aislamiento_workspace(ctx: Contexto) -> Resultado:
    """Las CUATRO declaraciones del workspace, comparadas de una vez.

    CORTE F-2. Hasta este corte aqui se comparaban TRES:

        S9K_DEFAULT_WORKSPACE  (lo que pinta el visor)
        S9K_WRITER_WORKSPACE   (donde el writer puede escribir)
        el workspace del ENSAYO (`--workspace`)

    Faltaba la cuarta, que es precisamente la que decide donde acaba el
    conocimiento: **el workspace DECLARADO por el perfil de la boveda**. Esa
    declaracion viaja perfil -> ambito de la fuente -> paquete de propuestas ->
    `/v3/review` -> `v3_apply` -> writer -> Neo4j, y con los valores de fabrica
    NO coincide con la del entorno. `fuentes_pobladas` carga el mismo catalogo,
    pero solo para CONTAR fuentes: nunca lee el workspace declarado, asi que
    esta divergencia pasaba entera por el preflight.

    No se re-deriva aqui la lectura del perfil: se usa el resolvedor canonico
    del producto (`viewer/app/authz/autoridad_workspace.py`), inyectandole el
    catalogo que este guion ya sabe cargar por ruta. Derivarla otra vez seria
    crear la quinta declaracion.

    PENDIENTE, no VERDE, cuando no se pudo mirar el perfil: no poder mirar no
    es que coincida.
    """
    por_defecto = ctx.env.get("S9K_DEFAULT_WORKSPACE")
    escritor = ctx.env.get("S9K_WRITER_WORKSPACE")
    if not por_defecto:
        return Resultado("aislamiento.workspace", ROJO,
                         "S9K_DEFAULT_WORKSPACE sin declarar")
    # M-6: el writer puede estar habilitado para VARIOS juegos; lo que se exige
    # es que el del ensayo sea uno de ellos, con valor exacto.
    if por_defecto != ctx.workspace or not _admite_escritura(ctx, escritor):
        return Resultado(
            "aislamiento.workspace", ROJO,
            "el workspace del ensayo, el que pinta el visor y aquel en el que el "
            "writer puede escribir NO son el mismo: el ensayo podria leer en uno y "
            "escribir en otro sin que se note")

    try:
        autoridad = _autoridad_workspace()
        catalogo = _sources_catalog()
    except Exception as exc:  # noqa: BLE001
        return Resultado("aislamiento.workspace", PENDIENTE,
                         "las tres declaraciones de entorno coinciden, pero no se "
                         "pudo cargar el resolvedor del producto para mirar la "
                         f"CUARTA (la del perfil de boveda): {_causa(exc)}")
    try:
        declaradas = autoridad.declaraciones_de_perfil(dict(ctx.env), catalogo)
    except Exception as exc:  # noqa: BLE001
        return Resultado("aislamiento.workspace", PENDIENTE,
                         "no se pudo leer la declaracion del perfil de boveda: "
                         f"{type(exc).__name__}")

    if not declaradas:
        # AUSENCIA DECLARADA. No hay perfil legible, asi que el recorrido de
        # ingesta no arrancaria: sin workspace declarado el alta falla cerrado.
        return Resultado("aislamiento.workspace", ROJO,
                         "ningun perfil de boveda declara workspace: el alta de "
                         "fuente falla cerrada y el ensayo no puede ingerir nada")
    # M-1: varios perfiles con juegos DISTINTOS ya no son un fallo: son varios
    # juegos, aislados entre si. Lo que sigue siendo ROJO:
    #   - dos carpetas que declaran el MISMO juego (N-4): ese juego no se carga;
    #   - que el juego del ensayo no este entre los declarados.
    try:
        repetidos = autoridad.juegos_duplicados_de_perfil(dict(ctx.env), catalogo)
    except Exception as exc:  # noqa: BLE001
        return Resultado("aislamiento.workspace", PENDIENTE,
                         "no se pudo comprobar si dos carpetas declaran el mismo "
                         f"juego: {type(exc).__name__}")
    if ctx.workspace in repetidos:
        return Resultado(
            "aislamiento.workspace", ROJO,
            "dos o mas carpetas de la boveda declaran el MISMO juego que el "
            "ensayo: ninguna se carga hasta que quede una sola por juego")
    if ctx.workspace not in declaradas:
        return Resultado(
            "aislamiento.workspace", ROJO,
            "el perfil de la boveda declara un workspace DISTINTO del ensayo: el "
            "conocimiento se materializaria en el workspace del perfil, y el visor, "
            "el writer y el ensayo miran otro. Es la divergencia que no produce "
            "ningun error: pantalla vacia y operador tranquilo")

    if len(declaradas) > 1:
        return Resultado("aislamiento.workspace", VERDE,
                         f"la boveda declara {len(declaradas)} juegos DISTINTOS y "
                         "el del ensayo es uno de ellos; visor, writer y ensayo "
                         "hablan de ese juego (cuatro declaraciones, una sola)")
    return Resultado("aislamiento.workspace", VERDE,
                     "perfil de boveda, visor, writer y ensayo hablan del mismo "
                     "workspace (cuatro declaraciones, una sola)")


def autenticacion_activa(ctx: Contexto) -> Resultado:
    if (ctx.env.get("S9K_AUTH_ENABLED") or "").strip().lower() != "true":
        return Resultado("auth.activa", ROJO,
                         "S9K_AUTH_ENABLED != true: sin autoridad de revision el "
                         "ensayo no demuestra nada sobre permisos ni sobre quien decide")
    return Resultado("auth.activa", VERDE, "autenticacion declarada activa")


# ---------------------------------------------------------------------------

def _bajo(ruta: Path, raiz: Path) -> bool:
    try:
        ruta.resolve().relative_to(raiz.resolve())
        return True
    except (ValueError, OSError):
        return False


#: El orden es el del recorrido, no el de importancia: se lee como el ensayo.
COMPROBACIONES: tuple[tuple[str, Callable[[Contexto], Resultado]], ...] = (
    ("arbol.declarado", arbol_declarado),
    ("fuentes.pobladas", fuentes_pobladas),
    ("paneles.por_letra", paneles_por_letra),
    ("paneles.sin_nombres", paneles_sin_nombres),
    ("propuestas.declarada", propuestas_declarada),
    ("propuestas.utilizable", propuestas_utilizable),
    ("propuestas.derivacion_unica", propuestas_derivacion_unica),
    ("review_db.compartida", review_db_compartida),
    ("review_db.existente", review_db_existente),
    ("estado.persistente", estado_persistente_sobrevive),
    ("reinicio.no_reprocesa", reinicio_no_reprocesa),
    ("auth.activa", autenticacion_activa),
    ("apply.habilitado", apply_habilitado),
    ("neo4j.credencial", credencial_por_fichero),
    ("neo4j.transporte", neo4j_transporte),
    ("worker.observa_grafo", worker_observa_el_grafo),
    ("aislamiento.workspace", aislamiento_workspace),
    ("resultado.navegable", resultado_navegable),
)


#: B2 (USABLE-V1) · H-04/H-18, LADO DEPLOY. El subconjunto que `deploy.sh`
#: exige en su paso 6: que el estado de revision V3 (propuestas y
#: review.sqlite3) este DECLARADO, fuera de la release, bajo el state root, y
#: que visor y motor lo resuelvan IGUAL. Se DERIVA de `COMPROBACIONES` por
#: nombre (no es una segunda lista de comprobaciones): las funciones son las
#: mismas que corre el ensayo RC completo.
GRUPO_DESPLIEGUE = frozenset({
    "propuestas.declarada",
    "propuestas.utilizable",
    "propuestas.derivacion_unica",
    "review_db.compartida",
    "review_db.existente",
    "estado.persistente",
})

GRUPOS: dict = {
    "ensayo": None,  # None = la tupla COMPLETA vigente (ver `ejecutar`)
    "despliegue": tuple(c for c in COMPROBACIONES if c[0] in GRUPO_DESPLIEGUE),
}


def entorno_desde_env_file(ruta: Path) -> dict:
    """Las variables de un EnvironmentFile, con la semantica del despliegue.

    No hay lector propio: cada valor lo resuelve
    `preflight_https.valor_de_env_file`, que a su vez esta cruzado contra
    `validate_deploy.sh::_env_value`. Aqui solo se enumeran las claves.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from preflight_https import valor_de_env_file  # noqa: PLC0415

    claves = []
    try:
        texto = ruta.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    for linea in texto.splitlines():
        desnuda = linea.strip()
        if not desnuda or desnuda.startswith("#") or "=" not in linea:
            continue
        clave = linea.partition("=")[0].strip()
        if clave and clave not in claves:
            claves.append(clave)
    entorno = {}
    for clave in claves:
        valor = valor_de_env_file(ruta, clave)
        # `S9K_V3_REVIEW_DATABASE_PATH=` (vacia) es una DECLARACION invalida, no
        # una ausencia (C1): se conserva para que se juzgue por lo que es.
        if valor or clave == "S9K_V3_REVIEW_DATABASE_PATH":
            entorno[clave] = valor
    return entorno


def ejecutar(ctx: Contexto, comprobaciones=None) -> list[Resultado]:
    """Todas las comprobaciones. Una que revienta es ROJO, no una que falta."""
    if comprobaciones is None:
        comprobaciones = COMPROBACIONES
    salida: list[Resultado] = []
    for nombre, funcion in comprobaciones:
        try:
            salida.append(funcion(ctx))
        except Exception as exc:  # noqa: BLE001 - jamas se traga en silencio
            salida.append(Resultado(nombre, ROJO,
                                    f"la comprobacion reviento: {type(exc).__name__}"))
    return salida


def codigo_de_salida(resultados: list[Resultado]) -> int:
    if any(r.estado == ROJO for r in resultados):
        return 2
    if any(r.estado == PENDIENTE for r in resultados):
        return 1
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Lista de comprobacion previa al ensayo RC (solo lectura).")
    parser.add_argument("--workspace", default=None,
                        help="workspace del ensayo (NO es un secreto); "
                             "obligatorio con --grupo ensayo")
    parser.add_argument("--grupo", choices=sorted(GRUPOS), default="ensayo",
                        help="despliegue: solo el estado de revision V3 (lo "
                             "que deploy.sh exige en su paso 6)")
    parser.add_argument("--env-file",
                        help="leer las variables de este EnvironmentFile en "
                             "vez del entorno del proceso")
    parser.add_argument("--modo", choices=["upgrade", "fresh"], default="upgrade",
                        help="upgrade (defecto, estricto): el almacen de "
                             "revision tiene que EXISTIR; fresh: aun puede no "
                             "existir (lo crea el despliegue)")
    parser.add_argument("--usuario-servicio",
                        help="evalua los permisos del almacen para este "
                             "usuario (nombre o uid)")
    parser.add_argument("--grupo-servicio")
    parser.add_argument("--state-root",
                        help="state root del despliegue (S9K_STATE_ROOT); "
                             "lo conoce deploy.sh, no el visor")
    args = parser.parse_args(argv)
    if args.grupo == "ensayo" and not args.workspace:
        parser.error("--workspace es obligatorio con --grupo ensayo")

    entorno = (entorno_desde_env_file(Path(args.env_file))
               if args.env_file else dict(os.environ))
    if args.state_root:
        entorno["S9K_STATE_ROOT"] = args.state_root
    workspace = args.workspace or ""

    prueba = canario(Contexto(env=entorno, workspace=workspace))
    if prueba.estado != ROJO:
        print("INSTRUMENTAL INVALIDO: el canario no dio rojo. No se juzga nada.",
              file=sys.stderr)
        return 3
    print(f"canario           {prueba.detalle}")

    ctx = Contexto(env=entorno, workspace=workspace, modo=args.modo,
                   usuario_servicio=args.usuario_servicio,
                   grupo_servicio=args.grupo_servicio)
    resultados = ejecutar(ctx, GRUPOS[args.grupo])
    ancho = max(len(r.id) for r in resultados)
    for r in resultados:
        print(f"{r.estado:<9} {r.id:<{ancho}}  {r.detalle}")

    # EL RECUENTO LO DA LA MAQUINA. Se imprime porque lo que no se imprime se
    # cuenta a mano, y un recuento a mano ya salio mal dos veces seguidas en un
    # informe. Aqui no hay nada que contar: esta escrito.
    recuento = {estado: sum(1 for r in resultados if r.estado == estado)
                for estado in (ROJO, PENDIENTE, VERDE)}
    print("\nRECUENTO  " + " · ".join(f"{k} {v}" for k, v in recuento.items())
          + f" · TOTAL {len(resultados)}")

    codigo = codigo_de_salida(resultados)
    sujeto = "el despliegue" if args.grupo == "despliegue" else "el ensayo"
    veredicto = {0: "APTO para empezar el ensayo" if args.grupo == "ensayo"
                 else "APTO: el estado de revision V3 sobrevive al redespliegue",
                 1: "NO APTO (%s): hay comprobaciones que no pudieron mirar" % sujeto,
                 2: "NO APTO (%s): hay requisitos incumplidos" % sujeto}[codigo]
    print(f"\n{veredicto}")
    return codigo


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
