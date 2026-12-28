"""Base SQLite de la web: cuentas, sesiones, accesos y registro. Una sola, privada (0600) y del despliegue.

De `legacy/v3/viewer/app/auth/{db,bootstrap}.py@v3-archivada` se conservan: la base nace privada, se guarda
la huella de la sesión y no su valor, y una base ausente, vacía o ilegible es un FALLO, nunca una primera
instalación. Aquí la base solo la crea `primer_administrador`; el servicio no la crea jamás.

El registro solo se añade: lo impiden disparadores de la propia base. Cada cambio de la base y su anotación
van en la misma transacción."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from .errores import PeticionInvalida

ESQUEMA_VERSION = "2"
ESQUEMA = """
CREATE TABLE ajustes (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE personas (
    persona_id TEXT PRIMARY KEY, nombre TEXT NOT NULL UNIQUE, contrasena TEXT NOT NULL,
    administra_sistema INTEGER NOT NULL DEFAULT 0, activa INTEGER NOT NULL DEFAULT 1, creada REAL NOT NULL);
CREATE TABLE sesiones (
    huella TEXT PRIMARY KEY, persona_id TEXT NOT NULL REFERENCES personas, creada REAL NOT NULL, vista REAL NOT NULL,
    caduca REAL NOT NULL, revocada REAL);
CREATE INDEX sesiones_de ON sesiones (persona_id);
CREATE TABLE intentos (clave TEXT NOT NULL, instante REAL NOT NULL, intento TEXT NOT NULL);
CREATE INDEX intentos_de ON intentos (clave, instante);
CREATE TABLE bovedas_publicas (vault_id TEXT PRIMARY KEY);
CREATE TABLE accesos (vault_id TEXT NOT NULL, persona_id TEXT NOT NULL REFERENCES personas, PRIMARY KEY (vault_id, persona_id));
CREATE TABLE permisos (
    vault_id TEXT NOT NULL, persona_id TEXT NOT NULL REFERENCES personas, ambito_id TEXT NOT NULL, permiso TEXT NOT NULL,
    PRIMARY KEY (vault_id, persona_id, ambito_id, permiso));
CREATE TABLE pertenencias (
    vault_id TEXT NOT NULL, persona_id TEXT NOT NULL REFERENCES personas, ambito_id TEXT NOT NULL,
    PRIMARY KEY (vault_id, persona_id, ambito_id));
CREATE TABLE personajes (vault_id TEXT NOT NULL, personaje_id TEXT NOT NULL, ambito_id TEXT NOT NULL,
    PRIMARY KEY (vault_id, personaje_id));
CREATE TABLE vinculos (
    vault_id TEXT NOT NULL, persona_id TEXT NOT NULL REFERENCES personas, personaje_id TEXT NOT NULL,
    PRIMARY KEY (vault_id, persona_id, personaje_id), FOREIGN KEY (vault_id, personaje_id) REFERENCES personajes);
CREATE TABLE topes (
    vault_id TEXT NOT NULL, sujeto_id TEXT NOT NULL, ambito_id TEXT NOT NULL, orden INTEGER NOT NULL CHECK (orden >= 0),
    PRIMARY KEY (vault_id, sujeto_id, ambito_id));
CREATE TABLE codigos (persona_id TEXT PRIMARY KEY REFERENCES personas, huella TEXT NOT NULL, caduca REAL NOT NULL);
CREATE TABLE excepcionales (
    excepcional_id TEXT PRIMARY KEY, persona_id TEXT NOT NULL REFERENCES personas, vault_id TEXT NOT NULL, ambito_id TEXT NOT NULL,
    motivo TEXT NOT NULL, desde REAL NOT NULL, caduca REAL NOT NULL, revocada REAL);
CREATE INDEX excepcionales_de ON excepcionales (persona_id, vault_id);
CREATE TABLE registro (
    n INTEGER PRIMARY KEY AUTOINCREMENT, instante REAL NOT NULL, persona_id TEXT, vault_id TEXT, ambito_id TEXT,
    accion TEXT NOT NULL, objeto TEXT, resultado TEXT NOT NULL, detalle TEXT NOT NULL DEFAULT '{}');
CREATE INDEX registro_sobre ON registro (objeto);
CREATE TRIGGER registro_sin_cambios BEFORE UPDATE ON registro BEGIN SELECT RAISE(ABORT, 'el registro solo se añade'); END;
CREATE TRIGGER registro_sin_borrados BEFORE DELETE ON registro BEGIN SELECT RAISE(ABORT, 'el registro solo se añade'); END;
"""


def motivo_valido(motivo: str) -> str:
    """El de una orden: obligatorio, de hasta 500 caracteres. Va al registro."""
    if not isinstance(motivo, str) or not 0 < len(motivo.strip()) <= 500:
        raise PeticionInvalida
    return motivo.strip()


class BaseNoUtilizable(RuntimeError):
    """La base falta, no es legible, no es privada o es de otra versión. El servicio no debe arrancar."""


class Base:
    def __init__(self, ruta: str | Path, reloj: Callable[[], float] = time.time) -> None:
        self.ruta, self.reloj = Path(ruta), reloj
        try:
            st = os.lstat(self.ruta)
        except OSError:
            raise BaseNoUtilizable("la base de cuentas no existe: créala con s9k_web.primer_administrador") from None
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.getuid():
            raise BaseNoUtilizable("la base de cuentas debe ser un fichero propio con permisos 0600")
        try:
            with self.leer() as c:
                version = c.execute("SELECT valor FROM ajustes WHERE clave='esquema'").fetchone()
                instalada = c.execute("SELECT 1 FROM ajustes WHERE clave='instalada'").fetchone()
        except sqlite3.DatabaseError:
            raise BaseNoUtilizable("la base de cuentas está vacía o dañada: restáurala") from None
        if version is None or instalada is None:
            raise BaseNoUtilizable("la base de cuentas quedó a medias: bórrala y créala con s9k_web.primer_administrador")
        if version[0] != ESQUEMA_VERSION:
            raise BaseNoUtilizable(f"la base de cuentas tiene el esquema {version[0]} y este programa usa el {ESQUEMA_VERSION}; no se convierte sola: "
                                   "usa el programa con el que se creó, o guárdala aparte y crea otra con s9k_web.primer_administrador")

    @staticmethod
    def conectar(ruta: Path) -> sqlite3.Connection:
        c = sqlite3.connect(f"{ruta.absolute().as_uri()}?mode=rw", uri=True, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA recursive_triggers=ON")            # sin él, INSERT OR REPLACE esquivaría el disparador
        return c

    @contextlib.contextmanager
    def leer(self) -> Iterator[sqlite3.Connection]:
        c = self.conectar(self.ruta)
        try:
            c.execute("BEGIN")                               # una sola foto para todas las lecturas
            yield c
        finally:
            c.close()

    @contextlib.contextmanager
    def cambiar(self) -> Iterator[sqlite3.Connection]:
        """Transacción de escritura: todo o nada, con la base bloqueada desde el principio."""
        c = self.conectar(self.ruta)
        try:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            c.execute("COMMIT")
        finally:
            c.close()

    def anotar(self, c: sqlite3.Connection, persona_id: str | None, accion: str, *, vault_id: str | None = None,
               ambito_id: str | None = None, objeto: str | None = None, resultado: str = "hecha", **detalle: Any) -> None:
        """Nunca se le pasan contraseñas, credenciales ni valores de sesión."""
        c.execute("INSERT INTO registro (instante, persona_id, vault_id, ambito_id, accion, objeto, resultado, detalle)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  (self.reloj(), persona_id, vault_id, ambito_id, accion, objeto, resultado,
                   json.dumps(detalle, ensure_ascii=False, sort_keys=True)))
