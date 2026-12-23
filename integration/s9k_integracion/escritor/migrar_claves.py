"""Orden de administración: `python -m s9k_integracion.escritor.migrar_claves --boveda <id>`.

SIMULA por defecto. Para ejecutar: `--ejecutar --huella <la de la simulación> --autor … --motivo …`.
Sobre datos publicados requiere autorización expresa del propietario (AGENTS.md §4). Conexión: `conexion`.
"""
from __future__ import annotations

import argparse
import sys

from .conexion import argumentos_de_orden, con_escritor, informar, leer_argumentos
from .escritor import EscritorCanonico


def argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    return leer_argumentos(argumentos_de_orden("migrar_claves", "Migra las claves lógicas de una bóveda."), argv)


def ejecutar(escritor: EscritorCanonico, a: argparse.Namespace) -> int:
    return informar(lambda: escritor.migrar_claves(a.boveda, a.autor, a.motivo, simular=not a.ejecutar, huella_simulada=a.huella))


def main(argv: list[str] | None = None) -> int:
    a = argumentos(argv)
    return con_escritor(lambda e: ejecutar(e, a))


if __name__ == "__main__":
    sys.exit(main())
