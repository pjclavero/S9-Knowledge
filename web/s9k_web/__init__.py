"""Capa de lectura del servidor (B07): del grafo publicado a lo que ve CADA lector.

Sin marco web, sin rutas HTTP y sin autenticación: quien la use entrega un `usuario_id` ya autenticado.

- `acceso`: quién lee. El contexto se calcula en el servidor; del cliente solo llegan selecciones;
- `instantanea`: lo publicado de una bóveda en una revisión, con índices;
- `proyeccion`: ÚNICO módulo que ve lo oculto. Decide con `decidir_visibilidad` y `mostrar_afirmacion`
  y deja pasar solo lo visible;
- `consultas`: cuentan, ordenan, paginan, puntúan y exportan sobre la proyección, nunca sobre el grafo;
- `servicio`: la entrada. No tiene ninguna operación de escritura.
"""
from .acceso import Cuenta, Directorio, Perspectiva, RegistroVerComo, Seleccion
from .errores import NoEncontrado, PeticionInvalida, SinPermiso
from .servicio import ServicioLectura

__all__ = ["Cuenta", "Directorio", "NoEncontrado", "Perspectiva", "PeticionInvalida", "RegistroVerComo", "Seleccion",
           "ServicioLectura", "SinPermiso"]
