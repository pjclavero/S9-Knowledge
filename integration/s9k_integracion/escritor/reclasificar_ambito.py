"""Orden de administración: `python -m s9k_integracion.escritor.reclasificar_ambito --boveda <id> --documento <id>
--destino <ámbito> --autor … --motivo … [--nivel <nivel>]`.

SIMULA por defecto. Para ejecutar: `--ejecutar --huella <la de la simulación>` con los mismos datos. `--nivel` solo
restringe lo que declaró la fuente; hace falta si no declaró ninguno (cuarentena). Conexión: `conexion`.
"""
from __future__ import annotations

import argparse
import sys

from s9k_contrato.comun import NivelVisibilidad

from .conexion import argumentos_de_orden, con_escritor, informar, leer_argumentos
from .escritor import EscritorCanonico


def argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argumentos_de_orden("reclasificar_ambito", "Pasa un documento publicado a otro ámbito.")
    ap.add_argument("--documento", required=True)
    ap.add_argument("--destino", required=True, help="id del ámbito, ya registrado")
    ap.add_argument("--nivel", choices=[n.value for n in NivelVisibilidad if n != NivelVisibilidad.pendiente_clasificacion])
    return leer_argumentos(ap, argv)


def ejecutar(escritor: EscritorCanonico, a: argparse.Namespace) -> int:
    return informar(lambda: escritor.reclasificar_ambito(
        a.boveda, a.documento, a.destino, a.autor, a.motivo, nivel=NivelVisibilidad(a.nivel) if a.nivel else None,
        simular=not a.ejecutar, huella_simulada=a.huella))


def main(argv: list[str] | None = None) -> int:
    a = argumentos(argv)
    return con_escritor(lambda e: ejecutar(e, a))


if __name__ == "__main__":
    sys.exit(main())
