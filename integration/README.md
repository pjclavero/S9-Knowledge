# Integración (Equipo B): funciones que llama la web

Funciones de `s9k_integracion` pensadas para la web de administración. Todas trabajan sobre el estado local de la
ingesta (cola e inventario en SQLite, fuera de las bóvedas); ninguna escribe en las bóvedas, salvo
`AdministracionOrigenes.subir`, que añade un documento nuevo por Nextcloud donde se haya admitido. Las
decisiones de una persona llevan siempre `autor` y `motivo` y quedan en el registro de decisiones de la cola
(`Cola.registro_decisiones()`), en la misma transacción que las aplica.

Construcción (la hace el servicio, con las rutas de su configuración):

```python
from s9k_integracion.cola import Cola
from s9k_integracion.lector_bovedas import LectorBovedas
from s9k_integracion.control_worker import ControlWorker

cola = Cola(estado / "cola.db")
lector = LectorBovedas(raiz, estado / "inventario.db", cola, escritor=escritor)
control = ControlWorker(lector, cola)
```

## Control del worker (`control_worker.ControlWorker`, `cola.Cola`)

Procesar trabaja sobre el inventario de la última pasada del lector (lo que ya vio estable). Una revisión de un
documento entra en la cola una sola vez: repetir la petición no duplica nada. Cancelar no es terminar: si el último
trabajo de la revisión se canceló, pedirla otra vez la encola de nuevo (`encolado`), como continuación del cancelado,
sin repetir lo ya confirmado.

| Función | Devuelve |
| --- | --- |
| `ControlWorker.procesar_documento(vault_id: str, document_id: str) -> dict` | `resultado` (`encolado`, `ya_en_cola`, `ya_procesado`, `no_vigente`, `desconocido`), `job_id`, `estado`, `en_pausa` |
| `ControlWorker.procesar_boveda(vault_id: str, *, incluir_cancelados: bool = False, puede_ver=None) -> dict` | `encolados` (`[{document_id, job_id}]`), `ya_en_cola`, `ya_procesados`, `omitidos_cancelados` (`[{document_id, job_id}]`: lo que una persona canceló no revive salvo con `incluir_cancelados=True`; sin recuento, y con `puede_ver(document_id)` solo los que ve quien pide), `en_pausa` |
| `ControlWorker.progreso_documento(vault_id: str, document_id: str) -> dict \| None` | de la revisión vigente: `estado` (`sin_trabajo` si no tiene), `etapa`, `revision`, `job_id`, `ruta`, `inventario` (`vigente`, `desaparecido`, `baja`), `requiere_decision`, `ultima_incidencia`, `fragmentos_total`, `fragmentos_confirmados`, `fragmentos_fallidos`, `fragmentos_pendientes`, `en_pausa` |
| `ControlWorker.progreso_boveda(vault_id: str) -> dict` | `documentos`, `por_estado`, `requieren_decision`, `desaparecidos`, `de_baja`, `documentos_sin_fragmentar`, sumas de fragmentos (`fragmentos_total`, `_confirmados`, `_fallidos`, `_pendientes`), `en_pausa`, `por_documento` |
| `Cola.pausar(*, autor: str, motivo: str, vault_id: str \| None = None) -> bool` | pausa global (sin `vault_id`) o de una bóveda; `False` si ya lo estaba |
| `Cola.quitar_pausa(*, autor: str, motivo: str, vault_id: str \| None = None) -> bool` | quita esa pausa (no la otra ni ninguna parada); `False` si no estaba |
| `Cola.pausas() -> list[dict]` | `vault_id` (`None` = global), `autor`, `motivo`, `momento` |
| `Cola.en_pausa(vault_id: str) -> bool` | por la suya o por la global |
| `Cola.progreso(job_id: str) -> JobProgress` | progreso de un trabajo (contrato) |
| `Cola.pedir_cancelacion(job_id: str) -> str` | estado resultante |
| `Cola.reanudar(job_id: str, *, autor: str, motivo: str) -> str` | id de la continuación (trabajo parcial o fallido) |
| `Cola.resolver_decision(job_id: str, *, autor: str, motivo: str) -> bool` | |
| `Cola.paradas() -> list[dict]` / `Cola.levantar_parada(*, autor, motivo, vistas: Collection[int]) -> list[dict]` | parada de emergencia (sin cambios) |

