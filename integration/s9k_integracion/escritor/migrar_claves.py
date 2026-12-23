"""Orden de administración: `python -m s9k_integracion.escritor.migrar_claves --boveda <id>`.

SIMULA por defecto. Para ejecutar: `--ejecutar --huella <la de la simulación> --autor … --motivo …`.
Sobre datos publicados requiere autorización expresa del propietario (AGENTS.md §4).

Conexión, solo por entorno: `S9K_NEO4J_URL` y, si hay autenticación, `S9K_NEO4J_USUARIO` y
`S9K_NEO4J_CLAVE_FICHERO` (ruta de un fichero que solo lee su dueño). Nada secreto en la orden.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path

from .contexto import NoAplicable
from .escritor import EscritorCanonico


def _credenciales() -> tuple[str, str] | None:
    fichero = os.environ.get("S9K_NEO4J_CLAVE_FICHERO")
    if not fichero:
        return None
    ruta = Path(fichero)
    if ruta.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SystemExit("el fichero de la clave debe ser legible solo por su dueño (0600)")
    return os.environ.get("S9K_NEO4J_USUARIO", "neo4j"), ruta.read_text(encoding="utf-8").strip()


def argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="migrar_claves", description="Migra las claves lógicas de una bóveda. Simula por defecto.")
    ap.add_argument("--boveda", required=True)
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--simular", action="store_true", help="solo informa (por defecto)")
    modo.add_argument("--ejecutar", action="store_true", help="escribe; exige --huella, --autor y --motivo")
    ap.add_argument("--huella", help="huella que dio la simulación")
    ap.add_argument("--autor", default="")
    ap.add_argument("--motivo", default="")
    a = ap.parse_args(argv)
    if a.ejecutar and not (a.huella and a.autor.strip() and a.motivo.strip()):
        ap.error("--ejecutar exige --huella (de una simulación), --autor y --motivo")
    return a


def ejecutar(escritor: EscritorCanonico, a: argparse.Namespace) -> int:
    try:
        inf = escritor.migrar_claves(a.boveda, a.autor, a.motivo, simular=not a.ejecutar, huella_simulada=a.huella)
    except NoAplicable as e:
        print(json.dumps({"error": e.codigo, "mensaje": e.mensaje_es}, ensure_ascii=False))
        return 1
    print(json.dumps({**{k: v for k, v in inf.__dict__.items() if k != "manifiesto"}, "huella": inf.huella}, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    a = argumentos(argv)
    url = os.environ.get("S9K_NEO4J_URL")
    if not url:
        raise SystemExit("falta S9K_NEO4J_URL")
    from neo4j import GraphDatabase

    from .neo4j_almacen import AlmacenNeo4j, PuertoNeo4j

    with GraphDatabase.driver(url, auth=_credenciales()) as driver:
        return ejecutar(EscritorCanonico(AlmacenNeo4j(PuertoNeo4j(driver))), a)


if __name__ == "__main__":
    sys.exit(main())
