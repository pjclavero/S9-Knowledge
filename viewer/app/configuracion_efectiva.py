# -*- coding: utf-8 -*-
"""La CONFIGURACION EFECTIVA del servicio, para leerla desde la web (P1 · A16).

POR QUE EXISTE
--------------
Para saber como estaba configurada una instalacion habia que entrar por consola
y leer `/etc/s9-knowledge/viewer.env`, el `.env` del visor y el entorno del
proceso, y deducir cual de los tres mandaba. Esta pantalla lo dice desde el
producto, en lenguaje de producto, para quien administra.

DE DONDE SALE CADA VALOR
------------------------
De la MISMA funcion que usa el producto para decidir, nunca de una lectura
propia:

* paneles: `chassis.slot_enabled` y `resultado.esta_encendida`;
* permiso de aplicar: `v3_apply.permiso_de_aplicar` y
  `v3_apply.declaracion_de_escritura` (lo mismo que recibe el gate del writer);
* proveedor: `providers.estado_del_proveedor_vivo`; direccion mostrable:
  `public_endpoint.direccion_mostrable` (autoridad unica de URL);
* contrasena del grafo: `Settings.origen_de_la_contrasena`, la regla que usa
  `Settings.neo4j_password`;
* biblioteca: `sources_catalog` (`raiz_de_bovedas`, `_exigir_montaje`,
  `directorio_de_fuentes`, `ubicacion_declarada`) y `vault_mount.inspeccionar`;
* rutas de estado: sus resolvedores (`v3_review`, `jobs_client`,
  `AuthSettings`, `service_state`); copias: `health.runner.raiz_de_copias`.

Un valor que solo tiene espacios se ensena como tal: lo que se pinta es lo que
el producto usa, no una version limpiada que el producto no ve.

SOLO LECTURA. Nada de lo que se llama aqui crea ni escribe nada.

NINGUN SECRETO
--------------
De la credencial del grafo se dice DE DONDE sale (fichero, escrita en la
configuracion, ninguna). Nunca el valor, nunca su longitud y nunca la ruta del
fichero. Una direccion del grafo con usuario y contrasena dentro se pinta sin
ellos. Un fallo de lectura se dice en lenguaje de producto; el detalle tecnico
(tipo y mensaje de la excepcion) va al registro del servidor, no a la pantalla.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable, Optional

__all__ = ["configuracion_efectiva", "ROL_EN_PALABRAS", "NOMBRE_DE_PANEL",
           "NO_SE_PUEDE_LEER"]

log = logging.getLogger("panel.configuracion")

#: El rol, dicho como lo entiende quien opera.
ROL_EN_PALABRAS = {
    "admin": "administración",
    "reviewer": "revisión",
    "viewer": "lectura",
}

#: El nombre de cada hueco del chasis en lenguaje de producto. La etiqueta del
#: menú (`FeatureSlot.nav_label`) es parte del contrato del chasis y no se toca
#: desde aquí; esta pantalla habla al administrador en su idioma.
NOMBRE_DE_PANEL = {
    "B": "Operaciones",
    "C": "Revisión",
    "F": "Fuentes",
    "G": "Entidades",
}

#: Lo que se pinta cuando un dato no se ha podido leer.
NO_SE_PUEDE_LEER = ("no se ha podido leer; el detalle está en el registro "
                    "del servicio")


def _fila(que: str, valor: str, *, ajuste: Optional[str] = None,
          nota: Optional[str] = None, estado: str = "info") -> dict:
    """Una fila de la pantalla. `estado`: `ok`, `aviso` o `info`."""
    return {"que": que, "valor": valor, "ajuste": ajuste, "nota": nota,
            "estado": estado}


def _seguro(funcion: Callable[[], Any], que: str = "") -> tuple[Any, bool]:
    """Ejecuta un resolvedor. `(valor, fallo)`.

    Si falla, el detalle (tipo, mensaje y traza) va al REGISTRO del servidor y
    a la pantalla solo llega que fallo: el mensaje de una excepcion puede
    llevar rutas o valores, y el nombre de la clase no le dice nada a quien
    opera.
    """
    try:
        return funcion(), False
    except Exception:  # noqa: BLE001 - la pantalla no se cae por esto
        log.exception("configuracion efectiva: no se pudo leer %s", que or funcion)
        return None, True


def _texto(valor: Any) -> str:
    """El valor tal cual lo usa el producto.

    `None` o la cadena VACIA se dicen «sin declarar»: es lo que hacen con ella
    las funciones que deciden (los resolvedores de rutas caen a su defecto, y
    `raiz_de_bovedas`/`directorio_de_fuentes` la tratan como ausente). Un
    valor de solo espacios NO es vacio para el producto, y se dice tal cual.
    """
    if valor is None:
        return "sin declarar"
    texto = str(valor)
    if texto == "":
        return "sin declarar"
    return texto if texto.strip() else f"«{texto}» (solo espacios)"


def _sin_credenciales(uri: str) -> str:
    """La direccion del grafo, mostrable: la decide `public_endpoint`.

    La interpretacion de URL tiene una UNICA autoridad en el visor
    (`app.public_endpoint`, gate de unicidad H-05b). Aqui no se analiza nada:
    se le pide la forma mostrable (`esquema://maquina[:puerto]`, sin
    credenciales, ruta ni parametros, y fallo cerrado ante lo que no entienda).
    """
    from app.public_endpoint import direccion_mostrable  # noqa: PLC0415

    return direccion_mostrable(uri)


# ---------------------------------------------------------------------------
# Biblioteca y montaje
# ---------------------------------------------------------------------------

def _biblioteca() -> list[dict]:
    from app import sources_catalog  # noqa: PLC0415

    filas: list[dict] = []
    raiz, fallo = _seguro(sources_catalog.raiz_de_bovedas, "la biblioteca")
    exigir, _ = _seguro(sources_catalog._exigir_montaje, "la exigencia de montaje")
    if fallo:
        filas.append(_fila("Biblioteca de partidas", NO_SE_PUEDE_LEER,
                           ajuste=sources_catalog.ENV_RAIZ_BOVEDAS, estado="aviso"))
    elif raiz is None:
        filas.append(_fila(
            "Biblioteca de partidas", "sin declarar",
            ajuste=sources_catalog.ENV_RAIZ_BOVEDAS,
            nota="Sin biblioteca, las fuentes salen del directorio de fuentes de abajo.",
        ))
    else:
        filas.append(_fila("Biblioteca de partidas", _texto(raiz),
                           ajuste=sources_catalog.ENV_RAIZ_BOVEDAS,
                           estado="ok" if str(raiz).strip() else "aviso"))
        filas.append(_fila(
            "Exigir que la biblioteca esté montada",
            "sí" if exigir is not False else "no",
            ajuste=sources_catalog.ENV_EXIGIR_MONTAJE,
        ))
        from app import vault_mount  # noqa: PLC0415

        montaje, fallo_montaje = _seguro(
            lambda: vault_mount.inspeccionar(raiz, exigir_montaje=exigir is not False),
            "el montaje de la biblioteca")
        if fallo_montaje:
            filas.append(_fila("Estado del montaje", NO_SE_PUEDE_LEER, estado="aviso"))
        else:
            filas.append(_fila(
                "Estado del montaje",
                "disponible" if montaje.utilizable else "no disponible",
                nota=montaje.detalle,
                estado="ok" if montaje.utilizable else "aviso",
            ))

    fuentes, fallo = _seguro(sources_catalog.directorio_de_fuentes, "el directorio de fuentes")
    ejemplo, _ = _seguro(lambda: sources_catalog.directorio_de_fuentes({}), "el ejemplo")
    declarada, _ = _seguro(sources_catalog.ubicacion_declarada, "la ubicacion declarada")
    if fallo:
        filas.append(_fila("Directorio de fuentes", NO_SE_PUEDE_LEER,
                           ajuste=sources_catalog.ENV_DIRECTORIO_DE_FUENTES, estado="aviso"))
    elif fuentes == ejemplo:
        filas.append(_fila(
            "Directorio de fuentes", "sin declarar",
            ajuste=sources_catalog.ENV_DIRECTORIO_DE_FUENTES,
            nota=("Si tampoco hay biblioteca, solo se ofrece el material de ejemplo "
                  "del producto, que no es una biblioteca real."),
            estado="info" if declarada else "aviso",
        ))
    else:
        filas.append(_fila("Directorio de fuentes", _texto(fuentes),
                           ajuste=sources_catalog.ENV_DIRECTORIO_DE_FUENTES,
                           estado="info" if str(fuentes).strip() else "aviso"))
    return filas


# ---------------------------------------------------------------------------
# Proveedor de grafo
# ---------------------------------------------------------------------------

_PROVEEDOR_EN_PALABRAS = {
    "neo4j": ("base de conocimiento real (Neo4j)", "ok"),
    "mock": ("demostración con datos de muestra", "aviso"),
    "not_configured": ("sin configurar: las pantallas lo dicen en vez de mostrar datos", "aviso"),
    "declared_unavailable": ("declarado, pero este servicio no lo puede usar (revisa la "
                             "instalación)", "aviso"),
}

#: De dónde sale la contraseña del grafo (`Settings.origen_de_la_contrasena`),
#: dicho en palabras. Nunca el valor, su longitud ni la ruta del fichero.
_CONTRASENA_EN_PALABRAS = {
    "fichero": ("se lee del fichero declarado", "S9K_NEO4J_PASSWORD_FILE", None, "ok"),
    "fichero_ausente_usa_directa": (
        "el fichero declarado no existe; se está usando la contraseña escrita "
        "en la configuración", "S9K_NEO4J_PASSWORD_FILE",
        "Crea el fichero o quita la declaración: así se sabe cuál se usa.", "aviso"),
    "fichero_ausente": (
        "el fichero declarado no existe y no hay otra contraseña: el servicio "
        "intentará conectar al grafo con una contraseña vacía, y el grafo la "
        "rechazará si exige contraseña", "S9K_NEO4J_PASSWORD_FILE", None, "aviso"),
    "directa": (
        "escrita directamente en la configuración", "S9K_NEO4J_PASSWORD",
        "Es preferible un fichero protegido: la contraseña no queda en la configuración.",
        "aviso"),
    "ninguna": ("sin declarar", "S9K_NEO4J_PASSWORD_FILE", None, "info"),
}


def _grafo() -> list[dict]:
    from app.config import get_settings  # noqa: PLC0415
    from app.providers import estado_del_proveedor_vivo  # noqa: PLC0415

    filas: list[dict] = []
    # El proveedor que ESTA atendiendo las lecturas de este proceso, no la
    # declaracion releida: el proveedor se construye al arrancar.
    clase, fallo = _seguro(estado_del_proveedor_vivo, "el proveedor del grafo")
    if fallo:
        filas.append(_fila("Proveedor del grafo", NO_SE_PUEDE_LEER,
                           ajuste="S9K_GRAPH_PROVIDER", estado="aviso"))
    else:
        texto, estado = _PROVEEDOR_EN_PALABRAS.get(
            clase, _PROVEEDOR_EN_PALABRAS["not_configured"])
        filas.append(_fila("Proveedor del grafo", texto,
                           ajuste="S9K_GRAPH_PROVIDER", estado=estado))

    ajustes, fallo = _seguro(get_settings, "los ajustes del grafo")
    if fallo or ajustes is None:
        filas.append(_fila("Conexión al grafo", NO_SE_PUEDE_LEER, estado="aviso"))
        return filas
    filas.append(_fila("Dirección del grafo", _sin_credenciales(ajustes.S9K_NEO4J_URI),
                       ajuste="S9K_NEO4J_URI"))
    filas.append(_fila("Usuario del grafo", _texto(ajustes.S9K_NEO4J_USER),
                       ajuste="S9K_NEO4J_USER"))
    origen, fallo = _seguro(lambda: ajustes.origen_de_la_contrasena,
                            "el origen de la contraseña")
    if fallo or origen not in _CONTRASENA_EN_PALABRAS:
        filas.append(_fila("Contraseña del grafo", NO_SE_PUEDE_LEER, estado="aviso"))
    else:
        valor, ajuste, nota, estado = _CONTRASENA_EN_PALABRAS[origen]
        filas.append(_fila("Contraseña del grafo", valor, ajuste=ajuste, nota=nota,
                           estado=estado))
    return filas


# ---------------------------------------------------------------------------
# Paneles
# ---------------------------------------------------------------------------

def _paneles() -> list[dict]:
    from app import chassis  # noqa: PLC0415
    from app.routers import resultado  # noqa: PLC0415

    filas: list[dict] = []
    for slot in sorted(chassis.FEATURE_SLOTS, key=lambda s: s.nav_order):
        encendido, fallo = _seguro(lambda s=slot: chassis.slot_enabled(s),
                                   f"el panel {slot.key}")
        filas.append(_fila(
            NOMBRE_DE_PANEL.get(slot.key, slot.title),
            NO_SE_PUEDE_LEER if fallo else ("encendido" if encendido else "apagado"),
            ajuste=chassis.slot_flag_env(slot),
            nota=f"Lo usa el rol {ROL_EN_PALABRAS.get(slot.role, slot.role)} o superior.",
            estado="ok" if encendido else "aviso",
        ))
    encendida, fallo = _seguro(resultado.esta_encendida, "la pantalla de resultado")
    filas.append(_fila(
        "Resultado y procedencia",
        NO_SE_PUEDE_LEER if fallo else ("encendido" if encendida else "apagado"),
        # El nombre lo da su módulo: dos literales de la misma variable acaban
        # divergiendo.
        ajuste=resultado.FLAG_ENV,
        nota="Lo usa el rol revisión o superior.",
        estado="ok" if encendida else "aviso",
    ))
    return filas


# ---------------------------------------------------------------------------
# Añadir al conocimiento
# ---------------------------------------------------------------------------

def _aplicar() -> dict:
    from app.services import v3_apply  # noqa: PLC0415

    permiso, fallo = _seguro(v3_apply.permiso_de_aplicar, "el permiso de aplicar")
    declarado, _ = _seguro(v3_apply.declaracion_de_escritura, "la declaracion de escritura")
    declarado = declarado or {}
    permitido = declarado.get(v3_apply.ENV_ALLOW_REAL_INGEST)
    juego = declarado.get(v3_apply.ENV_WRITER_WORKSPACE)
    filas = [
        _fila("Permiso para escribir en el grafo",
              _texto(permitido) if permitido not in (None, "") else "sin declarar",
              ajuste=v3_apply.ENV_ALLOW_REAL_INGEST,
              nota="Solo el valor 1 lo activa, y el nombre tiene que ir en mayúsculas.",
              estado="ok" if permitido == "1" else "aviso"),
        _fila("Juegos en los que se puede escribir",
              _texto(", ".join(v3_apply.juegos_con_escritura(juego)))
              if v3_apply.juegos_con_escritura(juego) else "sin declarar",
              ajuste=v3_apply.ENV_WRITER_WORKSPACE,
              nota=("El nombre tiene que ir en mayúsculas. Admite uno o varios "
                    "identificadores de juego separados por comas, sin espacios."),
              estado=("ok" if any(j.strip() for j in v3_apply.juegos_con_escritura(juego))
                      else "aviso")),
    ]
    return {"permiso": None if (fallo or permiso is None) else permiso.para_pantalla(),
            "fallo": fallo, "filas": filas}


# ---------------------------------------------------------------------------
# Rutas de estado
# ---------------------------------------------------------------------------

def _rutas_de_estado() -> list[dict]:
    from app import jobs_client, service_identity  # noqa: PLC0415
    from app.auth.config import get_auth_settings  # noqa: PLC0415
    from app.health import runner  # noqa: PLC0415
    from app.services import v3_review  # noqa: PLC0415

    # LOS NOMBRES DE LOS AJUSTES DE REVISION Y DE ESTADO SE TOMAN DE SU
    # AUTORIDAD (`knowledge_v3.review_paths`, `service_state`), no se escriben
    # aqui: un literal `S9K_V3_REVIEW_*` en otro modulo es, para el censo del
    # producto, una segunda derivacion de la ruta (C1 / Corte 3).
    rutas, _ = _seguro(v3_review._engine_review_paths, "el resolvedor de revision")
    estado, _ = _seguro(service_identity.service_state, "la autoridad de estado")

    def nombre(modulo, atributo):
        return getattr(modulo, atributo, None) if modulo is not None else None

    def raiz():
        # La MISMA llamada que hace el control de salud (`health/checks.py`).
        return service_identity.service_state().effective_state_root(os.environ)

    resolvedores = (
        ("Raíz del estado del servicio", nombre(estado, "STATE_ROOT_ENV"), raiz),
        ("Usuarios y sesiones", "S9K_AUTH_DB_PATH",
         lambda: get_auth_settings().S9K_AUTH_DB_PATH),
        ("Cola de trabajos", "S9K_JOBS_DB",
         lambda: jobs_client.jobs_db_status().get("db_path")),
        ("Decisiones de revisión", nombre(rutas, "REVIEW_DB_ENV"),
         v3_review.default_database_path),
        ("Propuestas pendientes de revisión", nombre(rutas, "PROPOSALS_DIR_ENV"),
         v3_review.default_proposals_dir),
        ("Registro de decisiones", nombre(rutas, "REVIEW_DECISIONS_ENV"),
         v3_review.default_decisions_path),
        ("Candidatos de glosario", nombre(estado, "GLOSSARY_DIR_ENV"),
         v3_review.default_glossary_root),
    )
    filas: list[dict] = []
    for que, ajuste, funcion in resolvedores:
        valor, fallo = _seguro(funcion, que)
        if fallo:
            filas.append(_fila(que, NO_SE_PUEDE_LEER, ajuste=ajuste, estado="aviso"))
        elif valor is None or str(valor) == "":
            filas.append(_fila(que, "sin declarar", ajuste=ajuste, estado="aviso"))
        else:
            filas.append(_fila(que, _texto(valor), ajuste=ajuste))

    # COPIAS: las usa el CONTROL DE SALUD con su propia regla
    # (`runner.raiz_de_copias`: entorno del proceso, `S9K_BACKUP_ROOT` antes que
    # el nombre antiguo `S9K_BACKUP_DIR`). Se dice el valor y la variable que
    # de verdad lo dio, y que no se lee del `.env` del visor.
    copias, fallo = _seguro(runner.raiz_de_copias, "las copias de seguridad")
    nota = ("La usa el control de salud, que la lee del entorno de su servicio "
            "(no del .env del visor).")
    primera = runner.VARIABLES_DE_COPIAS[0]
    if fallo:
        filas.append(_fila("Copias de seguridad", NO_SE_PUEDE_LEER, ajuste=primera,
                           nota=nota, estado="aviso"))
    else:
        valor, variable = copias
        if valor is None:
            filas.append(_fila("Copias de seguridad",
                               "sin declarar en el entorno de este servicio",
                               ajuste=primera, nota=nota, estado="aviso"))
        else:
            filas.append(_fila("Copias de seguridad", _texto(valor), ajuste=variable,
                               nota=nota))
    return filas


def configuracion_efectiva() -> dict:
    """Todo lo que la pantalla pinta. Cada bloque se resuelve por separado:
    uno que falla no se lleva por delante a los demas."""
    def bloque(funcion, nombre):
        valor, fallo = _seguro(funcion, nombre)
        if fallo:
            return [_fila(nombre, NO_SE_PUEDE_LEER, estado="aviso")]
        return valor

    aplicar, fallo = _seguro(_aplicar, "añadir al conocimiento")
    return {
        "biblioteca": bloque(_biblioteca, "Biblioteca"),
        "grafo": bloque(_grafo, "Grafo"),
        "paneles": bloque(_paneles, "Paneles"),
        "aplicar": aplicar if not fallo else {"permiso": None, "fallo": True, "filas": []},
        "estado": bloque(_rutas_de_estado, "Rutas de estado"),
    }