Lo que no se sabe todavía (un documento sin fragmentar) se devuelve como `None`, nunca como cero. Los fragmentos
confirmados son los del checkpoint: los que el escritor confirmó en su recibo, en toda la cadena de continuaciones.

**Pausa y parada son cosas distintas.** La pausa la pone y la quita una persona, global o por bóveda: lo pendiente
no se reclama y el trabajo en marcha cede entre fragmentos, vuelve a la cola sin gastar intento ni pedir decisión y
conserva lo confirmado, que no se repite al quitar la pausa. La parada de emergencia (guarda de recursos) detiene la
cola entera, deja el trabajo parcial y pendiente de decisión y solo se levanta con `levantar_parada`. Quitar una
pausa no levanta una parada, ni al revés.

## Proveedores de IA (`administracion_proveedores.AdministracionProveedores`)

`AdministracionProveedores(directorio)`; el directorio es del despliegue (0700, fuera del repositorio). Todo cambio
pide `actor` (quien lo hace, ya autenticado por la web) y queda en `auditoria()`. Si no se puede anotar, no se hace.

| Función | Para qué |
| --- | --- |
| `listar() -> list[dict]` / `ver(pid) -> dict` | configuración sin secretos: `credencial` (`existe`, `pista`), `privado`, `evaluaciones`, `bovedas`, `coste` (tope, gastado, restante, llamadas), `funciones`, `avisos` |
| `alta(actor, datos, *, base_url="") -> dict` | nace desactivado, sin privado y sin bóvedas |
| `editar(actor, pid, cambios, *, base_url=None) -> dict` | cambiar el destino anula credencial, privado, evaluaciones y bóvedas |
| `baja(actor, pid) -> None` | conserva el libro de coste |
| `activar(actor, pid, activo: bool) -> dict` | |
| `guardar_credencial(actor, pid, valor) -> dict` / `borrar_credencial(actor, pid)` | cifrada para su dirección; nunca vuelve a salir (solo `pista`) |
| `seleccionar(actor, {funcion: [pid, …]})` | modelo por tarea (funciones de `proveedores.Funcion`); un externo nunca es relevo |
| `permitir_externos(actor, permitir: bool)` | `False` = modo «solo local»; `ajustes()["solo_local"]` lo dice |
| `aceptar_privado(actor, pid, *, confirmacion=pid)` / `retirar_privado(actor, pid)` | `reservado` no sale nunca |
| `autorizar_boveda(actor, pid, vault_id)` / `retirar_boveda(actor, pid, vault_id)` | un externo solo recibe material de las bóvedas autorizadas (por defecto, ninguna) |
| `autorizar_en_evaluacion(actor, pid, evaluacion, *, referencia)` / `retirar_de_evaluacion(actor, pid, evaluacion)` | |
| `coste_maximo_prueba(pid) -> dict` / `probar(actor, pid, *, coste_aceptado_eur) -> dict` | prueba de conexión con texto fijo propio, a petición y con el importe aceptado |
| `uso(*, vault_id=None, proveedor_id=None, quien=None, desde=None, hasta=None, limite=200) -> list[dict]` | historial: momento, quién, bóveda, trabajo, función, tarea, proveedor, local, modelo, privacidad, estado, código, tokens, coste, tiempo; nunca textos |
| `resumen_uso(*, por="proveedor_id", vault_id=None, proveedor_id=None, desde=None, hasta=None) -> dict` | totales por proveedor, modelo, bóveda, tarea, función, quién o estado: enviadas, errores, no enviadas, tokens, coste |
| `auditoria(limite=100) -> list[dict]` | cambios de configuración, el más reciente primero |

El worker llama al motor dentro de `uso.con_uso(quien=…, vault_id=…, job_id=…, interrumpir=…)`. Con eso, la política
exige que el externo esté autorizado para esa bóveda y el historial la anota. El contexto vale solo para el hilo que
lo declara: un hilo que no lo herede no tiene bóveda y ningún externo le admite nada (quien abra un hilo le pasa el
contexto con `contextvars.copy_context().run`).

La configuración guardada manda en cada envío: lo que la web retira (bóveda, privado, activación, selección) deja de
valer para la petición siguiente, también en un trabajo en curso, y lo que autoriza vale ya. El worker, además,
reconstruye el conjunto de proveedores entre trabajos si la configuración cambió.

