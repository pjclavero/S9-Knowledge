# web/ — servidor de la web, sin marco web (B07, parte independiente)

Todavía sin rutas HTTP ni páginas: son servicios que las rutas llamarán.

| Pieza | Qué hace |
|---|---|
| `ServicioLectura.abrir(vault, persona, Seleccion)` | Devuelve `Consultas`: solo lo que ese lector ve. No escribe |
| `Autenticacion` | Iniciar y cerrar sesión, `persona_de(valor)`, cuentas |
| `DirectorioPersistente`, `AdministracionAccesos` | Accesos, permisos por ámbito, pertenencias, personajes, vínculos y topes; registro |
| `ServicioOrdenes` | Clasificar, avisos, revelar, revocar, propuestas, registrar campañas y partidas, documentos de otro ámbito, fragmentos (con sus citas y afirmaciones a la vez), deshacer correcciones, cola, parada de emergencia, desaparecidos y proveedores |

- El contexto del lector se calcula en el servidor; del cliente solo se aceptan selecciones (`acceso.py`).
- `proyeccion.py` es el único módulo que ve lo oculto y decide con `decidir_visibilidad` y `mostrar_afirmacion` (contrato). `consultas.py` cuenta, ordena, pagina, puntúa y exporta solo lo que la proyección deja pasar.
- Lo no visible y lo inexistente dan la misma respuesta (`NoEncontrado`). `SinPermiso` depende solo del rol y se decide antes de buscar el objeto.
- De una entidad sin ningún nombre a la vista no hay ficha: lo que dicen de ella las fuentes visibles sale con la cita y con un id que solo vale en esa vista.
- Un nombre o un alias se oculta junto con las citas, afirmaciones y descripciones en las que se lee: la orden las enseña, exige decidirlas y devuelve las que quedan abiertas. De los títulos y rutas solo avisa.
- Una orden con varias piezas que falla a medias responde `AplicadaEnParte`: qué se aplicó, qué falta y qué no se ha podido confirmar. Repetirla hace solo lo que falta.
- Toda orden exige motivo, también las de accesos y las de cuentas de quien administra; no lo que cada persona hace con su propia cuenta. En el registro, «solicitada» y su cierre llevan el mismo número de orden; si no se sabe si se aplicó, consta «sin_confirmar», nunca «fallida».
- El freno de los inicios de sesión va por nombre y origen, con espera creciente. Quien falla con el nombre de otra persona no la deja fuera. Las contraseñas se calculan de dos en dos, por orden de llegada; con la cola llena o tras cinco segundos se responde `DemasiadosALaVez`, que no cuenta como intento.
- **`origen` tiene que ser la dirección real del cliente.** Con un proxy delante, la de la conexión es la del proxy: todas las personas compartirían freno y los fallos de una dejarían fuera a las demás. El servidor debe tomarla de la cabecera que escribe el proxy, solo si la conexión viene de ese proxy y solo el valor que añade él; nunca de una cabecera que pueda enviar el cliente, que se saltaría el freno.
- `char_start` y `char_end` de una cita son del documento solo para quien clasifica en su ámbito; para los demás, de la propia cita (el contrato no admite omitirlos).
- Las paradas de emergencia son de toda la cola: solo las ve y las levanta quien administra el sistema, y solo si ha visto todas las que siguen en pie (`OtraParada`).
- El tipo de una entidad se da solo a quien ve las citas que lo sostienen; a los demás, «entidad», también al buscar, contar y exportar. Límite aceptado: ese «entidad» deja intuir que hay alguna cita que no se ve.
- Hacer más reservado un documento cierra lo que solo se apoya en él: `que_cierra` lo enseña y la orden exige su huella (`CierreSinVer`). Lo revelado sigue concedido hasta que se revoque. La respuesta dice qué decisiones anteriores cambia.
- Lo que espera en un documento por parecerse a algo ocultado sale por documento en `esperas`, en dos grupos: el texto nuevo, que se decide de una vez (`resolver_aviso` con `vistos`) o fragmento a fragmento, y lo que dice algo de lo ocultado, que de una vez solo se cierra y se abre uno a uno (`decidir_fragmento`; una cita suelta de otra versión, `clasificar`). El aviso solo le sale a quien ve todo lo que espera. Los que no le salen a nadie los cuenta `AdministracionAccesos.avisos_sin_nadie`, por ámbito y sin contenido, para quien lo administra (incluye a propósito los ámbitos que cuelgan del suyo, que también administra): concede el permiso que falte a la persona adecuada, y decide ella. **Límite:** lo «denegado» no lo abre ningún permiso; el aviso lo dice, y desde la web nadie puede decidirlo ni deshacerlo. Abrir un documento solo suelta lo que se cerró con él.
- Lo que cerraría o desharía una orden lo calcula el escritor (`alcance_de`, `alcance_de_deshacer`), con los mismos pasos que al darla; la web comprueba quién lo ve y lo enseña.
- `Consultas.historial` da las correcciones que tocaron un elemento (las revelaciones van en `revelaciones`); si no hay ninguna que enseñar, vacío, exista o no el elemento. `que_deshace` enseña lo que se abriría, se cerraría o cambiaría, también lo que llegó después, y `deshacer` exige su huella (`DeshacerSinVer`). Deshace quien tiene el permiso de la orden original en los ámbitos afectados y ve TODO lo que tocó y lo que cambiaría. Si no ve lo que tocó, la corrección no existe para esa persona; si no ve lo que cambiaría, `NoSePuedeDeshacer`, sin decir qué falta. Qué órdenes hay que deshacer antes (`DeshacerAntesOtra`), o que lo abierto está ahora en otro ámbito (`AbiertoEnOtroAmbito`), solo se le dice a quien las ve o ve allí el documento. Administrar no permite deshacer a ciegas. **Límite:** lo que afecta a la vez a dos partidas hermanas no lo deshace nadie desde la web.
- Un documento dado de baja que vuelve no se ve ni se procesa hasta que quien clasifica en su ámbito lo readmita o mantenga la baja (`regresos`).
- Las órdenes de visibilidad llevan al escritor la revisión que se comparó (`vista`). Si algo cambió, no se aplica nada y se vuelve a mirar: si quien ordena vería lo mismo, se reenvía sin decírselo, hasta tres veces, y después responde `NoDisponible`; si no, `VistaCambiada`. Con pasos ya aplicados, `AplicadaEnParte`.
- Mientras se ingiere, una lectura puede servirse de la última instantánea completa: hasta 30 s sin recargar y hasta 5 min si no se consigue cargar la nueva. Nunca de una anterior a `S9KBoveda.revision_exigible`, que anota el escritor en cada escritura que pueda quitar algo de la vista o que ordene una persona. En una bóveda que aún no la tiene, se sirve siempre lo último. La lista de trabajo de quien clasifica o dirige (`avisos`, `esperas`, `propuestas`) sale siempre de lo último, o responde `NoDisponible`: un aviso solo añade y no sube la marca. `exportar` es de una sola revisión y puede llevar ese retraso.
- Una orden se anota antes de ejecutarse; si no se puede anotar, no se ejecuta. El registro solo se añade: lo imponen disparadores de la base. No protege de quien pueda escribir el fichero directamente.

## Primer administrador

`python -m s9k_web.primer_administrador RUTA_DE_LA_BASE NOMBRE` crea la base de cuentas (0600) y pide la contraseña por el terminal, o la lee de la entrada estándar. Es la única forma de crearla y no se puede repetir. El servicio no arranca si la base falta, está dañada o la pueden leer otros. No hay cuentas por defecto ni ajuste que desactive la autenticación.

Pruebas, desde la raíz: `python -m pytest web`. Calibración: `python web/herramientas/calibrar_mutaciones.py`. Rendimiento: `python web/herramientas/medir_proyeccion.py`.
