# Integración (Equipo B): funciones que llama la web

Funciones de `s9k_integracion` pensadas para la web de administración. Todas trabajan sobre el estado local de la
ingesta (cola e inventario en SQLite, fuera de las bóvedas); ninguna escribe en las bóvedas ni en Nextcloud. Las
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
documento entra en la cola una sola vez: repetir la petición no duplica nada.

| Función | Devuelve |
| --- | --- |
| `ControlWorker.procesar_documento(vault_id: str, document_id: str) -> dict` | `resultado` (`encolado`, `ya_en_cola`, `ya_procesado`, `no_vigente`, `desconocido`), `job_id`, `estado`, `en_pausa` |
| `ControlWorker.procesar_boveda(vault_id: str) -> dict` | `encolados` (`[{document_id, job_id}]`), `ya_en_cola`, `ya_procesados`, `en_pausa` |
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
