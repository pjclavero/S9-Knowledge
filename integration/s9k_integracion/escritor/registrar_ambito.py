"""Orden de administración: `python -m s9k_integracion.escritor.registrar_ambito --boveda <id> --nivel partida
--nombre … --autor … [--padre <ámbito>]`.

Registra una campaña o una partida (o un mundo, una obra…) y escribe su id: el `--destino` de `reclasificar_ambito`. Solo
añade, así que no simula; repetirla no crea otro. Conexión: `conexion`.
"""
from __future__ import annotations

import argparse
import json
import sys

from s9k_contrato.comun import NivelAmbito

from .conexion import con_escritor
from .contexto import NoAplicable
from .escritor import EscritorCanonico


def argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="registrar_ambito", description="Registra un ámbito en el catálogo de una bóveda.")
    ap.add_argument("--boveda", required=True)
    ap.add_argument("--nivel", required=True, choices=[n.value for n in NivelAmbito if n != NivelAmbito.boveda])
    ap.add_argument("--nombre", required=True)
    ap.add_argument("--autor", required=True)
    ap.add_argument("--padre", help="id del ámbito que lo contiene; si no se dice, la raíz de la bóveda")
    return ap.parse_args(argv)


def ejecutar(escritor: EscritorCanonico, a: argparse.Namespace) -> int:
    try:
        ambito = escritor.crear_ambito(a.boveda, NivelAmbito(a.nivel), a.nombre, a.autor, a.padre)
    except NoAplicable as e:
        print(json.dumps({"error": e.codigo, "mensaje": e.mensaje_es, "objeto": e.objeto}, ensure_ascii=False))
        return 1
    print(json.dumps(ambito.model_dump(mode="json"), ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    a = argumentos(argv)
    return con_escritor(lambda e: ejecutar(e, a))


if __name__ == "__main__":
    sys.exit(main())
