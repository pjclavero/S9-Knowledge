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
propia: los paneles de `chassis.slot_enabled` y `resultado.esta_encendida`; el
permiso de aplicar de `v3_apply.permiso_de_aplicar` (la misma lectura que
recibe el gate del writer); el proveedor de `providers.classify_provider_declaration`;
la biblioteca de `sources_catalog`; las rutas de estado de sus resolvedores.
Una segunda lectura podria decir aqui una cosa y hacer el producto otra.

SOLO LECTURA. Nada de lo que se llama aqui crea ni escribe nada.

NINGUN SECRETO
--------------
De la credencial del grafo se dice COMO se declara (por fichero, escrita en la
configuracion o sin declarar) y si el fichero se puede leer. Nunca el valor,
nunca su longitud y nunca la ruta del fichero: la pantalla es solo de
administracion, y aun asi no hace falta. Una direccion del grafo con usuario y
contrasena dentro (`bolt://usuario:clave@host`) se pinta sin ellos.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Optional

__all__ = ["configuracion_efectiva", "ROL_EN_PALABRAS"]

#: El rol, dicho como lo entiende quien opera.
ROL_EN_PALABRAS = {
    "admin": "administración",
    "reviewer": "revisión",
    "viewer": "lectura",
}

#: Ajuste que gobierna la pantalla de resultado (no es un hueco del chasis).
_AJUSTE_RESULTADO = "S9K_PANEL_RESULTADO_ENABLED"


def _fila(que: str, valor: str, *, ajuste: Optional[str] = None,
          nota: Optional[str] = None, estado: str = "info") -> dict:
    """Una fila de la pantalla. `estado`: `ok`, `aviso` o `info`."""
    return {"que": que, "valor": valor, "ajuste": ajuste, "nota": nota,
            "estado": estado}


def _seguro(funcion: Callable[[], Any]) -> tuple[Any, Optional[str]]:
    """Ejecuta un resolvedor. Si falla, se dice el TIPO del fallo, nada mas.

    El mensaje de una excepcion puede llevar rutas o valores: no se pinta.
    """
    try:
        return funcion(), None
    except Exception as exc:  # noqa: BLE001 - la pantalla no se cae por esto
        return None, type(exc).__name__


def _sin_credenciales(uri: str) -> str:
    """La direccion del grafo sin usuario ni contrasena incrustados.

    Con operaciones de texto y NO con `urllib.parse`: la interpretacion de URL
    tiene una autoridad unica en el visor (`public_endpoint.py`, H-05) y el
    gate de unicidad rechaza un segundo analizador. Aqui no se interpreta nada:
    solo se recorta lo que va antes de la ultima `@` de la parte de maquina y
    se quitan parametros y fragmento (tambien pueden llevar credenciales).
    """
    texto = (uri or "").strip()
    esquema, separador, resto = texto.partition("://")
    if not separador:
        esquema, resto = "", texto
    resto = resto.split("#", 1)[0].split("?", 1)[0]
    maquina, barra, ruta = resto.partition("/")
    maquina = maquina.rsplit("@", 1)[-1]
    limpia = f"{maquina}{barra}{ruta}"
    return f"{esquema}://{limpia}" if separador else limpia


# ---------------------------------------------------------------------------
# Biblioteca y montaje
# ---------------------------------------------------------------------------

def _biblioteca() -> list[dict]:
    from app import sources_catalog  # noqa: PLC0415
    from app.config import effective_env_value  # noqa: PLC0415

    filas: list[dict] = []
    raiz, error = _seguro(sources_catalog.raiz_de_bovedas)
    exigir, _ = _seguro(sources_catalog._exigir_montaje)
    if error:
        filas.append(_fila("Biblioteca de partidas", f"no se puede leer ({error})",
                           ajuste=sources_catalog.ENV_RAIZ_BOVEDAS, estado="aviso"))
    elif raiz is None:
        filas.append(_fila(
            "Biblioteca de partidas", "sin declarar",
            ajuste=sources_catalog.ENV_RAIZ_BOVEDAS,
            nota="Sin biblioteca, las fuentes salen del directorio de fuentes de abajo.",
        ))
    else:
        filas.append(_fila("Biblioteca de partidas", str(raiz),
                           ajuste=sources_catalog.ENV_RAIZ_BOVEDAS, estado="ok"))
        filas.append(_fila(
            "Exigir que la biblioteca esté montada",
            "sí" if exigir is not False else "no",
            ajuste=sources_catalog.ENV_EXIGIR_MONTAJE,
        ))
        from app import vault_mount  # noqa: PLC0415

        montaje, error_montaje = _seguro(
            lambda: vault_mount.inspeccionar(raiz, exigir_montaje=exigir is not False))
        if error_montaje:
            filas.append(_fila("Estado del montaje", f"no se puede comprobar ({error_montaje})",
                               estado="aviso"))
        else:
            filas.append(_fila(
                "Estado del montaje",
                "disponible" if montaje.utilizable else "no disponible",
                nota=montaje.detalle,
                estado="ok" if montaje.utilizable else "aviso",
            ))

    fuentes = effective_env_value(sources_catalog.ENV_DIRECTORIO_DE_FUENTES)
    if fuentes and fuentes.strip():
        filas.append(_fila("Directorio de fuentes", fuentes.strip(),
                           ajuste=sources_catalog.ENV_DIRECTORIO_DE_FUENTES))
    else:
        filas.append(_fila(
            "Directorio de fuentes", "sin declarar",
            ajuste=sources_catalog.ENV_DIRECTORIO_DE_FUENTES,
            nota=("Si tampoco hay biblioteca, solo se ofrece el material de ejemplo "
                  "del producto, que no es una biblioteca real."),
            estado="info" if raiz is not None else "aviso",
        ))
    return filas


