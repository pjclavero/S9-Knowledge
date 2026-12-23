# web/ — capa de lectura del servidor (B07, parte independiente)

Entrada: `s9k_web.ServicioLectura(almacen, directorio, auditar).abrir(vault_id, usuario_id, seleccion)`, que devuelve `Consultas`. Sin marco web, rutas HTTP, autenticación ni escritura: eso llegará con el resto de B07.

- El contexto del lector se calcula en el servidor; del cliente solo se aceptan selecciones (`acceso.py`).
- `proyeccion.py` es el único módulo que ve lo oculto y decide con `decidir_visibilidad` y `mostrar_afirmacion` (contrato). `consultas.py` cuenta, ordena, pagina, puntúa y exporta solo lo que la proyección deja pasar.
- Lo no visible y lo inexistente dan la misma respuesta (`NoEncontrado`).

Puertos pendientes de implementación real: `LecturaBoveda.listar` (escritor), `Directorio` (administración y autenticación) y el registro de «ver como».

Pruebas, desde la raíz: `python -m pytest web`. Calibración: `python web/herramientas/calibrar_mutaciones.py`.
