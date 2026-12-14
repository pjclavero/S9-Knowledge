#!/usr/bin/env python3
"""Ayudante de la copia AUTOMÁTICA de S9 Knowledge (`backup.sh`, `deploy/backup/`).

Tres órdenes, cada una con UN solo efecto, para que `backup.sh` no tenga que
repetir en bash lo que aquí se puede comprobar:

``valor --env-file F CLAVE [CLAVE...]``
    Imprime el valor de la primera CLAVE declarada en F (vacío si ninguna).
    Lee el fichero con la MISMA regla que la autoridad (`service_state.env_de`);
    no exporta nada al entorno, así que un secreto de `viewer.env` nunca llega
    al proceso de la copia.

``sqlite --origen A --destino B``
    Copia consistente de una base SQLite con la API `backup` (nunca `cp` de un
    fichero abierto: captura escrituras a medias, y un `-wal` copiado rejuvenece
    un backup rancio). La copia queda en modo de diario DELETE (sin `-wal`, que
    el control de salud marcaría como «datos sin consolidar») y se le pasa
    `PRAGMA integrity_check`; si no da `ok`, se borra la copia y se sale con 1.
    `backup.sh` la ejecuta COMO EL USUARIO DE SERVICIO (`runuser`, TD-H06-01):
    abrir la base viva como root dejaría `-wal`/`-shm` de root junto a ella.

``retencion --raiz R [--diarias N] [--semanales N] [--mensuales N] [--simular]``
    La ÚNICA pieza que borra, y está acotada por construcción:
      * solo mira directorios `auto-AAAAMMDD-HHMMSS` / `manual-AAAAMMDD-HHMMSS`
        PUBLICADOS (con `SHA256SUMS`); ignora `.tmp-*`, enlaces y cualquier
        otro nombre (`pre-deploy-*`, lo que sea del operador);
      * nunca borra la copia más reciente, aunque las cuotas sean cero;
      * cada cuota tiene techo (`CUOTA_MAXIMA`): una cifra absurda es un error
        de configuración y se sale con 2 SIN BORRAR NADA;
      * `backup.sh` solo la llama después de publicar y verificar la copia nueva.
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

#: Nombre del fichero de sumas del conjunto: el primero que busca el control de
#: salud (`viewer/app/health/checks.py::_verify_checksums`).
SUMAS = "SHA256SUMS"

#: Copias que la retención reconoce. Nada más se toca.
PATRON = re.compile(r"^(?:auto|manual)-(\d{8})-(\d{6})$")

#: Techo de cada cuota. 7/4/3 es el defecto; por encima de esto no es una
#: política de retención, es un error tecleado (y una raíz que crece sin fin).
CUOTA_MAXIMA = 60

_SERVICE_STATE = (Path(__file__).resolve().parents[2] / "data-engine" / "app"
                  / "knowledge_v3" / "service_state.py")


# ---------------------------------------------------------------------------
# valor
# ---------------------------------------------------------------------------

_NOMBRE_AUTORIDAD = "_s9k_service_state_copia"


def _autoridad():
    modulo = sys.modules.get(_NOMBRE_AUTORIDAD)
    if modulo is not None:
        return modulo
    spec = importlib.util.spec_from_file_location(_NOMBRE_AUTORIDAD, _SERVICE_STATE)
    modulo = importlib.util.module_from_spec(spec)
    # Registrado ANTES de ejecutar: `@dataclass` busca su modulo en sys.modules.
    sys.modules[_NOMBRE_AUTORIDAD] = modulo
    try:
        spec.loader.exec_module(modulo)
    except BaseException:
        sys.modules.pop(_NOMBRE_AUTORIDAD, None)
        raise
    return modulo


def valor(env_file: Path, claves: list) -> str:
    """El valor de la primera clave declarada (no vacía) de `env_file`, o ``""``."""
    if not env_file.is_file():
        return ""
    datos = _autoridad().env_de(str(env_file))
    for clave in claves:
        if datos.get(clave):
            return datos[clave]
    return ""


# ---------------------------------------------------------------------------
# sqlite
# ---------------------------------------------------------------------------

def copiar_sqlite(origen: Path, destino: Path) -> str:
    """Copia `origen` en `destino` (que no debe existir). Devuelve `""` o el motivo del fallo."""
    if not origen.is_file():
        return "no existe la base de origen %s" % origen
    if destino.exists():
        return "el destino %s ya existe: no se sobrescribe" % destino
    try:
        fuente = sqlite3.connect(str(origen), timeout=30)
        try:
            copia = sqlite3.connect(str(destino))
            try:
                fuente.backup(copia)
                copia.execute("PRAGMA journal_mode=DELETE").fetchone()
                fila = copia.execute("PRAGMA integrity_check").fetchone()
            finally:
                copia.close()
        finally:
            fuente.close()
    except sqlite3.Error as exc:
        _borrar_copia(destino)
        return "copia de %s fallida: %s" % (origen.name, exc)
    if not fila or fila[0] != "ok":
        _borrar_copia(destino)
        return "integrity_check de la copia de %s: %s" % (origen.name, fila[0] if fila else "sin salida")
    return ""


def _borrar_copia(destino: Path) -> None:
    for sufijo in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(destino) + sufijo).unlink()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# retencion
# ---------------------------------------------------------------------------

def copias(raiz: Path) -> list:
    """`[(fecha, ruta)]` de las copias PUBLICADAS de `raiz`, de la más reciente a la más antigua."""
    encontradas = []
    for hijo in raiz.iterdir():
        if hijo.is_symlink() or not hijo.is_dir() or hijo.name.startswith(".tmp-"):
            continue
        m = PATRON.match(hijo.name)
        if not m:
            continue
        if not (hijo / SUMAS).is_file():
            continue
        cuando = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        encontradas.append((cuando, hijo))
    return sorted(encontradas, reverse=True)


def seleccionar(items, diarias: int, semanales: int, mensuales: int) -> set:
    """Las copias a CONSERVAR. Una misma copia puede cubrir varias cuotas: se conserva una vez."""
    conservar: set = set()
    if not items:
        return conservar
    # La más reciente se conserva SIEMPRE, sin excepción.
    conservar.add(items[0][1])
    for cuota, clave in (
        (diarias, lambda d: d.strftime("%Y-%m-%d")),
        (semanales, lambda d: d.strftime("%G-W%V")),
        (mensuales, lambda d: d.strftime("%Y-%m")),
    ):
        vistos: set = set()
        for cuando, ruta in items:
            k = clave(cuando)
            if k in vistos:
                continue
            vistos.add(k)
            if len(vistos) <= cuota:
                conservar.add(ruta)
    return conservar


def cuotas_validas(*cuotas: int) -> bool:
    return all(0 <= c <= CUOTA_MAXIMA for c in cuotas)


def retener(raiz: Path, diarias: int, semanales: int, mensuales: int, simular: bool) -> int:
    if not cuotas_validas(diarias, semanales, mensuales):
        print("RETENCION RECHAZADA: cada cuota tiene que estar entre 0 y %d (diarias=%d, "
              "semanales=%d, mensuales=%d); no se borra nada"
              % (CUOTA_MAXIMA, diarias, semanales, mensuales))
        return 2
    items = copias(raiz)
    conservar = seleccionar(items, diarias, semanales, mensuales)
    for _cuando, ruta in items:
        if ruta in conservar:
            print("CONSERVA  %s" % ruta.name)
        elif simular:
            print("BORRARIA  %s" % ruta.name)
        else:
            shutil.rmtree(ruta)
            print("BORRADA   %s" % ruta.name)
    return 0


# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="orden", required=True)

    v = sub.add_parser("valor", help="valor de la primera clave declarada en un EnvironmentFile")
    v.add_argument("--env-file", required=True, type=Path)
    v.add_argument("claves", nargs="+")

    s = sub.add_parser("sqlite", help="copia consistente de una base SQLite")
    s.add_argument("--origen", required=True, type=Path)
    s.add_argument("--destino", required=True, type=Path)

    r = sub.add_parser("retencion", help="retención acotada de las copias publicadas")
    r.add_argument("--raiz", "--dest", dest="raiz", required=True, type=Path)
    r.add_argument("--diarias", type=int, default=7)
    r.add_argument("--semanales", type=int, default=4)
    r.add_argument("--mensuales", type=int, default=3)
    r.add_argument("--simular", action="store_true",
                   help="no borra nada; solo dice qué se borraría")

    args = ap.parse_args(argv)
    if args.orden == "valor":
        print(valor(args.env_file, args.claves))
        return 0
    if args.orden == "sqlite":
        motivo = copiar_sqlite(args.origen, args.destino)
        if motivo:
            print("COPIA SQLITE FALLIDA: %s" % motivo, file=sys.stderr)
            return 1
        print("COPIA SQLITE OK: %s" % args.destino.name)
        return 0
    return retener(args.raiz, args.diarias, args.semanales, args.mensuales, args.simular)


if __name__ == "__main__":
    sys.exit(main())
