"""Orden de instalación: `python -m s9k_integracion.escritor.preparar_esquema [--base <nombre>]`.

Crea en Neo4j las restricciones y los índices del escritor, sin los que no escribe nada. Solo añade los suyos: no lee, cambia
ni borra datos ni lo que haya de otros. Se puede repetir: lo que ya está no se toca. `--base`, la misma que
`escritor_opciones.base` del worker, si la hay. Conexión: `conexion`.

Escribe un JSON con lo creado (`creado`, vacío si no faltaba nada) o con el `error`. Sale con 0 solo si el esquema queda
completo. Si algo choca (p. ej. ya hay una restricción con el mismo nombre y otra definición), sale con 1 y no la toca; lo que
sí pudo crear se queda, y basta con repetir la orden cuando se resuelva.
"""
from __future__ import annotations

import argparse
import json
import sys

from ..errores import EsquemaIncompleto
from .conexion import con_escritor
from .escritor import EscritorCanonico


def ejecutar(escritor: EscritorCanonico) -> int:
    from neo4j.exceptions import DriverError, Neo4jError
    try:
        creado = escritor.preparar_esquema()
    except EsquemaIncompleto as e:
        print(json.dumps({"error": "esquema_incompleto", "mensaje": str(e)}, ensure_ascii=False))
        return 1
    except (DriverError, Neo4jError) as e:                   # sin su mensaje: puede llevar la dirección del servidor
        print(json.dumps({"error": type(e).__name__, "mensaje": "Neo4j no ha podido completar el esquema",
                          "codigo": getattr(e, "code", None)}, ensure_ascii=False))
        return 1
    print(json.dumps({"creado": creado}, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="preparar_esquema", description="Crea en Neo4j las restricciones y los índices del escritor.")
    ap.add_argument("--base", help="base de datos de Neo4j; si no se dice, la del servidor por defecto")
    return con_escritor(ejecutar, base=ap.parse_args(argv).base)


if __name__ == "__main__":
    sys.exit(main())
