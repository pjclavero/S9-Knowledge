"""Capa de lectura del servidor (B07): del grafo publicado a lo que ve CADA lector.

Sin marco web ni rutas HTTP: quien la use obtiene la persona con `Autenticacion.persona_de`.

- `acceso`: quién lee. El contexto se calcula en el servidor; del cliente solo llegan selecciones;
- `instantanea`: lo publicado de una bóveda en una revisión, con índices;
- `proyeccion`: ÚNICO módulo que ve lo oculto. Decide con `decidir_visibilidad` y `mostrar_afirmacion`
  y deja pasar solo lo visible;
- `consultas`: cuentan, ordenan, paginan, puntúan y exportan sobre la proyección, nunca sobre el grafo;
- `servicio`: la entrada de lectura. No tiene ninguna operación de escritura;
- `base`, `autenticacion`, `directorio`: cuentas, sesiones, accesos y registro, en una SQLite propia;
- `trabajos` y `ordenes`: cola de ingesta y órdenes administrativas, con autorización en cada una.
"""
from .acceso import Cuenta, Directorio, Perspectiva, RegistroVerComo, Seleccion
from .autenticacion import Autenticacion
from .base import Base
from .directorio import AdministracionAccesos, DirectorioPersistente
from .errores import NoEncontrado, PeticionInvalida, SinPermiso
from .ordenes import ServicioOrdenes
from .servicio import ServicioLectura
from .trabajos import Trabajos

__all__ = ["AdministracionAccesos", "Autenticacion", "Base", "Cuenta", "Directorio", "DirectorioPersistente", "NoEncontrado", "Perspectiva", "PeticionInvalida", "RegistroVerComo", "Seleccion",
           "ServicioLectura", "ServicioOrdenes", "SinPermiso", "Trabajos"]
