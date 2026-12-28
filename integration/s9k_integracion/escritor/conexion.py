"""Conexión de las órdenes de administración, solo por entorno: `S9K_NEO4J_URL` y, si hay autenticación,
`S9K_NEO4J_USUARIO` y `S9K_NEO4J_CLAVE_FICHERO` (ruta de un fichero que solo lee su dueño). Nada secreto
en la orden ni en sus mensajes.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path
from typing import Any, Callable

from ..errores import ConfiguracionInvalida
from .contexto import NoAplicable
from .escritor import EscritorCanonico


def _credenciales() -> tuple[str, str] | None:
    fichero = os.environ.get("S9K_NEO4J_CLAVE_FICHERO")
    if not fichero:
        return None
    ruta = Path(fichero)
    try:
        abierto, clave = ruta.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO), ruta.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise ConfiguracionInvalida("no se puede leer el fichero de S9K_NEO4J_CLAVE_FICHERO") from None
    if abierto:
        raise ConfiguracionInvalida("el fichero de la clave debe ser legible solo por su dueño (0600)")
    return os.environ.get("S9K_NEO4J_USUARIO", "neo4j"), clave


def argumentos_de_orden(prog: str, descripcion: str) -> argparse.ArgumentParser:
    """Lo común de una orden que simula por defecto."""
    ap = argparse.ArgumentParser(prog=prog, description=f"{descripcion} Simula por defecto.")
    ap.add_argument("--boveda", required=True)
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--simular", action="store_true", help="solo informa (por defecto)")
    modo.add_argument("--ejecutar", action="store_true", help="escribe; exige --huella, --autor y --motivo")
    ap.add_argument("--huella", help="huella que dio la simulación")
    ap.add_argument("--autor", default="")
    ap.add_argument("--motivo", default="")
    return ap


def leer_argumentos(ap: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    a = ap.parse_args(argv)
    if a.ejecutar and not (a.huella and a.autor.strip() and a.motivo.strip()):
        ap.error("--ejecutar exige --huella (de una simulación), --autor y --motivo")
    return a


def informar(orden: Callable[[], Any]) -> int:
    try:
        inf = orden()
    except NoAplicable as e:
        print(json.dumps({"error": e.codigo, "mensaje": e.mensaje_es, "objeto": e.objeto}, ensure_ascii=False))
        return 1
    print(json.dumps({**{k: v for k, v in inf.__dict__.items() if k != "manifiesto"}, "huella": inf.huella}, ensure_ascii=False))
    return 0


def crear_escritor(*, base: str | None = None) -> EscritorCanonico:
    """El escritor del producto. Quien lo crea lo cierra (`cerrar`). La conexión no es una opción: viene del entorno,
    para que ninguna configuración versionable o pasada por la orden lleve direcciones ni secretos."""
    url = os.environ.get("S9K_NEO4J_URL")
    if not url:
        raise ConfiguracionInvalida("el escritor (B06) no tiene conexión: falta S9K_NEO4J_URL")
    from neo4j import GraphDatabase
    from neo4j.exceptions import ConfigurationError

    from .neo4j_almacen import AlmacenNeo4j, PuertoNeo4j

    credenciales = _credenciales()
    try:
        driver = GraphDatabase.driver(url, auth=credenciales)
    except (ConfigurationError, ValueError):                                       # sin repetir la dirección: podría llevar algo privado
        raise ConfiguracionInvalida("S9K_NEO4J_URL no es una dirección válida para el controlador") from None
    return EscritorCanonico(AlmacenNeo4j(PuertoNeo4j(driver, base)))


def con_escritor(trabajo: Callable[[EscritorCanonico], int], *, base: str | None = None) -> int:
    try:
        escritor = crear_escritor(base=base)
    except ConfiguracionInvalida as e:
        raise SystemExit(str(e)) from None
    try:
        return trabajo(escritor)
    finally:
        escritor.cerrar()
