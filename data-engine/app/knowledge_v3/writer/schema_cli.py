# -*- coding: utf-8 -*-
"""Ruta de OPERADOR para el esquema del grafo. `ensure` y `verify`.

POR QUE EXISTE ESTE MODULO
--------------------------
Las restricciones del writer estaban DEFINIDAS en `schema.py` y NO INSTALADAS.
Medido contra un Neo4j con un apply real completo detras: `SHOW CONSTRAINTS`
devolvia CERO. `bootstrap_writer_schema` llevaba ahi todo el tiempo, pero
ningun mando de operador lo invocaba —se exportaba y se importaba, nada mas—,
asi que la unica forma de dejar un grafo nuevo en condiciones era teclear
Cypher a mano, que es justo lo que el criterio de producto prohibe.

Esto NO es un gate. Un gate juzga si se permite una operacion; esto INSTALA
lo que el producto necesita para funcionar. Es funcionalidad que faltaba.

LAS DOS PROPIEDADES QUE SE EXIGEN A SI MISMO
--------------------------------------------
* **Idempotente.** Todo el DDL es `IF NOT EXISTS`. Correrlo dos veces no
  rompe nada y la segunda vez no cambia nada; `ensure` lo DEMUESTRA en su
  salida, comparando el censo de antes y el de despues.
* **Observable.** No dice "hecho": dice QUE HAY, leido del servidor con
  `SHOW CONSTRAINTS`. La diferencia importa, porque el defecto que este
  modulo cierra nacio exactamente de creer una declaracion en vez de mirar.

USO

    python -m knowledge_v3.writer.schema_cli verify \\
        --neo4j-uri "$S9K_NEO4J_URI" --neo4j-user neo4j \\
        --neo4j-password-file /etc/s9k/neo4j.pass

    python -m knowledge_v3.writer.schema_cli ensure ... [--json]

`verify` es de SOLO LECTURA y no crea nada: sale 0 si esta todo, 3 si falta
algo, 5 (`SCHEMA_PRIVILEGE_MISSING`) si el servidor denego una operacion de
esquema (el rol lector documentado en `deploy/README.md` incluye `SHOW
CONSTRAINT`/`SHOW INDEX`) y 2 ante cualquier otro error. `ensure` instala y
despues verifica; si tras instalar sigue faltando algo, sale 3 y no miente. La
cuenta lectora no puede crear lo que falte (rc 5): `ensure` se ejecuta con la
identidad de esquema (`deploy/README.md`, «Las tres identidades de Neo4j»).
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Optional

from ..driver_neo4j import (
    ENV_DATABASE,
    ENV_PASSWORD_FILE,
    ENV_URI,
    ENV_USER,
    DriverConfigError,
    build_driver_factory,
    resolve_config,
)
from . import schema

#: Salidas de ESTE mando, deliberadamente fuera de la tabla del writer.
#: `writer/exit_codes.py` es de EQUIPO 5C (semantica de `--apply` y actas);
#: este modulo no toca ni un `rc` ni una frase de las suyas. Son tres valores
#: locales de una herramienta de esquema.
RC_OK = 0
RC_ERROR = 2
RC_INCOMPLETO = 3
#: RC2-02. La cuenta se autentico y el servidor le nego un privilegio de
#: esquema. No es «incompleto» (no se pudo mirar) ni «error» generico. 4 lo
#: usa `reject_root_cli` (root), por eso aqui 5.
RC_SIN_PRIVILEGIO = 5


def _censo(driver: Any) -> dict:
    """Lo que el SERVIDOR dice tener, no lo que este repo declara."""
    constraints = schema.observed_constraint_names(driver)
    indexes = schema.observed_index_names(driver)
    faltan = [n for n in schema.REQUIRED_CONSTRAINT_NAMES if n not in constraints]
    faltan_idx = [n for n in schema.REQUIRED_INDEX_NAMES if n not in indexes]
    return {
        "constraints_observadas": sorted(constraints),
        "constraints_requeridas": list(schema.REQUIRED_CONSTRAINT_NAMES),
        "constraints_faltantes": faltan,
        "indices_requeridos": list(schema.REQUIRED_INDEX_NAMES),
        "indices_faltantes": faltan_idx,
        "completo": not faltan and not faltan_idx,
    }


def _imprimir(censo: dict, cabecera: str, salida) -> None:
    print(cabecera, file=salida)
    print(f"  schema_version: {schema.SCHEMA_VERSION}", file=salida)
    print(
        f"  constraints observadas: {len(censo['constraints_observadas'])}"
        f" / requeridas: {len(censo['constraints_requeridas'])}",
        file=salida,
    )
    for nombre in censo["constraints_requeridas"]:
        marca = "OK  " if nombre not in censo["constraints_faltantes"] else "FALTA"
        print(f"    [{marca}] {nombre}", file=salida)
    for nombre in censo["indices_requeridos"]:
        marca = "OK  " if nombre not in censo["indices_faltantes"] else "FALTA"
        print(f"    [{marca}] {nombre}  (indice)", file=salida)
    print(f"  completo: {'si' if censo['completo'] else 'NO'}", file=salida)


def _cuenta(args: Any, env: Optional[dict]) -> str:
    """Nombre de la cuenta (no es un secreto) para el mensaje de autorizacion."""
    import os

    return (
        args.neo4j_user
        or (env if env is not None else os.environ).get(ENV_USER)
        or "(la configurada)"
    )


#: Comando canonico de `ensure` con la identidad de esquema, EJECUTABLE TAL
#: CUAL y el mismo que trae deploy/README.md (un test lo exige). El secreto no
#: se persiste: se teclea (sin eco) o llega por una tuberia desde un gestor de
#: secretos. Ni en argv ni en un fichero que el usuario de servicio pueda leer.
COMANDO_ENSURE = (
    "sudo deploy/scripts/s9k-cli.sh writer-schema ensure --neo4j-user "
    f"{schema.SCHEMA_ROLE_USER} --neo4j-password-file -"
)
_NOTA_ACCESS = (
    " Neo4j usa el mismo codigo para otras denegaciones: si el rol ya tiene ese "
    "privilegio, revise que la cuenta tenga ACCESS a la base."
)


def _consejo(accion: str, exc: "schema.SchemaPrivilegeError", cuenta: str) -> str:
    """El texto para el operador. Depende de la ACCION y de la OPERACION denegada.

    RC2-02: a la cuenta lectora nunca se le aconseja ganar DDL. Para `verify`
    lo que falta es lectura de esquema y SI procede pedirla; para `ensure` lo
    que procede es usar la identidad de esquema, no ampliar esta cuenta.
    """
    base = (
        f"el servidor denego {exc.operation} a la cuenta {cuenta}; el privilegio "
        f"que habitualmente falta es {exc.privilege}."
    )
    lectura = exc.operation in schema.OPERACIONES_DE_LECTURA
    if accion == "verify":
        return (
            base + " Es lectura de esquema, sin escritura: el rol de solo lectura "
            f"de deploy/README.md ({schema.READER_ROLE_NAME}) lo incluye; pidale a "
            "quien administra Neo4j que lo conceda a ese rol." + _NOTA_ACCESS
        )
    if lectura:
        return (
            base + " ensure tambien necesita LEER el esquema para comprobar lo "
            "que deja instalado. Ejecutelo con la identidad de esquema (rol "
            f"{schema.SCHEMA_ROLE_NAME} de deploy/README.md), que reune la "
            f"lectura ({schema.PRIVILEGE_SHOW_CONSTRAINT}, {schema.PRIVILEGE_SHOW_INDEX}) "
            "y la creacion de esquema." + _NOTA_ACCESS
            + f"\n  {COMANDO_ENSURE}"
        )
    return (
        base + " Esta cuenta no puede crear lo que falta en el esquema, y no debe: "
        "ensure se ejecuta con la identidad de esquema (rol "
        f"{schema.SCHEMA_ROLE_NAME} de deploy/README.md), no con la cuenta del "
        "worker ni con la del writer. Lo que se hubiera creado antes de la "
        "denegacion sigue creado: compruebe que hay con `writer-schema verify`."
        f"\n  {COMANDO_ENSURE}"
    )


def run(argv: Optional[list[str]] = None, *, driver_factory=None, env=None,
        stdout=None, stderr=None) -> int:
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    args = build_parser().parse_args(argv)

    if driver_factory is None:
        try:
            config = resolve_config(
                uri=args.neo4j_uri,
                user=args.neo4j_user,
                password_file=args.neo4j_password_file,
                database=args.neo4j_database,
                env=env,
            )
        except DriverConfigError as exc:
            print(f"configuracion de conexion invalida: {exc}", file=stderr)
            return RC_ERROR
        driver_factory = build_driver_factory(config)

    try:
        driver = driver_factory()
    except Exception as exc:
        print(f"no se pudo conectar: {exc}", file=stderr)
        return RC_ERROR

    cuenta = _cuenta(args, env)
    try:
        antes = _censo(driver)
        if args.accion == "verify":
            _imprimir(antes, "esquema OBSERVADO (verify, solo lectura):", stdout)
            resultado = antes
        else:
            _imprimir(antes, "esquema ANTES de ensure:", stdout)
            schema.bootstrap_writer_schema(driver)
            despues = _censo(driver)
            _imprimir(despues, "esquema DESPUES de ensure:", stdout)
            # La idempotencia se AFIRMA con datos, no de palabra: si ya
            # estaba completo antes, ensure no ha cambiado el censo.
            creadas = sorted(
                set(despues["constraints_observadas"])
                - set(antes["constraints_observadas"])
            )
            print(
                f"  creadas en esta ejecucion: {len(creadas)}"
                + (f" -> {', '.join(creadas)}" if creadas else " (ya estaban: no-op)"),
                file=stdout,
            )
            resultado = despues
        if args.json:
            print(json.dumps(resultado, ensure_ascii=False, sort_keys=True), file=stdout)
        return RC_OK if resultado["completo"] else RC_INCOMPLETO
    except schema.SchemaPrivilegeError as exc:
        # Veraz: dice QUE operacion denego el servidor y a QUE cuenta (dato
        # observado) y cual es el privilegio que HABITUALMENTE falta (inferido);
        # no vuelca el texto del servidor ni nada de la conexion.
        print(
            f"error_code={exc.code}: {_consejo(args.accion, exc, cuenta)}",
            file=stderr,
        )
        if args.json:
            print(
                json.dumps(
                    {"error_code": exc.code, "operacion_denegada": exc.operation,
                     "privilegio_habitual": exc.privilege, "accion": args.accion,
                     "cuenta": cuenta, "completo": None},
                    ensure_ascii=False, sort_keys=True,
                ),
                file=stdout,
            )
        return RC_SIN_PRIVILEGIO
    except Exception as exc:
        print(f"fallo al leer/aplicar el esquema: {exc}", file=stderr)
        return RC_ERROR
    finally:
        try:
            driver.close()
        except Exception:  # pragma: no cover - cierre best-effort
            pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="s9k-schema",
        description="instala (ensure) o comprueba (verify) el esquema del writer V3",
    )
    p.add_argument("accion", choices=("ensure", "verify"))
    p.add_argument("--json", action="store_true", help="ademas, el censo en JSON")
    p.add_argument("--neo4j-uri", default=None, help=f"URI del servidor ({ENV_URI})")
    p.add_argument("--neo4j-user", default=None, help=f"usuario ({ENV_USER})")
    p.add_argument(
        "--neo4j-password-file", default=None,
        help=f"CAMINO del fichero 0600 con el secreto, o '-' ({ENV_PASSWORD_FILE})",
    )
    p.add_argument("--neo4j-database", default=None, help=f"base de datos ({ENV_DATABASE})")
    return p


def main() -> int:  # pragma: no cover - envoltorio
    return run()


if __name__ == "__main__":  # pragma: no cover
    # H-1 (ronda 2): CLI que puede crear/escribir estado del servicio -> root se rechaza
    # (rc 4 + comando canonico) ANTES de tocar nada. Gate: test_h06_h08_cli_root.py.
    from ..service_state import reject_root_cli  # noqa: E402
    reject_root_cli('writer-schema')
    raise SystemExit(main())