# ---------------------------------------------------------------------------
# Proveedor de grafo
# ---------------------------------------------------------------------------

_PROVEEDOR_EN_PALABRAS = {
    "neo4j": ("base de conocimiento real (Neo4j)", "ok"),
    "mock": ("demostración con datos de muestra", "aviso"),
    "not_configured": ("sin configurar: las pantallas lo dicen en vez de mostrar datos", "aviso"),
}


def _grafo() -> list[dict]:
    from app.config import get_settings  # noqa: PLC0415
    from app.providers import classify_provider_declaration  # noqa: PLC0415

    filas: list[dict] = []
    clase, error = _seguro(classify_provider_declaration)
    if error:
        filas.append(_fila("Proveedor del grafo", f"no se puede leer ({error})",
                           ajuste="S9K_GRAPH_PROVIDER", estado="aviso"))
    else:
        texto, estado = _PROVEEDOR_EN_PALABRAS.get(
            clase, _PROVEEDOR_EN_PALABRAS["not_configured"])
        filas.append(_fila("Proveedor del grafo", texto,
                           ajuste="S9K_GRAPH_PROVIDER", estado=estado))

    ajustes, error = _seguro(get_settings)
    if error or ajustes is None:
        filas.append(_fila("Conexión al grafo", f"no se puede leer ({error})",
                           estado="aviso"))
        return filas
    filas.append(_fila("Dirección del grafo", _sin_credenciales(ajustes.S9K_NEO4J_URI),
                       ajuste="S9K_NEO4J_URI"))
    filas.append(_fila("Usuario del grafo", ajustes.S9K_NEO4J_USER,
                       ajuste="S9K_NEO4J_USER"))
    filas.append(_credencial(ajustes))
    return filas


def _credencial(ajustes) -> dict:
    """COMO se declara la contrasena del grafo. Nunca el valor ni la ruta."""
    fichero = (ajustes.S9K_NEO4J_PASSWORD_FILE or "").strip()
    if fichero:
        legible = os.path.isfile(fichero) and os.access(fichero, os.R_OK)
        return _fila(
            "Contraseña del grafo",
            "se lee de un fichero" + ("" if legible else " que no existe o no se puede leer"),
            ajuste="S9K_NEO4J_PASSWORD_FILE",
            estado="ok" if legible else "aviso",
        )
    if ajustes.S9K_NEO4J_PASSWORD:
        return _fila(
            "Contraseña del grafo", "escrita directamente en la configuración",
            ajuste="S9K_NEO4J_PASSWORD",
            nota="Es preferible un fichero protegido: la contraseña no queda en la configuración.",
            estado="aviso",
        )
    return _fila("Contraseña del grafo", "sin declarar",
                 ajuste="S9K_NEO4J_PASSWORD_FILE")


# ---------------------------------------------------------------------------
# Paneles
# ---------------------------------------------------------------------------