Si el servidor local no está (conexión rechazada o cortada, sin ruta, plazo agotado o 5xx), la petición se repite
como mucho 3 veces, con pausa entre intentos durante la cual se atiende la pausa, la cancelación y la parada; después
el trabajo vuelve a la cola (`proveedor_no_disponible`, espera creciente con tope; agotado el tope, falla pendiente de
decisión), sin perder lo confirmado. Una pausa o una parada durante la espera lo devuelven a la cola sin gastar
reintento, y una cancelación lo cancela. En carga única, perder el modelo sigue siendo parada final. Nunca pasa a la
nube: el relevo es solo hacia locales y, sin selección, cada función usa solo locales. Lo mismo vale para un servidor
local compatible con OpenAI. Si tras los 3 intentos (plazo agotado o 5xx) el servidor responde a una consulta barata
(`/api/tags` en Ollama, `GET /models` en el compatible), es esa petición la que falla: falla solo ese fragmento, con la
incidencia `fragmento_no_procesable` en el trabajo (número de fragmento, sin texto), y el trabajo sigue. Si contesta
401 o 403, es un error de configuración (`ConfiguracionInvalida`, incidencia `credencial_rechazada`), no un fallo del
fragmento; la consulta lleva la credencial solo si se guardó para ese destino local. Si un local da error y el relevo
local está caído, también se espera. Al aplazar un trabajo se conservan las incidencias del intento (fragmentos
fallidos, avisos de lectura), sin repetirlas al reanudar.

Con `dir_reanudacion`, el worker guarda en disco cada respuesta terminada del trabajo
(`<dir_reanudacion>/respuestas/<bóveda>/<primer trabajo de la cadena>`, directorios 0700 y ficheros 0600, nunca
compartidas entre bóvedas; la clave incluye proveedor, modelo, configuración, privacidad, ámbito y nivel). Un
aplazamiento o una continuación no repiten ni vuelven a pagar ninguna petición ya respondida.

Retención, dentro del propio worker (al empezar cada vuelta, como mucho cada `limpieza_cada_s`; sin cron ni servicio):
las respuestas guardadas se borran al cancelar el trabajo, cuando el documento se borra o cambia, cuando la cadena ya no
tiene trabajo y, al terminar bien, según `retener_intermedios_s` (como `--retener-intermedios-s` de las fases: 0 = ya,
N = N s después, <0 = se conservan). Nada se queda para siempre: lo que lleve `caducidad_intermedios_s` (7 días por
defecto, siempre positiva) sin tocarse se borra, también la reanudación del OCR, que se escribe con 0700/0600. Un
montaje caído no cuenta como documento borrado.

Los avisos por página de la lectura (`DocumentoLeido.avisos_paginas`: `pagina_confianza_baja`, `casillas_no_buscadas`,
…) pasan a las incidencias del trabajo del documento como avisos, una sola vez en toda la cadena de continuaciones; lo
mal formado no entra.

## Conexión a Nextcloud (`origenes.AdministracionOrigenes`)

`AdministracionOrigenes(directorio)`; el directorio es del despliegue (0700, fuera del repositorio). Una conexión es
de **solo lectura** mientras no se diga lo contrario (`admitir_subidas`): el cliente solo hace `PROPFIND` con profundidad 1 y,
si las admite, `PUT` de un fichero nuevo (`subir`), sin redirecciones ni proxies. Por defecto, solo hacia la
red propia (http o https). Un servidor en Internet se admite si es https (el certificado se valida contra su nombre al
conectar) y quien administra lo confirma expresamente en el alta (`confirmar_publica` = el nombre de la conexión);
entonces solo se conecta a direcciones públicas. http, solo en la red propia. Nunca al enlace local ni a los servicios
de metadatos. No sobrescribe, borra, mueve ni crea carpetas en Nextcloud, y no toca el montaje. La ingesta sigue leyendo del montaje (`lector_bovedas`) y la conexión
real se hace en B08.

