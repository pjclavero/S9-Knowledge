"""Crea la base de cuentas con su primer administrador. Es la ÚNICA forma de crearla.

    python -m s9k_web.primer_administrador RUTA_DE_LA_BASE NOMBRE

La contraseña se pide por el terminal, sin mostrarla; sin terminal, se lee de la entrada estándar. Nunca se
acepta en la línea de órdenes ni en el entorno. Si la base ya existe, aunque esté vacía o dañada, no se toca:
quedarse sin administradores no vuelve a abrir esta puerta (idea de
`legacy/v3/viewer/app/auth/bootstrap.py@v3-archivada`)."""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from pathlib import Path

from . import contrasenas
from .autenticacion import crear_persona, normalizar_nombre
from .base import ESQUEMA, ESQUEMA_VERSION, Base
from .errores import PeticionInvalida


def crear(ruta: str | Path, nombre: str, contrasena: str) -> str:
    """Lanza FileExistsError si ya hay algo en esa ruta. Si algo falla a medias, no deja la base."""
    ruta, nombre = Path(ruta), normalizar_nombre(nombre)
    if fallos := contrasenas.problemas(contrasena, nombre):
        raise ValueError(" ".join(fallos))
    os.close(os.open(ruta, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
    try:
        c = Base.conectar(ruta)
        try:
            c.executescript("BEGIN IMMEDIATE;" + ESQUEMA)
            persona = crear_persona(c, nombre, contrasenas.cifrar(contrasena), time.time(), sistema=True)
            c.executemany("INSERT INTO ajustes VALUES (?,?)", [("esquema", ESQUEMA_VERSION), ("instalada", "1")])
            c.execute("INSERT INTO registro (instante, persona_id, accion, objeto, resultado) VALUES (?,?,?,?,'hecha')",
                      (time.time(), persona, "primer_administrador", persona))
            c.execute("COMMIT")
        finally:
            c.close()
        Base(ruta)
    except BaseException:
        ruta.unlink(missing_ok=True)                          # la acaba de crear esta misma llamada
        raise
    return persona


def _pedir() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    una = getpass.getpass("Contraseña: ")
    if getpass.getpass("Repítela: ") != una:
        raise ValueError("Las contraseñas no coinciden.")
    return una


def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser(description="Crea la base de cuentas y su primer administrador.", allow_abbrev=False)
    a.add_argument("ruta")
    a.add_argument("nombre")
    args = a.parse_args(argv)
    try:
        crear(args.ruta, args.nombre, _pedir())
    except FileExistsError:
        print("Ya existe algo en esa ruta: no se ha cambiado nada.", file=sys.stderr)
        return 1
    except PeticionInvalida:
        print("El nombre no es válido.", file=sys.stderr)
        return 1
    except (ValueError, OSError) as e:
        print(e if isinstance(e, ValueError) else f"No se ha podido crear la base ({type(e).__name__}).", file=sys.stderr)
        return 1
    print("Base creada con su primer administrador.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