def _paneles() -> list[dict]:
    from app import chassis  # noqa: PLC0415
    from app.routers import resultado  # noqa: PLC0415

    filas: list[dict] = []
    for slot in sorted(chassis.FEATURE_SLOTS, key=lambda s: s.nav_order):
        encendido, error = _seguro(lambda s=slot: chassis.slot_enabled(s))
        nombre = slot.nav_label.split("·", 1)[-1].strip()
        filas.append(_fila(
            nombre,
            "encendido" if encendido else ("no se puede leer" if error else "apagado"),
            ajuste=chassis.slot_flag_env(slot),
            nota=f"Lo usa el rol {ROL_EN_PALABRAS.get(slot.role, slot.role)} o superior.",
            estado="ok" if encendido else "aviso",
        ))
    encendida, error = _seguro(resultado.esta_encendida)
    filas.append(_fila(
        "Resultado y procedencia",
        "encendido" if encendida else ("no se puede leer" if error else "apagado"),
        ajuste=_AJUSTE_RESULTADO,
        nota="Lo usa el rol revisión o superior.",
        estado="ok" if encendida else "aviso",
    ))
    return filas


# ---------------------------------------------------------------------------
# Añadir al conocimiento
# ---------------------------------------------------------------------------

def _aplicar() -> dict:
    from app.services import v3_apply  # noqa: PLC0415

    permiso, error = _seguro(v3_apply.permiso_de_aplicar)
    declarado, _ = _seguro(v3_apply.declaracion_de_escritura)
    declarado = declarado or {}
    permitido = declarado.get(v3_apply.ENV_ALLOW_REAL_INGEST)
    juego = declarado.get(v3_apply.ENV_WRITER_WORKSPACE)
    filas = [
        _fila("Permiso para escribir en el grafo",
              permitido if permitido not in (None, "") else "sin declarar",
              ajuste=v3_apply.ENV_ALLOW_REAL_INGEST,
              nota="Solo el valor 1 lo activa.",
              estado="ok" if permitido == "1" else "aviso"),
        _fila("Juego en el que se puede escribir",
              juego if juego else "sin declarar",
              ajuste=v3_apply.ENV_WRITER_WORKSPACE,
              estado="ok" if juego else "aviso"),
    ]
    return {"permiso": None if (error or permiso is None) else permiso.para_pantalla(),
            "error": error, "filas": filas}


# ---------------------------------------------------------------------------
# Rutas de estado
# ---------------------------------------------------------------------------

def _rutas_de_estado() -> list[dict]:
    from app import jobs_client, service_identity  # noqa: PLC0415
    from app.auth.config import get_auth_settings  # noqa: PLC0415
    from app.config import effective_env_value  # noqa: PLC0415
    from app.services import v3_review  # noqa: PLC0415

    def raiz():
        estado = service_identity.service_state()
        declarado = effective_env_value(estado.STATE_ROOT_ENV)
        return estado.effective_state_root(
            {estado.STATE_ROOT_ENV: declarado} if declarado else {})

    def copias():
        valor = effective_env_value("S9K_BACKUP_ROOT") or effective_env_value("S9K_BACKUP_DIR")
        return valor.strip() if valor and valor.strip() else None

    # LOS NOMBRES DE LOS AJUSTES DE REVISION Y DE ESTADO SE TOMAN DE SU
    # AUTORIDAD (`knowledge_v3.review_paths`, `service_state`), no se escriben
    # aqui: un literal `S9K_V3_REVIEW_*` en otro modulo es, para el censo del
    # producto, una segunda derivacion de la ruta (C1 / Corte 3).
    rutas, _ = _seguro(v3_review._engine_review_paths)
    estado, _ = _seguro(service_identity.service_state)

    def nombre(modulo, atributo):
        return getattr(modulo, atributo, None) if modulo is not None else None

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
        ("Copias de seguridad", "S9K_BACKUP_DIR", copias),
    )
    filas: list[dict] = []
    for que, ajuste, funcion in resolvedores:
        valor, error = _seguro(funcion)
        if error:
            filas.append(_fila(que, f"no se puede resolver ({error})", ajuste=ajuste,
                               estado="aviso"))
        elif not valor:
            filas.append(_fila(que, "sin declarar", ajuste=ajuste, estado="aviso"))
        else:
            filas.append(_fila(que, str(valor), ajuste=ajuste))
    return filas


def configuracion_efectiva() -> dict:
    """Todo lo que la pantalla pinta. Cada bloque se resuelve por separado:
    uno que falla no se lleva por delante a los demas."""
    def bloque(funcion, nombre):
        valor, error = _seguro(funcion)
        if error:
            return [_fila(nombre, f"no se puede leer ({error})", estado="aviso")]
        return valor

    aplicar, error = _seguro(_aplicar)
    return {
        "biblioteca": bloque(_biblioteca, "Biblioteca"),
        "grafo": bloque(_grafo, "Grafo"),
        "paneles": bloque(_paneles, "Paneles"),
        "aplicar": aplicar if not error else {"permiso": None, "error": error, "filas": []},
        "estado": bloque(_rutas_de_estado, "Rutas de estado"),
    }
