# deploy/ — instalación

Para cualquier Linux con systemd y Python 3.11 o posterior. El producto no depende de una máquina ni de una dirección concretas: todo va en `/etc/s9-knowledge/instalacion.env`.

1. Copia `instalacion.env.ejemplo` a `/etc/s9-knowledge/instalacion.env` y cámbialo. No lleva secretos, solo la ruta del fichero de la clave de Neo4j.
2. `sudo deploy/instalar.sh --sin-arrancar` lo prepara y lo comprueba todo sin cambiar de versión ni tocar los servicios.
3. `sudo deploy/instalar.sh` instala. Se puede repetir; para actualizar o volver atrás, cambia `SHA`. Con `--sustituir-version-anterior` para y deshabilita, sin borrar nada, los servicios de la V3.
4. La primera vez, crea el primer administrador (pide la contraseña por el terminal) y arranca la web:

   ```
   sudo /opt/s9-knowledge/actual/deploy/orden.sh s9k_web.primer_administrador /var/lib/s9-knowledge/producto/web/cuentas.db NOMBRE
   sudo systemctl start s9-knowledge-web
   ```
5. `sudo /opt/s9-knowledge/actual/deploy/comprobar.sh SHA`.

| Dónde | Qué |
|---|---|
| `/opt/s9-knowledge/releases/<sha>-<fecha>` | El código de cada versión. `actual` es un enlace a la que está en uso |
| `/opt/s9-knowledge/entornos/<huella>` | Las dependencias. Lo comparten las versiones con los mismos manifiestos; el código propio no se instala en él |
| `/etc/s9-knowledge/worker.json`, `producto.env` | La configuración, la misma para la ingesta y la web. La escribe el instalador. En `worker.json` van los valores medidos (tamaños, plazo); si cambias alguno, al reinstalar se conserva y se avisa. `producto.env` se escribe entero cada vez |
| `/etc/s9-knowledge/secretos/` | Clave de Neo4j y clave maestra de proveedores (0600). **Sin la maestra no se recuperan las credenciales guardadas**: inclúyela en tus copias |
| `/var/lib/s9-knowledge/producto/` | Cola, inventario, cuentas, proveedores, conexiones y reparto de recursos |

- El proxy termina el HTTPS, conserva la cabecera `Origin` y **añade** la dirección del cliente al final de `X-Forwarded-For`.
- `orden.sh` lanza cualquier orden del producto con el usuario y el entorno del servicio, p. ej. `orden.sh s9k_integracion.recursos estado`.
- Los modelos no se descargan: tienen que estar en las carpetas que se indican y los tiene que poder leer el usuario `s9knowledge`.
- Parar la ingesta espera a que termine el trabajo en curso, 15 minutos como mucho; lo que quede se retoma al arrancar.
- Si la ingesta sale con el código 7, la detiene una parada de emergencia: no está rota. Se levanta en la web («Procesamiento») y vuelve sola en un minuto o dos. Mientras tanto systemd la arranca cada minuto y vuelve a salir, sin leer nada ni usar la IA.
- Si falta memoria, el sistema mata primero el análisis con Stanza; la ingesta sigue y aplaza ese trabajo. Lo ya analizado se conserva.
- La guarda de IA se ejecuta con el usuario del servicio y sin poder ganar privilegios: no puede usar `sudo`. Sale con 0 si se puede usar la IA; si no, con otro número y una línea `DENEGADO motivos=…`. La comprobación falla si no se puede ejecutar o no contesta así; que deniegue es solo un aviso.
- **Límite conocido:** un proveedor local compatible con OpenAI genera sin consultar la guarda en cada petición y sin reservar memoria, y Stanza puede coincidir con su modelo. La comprobación avisa si hay alguno activo. Con Ollama no pasa.
- El instalador no ejecuta ninguna migración ni limpieza de versiones anteriores sobre Neo4j. Solo crea índices y restricciones.
- Desinstalar: `systemctl disable --now s9-knowledge-web s9-knowledge-ingesta`. Los datos se quedan donde están.
