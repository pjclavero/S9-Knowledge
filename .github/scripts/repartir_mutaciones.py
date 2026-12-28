#!/usr/bin/env python3
"""Ejecuta una parte de las mutaciones de un calibrador, para repartirlas entre varios trabajos.

Uso: repartir_mutaciones.py RUTA_DEL_CALIBRADOR PARTE TOTAL     (PARTE empieza en 1)

El calibrador es un módulo con una lista `MUTACIONES` y una función `main()` que devuelve 0 si todas se detectan.
Reparte una de cada TOTAL: entre todas las partes se cubre la lista entera, sin repetir ninguna.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def parte_de(lista: list, parte: int, total: int) -> list:
    if not 1 <= parte <= total:
        raise SystemExit(f"parte {parte} fuera de 1..{total}")
    return lista[parte - 1::total]


def autoprueba() -> int:
    lista = list(range(23))
    partes = [parte_de(lista, i, 4) for i in range(1, 5)]
    return 0 if sorted(x for p in partes for x in p) == lista else 1


def main() -> int:
    if sys.argv[1:] == ["--autoprueba"]:
        return autoprueba()
    ruta, parte, total = Path(sys.argv[1]).resolve(), int(sys.argv[2]), int(sys.argv[3])
    espec = importlib.util.spec_from_file_location("calibrador", ruta)
    modulo = importlib.util.module_from_spec(espec)
    sys.modules["calibrador"] = modulo
    sys.path.insert(0, str(ruta.parent))
    espec.loader.exec_module(modulo)
    todas = len(modulo.MUTACIONES)
    modulo.MUTACIONES = parte_de(modulo.MUTACIONES, parte, total)
    if not modulo.MUTACIONES:
        print("ROJO: esta parte no tiene ninguna mutación")
        return 1
    print(f"parte {parte} de {total}: {len(modulo.MUTACIONES)} de {todas} mutaciones", flush=True)
    sys.argv = [str(ruta)]
    return modulo.main()


if __name__ == "__main__":
    raise SystemExit(main())
