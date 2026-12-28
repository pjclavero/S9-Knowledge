"""Pantallas de la web (B07). Páginas servidas con Jinja2 sobre los servicios de `s9k_web`.

Las rutas no deciden permisos ni filtran: piden, pintan lo que se les devuelve y nada más. No hay acceso a Neo4j
ni a la base de cuentas desde aquí. `aplicacion.crear_aplicacion` la monta; `arranque`, la pone en marcha."""
from .aplicacion import crear_aplicacion
from .nucleo import Ajustes, Servicios

__all__ = ["Ajustes", "Servicios", "crear_aplicacion"]
