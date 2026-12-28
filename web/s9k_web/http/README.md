# Pantallas de la web

`python -m s9k_web.http.arranque`, en un solo proceso y detrás de un proxy con HTTPS. Toda la configuración va por entorno:

| Variable | Qué es |
|---|---|
| `S9K_WEB_CUENTAS` | Fichero de la base de cuentas. La crea `s9k_web.primer_administrador`; sin ella, o si es legible por otros, no arranca |
| `S9K_WEB_ORIGENES` | Direcciones públicas, `https://nombre`, separadas por comas. Un formulario que llegue desde otra se rechaza |
| `S9K_WEB_PROXIES` | Direcciones o redes del proxy, separadas por comas. Solo desde ellas se atiende `X-Forwarded-For`, y solo su último valor |
| `S9K_CONFIG_WORKER` | La configuración del worker (`s9k_integracion.orden_worker`): de ella salen las bóvedas, la cola y los proveedores |
| `S9K_WEB_CONEXIONES` | Carpeta de las conexiones con Nextcloud que se dan de alta desde la web. Optativa: sin ella, esa pantalla dice que no está disponible |
| `S9K_WEB_ESCUCHA`, `S9K_WEB_PUERTO` | Por defecto, `127.0.0.1` y `8700` |
| `S9K_NEO4J_URL` y las demás de Neo4j | Las del escritor (`s9k_integracion.escritor.conexion`) |

- El proxy tiene que **añadir** la dirección del cliente al final de `X-Forwarded-For` y conservar la cabecera `Origin`. Si `S9K_WEB_PROXIES` falta, todas las personas comparten el freno de los inicios de sesión.
- Las cookies llevan `Secure`: sin HTTPS no se puede entrar (salvo en `localhost`, según el navegador).
- Una ruta nueva se declara con `response_model=None`, no decide permisos y hereda la protección común: si no es de lectura, exige el formulario con su token. Si lleva un identificador nuevo, hay que añadirlo a `IDS` en `tests/test_http_lectura.py`, que comprueba que lo oculto y lo inexistente dan la misma respuesta.
- Toda orden sobre una bóveda se pide con `Boveda.ordenar`, y los accesos con `Boveda.accesos` o, desde el panel, `Web.accesos`: ninguna ruta llama a los servicios de órdenes por su cuenta. Así llevan siempre la vista desde la que se dan. Una prueba lo comprueba.
- Una orden que cambia lo que se ve va en dos pasos: un GET enseña lo que cambiaría y el POST lleva la huella de lo enseñado. Si ya no coincide, no se aplica y se vuelve a enseñar.
- El código de una cuenta nueva o restablecida sale una sola vez, en la respuesta de la orden. La persona pone su contraseña en `/codigo`.
- `?excepcional=si` lee con un acceso excepcional abierto. Cada lectura se anota. Mientras tanto no se admite ninguna orden sobre la bóveda.
- `?como=…` mira como otro (personaje, grupo o persona) en `ambito` y, si se quiere, hasta una `sesion` suya; `?personaje=…`, con un personaje propio. Con cualquiera de las tres miradas no se da ninguna orden sobre la bóveda, y la elección se conserva en todos los enlaces (`Boveda.enlace`). Ver como otro también deja rastro en cada página.
- Sesiones, personajes, grupos y revelaciones son de campañas y partidas, y optativos: el menú solo los enseña ahí.
- Un solo formulario lleva un fichero (`SUBIDAS`), de hasta `MAX_SUBIDA`: el proxy tiene que dejar pasar cuerpos de ese tamaño en esa ruta, y tiene que caber en el disco, en `temporales`, junto a la base de cuentas. Antes de recibirlo se miran el permiso y que quede sitio (`SITIO_LIBRE` además del fichero). Va uno cada vez (los demás, 503), con un plazo en total para recibirlo y otro para enviarlo, y sin cabecera `Origin` no se admite.
- Editar, retirar y separar (`/corregir/…`) enseñan lo que cambiaría y se confirman después, con un motivo. Unir dos fichas solo se puede mirar (`SOLO_SE_MIRA`). Pasar un documento a otro ámbito se ensaya antes, con un formulario, porque el ensayo consta en el registro.
- El grafo pide las relaciones por vecindades (`POR_PASO`) y no dibuja más de `EN_PANTALLA` entidades. La tabla vale sin JavaScript.
- `web/herramientas/capturas.py` retrata todas las pantallas, solo en un ejecutor de GitHub. Una ruta de lectura nueva sin su imagen es un fallo.
- No hay registro de accesos: las direcciones llevan lo que cada persona busca. El del proxy, si se activa, no debería guardar la parte de la consulta.
- Los fallos no previstos se anotan con su tipo y su lugar, sin el texto de la excepción.
