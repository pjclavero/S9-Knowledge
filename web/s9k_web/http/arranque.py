"""Pone en marcha la web: `python -m s9k_web.http.arranque`. Toda la configuración, por entorno (véase el README de esta carpeta).

No arranca sin la base de cuentas, ni con una dañada o legible por otros. Es un solo proceso: las instantáneas y las
proyecciones viven en su memoria."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Callable, Mapping

from fastapi import FastAPI

from s9k_integracion.administracion_proveedores import AdministracionProveedores
from s9k_integracion.cola import Cola
from s9k_integracion.errores import ConfiguracionInvalida
from s9k_integracion.escritor.conexion import crear_escritor
from s9k_integracion.lector_bovedas import LectorBovedas
from s9k_integracion.orden_worker import leer_config
from s9k_integracion.origenes import AdministracionOrigenes

from ..autenticacion import Autenticacion
from ..base import Base, BaseNoUtilizable
from ..directorio import AdministracionAccesos, DirectorioPersistente
from ..ordenes import ServicioOrdenes
from ..paginas import Paginas
from ..servicio import ServicioLectura
from ..trabajos import Trabajos
from .aplicacion import crear_aplicacion
from .nucleo import Ajustes, Servicios, personajes_de


def _exigir(env: Mapping[str, str], nombre: str) -> str:
    v = env.get(nombre, "").strip()
    if not v:
        raise ConfiguracionInvalida(f"falta {nombre}")
    return v


def _temporales(env: Mapping[str, str]) -> Path:
    """Junto a la base de cuentas, en el disco: `/tmp` puede estar en memoria, y aquí se copian documentos enteros."""
    p = Path(_exigir(env, "S9K_WEB_CUENTAS")).parent / "temporales"
    p.mkdir(mode=0o700, exist_ok=True)
    return p


def construir(env: Mapping[str, str]) -> tuple[FastAPI, Callable[[], None]]:
    """(aplicación, cómo cerrarla). La base de cuentas se comprueba lo primero, antes de conectar con nada."""
    base = Base(_exigir(env, "S9K_WEB_CUENTAS"))
    try:
        ajustes = Ajustes.de_textos(_exigir(env, "S9K_WEB_ORIGENES"), env.get("S9K_WEB_PROXIES", ""))
    except ValueError as e:
        raise ConfiguracionInvalida(f"S9K_WEB_ORIGENES o S9K_WEB_PROXIES: {e}") from None
    conexiones = env.get("S9K_WEB_CONEXIONES", "").strip()
    cfg = leer_config(Path(_exigir(env, "S9K_CONFIG_WORKER")))
    escritor = crear_escritor(**cfg.get("escritor_opciones", {}))
    try:
        estado = Path(cfg["estado"])
        directorio = DirectorioPersistente(base)
        # `_almacen`: el escritor aún no lo ofrece con un nombre público.
        lectura = ServicioLectura(escritor._almacen, directorio, directorio.ver_como)
        cola = Cola(estado / "cola.db")
        lector = LectorBovedas(cfg["raiz"], estado / "inventario.db", cola, estable_s=float(cfg.get("estable_s", 120)), escritor=escritor)
        proveedores = AdministracionProveedores(cfg["proveedores"]) if cfg.get("proveedores") else None
        app = crear_aplicacion(Servicios(
            cuentas=Autenticacion(base), lectura=lectura, accesos=AdministracionAccesos(base, lectura),
            ordenes=ServicioOrdenes(lectura, escritor, base, proveedores=proveedores,
                                    trabajos=Trabajos(cola, lector, escritor, proveedores.historial if proveedores is not None else None,
                                                      float(cfg.get("espera_s", 60))),
                                    origenes=AdministracionOrigenes(conexiones) if conexiones else None),
            bovedas_de=directorio.bovedas_de, bovedas=lambda: lector.bovedas()[0], personajes_de=personajes_de(directorio),
            paginas=Paginas(lector, _temporales(env))), ajustes)
    except BaseException:
        escritor.cerrar()
        raise
    return app, escritor.cerrar


def main() -> int:
    import uvicorn

    try:
        puerto = int(os.environ.get("S9K_WEB_PUERTO", "8700"))
        app, cerrar = construir(os.environ)
        tempfile.tempdir = str(_temporales(os.environ))       # lo que se sube también espera ahí
    except (BaseNoUtilizable, ConfiguracionInvalida) as e:
        raise SystemExit(str(e)) from None
    except ValueError:
        raise SystemExit("S9K_WEB_PUERTO no es un número") from None
    try:
        # `proxy_headers=False`: la dirección del cliente la decide `sesion.origen_de`; uvicorn la cambiaría antes por su cuenta.
        # Sin registro de accesos: las direcciones llevan lo que cada persona busca.
        uvicorn.run(app, host=os.environ.get("S9K_WEB_ESCUCHA", "127.0.0.1"), port=puerto, ws="none", proxy_headers=False,
                    server_header=False, access_log=False)
    finally:
        cerrar()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