| Función | Para qué |
| --- | --- |
| `alta(actor, *, nombre, url_webdav, usuario, raiz="", timeout_s=30.0, confirmar_publica=None) -> dict` | sin credencial; la dirección no puede llevar usuario ni clave; `confirmar_publica=nombre` para un servidor en Internet (solo https) |
| `guardar_credencial(actor, nombre, valor) -> dict` / `borrar_credencial(actor, nombre)` | cifrada y ligada a la dirección; solo vuelve `existe` y `pista` |
| `listar() -> list[dict]` / `ver(nombre) -> dict` | `url_webdav`, `usuario`, `raiz`, `admite_subidas`, `publica`, `credencial`, `ultima_prueba`, `avisos` (http sin cifrar o servidor en Internet) |
| `probar(actor, nombre) -> dict` | `ok`, `error` (código: `sin_credencial`, `autenticacion_rechazada`, `sin_permiso`, `raiz_no_encontrada`, `origen_no_disponible`, `respuesta_no_valida`…), `carpetas`, `momento` |
| `listar_bovedas(nombre) -> dict` | `bovedas` (`vault_id` que les dará el lector y `carpeta`) y `descartadas` (`carpeta`, `motivo`) |
| `baja(actor, nombre) -> None` | quita la conexión y su credencial; no toca el servidor ni lo ingerido |
| `auditoria(limite=100) -> list[dict]` | cambios y pruebas, el más reciente primero, sin secretos |
| `admitir_subidas(actor, nombre, admite)` | Si por esa conexión se pueden añadir documentos. Apagado al darla de alta |
| `admite_subidas()` | Si alguna las admite, sin conectar con nadie |
| `subir(actor, vault_id, nombre, fichero, tamano)` | Añade el documento por la única conexión que las admita y tenga esa bóveda. `SubidaRechazada` (con su código): no se ha subido. `SubidaSinConfirmar`: no se sabe; si es `SubidaPudoSustituir`, el servidor contestó como si hubiera guardado encima de otro. Si alguna conexión que las admite no se puede mirar, no sube por ninguna. Límite: con un servidor que no haga caso de `If-None-Match`, algo que aparezca con ese nombre entre el listado previo y el envío se sustituiría |

## Incidencias y métricas (`cola.Cola`, `control_worker.ControlWorker`)

Para métricas con tokens y coste, el servicio pasa el historial de proveedores:
`ControlWorker(lector, cola, historial=AdministracionProveedores(...).historial)`. Los periodos (`desde`, `hasta`) van
en segundos desde 1970 (UTC).

| Función | Devuelve |
| --- | --- |
| `ControlWorker.metricas(vault_id=None, *, desde=None, hasta=None) -> dict` | `trabajos`, `por_estado`, `requieren_decision`, `errores_por_codigo`, `avisos_por_codigo`, `duracion_s` (`terminados`, `media`, `p50`, `p95`, `max`; de la primera reclamación al cierre), `fragmentos_confirmados` y `uso` (`totales` y `por_proveedor`: enviadas, errores, no enviadas, tokens de entrada y salida, coste) |
| `Cola.metricas(*, vault_id=None, desde=None, hasta=None) -> dict` | lo mismo, sin `uso` |
| `Cola.incidencias(*, vault_id=None, codigo=None, desde=None, hasta=None, limite=100) -> list[dict]` | una fila por incidencia, la más reciente primero: `job_id`, `vault_id`, `document_id`, `ruta`, `estado`, `requiere_decision`, `code`, `severidad` (`error` o `aviso`), `message_es`, `actualizado` |
| `AdministracionProveedores.resumen_uso(...)` / `uso(...)` | uso de proveedores con más detalle (ver arriba) |

## Acontecimientos publicados (`escritor`)

Un acontecimiento, su lugar y su fecha son registros aparte, cada uno con las fuentes que lo dicen. Si dos fuentes no
coinciden se publican los dos datos, y recibe un aviso quien clasifica y ve ambos. Límites conocidos:

- Hay un aviso por cada pareja de datos distintos: un acontecimiento con muchas fechas o lugares distintos da muchos.
- Un acontecimiento de la campaña que publicó primero una partida no lo ve otra partida, aunque hable también de él.
- Lo que se cierra mientras dos son uno vale para los dos. Pero lo que cierra una partida no cierra el registro de la
  campaña; la misma fecha dicha con otras palabras es otro dato, y no se cierra con ella; y si un acontecimiento se
  traslada y su entidad no va con él, lo que se decida después de uno ya no vale para el otro.
